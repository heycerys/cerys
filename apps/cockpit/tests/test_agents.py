"""Agent View in the cockpit (ADR-0036). The brain is a stand-in; its own side is tested in Cerys's scripts/test_agents.py."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.cockpit.agents_control import AgentView  # noqa: E402
from apps.cockpit.gateway import ALLOWED_COMMANDS, EventHub, FakeSession, SessionHost, dispatch_command  # noqa: E402


class BrainError(RuntimeError):
    pass


class AgentViewTest(unittest.TestCase):
    def setUp(self):
        self.asked, self.answer = [], None
        self.host = SessionHost(FakeSession(), EventHub())
        self.addCleanup(self.host.close)
        brain = SimpleNamespace(_module=lambda: SimpleNamespace(BrainError=BrainError), _client=lambda: SimpleNamespace(request=self._request), error="")
        self.brain = brain
        self.host.agents = AgentView(brain)

    def _request(self, *args):
        self.asked.append(args)
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def run_command(self, kind, **fields):
        self.assertIn(kind, ALLOWED_COMMANDS)
        return dispatch_command(self.host, {"type": kind, **fields})

    def test_only_known_fields_are_passed_on(self):
        self.answer = {"agents": [{"id": "x", "name": "Claude Code", "state": "working", "surprise": "a prompt", "steps": [{"at": 1, "doing": "d", "surprise": 1}]}],
                       "settings": {"on": True, "details": False, "hidden": []}, "now": 5}
        info = self.run_command("agents_get")
        self.assertTrue(info["available"])
        self.assertNotIn("surprise", str(info))
        self.assertEqual(info["agents"][0]["steps"], [{"at": 1, "doing": "d", "detail": None, "ok": None}])

    def test_a_brain_that_is_away_or_old_says_so(self):
        self.answer = BrainError("can't reach the brain (ConnectError)")
        self.assertIn("can't reach", self.run_command("agents_get")["error"])
        self.answer = BrainError("Not Found")
        self.assertIn("too old", self.run_command("agents_get")["error"])
        self.brain._module, self.brain.error = lambda: None, "Cerys's brain link isn't available here"
        self.assertFalse(self.run_command("agents_get")["available"])

    def test_choices(self):
        self.answer = {"settings": {}}
        self.run_command("agents_set", details=True)
        self.run_command("agents_set", hidden=["garden"])
        self.assertEqual([a[2] for a in self.asked], [{"details": True}, {"hidden": ["garden"]}])
        for bad in ({}, {"on": "no"}, {"details": 1}, {"hidden": "garden"}, {"hidden": [1]}):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.run_command("agents_set", **bad)
        self.assertEqual(len(self.asked), 2)


if __name__ == "__main__":
    unittest.main()
