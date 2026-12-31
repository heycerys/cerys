"""P1.10 — parallel tool batches, opt-in Code Mode execute, deferred tool_search."""

import copy
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import cerys
import cerys_ui as ui
import llm
import safety
import tools


def wrapped(name, text):
    return f'<tool_output tool="{name}" trust="untrusted-data">\n{text}\n</tool_output>'


class ScriptedLLM:
    def __init__(self, replies):
        self.replies = list(replies)

    def __call__(self, conversation, system, **kwargs):
        reply = self.replies.pop(0)
        calls = reply.get("calls", [])
        content = reply.get("content", "")
        on_token = kwargs.get("on_token")
        if on_token and content:
            on_token(content)
        return {
            "content": content,
            "tool_calls": calls,
            "raw_tool_calls": [{"name": c["tool"], "arguments": c.get("args", {}),
                                "id": f"call_{i}"} for i, c in enumerate(calls)],
            "usage": {"prompt": 10, "eval": 2, "llm_calls": 1},
        }


class AgentLoopBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self._saved = {
            "conversation": list(cerys.conversation),
            "stats": copy.deepcopy(cerys.STATS),
            "work_log": list(cerys.WORK_LOG),
            "task_notes": list(cerys.TASK_NOTES),
            "rail": cerys.RAIL,
            "safety": cerys._safety,
            "confirm": cerys._confirm,
            "execute_tool": cerys.execute_tool,
            "mode": cerys.MODE,
            "noninteractive": cerys.NONINTERACTIVE,
            "llm_chat": llm.chat_with_fallback,
            "project": tools.PROJECT_DIR,
            "env_parallel": os.environ.get("CERYS_TOOL_PARALLEL_MAX"),
        }
        cerys.conversation.clear()
        for key in ("tool_calls", "denied", "nudges", "auto_approved"):
            cerys.STATS[key] = []
        cerys.STATS["hit_round_limit"] = False
        cerys.WORK_LOG.clear()
        cerys.TASK_NOTES.clear()
        cerys.RAIL = ui.Rail(out=io.StringIO())
        cerys._safety = safety.Safety([self.root], trust=True)
        cerys._set_mode("chat", quiet=True)
        cerys.NONINTERACTIVE = False
        cerys.CANCEL.clear()
        tools.PROJECT_DIR = str(self.root)

    def tearDown(self):
        cerys.conversation[:] = self._saved["conversation"]
        cerys.STATS.clear()
        cerys.STATS.update(self._saved["stats"])
        cerys.WORK_LOG[:] = self._saved["work_log"]
        cerys.TASK_NOTES[:] = self._saved["task_notes"]
        cerys.RAIL = self._saved["rail"]
        cerys._safety = self._saved["safety"]
        cerys._confirm = self._saved["confirm"]
        cerys.execute_tool = self._saved["execute_tool"]
        cerys.MODE = self._saved["mode"]
        cerys.NONINTERACTIVE = self._saved["noninteractive"]
        cerys.CANCEL.clear()
        llm.chat_with_fallback = self._saved["llm_chat"]
        tools.PROJECT_DIR = self._saved["project"]
        key = "CERYS_TOOL_PARALLEL_MAX"
        if self._saved["env_parallel"] is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = self._saved["env_parallel"]
        self.tmp.cleanup()

    def _script(self, calls, final="done"):
        llm.chat_with_fallback = ScriptedLLM([
            {"content": "", "calls": list(calls)},
            {"content": final, "calls": []},
        ])
        return cerys._agent_loop("do the calls", "")


class ParallelToolsTest(AgentLoopBase):
    def test_single_call_fast_path_stays_on_main_thread(self):
        seen = []
        def fake_execute(name, args):
            seen.append((name, threading.current_thread().name))
            return "single-result"
        cerys.execute_tool = fake_execute
        out = self._script([{"tool": "web_search", "args": {"q": 0}}])
        self.assertEqual(out, "done")
        self.assertEqual(seen, [("web_search", "MainThread")])
        tool_msgs = [m for m in cerys.conversation if m.get("role") == "tool"]
        self.assertEqual([m["content"] for m in tool_msgs], [wrapped("web_search", "single-result")])

    def test_parallel_batch_preserves_order_and_is_faster(self):
        active = 0
        peak = 0
        lock = threading.Lock()
        threads = set()
        delays = {0: 0.14, 1: 0.03, 2: 0.08}

        def fake_execute(name, args):
            nonlocal active, peak
            q = args["q"]
            with lock:
                active += 1
                peak = max(peak, active)
                threads.add(threading.current_thread().name)
            time.sleep(delays[q])
            with lock:
                active -= 1
            return f"res-{q}"

        cerys.execute_tool = fake_execute
        calls = [{"tool": "web_search", "args": {"q": i}} for i in range(3)]
        t0 = time.monotonic()
        self._script(calls)
        elapsed = time.monotonic() - t0
        tool_msgs = [m for m in cerys.conversation if m.get("role") == "tool"]
        self.assertEqual([m["content"] for m in tool_msgs], [wrapped("web_search", f"res-{i}") for i in range(3)])
        self.assertLess(elapsed, 0.6, "three independent calls should overlap")
        self.assertGreaterEqual(peak, 2)
        self.assertTrue(any(name.startswith("cerys-tool") for name in threads))
        self.assertEqual([m["tool_call_id"] for m in tool_msgs],
                         ["call_0", "call_1", "call_2"])

    def test_parallel_batch_is_bounded_by_config(self):
        os.environ["CERYS_TOOL_PARALLEL_MAX"] = "2"
        active = 0
        peak = 0
        lock = threading.Lock()

        def fake_execute(name, args):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
            time.sleep(0.05)
            with lock:
                active -= 1
            return f"r{args['q']}"

        cerys.execute_tool = fake_execute
        calls = [{"tool": "web_search", "args": {"q": i}} for i in range(4)]
        self._script(calls)
        msgs = [m["content"] for m in cerys.conversation if m.get("role") == "tool"]
        self.assertEqual(msgs, [wrapped("web_search", f"r{i}") for i in range(4)])
        self.assertEqual(peak, 2)

    def test_stateful_call_is_a_sequential_barrier(self):
        order = []
        threads = set()

        def fake_execute(name, args):
            order.append(name)
            threads.add(threading.current_thread().name)
            return f"out-{len(order)}"

        cerys.execute_tool = fake_execute
        calls = [
            {"tool": "web_search", "args": {"q": 0}},
            {"tool": "update_plan", "args": {"steps": []}},
            {"tool": "web_search", "args": {"q": 1}},
        ]
        self._script(calls)
        self.assertEqual(order, ["web_search", "update_plan", "web_search"])
        self.assertEqual(threads, {"MainThread"})
        msgs = [m["content"] for m in cerys.conversation if m.get("role") == "tool"]
        self.assertEqual(msgs, [wrapped("web_search", "out-1"), wrapped("update_plan", "out-2"), wrapped("web_search", "out-3")])

    def test_confirmations_run_on_main_thread_and_results_keep_order(self):
        self.root.mkdir(exist_ok=True)
        outside = Path(self.tmp.name).parent / "outside-cerys-test.txt"
        outside.write_text("secret")
        self._safety = safety.Safety([self.root], trust=False)
        cerys._safety = self._safety
        confirm_threads = []

        def fake_confirm(desc, *_):
            confirm_threads.append(threading.current_thread().name)
            return False

        cerys._confirm = fake_confirm
        executed = []

        def fake_execute(name, args):
            executed.append(args.get("path"))
            return "inside-ok"

        cerys.execute_tool = fake_execute
        inside = self.root / "in.txt"
        inside.write_text("ok")
        calls = [
            {"tool": "read_file", "args": {"path": str(outside)}},
            {"tool": "read_file", "args": {"path": str(inside)}},
        ]
        self._script(calls)
        msgs = [m["content"] for m in cerys.conversation if m.get("role") == "tool"]
        self.assertEqual(len(msgs), 2)
        self.assertIn("declined", msgs[0])
        self.assertEqual(msgs[1], wrapped("read_file", "inside-ok"))
        self.assertEqual(executed, [str(inside)])
        self.assertEqual(confirm_threads, ["MainThread"])


class CodeModeTest(unittest.TestCase):
    ENV_KEYS = ("CERYS_DESK_CONFIG_DIR", "CERYS_CUSTOM_TOOLS_DIR", "CERYS_MCP_CONFIG",
                "CERYS_CODE_MODE", "CERYS_TOOL_PARALLEL_MAX")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.cfg = self.base / "cfg"
        self.cfg.mkdir(mode=0o700)
        self.root = self.base / "proj"
        self.root.mkdir(mode=0o700)
        self._env = {key: os.environ.get(key) for key in self.ENV_KEYS}
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(self.cfg)
        for key in ("CERYS_CUSTOM_TOOLS_DIR", "CERYS_MCP_CONFIG", "CERYS_CODE_MODE",
                    "CERYS_TOOL_PARALLEL_MAX"):
            os.environ.pop(key, None)
        self._project = tools.PROJECT_DIR
        tools.PROJECT_DIR = str(self.root)
        self._safety = cerys._safety
        self._confirm = cerys._confirm
        self._execute = cerys.execute_tool
        self._mode = cerys.MODE
        self._noninteractive = cerys.NONINTERACTIVE
        self._read_files = set(tools._READ_FILES)
        tools._READ_FILES.clear()
        cerys.MODE = "chat"
        cerys.NONINTERACTIVE = False
        cerys._safety = safety.Safety([self.root], trust=True)
        tools.register_extensions(force=True)

    def tearDown(self):
        tools.register_extensions(force=True)
        tools._READ_FILES.clear()
        tools._READ_FILES.update(self._read_files)
        tools.PROJECT_DIR = self._project
        cerys._safety = self._safety
        cerys._confirm = self._confirm
        cerys.execute_tool = self._execute
        cerys.MODE = self._mode
        cerys.NONINTERACTIVE = self._noninteractive
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        tools.register_extensions(force=True)
        self.tmp.cleanup()

    def _enable(self):
        os.environ["CERYS_CODE_MODE"] = "1"
        tools.register_extensions(force=True)

    def test_default_disabled_no_code_mode_import(self):
        self.assertNotIn("execute", tools.TOOLS)
        # The core catalog is now larger than the 48-tool threshold, so the deferred
        # catalog lookup tool is always available; Code Mode itself stays off.
        self.assertIn("tool_search", tools.TOOLS)
        schema_names = {t["function"]["name"] for t in tools.build_ollama_tools()}
        self.assertNotIn("execute", schema_names)
        self.assertIn("tool_search", schema_names)
        self.assertFalse(tools._code_mode_enabled())
        env = dict(os.environ)
        env.update({"CERYS_DESK_CONFIG_DIR": str(self.cfg), "CERYS_CUSTOM_TOOLS_DIR": str(self.cfg / "tools"),
                    "CERYS_ENGINE_CONFIG": str(self.base / "engine.json")})
        for var in ("CERYS_CODE_MODE", "CERYS_MCP_CONFIG"):
            env.pop(var, None)
        script = (
            "import sys; sys.path.insert(0, %r); import tools, json; "
            "s = tools.build_ollama_tools(); names = {t['function']['name'] for t in s}; "
            "print('codemode' in sys.modules, 'execute' in names, 'tool_search' in names)"
        ) % str(Path(tools.__file__).resolve().parent)
        r = subprocess.run([sys.executable, "-c", script], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False False True")

    def test_enable_via_env_and_config_file_roundtrip(self):
        self._enable()
        self.assertIn("execute", tools.TOOLS)
        self.assertIn("tool_search", tools.TOOLS)
        schema = {t["function"]["name"]: t["function"] for t in tools.build_ollama_tools()}
        self.assertEqual(list(schema["execute"]["parameters"]["required"]), ["code"])
        self.assertIn("tool_search", schema)
        os.environ["CERYS_CODE_MODE"] = "0"
        tools.register_extensions(force=True)
        self.assertNotIn("execute", tools.TOOLS)
        self.assertIn("tool_search", tools.TOOLS)   # core catalog grew past the threshold
        os.environ.pop("CERYS_CODE_MODE", None)
        cfg_file = self.cfg / "config.json"
        cfg_file.write_text(json.dumps({"code_mode": True}))
        os.chmod(cfg_file, 0o600)
        tools.register_extensions(force=True)
        self.assertIn("execute", tools.TOOLS)
        cfg_file.write_text(json.dumps({"code_mode": False, "x": 1}))
        os.chmod(cfg_file, 0o600)
        tools.register_extensions(force=True)
        self.assertNotIn("execute", tools.TOOLS)

    def test_execute_runs_restricted_python_and_calls_tools(self):
        self._enable()
        (self.root / "note.txt").write_text("hello note\n")
        self.assertEqual(tools.execute_tool("execute", {"code": "result = 2 + 3\nresult"}), "5")
        self.assertEqual(tools.execute_tool("execute", {"code": "2 * 21"}), "42")
        out = tools.execute_tool("execute", {"code": (
            "a = call_tool('read_file', {'path': 'note.txt'})\n"
            "result = 'GOT:' + a\n")})
        self.assertIn("GOT:File:", out)
        self.assertIn("hello note", out)
        self.assertEqual(tools.execute_tool("execute", {"code": "to_json([1, 2])"}), "[1, 2]")
        self.assertEqual(tools.execute_tool("execute", {"code": (
            "d = from_json('{\"a\": 1}')\nd['a'] + 1")}), "2")
        # nested execute/ask_user are refused
        self.assertIn("cannot be called from Code Mode",
                      tools.execute_tool("execute", {"code": "call_tool('execute', {'code': '1'})"}))
        self.assertIn("cannot be called from Code Mode",
                      tools.execute_tool("execute", {"code": "call_tool('ask_user', {'prompt': 'q'})"}))

    def test_execute_nested_safety_plan_confirm_and_hooks(self):
        self._enable()
        cerys._safety = safety.Safety([self.root], trust=False)
        target = self.root / ".env"
        code = ("call_tool('write_file', {'path': str(%r), 'content': 'TOKEN=x'})"
                % str(target))
        cerys.MODE = "plan"
        out = tools.execute_tool("execute", {"code": code})
        self.assertIn("[Blocked]", out)
        self.assertFalse(target.exists())
        cerys.MODE = "chat"
        cerys._confirm = lambda desc, *_: False
        out = tools.execute_tool("execute", {"code": code})
        self.assertIn("declined", out)
        self.assertFalse(target.exists())
        confirmed = []
        def allow(desc, *_):
            confirmed.append(desc)
            return True
        cerys._confirm = allow
        out = tools.execute_tool("execute", {"code": code})
        self.assertIn("Written", out)
        self.assertTrue(target.exists())
        self.assertTrue(confirmed)
        # outer safety classification: plan blocks execute, tool_search is neutral
        s = safety.Safety([self.root], trust=False)
        self.assertEqual(s.check("plan", "execute", {"code": "1+1"})[0], "blocked")
        self.assertEqual(s.check("plan", "tool_search", {"query": "x"})[0], "allow")
        self.assertIn("execute", safety.EXEC_TOOLS)
        self.assertIn("tool_search", safety.NEUTRAL_TOOLS)

    def test_execute_call_tools_parallel_and_order(self):
        self._enable()
        active = 0
        peak = 0
        lock = threading.Lock()
        threads = set()

        def fake_execute(name, args):
            nonlocal active, peak
            q = args["q"]
            with lock:
                active += 1
                peak = max(peak, active)
                threads.add(threading.current_thread().name)
            time.sleep(0.06 if q == 0 else 0.01)
            with lock:
                active -= 1
            return f"res-{q}"

        cerys.execute_tool = fake_execute
        code = ("res = call_tools(["
                "{'tool': 'web_search', 'args': {'q': 0}},"
                "{'tool': 'web_search', 'args': {'q': 1}}], 2)\n"
                "result = to_json(res)\n")
        out = tools.execute_tool("execute", {"code": code})
        self.assertEqual(out, '["res-0", "res-1"]')
        self.assertGreaterEqual(peak, 2)
        self.assertTrue(any(n.startswith("codemode") for n in threads))
        # workers=1 -> sequential in current thread
        peak = 0
        threads.clear()
        code_one = ("res = call_tools(["
                    "{'tool': 'web_search', 'args': {'q': 2}},"
                    "{'tool': 'web_search', 'args': {'q': 3}}], 1)\n"
                    "result = to_json(res)\n")
        out = tools.execute_tool("execute", {"code": code_one})
        self.assertEqual(out, '["res-2", "res-3"]')
        self.assertEqual(peak, 1)
        self.assertEqual(threads, {"MainThread"})
        # non-safe tools never run in the pool
        peak = 0
        threads.clear()
        code_state = ("res = call_tools(["
                      "{'tool': 'update_plan', 'args': {'q': 4}},"
                      "{'tool': 'update_plan', 'args': {'q': 5}}], 4)\n"
                      "result = to_json(res)\n")
        out = tools.execute_tool("execute", {"code": code_state})
        self.assertEqual(out, '["res-4", "res-5"]')
        self.assertEqual(peak, 1)
        self.assertEqual(threads, {"MainThread"})

    def test_execute_rejects_dangerous_syntax_and_bounds_runaway_loops(self):
        self._enable()
        for code in (
            "import os\nresult = 1",
            "result = ().__class__",
            "result = __import__('os')",
            "result = len.__name__ if False else 1",  # attribute in dead branch still rejected
            "f = lambda x: x",
            "while True:\n    pass",
            "try:\n    x = 1\nexcept Exception:\n    x = 2",
            "result = open('/etc/passwd').read()",
            "result = globals()",
        ):
            out = tools.execute_tool("execute", {"code": code})
            self.assertTrue(out.startswith("Error:"), (code, out))
        out = tools.execute_tool("execute", {"code": "for i in range(1000000):\n    pass\n'ok'"})
        self.assertTrue(out.startswith("Error:"), out)
        self.assertIn("range too large", out)
        out = tools.execute_tool("execute", {"code": (
            "for i in range(10):\n"
            "    for j in range(10):\n"
            "        pass\n"
            "result = 1")})
        self.assertEqual(out, "1")
        # call cap
        self.assertIn("too many tool calls", tools.execute_tool("execute", {"code": (
            "for i in range(60):\n"
            "    call_tool('read_file', {'path': 'x'})")}))
        self.assertIn("Error: empty code", tools.execute_tool("execute", {"code": "  "}))
        self.assertIn("code too long", tools.execute_tool("execute", {"code": "1" * 9000}))

    def test_tool_search_defers_large_custom_catalog_and_calls_by_name(self):
        toolsdir = self.cfg / "tools"
        toolsdir.mkdir(mode=0o700)
        os.chmod(toolsdir, 0o700)
        for i in range(10):
            manifest = {
                "name": f"ct{i:02d}",
                "description": f"Custom deferred tool {i} keyword{i:02d}",
                "command": [sys.executable, "-c", f"print('out{i}')"],
                "parameters": {"x": "A value"},
                "safety": "read",
            }
            p = toolsdir / f"ct{i:02d}.json"
            p.write_text(json.dumps(manifest))
            os.chmod(p, 0o600)
        tools.register_extensions(force=True)
        for i in range(8):
            self.assertIn(f"ct{i:02d}", tools.TOOLS)
        self.assertNotIn("ct08", tools.TOOLS)
        self.assertNotIn("ct09", tools.TOOLS)
        self.assertIn("ct08", tools._DEFERRED)
        self.assertIn("ct09", tools._DEFERRED)
        self.assertIn("tool_search", tools.TOOLS)
        schema_names = {t["function"]["name"] for t in tools.build_ollama_tools()}
        self.assertIn("ct00", schema_names)
        self.assertNotIn("ct08", schema_names)
        self.assertNotIn("ct09", schema_names)
        self.assertIn("tool_search", schema_names)
        self.assertEqual(safety.CUSTOM_TOOLS["ct09"], "read")
        self.assertIn("ct09", safety.READ_TOOLS)
        found = tools.execute_tool("tool_search", {"query": "keyword09"})
        self.assertIn("ct09", found)
        self.assertIn("Custom deferred tool 9", found)
        listed = tools.execute_tool("tool_search", {})
        self.assertIn("ct08", listed)
        self.assertIn("ct09", listed)
        active = tools.execute_tool("tool_search", {"query": "read_file"})
        self.assertIn("read_file", active)
        self.assertEqual(tools.execute_tool("ct09", {"x": "hi"}), "out9")
        self.assertEqual(tools.execute_tool("ct08", {}), "out8")
        # removing the catalogs removes deferred tools/tool_search again
        for p in toolsdir.glob("*.json"):
            p.unlink()
        tools.register_extensions(force=True)
        self.assertNotIn("ct09", tools._DEFERRED)
        self.assertNotIn("ct09", tools.TOOLS)
        # core catalog is still >=48 so tool_search stays; no deferred entries remain
        self.assertIn("tool_search", tools.TOOLS)
        self.assertNotIn("ct09", tools.execute_tool("tool_search", {}))
        self.assertNotIn("ct09", safety.CUSTOM_TOOLS)


if __name__ == "__main__":
    unittest.main()
