"""TUI ↔ line-REPL parity checks (Phase 6.5, ADR-0018).

The promise is not "every command has a button": it is that the TUI and the
line REPL drive the same dispatcher, the same five modes and the same voice
keys. These tests pin that contract, and the command matrix lives in
``docs/sessions/p65-parity.md``.
"""

import io
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="cerys-parity-")
os.environ["CERYS_DESK_CONFIG_DIR"] = str(Path(_TMP) / "cfg")
os.environ["XDG_STATE_HOME"] = str(Path(_TMP) / "state")
os.environ["XDG_RUNTIME_DIR"] = str(Path(_TMP) / "run")

import cerys
import modes
import session as session_mod
from tui.app import CerysTUI

# The command families the human surface must keep. Each one is documented in
# the `/help` panel; the TUI reaches every one through the shared dispatcher.
CORE_COMMANDS = (
    "/model", "/voice", "/listen", "/mic", "/think",
    "/mode", "/plan", "/build", "/chat", "/auto", "/approve", "/research",
    "/subagent", "/skill", "/selfedit", "/btw", "/clearbtw", "/remember",
    "/memory", "/scan", "/focus", "/resume", "/clear", "/compact", "/save",
    "/load", "/index", "/search", "/clearindex", "/context", "/theme",
    "/model status", "/model unload", "/model test", "/model why", "/model library", "/model history",
    "/agents", "/copy", "/files", "/usage", "/scratchpad", "/attach", "/queue", "/edits", "/diff", "/revert", "/quit",
)


def _help_text() -> str:
    from rich.console import Console

    buf = io.StringIO()
    old = cerys.console
    cerys.console = Console(file=buf, width=120, force_terminal=False,
                            no_color=True, highlight=False)
    try:
        cerys.handle_command("/help", "")
    finally:
        cerys.console = old
    return buf.getvalue()


class ParityTest(unittest.TestCase):
    def setUp(self):
        cerys._set_mode("chat", quiet=True)
        cerys.CANCEL.clear()

    def test_help_lists_every_core_command(self):
        text = _help_text()
        for command in CORE_COMMANDS:
            self.assertIn(command, text, f"/help no longer documents {command}")

    def test_every_mode_is_reachable_through_the_same_dispatcher(self):
        session = session_mod.CerysSession()
        try:
            for mode in modes.MODE_ORDER:
                self.assertTrue(session.command(f"/mode {mode}"))
                self.assertEqual(session.mode(), mode)
                self.assertEqual(session.snapshot()["mode"], mode)
        finally:
            session.close()
            cerys._set_mode("chat", quiet=True)

    def test_tui_binds_the_same_stop_mode_and_voice_keys(self):
        bindings = {b.key: b.action for b in CerysTUI.BINDINGS}
        self.assertEqual(bindings.get("f9"), "push_to_talk")
        self.assertEqual(bindings.get("shift+tab"), "next_mode")
        self.assertEqual(bindings.get("ctrl+c"), "cancel")
        self.assertEqual(bindings.get("ctrl+q"), "quit")
        self.assertEqual(bindings.get("ctrl+l"), "clear")
        self.assertEqual(bindings.get("f1"), "help")

    def test_tui_routes_slash_lines_through_the_shared_session(self):
        session = session_mod.CerysSession()
        try:
            with mock.patch.object(cerys, "handle_command", return_value=True) as cmd:
                self.assertTrue(session.command("/model"))
                cmd.assert_called_once()
        finally:
            session.close()

    def test_busy_flag_is_cleared_after_a_command(self):
        session = session_mod.CerysSession()
        try:
            session.command("/context")
            self.assertFalse(session.busy())
        finally:
            session.close()

    def test_unknown_command_is_not_claimed(self):
        session = session_mod.CerysSession()
        try:
            self.assertFalse(session.command("/definitely-not-a-command"))
        finally:
            session.close()


if __name__ == "__main__":
    unittest.main()
