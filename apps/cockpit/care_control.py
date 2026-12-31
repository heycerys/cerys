"""Looking after Cerys's models, for the Model tab's "Her models" page.

  care_get                              status, scorecards, library and speed history in one answer
  care_status                           only: in memory or not, and when she unloads by herself
  care_load, care_unload                put her model in memory, or give the graphics card back
  care_test {slots?}                    test the model she runs, or every slot in turn; care_stop ends it
  care_why                              why she is slow, in one sentence
  care_pref {name, think?, context?}    one model's thinking level and longest context; null goes back to the default
  care_history {on?}, care_history_clear {confirm}    the speed history: off by default, on this computer only

The work is Cerys's own (assistant/scripts/model_tools.py), the same that /model runs in both Repls. Load, unload and test run in
the background, one at a time, and take the place of a turn: what is sent to her meanwhile is queued. They say how it goes in
``model_care`` events. No text of any conversation is read, kept or returned.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Callable

MAX_LINE = 300
JOBS = {"load": ("load",), "unload": ("unload",), "test": ("test",), "test_slots": ("test", "--slots")}
THINK_LEVELS = ("off", "low", "medium", "high")


class DeskCare:
    """Cerys's desk, as /model uses it."""

    def __call__(self, *args: str, on_line: Callable[[str], None] | None = None, on_start: Callable | None = None) -> dict:
        try:
            import llm
        except ImportError:
            raise ValueError("Cerys isn't available here") from None
        if not hasattr(llm, "model_tools"):
            raise ValueError("this Cerys is too old for this page")
        try:
            return llm.model_tools(*args, on_line=on_line, on_start=(lambda proc: on_start(proc.terminate)) if on_start else None)
        except llm.ModelSwitchError as exc:
            raise ValueError(str(exc)) from None


class DemoCare:
    """Made-up models for ``--demo`` and the browser test. The slots are slots_control.DemoLink's."""

    PAUSE = 0.4

    def __init__(self) -> None:
        self.loaded, self.on, self.prefs, self.stopped = True, False, {}, threading.Event()
        self.scores: list[dict] = []

    def _status(self) -> dict:
        return {"answering": True, "loaded": self.loaded, "busy": False, "model": "demo-large", "title": "Demo Large", "idle_unload_s": 1800,
                "unloads_in_s": 1200 if self.loaded else None, "outside": "", "vram_used": (15 if self.loaded else 1) * 2 ** 30,
                "vram_total": 16 * 2 ** 30}

    def _score(self, name: str, title: str, claimed: int, tps: float) -> dict:
        right = 12 + claimed
        words = "uses her tools reliably" if right >= 15 else "usually uses her tools"
        grade = "well" if right >= 15 else "slips"
        return {"name": name, "title": title, "at": 1797900000, "tools": {"right": 12, "of": 12}, "claimed": {"right": claimed, "of": 4},
                "sense": {"right": 8, "of": 8}, "set": 2, "old": False, "grade": grade, "grade_text": {"well": "Works well", "slips": "Works, with slips"}[grade],
                "write_tps": tps, "read_tps": 5000.0, "first_word_s": 0.3, "load_s": 11.0, "vram_bytes": 15 * 2 ** 30, "ram_bytes": 40 * 2 ** 30,
                "errors": 0, "verdict": f"{words} ({right} of 16), answers can be trusted (8 of 8), writes {tps:.0f} tokens a second",
                "misses": [{"ask": "Open the calculator on the desktop.", "why": "no native tool call"}] * (4 - claimed)}

    def _library(self) -> list[dict]:
        rows = [("demo-large", "Demo Large", 66, 2, True), ("demo-coder", "Demo Coder", 55, 3, False), ("demo-spare", "Demo Spare", 30, None, False),
                ("demo-small", "Demo Small", 20, 1, False)]
        return [{"name": n, "title": t, "status": "ready", "size_bytes": gb * 2 ** 30, "where": "Strata", "slot": slot, "current": now, "note": "",
                 "last_used": None, "unused": slot is None, "pref": self.prefs.get(n, {"think": None, "context": None, "light": False}), "longest": 131072,
                 "tested": any(s["name"] == n for s in self.scores), **next(({k: s[k] for k in ("grade", "grade_text")} for s in self.scores if s["name"] == n),
                                                                            {"grade": "", "grade_text": "Not tested"})} for n, t, gb, slot, now in rows]

    def _suggest(self) -> dict:
        return {"ref": "demo-small:9b", "size_gb": 8.7, "standing": "Not tested", "fit": "Fits on the graphics card.", "licence": "MIT", "page": "https://example.com/demo-small"}

    def _history(self) -> dict:
        rows = [{"day": "2026-12-21", "model": "demo-large", "requests": 12, "read": 9000, "reused": 4000, "written": 2400, "read_ms": 1000,
                 "write_ms": 30000, "write_tps": 80.0, "read_tps": 5000.0}] if self.on else []
        return {"on": self.on, "rows": rows}

    def __call__(self, *args: str, on_line=None, on_start=None) -> dict:
        what = args[0]
        if what in ("load", "unload"):
            on_line("loading her model" if what == "load" else "giving the graphics card back")
            time.sleep(self.PAUSE)
            self.loaded = what == "load"
            return {"status": self._status()}
        if what == "test":
            self.stopped.clear()
            on_start(self.stopped.set)
            on_line("does she use her tools: 12 requests (none is carried out)")
            if self.stopped.wait(self.PAUSE * 2):
                raise ValueError("failed (exit 143)")
            self.scores = [self._score("demo-large", "Demo Large", 4, 80.0)]
            if "--slots" in args:
                self.scores += [self._score("demo-small", "Demo Small", 1, 190.0)]
            return {"tested": [s["name"] for s in self.scores], "scores": self.scores}
        if what == "why":
            return {"answer": "Nothing looks wrong: her model is loaded, and nothing else is in its way.", "also": [],
                    "facts": ["last answer: 80 tokens a second"]}
        if what == "pref":
            row = dict(self.prefs.get(args[1], {"think": None, "context": None, "light": False}))
            for key, value in zip(args[2::2], args[3::2]):
                row[key[2:]] = None if value == "default" else int(value) if key == "--context" else value == "on" if key == "--light" else value
            self.prefs[args[1]] = row
            return {"pref": {"name": args[1], "longest": 131072, **row}}
        if what == "history":
            if len(args) > 1 and args[1] in ("on", "off"):
                self.on = args[1] == "on"
            return {"history": self._history()}
        return {"status": self._status(), "scores": self.scores, "library": self._library(), "history": self._history(), "suggest": self._suggest()}


class ModelCare:
    def __init__(self, host: Any, hub: Any, *, link: Any = None, demo: bool = False):
        self.host, self.hub = host, hub
        self.link = link or (DemoCare() if demo else DeskCare())
        self._lock = threading.Lock()
        self._job: dict = {"running": False, "what": "", "line": "", "error": ""}
        self._stop: Callable[[], None] | None = None
        self._stopping = False

    def _with_job(self, data: dict) -> dict:
        with self._lock:
            return {**data, "job": dict(self._job)}

    def get(self) -> dict:
        try:
            data = self.link("all")
        except ValueError as exc:
            return self._with_job({"available": False, "error": str(exc)})
        return self._with_job({"available": True, "error": "", **{k: data[k] for k in ("status", "scores", "library", "history")}, "suggest": data.get("suggest")})

    def status(self) -> dict:
        return self._with_job({"status": self.link("status")["status"]})

    def why(self) -> dict:
        r = self.link("why")
        return {k: r[k] for k in ("answer", "also", "facts")}

    def pref(self, data: dict) -> dict:
        name = data.get("name")
        if not isinstance(name, str) or not name or name.startswith("-") or len(name) > 160:
            raise ValueError("which model?")
        args = []
        if "think" in data:
            if data["think"] is not None and data["think"] not in THINK_LEVELS:
                raise ValueError("the thinking level is one of: " + ", ".join(THINK_LEVELS))
            args += ["--think", data["think"] or "default"]
        if "context" in data:
            if data["context"] is not None and type(data["context"]) is not int:
                raise ValueError("a context is a number of tokens")
            args += ["--context", "default" if data["context"] is None else str(data["context"])]
        if "light" in data:
            if type(data["light"]) is not bool:
                raise ValueError("light mode is on or off")
            args += ["--light", "on" if data["light"] else "off"]
        if not args:
            raise ValueError("nothing to change")
        found = self.link("pref", name, *args)["pref"]
        if "light" in data:
            self.host.slots.light_answered(name)
        self.host.slots._refresh_session()              # the Repl follows at once
        return {"pref": found}

    def history(self, on: Any) -> dict:
        if type(on) is not bool:
            raise ValueError("on or off?")
        return self.link("history", "on" if on else "off")

    def history_clear(self, confirm: Any) -> dict:
        if confirm is not True:
            raise ValueError("deleting it needs a confirmation")
        return self.link("history", "clear")

    # -- load, unload and test, in the background ----------------------------
    def start(self, what: str) -> dict:
        self.host.slots._idle()                         # not during a switch or a setup
        with self._lock:
            if self._job["running"]:
                raise ValueError("wait until this is done, or stop it")
            self.host.hold()                            # Busy when a turn is running
            self._job = {"running": True, "what": what, "line": "", "error": ""}
            self._stop, self._stopping = None, False

        def started(stop: Callable[[], None]) -> None:
            with self._lock:
                self._stop = stop
                late = self._stopping
            if late:
                stop()

        def say(line: str) -> None:
            with self._lock:
                self._job["line"] = str(line).strip()[:MAX_LINE]
            self._emit("working")

        def run() -> None:
            error = ""
            try:
                self.link(*JOBS[what], on_line=say, on_start=started)
            except ValueError as exc:
                error = str(exc)[:600]
            except Exception as exc:                    # noqa: BLE001 - the page must never wait for ever
                error = f"it stopped ({type(exc).__name__})"
            with self._lock:
                stopped, line = self._stopping, self._job["line"]
                if stopped:                             # expected, unless her own model didn't come back
                    error = line if "couldn't go back" in line else ""
                self._job.update(running=False, line="", error=error)
                self._stop = None
            try:
                self.host.slots._refresh_session()
            finally:
                try:
                    self._emit("failed" if error else "stopped" if stopped else "done")
                finally:
                    self.host.release()

        try:
            self._emit("working")
            threading.Thread(target=run, name="cockpit-model-care", daemon=True).start()
        except Exception:
            with self._lock:
                self._job.update(running=False, line="", error="could not start job")
                self._stop = None
            self.host.release()
            raise
        return self._with_job({})

    def stop(self) -> dict:
        """End a test. The script puts her own model back before it is over, so the job runs on until then."""
        with self._lock:
            if not self._job["running"] or not self._job["what"].startswith("test"):
                raise ValueError("no test is running")
            self._stopping = True
            self._job["line"] = "stopping, and putting her own model back"
            stop = self._stop
        if stop is not None:
            try:
                stop()
            except OSError:
                pass
        self._emit("working")
        return self._with_job({})

    def close(self) -> None:
        with self._lock:
            self._stopping, stop = True, self._stop
        if stop is not None:
            try:
                stop()
            except OSError:
                pass

    def _emit(self, state: str) -> None:
        self.hub.publish({"type": "model_care", "state": state, **self._with_job({})})


def dispatch_care(care: ModelCare, kind: str, data: dict) -> dict:
    if kind == "care_get":
        return care.get()
    if kind == "care_status":
        return care.status()
    if kind in ("care_load", "care_unload"):
        return care.start(kind[5:])
    if kind == "care_test":
        return care.start("test_slots" if data.get("slots") is True else "test")
    if kind == "care_stop":
        return care.stop()
    if kind == "care_why":
        return care.why()
    if kind == "care_pref":
        return care.pref(data)
    if kind == "care_history":
        return care.history(data.get("on"))
    if kind == "care_history_clear":
        return care.history_clear(data.get("confirm"))
    raise KeyError(kind)
