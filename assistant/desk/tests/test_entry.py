"""Which surface `cerys` opens (Cerys).

The line REPL is the default: it is one of the owner's three main places (with the app and the phone), and it is what
`cerys`, the wake listener and the editor open. The full-screen TUI, the owner's least favourite, opens only with --tui.
main() is stopped right after it picks a surface, so nothing real starts and no login is asked for.
"""

import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="cerys-entry-")
os.environ["CERYS_DESK_CONFIG_DIR"] = str(Path(_TMP) / "cfg")
os.environ["XDG_STATE_HOME"] = str(Path(_TMP) / "state")
os.environ["XDG_RUNTIME_DIR"] = str(Path(_TMP) / "run")

import cerys


class _Terminal:
    """Stands in for stdin/stdout on a real terminal (the case where the TUI used to open by itself)."""

    def isatty(self):
        return True

    def write(self, s):
        return len(s)

    def flush(self):
        pass


class EntrySurface(unittest.TestCase):
    def test_the_command_takes_short_options(self):
        """`cerys -p "question"`, -c and -r reached nobody until 2026-12-23: the launcher took them for a folder."""
        import subprocess
        launcher = Path(__file__).resolve().parent.parent / "cerys"
        for given in (["-p", "hello there"], ["-c"], ["-r", "2"], ["--version"], ["/tmp"], []):
            r = subprocess.run([str(launcher), *given], capture_output=True, text=True, env={**os.environ, "CERYS_PYTHON": "/bin/echo"})
            self.assertEqual((r.returncode, r.stdout.split("cerys.py", 1)[-1].strip()), (0, " ".join(given)), r.stderr)
        self.assertEqual(subprocess.run([str(launcher), "/no/such/folder"], capture_output=True, env={**os.environ, "CERYS_PYTHON": "/bin/echo"}).returncode, 1)

    def pick(self, *argv, editor_fd=None):
        chosen = []

        class FakeTUI:
            def run(self):
                chosen.append("tui")

        def stop_at_login():
            chosen.append("repl")        # the REPL path starts with the local login gate
            return False                 # stop here: main() returns before anything real starts

        env = {k: v for k, v in os.environ.items() if k != "CERYS_EDIT_AGENT_FD"}
        if editor_fd is not None:
            env["CERYS_EDIT_AGENT_FD"] = editor_fd
        term = _Terminal()
        with mock.patch.object(sys, "argv", ["cerys", *argv]), \
                mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.dict(sys.modules, {"tui.app": types.SimpleNamespace(CerysTUI=FakeTUI)}), \
                mock.patch.object(cerys, "_require_login", stop_at_login), \
                mock.patch.object(sys, "stdin", term), mock.patch.object(sys, "stdout", term):
            cerys.main()
        return chosen

    def test_repl_is_the_default_on_a_terminal(self):
        self.assertEqual(self.pick(), ["repl"])

    def test_cli_is_still_accepted(self):
        self.assertEqual(self.pick("--cli"), ["repl"])

    def test_tui_opens_only_when_asked(self):
        self.assertEqual(self.pick("--tui"), ["tui"])

    def test_cli_wins_over_tui(self):
        self.assertEqual(self.pick("--tui", "--cli"), ["repl"])

    def test_editor_always_gets_the_repl(self):
        self.assertEqual(self.pick("--tui", editor_fd="3"), ["repl"])


if __name__ == "__main__":
    unittest.main()
