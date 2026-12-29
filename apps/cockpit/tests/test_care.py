"""The Model tab's "Her models" page. A stand-in for her desk: nothing real is loaded, tested or switched."""

from __future__ import annotations

import sys
import threading
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.cockpit.care_control import DemoCare, DeskCare, ModelCare  # noqa: E402
from apps.cockpit.gateway import ALLOWED_COMMANDS, Busy, EventHub, FakeSession, SessionHost, dispatch_command  # noqa: E402


class GatedCare(DemoCare):
    PAUSE = 0

    def __init__(self):
        super().__init__()
        self.gate, self.calls, self.error = threading.Event(), [], None

    def __call__(self, *args, on_line=None, on_start=None):
        self.calls.append(args)
        if args[0] in ("load", "unload", "test"):
            if on_start:
                on_start(lambda: (self.stopped.set(), self.gate.set()))
            on_line("working")
            self.gate.wait(5)
            if self.error:
                raise self.error
        return super().__call__(*args, on_line=on_line, on_start=(lambda _s: None) if on_start else None)


class CareTest(unittest.TestCase):
    def setUp(self):
        self.hub = EventHub()
        self.session = FakeSession()
        self.host = SessionHost(self.session, self.hub)
        self.addCleanup(self.host.close)
        self.link = GatedCare()
        self.host.care = ModelCare(self.host, self.hub, link=self.link)
        self.events = self.hub.subscribe()

    def run_command(self, kind, **fields):
        self.assertIn(kind, ALLOWED_COMMANDS)
        return dispatch_command(self.host, {"type": kind, **fields})

    def finish(self):
        self.link.gate.set()
        while True:
            event = self.events.get(timeout=5)
            if event.get("type") == "model_care" and event["state"] != "working":
                deadline = time.time() + 5
                while self.host.busy() and time.time() < deadline:
                    time.sleep(0.01)
                return event

    def test_the_page_in_one_answer(self):
        info = self.run_command("care_get")
        self.assertTrue(info["available"])
        self.assertEqual({"status", "scores", "library", "history", "suggest", "job", "available", "error"}, set(info))
        self.assertFalse(info["history"]["on"])                     # off by default
        self.assertEqual(self.run_command("care_status")["status"]["unloads_in_s"], 1200)

    def test_unload_takes_the_place_of_a_turn(self):
        self.assertTrue(self.run_command("care_unload")["job"]["running"])
        self.host.input("hello")                                    # queued, not lost
        self.assertTrue(self.host.busy())
        with self.assertRaises(ValueError):
            self.run_command("care_test")                           # one at a time
        self.assertEqual(self.finish()["state"], "done")
        self.assertFalse(self.run_command("care_status")["status"]["loaded"])

    def test_nothing_starts_while_she_answers_or_switches(self):
        self.host.hold()
        with self.assertRaises(Busy):
            self.run_command("care_test")
        self.assertFalse(self.run_command("care_get")["job"]["running"])
        self.host.release()
        self.host.slots._job["running"] = True
        with self.assertRaises(ValueError):
            self.run_command("care_load")
        self.host.slots._job["running"] = False

    def test_testing_every_slot_and_stopping(self):
        self.run_command("care_test", slots=True)
        self.assertEqual(self.finish()["state"], "done")
        self.assertIn(("test", "--slots"), self.link.calls)
        self.assertEqual(len(self.run_command("care_get")["scores"]), 2)
        self.link.gate.clear()
        self.run_command("care_test")
        self.link.error = ValueError("failed (exit 143)")
        self.assertIn("putting her own model back", self.run_command("care_stop")["job"]["line"])
        event = self.finish()
        self.assertEqual((event["state"], event["job"]["error"]), ("stopped", ""))
        with self.assertRaises(ValueError):
            self.run_command("care_stop")

    def test_a_failure_is_told(self):
        self.link.error = ValueError("her engine isn't answering")
        self.run_command("care_load")
        event = self.finish()
        self.assertEqual((event["state"], event["job"]["error"]), ("failed", "her engine isn't answering"))

    def test_settings_for_one_model(self):
        self.assertEqual(self.run_command("care_pref", name="demo-coder", think="low", context=65536)["pref"]["context"], 65536)
        self.assertEqual(self.run_command("care_pref", name="demo-coder", context=None)["pref"], {"name": "demo-coder", "longest": 131072, "think": "low", "context": None, "light": False})
        self.assertIs(self.run_command("care_pref", name="demo-coder", light=True)["pref"]["light"], True)
        self.assertIs(self.run_command("care_pref", name="demo-coder", light=False)["pref"]["light"], False)
        for bad in ({"name": "--json"}, {"name": "demo-coder"}, {"name": "demo-coder", "think": "huge"}, {"name": "demo-coder", "context": "64k"},
                    {"name": "demo-coder", "context": True}, {"name": None, "think": "low"}, {"name": "demo-coder", "light": "on"}):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.run_command("care_pref", **bad)

    def test_the_history_needs_a_clear_yes(self):
        self.assertTrue(self.run_command("care_history", on=True)["history"]["on"])
        for kind, fields in (("care_history", {}), ("care_history", {"on": "yes"}), ("care_history_clear", {}), ("care_history_clear", {"confirm": 1})):
            with self.subTest(kind, **fields), self.assertRaises(ValueError):
                self.run_command(kind, **fields)

    def test_an_cerys_without_this_says_so(self):
        with patch.dict(sys.modules, {"llm": types.ModuleType("llm")}):
            self.host.care = ModelCare(self.host, self.hub, link=DeskCare())
            info = self.run_command("care_get")
        self.assertFalse(info["available"])
        self.assertIn("too old", info["error"])


if __name__ == "__main__":
    unittest.main()
