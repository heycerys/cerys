"""Scheduled tasks in the cockpit (ADR-0039). The brain is a stand-in; the scheduler is tested in Cerys's scripts/test_features.py."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.cockpit.gateway import ALLOWED_COMMANDS, EventHub, FakeSession, SessionHost, dispatch_command  # noqa: E402
from apps.cockpit.tasks_control import DemoTasks, TaskList  # noqa: E402


class BrainError(RuntimeError):
    pass


class TasksTest(unittest.TestCase):
    def setUp(self):
        self.asked, self.answer = [], {"task": {"id": 3, "name": "t"}}
        self.host = SessionHost(FakeSession(), EventHub())
        self.addCleanup(self.host.close)
        self.brain = SimpleNamespace(_module=lambda: SimpleNamespace(BrainError=BrainError), _client=lambda: SimpleNamespace(request=self._request), error="")
        self.host.tasks = TaskList(self.brain)

    def _request(self, *args):
        self.asked.append(args)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def run_command(self, kind, **fields):
        self.assertIn(kind, ALLOWED_COMMANDS)
        return dispatch_command(self.host, {"type": kind, **fields})

    def test_only_known_fields_are_passed_on(self):
        self.answer = {"enabled": True, "tasks": [{"id": 1, "name": "n", "surprise": "x", "log": [{"ts": 1, "status": "ok", "surprise": 1}]}]}
        info = self.run_command("tasks_get")
        self.assertTrue(info["available"] and info["on"])
        self.assertNotIn("surprise", str(info))
        self.assertEqual(info["tasks"][0]["log"], [{"ts": 1, "status": "ok", "summary": None}])

    def test_a_brain_that_is_away_or_old_says_so(self):
        self.answer = BrainError("can't reach the brain (ConnectError)")
        self.assertIn("can't reach", self.run_command("tasks_get")["error"])
        self.answer = BrainError("Not Found")
        self.assertIn("too old", self.run_command("tasks_get")["error"])
        self.answer = BrainError("no scheduled task #9")
        with self.assertRaisesRegex(ValueError, "no scheduled task #9"):
            self.run_command("tasks_run", id=9)
        self.brain._module = lambda: None
        self.assertFalse(self.run_command("tasks_get")["available"])

    def test_what_reaches_the_brain(self):
        self.run_command("tasks_save", task={"name": "t", "kind": "command", "command": "echo"})
        self.run_command("tasks_save", id=3, task={"name": "u", "kind": "command"})        # the kind of a task never changes
        self.run_command("tasks_change", id=3, enabled=True, approved=True, command="rm -rf x")
        self.run_command("tasks_run", id=3)
        self.answer = {"enabled": True}
        self.assertEqual(self.run_command("tasks_on", on=True), {"on": True})
        self.assertEqual(self.asked, [
            ("POST", "/api/tasks", {"name": "t", "kind": "command", "command": "echo"}), ("PUT", "/api/tasks/3", {"name": "u"}),
            ("PUT", "/api/tasks/3", {"enabled": True, "approved": True}), ("POST", "/api/tasks/3/run", None), ("PUT", "/api/tasks/enabled", {"enabled": True})])

    def test_a_save_never_approves_or_switches_on(self):
        for sneaky in ({"name": "t", "approved": True}, {"name": "t", "enabled": True}, {"id": 4}):
            with self.subTest(sneaky), self.assertRaises(ValueError):
                self.run_command("tasks_save", id=3, task=sneaky)
        self.assertEqual(self.asked, [])

    def test_wrong_values(self):
        for kind, fields in (("tasks_on", {"on": 1}), ("tasks_on", {}), ("tasks_run", {"id": "3/../../memory"}), ("tasks_run", {"id": True}), ("tasks_run", {"id": 0}),
                             ("tasks_change", {"id": 3}), ("tasks_change", {"id": 3, "enabled": "yes"}), ("tasks_save", {"task": []}), ("tasks_save", {})):
            with self.subTest(kind=kind, fields=fields), self.assertRaises(ValueError):
                self.run_command(kind, **fields)
        self.assertEqual(self.asked, [])

    def test_deleting_asks_first(self):
        with self.assertRaises(ValueError):
            self.run_command("data_delete", what="planner_task", id=3)
        self.assertEqual(self.asked, [])
        self.run_command("data_delete", what="planner_task", id=3, confirm=True)
        self.assertEqual(self.asked, [("DELETE", "/api/tasks/3", None)])

    def test_the_demo_has_the_same_shape(self):
        demo = TaskList(self.brain, demo=True)
        self.assertIsInstance(demo.demo, DemoTasks)
        self.assertFalse(demo.get()["on"])
        made = demo.save(None, {"name": "x", "kind": "command", "command": "rm x", "schedule": {"repeat": "daily", "time": "08:00"}})["task"]
        self.assertTrue(made["needs_approval"] and not made["enabled"])
        self.assertTrue(demo.change(made["id"], {"approved": True, "enabled": True})["task"]["enabled"])
        self.assertEqual(self.asked, [])


if __name__ == "__main__":
    unittest.main()
