"""/agents, and "start a coding job called X in Y", in both Repls. The brain is a stand-in (its side: scripts/test_agents.py and
scripts/test_job_ask.py)."""

import io
import time
import unittest
from unittest import mock

from rich.console import Console

import cerys
import brain_link
import llm
import session as session_mod


class Base(unittest.TestCase):
    def setUp(self):
        self.asked, self.answers = [], {}
        self.session = session_mod.CerysSession(project_context="")
        self.addCleanup(self.session.close)
        for patch in (mock.patch.object(brain_link.BrainClient, "request", self._request), mock.patch.object(cerys.VOICE, "say", lambda _t: None)):
            patch.start()
            self.addCleanup(patch.stop)
        self.addCleanup(setattr, cerys, "_JOB_WAITING", False)
        self.addCleanup(cerys.conversation.clear)
        cerys.conversation.clear()

    def _request(self, method, path, body=None, timeout=10.0):
        self.asked.append((method, path, body))
        answer = self.answers[(method, path)]
        if isinstance(answer, Exception):
            raise answer
        return answer.pop(0) if isinstance(answer, list) else answer

    def typed(self, line):
        out = io.StringIO()
        with mock.patch.object(cerys, "console", Console(file=out, width=300, no_color=True)):
            self.assertTrue(self.session.command(line))
        return out.getvalue()


class AgentsTest(Base):
    def test_the_list(self):
        now = time.time()
        row = {"name": "Claude Code", "device": "desk", "project": "garden", "state": "working", "doing": "editing files", "detail": "", "progress": None,
               "since": now - 300, "seen": now}
        self.answers = {("GET", "/api/agents"): {"agents": [row, {**row, "name": "OpenCode", "device": "laptop", "state": "waiting", "doing": "waiting for you"}],
                                                 "settings": {"on": True, "details": False, "hidden": []}, "now": now}}
        out = self.typed("/agents").splitlines()
        self.assertIn("OpenCode on laptop, garden: waiting for you", out[0])        # what needs them comes first
        self.assertIn("Claude Code on desk, garden: editing files (5 min)", out[1])

    def test_the_choices(self):
        settings = {"on": True, "details": False, "hidden": ["Old"]}
        self.answers = {("GET", "/api/agents"): {"agents": [], "settings": settings, "now": 0}, ("PUT", "/api/agents/settings"): {"settings": settings}}
        for line, body in (("/agents off", {"on": False}), ("/agents details on", {"details": True}), ("/agents hide My Diary", {"hidden": ["Old", "My Diary"]}),
                           ("/agents show old", {"hidden": []})):
            self.typed(line)
            self.assertEqual(self.asked[-1], ("PUT", "/api/agents/settings", body))
        self.asked.clear()
        self.assertIn("/agents hide|show", self.typed("/agents what"))
        self.assertEqual(self.asked, [])
        self.answers[("GET", "/api/agents")] = brain_link.BrainError("can't reach the brain")
        self.assertIn("can't be read", self.typed("/agents"))


class JobAskTest(Base):
    def test_it_goes_to_the_brain_and_not_to_her_model(self):
        self.answers = {("POST", "/api/jobs/ask"): [{"handled": True, "say": "Sure. Which folder should it go in?", "waiting": True},
                                                    {"handled": True, "say": "Started \"x\" in ~/Projects/x.", "waiting": False}]}
        with mock.patch.object(llm, "chat_with_fallback", side_effect=AssertionError("her model was asked")):
            self.assertIn("Which folder", self.session.send("start a coding job called x"))
            self.assertIn("Started", self.session.send("projects"))                    # the answer to her question
        self.assertEqual([m["role"] for m in cerys.conversation], ["user", "assistant"] * 2)
        self.assertEqual(self.asked[0][2]["text"], "start a coding job called x")

    def test_everything_else_is_hers(self):
        reply = {"content": "hi", "tool_calls": [], "raw_tool_calls": [], "usage": {}}
        with mock.patch.object(llm, "chat_with_fallback", return_value=reply) as model:
            self.session.send("how do I start a coding job?")
            self.assertEqual(self.asked, [])
            self.answers = {("POST", "/api/jobs/ask"): {"handled": False, "say": "", "waiting": False}}
            self.session.send("make a project called y in the woods")
            self.assertEqual(len(self.asked), 1)
        self.assertGreaterEqual(model.call_count, 2)

    def test_a_job_never_starts_another(self):
        with mock.patch.object(cerys, "NONINTERACTIVE", True):
            self.assertIsNone(cerys._asked_job("start a coding job called x in projects"))
        self.assertEqual(self.asked, [])

    def test_a_brain_that_is_away_says_so(self):
        self.answers = {("POST", "/api/jobs/ask"): brain_link.BrainError("can't reach the brain")}
        self.assertIn("can't start coding jobs", self.session.send("start a coding job called x in projects"))


if __name__ == "__main__":
    unittest.main()
