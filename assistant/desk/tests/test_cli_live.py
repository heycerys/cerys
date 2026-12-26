"""Live line-REPL tests: input and /btw stay responsive during a running turn."""

import os
import tempfile
import threading
import unittest
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="cerys-cli-live-")
os.environ["CERYS_DESK_CONFIG_DIR"] = str(Path(_TMP) / "cfg")
os.environ["XDG_STATE_HOME"] = str(Path(_TMP) / "state")
os.environ["XDG_RUNTIME_DIR"] = str(Path(_TMP) / "run")

import cerys


class _NoopConsole:
    def print(self, *args, **kwargs):
        return None


class _Prompt:
    def __init__(self, lines):
        self.lines = list(lines)
        self.calls = 0
        self.lock = threading.Lock()

    def prompt(self, _default):
        with self.lock:
            self.calls += 1
            if self.lines:
                return self.lines.pop(0)
        raise EOFError


class _FakeAppSession:
    def __init__(self):
        self.started = threading.Event()
        self.release = threading.Event()
        self.btw_done = threading.Event()
        self.sent = []
        self.btw_questions = []
        self.commands = []
        self.snapshots = 0
        self.cancelled = []
        self.btw_while_running = None
        self.lock = threading.Lock()

    def send(self, text):
        if text == "first":
            self.started.set()
            self.release.wait(5)
        with self.lock:
            self.sent.append(text)

    def command(self, line, _context=None):
        with self.lock:
            self.commands.append(line)
        return False

    def btw(self, question):
        with self.lock:
            self.btw_while_running = self.started.is_set() and not self.sent
            self.btw_questions.append(question)
        self.btw_done.set()
        return "side answer"

    def clear_btw(self):
        return None

    def cancel(self):
        self.cancelled.append("main")

    def cancel_btw(self):
        self.cancelled.append("btw")

    def push_snapshot(self):
        self.snapshots += 1


class LiveReplTest(unittest.TestCase):
    def setUp(self):
        self._console = cerys.console
        self._rail_out = cerys.RAIL.out
        cerys.console = _NoopConsole()

    def tearDown(self):
        cerys.console = self._console
        cerys.RAIL.out = self._rail_out

    def test_input_and_btw_run_while_a_turn_is_busy(self):
        app = _FakeAppSession()

        class Prompt(_Prompt):
            def prompt(inner, default):
                if inner.calls == 1:
                    app.started.wait(3)          # /btw is typed once the first turn is running
                return super().prompt(default)

        prompt = Prompt(["first", "/btw quick question", "second"])
        errors = []

        def runner():
            try:
                cerys.run_cli_repl(prompt, app, "", initial_text=None)
            except BaseException as exc:                 # pragma: no cover - reported below
                errors.append(exc)

        thread = threading.Thread(target=runner, daemon=True)
        thread.start()
        self.assertTrue(app.started.wait(3), "the first turn did not start")
        self.assertTrue(app.btw_done.wait(3), "the live prompt did not accept /btw while busy")
        self.assertIs(app.btw_while_running, True)
        self.assertGreaterEqual(prompt.calls, 2)
        app.release.set()
        thread.join(5)
        self.assertFalse(thread.is_alive(), "piped input did not drain and exit")
        self.assertEqual(errors, [])
        self.assertEqual(app.btw_questions, ["quick question"])
        self.assertEqual(app.sent, ["first", "second"])
        self.assertEqual(app.cancelled, [])
        self.assertGreaterEqual(app.snapshots, 2)

    def _run(self, lines, app):
        """Type ``lines`` at a fast typist's pace; the first turn runs until the last line was read."""
        class Prompt(_Prompt):
            def prompt(inner, default):
                if inner.calls == 1:
                    app.started.wait(3)
                if not inner.lines:
                    app.release.set()
                return super().prompt(default)

        thread = threading.Thread(target=lambda: cerys.run_cli_repl(Prompt(lines), app, ""), daemon=True)
        thread.start()
        thread.join(8)
        self.assertFalse(thread.is_alive())

    def test_queued_messages_can_be_dropped_and_moved_forward(self):
        app = _FakeAppSession()
        self._run(["first", "two", "three", "four", "/queue", "/queue drop 2", "/queue next 4", "/queue drop 2"], app)
        self.assertEqual(app.sent, ["first", "four", "three"])
        self.assertEqual(app.cancelled, [])
        self.assertEqual(app.commands, [])             # /queue never reaches her

    def test_queue_now_stops_the_turn_and_runs_that_message_next(self):
        app = _FakeAppSession()
        self._run(["first", "two", "three", "/queue now 3"], app)
        self.assertEqual(app.cancelled, ["main"])
        self.assertEqual(app.sent, ["first", "three", "two"])

    def test_queue_clear_and_a_bad_number(self):
        app = _FakeAppSession()
        self._run(["first", "two", "/queue now 9", "/queue drop x", "/queue clear"], app)
        self.assertEqual(app.cancelled, [])
        self.assertEqual(app.sent, ["first"])

    def test_quitting_drops_what_was_queued(self):
        app = _FakeAppSession()
        app.cancel = lambda: (app.cancelled.append("main"), app.release.set())
        self._run(["first", "two", "/quit"], app)
        self.assertEqual(app.sent, ["first"])


if __name__ == "__main__":
    unittest.main()
