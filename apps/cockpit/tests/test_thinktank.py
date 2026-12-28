"""Hermetic tests for the Think Tank module's gateway side (thinktank_control.py).

- The controller runs a stand-in `run.py` (the think-tank's `--events` protocol) as its child: events into the live
  state and onto the stream, made small and safe; Stop is SIGTERM to the run's own session, then SIGKILL after the
  grace; a crash and a busy lock are reported; the Brain gets kinds only (web_search while researching).
- The read model over the real think-tank code (skipped when ~/cerys/think-tank isn't installed) uses a throwaway data
  folder: runs, ideas, feedback, settings, write-only keys, the run lock seen from another process.
- The gateway allowlists the commands, routes them, and lock/close stop a run. The demo host uses the demo data.

Nothing here touches the real think-tank data: THINKTANK_DATA_DIR and THINKTANK_REPORTS_DIR point at a temp folder
before anything imports the think-tank.
"""

from __future__ import annotations

import json
import os
import queue
import stat
import subprocess
import sys
import tempfile
import textwrap
import time
import unittest
import unittest.mock
from pathlib import Path

_TMP = tempfile.TemporaryDirectory(prefix="cerys-desktop-thinktank-")
os.environ["THINKTANK_DATA_DIR"] = str(Path(_TMP.name) / "data")
os.environ["THINKTANK_REPORTS_DIR"] = str(Path(_TMP.name) / "reports")

from apps.cockpit import thinktank_control as tc  # noqa: E402
from apps.cockpit.gateway import (  # noqa: E402
    ALLOWED_COMMANDS, EventHub, FakeSession, SessionHost, UnknownCommand, build_host, dispatch_command,
)

REAL_ROOT = Path(os.environ.get("CERYS_APP_THINKTANK_ROOT") or Path(__file__).resolve().parents[3] / "think-tank").expanduser()
HAVE_THINKTANK = (REAL_ROOT / "thinktank" / "runlock.py").is_file()

FAKE_COUNCIL = textwrap.dedent('''
    import json, os, signal, sys, time
    args = sys.argv[1:]
    open("council_argv.json", "w").write(json.dumps({"argv": args, "env": sorted(os.environ)}))
    def emit(e):
        print(json.dumps(e), flush=True)
    first = {}
    raw = sys.stdin.readline()
    if raw.strip():
        try:
            first = json.loads(raw)
        except ValueError:
            first = {}
    open("council_stdin.json", "w").write(json.dumps(first))
    motion = first.get("motion", "")
    if "--idea" in args:
        motion = "Idea " + args[args.index("--idea") + 1]
    if motion.startswith("crash"):
        print("Traceback: the council exploded", file=sys.stderr, flush=True)
        sys.exit(2)
    stop = {"v": False}
    signal.signal(signal.SIGTERM, lambda *a: stop.__setitem__("v", True))
    cid = "20261217-120000-c0ffee"
    seats = [
        {"key": "champion", "label": "Champion", "form": "core", "duty": "makes the best case",
         "role": "inventor", "provider": "api", "model": "m", "temperature": 0.9},
        {"key": "advocate", "label": "Devil's Advocate", "form": "portal", "duty": "attacks it",
         "role": "critic", "provider": "api", "model": "m", "temperature": 0.6},
        {"key": "scribe", "label": "Scribe", "form": "rings", "duty": "chairs and delivers the verdict",
         "role": "judge", "provider": "api", "model": "m", "temperature": 0.2},
    ]
    usage = {"calls": 1, "tokens": 100, "max_calls": 20, "max_tokens": 80000}
    emit({"event": "created", "council_id": cid, "motion": motion or "Idea", "source_kind": "text",
          "idea_id": None, "run_id": None, "seats": seats, "rounds": 2, "words": 80,
          "started_at": "2026-12-17T12:00:00+00:00", "usage": usage, "warning": ""})
    emit({"event": "bogus", "secret": "should not pass"})
    if first.get("constraint"):
        emit({"event": "line", "seq": 1, "speaker": "owner", "kind": "floor", "phase": "convene",
              "round": 0, "addressed": "all", "text": first["constraint"], "cut_in": False,
              "interrupted": False, "answering_owner": False, "created_at": "2026-12-17T12:00:00+00:00"})
    emit({"event": "phase", "phase": "opening", "round": 0, "rounds": 2, "label": "Opening statements"})
    seq = 2
    emit({"event": "turn", "seq": seq, "speaker": "champion", "kind": "speech", "phase": "opening",
          "round": 0, "cut_in": False, "answering_owner": False})
    emit({"event": "delta", "seq": seq, "text": "Hello "})
    emit({"event": "delta", "seq": seq, "text": "world"})
    emit({"event": "line", "seq": seq, "speaker": "champion", "kind": "speech", "phase": "opening",
          "round": 0, "addressed": "", "text": "Hello world", "cut_in": False, "interrupted": False,
          "answering_owner": False, "created_at": "2026-12-17T12:00:01+00:00"})
    emit({"event": "usage", "calls": 1, "tokens": 100, "max_calls": 20, "max_tokens": 80000})
    verdict = {"verdict": "adopt", "label": "Adopt", "headline": "Do it.", "reasoning": "Good.",
               "changes": [], "strongest_for": {"seat": "champion", "point": "p"},
               "strongest_against": {"seat": "advocate", "point": "q"}, "pragmatist": "",
               "passed_because": "", "spoken": "Adopt it."}
    if "auto" in motion:
        emit({"event": "verdict", "verdict": verdict})
        emit({"event": "done", "council_id": cid, "status": "completed", "verdict": verdict, "notes": [],
              "error": "", "usage": {"calls": 2, "tokens": 200, "max_calls": 20, "max_tokens": 80000},
              "finished_at": "2026-12-17T12:00:02+00:00"})
        sys.exit(0)
    if "slow" in motion:
        while not stop["v"]:
            time.sleep(0.05)
        emit({"event": "done", "council_id": cid, "status": "stopped", "verdict": None,
              "notes": ["Stopped by you: no verdict."], "error": "",
              "usage": {"calls": 1, "tokens": 100, "max_calls": 20, "max_tokens": 80000},
              "finished_at": "2026-12-17T12:00:03+00:00"})
        sys.exit(0)
    for raw in sys.stdin:
        raw = raw.strip()
        if not raw:
            continue
        cmd = json.loads(raw)
        with open("council_cmds.jsonl", "a") as fh:
            fh.write(json.dumps(cmd) + "\\n")
        kind = cmd.get("cmd")
        if kind == "gavel":
            emit({"event": "gavel", "seq": seq})
        elif kind == "resume":
            emit({"event": "resumed"})
        elif kind == "address":
            seq += 1
            emit({"event": "gavel", "seq": None})
            emit({"event": "line", "seq": seq, "speaker": "owner", "kind": "floor", "phase": "opening",
                  "round": 0, "addressed": cmd.get("to", "all"), "text": cmd.get("text", ""),
                  "cut_in": False, "interrupted": False, "answering_owner": False,
                  "created_at": "2026-12-17T12:00:01+00:00"})
        elif kind in ("adjourn", "stop"):
            emit({"event": "ending", "how": kind})
            result = None
            if kind == "adjourn":
                result = dict(verdict, verdict="kill", label="Kill", headline="No.", passed_because="Too costly.")
                emit({"event": "verdict", "verdict": result})
            emit({"event": "done", "council_id": cid, "status": "adjourned" if kind == "adjourn" else "stopped",
                  "verdict": result, "notes": ["Adjourned by you."] if kind == "adjourn" else ["Stopped by you: no verdict."],
                  "error": "", "usage": {"calls": 2, "tokens": 200, "max_calls": 20, "max_tokens": 80000},
                  "finished_at": "2026-12-17T12:00:02+00:00"})
            break
    sys.exit(0)
''')

FAKE_RUN = textwrap.dedent('''
    import json, os, signal, sys, threading, time
    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *a: stop.set())
    args = sys.argv[1:]
    open("argv.json", "w").write(json.dumps({"argv": args, "env": sorted(os.environ)}))
    def emit(e):
        print(json.dumps(e), flush=True)
    if args[0] == "ask":
        told = json.loads(sys.stdin.readline())
        emit({"event": "created", "run_id": "r-ask", "industry": told["question"][:100], "kind": "ask"})
        emit({"event": "stage", "stage": "understand", "index": 0})
        emit({"event": "stage", "stage": "search", "index": 1})
        emit({"event": "search_request", "id": 1, "why": "facts", "searches": [{"q": "general facts", "flags": []}, {"q": "about Marcus", "flags": ["Marcus"], "x": "no"}], "secret": "no"})
        said = sys.stdin.readline()
        open("said.json", "w").write(json.dumps({"told": told, "said": json.loads(said) if said.strip() else None}))
        emit({"event": "search_closed"})
        emit({"event": "stage", "stage": "report", "index": 7})
        emit({"event": "done", "run_id": "r-ask", "status": "completed", "notes": [], "summary": {"kind": "ask", "ideas": 3, "survivors": 2, "answer": "Do it.", "searches": 1, "top_ideas": []}})
        sys.exit(0)
    industry = args[args.index("--industry") + 1]
    if industry.startswith("busy"):
        emit({"event": "busy", "message": "A run is already in progress (r-x, from the dashboard).", "run_id": "r-x"})
        sys.exit(3)
    emit({"event": "created", "run_id": "r-fake", "industry": industry, "routes": {}})
    emit({"event": "start", "run_id": "r-fake", "industry": industry, "started_at": "2026-12-16T12:00:00+00:00"})
    emit({"event": "stage", "stage": "research", "index": 0})
    emit({"event": "log", "stage": "research", "level": "shout", "message": "\\x07bell " + "x" * 900})
    emit({"event": "progress", "stage": "research", "progress": 5})
    emit({"event": "progress", "stage": "research", "progress": 3})
    emit({"event": "bogus", "secret": "should not pass"})
    print("not json at all", flush=True)
    if industry.startswith("crash"):
        print("Traceback: something broke inside", file=sys.stderr, flush=True)
        sys.exit(2)
    if industry.startswith("stubborn"):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        time.sleep(30)
    if industry.startswith("slow"):
        stop.wait(20)
    emit({"event": "stage", "stage": "forecast", "index": 1})
    emit({"event": "stage", "stage": "report", "index": 6})
    status = "partial" if stop.is_set() else "completed"
    emit({"event": "done", "run_id": "r-fake", "status": status, "notes": ["n"] * 20,
          "summary": {"signals": 3, "ideas": 2, "top_ideas": [{"rank": 1, "title": "Idea", "score": 7.5}],
                      "extra": "dropped"}})
''')


def drain(q: queue.Queue, until=None, timeout: float = 8.0) -> list[dict]:
    out: list[dict] = []
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            out.append(q.get(timeout=0.05))
        except queue.Empty:
            pass
        if until is not None and any(until(e) for e in out):
            break
    return out


class FakeData:
    """Just enough of ThinkTankData for the run machinery: a folder with the stand-in run.py."""

    def __init__(self, root: Path, holder: dict | None = None):
        self.root = root
        self.available = True
        self.error = ""
        self._holder = holder
        (root / "run.py").write_text(FAKE_RUN)

    def python(self) -> Path:
        return Path(sys.executable)

    def holder(self):
        return self._holder


class FakeCouncilData:
    """Just enough of ThinkTankData for the council child machinery: a folder with the stand-in council."""

    def __init__(self, root: Path, holder: dict | None = None):
        self.root = root
        self.available = True
        self.error = ""
        self._holder = holder
        (root / "run.py").write_text(FAKE_COUNCIL)

    def python(self) -> Path:
        return Path(sys.executable)

    def council_holder(self):
        return self._holder


class Runs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.hub = EventHub()
        self.q = self.hub.subscribe()
        self.brain: list[dict] = []
        self.tt = tc.ThinkTankController(self.hub, FakeData(self.root), report=self.brain.extend)

    def tearDown(self):
        self.tt.close()
        self.tmp.cleanup()

    def events(self, until, timeout=10.0):
        return [e for e in drain(self.q, until, timeout) if e.get("type") == "thinktank_event"]

    def test_a_run_reports_and_finishes(self):
        res = self.tt.start("quick farming")
        self.assertTrue(res["started"] and res["live"]["running"])
        evs = self.events(lambda e: e.get("kind") == "exit")
        kinds = [e["kind"] for e in evs]
        for k in ("launch", "created", "start", "stage", "log", "progress", "done", "exit"):
            self.assertIn(k, kinds)
        self.assertNotIn("bogus", kinds)
        self.assertFalse(any("secret" in json.dumps(e) for e in evs), "unknown events are dropped")
        log = next(e for e in evs if e["kind"] == "log")["entry"]
        self.assertEqual(log["level"], "info", "unknown levels become info")
        self.assertLessEqual(len(log["message"]), 600)
        self.assertNotIn("\x07", log["message"], "control characters are removed")
        live = self.tt.live()
        self.assertFalse(live["running"])
        self.assertEqual((live["status"], live["run_id"], live["progress"]), ("completed", "r-fake", 100))
        self.assertEqual(live["summary"]["top_ideas"], [{"rank": 1, "title": "Idea", "score": 7.5}])
        self.assertNotIn("extra", live["summary"])
        done = next(e for e in evs if e["kind"] == "done")
        self.assertEqual(len(done["notes"]), 10, "notes are capped")
        argv = json.loads((self.root / "argv.json").read_text())
        self.assertEqual(argv["argv"], ["--industry", "quick farming", "--events", "--origin", "Cerys Desktop"])
        self.assertTrue(set(argv["env"]) <= set(tc._child_env()) | {"PWD", "LC_CTYPE", "SHLVL", "_"},
                        f"the run gets a small environment: {argv['env']}")
        self.assertEqual([(b["kind"], b["phase"], b["name"]) for b in self.brain],
                         [("tool", "start", "web_search"), ("tool", "done", "web_search")],
                         "the Brain sees web lookups while it researches, kinds only")

    def test_progress_only_goes_up(self):
        self.tt.start("quick farming")
        evs = self.events(lambda e: e.get("kind") == "exit")
        progress = [e["progress"] for e in evs if e["kind"] == "progress"]
        self.assertEqual(progress, sorted(progress))

    def test_stop_ends_it_cleanly(self):
        self.tt.start("slow farming")
        self.events(lambda e: e.get("kind") == "progress")
        res = self.tt.stop()
        self.assertTrue(res["stopping"])
        evs = self.events(lambda e: e.get("kind") == "exit")
        self.assertIn("stopping", [e["kind"] for e in evs])
        self.assertEqual(self.tt.live()["status"], "partial", "a stopped run still finishes with a partial report")
        self.assertFalse(self.tt.live()["running"])

    def test_one_run_at_a_time(self):
        self.tt.start("slow farming")
        with self.assertRaises(ValueError):
            self.tt.start("medical")
        self.tt.stop()
        self.events(lambda e: e.get("kind") == "exit")

    def test_a_run_going_elsewhere_blocks_a_start(self):
        tt = tc.ThinkTankController(self.hub, FakeData(self.root, holder={"run_id": "r1", "where": "the dashboard",
                                                                          "industry": "farming"}))
        with self.assertRaises(ValueError) as err:
            tt.start("medical")
        self.assertIn("the dashboard", str(err.exception))

    def test_a_crash_is_reported(self):
        self.tt.start("crash farming")
        evs = self.events(lambda e: e.get("kind") == "exit")
        ex = next(e for e in evs if e["kind"] == "exit")
        self.assertEqual(ex["status"], "failed")
        self.assertIn("something broke", ex["error"])
        self.assertEqual(self.brain[-1]["phase"], "done", "the Brain's web light goes out")

    def test_busy_is_reported(self):
        self.tt.start("busy farming")
        evs = self.events(lambda e: e.get("kind") == "exit")
        self.assertIn("busy", [e["kind"] for e in evs])
        self.assertIn("already in progress", self.tt.live()["error"])

    def test_a_stubborn_run_is_killed_after_the_grace(self):
        saved, tc.STOP_GRACE_S = tc.STOP_GRACE_S, 0.6
        try:
            self.tt.start("stubborn farming")
            self.events(lambda e: e.get("kind") == "progress")
            self.tt.stop()
            evs = self.events(lambda e: e.get("kind") == "exit", timeout=10)
            ex = next(e for e in evs if e["kind"] == "exit")
            self.assertEqual(ex["status"], "stopped")
        finally:
            tc.STOP_GRACE_S = saved

    def test_industry_is_checked(self):
        for bad in ("", "x", "a" * 101, None):
            with self.assertRaises(ValueError):
                self.tt.start(bad)
        self.assertEqual(tc.clean_industry("  dev\x00 tooling\n "), "dev tooling")

    def test_stop_without_a_run(self):
        self.assertFalse(self.tt.stop()["stopping"])

    def test_close_without_use_loads_nothing(self):
        tt = tc.ThinkTankController(self.hub)
        tt.close()
        self.assertIsNone(tt._data, "closing an unused tab doesn't load the think-tank")


class AskChild(unittest.TestCase):
    """A question, with a stand-in `run.py ask`: their words stay off the command line, and only the searches they say yes to go back."""

    setUp = Runs.setUp

    def ask(self, **more):
        self.tt.ask("How do I come out of this with Marcus?", **more)
        events = drain(self.q, lambda e: e.get("kind") == "search_request")
        request = next(e["request"] for e in events if e.get("kind") == "search_request")
        return request

    def finish(self):
        drain(self.q, lambda e: e.get("kind") == "exit")
        return json.loads((self.root / "said.json").read_text())

    def test_the_question_and_the_yes(self):
        rows = []
        with unittest.mock.patch.object(tc.egress, "try_record", lambda **row: rows.append(row) or True):
            request = self.ask(kind="scenario", limits=" no money ")
            self.assertEqual(request, {"id": 1, "why": "facts", "searches": [{"q": "general facts", "flags": []}, {"q": "about Marcus", "flags": ["Marcus"]}]})
            self.assertEqual(self.tt.live()["search_request"], request)
            for bad in ("general facts", [1], None):
                with self.assertRaises(ValueError):
                    self.tt.answer_search(1, bad)
            with self.assertRaises(ValueError):
                self.tt.answer_search(2, ["general facts"])
            self.assertEqual(self.tt.answer_search(1, ["  general   facts ", "", "x"])["sent"], 1)
            with self.assertRaises(ValueError):
                self.tt.answer_search(1, ["again"])
            got = self.finish()
        self.assertEqual(got["said"], {"cmd": "search", "id": 1, "queries": ["general facts"]})
        self.assertEqual(got["told"], {"question": "How do I come out of this with Marcus?", "kind": "scenario", "limits": "no money"})
        self.assertNotIn("Marcus", (self.root / "argv.json").read_text())
        self.assertIn("process:think-tank", [r["destination"] for r in rows])
        live = self.tt.live()
        self.assertEqual((live["status"], live["kind"], live["search_request"], live["summary"]["answer"]), ("completed", "ask", None, "Do it."))

    def test_a_no_sends_nothing_and_logs_no_search(self):
        rows = []
        with unittest.mock.patch.object(tc.egress, "try_record", lambda **row: rows.append(row) or True):
            self.ask()
            self.tt.answer_search(1, [])
            self.assertEqual(self.finish()["said"]["queries"], [])
        self.assertNotIn("process:think-tank", [r["destination"] for r in rows])

    def test_the_council_takes_over_when_asked_to(self):
        with unittest.mock.patch.object(self.tt, "council_start") as convene:
            self.ask(debate=True)
            self.tt.answer_search(1, [])
            self.finish()
            convene.assert_called_once_with(run_id="r-ask")
            convene.reset_mock()
            self.ask()
            self.tt.answer_search(1, [])
            self.finish()
            convene.assert_not_called()

    def test_what_isnt_a_question(self):
        for bad in ("", "hi", None, "x" * 7000):
            with self.assertRaises(ValueError):
                self.tt.ask(bad)
        self.assertFalse(self.tt.live()["running"])


class Inputs(unittest.TestCase):
    def setUp(self):
        self.tt = tc.ThinkTankController(EventHub(), demo=True)

    def test_feedback_is_checked(self):
        idea = self.tt.ideas()["ideas"][0]["id"]
        for rating, notes in ((0, ""), (6, ""), ("x", ""), (None, ""), (None, "   ")):
            with self.assertRaises(ValueError):
                self.tt.feedback(idea, rating, notes)
        with self.assertRaises(ValueError):
            self.tt.feedback("nope", 3, "")
        res = self.tt.feedback(idea, 4, "  good\x00  one ")
        self.assertEqual((res["feedback"]["rating"], res["feedback"]["notes"]), (4, "good one"))

    def test_settings_and_keys_are_checked(self):
        with self.assertRaises(ValueError):
            self.tt.save_settings("provider=cerys")
        with self.assertRaises(ValueError):
            self.tt.save_settings({"run": {"industries": ["x" * 100] * 1000}})
        with self.assertRaises(ValueError):
            self.tt.set_key("home_dir", "x")
        with self.assertRaises(ValueError):
            self.tt.set_key("api_key", "a\nb")
        self.assertTrue(self.tt.set_key("api_key", "sk-test")["secrets_status"]["api_key_set"])

    def test_delete_is_checked_and_takes_the_item(self):
        for what, item in (("nope", 1), ("idea", "x"), ("run", ""), ("run", "../x")):
            with self.assertRaises(ValueError):
                self.tt.delete(what, item)
        idea = self.tt.ideas()["ideas"][0]["id"]
        self.assertTrue(self.tt.delete("idea", idea)["ok"])
        self.assertNotIn(idea, [i["id"] for i in self.tt.ideas()["ideas"]])
        with self.assertRaises(ValueError):
            self.tt.delete("idea", idea)
        run = self.tt.runs()["runs"][0]["id"]
        self.assertTrue(self.tt.delete("run", run)["ok"])
        self.assertEqual(self.tt.ideas(run)["ideas"], [], "a run's ideas go with it")
        self.assertNotIn(run, [r["id"] for r in self.tt.runs()["runs"]])

    def test_a_going_run_cant_be_deleted(self):
        run = self.tt.runs()["runs"][0]["id"]
        with self.tt._lock:
            self.tt._live.update(running=True, run_id=run)
        with self.assertRaises(ValueError):
            self.tt.delete("run", run)

    def test_run_needs_an_id(self):
        with self.assertRaises(ValueError):
            self.tt.run("")
        with self.assertRaises(ValueError):
            self.tt.run("no-such-run")


class CouncilDemo(unittest.TestCase):
    """The Council through the controller with the made-up DemoCouncil (the same event path as the child)."""

    def setUp(self):
        self.hub = EventHub()
        self.q = self.hub.subscribe()
        self.tt = tc.ThinkTankController(self.hub, demo=True)
        self.tt.council_demo_word_s = 0.0

    def tearDown(self):
        self.tt.close()

    def events(self, until, timeout=10.0):
        return [e for e in drain(self.q, until, timeout) if e.get("type") == "thinktank_council"]

    def test_a_whole_council_and_its_record(self):
        res = self.tt.council_start(motion="Build a tool library for the street")
        self.assertTrue(res["started"])
        evs = self.events(lambda e: e.get("event") == "exit")
        kinds = [e["event"] for e in evs]
        for kind in ("launch", "created", "phase", "turn", "delta", "line", "usage", "verdict", "done", "exit"):
            self.assertIn(kind, kinds)
        live = self.tt.council_live()
        self.assertFalse(live["running"])
        self.assertEqual((live["status"], live["verdict"]["verdict"]), ("completed", "amend"))
        self.assertEqual([s["key"] for s in live["seats"]], ["champion", "advocate", "scribe"])
        self.assertTrue(live["lines"])
        self.assertEqual([l["seq"] for l in live["lines"]], sorted(l["seq"] for l in live["lines"]))
        page = self.tt.council_page()
        self.assertEqual([s["key"] for s in page["meta"]["seats"]], ["champion", "advocate", "pragmatist", "scribe"])
        self.assertIn("same model", page["meta"]["warning"])
        self.assertEqual(page["meta"]["defaults"]["rounds"], 2)
        self.assertEqual(len(page["councils"]), 1)
        cid = page["councils"][0]["id"]
        self.assertEqual(page["councils"][0]["verdict"], "amend")
        detail = self.tt.council_get(cid)["council"]
        self.assertEqual(detail["lines"][0]["speaker"], "champion")
        self.assertIn("**Champion**", detail["transcript"])
        self.assertIn("## Verdict", detail["transcript"])
        self.assertEqual(self.tt.overview()["stats"]["councils"], 1)
        with self.assertRaises(ValueError):
            self.tt.council_get("not-a-council")
        self.assertNotIn("brief", page["councils"][0])

    def test_a_council_on_an_idea_marks_the_idea(self):
        idea = self.tt.ideas()["ideas"][0]
        self.tt.council_start(idea_id=idea["id"])
        self.events(lambda e: e.get("event") == "exit")
        live = self.tt.council_live()
        self.assertEqual(live["idea_id"], idea["id"])
        updated = next(i for i in self.tt.ideas()["ideas"] if i["id"] == idea["id"])
        self.assertEqual(updated["council"]["verdict"], "amend")
        self.assertTrue(updated["council"]["headline"])
        detail = self.tt.council_get(updated["council"]["id"])["council"]
        self.assertEqual(detail["idea_title"], idea["title"])

    def test_gavel_address_resume_and_adjourn(self):
        self.tt.council_demo_word_s = 0.02
        self.tt.council_start(motion="A tool library for the street", constraint="Keep it under two weeks")
        evs = self.events(lambda e: e.get("event") == "turn", 5)
        self.assertTrue(any(e["event"] == "turn" for e in evs))
        self.tt.council_command("gavel")
        evs = self.events(lambda e: e.get("event") == "gavel", 5)
        self.assertTrue(any(e["event"] == "gavel" for e in evs))
        self.assertTrue(self.tt.council_live()["paused"])
        self.tt.council_command("address", "advocate", "It's free for the first year.")
        evs = self.events(lambda e: e.get("event") == "line" and e.get("speaker") == "owner", 5)
        owner = next(e for e in evs if e.get("event") == "line" and e.get("speaker") == "owner")
        self.assertEqual((owner["addressed"], owner["text"]), ("advocate", "It's free for the first year."))
        self.assertTrue(self.tt.council_live()["paused"], "addressing keeps the floor until resume")
        self.tt.council_command("resume")
        evs = self.events(lambda e: e.get("event") == "resumed", 5)
        self.assertTrue(any(e["event"] == "resumed" for e in evs))
        self.assertFalse(self.tt.council_live()["paused"])
        self.tt.council_command("adjourn")
        evs = self.events(lambda e: e.get("event") == "exit", 10)
        ex = next(e for e in evs if e.get("event") == "exit")
        self.assertEqual(ex["status"], "adjourned")
        live = self.tt.council_live()
        self.assertIsNotNone(live["verdict"])
        self.assertFalse(live["paused"])
        self.assertIn("Adjourned by you", " ".join(live["notes"]))
        detail = self.tt.council_get(live["council_id"])["council"]
        owners = [l for l in detail["lines"] if l["speaker"] == "owner"]
        self.assertTrue(any(l["addressed"] == "advocate" and l["text"] == "It's free for the first year."
                            for l in owners))
        self.assertTrue(any(l["addressed"] == "all" and l["text"] == "Keep it under two weeks" for l in owners))
        with self.assertRaises(ValueError):
            self.tt.council_command("gavel")

    def test_stop_ends_without_a_verdict(self):
        self.tt.council_demo_word_s = 0.01
        self.tt.council_start(motion="A tool library for the street")
        self.events(lambda e: e.get("event") == "created", 5)
        self.tt.council_command("stop")
        evs = self.events(lambda e: e.get("event") == "exit", 10)
        ex = next(e for e in evs if e.get("event") == "exit")
        self.assertEqual(ex["status"], "stopped")
        live = self.tt.council_live()
        self.assertIsNone(live["verdict"])
        self.assertIn("Stopped by you", " ".join(live["notes"]))
        detail = self.tt.council_get(live["council_id"])["council"]
        self.assertEqual(detail["status"], "stopped")
        self.assertIsNone(detail["verdict_detail"])

    def test_one_at_a_time_and_input_checks(self):
        self.tt.council_demo_word_s = 0.02
        self.tt.council_start(motion="A tool library for the street")
        self.events(lambda e: e.get("event") == "created", 5)
        with self.assertRaises(ValueError) as err:
            self.tt.council_start(motion="Another motion altogether")
        self.assertIn("already in session", str(err.exception))
        live = self.tt.council_live()
        with self.assertRaises(ValueError):
            self.tt.delete("council", live["council_id"])
        self.tt.council_command("stop")
        self.events(lambda e: e.get("event") == "exit", 10)
        self.assertTrue(self.tt.delete("council", live["council_id"])["ok"])
        with self.assertRaises(ValueError):
            self.tt.delete("council", live["council_id"])
        for bad in ("short", "x" * 4001, None):
            with self.assertRaises(ValueError):
                self.tt.council_start(motion=bad)
        with self.assertRaises(ValueError):
            self.tt.council_start(idea_id=1, motion="Both at once here")
        with self.assertRaises(ValueError):
            self.tt.council_start(motion="A tool library for the street", rounds=5)
        with self.assertRaises(ValueError):
            self.tt.council_start(motion="A tool library for the street", constraint="x" * 601)
        with self.assertRaises(ValueError):
            self.tt.council_command("dance")
        with self.assertRaises(ValueError):
            self.tt.council_command("address", "nobody", "hello")
        with self.assertRaises(ValueError):
            self.tt.council_settings({})
        with self.assertRaises(ValueError):
            self.tt.council_settings({"nope": 1})
        with self.assertRaises(ValueError):
            self.tt.council_settings({"seat_models": {"nobody": "m"}})
        with self.assertRaises(ValueError):
            self.tt.council_settings({"seat_providers": ["cerys"]})
        with self.assertRaises(ValueError):
            self.tt.council_settings({"seat_models": {"advocate": "x" * 20000}})

    def test_settings_save_clamps_and_changes_the_routes(self):
        res = self.tt.council_settings({
            "rounds": 9, "pragmatist": True, "words_per_turn": 5, "max_llm_calls": 1, "max_tokens": 1,
            "seat_providers": {"advocate": "api"}, "seat_models": {"advocate": "big-model"},
            "seat_temperatures": {"advocate": 9},
        })
        saved = res["council"]
        self.assertEqual((saved["rounds"], saved["words_per_turn"], saved["max_llm_calls"], saved["max_tokens"]),
                         (4, 30, 6, 5000))
        self.assertTrue(saved["pragmatist"])
        self.assertEqual(saved["seat_temperatures"]["advocate"], 1.5)
        self.assertEqual(res["meta"]["defaults"]["rounds"], 4)
        advocate = next(s for s in res["meta"]["seats"] if s["key"] == "advocate")
        self.assertEqual((advocate["provider"], advocate["model"]), ("api", "big-model"))
        self.assertEqual(res["meta"]["warning"], "", "different models remove the same-model warning")
        # the saved settings are used by the next council's options
        self.tt.council_demo_word_s = 0.0
        self.tt.council_start(motion="A tool library for the street")
        self.events(lambda e: e.get("event") == "exit")
        self.assertEqual(self.tt.council_live()["rounds"], 4)
        self.assertEqual(len(self.tt.council_live()["seats"]), 4, "the Pragmatist is seated")


class CouncilChild(unittest.TestCase):
    """The real child-process path with a stand-in `run.py council --events --from-stdin`."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.hub = EventHub()
        self.q = self.hub.subscribe()
        self.tt = tc.ThinkTankController(self.hub, FakeCouncilData(self.root))

    def tearDown(self):
        self.tt.close()
        self.tmp.cleanup()

    def events(self, until, timeout=10.0):
        return [e for e in drain(self.q, until, timeout) if e.get("type") == "thinktank_council"]

    def test_streams_and_keeps_the_motion_off_the_command_line(self):
        self.tt.council_start(motion="A private auto motion about a tool library", constraint="Keep it small")
        evs = self.events(lambda e: e.get("event") == "exit")
        kinds = [e["event"] for e in evs]
        for kind in ("launch", "created", "phase", "turn", "delta", "line", "usage", "verdict", "done", "exit"):
            self.assertIn(kind, kinds)
        self.assertNotIn("bogus", kinds)
        self.assertFalse(any("secret" in json.dumps(e) for e in evs), "unknown events are dropped")
        live = self.tt.council_live()
        self.assertEqual((live["status"], live["verdict"]["verdict"]), ("completed", "adopt"))
        self.assertEqual((live["usage"]["calls"], live["usage"]["tokens"]), (2, 200))
        self.assertEqual([l["text"] for l in live["lines"] if l["speaker"] == "owner"], ["Keep it small"])
        self.assertEqual([l["text"] for l in live["lines"] if l["speaker"] == "champion"], ["Hello world"])
        argv = json.loads((self.root / "council_argv.json").read_text())
        self.assertEqual(argv["argv"], ["council", "--events", "--origin", "Cerys Desktop", "--from-stdin"])
        self.assertNotIn("A private auto motion about a tool library", json.dumps(argv["argv"]))
        self.assertNotIn("Keep it small", json.dumps(argv["argv"]))
        self.assertTrue(set(argv["env"]) <= set(tc._child_env()) | {"PWD", "LC_CTYPE", "SHLVL", "_"},
                        f"the council gets a small environment: {argv['env']}")
        first = json.loads((self.root / "council_stdin.json").read_text())
        self.assertEqual(first, {"motion": "A private auto motion about a tool library", "constraint": "Keep it small"})

    def test_an_idea_goes_in_the_arguments_and_the_constraint_on_stdin(self):
        self.tt.council_start(idea_id=12, constraint="Keep it small")
        self.events(lambda e: e.get("event") == "created", 5)
        argv = json.loads((self.root / "council_argv.json").read_text())["argv"]
        self.assertEqual(argv, ["council", "--events", "--origin", "Cerys Desktop", "--from-stdin", "--idea", "12"])
        first = json.loads((self.root / "council_stdin.json").read_text())
        self.assertEqual(first, {"constraint": "Keep it small"})
        self.tt.council_command("stop")
        evs = self.events(lambda e: e.get("event") == "exit", 10)
        self.assertEqual(next(e for e in evs if e.get("event") == "exit")["status"], "stopped")

    def test_gavel_commands_are_written_to_stdin(self):
        self.tt.council_start(motion="hold the floor")
        self.events(lambda e: e.get("event") == "line" and e.get("speaker") == "champion", 5)
        self.tt.council_command("gavel")
        self.events(lambda e: e.get("event") == "gavel", 5)
        self.tt.council_command("address", "advocate", "It's free.")
        evs = self.events(lambda e: e.get("event") == "line" and e.get("speaker") == "owner", 5)
        self.assertTrue(any(e.get("speaker") == "owner" and e.get("addressed") == "advocate" for e in evs))
        self.tt.council_command("resume")
        self.events(lambda e: e.get("event") == "resumed", 5)
        self.tt.council_command("stop")
        self.events(lambda e: e.get("event") == "exit", 10)
        self.assertEqual(self.tt.council_live()["status"], "stopped")
        cmds = [json.loads(line) for line in (self.root / "council_cmds.jsonl").read_text().splitlines()]
        self.assertEqual([c["cmd"] for c in cmds], ["gavel", "address", "resume", "stop"])
        self.assertEqual((cmds[1]["to"], cmds[1]["text"]), ("advocate", "It's free."))

    def test_a_crash_is_reported(self):
        self.tt.council_start(motion="crash now")
        evs = self.events(lambda e: e.get("event") == "exit")
        ex = next(e for e in evs if e.get("event") == "exit")
        self.assertEqual(ex["status"], "failed")
        self.assertIn("the council exploded", ex["error"])
        self.assertFalse(self.tt.council_live()["running"])

    def test_close_stops_the_child(self):
        self.tt.council_start(motion="slow motion")
        self.events(lambda e: e.get("event") == "created", 5)
        self.tt.close()
        end = time.monotonic() + 6
        while self.tt.council_live()["running"] and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(self.tt.council_live()["running"], "closing stops a council")
        self.assertEqual(self.tt.council_live()["status"], "stopped")

    def test_a_council_elsewhere_blocks_a_start(self):
        tt = tc.ThinkTankController(self.hub, FakeCouncilData(
            self.root, holder={"run_id": "c-other", "industry": "a motion", "where": "the terminal"}))
        try:
            with self.assertRaises(ValueError) as err:
                tt.council_start(motion="A tool library for the street")
            self.assertIn("the terminal", str(err.exception))
        finally:
            tt.close()


class Demo(unittest.TestCase):
    def test_demo_walks_a_run_and_adds_it(self):
        hub = EventHub()
        q = hub.subscribe()
        tt = tc.ThinkTankController(hub, demo=True)
        before = tt.overview()["stats"]["runs"]
        tt.start("demo farming")
        evs = [e for e in drain(q, lambda e: e.get("kind") == "exit", 15) if e.get("type") == "thinktank_event"]
        self.assertEqual(evs[-1]["kind"], "exit")
        self.assertEqual(evs[-1]["status"], "completed")
        self.assertEqual(tt.overview()["stats"]["runs"], before + 1)
        self.assertTrue(tt.test()["ok"])

    def test_demo_question(self):
        hub = EventHub()
        q = hub.subscribe()
        tt = tc.ThinkTankController(hub, demo=True)
        tt.ask("How do I come out of this?", debate=False)
        drain(q, lambda e: e.get("kind") == "search_request")
        tt.answer_search(1, ["how tenants document ignored repairs"])
        done = [e for e in drain(q, lambda e: e.get("kind") == "exit") if e.get("kind") == "exit"][0]
        run = tt.run(done["run_id"])["run"]
        self.assertEqual((run["kind"], run["ask"]["searches"]), ("ask", ["how tenants document ignored repairs"]))
        self.assertTrue(run["ideas"][0]["details"]["steps"])

    def test_demo_stop(self):
        hub = EventHub()
        q = hub.subscribe()
        tt = tc.ThinkTankController(hub, demo=True)
        tt.start("demo farming")
        drain(q, lambda e: e.get("kind") == "stage", 5)
        tt.stop()
        evs = [e for e in drain(q, lambda e: e.get("kind") == "exit", 15) if e.get("type") == "thinktank_event"]
        self.assertEqual(evs[-1]["status"], "partial")


@unittest.skipUnless(HAVE_THINKTANK, "the think-tank isn't installed here")
class RealData(unittest.TestCase):
    """The read model over the real think-tank code, in a throwaway data folder."""

    @classmethod
    def setUpClass(cls):
        cls.data = tc.ThinkTankData(REAL_ROOT)
        mods = cls.data.mods()
        cls.mods = mods
        db = Path(mods["store"].DB_PATH).resolve()
        assert Path(_TMP.name).resolve() in db.parents, f"tests must not use the real data ({db})"
        store = mods["store"]
        store.create_run("r-test", "farming", "cerys", {"judge": {"provider": "cerys", "model": "cerys"}})
        store.update_run("r-test", status="completed", stage="done", progress=100, raw_json="data/runs/r-test.json",
                         summary={"signals": 1, "ideas": 1, "top_ideas": [{"rank": 1, "title": "T", "score": 7}]})
        cls.idea = store.add_idea("r-test", {"id": "I1", "rank": 1, "title": "Water-report autopilot",
                                             "problem": "p", "who_has_it": "w", "status": "top",
                                             "scores": {"timing": 8}, "critic": {"verdict": "keep"}})
        store.add_signal("r-test", {"id": "S1", "title": "Seasonal crews shrinking", "kind": "leading"})
        store.add_prediction("r-test", {"id": "P1", "what_breaks": "x", "confidence": 0.6})

    def setUp(self):
        self.tt = tc.ThinkTankController(EventHub(), self.data)

    def test_overview_and_reads(self):
        ov = self.tt.overview()
        self.assertTrue(ov["available"])
        self.assertGreaterEqual(ov["stats"]["runs"], 1)
        self.assertIn("judge", ov["routes"])
        run = self.tt.run("r-test")["run"]
        self.assertNotIn("raw_json", run, "the raw run file's path stays out of the UI")
        self.assertEqual(run["summary"]["top_ideas"][0]["title"], "T")
        self.assertEqual(run["ideas"][0]["title"], "Water-report autopilot")
        self.assertEqual(len(self.tt.ideas("r-test")["ideas"]), 1)
        self.assertGreaterEqual(len(self.tt.signals()["signals"]), 1)
        self.assertGreaterEqual(len(self.tt.predictions()["predictions"]), 1)

    def test_feedback_is_saved(self):
        res = self.tt.feedback(self.idea, 5, "build it")
        self.assertEqual(res["all_feedback"][0]["rating"], 5)

    def test_settings_round_trip_and_keys_stay_secret(self):
        cfg = self.tt.settings()["config"]
        cfg["provider"] = "cerys"
        cfg["search"]["max_pages"] = 6
        saved = self.tt.save_settings(cfg)["config"]
        self.assertEqual((saved["provider"], saved["search"]["max_pages"]), ("cerys", 6))
        status = self.tt.set_key("api_key", "sk-very-secret-value")["secrets_status"]
        self.assertTrue(status["api_key_set"])
        blob = json.dumps(self.tt.settings()) + json.dumps(self.tt.overview())
        self.assertNotIn("sk-very-secret-value", blob, "keys are write-only")
        secrets = Path(self.mods["config"].SECRETS_PATH)
        self.assertEqual(stat.S_IMODE(secrets.stat().st_mode), 0o600)
        self.tt.set_key("api_key", "")
        self.assertFalse(self.tt.settings()["config"]["secrets_status"]["api_key_set"], "an empty key clears it")

    def test_a_run_elsewhere_shows_up(self):
        env = {**os.environ}
        code = ("import time; from thinktank import runlock\n"
                "with runlock.hold('r-other', 'medical', 'the dashboard'):\n"
                "    print('held', flush=True); time.sleep(30)\n")
        child = subprocess.Popen([sys.executable, "-c", code], cwd=REAL_ROOT, env=env, stdout=subprocess.PIPE,
                                 text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "held")
            ov = self.tt.overview()
            self.assertEqual(ov["elsewhere"], {"run_id": "r-other", "industry": "medical", "where": "the dashboard"})
            with self.assertRaises(ValueError):
                self.tt.start("farming")
        finally:
            child.kill()
            child.wait()
            child.stdout.close()
        self.assertIsNone(self.tt.overview()["elsewhere"])

    def test_council_meta_settings_and_record_reads(self):
        page = self.tt.council_page()
        meta = page["meta"]
        self.assertEqual([s["key"] for s in meta["seats"]], ["champion", "advocate", "pragmatist", "scribe"])
        self.assertIn("same model", meta["warning"])
        self.assertEqual(meta["defaults"]["rounds"], 2)
        saved = self.tt.council_settings({
            "rounds": 3, "pragmatist": True, "words_per_turn": 60,
            "seat_providers": {"advocate": "api"}, "seat_models": {"advocate": "critic-model"},
            "seat_temperatures": {"advocate": 0.7},
        })
        self.assertEqual(saved["council"]["rounds"], 3)
        self.assertEqual(saved["meta"]["defaults"]["pragmatist"], True)
        advocate = next(s for s in saved["meta"]["seats"] if s["key"] == "advocate")
        self.assertEqual((advocate["provider"], advocate["model"], advocate["temperature"]),
                         ("api", "critic-model", 0.7))
        self.assertEqual(saved["meta"]["warning"], "")
        self.assertNotIn("sk-", json.dumps(saved))
        with self.assertRaises(ValueError):
            self.tt.council_get("20260101-000000-c0000")


class Gateway(unittest.TestCase):
    def test_commands_are_allowlisted(self):
        for name in ("overview", "runs", "run", "ideas", "signals", "predictions", "feedback", "start", "stop",
                     "settings", "settings_set", "key_set", "test",
                     "council", "council_get", "council_start", "council_cmd", "council_settings_set"):
            self.assertIn(f"thinktank_{name}", ALLOWED_COMMANDS)

    def test_dispatch_and_lock(self):
        hub = EventHub()
        tt = tc.ThinkTankController(hub, demo=True)
        host = SessionHost(FakeSession(), hub, thinktank=tt)
        self.assertTrue(dispatch_command(host, {"type": "thinktank_overview"})["available"])
        self.assertTrue(dispatch_command(host, {"type": "thinktank_runs"})["runs"])
        with self.assertRaises(UnknownCommand):
            dispatch_command(host, {"type": "thinktank_rm_rf"})
        dispatch_command(host, {"type": "thinktank_start", "industry": "demo farming"})
        self.assertTrue(tt.live()["running"])
        host.lock()
        end = time.monotonic() + 10
        while tt.live()["running"] and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(tt.live()["running"], "locking stops a run")
        self.assertEqual(tt.live()["status"], "partial", "and it keeps its partial report")

    def test_demo_host_uses_demo_data(self):
        _gate, host, _adapter = build_host(demo=True)
        try:
            self.assertTrue(host.thinktank.demo)
            self.assertIsInstance(host.thinktank.data, tc.DemoThinkTank)
        finally:
            host.close()

    def test_council_commands_dispatch_and_delete(self):
        hub = EventHub()
        tt = tc.ThinkTankController(hub, demo=True)
        tt.council_demo_word_s = 0.0
        host = SessionHost(FakeSession(), hub, thinktank=tt)
        page = dispatch_command(host, {"type": "thinktank_council"})
        self.assertEqual(len(page["meta"]["seats"]), 4)
        self.assertEqual(page["councils"], [])
        with self.assertRaises(UnknownCommand):
            dispatch_command(host, {"type": "thinktank_council_nope"})
        res = dispatch_command(host, {"type": "thinktank_council_start",
                                            "motion": "Build a tool library for the street", "rounds": 1})
        self.assertTrue(res["started"])
        end = time.monotonic() + 10
        while tt.council_live()["running"] and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse(tt.council_live()["running"])
        cid = tt.council_live()["council_id"]
        detail = dispatch_command(host, {"type": "thinktank_council_get", "id": cid})
        self.assertEqual(detail["council"]["status"], "completed")
        with self.assertRaises(ValueError):
            dispatch_command(host, {"type": "data_delete", "what": "thinktank_council",
                                          "id": cid, "confirm": False})
        dispatch_command(host, {"type": "data_delete", "what": "thinktank_council",
                                      "id": cid, "confirm": True})
        self.assertEqual(dispatch_command(host, {"type": "thinktank_council"})["councils"], [])
        saved = dispatch_command(host, {"type": "thinktank_council_settings_set",
                                              "council": {"rounds": 3}})
        self.assertEqual(saved["council"]["rounds"], 3)


def tearDownModule():
    _TMP.cleanup()


if __name__ == "__main__":
    unittest.main()
