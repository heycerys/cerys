"""P0.5 — owner-only custom tool loading (declarative manifest subprocess protocol, temp dirs)."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

import safety
import tools
from safety import Safety

DESK = Path(__file__).resolve().parent.parent

TOOL_SCRIPT = r'''
import sys, os, json, time
data = json.loads(sys.stdin.read() or "{}")
mode = sys.argv[1] if len(sys.argv) > 1 else "echo"
if mode == "echo":
    print("hello " + str(data.get("name", "")))
elif mode == "env":
    print(os.environ.get("MY_TOOL_ENV", ""))
elif mode == "cwd":
    print(os.getcwd())
elif mode == "args":
    print(json.dumps(data, sort_keys=True))
elif mode == "leak":
    print("API_KEY=supersecret123")
elif mode == "fail":
    print("partial output")
    print("bad thing happened", file=sys.stderr)
    sys.exit(3)
elif mode == "big":
    print("x" * 5000)
elif mode == "sleep":
    pf = data.get("pidfile")
    if pf:
        open(pf, "w").write(str(os.getpid()))
    time.sleep(5)
'''


def _alive(pid):
    try:
        state = Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1][0]
        return state != "Z"
    except OSError:
        return False


class CustomBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.cfgdir = self.base / "cfg"
        self.cfgdir.mkdir()
        os.chmod(self.cfgdir, 0o700)
        self.toolsdir = self.cfgdir / "tools"
        self.toolsdir.mkdir()
        os.chmod(self.toolsdir, 0o700)
        self.root = self.base / "proj"
        self.root.mkdir()
        self.script = self.base / "tool_impl.py"
        self.script.write_text(TOOL_SCRIPT)
        self._old_cfg = os.environ.get("CERYS_DESK_CONFIG_DIR")
        self._old_dir = os.environ.pop("CERYS_CUSTOM_TOOLS_DIR", None)
        self._old_mcp = os.environ.pop("CERYS_MCP_CONFIG", None)
        self._old_project = tools.PROJECT_DIR
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(self.cfgdir)
        tools.PROJECT_DIR = str(self.root)
        tools.register_extensions(force=True)

    def tearDown(self):
        tools.close_auxiliary()
        try:
            if self.toolsdir.exists():
                shutil.rmtree(self.toolsdir)
            tools.register_extensions(force=True)
        except Exception:
            pass
        tools.PROJECT_DIR = self._old_project
        if self._old_cfg is None:
            os.environ.pop("CERYS_DESK_CONFIG_DIR", None)
        else:
            os.environ["CERYS_DESK_CONFIG_DIR"] = self._old_cfg
        if self._old_dir is not None:
            os.environ["CERYS_CUSTOM_TOOLS_DIR"] = self._old_dir
        if self._old_mcp is not None:
            os.environ["CERYS_MCP_CONFIG"] = self._old_mcp
        tools.register_extensions(force=True)
        self.tmp.cleanup()

    def manifest(self, filename, *, mode="echo", safety="read", parameters=None,
                 input_schema=None, name=None, env=None, extra=None, perm=0o600):
        data = {
            "name": name if name is not None else Path(filename).stem,
            "description": f"Test tool {mode}",
            "command": [sys.executable, str(self.script), mode],
            "safety": safety,
        }
        if parameters is not None:
            data["parameters"] = parameters
        if input_schema is not None:
            data["input_schema"] = input_schema
        if env:
            data["env"] = env
        if extra:
            data.update(extra)
        p = self.toolsdir / filename
        p.write_text(json.dumps(data))
        if perm is not None:
            os.chmod(p, perm)
        tools.register_extensions(force=True)
        return p

    def names(self):
        return {n for n in tools.TOOLS if n in getattr(tools, "_EXT", {}).get("custom_names", set())} \
            if hasattr(tools, "_EXT") else set()


class CustomToolRunTest(CustomBase):
    def test_load_execute_and_schema(self):
        self.manifest("hello.json", mode="echo", safety="read",
                      parameters={"name": "Who to greet"})
        self.assertIn("hello", tools.TOOLS)
        self.assertIn("hello", safety.READ_TOOLS)
        out = tools.execute_tool("hello", {"name": "Ada"})
        self.assertEqual(out, "hello Ada")
        schema = {t["function"]["name"]: t["function"] for t in tools.build_ollama_tools()}
        self.assertIn("hello", schema)
        self.assertIn("name", schema["hello"]["parameters"]["required"])
        self.assertEqual(schema["hello"]["parameters"]["properties"]["name"]["type"], "string")
        # optional param via input_schema
        self.manifest("typed.json", mode="echo", safety="read", input_schema={
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "Name"},
                "count": {"type": "integer", "description": "How many"},
                "mode": {"type": "string", "enum": ["a", "b"], "description": "Mode"},
            },
            "required": ["name"],
        })
        ts = {t["function"]["name"]: t["function"] for t in tools.build_ollama_tools()}["typed"]
        props = ts["parameters"]["properties"]
        self.assertEqual(props["name"]["type"], "string")
        self.assertEqual(props["count"]["type"], "integer")
        self.assertTrue(props["count"]["description"].startswith("(optional)"))
        self.assertEqual(props["mode"]["enum"], ["a", "b"])
        self.assertEqual(ts["parameters"]["required"], ["name"])

    def test_json_args_env_cwd_and_redaction(self):
        self.manifest("argstool.json", mode="args", safety="neutral",
                      parameters={"b": "b val", "a": "a val"},
                      env={"MY_TOOL_ENV": "envval"})
        out = tools.execute_tool("argstool", {"b": 2, "a": 1})
        self.assertEqual(json.loads(out), {"a": 1, "b": 2})
        self.manifest("envtool.json", mode="env", safety="neutral", env={"MY_TOOL_ENV": "envval"})
        self.assertEqual(tools.execute_tool("envtool", {}), "envval")
        self.manifest("cwdtool.json", mode="cwd", safety="neutral")
        self.assertEqual(tools.execute_tool("cwdtool", {}), str(self.root))
        self.manifest("leaktool.json", mode="leak", safety="read")
        leak = tools.execute_tool("leaktool", {})
        self.assertNotIn("supersecret123", leak)
        self.assertIn("[REDACTED:secret]", leak)

    def test_errors_timeout_truncation_and_process_group_cleanup(self):
        self.manifest("failtool.json", mode="fail", safety="neutral")
        out = tools.execute_tool("failtool", {})
        self.assertIn("Error:", out)
        self.assertIn("exited 3", out)
        self.assertIn("bad thing happened", out)
        self.assertIn("partial output", out)
        self.manifest("bigtool.json", mode="big", safety="neutral",
                      extra={"max_output_chars": 200})
        big = tools.execute_tool("bigtool", {})
        self.assertIn("characters cut", big)
        self.assertLess(len(big), 300)
        pidfile = self.base / "sleep.pid"
        self.manifest("sleeptool.json", mode="sleep", safety="neutral",
                      extra={"timeout_s": 0.2})
        t0 = time.monotonic()
        timed = tools.execute_tool("sleeptool", {"pidfile": str(pidfile)})
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertIn("timed out", timed)
        if pidfile.exists():
            pid = int(pidfile.read_text().strip() or "0")
            end = time.monotonic() + 2
            while time.monotonic() < end and _alive(pid):
                time.sleep(0.02)
            self.assertFalse(_alive(pid))
        p = self.toolsdir / "missing.json"
        p.write_text(json.dumps({"name": "missingbin", "description": "x",
                                 "command": ["definitely-not-a-real-binary-xyz"],
                                 "safety": "neutral"}))
        os.chmod(p, 0o600)
        tools.register_extensions(force=True)
        self.assertIn("not installed", tools.execute_tool("missingbin", {}))

    def test_safety_categories_and_ask_vs_trust(self):
        cats = {"catread": "read", "catwrite": "write", "catexec": "exec",
                "catweb": "web", "catneutral": "neutral", "catlocal": "local_write",
                "catdefault": "bogus"}
        for name, cat in cats.items():
            self.manifest(f"{name}.json", name=name, mode="echo", safety=cat)
        self.assertIn("catread", safety.READ_TOOLS)
        self.assertIn("catwrite", safety.WRITE_TOOLS)
        self.assertIn("catexec", safety.EXEC_TOOLS)
        self.assertEqual(safety.CUSTOM_TOOLS["catdefault"], "exec")   # unknown defaults exec
        self.assertIn("catdefault", safety.EXEC_TOOLS)
        self.assertIn("catweb", safety.WEB_TOOLS)
        self.assertIn("catneutral", safety.NEUTRAL_TOOLS)
        self.assertIn("catlocal", safety.LOCAL_WRITE_TOOLS)
        ask = Safety([self.root], trust=False)
        trust = Safety([self.root], trust=True)
        self.assertEqual(ask.check("plan", "catexec", {})[0], "blocked")
        self.assertEqual(ask.check("plan", "catwrite", {})[0], "blocked")
        self.assertEqual(ask.check("plan", "catlocal", {})[0], "blocked")
        self.assertEqual(ask.check("plan", "catread", {})[0], "allow")
        self.assertEqual(ask.check("plan", "catweb", {})[0], "allow")
        self.assertEqual(ask.check("chat", "catexec", {})[0], "confirm")
        self.assertEqual(ask.check("chat", "catdefault", {})[0], "confirm")
        self.assertEqual(trust.check("chat", "catexec", {})[0], "allow")
        self.assertEqual(ask.check("chat", "catread", {})[0], "allow")
        self.assertEqual(ask.check("chat", "catwrite", {})[0], "allow")

    def test_owner_only_validation_and_collisions(self):
        self.manifest("loose.json", name="loosetool", mode="echo", perm=0o644)
        self.assertNotIn("loosetool", tools.TOOLS)
        real = self.base / "real_manifest.json"
        data = {"name": "linkedtool", "description": "x",
                "command": [sys.executable, str(self.script), "echo"], "safety": "read"}
        real.write_text(json.dumps(data))
        os.chmod(real, 0o600)
        link = self.toolsdir / "linked.json"
        os.symlink(real, link)
        tools.register_extensions(force=True)
        self.assertNotIn("linkedtool", tools.TOOLS)
        link.unlink()
        # collision with a built-in is skipped
        self.manifest("collide.json", name="read_file", mode="echo", safety="read")
        self.assertTrue(callable(tools.TOOLS["read_file"]["function"]))
        self.assertNotIn("read_file", safety.CUSTOM_TOOLS)
        # bad name skipped
        p = self.toolsdir / "bad.json"
        p.write_text(json.dumps(data | {"name": "Bad-Name"}))
        os.chmod(p, 0o600)
        tools.register_extensions(force=True)
        self.assertNotIn("Bad-Name", tools.TOOLS)
        # loose directory skips everything
        self.manifest("good.json", name="goodtool", mode="echo", safety="read")
        self.assertIn("goodtool", tools.TOOLS)
        os.chmod(self.toolsdir, 0o777)
        tools.register_extensions(force=True)
        self.assertNotIn("goodtool", tools.TOOLS)
        os.chmod(self.toolsdir, 0o700)
        tools.register_extensions(force=True)
        self.assertIn("goodtool", tools.TOOLS)

    def test_reload_and_removal(self):
        p = self.manifest("reload.json", name="reloadtool", mode="echo", safety="read")
        self.assertIn("reloadtool", tools.TOOLS)
        # change the manifest: tool updates
        p.write_text(json.dumps({"name": "reloadtool", "description": "Changed description",
                                 "command": [sys.executable, str(self.script), "env"],
                                 "safety": "write"}))
        os.chmod(p, 0o600)
        tools.register_extensions(force=True)
        self.assertEqual(tools.TOOLS["reloadtool"]["description"], "Changed description")
        self.assertIn("reloadtool", safety.WRITE_TOOLS)
        self.assertNotIn("reloadtool", safety.READ_TOOLS)
        # remove manifest: tool disappears from registry and safety
        p.unlink()
        tools.register_extensions(force=True)
        self.assertNotIn("reloadtool", tools.TOOLS)
        self.assertNotIn("reloadtool", safety.CUSTOM_TOOLS)
        self.assertNotIn("reloadtool", safety.WRITE_TOOLS)

    def test_no_dir_is_zero_cost(self):
        shutil.rmtree(self.toolsdir)
        tools.register_extensions(force=True)
        self.assertEqual(getattr(tools, "_EXT", {}).get("custom_names"), set())
        schema = tools.build_ollama_tools()
        self.assertFalse(any(t["function"]["name"] in ("hello", "reloadtool") for t in schema))
        # fresh process: no config/dir -> neither custom_tools nor mcp imported
        cfg2 = self.base / "empty"
        cfg2.mkdir()
        env = dict(os.environ)
        env.update({"CERYS_DESK_CONFIG_DIR": str(cfg2),
                    "CERYS_ENGINE_CONFIG": str(self.base / "engine.json")})
        for var in ("CERYS_CUSTOM_TOOLS_DIR", "CERYS_MCP_CONFIG"):
            env.pop(var, None)
        script = ("import sys; sys.path.insert(0, %r); import tools; tools.build_ollama_tools(); "
                  "print('custom_tools' in sys.modules, 'mcp' in sys.modules)") % str(DESK)
        r = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False False")


if __name__ == "__main__":
    unittest.main()
