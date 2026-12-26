"""Hermetic tests for the constrained cockpit PTY bridge."""

from __future__ import annotations

import base64
import os
import queue
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.cockpit.gateway import EventHub
from apps.cockpit.pty_host import PtyHost, PtyUnavailable, shell_surface
from shared.surfaces import Surface


def surface(name: str = "editor", *, cmd=None, ready: bool = True) -> Surface:
    return Surface(
        id=name, label=name.title(), detail="test",
        cmd=cmd or ("/bin/sh", "-c", "printf 'ready\\n'; cat"),
        cwd=Path("/tmp"), ready=ready, hint="install it",
    )


class PtyHostTest(unittest.TestCase):
    def setUp(self):
        self.hub = EventHub()
        self.queue = self.hub.subscribe()
        self.host = PtyHost(
            self.hub, allowed={"editor"},
            resolver=lambda name: surface(name) if name == "editor" else None,
        )

    def tearDown(self):
        self.host.close_all()
        self.hub.unsubscribe(self.queue)

    def drain(self, wanted: str, limit: float = 5.0) -> str:
        deadline = time.time() + limit
        text = ""
        while time.time() < deadline:
            try:
                event = self.queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if event.get("type") == "pty_output":
                text += base64.b64decode(event["data"]).decode("utf-8", "replace")
                if wanted in text:
                    return text
        self.fail(f"never saw {wanted!r}; got {text!r}")

    def test_open_read_input_resize_close(self):
        opened = self.host.open("editor", cols=100, rows=30)
        self.assertEqual(opened["surface"], "editor")
        self.assertEqual(opened["cols"], 100)
        self.assertEqual(opened["rows"], 30)
        self.assertIn("ready", self.drain("ready"))
        self.assertEqual(self.host.input(opened["id"], "hello\n"), {"accepted": True})
        self.assertIn("hello", self.drain("hello"))
        resized = self.host.resize(opened["id"], 120, 40)
        self.assertEqual(resized, {"cols": 120, "rows": 40})
        self.assertEqual(self.host.close(opened["id"]), {"closed": True})
        deadline = time.time() + 5
        exit_event = None
        while time.time() < deadline:
            try:
                event = self.queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if event.get("type") == "pty_exit" and event.get("id") == opened["id"]:
                exit_event = event
                break
        self.assertIsNotNone(exit_event)
        with self.assertRaises(KeyError):
            self.host.input(opened["id"], "late")

    def test_unknown_and_disallowed_surfaces_are_refused(self):
        with self.assertRaises(PtyUnavailable):
            self.host.open("nope")

        other = PtyHost(self.hub, allowed={"editor"},
                        resolver=lambda name: surface("cerys"))
        with self.assertRaises(PtyUnavailable):
            other.open("cerys")

    def test_unready_surface_is_refused(self):
        host = PtyHost(
            self.hub, allowed={"editor"},
            resolver=lambda name: surface("editor", ready=False),
        )
        with self.assertRaises(PtyUnavailable):
            host.open("editor")

    def test_resize_is_clamped(self):
        opened = self.host.open("editor")
        resized = self.host.resize(opened["id"], 9999, -1)
        self.assertEqual(resized["cols"], 500)
        self.assertEqual(resized["rows"], 2)

    def test_stale_id_is_a_key_error(self):
        with self.assertRaises(KeyError):
            self.host.input("deadbeef", "x")

    def test_close_all_is_idempotent(self):
        self.host.open("editor")
        self.host.open("editor")
        self.assertEqual(len(self.host.status()), 2)
        self.host.close_all()
        time.sleep(0.2)
        self.assertEqual(self.host.status(), [])

    def test_open_reports_the_shell_and_falls_back_for_a_missing_cwd(self):
        host = PtyHost(
            self.hub, allowed={"shell"},
            resolver=lambda name: shell_surface("/definitely/not/here"),
        )
        opened = host.open("shell", cols=80, rows=24)
        try:
            self.assertTrue(opened["shell"])
            self.assertEqual(opened["cwd"], str(Path.home()))
        finally:
            host.close_all()

    def test_first_input_survives_a_startup_banner(self):
        # A child that prints a banner, then reads one line and echoes it.
        cmd = ("/bin/sh", "-c",
               "printf 'banner\\n'; IFS= read -r line; printf 'got:%s\\n' \"$line\"")
        host = PtyHost(
            self.hub, allowed={"editor"},
            resolver=lambda name: surface("editor", cmd=cmd),
        )
        opened = host.open("editor")
        try:
            self.assertIn("banner", self.drain("banner"))
            host.input(opened["id"], "hello world\n")
            self.assertIn("got:hello world", self.drain("got:hello world"))
        finally:
            host.close_all()

    def wait_exit(self, session_id: str, limit: float = 6.0) -> dict:
        deadline = time.time() + limit
        while time.time() < deadline:
            try:
                event = self.queue.get(timeout=0.2)
            except queue.Empty:
                continue
            if event.get("type") == "pty_exit" and event.get("id") == session_id:
                return event
        self.fail(f"no pty_exit for {session_id}")

    def test_close_ends_a_shell_that_ignores_sigterm(self):
        """An interactive shell ignores SIGTERM; close must still end it.

        close() used to send SIGTERM only, so Restart and lock left the old
        shell (and its jobs) running and no pty_exit ever arrived.
        """
        cmd = ("/bin/sh", "-c",
               "trap '' TERM; printf 'ready\\n'; while :; do sleep 1; done")
        host = PtyHost(self.hub, allowed={"editor"},
                       resolver=lambda name: surface("editor", cmd=cmd))
        opened = host.open("editor")
        pid = host.status()[0]["pid"]
        self.assertIn("ready", self.drain("ready"))
        started = time.time()
        host.close(opened["id"])
        self.wait_exit(opened["id"])
        self.assertLess(time.time() - started, 5.0)
        with self.assertRaises(ProcessLookupError):
            os.kill(pid, 0)
        with self.assertRaises(KeyError):
            host.input(opened["id"], "x")

    def test_input_into_a_program_that_never_reads_cannot_hang(self):
        """A large paste into a busy terminal returns instead of blocking."""
        cmd = ("/bin/sh", "-c", "stty raw -echo; printf 'ready\\n'; sleep 30")
        host = PtyHost(self.hub, allowed={"editor"},
                       resolver=lambda name: surface("editor", cmd=cmd))
        opened = host.open("editor")
        try:
            self.assertIn("ready", self.drain("ready"))
            host._sessions[opened["id"]]._needs_startup_guard = False
            started = time.time()
            for _ in range(8):  # 128 KiB, far beyond the tty input queue
                try:
                    host.input(opened["id"], "x" * (16 * 1024))
                except ValueError:
                    break
            self.assertLess(time.time() - started, 6.0)
        finally:
            host.close_all()


class ShellSurfaceTest(unittest.TestCase):
    def test_stale_shell_falls_through_to_a_real_shell(self):
        with patch.dict(os.environ, {"SHELL": "/definitely/not/installed"}, clear=False):
            surface = shell_surface(Path.home())
        self.assertTrue(surface.ready)
        self.assertNotEqual(surface.cmd[0], "/definitely/not/installed")
        self.assertTrue(Path(surface.cmd[0]).is_file())

    def test_shell_agrees_with_pty_availability(self):
        surface = shell_surface(Path.home())
        self.assertEqual(surface.id, "shell")
        self.assertTrue(surface.label)


if __name__ == "__main__":
    unittest.main()
