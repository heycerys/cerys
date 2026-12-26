"""Hermetic tests for the local attachment staging store (ADR-0023)."""

from __future__ import annotations

import base64
import os
import stat
import tempfile
import time
import unittest
from pathlib import Path

from apps.cockpit.attachments import (
    ACTIVE_GRACE_SECONDS,
    AttachmentError,
    AttachmentStore,
    MAX_BATCH_BYTES,
    MAX_FILES_PER_BATCH,
    MAX_FILE_BYTES,
    RETENTION_SECONDS,
    safe_name,
)


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


class SafeNameTest(unittest.TestCase):
    def test_basename_and_traversal(self):
        self.assertEqual(safe_name("notes.md"), "notes.md")
        self.assertEqual(safe_name("../../etc/passwd"), "passwd")
        self.assertEqual(safe_name(r"..\..\windows\system32\cmd.exe"), "cmd.exe")
        self.assertEqual(safe_name(".."), "attachment")
        self.assertEqual(safe_name(""), "attachment")
        self.assertEqual(safe_name("a\x00b\nc.txt"), "abc.txt")
        self.assertEqual(safe_name("résumé.pdf"), "résumé.pdf")

    def test_long_name_keeps_suffix(self):
        name = safe_name("x" * 400 + ".markdown")
        self.assertLessEqual(len(name), 120)
        self.assertTrue(name.endswith(".markdown"))
        emoji = safe_name("😀" * 100 + ".txt")
        self.assertLessEqual(len(emoji.encode("utf-8")), 180)
        self.assertTrue(emoji.endswith(".txt"))


class AttachmentStoreTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name) / "attachments"
        self.store = AttachmentStore(self.root, session_id="session-one")

    def tearDown(self):
        self.tmp.cleanup()

    def test_store_metadata_and_permissions(self):
        meta = self.store.store("notes.md", "text/markdown", b64(b"# hello\n"))
        path = Path(meta["path"])
        self.assertTrue(path.is_file())
        self.assertEqual(path.name.split("__")[-1], "notes.md")
        self.assertEqual(meta["bytes"], 8)
        self.assertEqual(meta["mime"], "text/markdown")
        self.assertTrue(meta["sha256"].startswith("sha256:"))
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(path.parent.stat().st_mode), 0o700)
        self.assertEqual(path.read_bytes(), b"# hello\n")

    def test_rejects_bad_base64_and_oversize(self):
        with self.assertRaises(AttachmentError):
            self.store.store("x", "text/plain", "not base64!!")
        with self.assertRaises(AttachmentError):
            self.store.store("x", "text/plain", b64(b"x" * (MAX_FILE_BYTES + 1)))
        with self.assertRaises(AttachmentError):
            self.store.store("x", "text/plain", None)
        with self.assertRaises(AttachmentError):
            self.store.store("x", "text/plain", "A" * (MAX_FILE_BYTES * 2))
        empty = self.store.store("empty.txt", "text/plain", "")
        self.assertEqual(empty["bytes"], 0)
        self.assertEqual(Path(empty["path"]).read_bytes(), b"")

    def test_batch_caps(self):
        for index in range(MAX_FILES_PER_BATCH):
            self.store.store(f"n{index}.txt", "text/plain", b64(b"x"), batch="b1")
        with self.assertRaises(AttachmentError):
            self.store.store("n4.txt", "text/plain", b64(b"x"), batch="b1")
        # A fresh batch is independent.
        self.store.store("n4.txt", "text/plain", b64(b"x"), batch="b2")

    def test_discard_only_inside_the_store(self):
        meta = self.store.store("notes.txt", "text/plain", b64(b"hello"))
        self.assertTrue(self.store.discard(meta["path"]))
        self.assertFalse(Path(meta["path"]).exists())
        self.assertFalse(self.store.discard(meta["path"]))
        outside = Path(self.tmp.name) / "outside.txt"
        outside.write_text("keep", encoding="utf-8")
        with self.assertRaises(AttachmentError):
            self.store.discard(outside)
        with self.assertRaises(AttachmentError):
            self.store.discard("../../etc/passwd")

    def test_symlink_is_refused_and_pruned(self):
        target = Path(self.tmp.name) / "secret.txt"
        target.write_text("do not read", encoding="utf-8")
        link = self.store.session_dir / "20260101T000000Z__deadbeef__link.txt"
        link.symlink_to(target)
        with self.assertRaises(AttachmentError):
            self.store.discard(link)
        self.store.prune(now=time.time() + RETENTION_SECONDS + 10)
        self.assertFalse(link.exists())
        self.assertTrue(target.exists())

    def test_prune_old_and_cap_recent(self):
        old = self.store.store("old.txt", "text/plain", b64(b"old"))
        recent = self.store.store("new.txt", "text/plain", b64(b"new"))
        old_path = Path(old["path"])
        stale = time.time() - RETENTION_SECONDS - 10
        os.utime(old_path, (stale, stale))
        removed = self.store.prune(now=time.time())
        self.assertGreaterEqual(removed, 1)
        self.assertFalse(old_path.exists())
        self.assertTrue(Path(recent["path"]).exists())

        # More than 50 recent files: the oldest are pruned, recent ones stay.
        for index in range(55):
            meta = self.store.store(f"f{index}.txt", "text/plain", b64(b"x"))
            stamp = time.time() - ACTIVE_GRACE_SECONDS - index
            os.utime(meta["path"], (stamp, stamp))
        now = time.time()
        self.store.prune(now=now)
        aged = [p for p in self.store.session_dir.iterdir()
                if now - p.stat().st_mtime >= ACTIVE_GRACE_SECONDS]
        self.assertLessEqual(len(aged), 50)

    def test_batch_size_helper_is_consistent(self):
        self.assertGreaterEqual(MAX_BATCH_BYTES, MAX_FILE_BYTES * MAX_FILES_PER_BATCH)
        self.assertEqual(MAX_FILES_PER_BATCH, 3)


if __name__ == "__main__":
    unittest.main()
