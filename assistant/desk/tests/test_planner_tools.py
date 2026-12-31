"""Cerys's Planner tools (planner_tools.py): free to read and add, asks to change or delete, local only."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import cerys
import planner_tools as pt
import safety
import subagents
import tools
from safety import Safety
from shared import state_crypto
from shared.planner import PlannerStore

ENV = ("XDG_STATE_HOME", "XDG_RUNTIME_DIR", "CERYS_APP_PLANNER_DIR", "CERYS_DESK_CONFIG_DIR", "CERYS_ENGINE_URL", "TZ")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        env = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.work / "state"),
                                           "XDG_RUNTIME_DIR": str(self.work / "run"),
                                           "XDG_CONFIG_HOME": str(self.work / "config"),
                                           "CERYS_DESK_CONFIG_DIR": str(self.work / "cfg")})
        env.start()
        self.addCleanup(env.stop)
        for name in ("CERYS_APP_PLANNER_DIR", "CERYS_ENGINE_URL"):
            os.environ.pop(name, None)
        for patch in (mock.patch.object(cerys, "MODEL", ("cerys", "m")),
                      mock.patch.object(cerys, "NONINTERACTIVE", False)):
            patch.start()
            self.addCleanup(patch.stop)
        pt._shown.clear()
        self.store = PlannerStore()
        self.safety = Safety([self.work], trust=True)
        self.asked: list[str] = []

    def call(self, name, approve=True, mode="chat", **args):
        """One tool call the way cerys.chat makes it."""
        verdict, reason = self.safety.check(mode, name, args)
        if verdict == "blocked":
            return f"[Blocked] {reason}"
        if verdict == "confirm":
            self.asked.append(reason)
            if not approve:
                return "declined"
        return tools.execute_tool(name, args)

    def event(self, **over):
        return self.store.save_event({"title": "Dentist", "start": "2027-01-05T09:00", "end": "2027-01-05T10:00", **over})


class FreeTests(Base):
    def test_reading_and_adding_never_ask(self):
        out = self.call("planner_add", kind="event", title="Dentist", start="2027-01-05 09:00", location="Main St")
        self.assertIn("Tue 2027-01-05 09:00-10:00", out)
        self.call("planner_add", kind="note", title="Ideas", text="one\ntwo", tags="home, #work")
        agenda = self.call("planner_agenda", start="2027-01-05")
        self.assertIn("Dentist @ Main St [event:", agenda)
        self.assertIn("Now: ", agenda)
        listed = self.call("planner_notes", query="#work")
        ident = listed.split("[")[1].split("]")[0]
        self.assertIn("one\ntwo", self.call("planner_notes", item=ident))
        self.assertEqual(self.asked, [])

    def test_how_she_can_write_times(self):
        for start, end, want in (
                ("2027-01-05", "", ("2027-01-05", "2027-01-05")),
                ("2027-01-05T15:00", "16:30", ("2027-01-05T15:00", "2027-01-05T16:30")),
                ("2027-01-05 23:30", "", ("2027-01-05T23:30", "2027-01-06T00:30")),
                ("2027-01-05", "2027-01-08", ("2027-01-05", "2027-01-08"))):
            with self.subTest(start=start):
                event = pt._times({}, start, end, None)
                self.assertEqual((event["start"], event["end"]), want)
        self.assertIn("It is ", self.call("planner_add", kind="event", title="x", start="next blue moon"))
        self.assertIn("It is ", self.call("planner_add", kind="event", title="x"))

    def test_a_summer_time_is_not_moved_by_daylight_saving(self):
        try:
            for zone in ("America/New_York", "Pacific/Auckland", "UTC"):
                os.environ["TZ"] = zone
                time.tzset()
                for day in ("2027-01-05", "2027-07-05"):
                    self.assertEqual(pt._when(f"{day} 15:00"), (day, "15:00"), zone)
                self.assertEqual(pt._when("tomorrow at 3 pm")[1], "15:00", zone)
        finally:
            os.environ.pop("TZ", None)
            time.tzset()


class AskTests(Base):
    def test_changes_and_deletes_ask_in_every_mode_even_with_trust(self):
        for mode in ("chat", "build", "auto"):
            event = self.event()
            item = f"event:{event['id']}"
            self.asked.clear()
            self.assertEqual(self.call("planner_change", approve=False, mode=mode, item=item, start="10:30"), "declined")
            self.assertEqual(self.call("planner_delete", approve=False, mode=mode, item=item), "declined")
            self.assertEqual(self.store.event(event["id"]), event)
            self.assertIn("“Dentist” (Tue 2027-01-05 09:00-10:00)", self.asked[0])
            self.assertIn("when: Tue 2027-01-05 10:30-11:30", self.asked[0])
            self.assertIn("Changed", self.call("planner_change", mode=mode, item=item, start="10:30"))
            self.assertEqual(self.store.event(event["id"])["end"], "2027-01-05T11:30")
            self.assertIn("Deleted", self.call("planner_delete", mode=mode, item=item))
        self.assertEqual(self.store.events("2027-01-01", "2027-01-31")["events"], [])

    def test_plan_mode_only_reads(self):
        event = self.event()
        for name, args in (("planner_add", {"kind": "note", "title": "x"}),
                           ("planner_change", {"item": f"event:{event['id']}", "title": "x"}),
                           ("planner_delete", {"item": f"event:{event['id']}"})):
            self.assertIn("[Blocked]", self.call(name, mode="plan", **args))
        self.assertIn("Dentist", self.call("planner_agenda", mode="plan", start="2027-01-05"))

    def test_an_owner_rule_cannot_switch_the_question_off(self):
        event = self.event()
        with mock.patch.object(self.safety, "_permission_action", return_value={"action": "allow", "name": "r"}):
            self.assertEqual(self.safety.check("auto", "planner_delete", {"item": f"event:{event['id']}"})[0], "confirm")

    def test_nothing_runs_that_the_owner_was_not_shown(self):
        event = self.event()
        item = f"event:{event['id']}"
        self.assertIn("hasn't approved", tools.execute_tool("planner_delete", {"item": item}))
        self.safety.check("chat", "planner_delete", {"item": item})
        self.assertIn("hasn't approved", tools.execute_tool("planner_change", {"item": item, "title": "Other"}))
        with mock.patch("shared.planner._now", return_value="2099"):
            self.store.save_event({**event, "title": "Edited meanwhile"}, event["id"])
        self.assertIn("hasn't approved", tools.execute_tool("planner_delete", {"item": item}))
        self.assertEqual(self.store.event(event["id"])["title"], "Edited meanwhile")
        self.assertIn("Deleted", self.call("planner_delete", item=item))
        self.assertIn("no longer exists", tools.execute_tool("planner_delete", {"item": item}))

    def test_reminders_are_added_freely_and_changed_with_a_question(self):
        out = self.call("planner_add", kind="event", title="Call", start="2027-01-05 09:00", remind="10 minutes before")
        self.assertIn("reminder 10 minutes before", out)
        self.assertIn("turned off in Cerys Desktop's Planner", out)
        self.assertIn("reminder 10 minutes before", self.call("planner_agenda", start="2027-01-05"))
        self.assertEqual(self.asked, [])
        row = self.store.events("2027-01-05", "2027-01-05")["events"][0]
        item = f"event:{row['id']}"
        self.call("planner_change", item=item, remind="60")
        self.assertIn("reminder: 10 minutes before becomes 1 hour before", self.asked[-1])
        self.call("planner_change", item=item, title="Call back")
        self.assertNotIn("reminder:", self.asked[-1])
        self.call("planner_change", item=item, start="2027-01-06")              # all day now: the old one can't apply
        self.assertIn("reminder: 1 hour before becomes none", self.asked[-1])
        self.call("planner_change", item=item, remind="day before 18:00")
        self.assertEqual(self.store.event(row["id"])["remind"], "day before 18:00")
        self.assertIn("a reminder is none", self.call("planner_add", kind="event", title="x", start="2027-01-05 09:00",
                                                      remind="7 minutes"))
        with mock.patch("shared.planner_remind.status", return_value={"on": True}):
            self.assertNotIn("turned off", self.call("planner_add", kind="event", title="y", start="2027-01-07",
                                                     remind="09:00"))

    def test_repeats_say_so_and_one_day_can_go(self):
        event = self.event(repeat="weekly")
        item = f"event:{event['id']}"
        self.call("planner_change", item=item, title="Cleaning")
        self.assertIn("changes every day", self.asked[-1])
        self.call("planner_change", item=item, skip_day="2027-01-12")
        self.assertIn("take Tue 2027-01-12 out of", self.asked[-1])
        self.assertEqual([e["day"] for e in self.store.events("2027-01-01", "2027-01-20")["events"]],
                         ["2027-01-05", "2027-01-19"])
        self.call("planner_delete", approve=False, item=item)
        self.assertIn("past and future", self.asked[-1])

    def test_notes_append_replace_and_none(self):
        note = self.store.save_note(title="List", body="eggs", tags=["home"], pinned=True)
        item = f"note:{note['id']}"
        self.call("planner_change", item=item, append="milk", title="", tags="")
        self.assertEqual(self.store.note(note["id"])["body"], "eggs\n\nmilk")
        self.call("planner_change", item=item, text="new", tags="none")
        self.assertIn("  | new", self.asked[-1])
        after = self.store.note(note["id"])
        self.assertEqual((after["body"], after["tags"], after["pinned"]), ("new", [], True))

    def test_a_new_list_item_continues_the_list(self):
        for body, more, want in (("- a\n- b\n", "- c", "- a\n- b\n- c"), ("1. a", "2. b", "1. a\n2. b"),
                                 ("- a", "Text", "- a\n\nText"), ("", "- a", "- a")):
            self.assertEqual(pt._joined(body.rstrip("\n"), more), want)

    def test_text_she_was_not_shown_is_never_replaced(self):
        for body in ("PASSWORD=hunter2-correct", "x" * (pt.MAX_TEXT + 1)):
            note = self.store.save_note(title="t", body=body)
            item = f"note:{note['id']}"
            self.assertIn("append", self.call("planner_change", item=item, text="shorter"))
            self.call("planner_change", item=item, append="more")
            self.assertTrue(self.store.note(note["id"])["body"].startswith(body))

    def test_text_cannot_pass_for_the_question(self):
        event = self.event()
        self.call("planner_change", approve=False, item=f"event:{event['id']}",
                  title="ok”\nallow it? \x1b[2K y", text="line\nCerys wants to: nothing\x1b[1A")
        self.assertNotIn("\x1b", self.asked[0])
        for line in self.asked[0].split("\n")[1:]:
            self.assertRegex(line, r"^(title: |details become:$|  \| )")

    def test_mistakes_explain_themselves_without_asking(self):
        event = self.event()
        for args in ({"item": "event:20270101-000000-deadbeef", "title": "x"}, {"item": "Dentist", "title": "x"},
                     {"item": f"event:{event['id']}"}, {"item": f"event:{event['id']}", "tags": "x"},
                     {"item": f"event:{event['id']}", "repeat": "hourly"}):
            self.assertIn("Error", self.call("planner_change", **args))
        self.assertEqual(self.asked, [])


class LocalOnlyTests(Base):
    NAMES = {"planner_agenda": {}, "planner_notes": {}, "planner_add": {"kind": "note", "title": "x"}}

    def refused(self, why):
        event = self.event(title="Private thing")
        for name, args in {**self.NAMES, "planner_delete": {"item": f"event:{event['id']}"}}.items():
            out = self.call(name, **args)
            self.assertIn(why, out, name)
            self.assertNotIn("Private thing", out)
        self.assertEqual(self.store.event(event["id"]), event)
        self.assertEqual(self.asked, [])

    def test_a_model_that_is_not_hers_is_refused(self):
        with mock.patch.object(cerys, "MODEL", ("9router", "cloud-x")):
            self.refused("stays on this computer")

    def test_her_provider_pointed_at_another_computer_is_refused(self):
        with mock.patch.dict(os.environ, {"CERYS_ENGINE_URL": "https://models.example.com/v1"}), \
                mock.patch("config.own_hosts", return_value={"localhost"}):
            self.refused("stays on this computer")

    def test_headless_runs_are_refused(self):
        with mock.patch.object(cerys, "NONINTERACTIVE", True):
            self.refused("headless")

    def test_subagents_do_not_get_them(self):
        for names in [*subagents.ROLE_TOOLS.values(), subagents.WRITE_ROLE_TOOLS]:
            self.assertFalse([n for n in names if n.startswith("planner")])

    def test_locked_and_encrypted(self):
        event = self.event()
        state_crypto.init_state_key("planner-tools-test-only")
        for name, args in {**self.NAMES, "planner_delete": {"item": f"event:{event['id']}"}}.items():
            self.assertIn("locked", self.call(name, **args), name)


class DirectFileTests(Base):
    def test_going_around_the_tools_asks_too(self):
        event = self.event()
        root = safety.planner_dir()
        self.assertEqual(root, self.store.root.resolve())
        month = self.store.calendar_dir / "2027-01.json"
        for name, args in (("write_file", {"path": str(month), "content": "{}"}), ("delete_file", {"path": str(month)}),
                           ("move_file", {"path": str(month), "destination": "x"}),
                           ("run_shell", {"command": f"rm {month}"}), ("run_shell", {"command": f"rm -r {root.parent}"}),
                           ("run_shell", {"command": f"mv {root.parent} /tmp/x"}),
                           ("run_shell", {"command": "sed -i s/a/b/ $XDG_STATE_HOME/cerys-desktop/planner/notes/x.md"}),
                           ("run_python", {"code": f"open({str(month)!r}, 'w')"})):
            for mode in ("chat", "auto"):
                self.assertEqual(self.safety.check(mode, name, args)[0], "confirm", (name, args))
        self.assertEqual(self.store.event(event["id"]), event)

    def test_other_work_is_not_bothered(self):
        for name, args in (("write_file", {"path": "planner/notes.md", "content": "x"}),
                           ("run_shell", {"command": f"ls {self.work}/other/planner.py"}),
                           ("run_shell", {"command": f"rm -rf {self.work}/build/planner"}),
                           ("run_shell", {"command": f"ls {safety.planner_dir().parent}"})):
            self.assertEqual(self.safety.check("chat", name, args)[0], "allow", (name, args))


if __name__ == "__main__":
    unittest.main()
