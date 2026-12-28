"""Cerys's frontend-independent session tests.

Hermetic: a scripted LLM, temporary config/state, no network, no daemon.
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="cerys-session-")
os.environ["CERYS_DESK_CONFIG_DIR"] = str(Path(_TMP) / "cfg")
os.environ["XDG_STATE_HOME"] = str(Path(_TMP) / "state")
os.environ["XDG_RUNTIME_DIR"] = str(Path(_TMP) / "run")

import cerys
import llm
import modes
import session as session_mod


class ScriptedLLM:
    def __init__(self, replies):
        self.replies = list(replies)

    def __call__(self, conversation, system, **kwargs):
        on_token = kwargs.get("on_token")
        reply = self.replies.pop(0) if self.replies else "done"
        if isinstance(reply, dict):
            content = reply.get("content", "")
            calls = reply.get("calls", [])
        else:
            content, calls = reply, []
        if on_token and content:
            for chunk in content.split(" "):
                on_token(chunk + " ")
        return {
            "content": content,
            "tool_calls": calls,
            "raw_tool_calls": [{"name": c["tool"], "arguments": c.get("args", {}),
                                "id": f"call_{i}"} for i, c in enumerate(calls)],
            "usage": {"prompt": 10, "eval": 2, "llm_calls": 1},
        }


class SessionTest(unittest.TestCase):
    def setUp(self):
        self._old_llm = llm.chat_with_fallback
        self._old_say = cerys.VOICE.say
        cerys.VOICE.say = lambda text: None
        cerys._set_mode("chat", quiet=True)
        cerys.btw_history.clear()
        cerys.BTW_CANCEL.clear()
        self.events = []
        self.session = session_mod.CerysSession(project_context="")
        self.session.subscribe(self.events.append)

    def tearDown(self):
        self.session.close()
        llm.chat_with_fallback = self._old_llm
        cerys.VOICE.say = self._old_say

    def test_one_turn_streams_events_and_snapshot(self):
        llm.chat_with_fallback = ScriptedLLM(["Hello there."])
        reply = self.session.send("hi")
        self.assertEqual(reply, "Hello there.")
        kinds = [e["type"] for e in self.events]
        for required in ("user", "turn_start", "assistant_delta", "turn_end",
                         "snapshot", "done"):
            self.assertIn(required, kinds)
        self.assertFalse(self.session.busy())
        snap = self.session.snapshot()
        self.assertEqual(snap["mode"], cerys.MODE)
        self.assertIn(snap["model"], cerys.MODEL)

    def test_btw_side_channel_shows_up_in_the_frontend(self):
        llm.chat_with_fallback = ScriptedLLM(["Yes, the side channel works."])
        self.assertTrue(self.session.command("/btw does this work?"))
        kinds = [e["type"] for e in self.events]
        self.assertIn("assistant_delta", kinds)
        self.assertIn("turn_end", kinds)
        self.assertEqual(kinds[-1], "done")
        text = "".join(e.get("text", "") for e in self.events if e["type"] == "assistant_delta")
        self.assertIn("side channel works", text)

    def test_btw_reads_main_context_without_touching_transcript(self):
        llm.chat_with_fallback = ScriptedLLM(["main answer"])
        self.session.send("please fix the parser")
        main_before = [dict(m) for m in cerys.conversation]
        seen = {}

        def side_llm(conversation, system, **kwargs):
            seen["system"] = system
            seen["conversation"] = list(conversation)
            on_token = kwargs.get("on_token")
            if on_token:
                on_token("side answer")
            return {
                "content": "side answer",
                "tool_calls": [],
                "raw_tool_calls": [],
                "usage": {"prompt": 4, "eval": 2, "llm_calls": 1},
            }

        llm.chat_with_fallback = side_llm
        self.events.clear()
        reply = self.session.btw("what are we fixing?")
        self.assertEqual(reply, "side answer")
        self.assertEqual(cerys.conversation, main_before)
        self.assertIn("please fix the parser", seen["system"])
        self.assertIn("main answer", seen["system"])
        self.assertIn("read-only background", seen["system"])
        self.assertEqual(seen["conversation"][-1],
                         {"role": "user", "content": "what are we fixing?"})
        kinds = [e["type"] for e in self.events]
        self.assertIn("assistant_delta", kinds)
        self.assertNotIn("user", kinds)
        self.assertEqual(cerys.btw_history[0]["content"], "what are we fixing?")

    def test_btw_explicit_context_is_used_and_main_stays_read_only(self):
        llm.chat_with_fallback = ScriptedLLM(["contextual", "side"])
        self.session.send("remember alpha")
        before = [dict(m) for m in cerys.conversation]
        seen = {}

        def side_llm(conversation, system, **kwargs):
            seen["system"] = system
            return {
                "content": "side",
                "tool_calls": [],
                "raw_tool_calls": [],
                "usage": {"prompt": 1, "eval": 1, "llm_calls": 1},
            }

        llm.chat_with_fallback = side_llm
        self.session.btw("summarize", context="read-only snapshot token-42")
        self.assertIn("token-42", seen["system"])
        self.assertEqual(cerys.conversation, before)

    def test_modes_cycle_through_the_same_core(self):
        seen = []
        for _ in modes.MODE_ORDER:
            seen.append(self.session.next_mode())
        self.assertEqual(set(seen), set(modes.MODE_ORDER))

    def test_slash_command_state_updates(self):
        handled = self.session.command("/mode plan")
        self.assertTrue(handled)
        self.assertEqual(self.session.snapshot()["mode"], "plan")
        self.assertIn("mode", [e["type"] for e in self.events])

    def test_quit_command_emits_quit_instead_of_exiting(self):
        self.assertTrue(self.session.command("/quit"))
        self.assertIn("quit", [e["type"] for e in self.events])

    def test_tool_events_and_diff_review_revert(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "note.txt"
            path.write_text("before\n", encoding="utf-8")
            cerys.RAIL.tool("edit_file", {"path": str(path)})
            path.write_text("after\n", encoding="utf-8")
            cerys.RAIL.result("Edited note.txt")
            kinds = [e["type"] for e in self.events]
            self.assertIn("tool_call", kinds)
            self.assertIn("tool_result", kinds)
            self.assertIn("diff", kinds)

            self.assertTrue(self.session.revert(str(path)))
            self.assertEqual(path.read_text(encoding="utf-8"), "before\n")
            self.assertFalse(self.session.revert(str(path)))

    def test_diff_journal_survives_turns_and_reverts_everything(self):
        llm.chat_with_fallback = ScriptedLLM(["one", "two"])
        with tempfile.TemporaryDirectory() as tmp:
            first = Path(tmp) / "first.txt"
            second = Path(tmp) / "second.txt"
            first.write_text("first before\n", encoding="utf-8")
            second.write_text("second before\n", encoding="utf-8")

            self.session.send("turn one")
            cerys.RAIL.tool("write_file", {"path": str(first)})
            first.write_text("first after\n", encoding="utf-8")
            cerys.RAIL.result("wrote first")

            self.session.send("turn two")
            cerys.RAIL.tool("edit_file", {"path": str(second)})
            second.write_text("second after\n", encoding="utf-8")
            cerys.RAIL.result("edited second")

            edits = self.session.pending_edits()
            self.assertEqual(len(edits), 2)
            self.assertEqual({e["turn"] for e in edits}, {1, 2})
            self.assertEqual(self.session.snapshot()["edits"], 2)
            self.assertEqual(self.session.revert_all(), 2)
            self.assertEqual(first.read_text(encoding="utf-8"), "first before\n")
            self.assertEqual(second.read_text(encoding="utf-8"), "second before\n")
            self.assertEqual(self.session.pending_edits(), [])

    def _edit(self, path, text):
        cerys.RAIL.tool("write_file", {"path": str(path)})
        path.write_text(text, encoding="utf-8")
        cerys.RAIL.result("wrote")

    def _typed(self, line, confirm=None):
        """What a typed command prints, and the questions it asked."""
        import io
        from rich.console import Console
        out, asked = io.StringIO(), []
        with mock.patch.object(cerys, "console", Console(file=out, width=300, no_color=True)), \
                mock.patch.object(cerys, "_confirm", lambda q: asked.append(q) or bool(confirm)):
            self.assertTrue(self.session.command(line))
        return out.getvalue(), asked

    def test_edits_diff_and_revert_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            a, b = Path(tmp) / "a[1].txt", Path(tmp) / "b.txt"
            a.write_text("a0\n"), b.write_text("b0\n")
            self._edit(a, "a1\n"), self._edit(b, "b1\n"), self._edit(a, "a2\n")
            out, _ = self._typed("/edits")
            self.assertIn(f"1  {a}  (2 edits)", out)
            self.assertIn(f"2  {b}  (1 edit)", out)
            out, _ = self._typed("/diff 1")
            self.assertIn("+a2", out)
            self.assertNotIn("+b1", out)                    # with its "+": the temporary folder's name can have a "b1" in it

            _, asked = self._typed("/revert 1")
            self.assertEqual((a.read_text(), asked), ("a1\n", []))
            self.assertIn({"type": "reverted", "path": str(a)}, self.events)

            b.write_text("the owner's own work\n")          # changed after her edit: ask first
            _, asked = self._typed(f"/revert {b}", confirm=False)
            self.assertEqual((b.read_text(), len(asked)), ("the owner's own work\n", 1))
            _, asked = self._typed("/revert all", confirm=False)
            self.assertIn(str(b), asked[0])
            self.assertEqual(a.read_text(), "a1\n")
            self._typed("/revert all", confirm=True)
            self.assertEqual((a.read_text(), b.read_text()), ("a0\n", "b0\n"))
            self.assertIn("not edited any files", self._typed("/edits")[0])

    def test_attach_opens_one_file_and_goes_with_the_next_message_only(self):
        llm.chat_with_fallback = ScriptedLLM(["ok", "ok"])
        with tempfile.TemporaryDirectory() as tmp:
            note, other, secret = Path(tmp) / "my note.txt", Path(tmp) / "other.txt", Path(tmp) / ".env"
            for p in (note, other, secret):
                p.write_text("x")
            big = Path(tmp) / "big.log"
            big.write_bytes(b"x" * (session_mod.ATTACH_MAX_BYTES + 1))
            try:
                self.assertIn("Can't attach", self._typed(f"/attach {secret}")[0])
                self.assertIn("Can't attach", self._typed(f"/attach {big}")[0])
                self.assertIn("Can't attach", self._typed(f"/attach {tmp}")[0])
                self.assertIn("my note.txt", self._typed(f"/attach '{note}'")[0])
                self.assertTrue(cerys._safety.in_read_roots(note.resolve()))
                self.assertFalse(cerys._safety.in_read_roots(other.resolve()))
                self.session.send("look at this")
                self.session.send("and now?")
                said = [e["text"] for e in self.events if e["type"] == "user"]
                self.assertIn(f"Path: {note.resolve()}", said[0])
                self.assertTrue(said[0].endswith("look at this"))
                self.assertEqual(said[1], "and now?")
            finally:
                self.session.clear_read_roots()

    def test_usage_and_scratchpad_commands(self):
        out, _ = self._typed("/usage")
        self.assertIn("Session:", out)
        self.assertIn("Context:", out)
        with mock.patch.object(cerys, "TASK_NOTES", ["a [bold] note"]):
            self.assertIn("- a [bold] note", self._typed("/scratchpad")[0])

    def test_multi_path_patch_is_captured_and_scope_is_stated(self):
        with tempfile.TemporaryDirectory() as tmp:
            one = Path(tmp) / "one.txt"
            two = Path(tmp) / "two.txt"
            one.write_text("one\n", encoding="utf-8")
            two.write_text("two\n", encoding="utf-8")
            cerys.RAIL.tool("apply_patch", {"paths": [str(one), str(two)]})
            one.write_text("ONE\n", encoding="utf-8")
            two.write_text("TWO\n", encoding="utf-8")
            cerys.RAIL.result("patched")
            diffs = [e for e in self.events if e["type"] == "diff"]
            self.assertEqual(len(diffs), 2)
            self.assertTrue(all(e.get("revertible") for e in diffs))
            notices = [e for e in self.events
                       if e["type"] == "notice" and "Diff review covers" in e["markup"]]
            self.assertEqual(len(notices), 1)

    def test_prompt_hook_is_used_by_commands(self):
        seen = {}

        def ask(question, *, secret=False):
            seen["question"] = question
            seen["secret"] = secret
            return "answer"

        self.session.prompt_callback = ask
        self.assertEqual(cerys.ask("login?", secret=True), "answer")
        self.assertEqual(seen["question"], "login?")
        self.assertTrue(seen["secret"])

    def test_subagent_progress_is_its_own_event(self):
        cerys.RAIL.tool("spawn_subagent", {"task": "research the parser"})
        cerys.RAIL.result("subagent report")
        kinds = [e["type"] for e in self.events]
        self.assertIn("subagent", kinds)
        states = [e.get("state") for e in self.events if e["type"] == "subagent"]
        self.assertEqual(states, ["start", "done"])

    def test_cancel_stops_the_next_step(self):
        cerys.CANCEL.clear()
        self.session.cancel()
        self.assertTrue(cerys.CANCEL.is_set())
        cerys.CANCEL.clear()

    def test_headless_cli_refuses_without_a_session(self):
        from unittest import mock
        # No session in the temporary state dir; non-TTY means no prompt. The
        # gate refuses rather than silently entering.
        EntryGate_for_test = __import__("shared.auth", fromlist=["EntryGate"]).EntryGate
        EntryGate_for_test().lock()
        with mock.patch.object(cerys.sys.stdin, "isatty", return_value=False), \
                mock.patch.object(cerys.sys.stdout, "isatty", return_value=False):
            self.assertFalse(cerys._require_login())

    def test_attachment_read_root_is_read_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "attachments"
            root.mkdir()
            target = root / "notes.md"
            target.write_text("hello\n", encoding="utf-8")
            try:
                self.session.allow_read_root(str(target))
                self.assertIn(root.resolve(), cerys._safety.read_roots)
                self.assertEqual(
                    cerys._safety.check("chat", "read_file",
                                        {"path": str(target)})[0], "allow")
                self.assertEqual(
                    cerys._safety.check("chat", "write_file",
                                        {"path": str(target),
                                         "content": "x"})[0], "blocked")
            finally:
                self.session.clear_read_roots()
            self.assertEqual(cerys._safety.read_roots, [])

    def test_btw_streams_partial_answer_when_side_cancel_is_set(self):
        cerys.CANCEL.clear()
        cerys.BTW_CANCEL.clear()
        seen = {}

        def side_llm(conversation, system, **kwargs):
            should_stop = kwargs.get("should_stop")
            seen["should_stop"] = should_stop
            on_token = kwargs.get("on_token")
            if on_token:
                on_token("part")
            self.session.cancel_btw()
            seen["stopped"] = bool(should_stop and should_stop())
            return {
                "content": "part",
                "stopped": True,
                "tool_calls": [],
                "raw_tool_calls": [],
                "usage": {"prompt": 1, "eval": 1, "llm_calls": 1},
            }

        llm.chat_with_fallback = side_llm
        main_before = [dict(m) for m in cerys.conversation]
        reply = self.session.btw("quick question")
        self.assertEqual(reply, "part")
        self.assertTrue(seen["stopped"])
        self.assertFalse(cerys.CANCEL.is_set())
        text = "".join(e.get("text", "") for e in self.events if e["type"] == "assistant_delta")
        self.assertEqual(text, "part")
        self.assertEqual(cerys.conversation, main_before)

    def test_cancel_only_stops_main_and_clear_btw_stops_side(self):
        cerys.CANCEL.clear()
        cerys.BTW_CANCEL.clear()
        self.session.cancel()
        self.assertTrue(cerys.CANCEL.is_set())
        self.assertFalse(cerys.BTW_CANCEL.is_set())
        self.session.cancel_btw()
        self.assertTrue(cerys.BTW_CANCEL.is_set())
        cerys.CANCEL.clear()
        cerys.BTW_CANCEL.clear()
        cerys.btw_history.append({"role": "user", "content": "old"})
        self.session.clear_btw()
        self.assertEqual(cerys.btw_history, [])
        self.assertTrue(cerys.BTW_CANCEL.is_set())
        cerys.BTW_CANCEL.clear()

    def test_close_restores_console_and_hooks(self):
        capture = session_mod.CerysSession(capture_console=True)
        self.assertIsNot(cerys.console, self.session._orig_console)
        capture.close()
        self.assertIs(cerys.console, self.session._orig_console)
        self.assertIsNone(cerys.RAIL.on_event)


if __name__ == "__main__":
    unittest.main()


def test_thinking_level_from_the_apps_settings_is_saved(tmp_path, monkeypatch):
    """Cerys Desktop's Settings page changes her thinking level the way /think does, and a wrong one is refused."""
    import pytest

    import config
    monkeypatch.setenv("CERYS_DESK_CONFIG_DIR", str(tmp_path))
    monkeypatch.delenv("CERYS_THINK", raising=False)
    monkeypatch.setattr(cerys, "THINK", cerys.THINK)
    monkeypatch.setattr(cerys, "_cfg", dict(cerys._cfg))
    s = session_mod.CerysSession()
    try:
        s.set_think("low")
        assert cerys.THINK == s.snapshot()["think"] == "low"
        assert config.load()["think"] == "low"
        with pytest.raises(ValueError):
            s.set_think("extreme")
        assert cerys.THINK == "low"
    finally:
        s.close()
