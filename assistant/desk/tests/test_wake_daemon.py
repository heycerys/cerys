"""Tests for wake_daemon.py — the doorbell. Pure-logic only: terminal
detection and the repl_running pgrep filter (the mic loop is live hardware)."""

import unittest
from unittest import mock

import wake_daemon


class TerminalPick(unittest.TestCase):
    def test_kitty_preferred(self):
        with mock.patch.object(wake_daemon.shutil, "which", lambda n: n == "kitty"):
            self.assertEqual(wake_daemon.terminal_launch_cmd(), ["kitty"])

    def test_alacritty_fallback(self):
        with mock.patch.object(wake_daemon.shutil, "which", lambda n: n == "alacritty"):
            self.assertEqual(wake_daemon.terminal_launch_cmd(), ["alacritty", "-e"])

    def test_no_terminal(self):
        with mock.patch.object(wake_daemon.shutil, "which", lambda n: None):
            self.assertIsNone(wake_daemon.terminal_launch_cmd())


class ReplRunning(unittest.TestCase):
    def _run(self, stdout=""):
        ret = mock.Mock()
        ret.stdout = stdout
        with mock.patch.object(wake_daemon.subprocess, "run", return_value=ret):
            return wake_daemon.repl_running()

    def test_interactive_repl_counts(self):
        self.assertTrue(self._run("1234 /usr/bin/python /home/x/cerys.py\n"))

    def test_headless_task_does_not_count(self):
        self.assertFalse(self._run("1234 python cerys.py --task fix the bug\n"))

    def test_empty_means_not_running(self):
        self.assertFalse(self._run(""))

    def test_voice_session_is_not_a_repl(self):
        self.assertFalse(self._run("1234 python /home/x/cerys_voice.py\n"))
        self.assertTrue(self._run("1234 python /home/x/cerys_voice.py\n5678 python /home/x/cerys.py\n"))


class WakeVoice(unittest.TestCase):
    def test_voice_stop_phrases(self):
        import cerys_voice
        for text in ("stop", "Cerys stop listening", "go to sleep", "we're done", "goodbye", "bye Cerys", "cancel"):
            self.assertTrue(cerys_voice.is_stop(text), text)
        for text in ("open firefox", "stop the music later", "hello"):
            self.assertFalse(cerys_voice.is_stop(text), text)

    def test_voice_session_running(self):
        ret = mock.Mock(stdout="123 python cerys_voice.py\n")
        with mock.patch.object(wake_daemon.subprocess, "run", return_value=ret):
            self.assertTrue(wake_daemon.voice_session_running())
        ret.stdout = ""
        with mock.patch.object(wake_daemon.subprocess, "run", return_value=ret):
            self.assertFalse(wake_daemon.voice_session_running())

    def test_default_launch_is_voice(self):
        old = wake_daemon.os.environ.pop("CERYS_WAKE_LAUNCH", None)
        try:
            self.assertEqual(wake_daemon.launch_mode(), "voice")
            wake_daemon.os.environ["CERYS_WAKE_LAUNCH"] = "repl"
            self.assertEqual(wake_daemon.launch_mode(), "repl")
        finally:
            wake_daemon.os.environ.pop("CERYS_WAKE_LAUNCH", None)
            if old is not None:
                wake_daemon.os.environ["CERYS_WAKE_LAUNCH"] = old

    def test_launch_voice_spawns_headless_session(self):
        with mock.patch.object(wake_daemon.subprocess, "Popen") as popen:
            self.assertTrue(wake_daemon.launch_voice("open firefox"))
        argv = popen.call_args[0][0]
        self.assertEqual(argv[0], wake_daemon.sys.executable)
        self.assertTrue(str(argv[1]).endswith("cerys_voice.py"))
        self.assertEqual(popen.call_args[1]["env"]["CERYS_WAKE_COMMAND"], "open firefox")


class StandDown(unittest.TestCase):
    """The doorbell must hand the mic over within ~a poll when a REPL starts —
    holding it a whole cycle left F9 and the REPL's own wake mode deaf."""

    def test_yields_when_repl_appears(self):
        import threading, time
        calls = {"n": 0}

        def check():
            calls["n"] += 1
            return calls["n"] >= 2
        t0 = time.monotonic()
        hit = wake_daemon.wait_or_yield(threading.Event(), 30, poll_s=0.02, repl_check=check)
        self.assertFalse(hit)
        self.assertLess(time.monotonic() - t0, 1.0)

    def test_wake_word_wins(self):
        import threading
        ev = threading.Event()
        ev.set()
        self.assertTrue(wake_daemon.wait_or_yield(ev, 30, poll_s=0.02, repl_check=lambda: False))

    def test_cycle_ends_quietly(self):
        import threading
        self.assertFalse(wake_daemon.wait_or_yield(threading.Event(), 0.05, poll_s=0.01,
                                                   repl_check=lambda: False))


if __name__ == "__main__":
    unittest.main()
