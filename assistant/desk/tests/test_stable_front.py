"""What a runner has read stays read: the front of a request (her instructions, then the tools) is the same from turn to turn,
and what changes goes at the very end, for that request only.

A runner keeps its reading up to the first character that changed. Without a graphics card, all of it again is minutes.
"""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="cerys-test-front-")
os.environ["CERYS_DESK_CONFIG_DIR"] = str(Path(_TMP) / "cfg")

import cerys
import llm
import tools


def said(text="", calls=()):
    raw = [{"name": n, "arguments": a, "id": f"c{i}"} for i, (n, a) in enumerate(calls)]
    return {"content": text, "tool_calls": [{"tool": c["name"], "args": c["arguments"], "id": c["id"]} for c in raw],
            "raw_tool_calls": raw, "usage": {"prompt": 10, "eval": 1}}


class StableFront(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        (Path(self.work.name) / "a.txt").write_text("the text of a\n")
        self.sent = []                       # (system, messages, tools) of every request
        for target, value in ((cerys, {"WORK_DIR": self.work.name, "MODE": "chat", "THINK": "high", "SESSION_FOCUS": ""}),
                              (tools, {"PROJECT_DIR": self.work.name})):
            for name, v in value.items():
                p = mock.patch.object(target, name, v)
                p.start()
                self.addCleanup(p.stop)
        for p in (mock.patch.object(cerys, "_refresh_model", lambda: cerys.MODEL), mock.patch.object(cerys, "_save_task_state", lambda: None)):
            p.start()
            self.addCleanup(p.stop)
        cerys._forget_conversation()
        self.addCleanup(cerys._forget_conversation)

    def turn(self, text, *replies):
        left = list(replies) or [said("Fine.")]

        def model(messages, system, **kw):
            self.sent.append((system, [dict(m) for m in messages], kw.get("tools_schema")))
            return left.pop(0) if len(left) > 1 else left[0]
        with mock.patch.object(llm, "chat_with_fallback", model):
            cerys.chat(text)

    def one_front(self):
        self.assertEqual(len({system for system, _, _ in self.sent}), 1)
        self.assertTrue(all(schema == self.sent[0][2] for _, _, schema in self.sent))

    def test_a_greeting_then_a_real_message(self):
        self.turn("hi")
        self.turn("What is the capital of Portugal?")
        self.turn("And of Spain?")
        self.one_front()
        self.assertEqual(self.sent[0][1], [{"role": "user", "content": "hi"}])                    # nothing to add, nothing added
        self.assertEqual(self.sent[1][1][-1]["content"], "What is the capital of Portugal?")      # the task is the message itself
        self.assertEqual(self.sent[2][1][-1]["content"], "And of Spain?")                         # the first question still stands above

    def test_the_task_is_said_again_when_the_conversation_was_shortened(self):
        self.turn("Build a small game")
        cerys.conversation[:] = [{"role": "user", "content": f"{cerys.compact.COMPACTION_HEADER}\nBuild a small game: the board is done."}]
        self.turn("Go on")
        end = self.sent[-1][1][-1]["content"]
        self.assertIn("## Current task", end)
        self.assertIn("Build a small game\n", end)
        self.assertTrue(end.endswith(f"{cerys._NOTES_END}\nGo on"), "their own words come last")
        self.turn("Look at this: " + "x" * 5000)
        self.assertTrue(self.sent[-1][1][-1]["content"].startswith("Look at this: "), "a long message isn't read twice")

    def test_after_a_result_she_is_reminded_of_the_last_question_not_of_the_first(self):
        # found on a real laptop: a 2B model ran the command, and then answered the first question once more
        for light in (False, True):
            with self.subTest(light=light), mock.patch.object(cerys, "LIGHT", light):
                cerys._forget_conversation()
                self.sent.clear()
                self.turn("What is the capital of Portugal?")
                self.turn("Run the command: ls", said(calls=[("run_shell", {"command": "ls"})]), said("Done."))
                last = self.sent[-1][1][-1]
                self.assertNotIn("Portugal", last["content"])
                if light:
                    self.assertEqual(last["role"], "tool", "in light mode there is nothing to add")
                else:
                    self.assertTrue(last["content"].endswith(f"{cerys._ASKED_LAST}Run the command: ls"))

    def test_reading_a_file_and_running_a_command(self):
        self.turn("Read a.txt and list the folder", said(calls=[("read_file", {"path": "a.txt"})]),
                  said(calls=[("run_shell", {"command": "ls"})]), said("Done."))
        self.assertEqual(len(self.sent), 3)
        self.one_front()
        self.assertIn("read a.txt", self.sent[1][1][-1]["content"])
        self.assertIn("ran ls", self.sent[2][1][-1]["content"])

    def test_what_was_sent_before_comes_back_unchanged(self):
        self.turn("Read a.txt", said(calls=[("read_file", {"path": "a.txt"})]), said("Done."))
        self.turn("Thanks")
        for (_, before, _), (_, after, _) in zip(self.sent, self.sent[1:]):
            kept = [{**m, "content": m["content"].split(f"{cerys._NOTES_END}\n")[-1]} for m in before if m["role"] != "user" or cerys._NOTES_END in m["content"] or not m["content"].startswith("[Harness]")]
            for old, new in zip(kept[:-1], after):
                self.assertEqual(old, new)
            self.assertEqual(kept[-1]["content"], after[len(kept) - 1]["content"].split(f"{cerys._NOTES_END}\n")[-1])

    def test_a_new_conversation(self):
        self.turn("Tell me about otters")
        cerys._forget_conversation()
        self.turn("Tell me about badgers")
        self.one_front()

    def test_notes_plan_mode_and_thinking_level(self):
        self.turn("Build a small game")
        cerys.tool_scratchpad("decided on pygame")
        tools.PLAN[:] = [{"step": "draw the board", "status": "pending"}]
        cerys.THINK = "low"
        cerys.MODE = "plan"
        self.turn("Go on with it")
        self.one_front()
        end = self.sent[-1][1][-1]["content"]
        for part in ("decided on pygame", "draw the board", "Reasoning level: low", "The mode has changed to plan", "READ ONLY"):
            self.assertIn(part, end)

    def test_from_plan_to_build_she_is_told_about_the_sandbox(self):
        with mock.patch.object(cerys.confined, "active", lambda: True):
            cerys.MODE = "plan"
            self.turn("Plan a small game")
            self.assertNotIn("## Sandbox", self.sent[-1][0])
            cerys.MODE = "chat"
            self.assertIn("## Sandbox", cerys.request_notes())

    def test_a_new_conversation_starts_in_the_mode_of_now(self):
        self.turn("hi")
        cerys._forget_conversation()
        cerys.MODE = "plan"
        self.turn("Plan a small game")
        self.assertIn("## Plan mode", self.sent[-1][0])
        self.assertNotIn("The mode has changed", self.sent[-1][1][-1]["content"])

    def test_the_notes_are_never_kept_and_never_inside_a_result(self):
        self.turn("Read a.txt", said(calls=[("read_file", {"path": "a.txt"})]), said("Done."))
        self.assertNotIn(cerys._NOTES_HEAD, str(cerys.conversation))
        self.assertEqual([m["role"] for m in self.sent[1][1][-2:]], ["tool", "user"])
        self.assertNotIn(cerys._NOTES_HEAD, self.sent[1][1][-2]["content"])

    def test_a_template_that_wants_the_roles_to_take_turns(self):
        tries = []

        def model(messages, system, **kw):
            tries.append([m["role"] for m in messages])
            if len(tries) == 1:
                return said(calls=[("read_file", {"path": "a.txt"})])
            if messages[-1]["role"] == "user":
                raise llm.LLMError("conversation roles must alternate user/assistant")
            return said("Done.")
        with mock.patch.object(llm, "chat_with_fallback", model), mock.patch.object(cerys, "_NOTES_IN_RESULT", set()):
            self.assertEqual(cerys.chat("Read a.txt"), "Done.")
        self.assertEqual([t[-1] for t in tries], ["user", "user", "tool"])


if __name__ == "__main__":
    unittest.main()
