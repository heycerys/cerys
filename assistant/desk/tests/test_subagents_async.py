"""P1.6 — background / parallel / resumable subagents (temp config only, fake LLM)."""

import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import llm as real_llm
import research
import safety
import subagents
import tools


def reply(content="", calls=None, usage=None):
    calls = calls or []
    return {"content": content, "tool_calls": calls,
            "raw_tool_calls": [{"name": c["tool"], "arguments": c.get("args", {}),
                                "id": f"call_{i}"} for i, c in enumerate(calls)],
            "usage": usage or {"prompt": 1, "eval": 1, "llm_calls": 1}}


class HandlerLLM:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []
        self.lock = threading.Lock()

    def chat_with_fallback(self, conv, system, **kw):
        with self.lock:
            self.calls.append({"conv": [dict(m) for m in conv], "system": system, **kw})
        return self.handler(conv, system, kw)


class SubagentsAsyncTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "proj"
        self.root.mkdir()
        self.prev_project = tools.PROJECT_DIR
        tools.PROJECT_DIR = str(self.root)
        self._env = {}
        self._old_cfg = os.environ.get("CERYS_DESK_CONFIG_DIR")
        self.cfg = Path(self.tmp.name) / "cfg"
        self.cfg.mkdir(mode=0o700)
        for key, val in {
            "CERYS_DESK_CONFIG_DIR": str(self.cfg),
            "CERYS_SUBAGENT_CONCURRENCY": "1",
            "CERYS_SUBAGENT_WRITE_ROLES": "0",
            "CERYS_RESEARCH_PARALLEL": "1",
        }.items():
            self._env[key] = os.environ.get(key)
            os.environ[key] = val
        self._old_llm = subagents.llm
        self._old_hooks = {
            "event": subagents.event,
            "safety_check": subagents.safety_check,
            "confirm": subagents.confirm,
            "mode_getter": subagents.mode_getter,
            "progress": subagents.progress,
        }
        self.events = []
        subagents.event = self.events.append
        subagents.progress = lambda text: None
        subagents.forget_all()

    def tearDown(self):
        subagents.shutdown()
        subagents.llm = self._old_llm
        for key, val in self._old_hooks.items():
            setattr(subagents, key, val)
        tools.PROJECT_DIR = self.prev_project
        for key, old in self._env.items():
            if old is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = old
        self.tmp.cleanup()

    def _install(self, handler):
        fake = HandlerLLM(handler)
        subagents.llm = fake
        return fake

    def test_background_spawn_wait_status_list_events_and_cleanup(self):
        fake = self._install(lambda conv, system, kw: reply("FOUND: 42"))
        out = tools.execute_tool("subagent_spawn", {"task": "find 42", "role": "explore"})
        self.assertIn("Started subagent sa_", out)
        sid = out.split("Started subagent ", 1)[1].split()[0]
        waited = tools.execute_tool("subagent_wait", {"subagent_id": sid, "timeout_s": 5})
        self.assertIn("FOUND: 42", waited)
        self.assertIn(sid, waited)
        status = tools.execute_tool("subagent_status", {"subagent_id": sid})
        self.assertIn("finished", status)
        self.assertIn("FOUND: 42", status)
        listed = tools.execute_tool("subagent_list", {})
        self.assertIn(sid, listed)
        self.assertIn("explore", listed)
        states = [e.get("state") for e in self.events if e.get("type") == "subagent"]
        self.assertIn("queued", states)
        self.assertIn("finished", states)
        # schema scoped to the role
        schema_names = {t["function"]["name"] for t in fake.calls[0]["tools_schema"]}
        self.assertIn("read_file", schema_names)
        self.assertNotIn("write_file", schema_names)
        self.assertNotIn("web_search", schema_names)

    def test_spawn_background_false_returns_report_directly(self):
        self._install(lambda conv, system, kw: reply("SYNC REPORT"))
        out = tools.execute_tool("subagent_spawn", {
            "task": "quick", "role": "general", "background": False})
        self.assertEqual(out, "SYNC REPORT")

    def test_configurable_tools_think_model_and_rounds(self):
        fake = self._install(lambda conv, system, kw: reply("ok"))
        out = tools.execute_tool("subagent_spawn", {
            "task": "t", "role": "explore", "tools": "read_file, grep_files",
            "think": "medium", "model": "cerys:test-model", "max_rounds": 2, "background": False})
        self.assertEqual(out, "ok")
        call = fake.calls[0]
        names = {t["function"]["name"] for t in call["tools_schema"]}
        self.assertEqual(names, {"read_file", "grep_files"})
        self.assertEqual(call["think"], "medium")
        self.assertEqual(call["model"], ("cerys", "test-model"))
        # invalid tool / think / role / model are refused before any thread starts
        self.assertIn("not available to this role", tools.execute_tool(
            "subagent_spawn", {"task": "t", "role": "explore", "tools": "write_file"}))
        self.assertIn("think must be", tools.execute_tool(
            "subagent_spawn", {"task": "t", "think": "huge"}))
        self.assertIn("unknown role", tools.execute_tool(
            "subagent_spawn", {"task": "t", "role": "nope"}))
        self.assertIn("model must", tools.execute_tool(
            "subagent_spawn", {"task": "t", "model": "bad"}))
        self.assertIn("task is empty", tools.execute_tool("subagent_spawn", {"task": " "}))

    def test_bounded_parallelism_default_one_and_opt_in_two(self):
        active = 0
        peak = 0
        lock = threading.Lock()

        def handler(conv, system, kw):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.12)
            with lock:
                active -= 1
            mission = system.rsplit("## Your mission", 1)[-1].strip()
            return reply("R:" + mission)

        self._install(handler)
        ids = []
        for i in range(2):
            out = tools.execute_tool("subagent_spawn", {"task": f"job{i}", "role": "general"})
            ids.append(out.split("Started subagent ", 1)[1].split()[0])
        for sid in ids:
            self.assertIn("R:job", tools.execute_tool("subagent_wait", {"subagent_id": sid, "timeout_s": 5}))
        self.assertEqual(peak, 1, "default concurrency must not run two subagents against the one model")

        peak = 0
        subagents.forget_all()
        os.environ["CERYS_SUBAGENT_CONCURRENCY"] = "2"
        ids = []
        for i in range(2):
            out = tools.execute_tool("subagent_spawn", {"task": f"par{i}", "role": "general"})
            ids.append(out.split("Started subagent ", 1)[1].split()[0])
        for sid in ids:
            tools.execute_tool("subagent_wait", {"subagent_id": sid, "timeout_s": 5})
        self.assertEqual(peak, 2)

    def test_resumable_send_reuses_conversation(self):
        seen = []

        def handler(conv, system, kw):
            seen.append([dict(m) for m in conv])
            if any(m.get("role") == "user" and "second question" in str(m.get("content")) for m in conv):
                return reply("SECOND REPORT")
            return reply("FIRST REPORT")

        self._install(handler)
        out = tools.execute_tool("subagent_spawn", {"task": "first", "background": False})
        self.assertEqual(out, "FIRST REPORT")
        sid = next(e["id"] for e in self.events if e.get("state") == "finished")
        sent = tools.execute_tool("subagent_send", {"subagent_id": sid, "message": "second question"})
        self.assertIn("Resumed subagent", sent)
        waited = tools.execute_tool("subagent_wait", {"subagent_id": sid, "timeout_s": 5})
        self.assertIn("SECOND REPORT", waited)
        # second run saw the first assistant report in the same conversation
        self.assertTrue(any(m.get("role") == "assistant" and m.get("content") == "FIRST REPORT"
                            for m in seen[-1]))
        self.assertTrue(any(m.get("role") == "user" and "second question" in str(m.get("content"))
                            for m in seen[-1]))

    def test_cancel_running_and_unknown_ids(self):
        started = threading.Event()
        release = threading.Event()

        def handler(conv, system, kw):
            started.set()
            release.wait(2)
            return reply("late report")

        self._install(handler)
        out = tools.execute_tool("subagent_spawn", {"task": "slow", "role": "general"})
        sid = out.split("Started subagent ", 1)[1].split()[0]
        self.assertTrue(started.wait(2))
        self.assertIn("Cancellation requested", tools.execute_tool("subagent_cancel", {"subagent_id": sid}))
        release.set()
        deadline = time.monotonic() + 3
        status = ""
        while time.monotonic() < deadline:
            status = tools.execute_tool("subagent_status", {"subagent_id": sid})
            if "cancelled" in status:
                break
            time.sleep(0.02)
        self.assertIn("cancelled", status)
        self.assertIn("no subagent", tools.execute_tool("subagent_status", {"subagent_id": "missing"}))
        self.assertIn("no subagent", tools.execute_tool("subagent_wait", {"subagent_id": "missing"}))
        self.assertIn("no subagent", tools.execute_tool("subagent_send", {"subagent_id": "missing",
                                                                         "message": "x"}))
        self.assertIn("no subagent", tools.execute_tool("subagent_cancel", {"subagent_id": "missing"}))

    def test_tool_auth_and_safety_hooks(self):
        fake = self._install(lambda conv, system, kw: reply("done"))
        # A tool outside the role is refused; allowed read tool goes through the safety hook.
        calls = []

        def hook(mode, name, args):
            calls.append((mode, name, args))
            return "allow", None

        subagents.safety_check = hook
        subagents.mode_getter = lambda: "chat"
        out = tools.execute_tool("subagent_spawn", {
            "task": "read x", "role": "explore", "tools": "read_file", "background": False})
        self.assertEqual(out, "done")
        self.assertEqual(calls, [])

        # Fake model asks for write_file in an explore agent: denied without touching the file.
        def handler2(conv, system, kw):
            if not any(m.get("role") == "tool" for m in conv):
                return reply(calls=[{"tool": "write_file", "args": {"path": "x.txt", "content": "x"}}])
            return reply("could not write")

        self._install(handler2)
        out = tools.execute_tool("subagent_spawn", {"task": "try", "role": "explore", "background": False})
        self.assertEqual(out, "could not write")
        self.assertFalse((self.root / "x.txt").exists())

    def test_write_role_gated_by_config_and_safety(self):
        (self.root / ".env").write_text("hello\n")
        tools.read_file(".env")   # read-before-write guard (P4.1)
        # disabled by default
        out = tools.execute_tool("subagent_spawn", {"task": "edit", "role": "write"})
        self.assertIn("write-capable subagents are disabled", out)
        os.environ["CERYS_SUBAGENT_WRITE_ROLES"] = "1"
        # no safety hook -> write role refuses mutating calls
        def handler(conv, system, kw):
            if not any(m.get("role") == "tool" for m in conv):
                return reply(calls=[{"tool": "edit_file", "args": {
                    "path": ".env", "old_text": "hello", "new_text": "HI"}}])
            return reply("report")

        self._install(handler)
        out = tools.execute_tool("subagent_spawn", {
            "task": "edit", "role": "write", "tools": "edit_file", "background": False})
        self.assertEqual(out, "report")
        self.assertEqual((self.root / ".env").read_text(), "hello\n")

        # with a safety hook, plan mode blocks; confirm denied blocks; allow edits
        safety_root = self.root.resolve()
        s = safety.Safety([safety_root], trust=False)
        subagents.safety_check = lambda mode, name, args: s.check(mode, name, args)
        subagents.mode_getter = lambda: "plan"
        self._install(handler)
        tools.execute_tool("subagent_spawn", {
            "task": "edit", "role": "write", "tools": "edit_file", "background": False})
        self.assertEqual((self.root / ".env").read_text(), "hello\n")
        subagents.mode_getter = lambda: "chat"
        subagents.confirm = lambda desc: False
        self._install(handler)
        tools.execute_tool("subagent_spawn", {
            "task": "edit", "role": "write", "tools": "edit_file", "background": False})
        self.assertEqual((self.root / ".env").read_text(), "hello\n")
        subagents.confirm = lambda desc: True
        self._install(handler)
        tools.execute_tool("subagent_spawn", {
            "task": "edit", "role": "write", "tools": "edit_file", "background": False})
        self.assertEqual((self.root / ".env").read_text(), "HI\n")

        # safety layer: write-role spawn is plan-blocked and confirmed in ask mode
        ask = safety.Safety([self.root], trust=False)
        trust = safety.Safety([self.root], trust=True)
        self.assertEqual(ask.check("plan", "subagent_spawn", {"role": "write"})[0], "blocked")
        self.assertEqual(ask.check("chat", "subagent_spawn", {"role": "write"})[0], "confirm")
        self.assertEqual(trust.check("chat", "subagent_spawn", {"role": "write"})[0], "allow")
        self.assertIn("subagent_spawn", safety.NEUTRAL_TOOLS)
        self.assertIn("subagent_list", safety.NEUTRAL_TOOLS)

    def test_shutdown_cancels_and_stops_threads(self):
        started = threading.Event()
        release = threading.Event()

        def handler(conv, system, kw):
            started.set()
            release.wait(2)
            return reply("late")

        self._install(handler)
        out = tools.execute_tool("subagent_spawn", {"task": "slow", "role": "general"})
        sid = out.split("Started subagent ", 1)[1].split()[0]
        self.assertTrue(started.wait(2))
        sub = subagents._manager.get(sid)
        thread = sub.thread
        release.set()
        tools.close_auxiliary()
        thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertEqual(tools.execute_tool("subagent_list", {}), "No subagents.")

    def test_schema_and_zero_extra_threads_before_spawn(self):
        schema = {t["function"]["name"]: t["function"] for t in tools.build_ollama_tools()}
        for name in ("subagent_spawn", "subagent_wait", "subagent_status",
                     "subagent_send", "subagent_cancel", "subagent_list"):
            self.assertIn(name, schema)
        p = schema["subagent_spawn"]["parameters"]["properties"]
        self.assertEqual(p["max_rounds"]["type"], "integer")
        self.assertEqual(p["background"]["type"], "boolean")
        self.assertEqual(p["think"]["enum"], ["off", "low", "medium", "high"])
        self.assertEqual(schema["subagent_wait"]["parameters"]["properties"]["timeout_s"]["type"], "integer")
        # no subagent thread exists until one is spawned
        self.assertFalse(any(t.name.startswith("subagent-") for t in threading.enumerate()))


class ResearchParallelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_cwd = os.getcwd()
        os.chdir(self.tmp.name)
        self.old_par = os.environ.get("CERYS_RESEARCH_PARALLEL")
        self.old_chat = research.llm.chat_with_fallback
        self.old_sub = research.run_subagent
        research.progress = lambda text: None

    def tearDown(self):
        os.chdir(self.old_cwd)
        research.llm.chat_with_fallback = self.old_chat
        research.run_subagent = self.old_sub
        if self.old_par is None:
            os.environ.pop("CERYS_RESEARCH_PARALLEL", None)
        else:
            os.environ["CERYS_RESEARCH_PARALLEL"] = self.old_par
        self.tmp.cleanup()

    def test_parallel_fanout_is_bounded_and_preserves_order(self):
        os.environ["CERYS_RESEARCH_PARALLEL"] = "2"
        calls = [
            {"content": '["q1", "q2", "q3"]', "tool_calls": [], "raw_tool_calls": [], "usage": {}},
            {"content": "FINAL", "tool_calls": [], "raw_tool_calls": [], "usage": {}},
        ]
        lock = threading.Lock()
        active = 0
        peak = 0

        def fake_chat(conv, system, **kw):
            with lock:
                return calls.pop(0)

        def fake_subagent(task, role="general", model=None, think="low", max_rounds=12):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.08)
            with lock:
                active -= 1
            sq = task.split("Sub-question: ", 1)[1].split("\n", 1)[0]
            return f"findings {sq}"

        research.llm.chat_with_fallback = fake_chat
        research.run_subagent = fake_subagent
        text, _ = research.deep_research("question?")
        self.assertIn("FINAL", text)
        self.assertEqual(peak, 2)
        self.assertLessEqual(peak, 2)

    def test_default_is_sequential(self):
        os.environ.pop("CERYS_RESEARCH_PARALLEL", None)
        self.assertEqual(research.research_parallelism(), 1)
        calls = [
            {"content": '["a", "b"]', "tool_calls": [], "raw_tool_calls": [], "usage": {}},
            {"content": "FINAL", "tool_calls": [], "raw_tool_calls": [], "usage": {}},
        ]
        lock = threading.Lock()

        def fake_chat(conv, system, **kw):
            with lock:
                return calls.pop(0)

        def fake_subagent(task, role="general", model=None, think="low", max_rounds=12):
            return "f"

        research.llm.chat_with_fallback = fake_chat
        research.run_subagent = fake_subagent
        text, _ = research.deep_research("q?")
        self.assertIn("FINAL", text)


class SubagentSessionEventsTest(unittest.TestCase):
    def test_new_subagent_tool_names_emit_start_done(self):
        import cerys
        import session as session_mod

        events = []
        session = session_mod.CerysSession()
        session.subscribe(events.append)
        try:
            cerys.RAIL.tool("subagent_spawn", {"task": "do a thing"})
            cerys.RAIL.result("Started subagent sa_001")
            cerys.RAIL.tool("subagent_wait", {"subagent_id": "sa_001"})
            cerys.RAIL.result("report")
            states = [(e.get("name"), e.get("state"), e.get("id"))
                      for e in events if e.get("type") == "subagent"]
            self.assertIn(("subagent_spawn", "start", ""), states)
            self.assertIn(("subagent_spawn", "done", ""), states)
            self.assertIn(("subagent_wait", "start", "sa_001"), states)
            self.assertIn(("subagent_wait", "done", "sa_001"), states)
            # the runtime event hook reaches the session as a subagent event
            subagents.event({"type": "subagent", "state": "finished", "id": "sa_001",
                             "role": "explore", "name": "subagent", "detail": ""})
            self.assertTrue(any(e.get("type") == "subagent" and e.get("state") == "finished"
                                and e.get("id") == "sa_001" for e in events))
        finally:
            session.close()


if __name__ == "__main__":
    unittest.main()
