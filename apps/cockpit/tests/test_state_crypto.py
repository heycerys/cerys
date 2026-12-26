"""Hermetic tests for B3 phase-1 state crypto and key lifecycle (ADR-0030)."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from shared import state_crypto as sc


def _fast_kdf():
    """Keep the test suite quick; production uses 64 MiB/2 passes."""
    return mock.patch.multiple(sc, OPSLIMIT=1, MEMLIMIT=8 * 1024 * 1024)


class CryptoPrimitiveTest(unittest.TestCase):
    def test_derive_key_is_deterministic_and_salted(self):
        salt = b"0" * sc.SALT_BYTES
        with _fast_kdf():
            first = sc.derive_key("correct horse battery", salt)
            second = sc.derive_key("correct horse battery", salt)
            other = sc.derive_key("correct horse battery", b"1" * sc.SALT_BYTES)
        self.assertEqual(first, second)
        self.assertNotEqual(first, other)
        self.assertEqual(len(first), sc.KEY_BYTES)

    def test_short_password_is_refused(self):
        with self.assertRaises(sc.StateCryptoError):
            sc.derive_key("short", b"0" * sc.SALT_BYTES)

    def test_blob_round_trip_and_authentication(self):
        key = sc.new_key()
        sealed = sc.encrypt_blob(key, b"private dossier")
        self.assertTrue(sealed.startswith(sc.MAGIC_FILE))
        self.assertNotIn(b"private dossier", sealed)
        self.assertEqual(sc.decrypt_blob(key, sealed), b"private dossier")
        with self.assertRaises(sc.StateCryptoError):
            sc.decrypt_blob(sc.new_key(), sealed)
        tampered = sealed[:-1] + bytes([sealed[-1] ^ 1])
        with self.assertRaises(sc.StateCryptoError):
            sc.decrypt_blob(key, tampered)

    def test_wrap_and_unwrap(self):
        key = sc.new_key()
        with _fast_kdf():
            wrapped = sc.wrap_key("correct horse battery", key)
            self.assertTrue(wrapped.startswith(sc.MAGIC_KEY))
            self.assertNotIn(key, wrapped)
            self.assertEqual(sc.unwrap_key("correct horse battery", wrapped), key)
            with self.assertRaises(sc.StateCryptoError):
                sc.unwrap_key("wrong password", wrapped)


class KeyLifecycleTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "cerys-app"

    def tearDown(self):
        self._tmp.cleanup()

    def test_init_unlock_lock_status(self):
        with _fast_kdf():
            keyfile = sc.init_state_key("correct horse battery", root=self.root)
            self.assertEqual(keyfile, sc.key_path(self.root))
            self.assertEqual(stat.S_IMODE(keyfile.stat().st_mode), 0o600)
            self.assertIsNone(sc.load_runtime_key(self.root))
            key = sc.unlock_state_key("correct horse battery", root=self.root)
            self.assertEqual(len(key), sc.KEY_BYTES)
            runtime = sc.runtime_key_path(self.root)
            self.assertEqual(stat.S_IMODE(runtime.stat().st_mode), 0o600)
            self.assertEqual(sc.load_runtime_key(self.root), key)
            status = sc.status(self.root)
            self.assertTrue(status["keyfile_present"])
            self.assertTrue(status["unlocked"])
            self.assertTrue(sc.lock_state(self.root))
            self.assertFalse(sc.lock_state(self.root))
            self.assertIsNone(sc.load_runtime_key(self.root))

    def test_init_refuses_to_overwrite(self):
        with _fast_kdf():
            sc.init_state_key("correct horse battery", root=self.root)
            with self.assertRaises(sc.StateCryptoError):
                sc.init_state_key("correct horse battery", root=self.root)

    def test_unlock_wrong_password_leaves_runtime_locked(self):
        with _fast_kdf():
            sc.init_state_key("correct horse battery", root=self.root)
            with self.assertRaises(sc.StateCryptoError):
                sc.unlock_state_key("wrong password", root=self.root)
            self.assertFalse(sc.runtime_key_path(self.root).exists())

    def test_broad_permissions_are_repaired_on_read(self):
        with _fast_kdf():
            keyfile = sc.init_state_key("correct horse battery", root=self.root)
            keyfile.chmod(0o644)
            # Reading a wrapped key via unlock repairs the source mode.
            sc.unlock_state_key("correct horse battery", root=self.root)
            self.assertEqual(stat.S_IMODE(keyfile.stat().st_mode), 0o600)

    def test_symlinked_keyfile_is_refused(self):
        with _fast_kdf():
            target = Path(self._tmp.name) / "outside.key"
            target.write_bytes(b"not a key")
            path = sc.key_path(self.root)
            path.parent.mkdir(parents=True)
            path.symlink_to(target)
            with self.assertRaises(sc.StateCryptoError):
                sc.unlock_state_key("correct horse battery", root=self.root)

    def test_file_helpers_keep_the_input(self):
        key = sc.new_key()
        source = Path(self._tmp.name) / "dossier.json"
        source.write_text('{"private": true}', encoding="utf-8")
        encrypted = sc.encrypt_file(source, key)
        self.assertTrue(encrypted.is_file())
        self.assertTrue(source.is_file())
        self.assertNotIn(b"private", encrypted.read_bytes())
        decrypted = sc.decrypt_file(encrypted, key)
        self.assertEqual(decrypted.read_bytes(), source.read_bytes())
        self.assertEqual(stat.S_IMODE(decrypted.stat().st_mode), 0o600)


if __name__ == "__main__":
    unittest.main()
