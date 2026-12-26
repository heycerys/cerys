"""P4.3 — owner-only lifecycle/tool hooks (temp config, fake scripts only)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cerys
import hooks
import tools


class HooksBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.cfg = self.base / "cfg"
        self.root = self.base / "proj"
        self.cfg.mkdir(mode=0o700)
        self.root.mkdir(mode=0o700)
        self._env = {k: os.environ.get(k) for k in
                     ("CERYS_DESK_CONFIG_DIR", "CERYS_CACHE_DIR", "CERYS_HOOKS_FILE")}
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(self.cfg)
        os.environ["CERYS_CACHE_DIR"] = str(self.base / "cache")
        os.environ.pop("CERYS_HOOKS_FILE", None)
        self._project = tools.PROJECT_DIR
        tools.PROJECT_DIR = str(self.root)
        tools._READ_FILES.clear()
        hooks._cache.update(sig=None, hooks=None)
        self._saved = {
            "mode": cerys.MODE,
            "done": cerys._SESSION_HOOK_DONE,
            "context": cerys._SESSION_HOOK_CONTEXT,
        }
        cerys._SESSION_HOOK_DONE = False
        cerys._SESSION_HOOK_CONTEXT = ""

    def tearDown(self):
        tools.PROJECT_DIR = self._project
        tools._READ_FILES.clear()
        hooks._cache.update(sig=None, hooks=None)
        cerys.MODE = self._saved["mode"]
        cerys._SESSION_HOOK_DONE = self._saved["done"]
        cerys._SESSION_HOOK_CONTEXT = self._saved["context"]
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def script(self, name: str, code: str) -> Path:
        p = self.base / f"{name}.py"
        p.write_text(code)
        return p

    def write_hooks(self, data, mode=0o600):
        path = self.cfg / "hooks.json"
        path.write_text(json.dumps(data) if not isinstance(data, str) else data)
        os.chmod(path, mode)
        hooks._cache.update(sig=None, hooks=None)
        return path


class ToolHooksTest(HooksBase):
    def test_pre_tool_use_blocks_json_and_exit2_and_matches(self):
        f = self.root / "a.txt"
        f.write_text("hello\n")
        block_json = self.script("block_json", (
            "import json,sys; p=json.load(sys.stdin); "
            "print(json.dumps({'decision':'block','reason':'nope: '+p['tool']}))"))
        block_exit = self.script("block_exit", (
            "import sys; sys.stdin.read(); print('policy says no'); sys.exit(2)"))
        self.write_hooks({"hooks": {
            "PreToolUse": [
                {"name": "json-hook", "match": "read_file", "command": [sys.executable, str(block_json)]},
                {"name": "exit-hook", "match": "list_directory", "command": [sys.executable, str(block_exit)]},
            ]}})
        out = tools.execute_tool("read_file", {"path": "a.txt"})
        self.assertIn("[Blocked by hook]", out)
        self.assertIn("nope: read_file", out)
        out = tools.execute_tool("list_directory", {"path": "."})
        self.assertIn("[Blocked by hook]", out)
        self.assertIn("policy says no", out)
        # non-matching tool passes
        self.assertIn("Written", tools.execute_tool("write_file", {"path": "b.txt", "content": "alpha"}))

    def test_pre_hook_payload_and_fail_open_and_mode(self):
        payload_path = self.base / "payload.json"
        capture = self.script("capture", (
            "import json,sys; p=json.load(sys.stdin); "
            f"open({str(payload_path)!r},'w').write(json.dumps(p)); sys.exit(0)"))
        self.write_hooks({"hooks": {"PreToolUse": [
            {"name": "capture", "match": "read_file", "command": [sys.executable, str(capture)]},
            {"name": "missing", "match": "write_file", "command": ["/no/such/hook-cerys"]},
        ]}})
        f = self.root / "c.txt"
        f.write_text("x\n")
        cerys.MODE = "plan"
        out = tools.execute_tool("read_file", {"path": "c.txt"})
        self.assertIn("File:", out)
        payload = json.loads(payload_path.read_text())
        self.assertEqual(payload["event"], "PreToolUse")
        self.assertEqual(payload["tool"], "read_file")
        self.assertEqual(payload["args"]["path"], "c.txt")
        self.assertEqual(payload["mode"], "plan")
        self.assertEqual(payload["cwd"], str(self.root))
        # missing hook command fails open (tool still runs)
        out = tools.execute_tool("write_file", {"path": "d.txt", "content": "y"})
        self.assertIn("Written", out)
        self.assertTrue((self.root / "d.txt").exists())

    def test_post_tool_use_appends_note_json_and_plain_and_keeps_images(self):
        note = self.script("note", (
            "import json,sys; p=json.load(sys.stdin); "
            "print('saw ' + p['tool'] + ' len=' + str(len(p['result'])))"))
        append = self.script("append", (
            "import json,sys; sys.stdin.read(); print(json.dumps({'append':'extra note API_KEY = supersecret123456'}))"))
        self.write_hooks({"hooks": {"PostToolUse": [
            {"name": "note", "match": "write_file", "command": [sys.executable, str(note)]},
            {"name": "append", "match": "write_file", "command": [sys.executable, str(append)]},
        ]}})
        out = tools.execute_tool("write_file", {"path": "n.txt", "content": "hello"})
        self.assertIn("Written", out)
        self.assertIn("[hook note]", out)
        self.assertIn("saw write_file", out)
        self.assertIn("[hook append]", out)
        self.assertIn("extra note", out)
        self.assertIn("[REDACTED:secret]", out)   # check_private: ok (fake key: tests redaction)
        self.assertNotIn("supersecret123456", out)
        # missing hook command is non-fatal and noted
        self.write_hooks({"hooks": {"PostToolUse": [
            {"name": "gone", "match": "write_file", "command": ["/no/such/hook-cerys"]}]}})
        out = tools.execute_tool("write_file", {"path": "n2.txt", "content": "hi"})
        self.assertIn("Written", out)
        self.assertIn("hook gone failed", out)
        # ToolResult image refs survive a post-hook note
        raw = tools.ToolResult("base", [{"path": "/x.jpg", "mime": "image/jpeg"}])
        self.write_hooks({"hooks": {"PostToolUse": [
            {"name": "p", "command": [sys.executable, str(note)]}]}})
        wrapped = tools._hook_post("write_file", {}, raw)
        self.assertIsInstance(wrapped, tools.ToolResult)
        self.assertEqual(wrapped.images, raw.images)
        self.assertIn("base", str(wrapped))

    def test_owner_only_file_validation_and_env_override(self):
        f = self.root / "v.txt"
        f.write_text("x\n")
        block = self.script("block", "import sys; sys.stdin.read(); print('blocked'); sys.exit(2)")
        # loose permissions -> ignored
        self.write_hooks({"hooks": {"PreToolUse": [
            {"match": "read_file", "command": [sys.executable, str(block)]}]}}, mode=0o644)
        self.assertIn("File:", tools.execute_tool("read_file", {"path": "v.txt"}))
        # symlink -> ignored
        real = self.base / "real-hooks.json"
        real.write_text(json.dumps({"hooks": {"PreToolUse": [
            {"match": "read_file", "command": [sys.executable, str(block)]}]}}))
        os.chmod(real, 0o600)
        link = self.cfg / "hooks.json"
        link.unlink()
        link.symlink_to(real)
        hooks._cache.update(sig=None, hooks=None)
        self.assertIn("File:", tools.execute_tool("read_file", {"path": "v.txt"}))
        link.unlink()
        # bad JSON -> ignored
        self.write_hooks("not json")
        self.assertIn("File:", tools.execute_tool("read_file", {"path": "v.txt"}))
        # CERYS_HOOKS_FILE override works
        override = self.base / "custom-hooks.json"
        override.write_text(json.dumps({"hooks": {"PreToolUse": [
            {"match": "read_file", "command": [sys.executable, str(block)]}]}}))
        os.chmod(override, 0o600)
        os.environ["CERYS_HOOKS_FILE"] = str(override)
        hooks._cache.update(sig=None, hooks=None)
        out = tools.execute_tool("read_file", {"path": "v.txt"})
        self.assertIn("[Blocked by hook]", out)
        self.assertIn("blocked", out)


class LifecycleHooksTest(HooksBase):
    def test_session_start_context_once_and_prompt(self):
        counter = self.base / "count.txt"
        s = self.script("session", (
            "import sys; sys.stdin.read(); "
            f"open({str(counter)!r},'a').write('x'); print('session note: remember milk')"))
        self.write_hooks({"SessionStart": [
            {"name": "start", "command": [sys.executable, str(s)]}]})
        cerys._maybe_session_hooks()
        self.assertIn("remember milk", cerys._SESSION_HOOK_CONTEXT)
        prompt = cerys.build_system_prompt("", native=False)
        self.assertIn("## Session hook context", prompt)
        self.assertIn("remember milk", prompt)
        # second call does not run again
        cerys._maybe_session_hooks()
        self.assertEqual(counter.read_text(), "x")

    def test_pre_compact_hook_payload_and_invocation(self):
        log = self.base / "compact.json"
        s = self.script("compact_hook", (
            "import json,sys; p=json.load(sys.stdin); "
            f"open({str(log)!r},'w').write(json.dumps(p)); print('compact note')"))
        self.write_hooks({"PreCompact": [
            {"name": "pc", "command": [sys.executable, str(s)]}]})
        with mock.patch.object(cerys, "_say") as say:
            cerys._run_pre_compact_hooks()
        payload = json.loads(log.read_text())
        self.assertEqual(payload["event"], "PreCompact")
        self.assertIn("messages", payload)
        self.assertIn("tokens", payload)
        self.assertTrue(say.called)
        self.assertIn("compact note", say.call_args.args[0])
        # _compact_context invokes the pre-compact hook point
        with mock.patch.object(cerys, "_run_pre_compact_hooks") as run, \
             mock.patch.object(cerys.compact, "compact", return_value=None):
            cerys._compact_context(force=True)
        run.assert_called_once()

    def test_lazy_no_import_without_hooks_file(self):
        env = dict(os.environ)
        env.update({"CERYS_DESK_CONFIG_DIR": str(self.cfg),
                    "CERYS_ENGINE_CONFIG": str(self.base / "engine.json")})
        env.pop("CERYS_HOOKS_FILE", None)
        (self.root / "a.txt").write_text("x\n")
        script = (
            "import sys; sys.path.insert(0, %r); import tools; "
            "tools.PROJECT_DIR = %r; "
            "tools.execute_tool('read_file', {'path': 'a.txt'}); "
            "print('hooks' in sys.modules)"
        ) % (str(Path(tools.__file__).resolve().parent), str(self.root))
        r = subprocess.run([sys.executable, "-c", script], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False")


if __name__ == "__main__":
    unittest.main()
