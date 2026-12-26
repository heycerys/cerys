"""running.json: what the phone's Overview may know about what an add-on runs (ADR-0035)."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.cockpit import running


class Runs:
    def __init__(self, row=None):
        self.row = row

    def running(self):
        return self.row() if callable(self.row) else self.row


class RunningTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        env = patch.dict(os.environ, {"XDG_RUNTIME_DIR": tmp.name})
        env.start()
        self.addCleanup(env.stop)
        self.host = types.SimpleNamespace(addons={"one": Runs(), "two": Runs()})
        self.file = running.RunningFile(self.host)

    def rows(self):
        self.file.write()
        data = json.loads(running.path().read_text())
        self.assertAlmostEqual(data["at"], time.time(), delta=5)
        return data["running"]

    def test_nothing_runs(self):
        self.assertEqual(self.rows(), [])
        self.assertEqual(stat.S_IMODE(running.path().stat().st_mode), 0o600)

    def test_what_runs_and_since_when(self):
        self.host.addons["one"].row = {"state": "running", "progress": 40, "started_at": "2026-12-21T10:00:00Z"}
        self.host.addons["two"].row = {"state": "running"}
        one, two = self.rows()
        self.assertEqual(one, {"kind": "one", "state": "running", "progress": 40, "started_at": "2026-12-21T10:00:00Z"})
        self.assertEqual((two["kind"], two["state"]), ("two", "running"))
        self.assertEqual(self.rows()[1]["started_at"], two["started_at"], "its start time stays")
        self.host.addons["two"].row = None
        self.assertEqual(len(self.rows()), 1)

    def test_one_that_fails_does_not_hide_the_other(self):
        self.host.addons["one"].row = lambda: 1 / 0
        self.host.addons["two"].row = {"state": "running"}
        self.assertEqual([(r["kind"], r["state"]) for r in self.rows()], [("one", "unknown"), ("two", "running")])

    def test_a_demo_cockpit_writes_nothing(self):
        from apps.cockpit import gateway
        _gate, host, _adapter = gateway.build_host(demo=True)
        self.addCleanup(host.close)
        self.assertIsNone(host.running)
        self.assertFalse(running.path().exists())

    def test_it_is_gone_when_the_cockpit_closes(self):
        self.file.start()
        deadline = time.time() + 5
        while not running.path().exists() and time.time() < deadline:
            time.sleep(0.01)
        self.assertTrue(running.path().exists())
        self.file.close()
        self.assertEqual([p.name for p in Path(running.path().parent).iterdir()], [])


if __name__ == "__main__":
    unittest.main()
