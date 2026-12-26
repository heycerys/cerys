"""The idle-lock guardian (ADR-0017/0019), with fake tmux and gate."""

from __future__ import annotations

import unittest
from unittest import mock

from shared.workspace import Guardian


class FakeGate:
    def __init__(self, alive=True, raises=False):
        self.alive = alive
        self.raises = raises
        self.touches = 0

    def check_session(self, touch=False):
        if self.raises:
            raise RuntimeError("bad state")
        if not self.alive:
            return None
        if touch:
            self.touches += 1
        return object()


class FakeWorkspace:
    def __init__(self, activity=None):
        self.activity = activity
        self.detached = 0

    def client_activity(self):
        return self.activity

    def detach_clients(self):
        self.detached += 1


class GuardianTest(unittest.TestCase):
    def test_new_activity_touches_the_gate(self):
        gate, ws = FakeGate(), FakeWorkspace(activity=1_700_000_000)
        guardian = Guardian(ws, gate, interval=10)
        with mock.patch("shared.workspace.guard.time.time",
                        return_value=1_700_000_010):
            last, running = guardian.step(None)
        self.assertTrue(running)
        self.assertEqual(last, 1_700_000_000)
        self.assertEqual(gate.touches, 1)

    def test_unchanged_activity_does_not_touch(self):
        gate, ws = FakeGate(), FakeWorkspace(activity=1_700_000_000)
        guardian = Guardian(ws, gate, interval=10)
        with mock.patch("shared.workspace.guard.time.time",
                        return_value=1_700_001_000):
            guardian.step(1_700_000_000)
        self.assertEqual(gate.touches, 0)

    def test_stale_activity_does_not_touch(self):
        gate, ws = FakeGate(), FakeWorkspace(activity=1_700_000_000)
        guardian = Guardian(ws, gate, interval=10)
        with mock.patch("shared.workspace.guard.time.time",
                        return_value=1_700_000_500):
            guardian.step(None)
        self.assertEqual(gate.touches, 0)

    def test_expired_session_detaches_and_stops(self):
        gate, ws = FakeGate(alive=False), FakeWorkspace()
        locks = []
        guardian = Guardian(ws, gate, interval=10, on_lock=lambda: locks.append(1))
        _, running = guardian.step(None)
        self.assertFalse(running)
        self.assertEqual(ws.detached, 1)
        self.assertEqual(locks, [1])

    def test_malformed_gate_state_fails_closed(self):
        gate, ws = FakeGate(raises=True), FakeWorkspace()
        guardian = Guardian(ws, gate, interval=10)
        with mock.patch("sys.stderr"):
            _, running = guardian.step(None)
        self.assertFalse(running)
        self.assertEqual(ws.detached, 1)


if __name__ == "__main__":
    unittest.main()
