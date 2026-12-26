"""Workspace tests with an in-memory tmux (no tmux process, no terminal)."""

from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from shared.surfaces import Surface
from shared.workspace import TmuxWorkspace, WorkspaceError


class FakeTmux:
    def __init__(self, socket_dir: Path | None = None):
        self.session = False
        self.windows: list[dict] = []
        self.clients = 0
        self.calls: list[list[str]] = []
        self.socket_dir = socket_dir or Path(tempfile.mkdtemp())
        self.counter = 0

    def __call__(self, argv, timeout=10.0):
        self.calls.append(list(argv))
        joined = " ".join(argv)
        if "has-session" in argv:
            return self._done(argv, 0 if self.session else 1)
        if "new-session" in argv:
            self.session = True
            name = self._value(argv, "-n") or "window"
            self.windows = [{"index": 0, "name": name, "active": True,
                             "dead": False}]
            return self._done(argv)
        if "new-window" in argv:
            name = self._value(argv, "-n") or "window"
            self.counter += 1
            self.windows.append({"index": self.counter, "name": name,
                                 "active": False, "dead": False})
            return self._done(argv)
        if "set-option" in argv or "bind" in argv or "detach-client" in argv:
            return self._done(argv)
        if "list-windows" in argv:
            out = "".join(
                f"{w['index']}\t{w['name']}\t{int(w['active'])}\t"
                f"{int(w.get('dead', False))}\n"
                for w in self.windows)
            return self._done(argv, stdout=out)
        if "list-clients" in argv:
            if any("client_activity" in str(arg) for arg in argv):
                out = "".join(f"{1700000000 + i}\n" for i in range(self.clients))
            else:
                out = "".join(f"/dev/pts/{i}\n" for i in range(self.clients))
            return self._done(argv, stdout=out)
        if "display-message" in argv:
            return self._done(argv, stdout=str(self.socket_dir / "sock"))
        if "select-window" in argv:
            target = self._value(argv, "-t") or ""
            index = int(target.rsplit(":", 1)[-1])
            for window in self.windows:
                window["active"] = window["index"] == index
            return self._done(argv)
        if "respawn-pane" in argv:
            target = self._value(argv, "-t") or ""
            index = int(target.rsplit(":", 1)[-1])
            for window in self.windows:
                if window["index"] == index:
                    window["dead"] = False
                    window["active"] = True
            return self._done(argv)
        if "kill-server" in argv:
            self.session = False
            self.windows = []
            return self._done(argv)
        return self._done(argv, 1, stderr="unexpected")

    @staticmethod
    def _value(argv, flag):
        try:
            return argv[argv.index(flag) + 1]
        except (ValueError, IndexError):
            return None

    @staticmethod
    def _done(argv, code=0, stdout="", stderr=""):
        return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr=stderr)


def surface(name: str) -> Surface:
    return Surface(id=name, label=name.title(), detail="test",
                   cmd=("/bin/sh", "-c", "sleep 30"), cwd=Path("/tmp"),
                   ready=True, hint="")


class TmuxWorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.socket_dir = Path(self.dir.name)
        self.socket_dir.chmod(0o700)
        self.fake = FakeTmux(self.socket_dir)
        self.ws = TmuxWorkspace(server="test", session="cerys",
                                tmux="/usr/bin/tmux", run=self.fake,
                                passthrough=self.fake)

    def tearDown(self):
        self.dir.cleanup()

    def test_ensure_creates_session_and_windows_then_is_idempotent(self):
        self.ws.ensure([surface("cerys"), surface("editor"), surface("other")])
        self.assertEqual([w["name"] for w in self.ws.windows()],
                         ["cerys", "editor", "other"])
        calls = len(self.fake.calls)
        self.ws.ensure([surface("cerys"), surface("editor"), surface("other")])
        new_windows = [c for c in self.fake.calls[calls:] if "new-window" in c]
        self.assertEqual(new_windows, [])

    def test_options_come_after_the_session_exists(self):
        self.ws.ensure([surface("cerys")])
        commands = [c for c in self.fake.calls if "set-option" in c]
        self.assertTrue(commands)
        first_set = self.fake.calls.index(commands[0])
        first_new = next(i for i, c in enumerate(self.fake.calls)
                         if "new-session" in c)
        self.assertLess(first_new, first_set)
        self.assertTrue(any("remain-on-exit" in c and "on" in c
                            for c in commands))

    def test_dead_window_is_visible_and_can_respawn(self):
        self.ws.ensure([surface("cerys"), surface("other")])
        self.fake.windows[1]["dead"] = True
        dead = [w for w in self.ws.status()["windows"] if w["dead"]]
        self.assertEqual([w["name"] for w in dead], ["other"])
        self.ws.respawn(surface("other"))
        other = next(w for w in self.ws.windows() if w["name"] == "other")
        self.assertFalse(other["dead"])
        self.assertTrue(other["active"])

    def test_respawn_unknown_window_is_an_error(self):
        self.ws.ensure([surface("cerys")])
        with self.assertRaises(WorkspaceError):
            self.ws.respawn(surface("other"))

    def test_unready_surfaces_are_skipped(self):
        missing = Surface(id="other", label="Other", detail="", cmd=(),
                          cwd=Path("/tmp"), ready=False, hint="install it")
        self.ws.ensure([surface("cerys"), missing])
        self.assertEqual([w["name"] for w in self.ws.windows()], ["cerys"])

    def test_focus_selects_the_named_window(self):
        self.ws.ensure([surface("cerys"), surface("other")])
        self.ws.focus("other")
        active = [w["name"] for w in self.ws.windows() if w["active"]]
        self.assertEqual(active, ["other"])

    def test_focus_unknown_window_is_an_error(self):
        self.ws.ensure([surface("cerys")])
        with self.assertRaises(WorkspaceError):
            self.ws.focus("nope")

    def test_status_reports_running_and_attached(self):
        self.ws.ensure([surface("cerys")])
        self.fake.clients = 2
        data = self.ws.status()
        self.assertTrue(data["running"])
        self.assertEqual(data["attached"], 2)
        self.assertEqual(data["windows"][0]["name"], "cerys")

    def test_client_activity_is_the_newest_client_timestamp(self):
        self.ws.ensure([surface("cerys")])
        self.assertEqual(self.ws.client_activity(), None)
        self.fake.clients = 2
        self.assertEqual(self.ws.client_activity(), 1700000001)

    def test_stop_kills_the_server(self):
        self.ws.ensure([surface("cerys")])
        self.ws.stop()
        self.assertFalse(self.ws.has_session())

    def test_group_readable_socket_directory_is_refused(self):
        self.socket_dir.chmod(0o755)
        with self.assertRaises(WorkspaceError):
            self.ws.ensure([surface("cerys")])

    def test_no_ready_surfaces_is_an_error(self):
        with self.assertRaises(WorkspaceError):
            self.ws.ensure([])


if __name__ == "__main__":
    unittest.main()
