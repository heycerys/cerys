"""Cerys's model slots from the cockpit. A stand-in for her desk: nothing real is switched."""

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

from apps.cockpit.gateway import ALLOWED_COMMANDS, Busy, EventHub, FakeSession, SessionHost, dispatch_command  # noqa: E402
from apps.cockpit.care_control import DemoCare, ModelCare  # noqa: E402
from apps.cockpit.slots_control import DemoLink, DeskLink, ModelSlots  # noqa: E402


class GatedLink(DemoLink):
    """A switch that waits until the test lets it finish."""

    PAUSE = 0

    def __init__(self):
        super().__init__()
        self.gate = threading.Event()
        self.switched = []

    def switch(self, target, *, undo, on_line, agreed=False, on=""):
        self.switched.append(target)
        on_line("copying a model")
        self.gate.wait(5)
        return super().switch(target, undo=undo, on_line=on_line, agreed=agreed, on=on)


class SlowSession(FakeSession):
    def __init__(self):
        super().__init__()
        self.sent, self.finish = [], threading.Event()

    def send(self, text):
        self.emit({"type": "user", "text": text})
        self.sent.append(text)
        if text == "long":
            self.finish.wait(5)
        return ""


class SlotsTest(unittest.TestCase):
    def setUp(self):
        self.hub = EventHub()
        self.session = SlowSession()
        self.host = SessionHost(self.session, self.hub)
        self.addCleanup(self.host.close)
        self.link = GatedLink()
        self.host.slots = ModelSlots(self.host, self.hub, link=self.link)
        self.events = self.hub.subscribe()

    def run_command(self, kind, **fields):
        self.assertIn(kind, ALLOWED_COMMANDS)
        return dispatch_command(self.host, {"type": kind, **fields})

    def finish(self):
        self.link.gate.set()
        deadline = time.time() + 5
        while time.time() < deadline:
            event = self.events.get(timeout=5)
            if event.get("type") == "model_switch" and event["state"] in ("done", "failed"):
                return event
        self.fail("the switch never ended")

    def wait_for(self, check):
        deadline = time.time() + 5
        while time.time() < deadline:
            if check():
                return
            time.sleep(0.01)
        self.fail("timed out")

    def test_the_page_shows_three_slots_and_one_active(self):
        info = self.run_command("slots_get")
        self.assertEqual([s["number"] for s in info["slots"]], [1, 2, 3])
        self.assertEqual([s["active"] for s in info["slots"]], [False, True, False])
        self.assertEqual((info["active"], info["current_title"]), (2, "Demo Large"))
        self.assertEqual({m["name"]: m["slot"] for m in info["models"]}["demo-coder"], 3)

    def test_a_model_outside_the_slots_has_no_number(self):
        self.link.current = "demo-spare"
        info = self.run_command("slots_get")
        self.assertIsNone(info["active"])
        self.assertEqual(info["current_title"], "Demo Spare")

    def test_an_inactive_slot_changes_without_a_switch(self):
        info = self.run_command("slots_set", slot=1, name="demo-spare")
        self.assertEqual(info["slots"][0]["name"], "demo-spare")
        self.assertEqual(self.run_command("slots_clear", slot=1)["slots"][0]["status"], "empty")
        self.assertEqual(self.link.switched, [])

    def test_wrong_choices_are_refused(self):
        for fields, needle in (({"slot": 0, "name": "demo-spare"}, "1 to 3"), ({"slot": True, "name": "demo-spare"}, "1 to 3"),
                               ({"slot": "1", "name": "demo-spare"}, "1 to 3"), ({"slot": 1, "name": "nope"}, "list"),
                               ({"slot": 1, "name": None}, "list"), ({"slot": 1, "name": "demo-gone"}, "gone"),
                               ({"slot": 1, "name": "demo-coder"}, "already Model 3"),
                               ({"slot": 2, "name": "demo-spare"}, "switches her")):
            with self.subTest(fields), self.assertRaises(ValueError) as caught:
                self.run_command("slots_set", **fields)
            self.assertIn(needle, str(caught.exception))
        with self.assertRaises(ValueError):
            self.run_command("slots_clear", slot=2)
        with self.assertRaises(ValueError):
            self.run_command("slots_undo")
        self.run_command("slots_clear", slot=1)
        with self.assertRaises(ValueError):
            self.run_command("slots_activate", slot=1)
        self.assertEqual(self.link.names, [None, "demo-large", "demo-coder"])
        self.assertEqual(self.link.switched, [])

    def test_switching_reports_progress_and_holds_messages(self):
        info = self.run_command("slots_activate", slot=3)
        self.assertTrue(info["job"]["running"])
        self.wait_for(lambda: self.run_command("slots_get")["job"]["line"] == "copying a model")
        for again in (("slots_activate", {"slot": 1}), ("slots_set", {"slot": 1, "name": "demo-spare"}),
                      ("slots_clear", {"slot": 1})):
            with self.assertRaises(ValueError) as caught:
                self.run_command(again[0], **again[1])
            self.assertIn("switching models now", str(caught.exception))
        self.run_command("input", text="hello")
        self.assertEqual(self.session.sent, [], "a message waits for the switch")
        self.assertEqual(self.finish()["state"], "done")
        self.wait_for(lambda: self.session.sent == ["hello"])
        self.wait_for(lambda: not self.host._busy.locked())
        self.assertEqual(self.run_command("slots_get")["active"], 3)

    def test_a_failed_switch_says_so_and_messages_go_on(self):
        self.run_command("slots_set", slot=1, name="demo-broken")
        self.run_command("slots_activate", slot=1)
        event = self.finish()
        self.assertEqual(event["state"], "failed")
        self.assertIn("back on demo-large", event["error"])
        info = self.run_command("slots_get")
        self.assertEqual((info["active"], info["job"]["running"]), (2, False))
        self.wait_for(lambda: not self.host._busy.locked())
        self.run_command("input", text="still there?")
        self.wait_for(lambda: self.session.sent == ["still there?"])

    def test_a_crash_in_the_switch_never_blocks_her(self):
        with patch.object(self.link, "switch", side_effect=RuntimeError("secret detail")):
            self.run_command("slots_activate", slot=1)
            event = self.finish()
        self.assertEqual(event["state"], "failed")
        self.assertNotIn("secret detail", event["error"])
        self.wait_for(lambda: not self.host._busy.locked())

    def test_one_click_on_a_model_that_strata_set_up(self):
        row = {m["name"]: m for m in self.run_command("slots_get")["models"]}["demo-newer"]
        self.assertEqual((row["status"], row["strata"], row["tested"], row["slot"]), ("ready", "0.1.96", False, None))
        self.assertIn("tested", row["first"])
        self.run_command("slots_use", name="demo-newer")
        self.assertEqual(self.finish()["state"], "done")
        info = self.run_command("slots_get")
        self.assertEqual((info["current"], info["current_title"], info["active"]), ("demo-newer", "Demo Newer", None))
        self.wait_for(lambda: not self.host._busy.locked())
        self.assertFalse(self.run_command("slots_use", name="demo-newer")["job"]["running"], "the one she uses: nothing to do")
        with self.assertRaises(ValueError):
            self.run_command("slots_use", name="demo-small", on="ollama")
        with self.assertRaises(ValueError):
            self.run_command("slots_use", name="demo-gone")

    def test_a_model_that_reads_slowly_comes_with_a_question(self):
        with patch.dict("os.environ", CERYS_APP_DEMO_SLOW="1"):
            self.run_command("slots_use", name="file-other")
            done = self.finish()
        ask = done["light"]
        self.assertEqual((ask["name"], ask["title"]), ("api-ollama-demo", "Demo Other Kind"))
        self.assertIn("about 17 minutes", ask["text"])
        self.wait_for(lambda: not self.host._busy.locked())
        self.assertEqual(self.run_command("slots_get")["job"]["light"], ask, "it waits until it is answered")
        self.host.slots.light_answered("another")
        self.assertEqual(self.run_command("slots_get")["job"]["light"], ask)
        self.host.care = ModelCare(self.host, self.hub, link=DemoCare())
        self.assertIs(self.run_command("care_pref", name=ask["name"], light=False)["pref"]["light"], False)
        self.assertIsNone(self.run_command("slots_get")["job"]["light"], "no is an answer too, and it is asked once")

    def test_a_quick_model_comes_without_one(self):
        self.run_command("slots_use", name="file-other")
        self.assertIsNone(self.finish()["light"])

    def test_no_switch_while_she_answers(self):
        self.run_command("input", text="long")
        self.wait_for(lambda: self.session.sent == ["long"])
        with self.assertRaises(Busy):
            self.run_command("slots_activate", slot=1)
        self.assertFalse(self.run_command("slots_get")["job"]["running"])
        self.session.finish.set()
        self.wait_for(lambda: not self.host._busy.locked())
        self.run_command("slots_activate", slot=1)
        self.assertEqual(self.finish()["state"], "done")

    def test_changing_the_active_slot_and_undo(self):
        self.run_command("slots_set", slot=2, name="demo-spare", activate=True)
        self.assertEqual(self.finish()["state"], "done")
        info = self.run_command("slots_get")
        self.assertEqual((info["slots"][1]["name"], info["active"], info["previous"]), ("demo-spare", 2, "demo-large"))
        self.wait_for(lambda: not self.host._busy.locked())
        self.run_command("slots_undo")
        self.finish()
        self.assertEqual(self.run_command("slots_get")["current"], "demo-large")


class SetupTest(SlotsTest):
    """Setting up a new model. (It inherits the slot tests: they must hold with the setup code around too.)"""

    def ended(self):
        deadline = time.time() + 5
        while time.time() < deadline:
            event = self.events.get(timeout=5)
            if event.get("type") == "model_setup" and event["state"] != "working":
                return event
        self.fail("setup never ended")

    def test_from_needs_setup_to_active(self):
        states = {m["name"]: m["status"] for m in self.run_command("slots_get")["models"]}
        self.assertEqual(states["file-new"], "not_set_up")
        self.assertEqual(self.run_command("slots_plan", name="file-new")["runs_as"], "Demo 35B Q4")
        self.run_command("slots_setup", name="file-new", label="  My   model ")
        event = self.ended()
        self.assertTrue(event["result"]["needs_download"], "it asks before a download")
        self.run_command("slots_setup", name="file-new", label="My model", download=True)
        self.assertEqual(self.ended()["result"], {"done": True, "model": "demo-new", "title": "My model", "warnings": []})
        self.run_command("slots_set", slot=1, name="demo-new")
        self.run_command("slots_activate", slot=1)
        self.assertEqual(self.finish()["state"], "done")
        self.assertEqual(self.run_command("slots_get")["current"], "demo-new")

    def test_one_click_uses_a_model_of_another_program(self):
        info = self.run_command("slots_get")
        row = next(m for m in info["models"] if m["name"] == "file-other")
        self.assertEqual(([r["title"] for r in row["runs_on"]], row["best"], row["fit"]), (["Ollama", "llama.cpp"], "ollama", "card"))
        self.run_command("slots_use", name="file-other", on="llamacpp")
        self.assertEqual(self.finish()["state"], "done")
        info = self.run_command("slots_get")
        used = next(m for m in info["models"] if m["title"] == "Demo Other Kind")
        self.assertEqual((info["current"], used["status"], used["where"], used["remote"]), (used["name"], "ready", "llama.cpp", False))
        self.assertEqual(info["apis"], [], "it isn't a model by address")
        with self.assertRaisesRegex(ValueError, "uses it now"):
            self.run_command("slots_forget", name=used["name"])

    def test_what_one_click_refuses(self):
        for fields, needle in (({"name": "file-huge"}, "Too big"), ({"name": "file-new"}, "set up once"), ({"name": "demo-small", "on": "ollama"}, "can't run it"),
                               ({"name": "nope"}, "list"), ({"name": None}, "list"), ({"name": "file-other", "on": "strata"}, "can't run it"),
                               ({"name": "file-other", "on": "rm"}, "can't run it"), ({"name": "demo-gone"}, "gone")):
            with self.subTest(fields), self.assertRaisesRegex(ValueError, needle):
                self.run_command("slots_use", **fields)
        with self.assertRaises(ValueError):
            self.run_command("slots_forget", name="demo-small")
        self.assertEqual(self.link.switched, [])

    def test_the_first_start_is_passed_on(self):
        self.assertTrue(self.run_command("slots_get")["start"]["chosen"])
        self.link.start = {"chosen": False, "offer": {"name": "file-other", "title": "Demo Other Kind"}, "hint": ""}
        self.assertEqual(self.run_command("slots_get")["start"]["offer"]["name"], "file-other")

    def test_only_a_model_that_needs_setup_can_be_set_up(self):
        for name in ("file-other", "demo-small", "nope", None):
            for command in ("slots_plan", "slots_setup"):
                with self.assertRaises(ValueError):
                    self.run_command(command, name=name)
        with self.assertRaises(ValueError):
            self.run_command("slots_setup_cancel")
        with self.assertRaises(ValueError):
            self.run_command("slots_retry", name="demo-small")

    def test_setup_and_cancel(self):
        self.link.PAUSE = 5
        self.run_command("slots_setup", name="file-new")
        self.assertTrue(self.run_command("slots_get")["setup"]["running"])
        for command, fields in (("slots_setup", {"name": "file-new"}), ("slots_activate", {"slot": 1}), ("slots_clear", {"slot": 1})):
            with self.assertRaisesRegex(ValueError, "being set up"):
                self.run_command(command, **fields)
        self.run_command("input", text="hi")
        self.wait_for(lambda: self.session.sent == ["hi"])      # she keeps answering meanwhile
        self.run_command("slots_setup_cancel")
        self.assertIn("cancelled", self.ended()["error"])
        self.assertFalse(self.run_command("slots_get")["setup"]["running"])

    def test_closing_app_stops_a_setup(self):
        self.link.PAUSE = 5
        self.run_command("slots_setup", name="file-new")
        self.host.close()
        self.assertIn("cancelled", self.ended()["error"])

    def test_no_setup_while_she_answers(self):
        self.run_command("input", text="long")
        self.wait_for(lambda: self.session.sent == ["long"])
        with self.assertRaisesRegex(ValueError, "answering"):
            self.run_command("slots_setup", name="file-new")
        self.session.finish.set()

    def test_places(self):
        self.assertEqual(self.run_command("slots_place_add", path="/data/models")["places"], ["/data/models"])
        self.assertEqual(self.run_command("slots_place_remove", path="/data/models")["places"], [])
        for bad in ("", "  ", None, 5, "/" + "x" * 5000):
            with self.assertRaises(ValueError):
                self.run_command("slots_place_add", path=bad)


class ApiModelTest(SlotsTest):
    """A model that runs somewhere else: asked about every time, and its key only ever goes in."""

    KEY = "demo-key"

    def add(self, **more):
        return self.run_command("slots_api_add", **{"title": "Far", "address": "https://api.example.com/v1", "key": self.KEY,
                                                    "model": "demo-big", **more})

    def test_adding_one(self):
        self.assertEqual(self.run_command("slots_api_models", address="https://x/v1", key=self.KEY)["models"], ["demo-big", "demo-mini"])
        with self.assertRaisesRegex(ValueError, "refused the key"):
            self.run_command("slots_api_models", address="https://x/v1", key="wrong")
        self.assertEqual(self.run_command("slots_get")["apis"], [])
        self.assertEqual(self.add()["added"], "Far")
        info = self.run_command("slots_get")
        self.assertEqual([(a["title"], a["remote"], a["key_set"], a["where"]) for a in info["apis"]], [("Far", True, True, "api.example.com")])
        self.assertNotIn(self.KEY, str(info))
        for bad in ({"address": None}, {"key": 5}, {"model": None}, {"title": ["x"]}):
            with self.assertRaises(ValueError):
                self.add(**bad)

    def test_consent_every_time(self):
        self.add()
        self.run_command("slots_set", slot=1, name="api-demo")
        for _again in range(2):
            answer = self.run_command("slots_activate", slot=1)
            self.assertIn("not on this computer", answer["needs_consent"])
            self.assertFalse(self.run_command("slots_get")["job"]["running"], "nothing happens before the answer")
            for not_yes in ("yes", 1, None):
                self.assertIn("needs_consent", self.run_command("slots_activate", slot=1, agreed=not_yes))
            self.run_command("slots_activate", slot=1, agreed=True)
            self.assertEqual(self.finish()["state"], "done")
            self.wait_for(lambda: not self.host._busy.locked())
            self.assertFalse(self.host.snapshot()["local"], "the top bar tells the truth")
            self.run_command("slots_activate", slot=2)             # back home needs no question
            self.finish()
            self.wait_for(lambda: not self.host._busy.locked())
            self.assertTrue(self.host.snapshot()["local"])
        self.assertIn("needs_consent", self.run_command("slots_undo"))

    def test_putting_one_in_the_active_slot_asks_too(self):
        self.add()
        self.assertIn("needs_consent", self.run_command("slots_set", slot=2, name="api-demo", activate=True))
        self.assertEqual(self.link.names[1], "demo-large")
        self.run_command("slots_set", slot=2, name="api-demo", activate=True, agreed=True)
        self.finish()
        self.assertEqual(self.run_command("slots_get")["current"], "api-demo")

    def test_removing_the_one_in_use(self):
        self.add()
        self.run_command("slots_set", slot=1, name="api-demo")
        self.run_command("slots_activate", slot=1, agreed=True)
        self.finish()
        self.wait_for(lambda: not self.host._busy.locked())
        with self.assertRaises(ValueError):
            self.run_command("slots_api_remove", name="api-demo")
        info = self.run_command("slots_api_remove", name="api-demo", confirm=True)
        self.assertEqual((info["current"], info["slots"][0]["status"], info["apis"]), ("demo-large", "empty", []))
        self.assertTrue(self.host.snapshot()["local"])

    def test_the_gateway_forgets_the_old_conversation_too(self):
        self.run_command("input", text="my dentist is Zebulon")
        self.wait_for(lambda: self.session.sent == ["my dentist is Zebulon"] and not self.host._busy.locked())
        self.assertIn("Zebulon", self.host._main_context())
        self.host._busy.acquire()
        self.session.emit({"type": "user", "text": "capital of Peru?"})
        self.session.emit({"type": "fresh_start"})
        self.host._busy.release()
        self.assertEqual(self.host._main_context(), "You: capital of Peru?")

    def test_the_heartbeat_says_where_she_runs(self):
        self.assertNotIn("local", self.run_command("heartbeat"), "without a gate there is nothing to add")


class DeskLinkTest(unittest.TestCase):
    def test_errors_become_messages(self):
        class ModelSwitchError(Exception):
            pass

        def refuse(*_a, **_k):
            raise ModelSwitchError("she is answering on the phone")
        fake = types.SimpleNamespace(ModelSwitchError=ModelSwitchError, her_slots=refuse, switch_model=refuse)
        with patch.dict(sys.modules, {"llm": fake}):
            with self.assertRaisesRegex(ValueError, "on the phone"):
                DeskLink().switch("x", undo=False, on_line=print)
        with patch.dict(sys.modules, {"llm": types.SimpleNamespace(ModelSwitchError=ModelSwitchError)}):
            with self.assertRaisesRegex(ValueError, "too old"):
                DeskLink().slots()
        with patch.dict(sys.modules, {"llm": None}):
            host = SessionHost(FakeSession(), EventHub())
            self.addCleanup(host.close)
            info = ModelSlots(host, host.hub, link=DeskLink()).get()
        self.assertFalse(info["available"])


if __name__ == "__main__":
    unittest.main()
