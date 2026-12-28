"""Her commands and the pages she opens, in Cerys Desktop's network log (net_ledger.record_command, ../scripts/net_words.py). `true || curl` names curl and
never starts it, so nothing here leaves this computer."""
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import confined
import net_ledger
import safety
import shell_sessions
import tools

SENDS = "true || curl https://a.example/SECRETWORD"
sandbox = safety.Safety.shared_rule("sandbox")


@unittest.skipIf(net_ledger._egress is None, "Cerys Desktop isn't installed here, so there is no log")
class NetworkRows(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="cerys-net-rows-")
        self.addCleanup(tmp.cleanup)
        self.log = Path(tmp.name) / "egress"
        self.work = Path(tmp.name) / "work"
        self.work.mkdir()
        for p in (mock.patch.dict(os.environ, {"CERYS_APP_EGRESS_DIR": str(self.log)}), mock.patch.object(confined, "_switch", False),
                  mock.patch.object(tools, "PROJECT_DIR", self.work)):
            p.start()
            self.addCleanup(p.stop)

    def rows(self):
        raw = "".join(p.read_text() for p in self.log.glob("*")) if self.log.is_dir() else ""
        self.assertNotIn("SECRETWORD", raw)
        found = [(r["destination"], r["purpose"], r["outcome"]) for r in reversed(net_ledger._egress.read_events())]
        net_ledger._egress.clear()
        return found

    def test_run_shell(self):
        tools.run_shell(SENDS, str(self.work))
        self.assertEqual(self.rows(), [("process:curl", "cerys.command", "ok")])
        tools.run_shell(SENDS + "; false", str(self.work))
        self.assertEqual(self.rows(), [("process:curl", "cerys.command", "unknown")])
        self.assertIn("SECRETWORD", tools.run_shell("echo SECRETWORD curl", str(self.work)))
        self.assertEqual(self.rows(), [])

    @unittest.skipIf(sandbox.why_not(), "there is no sandbox on this computer")
    def test_in_the_sandbox_too(self):
        with mock.patch.object(confined, "_switch", True):
            tools.run_shell(SENDS, str(self.work))
        self.assertEqual(self.rows(), [("process:curl", "cerys.command", "ok")])

    def test_python_and_script_files(self):
        tools.run_python("if False:\n    pass\nimport urllib.request  # SECRETWORD", str(self.work))
        self.assertEqual(self.rows(), [("process:python", "cerys.command", "ok")])
        tools.run_python("print(1)", str(self.work))
        self.assertEqual(self.rows(), [])
        (self.work / "get.sh").write_text(SENDS + "\n")
        tools.run_file(str(self.work / "get.sh"), str(self.work))
        self.assertEqual(self.rows(), [("process:curl", "cerys.command", "ok")])

    def test_background_shells(self):
        out = tools.shell_start(SENDS, str(self.work), background=False)
        self.assertNotIn("Error", out)
        self.assertEqual(self.rows(), [("process:curl", "cerys.command", "unknown")])          # written when it started
        tools.shell_start("cat", str(self.work))
        shell = next(reversed(shell_sessions.manager()._sessions))      # this one, not a shell that an earlier test left open
        self.addCleanup(shell_sessions.shell_stop, shell, "KILL")
        self.assertEqual(self.rows(), [])
        tools.shell_write(shell, "ssh SECRETWORD\n")
        self.assertEqual(self.rows(), [("process:ssh", "cerys.command", "unknown")])

    def test_what_the_owner_types_is_not_hers(self):
        tools.run_own(SENDS)
        self.assertEqual(self.rows(), [])

    def test_a_mistake_in_the_rule_stops_nothing(self):
        with mock.patch.object(net_ledger, "words", side_effect=RuntimeError):
            self.assertIn("hello", tools.run_shell("echo hello", str(self.work)))
            self.assertIn("hello", tools.shell_start("echo hello", str(self.work), background=False))

    def test_a_page_in_the_browser(self):
        import desktop
        with mock.patch.object(desktop, "_url_allowed"), mock.patch.object(desktop, "_hyprland_ok", return_value=False), \
             mock.patch.object(desktop, "_default_browser", return_value=(["firefox"], "Firefox", {"firefox"})), mock.patch.object(desktop, "_launch", return_value="ok"):
            desktop.open_url("https://news.example/SECRETWORD")
            desktop.open_url("http://localhost:3000/")
        self.assertEqual(self.rows(), [("news.example:443", "cerys.open_url", "ok")])


if __name__ == "__main__":
    unittest.main()
