"""An auto-lock keeps long runs going; locking on purpose stops them (P97, the owner's choice of 2026-12-21)."""

from __future__ import annotations

import http.client
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.cockpit.gateway import COOKIE, EventHub, FakeSession, SessionHost, build_server  # noqa: E402
from apps.cockpit.tests.test_stdio import StdioTest  # noqa: E402
from shared import state_crypto  # noqa: E402
from shared.auth.entry_gate import EntryGate  # noqa: E402
from apps.cockpit.tests.cheap_passwords import setUpModule, tearDownModule  # noqa: E402,F401

PASSWORD = "auto lock test password"


class Run:
    """A long run of any kind: it only remembers whether it was stopped."""

    def __init__(self):
        self.stopped = 0

    def close(self):
        self.stopped += 1

    stop = close                       # what an owner's lock calls on an add-on


class AutoLockTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = Path(tmp.name)
        (home / "run").mkdir(mode=0o700)
        env = patch.dict(os.environ, {"XDG_STATE_HOME": str(home / "state"), "XDG_RUNTIME_DIR": str(home / "run"),
                                      "CERYS_APP_EDITOR_ROOT": str(home)})
        env.start()
        self.addCleanup(env.stop)
        self.now = [time.time()]
        self.gate = EntryGate(clock=lambda: self.now[0])
        self.gate.enrol("owner", PASSWORD)
        state_crypto.init_state_key(PASSWORD)

    def host(self):
        host = SessionHost(FakeSession(), EventHub(), self.gate)
        self.arrange(host)
        self.gate.verify(PASSWORD)
        host.open_state(PASSWORD)
        return host

    def arrange(self, host):
        self.runs = {name: Run() for name in ("thinktank", "one add-on", "another")}
        host.thinktank = self.runs["thinktank"]
        host.addons = {name: run for name, run in self.runs.items() if name != "thinktank"}
        self.voice = Run()
        host.brain = self.voice
        self.terminals = Run()
        host.pty.close_all = self.terminals.close

    def stopped(self):
        return {name for name, run in self.runs.items() if run.stopped}

    def assert_locked(self):
        self.assertIsNone(self.gate.check_session(touch=False))
        self.assertIsNone(state_crypto.load_runtime_key(), "the data is locked either way")
        self.assertTrue(self.voice.stopped and self.terminals.stopped, "microphone and terminals close either way")

    def test_auto_and_on_purpose(self):
        host = self.host()
        host.lock(auto=True)
        self.assertEqual(self.stopped(), set())
        self.assert_locked()
        host = self.host()
        host.lock()
        self.assertEqual(self.stopped(), {"thinktank", "one add-on", "another"})
        self.assert_locked()

    def test_a_session_that_ran_out_is_an_auto_lock_and_one_ended_early_is_not(self):
        host = self.host()
        host.note_session(self.gate.check_session())
        self.gate.lock()                                   # `cerys-app lock` in a terminal
        host.lapse()
        self.assertEqual(len(self.stopped()), 3)
        host = self.host()
        host.note_session(self.gate.check_session())
        until = host._session_until
        with patch("apps.cockpit.gateway.time.time", return_value=until + 5):
            host.lapse()
        self.assertEqual(self.stopped(), set())

    def test_over_http(self):
        server, _ = build_server(gate=self.gate, session=FakeSession(), quiet=True, demo=True)
        self.arrange(server.host)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        port = server.server_address[1]

        def post(path, body, cookie=""):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json", "Cookie": cookie,
                                                          "Origin": f"http://127.0.0.1:{port}"})
            r = conn.getresponse()
            r.read()
            conn.close()
            return r
        for body, count in (({"auto": True}, 0), ({"auto": "yes"}, 3), ({}, 3)):
            for run in self.runs.values():
                run.stopped = 0
            cookie = post("/api/login", {"password": PASSWORD}).getheader("Set-Cookie").split(";")[0]
            self.assertTrue(cookie.startswith(COOKIE))
            self.assertEqual(post("/api/lock", body, cookie).status, 200)
            self.assertEqual(len(self.stopped()), count, body)


class StdioAutoLockTest(StdioTest):
    """The desktop app: a run goes on, and nothing about it reaches the locked window."""

    def test_a_run_survives_and_stays_silent_until_the_login(self):
        self.login()
        self.send({"cid": "go", "type": "thinktank_start", "industry": "demo farming"})
        self.assertTrue(self.wait_result("go")["ok"])
        self.wait_event("thinktank_event")
        self.send({"cid": "lk", "type": "lock", "auto": True})
        self.assertTrue(self.wait_result("lk")["ok"])
        self.wait_event("locked")
        self.inbox.clear()                                 # what came before the lock
        with self.assertRaises(Exception):
            self.wait_event("thinktank_event", timeout=2)
        self.login()
        self.send({"cid": "ov", "type": "thinktank_overview"})
        live = self.wait_result("ov")["result"]["live"]
        self.assertNotEqual(live["status"], "partial", "it was not stopped")


del StdioTest                                              # its own tests run in test_stdio


if __name__ == "__main__":
    unittest.main()
