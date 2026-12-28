"""Hermetic tests for the cockpit stdio transport."""

from __future__ import annotations

import base64
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
PASSWORD = "stdio-test-password"      # check_private: ok


class StdioTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        root = Path(self._tmp.name)
        state = root / "state"
        runtime = root / "run"
        editor = root / "editor"
        runtime.mkdir(parents=True)
        editor.mkdir()
        (editor / "note.md").write_text("# note\n", encoding="utf-8")
        os.chmod(runtime, 0o700)

        sys.path.insert(0, str(ROOT))
        from shared.auth.entry_gate import EntryGate

        EntryGate(state / "cerys-desktop" / "auth",
                  runtime / "cerys-desktop" / "auth").enrol("owner", PASSWORD)

        env = dict(os.environ)
        env.update({
            "XDG_STATE_HOME": str(state),
            "XDG_RUNTIME_DIR": str(runtime),
            "CERYS_APP_EDITOR_ROOT": str(editor),
            "CERYS_APP_WORKDIR": str(editor),
            "PYTHONDONTWRITEBYTECODE": "1",
            # A plain POSIX shell keeps the terminal round-trip deterministic.
            "SHELL": shutil.which("sh") or "/bin/sh",
        })
        self.runtime = runtime
        self.inbox = []
        self.lines = queue.Queue()
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "apps" / "cockpit" / "stdio.py"), "--demo"],
            cwd=str(ROOT),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
        )
        threading.Thread(target=self._read_loop, daemon=True).start()

    def _read_loop(self):
        try:
            for line in self.proc.stdout:
                self.lines.put(line)
        except Exception:
            pass

    def tearDown(self):
        try:
            self.proc.terminate()
            self.proc.wait(timeout=5)
        except Exception:
            self.proc.kill()
        for stream in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                stream.close()
            except Exception:
                pass
        self._tmp.cleanup()

    # -- helpers --------------------------------------------------------
    def send(self, payload):
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()

    def read_message(self, timeout=8.0):
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                line = self.lines.get(timeout=max(0.05, deadline - time.time()))
            except queue.Empty:
                break
            line = line.strip()
            if not line:
                continue
            try:
                return json.loads(line)
            except json.JSONDecodeError:
                continue
        stderr = self.proc.stderr.read() if self.proc.poll() is not None else ""
        self.fail(f"no message within {timeout}s; stderr={stderr!r}")

    def wait_result(self, req_id, timeout=8.0):
        deadline = time.time() + timeout
        for message in list(self.inbox):
            if message.get("id") == req_id and message.get("type") in ("result", "error"):
                self.inbox.remove(message)
                return message
        while time.time() < deadline:
            message = self.read_message(max(0.1, deadline - time.time()))
            if message.get("id") == req_id and message.get("type") in ("result", "error"):
                return message
            self.inbox.append(message)
        self.fail(f"no result for {req_id}")

    def wait_event(self, kind, timeout=8.0):
        deadline = time.time() + timeout
        for message in list(self.inbox):
            if message.get("type") == "event" and message.get("event", {}).get("type") == kind:
                self.inbox.remove(message)
                return message["event"]
        while time.time() < deadline:
            message = self.read_message(max(0.1, deadline - time.time()))
            if message.get("type") == "event" and message.get("event", {}).get("type") == kind:
                return message["event"]
            self.inbox.append(message)
        self.fail(f"no {kind} event")

    def login(self):
        self.send({"id": "login", "type": "login", "password": PASSWORD})
        message = self.wait_result("login")
        self.assertTrue(message["ok"], message)

    # -- tests ----------------------------------------------------------
    def test_status_login_and_lock(self):
        self.send({"id": "s1", "type": "status"})
        status = self.wait_result("s1")
        self.assertFalse(status["result"]["unlocked"])

        self.login()

        self.send({"id": "s2", "type": "status"})
        status = self.wait_result("s2")
        self.assertTrue(status["result"]["unlocked"])
        self.assertEqual(status["result"]["username"], "owner")

        self.send({"id": "l1", "type": "lock"})
        locked = self.wait_result("l1")
        self.assertTrue(locked["ok"])

        self.send({"id": "s3", "type": "status"})
        status = self.wait_result("s3")
        self.assertFalse(status["result"]["unlocked"])

    def test_input(self):
        self.login()
        self.send({"id": "i1", "type": "input", "text": "hello"})
        accepted = self.wait_result("i1")
        self.assertTrue(accepted["result"]["accepted"])
        done = self.wait_event("done")
        self.assertEqual(done["type"], "done")

        self.send({"id": "snap", "type": "snapshot"})
        snapshot = self.wait_result("snap")
        self.assertEqual(snapshot["result"]["mode"], "chat")
        self.assertEqual(snapshot["result"]["workdir"], str(Path(self._tmp.name) / "editor"))

        self.send({"cid": "hb", "type": "heartbeat"})
        heartbeat = self.wait_result("hb")
        self.assertTrue(heartbeat["ok"], heartbeat)
        self.assertTrue(heartbeat["result"]["unlocked"])

    def test_editor_roundtrip(self):
        self.login()
        self.send({"id": "t1", "type": "editor_tree", "path": ""})
        tree = self.wait_result("t1")
        self.assertTrue(tree["ok"], tree)
        self.assertIn("note.md", {row["name"] for row in tree["result"]["entries"]})

        self.send({"id": "r1", "type": "editor_read", "path": "note.md"})
        read = self.wait_result("r1")
        self.assertEqual(read["result"]["text"], "# note\n")

        self.send({"id": "w1", "type": "editor_write", "path": "note.md",
                   "text": "# changed\n"})
        wrote = self.wait_result("w1")
        self.assertTrue(wrote["ok"], wrote)

        self.send({"id": "bad", "type": "editor_read", "path": "../secret"})
        refused = self.wait_result("bad")
        self.assertFalse(refused["ok"])

    def test_upload_and_discard(self):
        import base64
        self.login()
        self.send({
            "id": "u1", "type": "upload", "name": "log.txt",
            "mime": "text/plain",
            "data": base64.b64encode(b"stdio log\n").decode("ascii"),
            "batch": "stdio-batch",
        })
        message = self.wait_result("u1")
        self.assertTrue(message["ok"], message)
        path = Path(message["result"]["path"])
        self.assertTrue(path.is_file())
        self.assertEqual(path.read_text(encoding="utf-8"), "stdio log\n")
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.send({"id": "u2", "type": "discard_upload", "path": str(path)})
        discarded = self.wait_result("u2")
        self.assertTrue(discarded["result"]["discarded"])
        self.assertFalse(path.exists())

    def test_wrong_password_is_generic(self):
        self.send({"id": "bad", "type": "login", "password": "wrong password"})
        message = self.wait_result("bad")
        self.assertFalse(message["ok"])
        self.assertNotIn(PASSWORD, message["error"])
        self.assertNotIn("wrong password", message["error"])

    def test_locked_command_is_refused(self):
        self.send({"id": "x", "type": "planner_overview"})
        message = self.wait_result("x")
        self.assertFalse(message["ok"])
        self.assertEqual(message["error"], "locked")

    def test_unknown_command_is_refused(self):
        self.login()
        self.send({"id": "u", "type": "open_a_shell"})
        message = self.wait_result("u")
        self.assertFalse(message["ok"])
        self.assertIn("unknown command", message["error"])

    # -- desktop transport regressions ----------------------------------
    def pty_text(self, wanted, timeout=8.0):
        """Collect pty_output (kept in the inbox order) until ``wanted``."""
        deadline = time.time() + timeout
        text = ""
        while time.time() < deadline:
            try:
                event = self.wait_event("pty_output", max(0.2, deadline - time.time()))
            except AssertionError:
                break
            text += base64.b64decode(event["data"]).decode("utf-8", "replace")
            if wanted in text:
                return text
        self.fail(f"never saw {wanted!r} in the terminal; got {text!r}")

    def test_command_id_survives_the_correlation_id(self):
        """The desktop client correlates on ``cid``; ``id`` is the PTY session.

        The client used to overwrite ``id`` with its correlation UUID, so every
        keystroke after a successful open failed with "not found or expired".
        """
        self.login()
        self.send({"cid": "c-open", "type": "pty_open", "surface": "shell",
                   "cols": 90, "rows": 20})
        opened = self.wait_result("c-open")
        self.assertTrue(opened["ok"], opened)
        self.assertEqual(opened["cid"], "c-open")
        session = opened["result"]["id"]
        self.assertNotEqual(session, "c-open")

        self.send({"cid": "c-resize", "type": "pty_resize", "id": session,
                   "cols": 100, "rows": 30})
        resized = self.wait_result("c-resize")
        self.assertTrue(resized["ok"], resized)
        self.assertEqual(resized["result"], {"cols": 100, "rows": 30})

        self.send({"cid": "c-in", "type": "pty_input", "id": session,
                   "data": "printf 'MARK%s\\n' 42\n"})
        typed = self.wait_result("c-in")
        self.assertTrue(typed["ok"], typed)
        self.assertIn("MARK42", self.pty_text("MARK42"))

        self.send({"cid": "c-close", "type": "pty_close", "id": session})
        self.assertTrue(self.wait_result("c-close")["ok"])
        self.assertIn("code", self.wait_event("pty_exit"))

    def test_events_stream_again_after_lock_and_login(self):
        """The event pump used to stop at the first ``locked`` event."""
        self.login()
        self.send({"cid": "lk", "type": "lock"})
        self.assertTrue(self.wait_result("lk")["ok"])
        self.wait_event("locked")
        self.login()
        self.send({"cid": "in", "type": "input", "text": "after the lock"})
        self.assertTrue(self.wait_result("in")["ok"])
        done = self.wait_event("done")
        self.assertEqual(done["type"], "done")

    def test_a_lapsed_session_closes_the_terminal(self):
        """A gate session that ends behind the cockpit's back locks it fully."""
        self.login()
        self.send({"cid": "o", "type": "pty_open", "surface": "shell"})
        self.assertTrue(self.wait_result("o")["ok"])
        # The idle/absolute timeout (or `cerys-desktop lock`) removes the session file.
        from shared.auth.entry_gate import EntryGate
        EntryGate(Path(self._tmp.name) / "state" / "cerys-desktop" / "auth",
                  self.runtime / "cerys-desktop" / "auth").lock()
        self.send({"cid": "x", "type": "planner_overview"})
        refused = self.wait_result("x")
        self.assertEqual(refused["error"], "locked")
        self.wait_event("locked")
        self.assertIn("code", self.wait_event("pty_exit"))


class ProtocolStdoutTest(unittest.TestCase):
    """Stray stdout (Cerys's rail, print, children) must not touch the protocol."""

    def test_stray_writes_reach_neither_the_protocol_nor_the_log(self):
        script = (
            "import os, sys, json\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from stdio import Writer, claim_protocol_stdout\n"
            "w = Writer(claim_protocol_stdout())\n"
            "for i in range(50):\n"
            "    sys.stdout.write('rail prose ' + str(i))\n"   # no newline, like the rail
            "    sys.stdout.flush()\n"
            "    w.send({'type': 'event', 'event': {'type': 'assistant_delta', 'text': str(i)}})\n"
            "print('stray print')\n"
            "os.system('echo child-process')\n"
            "sys.stderr.write('real diagnostic')\n"
            "w.send({'type': 'event', 'event': {'type': 'done'}})\n"
        )
        proc = subprocess.run(
            [sys.executable, "-I", "-c", script, str(ROOT / "apps" / "cockpit")],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        lines = proc.stdout.splitlines()
        events = [json.loads(line)["event"] for line in lines]   # every line parses
        deltas = "".join(e["text"] for e in events if e["type"] == "assistant_delta")
        self.assertEqual(deltas, "".join(str(i) for i in range(50)))
        self.assertEqual(events[-1]["type"], "done")
        self.assertEqual(proc.stderr, "real diagnostic")   # stderr is cockpit.log: no chat text in it


if __name__ == "__main__":
    unittest.main()
