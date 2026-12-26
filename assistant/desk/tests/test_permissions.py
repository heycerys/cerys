"""P5.1 — owner-only per-tool/path rule-based permissions."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cerys
import permissions
import safety
import tools
from safety import Safety


class PermissionsBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "proj"
        self.cfg = self.base / "cfg"
        self.extra = self.base / "extra"
        for d in (self.root, self.cfg, self.extra):
            d.mkdir(mode=0o700)
        self._env = {k: os.environ.get(k) for k in
                     ("CERYS_DESK_CONFIG_DIR", "CERYS_PERMISSIONS_FILE", "CERYS_CACHE_DIR")}
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(self.cfg)
        os.environ["CERYS_CACHE_DIR"] = str(self.base / "cache")
        os.environ.pop("CERYS_PERMISSIONS_FILE", None)
        safety._PERM_CACHE.update(sig=None, source=None)
        permissions._cache.update(sig=None, rules=[], text="")

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        safety._PERM_CACHE.update(sig=None, source=None)
        permissions._cache.update(sig=None, rules=[], text="")
        self.tmp.cleanup()

    def write_config(self, rules):
        path = self.cfg / "config.json"
        path.write_text(json.dumps({"permissions": {"rules": rules}}))
        os.chmod(path, 0o600)
        safety._PERM_CACHE.update(sig=None, source=None)
        permissions._cache.update(sig=None, rules=[], text="")

    def write_permissions_file(self, content, mode=0o600):
        path = self.cfg / "permissions.json"
        path.write_text(json.dumps(content) if not isinstance(content, str) else content)
        os.chmod(path, mode)
        safety._PERM_CACHE.update(sig=None, source=None)
        permissions._cache.update(sig=None, rules=[], text="")


class RuleEvaluationTest(PermissionsBase):
    def test_allow_ask_deny_pattern_and_path(self):
        self.write_config([
            {"name": "git-status", "tool": "run_shell", "pattern": "^git status\\b",
             "action": "allow"},
            {"name": "curl-ask", "tool": "run_shell", "pattern": "\\bcurl\\b",
             "action": "ask"},
            {"name": "no-docs-write", "tool": "write_file", "path": "docs/**",
             "action": "deny"},
            {"name": "extra-read", "tool": "read_file", "path": str(self.extra / "**"),
             "action": "allow"},
            {"name": "extra-denied", "tool": "read_file", "path": "*.secret",
             "action": "deny"},
        ])
        s = Safety([self.root], trust=False)
        # allow overrides a normal ask-mode confirmation (dangerous shell not on hard floor)
        self.assertEqual(s.check("chat", "run_shell", {"command": "rm -rf build"})[0], "confirm")
        # pattern allow only matches the rule's tool/pattern; normal command allowed anyway
        self.assertEqual(s.check("chat", "run_shell", {"command": "git status"})[0], "allow")
        # ask forces confirmation even in trust mode
        st = Safety([self.root], trust=True)
        verdict, reason = st.check("chat", "run_shell", {"command": "curl https://x"})
        self.assertEqual(verdict, "confirm")
        self.assertIn("curl-ask", reason)
        # deny blocks outright even in trust mode
        verdict, reason = st.check("chat", "write_file",
                                   {"path": "docs/guide.md", "content": "x"})
        self.assertEqual(verdict, "blocked")
        self.assertIn("no-docs-write", reason)
        self.assertEqual(st.check("chat", "write_file",
                                  {"path": "src/a.py", "content": "x"})[0], "allow")
        # path allow lets an ask-mode read outside roots through (non-critical)
        outside = self.extra / "note.txt"
        outside.write_text("hi\n")
        self.assertEqual(s.check("chat", "read_file", {"path": str(outside)})[0], "allow")
        # path deny blocks sensitive-named target (deny wins over any ask/allow)
        self.write_config([{"name": "no-secret-name", "tool": "read_file",
                            "path": "*.secret", "action": "deny"}])
        self.assertEqual(st.check("chat", "read_file",
                                  {"path": "a.secret"})[0], "blocked")
        # audit records the rule action
        self.assertTrue(any(e.get("event") == "rule_deny" for e in st.audit))
        self.assertTrue(any(e.get("event") == "rule_ask" for e in st.audit))

    def test_precedence_and_multi_path_allow(self):
        self.write_config([
            {"name": "allow-shell", "tool": "run_shell", "pattern": "rm", "action": "allow"},
            {"name": "ask-shell", "tool": "run_shell", "pattern": "build", "action": "ask"},
            {"name": "deny-shell", "tool": "run_shell", "pattern": "build", "action": "deny"},
        ])
        s = Safety([self.root], trust=True)
        # deny beats ask beats allow
        self.assertEqual(s.check("chat", "run_shell", {"command": "rm build"})[0], "blocked")
        self.assertEqual(s.check("chat", "run_shell", {"command": "rm other"})[0], "allow")
        # ask beats allow when no deny
        self.write_config([
            {"name": "allow-shell", "tool": "run_shell", "pattern": "rm", "action": "allow"},
            {"name": "ask-build", "tool": "run_shell", "pattern": "build", "action": "ask"},
        ])
        self.assertEqual(s.check("chat", "run_shell", {"command": "rm build"})[0], "confirm")
        # a path allow rule applies only when every target path matches
        a = self.root / "a.txt"
        b = self.root / "b.txt"
        for p in (a, b):
            p.write_text("hello\n")
        self.write_config([
            {"name": "allow-extra", "tool": "read_file", "path": str(self.extra / "**"),
             "action": "allow"},
        ])
        self.write_config([
            {"name": "allow-extra", "tool": "read_many_files",
             "path": str(self.extra / "**"), "action": "allow"},
        ])
        o1 = self.extra / "one.txt"
        o2 = self.extra / "two.txt"
        for p in (o1, o2):
            p.write_text("x\n")
        ask = Safety([self.root], trust=False)
        self.assertEqual(ask.check("chat", "read_many_files",
                                   {"paths": [str(o1), str(o2)]})[0], "allow")
        self.assertEqual(ask.check("chat", "read_many_files",
                                   {"paths": [str(o1), str(self.root / "a.txt")]})[0],
                         "confirm")

    def test_hard_floor_plan_and_attachments_never_bypassed(self):
        self.write_config([
            {"name": "allow-all-reads", "tool": "read_file", "action": "allow"},
            {"name": "allow-all-writes", "tool": "write_file", "action": "allow"},
            {"name": "allow-all-edits", "tool": "edit_file", "action": "allow"},
            {"name": "allow-all-shell", "tool": "run_shell", "action": "allow"},
        ])
        s = Safety([self.root], trust=True)
        # sensitive path still hard-floor confirmed
        verdict, _ = s.check("chat", "read_file",
                             {"path": str(Path.home() / ".ssh" / "id_rsa")})
        self.assertEqual(verdict, "confirm")
        verdict, _ = s.check("chat", "write_file",
                             {"path": str(self.root / ".env"), "content": "x"})
        self.assertEqual(verdict, "confirm")
        # own source still needs /selfedit
        repo = Path(__file__).resolve().parent.parent
        self.assertEqual(s.check("chat", "edit_file",
                                 {"path": str(repo / "cerys.py")})[0], "confirm")
        # catastrophic command still confirmed
        self.assertEqual(s.check("chat", "run_shell", {"command": "rm -rf /"})[0], "confirm")
        # plan mode still blocks
        self.assertEqual(s.check("plan", "write_file",
                                 {"path": "x.txt", "content": "x"})[0], "blocked")
        self.assertEqual(s.check("plan", "run_shell", {"command": "ls"})[0], "blocked")
        # read-only attachment still blocks writes even with allow rules
        s.add_read_root(self.extra)
        verdict, _ = s.check("chat", "write_file",
                             {"path": str(self.extra / "x.txt"), "content": "x"})
        self.assertEqual(verdict, "blocked")

    def test_reload_validation_and_separate_owner_file(self):
        # config.json rule reloads on mtime/size change
        self.write_config([{"name": "one", "tool": "run_shell", "pattern": "^echo hi",
                            "action": "deny"}])
        S = Safety([self.root], trust=True)
        self.assertEqual(S.check("chat", "run_shell", {"command": "echo hi"})[0], "blocked")
        self.write_config([])
        self.assertEqual(S.check("chat", "run_shell", {"command": "echo hi"})[0], "allow")
        # a permissions.json that others can read: its limits count, its allow rules don't, and it says so
        self.write_permissions_file({"rules": [
            {"name": "pfile", "tool": "run_shell", "pattern": "^echo file", "action": "deny"},
            {"name": "loose", "tool": "write_file", "action": "allow"}]},
            mode=0o644)
        self.assertEqual(S.check("chat", "run_shell", {"command": "echo file"})[0], "blocked")
        self.assertEqual([r["name"] for r in permissions.load_rules()], ["pfile"])
        self.assertIn("chmod 600", " ".join(permissions.problems()))
        self.assertIn("loose", permissions.rules_text())
        os.chmod(self.cfg / "permissions.json", 0o600)          # noticed without a restart
        self.assertEqual((len(permissions.load_rules()), permissions.problems()), (2, []))
        self.write_permissions_file({"rules": [
            {"name": "pfile", "tool": "run_shell", "pattern": "^echo file", "action": "deny"}]},
            mode=0o600)
        self.assertEqual(S.check("chat", "run_shell", {"command": "echo file"})[0], "blocked")
        # the same for a link
        real = self.base / "real-rules.json"
        real.write_text(json.dumps({"rules": [
            {"tool": "run_shell", "pattern": "^echo x", "action": "deny"}]}))
        os.chmod(real, 0o600)
        link = self.cfg / "permissions.json"
        link.unlink()
        link.symlink_to(real)
        safety._PERM_CACHE.update(sig=None, source=None)
        permissions._cache.update(sig=None, rules=[], text="")
        self.assertEqual(S.check("chat", "run_shell", {"command": "echo x"})[0], "blocked")
        link.unlink()
        # a file that can't be read doesn't crash anything, and is reported
        self.write_permissions_file("not json")
        self.assertEqual(S.check("chat", "run_shell", {"command": "echo x"})[0], "allow")
        self.assertIn("none of its rules count", permissions.rules_text())
        self.write_permissions_file({"rules": [
            {"tool": "run_shell", "action": "bogus"},
            {"tool": "run_shell", "pattern": "[", "action": "deny"},
            {"tool": "run_shell", "pattern": "^echo bad", "action": "deny"},
        ]})
        verdict, _ = S.check("chat", "run_shell", {"command": "echo bad"})
        self.assertEqual(verdict, "blocked")
        # the deny rule whose pattern can't be read asks, instead of being gone
        self.assertEqual(S.check("chat", "run_shell", {"command": "echo else"})[0], "confirm")
        self.assertEqual(S.check("chat", "write_file", {"path": str(self.root / "a.txt")})[0], "allow")
        self.assertEqual(len(permissions.problems()), 2)
        # several tools in one rule
        self.write_permissions_file({"rules": [{"tool": ["read_file", "view_image"], "path": "private/**", "action": "deny"}]})
        for tool in ("read_file", "view_image"):
            self.assertEqual(S.check("chat", tool, {"path": str(self.root / "private/x")})[0], "blocked")
        self.assertEqual(S.check("chat", "list_directory", {"path": str(self.root / "private/x")})[0], "allow")
        # rules that can't be used at all: ask, never as if there were none
        with mock.patch.object(permissions, "evaluate", side_effect=RuntimeError("x")):
            self.assertEqual(S.check("chat", "run_shell", {"command": "echo hi"})[0], "confirm")
        # env override works and requires owner-only permissions
        override = self.base / "override.json"
        override.write_text(json.dumps({"rules": [
            {"name": "env-rule", "tool": "run_shell", "pattern": "^echo env",
             "action": "deny"}]}))
        os.chmod(override, 0o600)
        os.environ["CERYS_PERMISSIONS_FILE"] = str(override)
        safety._PERM_CACHE.update(sig=None, source=None)
        permissions._cache.update(sig=None, rules=[], text="")
        self.assertEqual(S.check("chat", "run_shell", {"command": "echo env"})[0], "blocked")
        self.assertIn("env-rule", permissions.rules_text())

    def test_lazy_import_and_slash_command(self):
        env = dict(os.environ)
        env.pop("CERYS_PERMISSIONS_FILE", None)
        env["CERYS_DESK_CONFIG_DIR"] = str(self.cfg)
        env["CERYS_ENGINE_CONFIG"] = str(self.base / "no-engine.json")
        script = ("import sys; sys.path.insert(0, %r); import tools, safety; "
                  "s = safety.Safety([%r], trust=True); "
                  "s.check('chat', 'run_shell', {'command': 'echo hi'}); "
                  "print('permissions' in sys.modules)") % (
            str(Path(tools.__file__).resolve().parent), str(self.root))
        r = subprocess.run([sys.executable, "-c", script], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False")
        self.write_config([
            {"name": "visible-rule", "tool": "write_file", "path": "docs/**", "action": "deny"},
            {"name": "ask-curl", "tool": "run_shell", "pattern": "\\bcurl\\b", "action": "ask"},
            {"name": "allow-all", "tool": "run_shell", "action": "allow"},
        ])
        fake = mock.Mock()
        save_mode = cerys.MODE
        try:
            with mock.patch.object(cerys, "console", fake):
                self.assertTrue(cerys.handle_command("/permissions", ""))
                printed = fake.print.call_args.args[0]
                self.assertIn("visible-rule", printed)
                self.assertIn("deny", printed)
                self.assertIn("docs/**", printed)
                # dry-run test command shows the winning rule/effect
                self.assertTrue(cerys.handle_command(
                    "/permissions test run_shell {\"command\": \"curl x\"}", ""))
                self.assertIn("confirm", fake.print.call_args.args[0])
                self.assertIn("ask-curl", fake.print.call_args.args[0])
                self.assertTrue(cerys.handle_command(
                    "/permissions test run_shell {\"command\": \"rm -rf /\"}", ""))
                self.assertIn("hard floor", fake.print.call_args.args[0])
                self.assertTrue(cerys.handle_command(
                    "/permissions test write_file {\"path\": \"docs/a.md\"}", ""))
                self.assertIn("blocked", fake.print.call_args.args[0])
                self.assertTrue(cerys.handle_command(
                    "/permissions test run_shell {\"command\": \"ls\"}", ""))
                self.assertIn("allow", fake.print.call_args.args[0])
                self.assertTrue(cerys.handle_command("/permissions test read_file", ""))
                self.assertIn("no permission rule matched", fake.print.call_args.args[0])
                self.assertTrue(cerys.handle_command(
                    "/permissions test run_shell {bad json", ""))
                self.assertIn("Invalid JSON", fake.print.call_args.args[0])
                cerys.MODE = "plan"
                self.assertTrue(cerys.handle_command(
                    "/permissions test run_shell {\"command\": \"ls\"}", ""))
                self.assertIn("plan mode", fake.print.call_args.args[0])
        finally:
            cerys.MODE = save_mode


if __name__ == "__main__":
    unittest.main()
