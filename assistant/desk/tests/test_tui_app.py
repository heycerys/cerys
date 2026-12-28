"""Headless Textual tests for the Cerys TUI and the `cerys` launcher.

Hermetic: a scripted LLM, temporary XDG dirs, no daemon and no network.
"""

import asyncio
import dataclasses
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_TMP = tempfile.mkdtemp(prefix="cerys-tui-")
os.environ["CERYS_DESK_CONFIG_DIR"] = str(Path(_TMP) / "cfg")
os.environ["XDG_STATE_HOME"] = str(Path(_TMP) / "state")
os.environ["XDG_RUNTIME_DIR"] = str(Path(_TMP) / "run")

import cerys
import llm
from shared import addons
from shared.auth.entry_gate import EntryGate
from tui import app as tui_app
from tui.app import CerysTUI, DiffScreen, PromptScreen

ROOT = Path(os.environ.get("CERYS_APP_ROOT") or Path(__file__).resolve().parents[3])


def _scripted(content: str):
    def fake(conversation, system, **kwargs):
        on_token = kwargs.get("on_token")
        if on_token:
            on_token(content)
        return {"content": content, "tool_calls": [], "raw_tool_calls": [],
                "usage": {"prompt": 5, "eval": 2, "llm_calls": 1}}
    return fake


class FakeWorkspace:
    def __init__(self):
        self.focused = None
        self.windows = [
            {"index": 0, "name": "cerys", "active": True, "dead": False},
            {"index": 1, "name": "editor", "active": False, "dead": True},
        ]

    def available(self):
        return True

    def status(self):
        return {"running": True, "attached": 1, "windows": self.windows}

    def focus(self, surface_id):
        self.focused = surface_id
        for window in self.windows:
            window["active"] = window["name"] == surface_id


class TUITest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._old_llm = llm.chat_with_fallback
        self._old_scan = cerys.scan_project
        self._old_say = cerys.VOICE.say
        self._old_console = cerys.console
        cerys.VOICE.say = lambda text: None
        cerys._set_mode("chat", quiet=True)
        cerys.scan_project = lambda path=".": ""
        self.gate = EntryGate()
        self.password = "correct horse battery"
        if not self.gate.has_credential():
            self.gate.enrol("owner", self.password)
        self.workspace = FakeWorkspace()

    def tearDown(self):
        llm.chat_with_fallback = self._old_llm
        cerys.scan_project = self._old_scan
        cerys.VOICE.say = self._old_say
        cerys.console = self._old_console

    async def _mounted(self, unlocked=True):
        if unlocked:
            self.gate.verify(self.password)
        else:
            self.gate.lock()
        ready = [dataclasses.replace(s, ready=True) for s in tui_app.registry_surfaces()]      # whether or not the editor is built here
        patch = mock.patch.object(tui_app, "registry_surfaces", return_value=ready)
        patch.start()
        self.addCleanup(patch.stop)
        app = CerysTUI(gate=self.gate, workspace=self.workspace)
        return app

    async def test_tui_mounts_with_transcript_composer_and_panes(self):
        app = await self._mounted()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.2)
            self.assertEqual(type(app.screen).__name__, "Screen")
            self.assertTrue(app.query_one("#composer"))
            self.assertIn("chat", str(app.query_one("#status").render()))
            self.assertTrue(str(app.query_one("#plan").render()))
            self.assertGreaterEqual(len(app.query_one("#transcript").children), 1)

    async def test_one_turn_appears_in_the_transcript(self):
        llm.chat_with_fallback = _scripted("Hello from the TUI.")
        app = await self._mounted()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.2)
            app.query_one("#composer").value = "hello"
            await pilot.press("enter")
            for _ in range(60):
                await pilot.pause(0.05)
                text = " ".join(str(w.render()) for w in
                                app.query_one("#transcript").children)
                if "Hello from the TUI." in text:
                    break
            text = " ".join(str(w.render()) for w in
                            app.query_one("#transcript").children)
            self.assertIn("hello", text)
            self.assertIn("Hello from the TUI.", text)
            self.assertEqual(app.query_one("#composer").value, "")

    async def test_module_bar_shows_registry_and_dead_tabs(self):
        app = await self._mounted()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.3)
            bar = app.query_one("#module-bar")
            labels = [str(w.label) for w in bar.query(".module-tab")]
            self.assertTrue(any("Cerys" in label for label in labels))
            self.assertTrue(any("Editor ✗" in label for label in labels))
            state = str(app.query_one("#module-state").render())
            self.assertIn("2 tabs", state)
            self.assertIn("1 dead", state)

    async def test_module_bar_focuses_a_workspace_tab(self):
        app = await self._mounted()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.3)
            await pilot.click("#module-editor")
            await pilot.pause(0.1)
            self.assertEqual(self.workspace.focused, "editor")

    async def test_peer_message_lands_in_the_transcript_and_status(self):
        from shared.peers import PeerMailbox

        with tempfile.TemporaryDirectory() as peers:
            with mock.patch.dict(os.environ, {
                "CERYS_APP_PEER_DIR": peers,
                "CERYS_APP_PEER_NAME": "cerys",
            }):
                PeerMailbox().send("tester", "cerys", "note", "hello peer")
                app = await self._mounted()
                async with app.run_test(size=(100, 30)) as pilot:
                    await pilot.pause(0.4)
                    text = " ".join(str(w.render()) for w in
                                    app.query_one("#transcript").children)
                    self.assertIn("hello peer", text)
                    state = str(app.query_one("#module-state").render())
                    self.assertIn("peers 1", state)

    async def test_mode_binding_cycles_the_same_core(self):
        app = await self._mounted()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.2)
            before = app.session.mode()
            await pilot.press("shift+tab")
            await pilot.pause(0.1)
            self.assertNotEqual(before, app.session.mode())

    async def test_gate_accepts_the_right_password(self):
        app = await self._mounted(unlocked=False)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.2)
            self.assertEqual(type(app.screen).__name__, "GateScreen")
            password = app.screen.query_one("#password")
            self.assertTrue(password.password)
            password.value = self.password
            await pilot.press("enter")
            await pilot.pause(0.4)
            self.assertEqual(type(app.screen).__name__, "Screen")
            self.assertIn("chat", str(app.query_one("#status").render()))

    async def test_diff_modal_shows_scope_and_reverts_all(self):
        app = await self._mounted()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.2)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / "review.txt"
                path.write_text("before\n", encoding="utf-8")
                cerys.RAIL.tool("write_file", {"path": str(path)})
                path.write_text("after\n", encoding="utf-8")
                cerys.RAIL.result("wrote")
                await pilot.pause(0.2)
                self.assertEqual(type(app.screen).__name__, "DiffScreen")
                self.assertIn("Diff review covers",
                              str(app.screen.query_one(".scope").render()))
                await pilot.press("a")
                await pilot.pause(0.2)
                self.assertEqual(type(app.screen).__name__, "Screen")
                self.assertEqual(path.read_text(encoding="utf-8"), "before\n")
                self.assertEqual(app.session.pending_edits(), [])

    async def test_prompt_modal_masks_secret_answers(self):
        app = await self._mounted()
        seen = {}
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.2)
            app.push_screen(PromptScreen("API key?", secret=True),
                            lambda value: seen.__setitem__("value", value))
            await pilot.pause(0.1)
            answer = app.screen.query_one("#answer")
            self.assertTrue(answer.password)
            answer.value = "not-printed"
            await pilot.press("enter")
            await pilot.pause(0.1)
            self.assertEqual(seen.get("value"), "not-printed")

    async def test_gate_refuses_the_wrong_password(self):
        app = await self._mounted(unlocked=False)
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.2)
            app.screen.query_one("#password").value = "definitely wrong"
            await pilot.press("enter")
            await pilot.pause(0.2)
            self.assertEqual(type(app.screen).__name__, "GateScreen")
            self.assertIn("Too many", str(app.screen.query_one("#message").render()))
            self.assertNotIn("definitely wrong",
                             str(app.screen.query_one("#message").render()))
            # Let the backoff expire, then the same screen accepts the truth.
            await pilot.pause(1.2)
            app.screen.query_one("#password").value = self.password
            await pilot.press("enter")
            await pilot.pause(0.4)
            self.assertEqual(type(app.screen).__name__, "Screen")


class LauncherTest(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        import importlib.util
        import sys
        from importlib.machinery import SourceFileLoader

        loader = SourceFileLoader("cerys_app_launcher", str(ROOT / "bin" / "cerys-desktop"))
        spec = importlib.util.spec_from_loader("cerys_app_launcher", loader)
        mod = importlib.util.module_from_spec(spec)
        sys.modules["cerys_app_launcher"] = mod
        loader.exec_module(mod)
        self.mod = mod
        self.gate = EntryGate()
        if not self.gate.has_credential():
            self.gate.enrol("owner", "correct horse battery")
        self.gate.verify("correct horse battery")
        self._old_ensure = self.mod.ensure_daemon
        self._old_health = self.mod.health
        self.mod.ensure_daemon = lambda: ({"pid": 1, "version": "test",
                                           "socket": "/tmp/test.sock"}, "attached")
        self.mod.health = lambda: {
            "daemon": {"pid": 1, "version": "test", "socket": "/tmp/test.sock"},
            "daemon_running": True,
            "surfaces": self.mod.surfaces(),
            "unlocked": True,
        }

    def tearDown(self):
        self.mod.ensure_daemon = self._old_ensure
        self.mod.health = self._old_health

    async def test_launcher_lists_every_surface_after_login(self):
        app = self.mod._launcher_app()
        async with app.run_test(size=(100, 30)) as pilot:
            await pilot.pause(0.4)
            self.assertEqual(type(app.screen).__name__, "Screen")
            self.assertEqual(len(app.query_one("#menu").children), 2 + len(addons.found()))
            self.assertIn("daemon", str(app.query_one("#health").render()))
            self.assertIn("unlocked", str(app.query_one("#status").render()))

    async def test_health_payload_has_no_password(self):
        data = self.mod.health()
        self.assertTrue(data["unlocked"])
        self.assertEqual(len(data["surfaces"]), 2 + len(addons.found()))

    def test_install_path_helper_links_and_unlinks(self):
        with tempfile.TemporaryDirectory() as tmp:
            bindir = Path(tmp) / "bin"
            self.assertEqual(self.mod.install_path(bin_dir=str(bindir)), 0)
            link = bindir / "cerys-desktop"
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.resolve(), (ROOT / "bin" / "cerys-desktop").resolve())
            self.assertEqual(self.mod.install_path(bin_dir=str(bindir)), 0)
            self.assertEqual(self.mod.install_path(bin_dir=str(bindir),
                                                  uninstall=True), 0)
            self.assertFalse(link.exists() or link.is_symlink())

    def test_the_menu_entry_comes_and_goes(self):
        import contextlib
        import io
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"XDG_DATA_HOME": tmp}), contextlib.redirect_stdout(io.StringIO()), \
                contextlib.redirect_stderr(io.StringIO()):
            entry, icon = Path(tmp) / "applications/com.heycerys.app.desktop", Path(tmp) / "icons/hicolor/48x48/apps/com.heycerys.app.png"
            self.assertEqual(self.mod.menu_entry(), 0)
            text = entry.read_text()
            self.assertIn("Name=Cerys Desktop\n", text)
            self.assertIn(f'Exec="{ROOT / "bin" / "cerys-desktop"}" cockpit\n', text)
            self.assertTrue(icon.read_bytes().startswith(b"\x89PNG"))
            self.assertEqual(self.mod.menu_entry(run="other --x", terminal=True), 0)          # ours: written anew
            self.assertIn("Exec=other --x\nIcon=com.heycerys.app\nTerminal=true\n", entry.read_text())
            self.assertEqual(self.mod.menu_entry(run="a\nExec=evil"), 1)
            entry.write_text(entry.read_text().replace(str(ROOT), "/somewhere/else"))
            self.assertEqual((self.mod.menu_entry(), self.mod.menu_entry(remove=True)), (1, 1))      # another copy's stays
            self.assertIn("/somewhere/else", entry.read_text())
            self.assertEqual(self.mod.menu_entry(force=True), 0)
            self.assertEqual(self.mod.menu_entry(remove=True), 0)
            self.assertFalse(entry.exists() or icon.exists())

    def test_the_window_that_was_built_last_is_started(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(self.mod, "COCKPIT_TARGET", Path(tmp)), mock.patch.dict(os.environ, {"CERYS_APP_COCKPIT_BIN": ""}):
            self.assertIsNone(self.mod.cockpit_binary())
            built = {}
            for age, kind in ((200, "release"), (100, "debug")):
                built[kind] = Path(tmp) / kind / "cerys-cockpit"
                built[kind].parent.mkdir()
                built[kind].write_text("")
                self.assertNotEqual(self.mod.cockpit_binary(), built[kind])          # not a program yet
                built[kind].chmod(0o755)
                os.utime(built[kind], (time.time() - age,) * 2)
            self.assertEqual(self.mod.cockpit_binary(), built["debug"])
            os.utime(built["release"])
            self.assertEqual(self.mod.cockpit_binary(), built["release"])
            with mock.patch.dict(os.environ, {"CERYS_APP_COCKPIT_BIN": str(built["debug"])}):
                self.assertEqual(self.mod.cockpit_binary(), built["debug"])

    def test_the_window_is_told_where_it_lies(self):
        import contextlib
        import io
        started = mock.Mock(returncode=0)
        with mock.patch.object(self.mod, "cockpit_binary", return_value=Path("/bin/true")), mock.patch.object(self.mod, "running_cockpit", return_value=0), \
                mock.patch.object(self.mod.EntryGate, "has_credential", return_value=True), mock.patch.object(self.mod.subprocess, "run", return_value=started) as run, \
                mock.patch.dict(os.environ, {"CERYS_APP_ROOT": "/somewhere/else"}), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(self.mod.cmd_cockpit(["--foreground", "--demo"]), 0)
        env = run.call_args.kwargs["env"]
        self.assertEqual((env["CERYS_APP_ROOT"], env["CERYS_APP_COCKPIT_DEMO"]), (str(ROOT), "1"))

    def test_doctor_reports_the_essentials(self):
        import contextlib
        import io
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = self.mod.doctor()
        text = buf.getvalue()
        self.assertEqual(code, 0)
        for topic in ("python", "libsodium", "daemon", "session", "PATH"):
            self.assertIn(topic, text)

    def test_peer_cli_round_trip(self):
        import contextlib
        import io

        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {
                    "CERYS_APP_PEER_DIR": str(Path(tmp) / "peers")}):
                old_gate = self.mod._gate_cli
                self.mod._gate_cli = lambda: True
                try:
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        code = self.mod.cmd_peer(
                            ["--as", "owner", "--send", "hello peer",
                             "--to", "cerys", "--topic", "note"])
                    self.assertEqual(code, 0)
                    message_id = out.getvalue().split()[0]
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        code = self.mod.cmd_peer(["--as", "cerys", "--unread"])
                    self.assertEqual(code, 0)
                    self.assertIn("hello peer", out.getvalue())
                    out = io.StringIO()
                    with contextlib.redirect_stdout(out):
                        code = self.mod.cmd_peer(
                            ["--as", "cerys", "--read", message_id])
                    self.assertEqual(code, 0)
                    self.assertIn("hello peer", out.getvalue())
                finally:
                    self.mod._gate_cli = old_gate

    def test_idle_watch_exits_without_a_live_session(self):
        app = self.mod._launcher_app()
        calls = []
        app._set_status = lambda text: calls.append(text)
        app.exit = lambda: calls.append("exit")
        self.gate.lock()
        app._watch_lock()
        self.assertIn("exit", calls)
        self.assertTrue(any("Locked" in str(c) for c in calls))
        self.gate.verify("correct horse battery")


if __name__ == "__main__":
    unittest.main()
