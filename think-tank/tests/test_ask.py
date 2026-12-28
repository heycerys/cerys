"""Ask (thinktank/ask.py), what it knows (knowledge.py), and what may leave this computer (privacy.py). No network, no model."""

from __future__ import annotations

import copy
import io
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import run as cli                                              # noqa: E402
from test_core import TempProjectMixin                         # noqa: E402
from thinktank import ask, config as cfgmod, council, knowledge, privacy, store   # noqa: E402
from thinktank.llm import LLMClient, LLMError                  # noqa: E402
from thinktank.pipeline import Pipeline                        # noqa: E402
from thinktank.search import SearchClient                      # noqa: E402

QUESTION = "My landlord Marcus wants me out by Friday and ignores the repairs. How do I come out on top?"
FRAME = {"kind": "scenario", "title": "Staying put", "goal": "Stay until it suits them", "winning": "The repairs are done and they choose when to go", "limits": ["No money"],
         "strengths": ["Eight months of lease"], "assumptions": ["They can make them leave"], "obvious": ["Write a letter"], "unknowns": ["What the lease says"], "people": [{"who": "Marcus", "wants": "more rent"}],
         "angles": [{"name": f"a lock keeper {n}", "sees": "timing"} for n in range(6)],
         "criteria": [{"name": "Holds up", "question": "Does it hold?", "weight": 3}, {"name": "Works!", "question": "?", "weight": 9}],
         "searches": ["repair rules for rented homes", "how cerys-desktop stores leases", "Marcus landlord complaints"]}


class FakeModel:
    """Answers by what it is asked for, and keeps every prompt."""

    def __init__(self, hard: bool = False):
        self.prompts: list[tuple[str, str]] = []
        self.effort, self.budget, self.calls_log, self.n, self.hard = "", None, [], 0, hard

    def chat_json(self, messages, role, validator=None, temperature=None, purpose="", retries=None, effort=""):
        text = messages[0]["content"]
        self.prompts.append((purpose, text))
        import re
        ids = list(dict.fromkeys(re.findall(r"^\[(I\d+)\]", text, re.M)))
        if purpose == "understand":
            data = copy.deepcopy(FRAME)
        elif purpose == "read the pages":
            data = {"facts": [{"fact": "Repairs must start within 14 days.", "source_ids": ["S1"]}, {"fact": "Made up", "source_ids": ["S99"]}]}
        elif purpose.startswith("think"):
            self.n += 1
            words = "alpha bravo carrot delta echo foxtrot golf hotel india juliet kilo lima mike november oscar papa quebec romeo".split()
            data = {"ideas": [{"title": f"{words[(self.n * 3 + k) % 18]} {self.n}{k} plan", "move": " ".join(f"{words[(self.n * 5 + k * 7 + j) % 18]}{self.n}{k}" for j in range(12)), "why": "it does",
                               "first_step": "ask", "check": ""} for k in range(3)]}
        elif purpose == "attack":
            bad = self.hard and self.n <= 6
            data = {"reviews": [{"id": i, "flaw": "too slow", "breaks": "No money" if n == 0 else "none", "wrong": "that form doesn't exist" if bad else "", "fix": "faster", "fresh": 7,
                                 "useful": 2 if bad else 8 - n} for n, i in enumerate(ids)]}
        elif purpose == "improve":
            data = {"ideas": [{"id": i, "title": f"Better plan {i[1:]}", "move": "A much better move, step by step.", "why": "yes", "steps": ["one", "two"], "risk": "r", "stop_if": "s", "check": ["c"]} for i in ids]
                    + [{"id": "NEW", "title": "Two in one go", "move": "Both of them at the same time, on one day.", "why": "yes", "steps": ["x"]}]}
        elif purpose.startswith("judge"):
            data = {"scores": [{"id": i, "really_works": 8 - n, "holds_up": 9 - n, "works": 5, "originality": 6, "because": "ok"} for n, i in enumerate(ids)]}
        elif purpose == "answer":
            data = {"answer": f"Start with {ids[0]}.", "pick": ids[0], "next": [f"Do [{ids[0]}]"], "plan_b": "wait", "avoid": ["shouting"], "find_out": ["the lease"], "sure": {"level": "Medium", "why": "x"}}
        else:
            raise AssertionError(purpose)
        return (validator(data) if validator else data), {}

    def usage_summary(self):
        return {"calls": len(self.prompts), "tokens": 0}

    def close(self):
        pass


def local(**search):
    cfg = copy.deepcopy(cfgmod.DEFAULT_CONFIG)
    cfg["search"].update(search)
    return cfg


class Case(TempProjectMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        store._INITIALIZED = False
        store.init_db()

    def ask(self, question=QUESTION, said=None, model=None, **kw):
        store.create_run("r1", ask.short(question), "cerys", {}, kind="ask")
        self.shown, self.sent, self.opened, self.events = [], [], [], []

        def approver(searches, why):
            self.shown += searches
            return said(searches) if said else []
        run = ask.Ask("r1", question, local(), {}, approver=approver, on_event=self.events.append, **kw)
        run.client.close()
        run.client = self.model = model or FakeModel()
        run.search._search = lambda q, n=None: self.sent.append(q) or [{"title": "Rules", "url": "https://example.org/rules", "snippet": "s"}]
        run.search._http = mock.Mock()
        real = run.search.fetch
        run.search.fetch = lambda url, **k: (run.gate.check_page(url), self.opened.append(url), {"ok": True, "url": url, "title": "Rules", "text": "Repairs must start within 14 days."})[-1]
        self.real_fetch = real
        return run, run.run()


class AskTest(Case):
    def test_a_question_from_start_to_finish(self):
        run, result = self.ask()
        self.assertEqual((result["status"], result["notes"]), ("completed", []))
        detail = store.get_run_detail("r1")
        self.assertEqual((detail["kind"], detail["ask"]["question"], detail["ask"]["frame"]["kind"]), ("ask", QUESTION, "scenario"))
        top = [i for i in detail["ideas"] if i["status"] == "top"]
        self.assertEqual([i["rank"] for i in top], list(range(1, len(top) + 1)))
        self.assertEqual(top, sorted(top, key=lambda i: -i["total_score"]))
        self.assertEqual(set(top[0]["scores"]), {"really_works", "holds_up", "works", "originality"})
        self.assertEqual(top[0]["details"]["steps"][0], top[0]["details"]["first_step"])
        self.assertTrue(any(i["title"] == "Two in one go" for i in detail["ideas"]), "the two best are joined into one more")
        self.assertNotRegex(json.dumps(detail["ask"]["answer"]), r"\bI\d+\b")            # an id means nothing to the owner
        self.assertEqual(detail["ask"]["answer"]["sure"], "medium")
        broke = [i for i in detail["ideas"] if i["critic"].get("breaks")]
        self.assertTrue(broke and all(i["status"] == "cut" for i in broke))
        report = (cfgmod.REPORTS_DIR / result["report_md"]).read_text()
        self.assertIn("nothing left this computer", report)
        self.assertEqual((cfgmod.REPORTS_DIR / result["report_md"]).stat().st_mode & 0o777, 0o600)

    def test_a_first_round_that_fails_teaches_the_second(self):
        run, result = self.ask(model=FakeModel(hard=True))
        second = [t for p, t in self.model.prompts if p.startswith("think")][6:]
        self.assertEqual(len(second), 3)
        self.assertTrue(all("that form doesn't exist" in t for t in second))
        self.assertGreaterEqual(result["summary"]["survivors"], 2)

    def test_it_judges_twice_in_turned_order(self):
        self.ask()
        import re
        looks = [re.findall(r"^\[(I\d+)\]", t, re.M) for p, t in self.model.prompts if p.startswith("judge")]
        self.assertEqual(looks[0], looks[1][::-1])

    def test_thinking_too_long_is_followed_by_a_direct_answer(self):
        class Slow(FakeModel):
            def chat_json(self, messages, role, effort="", **kw):
                if effort:
                    raise LLMError("her engine said 502")
                return super().chat_json(messages, role, **kw)
        self.assertEqual(self.ask(model=Slow())[1]["status"], "completed")

    def test_the_client_asks_once_when_it_was_thinking(self):
        client = LLMClient(local(), {})
        self.addCleanup(client.close)
        with mock.patch.object(client, "_call_cerys", side_effect=LLMError("failed (502)")) as call, mock.patch("time.sleep"):
            for effort, calls in (("low", 1), ("", 2)):
                call.reset_mock()
                with self.assertRaises(LLMError):
                    client.chat_json([{"role": "user", "content": "x"}], "judge", effort=effort, retries=0)
                self.assertEqual(call.call_count, calls)

    def test_earlier_ideas_arent_pitched_again(self):
        store.create_run("old", "rent", "cerys", {})
        iid = store.add_idea("old", {"title": "Repairs calendar for landlord trouble", "problem": "repairs", "solution": "x"})
        store.add_feedback(iid, 2, "")
        run, _ = self.ask()
        self.assertIn("Repairs calendar for landlord trouble (the owner rated it 2/5)", self.model.prompts[0][1])
        self.assertTrue(run._known_already("Repairs calendar for landlord trouble"))

    def test_a_stop_keeps_what_there_is(self):
        stop = threading.Event()
        store.create_run("r2", "q", "cerys", {}, kind="ask")
        run = ask.Ask("r2", QUESTION, local(), {}, stop=stop)
        run.client.close()
        run.client = FakeModel()
        stop.set()
        self.assertEqual(run.run()["status"], "partial")

    def test_what_isnt_a_question(self):
        for bad in ("", "hi", None, "x" * 7000):
            with self.assertRaises(ValueError):
                ask.Ask("r", bad, local(), {})


class PrivacyTest(Case):
    def test_it_refuses_a_model_somewhere_else_before_anything_else(self):
        for change in ({"provider": "api"}, {"role_providers": {**cfgmod.DEFAULT_CONFIG["role_providers"], "judge": "api"}},
                       {"cerys": {"base_url": "https://brain.example/v1", "key_file": ""}},
                       {"provider": "ollama", "ollama": {"base_url": "http://localhost:11434", "default_model": "big:120b-cloud"}},
                       {"provider": "ollama", "ollama": {"base_url": "http://192.0.2.7:11434", "default_model": "x"}}):
            cfg = {**local(), **change}
            with self.subTest(change), mock.patch.object(knowledge, "brief", side_effect=AssertionError("read")), self.assertRaises(ValueError) as caught:
                ask.Ask("r", "What should Cerys Desktop get next?", cfg, {})
            self.assertIn("stays on this computer", str(caught.exception))
        self.assertEqual(privacy.outside(local(), cfgmod.ROLE_KEYS, cfgmod.SEAT_KEYS), {})
        api_here = {**local(), "provider": "api", "api": {"base_url": "http://127.0.0.1:20128/v1", "default_model": "m"}}
        self.assertEqual(privacy.outside(api_here, cfgmod.ROLE_KEYS), {})

    def test_only_the_words_he_said_yes_to_go_out(self):
        self.ask(said=lambda s: [s[0]["q"] + " in general"])                       # they changed them
        self.assertEqual(self.sent, ["repair rules for rented homes in general"])
        self.assertEqual(self.opened, ["https://example.org/rules"])

    def test_no_yes_means_no_search(self):
        self.ask()
        self.assertEqual((self.sent, self.opened), ([], []))
        shown = {s["q"]: s["flags"] for s in self.shown}
        self.assertNotIn("how cerys-desktop stores leases", shown)                          # never even proposed
        self.assertEqual(shown["Marcus landlord complaints"], ["Marcus"])          # marked: a name from their own words
        store.create_run("r3", "q", "cerys", {}, kind="ask")
        run = ask.Ask("r3", QUESTION, local(), {})                                 # nobody there to ask
        run.client.close()
        run.client = FakeModel()
        run.search._search = lambda *a: self.fail("searched")
        self.assertEqual(run.run()["status"], "completed")

    def test_the_client_itself_refuses(self):
        gate = privacy.SearchGate()
        client = SearchClient(local(), {}, gate=gate)
        client._search = lambda q, n=None: [{"title": "t", "url": "https://example.org/a", "snippet": ""}]
        client._http = mock.Mock(stream=mock.Mock(side_effect=OSError("no network in tests")))
        gate.approve(["tomato blight"])
        for query in ("tomato blight my name", "tomato", "Tomato Blight"):
            with self.assertRaises(privacy.NotApproved):
                client.search(query)
        with self.assertRaises(privacy.NotApproved):
            client.fetch("https://example.org/a")
        client.search("tomato blight")
        with mock.patch("thinktank.guard.public_address", return_value="93.184.215.14"):
            self.assertIn("no network", client.fetch("https://example.org/a")["error"])
        with self.assertRaises(privacy.NotApproved):
            client.fetch("https://example.org/a?d=secret")

    def test_an_ordinary_run_asks_too(self):
        self.assertTrue(cfgmod._sanitize_loaded({"search": {"ask_first": None}})["search"]["ask_first"])
        run = Pipeline("r", "farming", local(), {})
        self.assertEqual(run._approved(["farming news"], "why"), [])
        with self.assertRaises(privacy.NotApproved):
            run.search.search("farming news")
        off = Pipeline("r", "farming", local(ask_first=False), {})
        self.assertEqual((off._approved(["farming news"], "why"), off.gate), (["farming news"], None))

    def test_an_ask_asks_even_when_runs_dont(self):
        run = ask.Ask("r", QUESTION, local(ask_first=False), {})
        self.assertIsNotNone(run.gate)

    def test_his_words_arent_in_the_lock_or_the_arguments(self):
        seen = {}
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps({"question": QUESTION}) + "\n")), mock.patch.object(sys, "stdout", out), \
                mock.patch.object(cli, "check_routes", return_value=""), mock.patch.object(cli, "_stop_on_signals", return_value=threading.Event()), \
                mock.patch.object(cli, "load_config", return_value=local()), \
                mock.patch.object(ask.Ask, "run", lambda run: seen.update(lock=(cfgmod.DATA_DIR / "run.lock").read_text()) or {"status": "completed"}):
            self.assertEqual(cli.main(["ask", "--from-stdin", "--events"]), 0)
        self.assertNotIn("Marcus", seen["lock"])
        self.assertIn('"kind": "ask"', out.getvalue())


class DeskTest(unittest.TestCase):
    def test_answers(self):
        shown = []
        desk = privacy.Desk(shown.append, wait_s=5)
        got = []
        t = threading.Thread(target=lambda: got.append(desk([{"q": "a b c", "flags": []}], "why")))
        t.start()
        while not shown:
            time.sleep(0.01)
        self.assertFalse(desk.answer(99, ["x"]))
        self.assertRaises(ValueError, desk.answer, 1, "x")
        self.assertTrue(desk.answer(1, ["a b c"]))
        t.join(5)
        self.assertEqual((got, shown[-1]), ([["a b c"]], None))
        self.assertFalse(desk.answer(1, ["late"]))
        desk.nobody()
        self.assertEqual(desk([{"q": "x"}], "why"), [])


class KnowledgeTest(Case):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.app, self.cerys = Path(tmp.name) / "cerys-desktop", Path(tmp.name) / "cerys"
        for path, text in ((self.app / "ROADMAP.md", "# Status\n\n- [x] done thing\n- [ ] **Voice**: finish the wake word\n\n## Planner\nThe planner keeps notes and a calendar in sealed local files for the owner.\n"),
                           (self.app / "docs/FEATURES.md", "# Planner\n\nDecision about the planner's calendar: repeating events live in one file and are sealed.\n"),
                           (self.app / "docs/x.local.md", "# Planner\n\nPRIVATE-ONE planner calendar notes and more words to make it long enough to count.\n"),
                           (self.cerys / "README.md", "# Features\n\nShe can read the planner's calendar aloud when the owner asks for it.\n"),
                           (self.cerys / "LOCAL.md", "PRIVATE-TWO planner calendar")):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        outside = Path(tmp.name) / "elsewhere.md"
        outside.write_text("# Planner\n\nPRIVATE-THREE planner calendar notes and more words to make it long enough to count.\n")
        (self.app / "docs/PRIVACY.md").symlink_to(outside)
        env = mock.patch.dict(os.environ, {"CERYS_APP_ROOT": str(self.app), "CERYS_ROOT": str(self.cerys)})
        env.start()
        self.addCleanup(env.stop)

    def test_it_reads_the_parts_that_fit_and_nothing_private(self):
        brief = knowledge.brief("What could the planner's calendar do better?")
        self.assertIn("You are the Think Tank", brief)
        self.assertIn("finish the wake word", brief)
        self.assertNotIn("done thing", brief)
        self.assertIn("repeating events live in one file", brief)
        self.assertNotIn("PRIVATE", brief)
        self.assertLessEqual(len(knowledge.brief("planner calendar", 3000)), 3000)
        with mock.patch.object(knowledge, "_files", return_value=[("Cerys", self.cerys, "*.md")]):
            self.assertNotIn("PRIVATE", str(knowledge.sections()))                 # not even when somebody lists it

    def test_when_it_is_about_app(self):
        for text, about in (("What should Cerys Desktop get next?", True), ("make CERYS funnier", True), ("make yourself better", True), ("how do bees sleep", False), ("a wardrobe for my standard car", False)):
            self.assertIs(knowledge.about(text), about, text)

    def test_what_it_read_is_used_and_not_kept(self):
        run, _ = self.ask("What should Cerys Desktop's planner get next?")
        self.assertIn("repeating events live in one file", self.model.prompts[0][1])
        kept = b"".join(p.read_bytes() for p in Path(cfgmod.DATA_DIR).rglob("*") if p.is_file())
        self.assertNotIn(b"repeating events live in one file", kept)
        self.assertTrue(store.get_run("r1")["ask"]["about_app"])


class CouncilTest(Case):
    def test_it_debates_the_best_answers_against_each_other(self):
        self.ask()
        motion = council.motion_from_run("r1")
        self.assertTrue(motion["private"])
        self.assertIn(QUESTION[:60], motion["brief"])
        self.assertIn("A rival, ", motion["brief"])
        self.assertLessEqual(len(motion["brief"]), council.MAX_MOTION_CHARS)
        first = next(i for i in store.get_run_detail("r1")["ideas"] if i["rank"] == 1)
        self.assertEqual((motion["idea_id"], motion["title"]), (first["id"], first["title"]))
        self.assertTrue(council.motion_from_idea(first["id"])["private"])
        with self.assertRaises(ValueError):
            council.motion_from_run("nope")

    def test_about_app_no_seat_may_be_elsewhere(self):
        cfg = local()
        cfg["council"]["seat_providers"]["advocate"] = "api"
        cfg["council"]["seat_models"]["advocate"] = "m"
        motion = council.motion_from_text("Cerys Desktop should get a second voice")
        self.assertTrue(motion["private"] and motion["about_app"])
        self.assertIn("advocate (api.openai.com)", council.check_council_routes(cfg, {"api_key": "k"}, ["champion", "advocate"], private=True))
        self.assertFalse(council.motion_from_text("Pineapple belongs on pizza")["private"])


if __name__ == "__main__":
    unittest.main()
