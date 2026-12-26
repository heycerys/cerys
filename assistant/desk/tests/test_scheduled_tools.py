"""Scheduled tasks in both Repls: /tasks and her two tools. The brain is a stand-in (its side: scripts/test_features.py)."""

import unittest
from pathlib import Path
from unittest import mock

import cerys
import brain_link
import safety
import scheduled_tools
from .test_agents_and_jobs import Base


def task(**more):
    return {"id": 3, "name": "Backup", "kind": "command", "schedule": {"repeat": "daily", "time": "08:00"}, "when": "every day at 8:00 AM", "enabled": True,
            "running": False, "waiting": False, "needs_approval": False, "risks": [], "next_run": 1798300000, "last_run": None, "last_status": None,
            "last_result": "", "command": "tar czf b.tgz notes", "prompt": "", "cwd": "", **more}


RISKY = task(id=4, name="Tidy", command="rm -f old.log", needs_approval=True, enabled=False, next_run=None, risks=["can delete files (rm)"])


class CommandTest(Base):
    def setUp(self):
        super().setUp()
        self.answers = {("GET", "/api/tasks"): {"enabled": True, "tasks": [task(last_status="error", last_run=1798200000, last_result="(exit 1)\nno space"), RISKY]}}

    def test_the_list(self):
        out = self.typed("/tasks")
        self.assertIn("#3 Backup, every day at 8:00 AM: next ", out)
        self.assertIn("; failed ", out)
        self.assertIn("waits for your approval: it can delete files (rm) (/tasks approve 4)", out)
        self.assertIn("rm -f old.log", out)                       # what is to be approved can be read
        self.assertNotIn("tar czf", out)
        self.answers[("GET", "/api/tasks")]["enabled"] = False
        self.assertIn("switched off: nothing runs by itself", self.typed("/tasks"))
        self.answers[("GET", "/api/tasks")]["tasks"] = []
        self.assertIn("Nothing runs by itself yet", self.typed("/tasks"))

    def test_changes(self):
        self.answers |= {("PUT", "/api/tasks/enabled"): {"enabled": False}, ("PUT", "/api/tasks/3"): {"task": task(enabled=False)},
                         ("PUT", "/api/tasks/4"): {"task": {**RISKY, "needs_approval": False, "enabled": True}},
                         ("POST", "/api/tasks/3/run"): {"status": "ok", "summary": "(exit 0)\nall good"}, ("DELETE", "/api/tasks/3"): {"deleted": True}}
        for line, want in (("/tasks off", ("PUT", "/api/tasks/enabled", {"enabled": False})), ("/tasks pause 3", ("PUT", "/api/tasks/3", {"enabled": False})),
                           ("/tasks resume #3", ("PUT", "/api/tasks/3", {"enabled": True})), ("/tasks approve 4", ("PUT", "/api/tasks/4", {"approved": True, "enabled": True})),
                           ("/tasks run 3", ("POST", "/api/tasks/3/run", None)), ("/tasks delete 3", ("DELETE", "/api/tasks/3", None))):
            with self.subTest(line):
                self.asked.clear()
                self.typed(line)
                self.assertIn(want, self.asked)
        self.assertIn("all good", self.typed("/tasks run 3"))
        self.assertIn("no space", self.typed("/tasks show 3"))

    def test_nothing_happens_by_mistake(self):
        for line, says in (("/tasks approve 3", "nothing to approve"), ("/tasks delete 9", "no task #9"), ("/tasks delete", "/tasks on|off"), ("/tasks delete all", "/tasks on|off")):
            with self.subTest(line):
                self.assertIn(says, self.typed(line))
        self.assertEqual({m for m, *_ in self.asked}, {"GET"})
        self.answers[("GET", "/api/tasks")] = brain_link.BrainError("can't reach the brain")
        self.assertIn("can't reach the brain", self.typed("/tasks"))


class ToolTest(Base):
    ARGS = {"name": "Tidy", "kind": "command", "repeat": "daily", "time": "08:00", "command": "rm -f old.log"}

    def setUp(self):
        super().setUp()
        scheduled_tools._shown.clear()
        self.answers = {("POST", "/api/tasks"): {"task": RISKY}, ("GET", "/api/tasks"): {"enabled": False, "tasks": []}}

    def test_the_owner_is_asked_in_every_mode(self):
        guard = safety.Safety([Path.cwd()])
        question = guard.needs_confirmation("schedule_task", self.ARGS)
        self.assertIn("run `rm -f old.log`, every day at 08:00, by itself", question)
        self.assertIn("schedule_task", safety.PLANNER_ASK)
        self.assertTrue(guard.blocked("plan", "schedule_task"))
        self.assertIsNone(guard.blocked("plan", "list_scheduled_tasks"))

    def test_only_what_was_shown_and_never_the_second_yes(self):
        run = cerys.TOOLS["schedule_task"]["function"]
        self.assertIn("hasn't approved exactly this", run(**self.ARGS))
        scheduled_tools.describe(self.ARGS)
        self.assertIn("hasn't approved exactly this", run(**{**self.ARGS, "command": "rm -rf other"}))
        self.assertEqual(self.asked, [])
        said = run(**self.ARGS)
        self.assertIn("/tasks approve 4", said)
        self.assertIn("switched off right now", said)
        self.assertEqual(self.asked[0], ("POST", "/api/tasks", {"name": "Tidy", "kind": "command", "schedule": {"repeat": "daily", "time": "08:00"}, "command": "rm -f old.log", "cwd": ""}))
        self.assertNotIn("approved", str(self.asked))
        self.assertIn("hasn't approved exactly this", run(**self.ARGS))            # one yes is for one task

    def test_wrong_arguments_and_headless(self):
        run = cerys.TOOLS["schedule_task"]["function"]
        for bad in ({"kind": "x"}, {"repeat": "yearly"}, {"time": "late"}, {"command": ""}, {"repeat": "weekly", "weekday": 9}, {"repeat": "once"}):
            with self.subTest(bad):
                self.assertIsNone(scheduled_tools.describe({**self.ARGS, **bad}))
                self.assertTrue(run(**{**self.ARGS, **bad}).startswith("Error: "))
        scheduled_tools.describe(self.ARGS)
        with mock.patch.object(scheduled_tools, "headless", lambda: True):
            self.assertIn("nobody is here", run(**self.ARGS))
        self.assertEqual(self.asked, [])

    def test_a_one_off_is_exact_in_any_time_zone(self):
        at = scheduled_tools._request({**self.ARGS, "repeat": "once", "at": "2035-01-02T08:00"})["schedule"]["at"]
        self.assertRegex(at, r"^2035-01-02T08:00:00[+-]\d\d:\d\d$")


if __name__ == "__main__":
    unittest.main()
