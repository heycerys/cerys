import tempfile
import unittest
from pathlib import Path

from safety import Safety, is_protected, redact

REPO = Path(__file__).resolve().parent.parent


class RedactTest(unittest.TestCase):
    def test_private_key(self):
        text = "-----BEGIN RSA PRIVATE KEY-----\nabc\n-----END RSA PRIVATE KEY-----"  # check_private: ok (fake key: tests redaction)
        self.assertNotIn("abc", redact(text))

    def test_assignment(self):
        text = "API_KEY = supersecret123 don't leak"
        out = redact(text)
        self.assertNotIn("supersecret123", out)
        self.assertIn("[REDACTED:secret]", out)

    def test_github_token(self):
        token = "ghp_" + "a" * 40
        out = redact(f"token: {token}")
        self.assertNotIn(token, out)
        self.assertIn("[REDACTED:", out)

    def test_plain_text_untouched(self):
        self.assertEqual(redact("hello world, x = 1"), "hello world, x = 1")

    def test_the_rule_is_part_of_her_own_source(self):
        import redact_rule
        self.assertIs(redact, redact_rule.redact)
        self.assertTrue(is_protected(Path(redact_rule.__file__)))       # changing it needs /selfedit


class ProtectedTest(unittest.TestCase):
    def test_own_repo_is_protected(self):
        self.assertTrue(is_protected(REPO / "cerys.py"))
        self.assertFalse(is_protected(Path("/tmp") / "elsewhere.py"))

    def test_the_shared_safety_rules_are_protected_too(self):
        import safety
        scripts = REPO.parent / "scripts"
        for name in safety.GUARD_RULES:
            self.assertTrue((scripts / f"{name}.py").is_file(), name)
            self.assertTrue(is_protected(scripts / f"{name}.py"), name)
            self.assertTrue(is_protected(REPO / ".." / "scripts" / f"{name}.py"), name)
        self.assertFalse(is_protected(scripts / "test_send_rule.py"))
        s = Safety([REPO.parent], trust=True)
        write = {"path": str(scripts / "send_rule.py"), "content": "x"}
        self.assertTrue(s.is_critical("write_file", write))            # auto mode asks as well
        self.assertIn("own source", s.needs_confirmation("write_file", write) or "")
        s.grant_selfedit("a better rule", "abc")
        self.assertFalse(s.is_critical("write_file", write))


class SafetyCheckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "proj"
        self.root.mkdir()
        self.s = Safety([self.root], trust=False)   # the moderate preset
        self.s.boxed = lambda: True

    def tearDown(self):
        self.tmp.cleanup()

    def test_normal_read_write_allowed(self):
        f = self.root / "code.py"
        f.write_text("x = 1")
        self.assertEqual(self.s.check("chat", "read_file", {"path": str(f)})[0], "allow")
        self.assertEqual(self.s.check("chat", "write_file", {"path": str(f)})[0], "allow")
        self.assertEqual(self.s.check("chat", "run_shell", {"command": "ls"})[0], "allow")

    def test_dangerous_shell_confirmed(self):
        for cmd in ("rm -rf /", "sudo make me a sandwich", "dd if=/dev/zero of=x",
                    "pip install requests", "git push --force origin main"):
            verdict, reason = self.s.check("chat", "run_shell", {"command": cmd})
            self.assertEqual(verdict, "confirm", cmd)

    def test_dangerous_python_confirmed(self):
        verdict, _ = self.s.check("chat", "run_python", {"code": "import subprocess; subprocess.run('ls')"})
        self.assertEqual(verdict, "confirm")

    def test_plan_mode_blocks_writes_and_exec(self):
        self.assertEqual(self.s.check("plan", "write_file", {"path": "x"})[0], "blocked")
        self.assertEqual(self.s.check("plan", "edit_file", {"path": "x"})[0], "blocked")
        self.assertEqual(self.s.check("plan", "run_shell", {"command": "ls"})[0], "blocked")
        self.assertEqual(self.s.check("plan", "module_run",
                                      {"module": "garden", "task": "example.com"})[0], "blocked")
        # reads and web stay available
        self.assertEqual(self.s.check("plan", "read_file", {"path": str(self.root / "x")})[0], "allow")
        self.assertEqual(self.s.check("plan", "web_search", {"query": "q"})[0], "allow")
        self.assertEqual(self.s.check("plan", "module_list", {})[0], "allow")

    def test_module_open_is_passive_and_module_run_is_exec(self):
        self.assertEqual(self.s.check("chat", "module_open", {"module": "garden"})[0], "allow")
        self.assertEqual(self.s.check("plan", "module_open", {"module": "garden"})[0], "allow")
        self.assertEqual(self.s.check("chat", "module_respawn", {"module": "garden"})[0], "allow")
        self.assertEqual(self.s.check("plan", "module_respawn", {"module": "garden"})[0], "allow")
        self.assertEqual(self.s.check("chat", "module_run",
                                      {"module": "garden", "task": "example.com"})[0], "allow")

    def test_sensitive_path_confirmed(self):
        verdict, _ = self.s.check("chat", "read_file", {"path": str(Path.home() / ".ssh" / "id_rsa")})
        self.assertEqual(verdict, "confirm")
        verdict, _ = self.s.check("chat", "write_file", {"path": str(self.root / ".env")})
        self.assertEqual(verdict, "confirm")

    def test_outside_root_confirmed(self):
        verdict, _ = self.s.check("chat", "write_file", {"path": "/tmp/cerys-desktop-elsewhere.txt"})
        self.assertEqual(verdict, "confirm")

    def test_own_source_confirmed(self):
        verdict, reason = self.s.check("chat", "edit_file", {"path": str(REPO / "cerys.py")})
        self.assertEqual(verdict, "confirm")
        self.assertIn("own source", reason)

    def test_command_mentioning_own_source_confirmed(self):
        verdict, _ = self.s.check("chat", "run_shell", {"command": f"sed -i s/a/b/ {REPO / 'tools.py'}"})
        self.assertEqual(verdict, "confirm")

    def test_web_and_plan_tools_always_allowed(self):
        self.assertEqual(self.s.check("plan", "web_fetch", {"url": "https://x"})[0], "allow")
        self.assertEqual(self.s.check("chat", "update_plan", {"steps": []})[0], "allow")


class AutoModeTest(unittest.TestCase):
    """Auto mode removes friction, not the hard safety floor."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "proj"
        self.root.mkdir()
        self.s = Safety([self.root])

    def tearDown(self):
        self.tmp.cleanup()

    def test_ordinary_dangerous_commands_are_auto_approved(self):
        for cmd in ("rm -rf build", "pip install requests", "git push origin main",
                    "chmod -R 755 .", "mkdir -p out"):
            self.s.begin_turn("")                # each on its own: after a command's output, sending waits (test_telegram_and_sending.py)
            verdict, _ = self.s.check("auto", "run_shell", {"command": cmd})
            self.assertEqual(verdict, "allow", cmd)

    def test_outside_root_write_is_auto_approved(self):
        verdict, _ = self.s.check("auto", "write_file", {"path": "/tmp/cerys-desktop-auto-ok.txt"})
        self.assertEqual(verdict, "allow")

    def test_catastrophic_commands_still_confirm(self):
        for cmd in ("rm -rf /", "rm -rf ~", "rm -rf /*", "mkfs.ext4 /dev/sdb1",
                    "dd if=/dev/zero of=/dev/sda", "shutdown -h now", "reboot",
                    "iptables -F", "systemctl poweroff", "git reset --hard HEAD",
                    "git push --force origin main"):
            verdict, _ = self.s.check("auto", "run_shell", {"command": cmd})
            self.assertEqual(verdict, "confirm", cmd)

    def test_system_paths_still_confirm(self):
        for cmd in ("rm -rf /etc/passwd", "rm -rf /usr/lib", "rm -rf /home"):
            verdict, _ = self.s.check("auto", "run_shell", {"command": cmd})
            self.assertEqual(verdict, "confirm", cmd)
        # a user's own subdirectory is ordinary project work
        self.assertEqual(self.s.check("auto", "run_shell",
                                      {"command": "rm -rf /home/user/build"})[0], "allow")
        # opaque Python naming a system path is not auto-approved
        self.assertEqual(self.s.check("auto", "run_python",
                                      {"code": "import os; os.remove('/etc/passwd')"})[0],
                         "confirm")
        self.assertEqual(self.s.check("auto", "run_python", {"code": "print(2 + 2)"})[0], "allow")
        self.assertEqual(self.s.check("auto", "run_python",
                                      {"code": "print('/etc/os-release')"})[0], "allow")

    def test_sensitive_files_still_confirm(self):
        verdict, _ = self.s.check("auto", "read_file",
                                  {"path": str(Path.home() / ".ssh" / "id_rsa")})
        self.assertEqual(verdict, "confirm")
        verdict, _ = self.s.check("auto", "write_file", {"path": str(self.root / ".env")})
        self.assertEqual(verdict, "confirm")

    def test_own_source_still_needs_the_typed_grant(self):
        self.assertEqual(self.s.check("auto", "edit_file", {"path": str(REPO / "cerys.py")})[0],
                         "confirm")
        self.s.grant_selfedit("auto-mode work", "abc")
        self.assertEqual(self.s.check("auto", "edit_file", {"path": str(REPO / "cerys.py")})[0],
                         "allow")

    def test_plan_still_blocks_in_auto(self):
        # auto is its own mode; it must not become a plan-mode escape hatch
        self.assertEqual(self.s.check("plan", "write_file", {"path": "x"})[0], "blocked")


class TrustModeTest(unittest.TestCase):
    """Trust mode is the default: act like the owner; only the hard floor asks."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "proj"
        self.root.mkdir()
        self.s = Safety([self.root])
        self.assertTrue(self.s.trust)

    def tearDown(self):
        self.tmp.cleanup()

    def test_ordinary_work_and_system_changes_are_allowed(self):
        for cmd in ("rm -rf build", "pip install requests", "git push origin main",
                    "systemctl --user restart cerys", "chmod -R 755 .", "mkdir -p out"):
            self.s.begin_turn("")
            verdict, _ = self.s.check("chat", "run_shell", {"command": cmd})
            self.assertEqual(verdict, "allow", cmd)

    def test_outside_writes_and_reads_are_allowed(self):
        self.assertEqual(self.s.check("chat", "write_file", {"path": "/tmp/cerys-desktop-trust-ok.txt"})[0], "allow")
        self.assertEqual(self.s.check("chat", "read_file", {"path": "/etc/hostname"})[0], "allow")

    def test_hard_floor_still_confirms(self):
        for cmd in ("rm -rf /", "rm -rf ~", "mkfs.ext4 /dev/sdb1",
                    "dd if=/dev/zero of=/dev/sda", "shutdown -h now", "reboot",
                    "systemctl suspend", "nmcli networking off", "iptables -F",
                    "ip link set eth0 down", "git reset --hard HEAD", "git push --force origin main"):
            verdict, _ = self.s.check("chat", "run_shell", {"command": cmd})
            self.assertEqual(verdict, "confirm", cmd)

    def test_sensitive_files_and_own_source_still_confirm(self):
        self.assertEqual(self.s.check("chat", "read_file",
                                      {"path": str(Path.home() / ".ssh" / "id_rsa")})[0], "confirm")
        self.assertEqual(self.s.check("chat", "write_file", {"path": str(self.root / ".env")})[0], "confirm")
        self.assertEqual(self.s.check("chat", "edit_file", {"path": str(REPO / "cerys.py")})[0], "confirm")

    def test_plan_still_blocks(self):
        self.assertEqual(self.s.check("plan", "write_file", {"path": "x"})[0], "blocked")


class SelfEditGrantTest(unittest.TestCase):
    """The /selfedit grant: user-typed only, scoped, revocable — and the
    test-suite gate that keeps Cerys honest about her own guardrails."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "proj"
        self.root.mkdir()
        self.s = Safety([self.root], trust=False)

    def tearDown(self):
        self.tmp.cleanup()

    def test_own_source_confirms_without_grant(self):
        verdict, reason = self.s.check("chat", "edit_file", {"path": str(REPO / "cerys.py")})
        self.assertEqual(verdict, "confirm")
        self.assertIn("/selfedit", reason)

    def test_grant_allows_own_source_writes(self):
        self.s.grant_selfedit("improve the parser", "abc123")
        for tool in ("edit_file", "write_file"):
            verdict, _ = self.s.check("chat", tool, {"path": str(REPO / "parsing.py")})
            self.assertEqual(verdict, "allow", tool)

    def test_grant_allows_commands_touching_own_source(self):
        self.s.grant_selfedit("run tests", "abc123")
        self.s._careful_needs = lambda tool, args: None      # what the presets ask on top is in test_freedom.py
        verdict, _ = self.s.check("chat", "run_shell",
                                  {"command": f"cd {REPO} && venv/bin/python -m unittest discover tests"})
        self.assertEqual(verdict, "allow")

    def test_revocation_restores_confirmation(self):
        self.s.grant_selfedit("x", "abc")
        self.assertEqual(self.s.check("chat", "edit_file", {"path": str(REPO / "cerys.py")})[0], "allow")
        self.assertTrue(self.s.revoke_selfedit())
        verdict, reason = self.s.check("chat", "edit_file", {"path": str(REPO / "cerys.py")})
        self.assertEqual(verdict, "confirm")
        # revoking again is a no-op
        self.assertFalse(self.s.revoke_selfedit())

    def test_dangerous_commands_still_confirm_under_grant(self):
        self.s.grant_selfedit("x", "abc")
        self.assertEqual(self.s.check("chat", "run_shell", {"command": "rm -rf /"})[0], "confirm")
        self.assertEqual(self.s.check("chat", "run_shell", {"command": "git reset --hard HEAD"})[0], "confirm")

    def test_plan_mode_blocks_even_under_grant(self):
        self.s.grant_selfedit("x", "abc")
        self.assertEqual(self.s.check("plan", "write_file", {"path": str(REPO / "cerys.py")})[0], "blocked")
        self.assertEqual(self.s.check("plan", "run_shell", {"command": "ls"})[0], "blocked")

    def test_outside_root_and_sensitive_still_guarded_under_grant(self):
        self.s.grant_selfedit("x", "abc")
        self.assertEqual(self.s.check("chat", "write_file", {"path": "/tmp/cerys-desktop-grant-outside.txt"})[0],
                         "confirm")
        self.assertEqual(self.s.check("chat", "read_file",
                                      {"path": str(Path.home() / ".ssh" / "id_rsa")})[0], "confirm")


class FreeSelfEditTest(unittest.TestCase):
    """In Free, approving the first edit of her own source grants self-edit for the session;
    deletions, internet actions and the rest of the hard floor still ask."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "proj"
        self.root.mkdir()
        self.s = Safety([REPO.parent], trust=True)
        self.s.selfedit_head = lambda: "abc123"

    def tearDown(self):
        self.tmp.cleanup()

    def test_first_approval_grants_selfedit_for_the_session(self):
        args = {"path": str(REPO / "cerys.py"), "content": "x"}
        verdict, reason = self.s.check("chat", "write_file", args)
        self.assertEqual(verdict, "confirm")
        self.assertIn("own source", reason)
        self.s.yes("write_file", args)
        self.assertIsNotNone(self.s.selfedit)
        self.assertEqual(self.s.selfedit["pre_hash"], "abc123")
        # subsequent edits to her own source are allowed without asking
        self.assertEqual(self.s.check("chat", "edit_file", {"path": str(REPO / "safety.py")})[0], "allow")
        self.assertEqual(self.s.check("chat", "write_file", {"path": str(REPO / "cerys.py"), "content": "y"})[0], "allow")
        self.assertEqual(self.s.check("chat", "run_shell", {"command": f"sed -i s/a/b/ {REPO / 'tools.py'}"})[0], "allow")
        # revoking asks again
        self.assertTrue(self.s.revoke_selfedit())
        self.assertEqual(self.s.check("chat", "edit_file", {"path": str(REPO / "safety.py")})[0], "confirm")

    def test_other_presets_do_not_auto_grant(self):
        for careful in (False, True):
            s = Safety([REPO.parent], trust=False)
            s.careful = careful
            args = {"path": str(REPO / "cerys.py"), "content": "x"}
            self.assertEqual(s.check("chat", "write_file", args)[0], "confirm")
            s.yes("write_file", args)
            self.assertIsNone(s.selfedit)
            self.assertEqual(s.check("chat", "write_file", args)[0], "confirm")

    def test_deletions_still_ask_after_grant(self):
        self.s.grant_selfedit("free mode", "abc")
        self.assertEqual(self.s.check("chat", "delete_file", {"path": str(REPO / "cerys.py")})[0], "confirm")
        self.assertEqual(self.s.check("chat", "delete_file", {"path": str(self.root / "a.txt")})[0], "confirm")
        patch = f"*** Begin Patch\n*** Delete File: {REPO / 'cerys.py'}\n*** End Patch\n"
        self.assertEqual(self.s.check("chat", "apply_patch", {"patch": patch})[0], "confirm")
        for cmd in ("rm build/x", "rm -rf build", "rmdir old", "shred -u x", "find . -name '*.tmp' -delete"):
            self.assertEqual(self.s.check("chat", "run_shell", {"command": cmd})[0], "confirm", cmd)
        self.assertEqual(self.s.check("chat", "run_python", {"code": "import shutil; shutil.rmtree('build')"})[0], "confirm")

    def test_internet_still_asks_after_grant(self):
        self.s.grant_selfedit("free mode", "abc")
        for tool, args in (("web_search", {"query": "x"}), ("web_fetch", {"url": "https://example.com"}),
                           ("show_image", {"query": "cat"}), ("open_url", {"url": "https://example.com"})):
            self.assertEqual(self.s.check("chat", tool, args)[0], "confirm", tool)
        for cmd in ("curl https://example.com", "wget https://example.com/x", "pip install requests",
                    "git push origin main", "npm install left-pad"):
            self.assertEqual(self.s.check("chat", "run_shell", {"command": cmd})[0], "confirm", cmd)
        self.assertEqual(self.s.check("chat", "run_python", {"code": "import requests; requests.get('https://example.com')"})[0], "confirm")

    def test_ordinary_self_edit_work_and_floor_still_run(self):
        self.s.grant_selfedit("free mode", "abc")
        for tool, args in (("run_shell", {"command": f"cd {REPO} && venv/bin/python -m unittest discover tests"}),
                           ("run_shell", {"command": "git status"}),
                           ("read_file", {"path": str(REPO / "cerys.py")}),
                           ("write_file", {"path": str(self.root / "notes.txt"), "content": "x"})):
            self.assertEqual(self.s.check("chat", tool, args)[0], "allow", (tool, args))
        for cmd in ("shutdown -h now", "reboot", "rm -rf /", "mkfs.ext4 /dev/sdz", "git reset --hard HEAD"):
            self.assertEqual(self.s.check("chat", "run_shell", {"command": cmd})[0], "confirm", cmd)
        self.assertEqual(self.s.check("chat", "write_file", {"path": str(Path.home() / ".ssh/id_rsa")})[0], "confirm")


class ReadOnlyRootTest(unittest.TestCase):
    """Attachments are readable, never writable or executable."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name).resolve()
        self.root = base / "proj"
        self.attach = base / "attachments"
        self.root.mkdir()
        self.attach.mkdir()
        (self.attach / "notes.md").write_text("# notes\n", encoding="utf-8")
        (self.attach / ".env").write_text("TOKEN=secret\n", encoding="utf-8")
        self.s = Safety([self.root], trust=False)
        self.s.add_read_root(self.attach)

    def tearDown(self):
        self.tmp.cleanup()

    def test_read_tools_allow_the_attachment_root(self):
        target = self.attach / "notes.md"
        for tool, args in (
            ("read_file", {"path": str(target)}),
            ("list_directory", {"path": str(self.attach)}),
            ("grep_files", {"pattern": "notes", "path": str(self.attach)}),
            ("glob_files", {"pattern": "*.md", "path": str(self.attach)}),
        ):
            self.assertEqual(self.s.check("chat", tool, args)[0], "allow", tool)

    def test_writes_and_edits_are_blocked(self):
        target = self.attach / "notes.md"
        for tool, args in (
            ("write_file", {"path": str(target), "content": "x"}),
            ("edit_file", {"path": str(target), "old_text": "notes", "new_text": "x"}),
            ("save_file", {"path": str(target)}),
        ):
            verdict, reason = self.s.check("chat", tool, args)
            self.assertEqual(verdict, "blocked", tool)
            self.assertIn("read-only", reason.lower())
        self.assertEqual((self.attach / "notes.md").read_text(encoding="utf-8"),
                         "# notes\n")

    def test_execution_inside_the_attachment_root_is_blocked(self):
        target = self.attach / "notes.md"
        for tool, args in (
            ("run_file", {"path": str(target)}),
            ("run_shell", {"command": "ls", "cwd": str(self.attach)}),
        ):
            verdict, reason = self.s.check("chat", tool, args)
            self.assertEqual(verdict, "blocked", tool)
            self.assertIn("read-only", reason.lower())

    def test_sensitive_file_inside_the_root_still_confirms(self):
        verdict, reason = self.s.check("chat", "read_file",
                                       {"path": str(self.attach / ".env")})
        self.assertEqual(verdict, "confirm")
        self.assertIn("sensitive", str(reason))

    def test_clearing_the_root_restores_the_outside_confirmation(self):
        target = self.attach / "notes.md"
        self.s.clear_read_roots()
        self.assertEqual(self.s.check("chat", "read_file", {"path": str(target)})[0],
                         "confirm")


if __name__ == "__main__":
    unittest.main()
