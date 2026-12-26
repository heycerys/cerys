"""P1.8 — structured ask_user tool, hooks, CLI prompt, safety (temp dirs only)."""

import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from rich.console import Console

import cerys
import questions
import safety
import session as session_mod
import tools


class AskUserTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self._old_prompt = getattr(cerys.RAIL, "prompt", None)
        self._old_noninteractive = cerys.NONINTERACTIVE
        self._old_default_ask = cerys._default_ask
        self._old_console = cerys.console
        cerys.RAIL.prompt = None
        cerys.NONINTERACTIVE = False
        self._buf = io.StringIO()
        cerys.console = Console(file=self._buf, width=100, force_terminal=False,
                                no_color=True, highlight=False)

    def tearDown(self):
        cerys.RAIL.prompt = self._old_prompt
        cerys.NONINTERACTIVE = self._old_noninteractive
        cerys._default_ask = self._old_default_ask
        cerys.console = self._old_console
        self.tmp.cleanup()

    def _hook(self, result):
        seen = []
        def hook(payload):
            seen.append(dict(payload))
            return result
        cerys.RAIL.prompt = hook
        return seen

    def test_normalize_validation_limits_and_prompt_text(self):
        seen = self._hook("1")
        out = tools.execute_tool("ask_user", {
            "prompt": "Which approach?", "header": "A" * 200,
            "options": '["Fast", "Safe", "Cheap"]', "timeout_s": 9999})
        self.assertIn("Selected: Fast", out)
        p = seen[0]
        self.assertEqual(len(p["header"]), 80)
        self.assertEqual(p["options"], ["Fast", "Safe", "Cheap"])
        self.assertEqual(p["timeout_s"], 3600)
        self.assertFalse(p["secret"])
        self.assertTrue(p["free_form"])
        self.assertFalse(p["multi_select"])
        self.assertIn("[AAAA", p["question"])
        self.assertIn("1. Fast", p["question"])
        self.assertIn("Enter an option number", p["question"])
        self.assertIn("Error: prompt is empty", tools.execute_tool("ask_user", {"prompt": " "}))
        self.assertIn("free_form=false", tools.execute_tool(
            "ask_user", {"prompt": "q", "free_form": False}))
        self.assertIn("options must be", tools.execute_tool(
            "ask_user", {"prompt": "q", "options": "[not json"}))
        self.assertIn("timeout_s must be", tools.execute_tool(
            "ask_user", {"prompt": "q", "timeout_s": "soon"}))
        many = [f"o{i}" for i in range(30)]
        seen2 = self._hook("o0")
        cerys.tool_ask_user(prompt="many", options=many)
        self.assertEqual(len(seen2[0]["options"]), 20)
        # newline-separated options (prompt-mode models pass strings)
        parsed = questions.parse_options("one\ntwo\n\nthree")
        self.assertEqual(parsed, ["one", "two", "three"])

    def test_single_multi_freeform_and_option_matching(self):
        options = ["Red", "Green", "Blue"]
        cases = [
            ("2", False, True, "Selected: Green"),
            ("blue", False, True, "Selected: Blue"),
            ("1,3", True, True, "Selected: Red, Blue"),
            ("Red; Blue", True, True, "Selected: Red, Blue"),
            ("1 3", True, True, "Selected: Red, Blue"),
            ("something else", False, True, "Answer: something else"),
            ("something else", False, False, "Invalid choice"),
            (["Green", "Blue"], True, True, "Selected: Green, Blue"),
            (["custom"], False, True, "Answer: custom"),
            ("", False, True, "User cancelled"),
        ]
        for raw, multi, free, expected in cases:
            self._hook(raw)
            out = cerys.tool_ask_user(prompt="Pick", options=options,
                                      multi_select=multi, free_form=free)
            self.assertIn(expected, out, (raw, multi, free, out))
        # free-form with no options
        self._hook("anything")
        self.assertEqual(cerys.tool_ask_user(prompt="Say"), "Answer: anything")

    def test_timeout_cancel_and_hook_exceptions(self):
        self._hook(None)
        out = cerys.tool_ask_user(prompt="q", timeout_s=5)
        self.assertIn("Timed out after 5s", out)
        self._hook(None)
        self.assertIn("No answer (timed out)", cerys.tool_ask_user(prompt="q", timeout_s=0))
        self._hook("")
        self.assertIn("cancelled", cerys.tool_ask_user(prompt="q"))
        def raises_timeout(payload):
            raise TimeoutError()
        cerys.RAIL.prompt = raises_timeout
        self.assertIn("Timed out", cerys.tool_ask_user(prompt="q", timeout_s=3))
        def raises_eof(payload):
            raise EOFError()
        cerys.RAIL.prompt = raises_eof
        self.assertIn("cancelled", cerys.tool_ask_user(prompt="q"))
        self._hook(42)
        self.assertEqual(cerys.tool_ask_user(prompt="q"), "Answer: 42")

    def test_cli_prompt_nonsecret_and_secret_explicit(self):
        calls = []
        def fake_default_ask(prompt, *, secret=False):
            calls.append((prompt, secret))
            return "hidden-value"
        cerys._default_ask = fake_default_ask
        with mock.patch("builtins.input", return_value="2") as inp:
            out = cerys.tool_ask_user(prompt="Pick", header="H", options=["A", "B"])
        self.assertIn("Selected: B", out)
        self.assertTrue(inp.called)
        self.assertEqual(calls, [])
        self.assertIn("1. A", self._buf.getvalue())
        # secret is only used when explicitly requested
        out = cerys.tool_ask_user(prompt="Enter secret", secret=True)
        self.assertEqual(out, "Answer: hidden-value")
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][1])
        self.assertIn("Enter secret", calls[0][0])

    def test_cli_timeout_on_tty(self):
        with mock.patch.object(cerys, "_stdin_is_tty", return_value=True), \
             mock.patch("select.select", return_value=([], [], [])):
            raw = cerys._cli_ask_question({"question": "q", "timeout_s": 2})
        self.assertIsNone(raw)

    def test_noninteractive_never_blocks(self):
        called = []
        cerys.RAIL.prompt = lambda payload: called.append(payload) or "1"
        cerys.NONINTERACTIVE = True
        out = cerys.tool_ask_user(prompt="q", options=["a", "b"])
        self.assertIn("non-interactive", out)
        self.assertEqual(called, [])

    def test_safety_neutral_and_allowed_in_plan_mode(self):
        self.assertIn("ask_user", safety.NEUTRAL_TOOLS)
        s_ask = safety.Safety([self.root], trust=False)
        s_trust = safety.Safety([self.root], trust=True)
        args = {"prompt": "q", "options": ["a"]}
        self.assertEqual(s_ask.check("plan", "ask_user", args)[0], "allow")
        self.assertEqual(s_ask.check("chat", "ask_user", args)[0], "allow")
        self.assertEqual(s_trust.check("plan", "ask_user", args)[0], "allow")
        self.assertEqual(s_trust.check("plan", "subagent_spawn", {"role": "write"})[0], "blocked")

    def test_session_question_hook_and_additive_question_event(self):
        events = []
        session = session_mod.CerysSession()
        session.subscribe(events.append)
        try:
            seen = []
            session.question_callback = lambda p: seen.append(dict(p)) or "2"
            out = cerys.tool_ask_user(header="Pick", prompt="Choose", options=["Alpha", "Beta"])
            self.assertIn("Selected: Beta", out)
            self.assertEqual(seen[0]["prompt"], "Choose")
            q_events = [e for e in events if e.get("type") == "question"]
            self.assertTrue(q_events)
            ev = q_events[-1]
            self.assertEqual(ev["header"], "Pick")
            self.assertEqual(ev["options"], ["Alpha", "Beta"])
            self.assertIn("1. Alpha", ev["question"])
            self.assertNotIn("Beta", str(ev.get("answer", "")))
            self.assertIs(getattr(cerys.RAIL.prompt, "__self__", None), session)
        finally:
            session.close()
        self.assertIs(cerys.RAIL.prompt, self._old_prompt)

    def test_schema_binding_and_types(self):
        schema = {t["function"]["name"]: t["function"] for t in tools.build_ollama_tools()}
        self.assertIn("ask_user", schema)
        params = schema["ask_user"]["parameters"]
        self.assertEqual(params["required"], ["prompt"])
        props = params["properties"]
        self.assertEqual(props["options"]["type"], "array")
        self.assertEqual(props["options"]["items"]["type"], "string")
        self.assertEqual(props["multi_select"]["type"], "boolean")
        self.assertEqual(props["free_form"]["type"], "boolean")
        self.assertEqual(props["timeout_s"]["type"], "integer")
        self.assertEqual(props["secret"]["type"], "boolean")
        self.assertIs(tools.TOOLS["ask_user"]["function"], tools.ask_user)


if __name__ == "__main__":
    unittest.main()
