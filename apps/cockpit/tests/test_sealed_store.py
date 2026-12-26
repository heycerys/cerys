"""Tests for explicit sealed SQLite snapshots (ADR-0031 phase 3c)."""

from __future__ import annotations

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

from shared import sealed_store, state_crypto


class SealedStoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.db = self.root / "app.db"
        self.keyfile = self.root / "keys" / "state.key"
        self.runtime = self.root / "run" / "state.key"
        self.keyfile.parent.mkdir(parents=True)
        self.runtime.parent.mkdir(parents=True)
        self.keyfile.write_bytes(b"wrapped")
        self.raw_key = state_crypto.new_key()
        self.runtime.write_bytes(self.raw_key)
        self._env = {
            "CERYS_APP_STATE_KEY_FILE": str(self.keyfile),
            "CERYS_APP_STATE_RUNTIME_KEY": str(self.runtime),
        }
        self._saved = {key: os.environ.get(key) for key in self._env}
        os.environ.update(self._env)

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self._tmp.cleanup()

    def _make_db(self):
        conn = sqlite3.connect(self.db)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("CREATE TABLE secrets(value TEXT)")
            conn.execute("INSERT INTO secrets(value) VALUES (?)",
                         ("very-secret-target",))
            conn.commit()
        finally:
            conn.close()

    def test_seal_unseal_round_trip(self):
        self._make_db()
        before = sealed_store.status(self.db)
        self.assertTrue(before["plaintext"])
        self.assertFalse(before["sealed"])

        result = sealed_store.seal(self.db)
        self.assertTrue(result["plaintext_removed"])
        self.assertFalse(self.db.exists())
        self.assertFalse(Path(str(self.db) + "-wal").exists())
        sealed = Path(str(self.db) + ".enc")
        self.assertTrue(sealed.is_file())
        self.assertNotIn(b"very-secret-target", sealed.read_bytes())
        after = sealed_store.status(self.db)
        self.assertFalse(after["plaintext"])
        self.assertTrue(after["sealed"])

        restored = sealed_store.unseal(self.db)
        self.assertTrue(restored["plaintext"])
        self.assertTrue(restored["sealed_kept"])
        conn = sqlite3.connect(self.db)
        try:
            row = conn.execute("SELECT value FROM secrets").fetchone()
        finally:
            conn.close()
        self.assertEqual(row[0], "very-secret-target")
        self.assertTrue(sealed.is_file())

        # Sealing a second time replaces the recovery snapshot.
        sealed_store.seal(self.db)
        self.assertFalse(self.db.exists())
        self.assertTrue(sealed.is_file())

    def test_locked_state_refuses_seal_and_unseal(self):
        self._make_db()
        sealed_store.seal(self.db)
        self.runtime.unlink()
        with self.assertRaises(sealed_store.SealedStoreError) as caught:
            sealed_store.unseal(self.db)
        self.assertIn("locked", str(caught.exception))
        # Restore a plaintext DB for the seal refusal path.
        self.runtime.write_bytes(self.raw_key)
        sealed_store.unseal(self.db)
        self.runtime.unlink()
        with self.assertRaises(sealed_store.SealedStoreError) as caught:
            sealed_store.seal(self.db)
        self.assertIn("locked", str(caught.exception))

    def test_symlink_is_refused(self):
        outside = self.root / "outside.db"
        outside.write_bytes(b"not a database")
        self.db.symlink_to(outside)
        with self.assertRaises(sealed_store.SealedStoreError):
            sealed_store.seal(self.db)

    def test_in_use_database_is_refused(self):
        self._make_db()
        conn = sqlite3.connect(self.db)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.execute("INSERT INTO secrets(value) VALUES ('locked')")
            with self.assertRaises(sealed_store.SealedStoreError) as caught:
                sealed_store.seal(self.db)
            self.assertIn("in use", str(caught.exception))
        finally:
            conn.rollback()
            conn.close()
        self.assertTrue(self.db.exists())

    def test_tampered_sealed_file_is_refused(self):
        self._make_db()
        sealed_store.seal(self.db)
        sealed = Path(str(self.db) + ".enc")
        data = bytearray(sealed.read_bytes())
        data[-1] ^= 1
        sealed.write_bytes(bytes(data))
        with self.assertRaises(sealed_store.SealedStoreError):
            sealed_store.unseal(self.db)
        self.assertFalse(self.db.exists())

    def test_unseal_refuses_to_overwrite(self):
        self._make_db()
        sealed_store.seal(self.db)
        self.db.write_bytes(b"SQLite format 3\x00live")
        with self.assertRaises(sealed_store.SealedStoreError):
            sealed_store.unseal(self.db)
        self.assertEqual(self.db.read_bytes(), b"SQLite format 3\x00live")

    def test_non_sqlite_file_is_refused(self):
        self.db.write_text("not a database", encoding="utf-8")
        with self.assertRaises(sealed_store.SealedStoreError) as caught:
            sealed_store.seal(self.db)
        self.assertIn("not a SQLite database", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
