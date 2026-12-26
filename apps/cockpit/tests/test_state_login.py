"""Encrypted state through a lock and a normal login, on both transports (ADR-0030)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import http.client
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.cockpit.gateway import COOKIE, FakeSession, SessionHost, EventHub, build_server  # noqa: E402
from shared import egress, state_crypto  # noqa: E402
from shared.auth.entry_gate import AuthError, EntryGate  # noqa: E402
from shared.peers import PeerLockedError, PeerMailbox  # noqa: E402
from shared.planner import PlannerStore  # noqa: E402
from apps.cockpit.tests.cheap_passwords import setUpModule, tearDownModule  # noqa: E402,F401

LOGIN = "login password one"
OTHER = "another data password"


class StateCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "run").mkdir(mode=0o700)
        env = patch.dict(os.environ, {"XDG_STATE_HOME": str(self.home / "state"),
                                      "XDG_RUNTIME_DIR": str(self.home / "run"),
                                      "CERYS_APP_EDITOR_ROOT": str(self.home), "PYTHONDONTWRITEBYTECODE": "1"})
        env.start()
        self.addCleanup(env.stop)
        for name in ("CERYS_APP_STATE_KEY_FILE", "CERYS_APP_STATE_RUNTIME_KEY", "CERYS_APP_PEER_DIR", "CERYS_APP_EGRESS_DIR",
                     "CERYS_APP_PLANNER_DIR", "CERYS_APP_WORKDIR"):
            os.environ.pop(name, None)
        EntryGate().enrol("owner", LOGIN)

    def leaked(self, *secrets):
        """Files under the temporary home that hold one of the passwords."""
        return [str(path) for path in self.home.rglob("*") if path.is_file()
                and any(secret.encode() in path.read_bytes() for secret in secrets)]


class HostTest(StateCase):
    def setUp(self):
        super().setUp()
        self.gate = EntryGate()
        self.host = SessionHost(FakeSession(), EventHub(), self.gate)
        self.addCleanup(self.host.close)

    def test_without_a_key_nothing_changes(self):
        self.gate.verify(LOGIN)
        self.assertEqual(self.host.open_state(LOGIN), "none")
        self.assertEqual(self.host.unlock_state("anything at all"), {"state": "none"})
        self.assertFalse(state_crypto.runtime_key_path().exists())

    def test_one_password_opens_both(self):
        state_crypto.init_state_key(LOGIN)
        self.gate.verify(LOGIN)
        self.assertEqual(self.host.open_state(LOGIN), "unlocked")
        self.host.lock()
        self.assertEqual(self.host.state_status(), {"state": "locked"})

    def test_two_passwords_ask_and_back_off_like_login(self):
        state_crypto.init_state_key(OTHER)
        self.gate.verify(LOGIN)
        self.assertEqual(self.host.open_state(LOGIN), "locked")
        self.assertEqual(self.gate.retry_after(), 0, "a different data password is not a failed login")
        for bad in ("wrong data password", "short", "\ud800 unpaired surrogate"):
            self.gate._clear_attempts()
            with self.assertRaises(ValueError) as caught:
                self.host.unlock_state(bad)
            self.assertIn("wrong password", str(caught.exception))
            self.assertNotIn(bad, str(caught.exception))
        self.assertGreater(self.gate.retry_after(), 0)
        with self.assertRaises(ValueError) as caught:         # even the right one has to wait now
            self.host.unlock_state(OTHER)
        self.assertIn("too many failed attempts", str(caught.exception))
        with self.assertRaises(AuthError):                    # and login shares the counter
            self.gate.verify(LOGIN)
        self.gate._clear_attempts()
        self.assertEqual(self.host.unlock_state(OTHER), {"state": "unlocked"})
        self.assertEqual(self.leaked(LOGIN, OTHER, "wrong data password"), [])

    def test_a_lock_during_an_unlock_wins(self):
        state_crypto.init_state_key(LOGIN)
        self.gate.verify(LOGIN)
        real = state_crypto.unlock_state_key

        def slow(password):
            self.host.lock()
            return real(password)
        with patch.object(state_crypto, "unlock_state_key", slow):
            self.host.open_state(LOGIN)
        self.assertEqual(self.host.state_status(), {"state": "locked"})

    def test_a_damaged_key_file_never_blocks_login(self):
        path = state_crypto.init_state_key(LOGIN)
        path.write_bytes(b"not a key")
        self.gate.verify(LOGIN)
        self.assertEqual(self.host.open_state(LOGIN), "locked")
        with self.assertRaises(ValueError) as caught:
            self.host.unlock_state(LOGIN)
        self.assertIn("could not be read", str(caught.exception))
        self.assertEqual(self.gate.retry_after(), 0)


class StoresThroughALock:
    """The gate: set up a key, use every store, lock, log in, and use them again."""

    def test_stores_survive_a_lock_and_a_login(self):
        state_crypto.init_state_key(LOGIN)
        self.start()
        self.assertEqual(self.login(LOGIN)["state"], "unlocked")
        note = self.command(type="planner_note_save", title="Sealed title", body="sealed body")["note"]
        PeerMailbox().send("tester", "cerys", "note", "sealed message")
        egress.record(destination="one.example:443", purpose="web.lookup", data_class="private")

        self.lock()
        self.assertFalse(state_crypto.runtime_key_path().exists())
        with self.assertRaises(PeerLockedError):
            PeerMailbox().list("cerys")
        self.assertTrue(PlannerStore().root.is_dir())
        for _ in range(3):
            self.assertFalse(egress.try_record(destination="two.example:443", purpose="web.lookup",
                                               data_class="private"))

        self.assertEqual(self.login(LOGIN)["state"], "unlocked")
        self.assertEqual(self.command(type="planner_note", id=note["id"])["note"]["body"], "sealed body")
        view = self.command(type="planner_overview", today="2026-12-21")
        self.assertTrue(view["encrypted"])
        self.assertEqual([row["preview"] for row in PeerMailbox().list("cerys")], ["sealed message"])
        ledger = self.command(type="egress", days=7)
        self.assertEqual((ledger["count"], ledger["missed"]), (1, 3))
        content = [p for p in (self.home / "state" / "cerys-app" / "planner").rglob("*")
                   if p.is_file() and p.stat().st_size and not p.name.startswith(".")]
        self.assertTrue(content and all(p.suffix == ".enc" for p in content), content)
        self.assertEqual(self.leaked(LOGIN, "sealed body", "sealed message", "two.example"), [])

    def test_a_second_password_is_asked_for(self):
        state_crypto.init_state_key(OTHER)
        self.start()
        self.assertEqual(self.login(LOGIN)["state"], "locked")
        self.assertEqual(self.command(type="state_status"), {"state": "locked"})
        self.assertTrue(self.command(type="planner_notes")["locked"])
        self.assertIn("wrong password", self.command(type="state_unlock", password="wrong data password")["error"])
        EntryGate()._clear_attempts()
        self.assertEqual(self.command(type="state_unlock", password=OTHER), {"state": "unlocked"})
        self.assertFalse(self.command(type="planner_notes").get("locked"))
        self.assertEqual(self.leaked(LOGIN, OTHER, "wrong data password"), [])


class HttpTest(StoresThroughALock, StateCase):
    def start(self):
        self.server, _ = build_server(session=FakeSession(), port=0, quiet=True, ui_dir=self.home)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.host.close)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.cookie = ""

    def post(self, path, body):
        port = self.server.server_address[1]
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request("POST", path, json.dumps(body), {
                "Content-Type": "application/json", "Origin": f"http://127.0.0.1:{port}",
                "Cookie": self.cookie})
            response = conn.getresponse()
            if cookie := response.getheader("Set-Cookie"):
                self.assertTrue(cookie.startswith(COOKIE))
                self.cookie = cookie.split(";")[0]
            return json.loads(response.read())
        finally:
            conn.close()

    def login(self, password):
        return self.post("/api/login", {"password": password})

    def command(self, **data):
        return self.post("/api/command", data)

    def lock(self):
        self.post("/api/lock", {})


class StdioTest(StoresThroughALock, StateCase):
    def start(self):
        self.count = 0
        self.log = open(self.home / "stderr.log", "wb")
        self.proc = subprocess.Popen(
            [sys.executable, str(ROOT / "apps" / "cockpit" / "stdio.py"), "--demo"], cwd=ROOT, text=True,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=self.log)
        guard = threading.Timer(30, self.proc.kill)           # a missing answer ends the read below
        guard.start()

        def stop():
            guard.cancel()
            self.proc.kill()
            self.proc.wait(5)
            self.proc.stdin.close()
            self.proc.stdout.close()
            self.log.close()
        self.addCleanup(stop)

    def command(self, **data):
        self.count += 1
        self.proc.stdin.write(json.dumps({**data, "cid": f"c{self.count}"}) + "\n")
        self.proc.stdin.flush()
        for line in self.proc.stdout:
            message = json.loads(line)
            if message.get("cid") == f"c{self.count}":
                return message["result"] if message["ok"] else {"error": message["error"]}
        self.fail("the stdio gateway stopped")

    def login(self, password):
        return self.command(type="login", password=password)

    def lock(self):
        self.command(type="lock")


if __name__ == "__main__":
    unittest.main()
