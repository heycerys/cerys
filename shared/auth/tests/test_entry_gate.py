"""Tests for the local entry gate (ADR-0017). Hermetic, no network."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from shared.auth.entry_gate import (
    AuthError,
    EntryGate,
    MAX_BACKOFF,
    MIN_PASSWORD,
    SESSION_IDLE,
    SESSION_TTL,
)


class Clock:
    def __init__(self, now: float = 1_700_000_000.0):
        self.now = now

    def __call__(self) -> float:
        return self.now

    def tick(self, seconds: float) -> None:
        self.now += seconds


class GateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "state"
        self.runtime = Path(self._tmp.name) / "run"
        self.clock = Clock()
        self.gate = EntryGate(self.root, self.runtime, clock=self.clock)

    def tearDown(self):
        self._tmp.cleanup()

    def enrol(self, password="correct horse battery"):
        self.gate.enrol("owner", password)
        return password

    # -- credential lifecycle -------------------------------------------
    def test_enrol_verify_and_lock(self):
        password = self.enrol()
        self.assertTrue(self.gate.has_credential())
        self.assertFalse(self.root.joinpath("credentials.json").read_text().find(password) >= 0)

        session = self.gate.verify(password)
        self.assertEqual(session.username, "owner")
        self.assertEqual(len(session.token), 64)
        self.assertTrue(self.gate.check_session() is not None)

        self.assertTrue(self.gate.lock())
        self.assertIsNone(self.gate.check_session())
        self.assertFalse(self.gate.lock())

    def test_wrong_password_is_generic_and_backs_off(self):
        password = self.enrol()
        with self.assertRaises(AuthError) as first:
            self.gate.verify(password + "x")
        self.assertEqual(str(first.exception), "login failed")
        self.assertGreaterEqual(first.exception.retry_after, 1)
        self.assertNotIn(password, str(first.exception))

        # Locked out: even the right password is refused until the clock moves.
        with self.assertRaises(AuthError) as locked:
            self.gate.verify(password)
        self.assertGreater(locked.exception.retry_after, 0)

        self.clock.tick(first.exception.retry_after + 0.1)
        self.assertIsNotNone(self.gate.verify(password))

    def test_backoff_grows_and_is_capped(self):
        password = self.enrol()
        waits = []
        for _ in range(8):
            try:
                self.gate.verify("nope-nope-nope")
            except AuthError as exc:
                waits.append(exc.retry_after)
            self.clock.tick(MAX_BACKOFF + 1)
        self.assertEqual(waits[:5], [1, 2, 4, 8, 16])
        self.assertTrue(all(w <= MAX_BACKOFF for w in waits))
        self.clock.tick(MAX_BACKOFF + 1)
        self.assertIsNotNone(self.gate.verify(password))
        self.assertEqual(self.gate.retry_after(), 0)

    def test_password_policy(self):
        with self.assertRaises(AuthError):
            self.gate.enrol("owner", "short")
        self.enrol()
        with self.assertRaises(AuthError):
            self.gate.enrol("someone-else", "another password")
        with self.assertRaises(AuthError):
            self.gate.change_password("wrong password", "a new password")

    def test_change_password(self):
        old = self.enrol()
        with self.assertRaises(AuthError):
            self.gate.change_password("wrong password", "a brand new password")
        self.clock.tick(MAX_BACKOFF + 1)
        self.gate.change_password(old, "a brand new password")
        with self.assertRaises(AuthError):
            self.gate.verify(old)
        self.clock.tick(MAX_BACKOFF + 1)
        self.assertIsNotNone(self.gate.verify("a brand new password"))

    def test_reset_requires_confirmation(self):
        self.enrol()
        with self.assertRaises(AuthError):
            self.gate.reset()
        self.gate.reset(confirm=True)
        self.assertFalse(self.gate.has_credential())
        self.assertIsNone(self.gate.check_session())

    # -- session lifetime -----------------------------------------------
    def test_session_idle_and_absolute_expiry(self):
        password = self.enrol()
        self.gate.verify(password)

        self.clock.tick(SESSION_IDLE + 1)
        self.assertIsNone(self.gate.check_session())

        self.gate.verify(password)
        self.clock.tick(SESSION_TTL + 1)
        self.assertIsNone(self.gate.check_session())

    def test_session_touch_keeps_idle_alive(self):
        password = self.enrol()
        self.gate.verify(password)
        for _ in range(4):
            self.clock.tick(SESSION_IDLE - 10)
            self.assertIsNotNone(self.gate.check_session())
        # Absolute lifetime still wins.
        self.clock.tick(SESSION_TTL)
        self.assertIsNone(self.gate.check_session())

    # -- file hygiene ---------------------------------------------------
    def test_owner_only_files_and_directory(self):
        password = self.enrol()
        self.gate.verify(password)
        assert (stat.S_IMODE(self.root.stat().st_mode) == 0o700)
        for path in (self.root / "credentials.json",
                     self.runtime / "session.json"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(path.stat().st_uid, os.getuid())
            self.assertNotIn(password, path.read_text())

    def test_refuses_group_readable_credentials(self):
        password = self.enrol()
        self.gate.verify(password)
        os.chmod(self.root / "credentials.json", 0o644)
        with self.assertRaises(AuthError):
            self.gate.verify(password)

    def test_session_file_with_wrong_owner_is_not_trusted(self):
        password = self.enrol()
        self.gate.verify(password)
        data = json.loads((self.runtime / "session.json").read_text())
        data["uid"] = os.getuid() + 1
        (self.runtime / "session.json").write_text(json.dumps(data))
        os.chmod(self.runtime / "session.json", 0o600)
        self.assertIsNone(self.gate.check_session())

    def test_malformed_session_uid_is_not_trusted(self):
        password = self.enrol()
        self.gate.verify(password)
        data = json.loads((self.runtime / "session.json").read_text())
        data["uid"] = None
        (self.runtime / "session.json").write_text(json.dumps(data))
        os.chmod(self.runtime / "session.json", 0o600)
        self.assertIsNone(self.gate.check_session())

    def test_corrupt_credential_is_refused_and_resettable(self):
        self.enrol()
        (self.root / "credentials.json").write_text("{not json")
        os.chmod(self.root / "credentials.json", 0o600)
        with self.assertRaises(AuthError):
            self.gate.has_credential()
        self.gate.reset(confirm=True)
        self.assertFalse(self.gate.has_credential())


if __name__ == "__main__":
    unittest.main()
