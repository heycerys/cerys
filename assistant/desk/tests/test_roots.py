"""P3.2 — multi-root grants (/roots, /grant, /ungrant)."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cerys
import safety
import tools
from safety import Safety


class GrantSafetyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "proj"
        self.extra = self.base / "extra"
        self.ro = self.base / "docs"
        for d in (self.root, self.extra, self.ro):
            d.mkdir()
        self.f = self.extra / "a.txt"
        self.f.write_text("hello\n")
        self.rf = self.ro / "r.txt"
        self.rf.write_text("read me\n")

    def tearDown(self):
        self.tmp.cleanup()

    def test_grant_readwrite_and_readonly(self):
        s = Safety([self.root], trust=False)
        s.boxed = lambda: True                                 # moderate: without a sandbox every command asks (test_freedom.py)
        self.assertEqual(s.check("chat", "read_file", {"path": str(self.f)})[0], "confirm")
        self.assertEqual(s.check("chat", "write_file",
                                 {"path": str(self.f), "content": "x"})[0], "confirm")
        self.assertEqual(s.grant_root(self.extra), self.extra)
        self.assertEqual(s.check("chat", "read_file", {"path": str(self.f)})[0], "allow")
        self.assertEqual(s.check("chat", "write_file",
                                 {"path": str(self.f), "content": "x"})[0], "allow")
        self.assertEqual(s.check("chat", "run_shell", {"command": "ls", "cwd": str(self.extra)})[0],
                         "allow")
        # read-only grant: reads allowed, writes/exec inside blocked even in trust mode
        self.assertEqual(s.grant_root(self.ro, readonly=True), self.ro)
        self.assertIn(self.ro, s.read_roots)
        self.assertEqual(s.check("chat", "read_file", {"path": str(self.rf)})[0], "allow")
        for trust in (False, True):
            st = Safety([self.root], trust=trust)
            st.grant_root(self.ro, readonly=True)
            self.assertEqual(st.check("chat", "write_file",
                                      {"path": str(self.rf), "content": "x"})[0], "blocked")
            self.assertEqual(st.check("plan", "read_file", {"path": str(self.rf)})[0], "allow")
            self.assertEqual(st.check("chat", "run_shell",
                                      {"command": "ls", "cwd": str(self.ro)})[0], "blocked")
            self.assertEqual(st.check("chat", "run_file", {"path": str(self.rf)})[0], "blocked")
        # revoke removes access; revoking the primary root is refused
        self.assertTrue(s.revoke_root(self.extra))
        self.assertFalse(s.revoke_root(self.extra))
        self.assertEqual(s.check("chat", "read_file", {"path": str(self.f)})[0], "confirm")
        with self.assertRaises(ValueError):
            s.revoke_root(self.root)
        # regranting read-only moving from rw removes the rw root
        s.grant_root(self.extra)
        s.grant_root(self.extra, readonly=True)
        self.assertNotIn(self.extra, s.roots)
        self.assertIn(self.extra, s.read_roots)
        with self.assertRaises(ValueError):
            s.grant_root(self.root, readonly=True)

    def test_grant_validation_and_sensitive_still_checked(self):
        s = Safety([self.root], trust=True)
        with self.assertRaises(ValueError):
            s.grant_root(self.base / "missing")
        with self.assertRaises(ValueError):
            s.grant_root(self.f)
        home_ssh = Path.home() / ".ssh"
        if not home_ssh.is_dir():
            self.skipTest("there is no .ssh folder here")
        s.grant_root(home_ssh)
        # sensitive locations still ask at the hard floor even under a trust-mode grant
        verdict, reason = s.check("chat", "write_file",
                                  {"path": str(home_ssh / "x"), "content": "x"})
        self.assertEqual(verdict, "confirm")
        self.assertIn("sensitive", reason)


class RootCommandsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.w1 = self.base / "w1"
        self.w2 = self.base / "w2"
        self.extra = self.base / "extra dir"
        self.ro = self.base / "ro"
        for d in (self.w1, self.w2, self.extra, self.ro):
            d.mkdir()
        self.att = self.base / "attached"
        self.att.mkdir()
        self._cwd = os.getcwd()
        os.chdir(self.w1)
        self._saved = {
            "workdir": cerys.WORK_DIR, "safety": cerys._safety,
            "grants": list(cerys._ROOT_GRANTS), "project": tools.PROJECT_DIR,
            "mode": cerys.MODE,
        }
        cerys.WORK_DIR = str(self.w1)
        cerys._safety = Safety([self.w1], trust=True)
        cerys.add_read_root(str(self.att))
        cerys._ROOT_GRANTS.clear()
        tools.PROJECT_DIR = str(self.w1)

    def tearDown(self):
        cerys._set_mode(self._saved["mode"] or "chat", quiet=True)
        os.chdir(self._cwd)
        cerys.WORK_DIR = self._saved["workdir"]
        cerys._safety = self._saved["safety"]
        cerys._ROOT_GRANTS[:] = self._saved["grants"]
        tools.PROJECT_DIR = self._saved["project"]
        self.tmp.cleanup()

    def test_slash_commands_and_persistence_across_set_workdir(self):
        fake = mock.Mock()
        with mock.patch.object(cerys, "console", fake):
            self.assertTrue(cerys.handle_command(f'/grant "{self.extra}"', ""))
            self.assertIn("read/write", fake.print.call_args.args[0])
            self.assertTrue(cerys.handle_command(f"/grant {self.ro} ro", ""))
            self.assertIn("read-only", fake.print.call_args.args[0])
            self.assertTrue(cerys.handle_command("/roots", ""))
            printed = fake.print.call_args.args[0]
            self.assertIn("Working directory:", printed)
            self.assertIn(str(self.extra), printed)
            self.assertIn("Read-only roots:", printed)
            self.assertIn(str(self.ro), printed)
            self.assertIn("Session grants:", printed)
            self.assertEqual(cerys._safety.check("chat", "write_file",
                                                 {"path": str(self.extra / "x"),
                                                  "content": "x"})[0], "allow")
            self.assertEqual(cerys._safety.check("chat", "write_file",
                                                 {"path": str(self.ro / "x"),
                                                  "content": "x"})[0], "blocked")
            # grants + attachments survive a working-directory switch
            cerys.set_workdir(str(self.w2))
            self.assertEqual(cerys.WORK_DIR, str(self.w2))
            self.assertIn(self.extra, cerys._safety.roots)
            self.assertIn(self.ro, cerys._safety.read_roots)
            self.assertIn(self.att, cerys._safety.read_roots)
            self.assertEqual(cerys._safety.check("chat", "read_file",
                                                 {"path": str(self.extra / "f")})[0], "allow")
            self.assertEqual(cerys._safety.check("chat", "write_file",
                                                 {"path": str(self.ro / "x"),
                                                  "content": "x"})[0], "blocked")
            self.assertTrue(cerys.handle_command(f"/ungrant {self.ro}", ""))
            self.assertIn("Revoked", fake.print.call_args.args[0])
            self.assertNotIn(self.ro, cerys._safety.read_roots)
            self.assertTrue(cerys.handle_command("/ungrant /nothing/here", ""))
            self.assertIn("Not granted", fake.print.call_args.args[0])
            self.assertTrue(cerys.handle_command("/grant", ""))
            self.assertIn("Usage: /grant", fake.print.call_args.args[0])
            self.assertTrue(cerys.handle_command("/ungrant", ""))
            self.assertIn("Usage: /ungrant", fake.print.call_args.args[0])
            self.assertTrue(cerys.handle_command(f"/grant {self.base / 'missing'}", ""))
            self.assertIn("Error:", fake.print.call_args.args[0])
            self.assertTrue(cerys.handle_command(f"/ungrant {self.w2}", ""))
            self.assertIn("Error:", fake.print.call_args.args[0])

    def test_grants_are_owner_commands_not_model_tools(self):
        for name in ("grant_root", "revoke_root", "roots", "ungrant"):
            self.assertNotIn(name, tools.TOOLS)
        self.assertTrue(cerys.grant_root(str(self.extra)).startswith("Granted read/write"))
        self.assertIn("Revoked", cerys.revoke_root(str(self.extra)))
        self.assertIn("Not granted", cerys.revoke_root(str(self.extra)))


if __name__ == "__main__":
    unittest.main()
