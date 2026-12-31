"""Dispatch tests for the cockpit's own commands. An add-on's are in addons/<name>/tests."""

from __future__ import annotations

import queue
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

import base64

from apps.cockpit.attachments import AttachmentStore
from apps.cockpit.editor_data import EditorData
from apps.cockpit.gateway import (
    EventHub,
    FakeSession,
    SessionHost,
    UnknownCommand,
    dispatch_command,
)
from shared import egress


class RecordingSession(FakeSession):
    def __init__(self):
        super().__init__()
        self.read_roots = []

    def allow_read_root(self, path):
        self.read_roots.append(path)
        return path

    def clear_read_roots(self):
        self.read_roots.clear()


class DispatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "src").mkdir()
        (self.root / "src" / "app.py").write_text("print(1)\n", encoding="utf-8")
        self.session = RecordingSession()
        self.attachments = AttachmentStore(self.root / "attachments",
                                           session_id="dispatch-test")
        self.host = SessionHost(
            self.session, EventHub(),
            editor=EditorData(self.root),
            addons={},
            attachments=self.attachments,
        )

    def tearDown(self):
        self.host.close()
        self.tmp.cleanup()

    def call(self, payload):
        return dispatch_command(self.host, payload)

    def test_editor_commands(self):
        info = self.call({"type": "editor_info"})
        self.assertEqual(info["root"], str(self.root.resolve()))
        tree = self.call({"type": "editor_tree", "path": ""})
        self.assertIn("src", {row["name"] for row in tree["entries"]})
        read = self.call({"type": "editor_read", "path": "src/app.py"})
        self.assertEqual(read["text"], "print(1)\n")
        write = self.call({"type": "editor_write", "path": "src/app.py",
                           "text": "print(2)\n"})
        self.assertEqual(write["bytes"], len("print(2)\n"))
        self.assertEqual((self.root / "src" / "app.py").read_text(),
                         "print(2)\n")
        made = self.call({"type": "editor_mkdir", "path": "docs"})
        self.assertEqual(made["type"], "dir")

    def test_a_file_she_made(self):
        """The window names a file by its id only; the desk knows the path (Cerys's desk/attach.py)."""
        seen = []
        self.session.save_attachment = lambda ident: seen.append(("save", ident)) or "/srv/downloads/a.csv"
        self.session.open_attachment_folder = lambda ident: seen.append(("folder", ident))
        good = "0123456789abcdef" * 2
        self.assertEqual(self.call({"type": "attachment_save", "id": good}), {"path": "/srv/downloads/a.csv"})
        self.assertEqual(self.call({"type": "attachment_folder", "id": good}), {"path": ""})
        self.assertEqual(seen, [("save", good), ("folder", good)])
        for bad in ("/etc/passwd", "../" * 11, good + "\n", good.upper(), None, 7, ""):
            with self.assertRaises(ValueError):
                self.call({"type": "attachment_save", "id": bad})
        self.assertEqual(len(seen), 2)

        def gone(_ident):
            raise ValueError("that file isn't kept any more")
        self.session.save_attachment = gone
        with self.assertRaisesRegex(ValueError, "isn't kept"):
            self.call({"type": "attachment_save", "id": good})
        self.session.save_attachment = None                      # an older desk
        with self.assertRaisesRegex(ValueError, "can't do that yet"):
            self.call({"type": "attachment_save", "id": good})

    def test_editor_refuses_escape(self):
        with self.assertRaises(ValueError):
            self.call({"type": "editor_read", "path": "../../etc/passwd"})
        with self.assertRaises(ValueError):
            self.call({"type": "editor_write", "path": "../x", "text": "x"})

    def test_editor_extended_commands(self):
        files = self.call({"type": "editor_files"})
        self.assertIn("src/app.py", {row["path"] for row in files["files"]})
        renamed = self.call({"type": "editor_rename", "path": "src/app.py",
                             "to": "src/main.py"})
        self.assertEqual(renamed["path"], "src/main.py")
        self.assertEqual((self.root / "src" / "main.py").read_text(), "print(1)\n")
        self.call({"type": "editor_write", "path": "src/main.py", "text": "print(2)\n"})
        deleted = self.call({"type": "editor_delete", "path": "src/main.py"})
        self.assertEqual(deleted["type"], "file")
        self.assertFalse((self.root / "src" / "main.py").exists())
        with self.assertRaises(ValueError):
            self.call({"type": "editor_rename", "path": "src", "to": "../src"})
        with self.assertRaises(ValueError):
            self.call({"type": "editor_delete", "path": "../outside"})

    def test_editor_write_requires_text(self):
        with self.assertRaises(ValueError):
            self.call({"type": "editor_write", "path": "src/app.py"})

    def test_editor_search_roots_and_root_switch(self):
        found = self.call({"type": "editor_search", "query": "print"})
        self.assertEqual([row["path"] for row in found["hits"]], ["src/app.py"])
        roots = self.call({"type": "editor_roots"})
        self.assertIn(str(self.root.resolve()),
                      {row["path"] for row in roots["roots"]})
        switched = self.call({"type": "editor_root_set",
                              "path": str(self.root / "src")})
        self.assertEqual(switched["name"], "src")
        self.assertEqual(self.host.editor_data().root, (self.root / "src").resolve())
        with self.assertRaises(ValueError):
            self.call({"type": "editor_root_set", "path": "/etc"})
        with self.assertRaises(ValueError):
            self.call({"type": "editor_search", "query": ""})

    def test_upload_and_discard(self):
        payload = base64.b64encode(b"log line\n").decode("ascii")
        meta = self.call({"type": "upload", "name": "run.log",
                          "mime": "text/plain", "data": payload,
                          "batch": "message-1"})
        path = Path(meta["path"])
        self.assertTrue(path.is_file())
        self.assertEqual(path.read_text(encoding="utf-8"), "log line\n")
        self.assertEqual(self.session.read_roots, [str(path)])
        discarded = self.call({"type": "discard_upload", "path": str(path)})
        self.assertTrue(discarded["discarded"])
        self.assertFalse(path.exists())

    def test_upload_refuses_bad_and_outside_paths(self):
        with self.assertRaises(ValueError):
            self.call({"type": "upload", "name": "x", "mime": "text/plain",
                       "data": "not base64"})
        with self.assertRaises(ValueError):
            self.call({"type": "upload", "data": "eA=="})
        outside = self.root / "outside.txt"
        outside.write_text("keep", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.call({"type": "discard_upload", "path": str(outside)})

    def test_upload_discards_when_the_read_grant_fails(self):
        class RefusingSession(RecordingSession):
            def allow_read_root(self, path):
                raise RuntimeError("safety refused")

        store = AttachmentStore(self.root / "attachments-2", session_id="refuse")
        host = SessionHost(RefusingSession(), EventHub(), attachments=store)
        try:
            with self.assertRaises(ValueError):
                host.upload("x.txt", "text/plain",
                            base64.b64encode(b"x").decode("ascii"))
            self.assertEqual(list(store.session_dir.iterdir()), [])
        finally:
            host.close()

    def test_lock_clears_attachment_grants(self):
        payload = base64.b64encode(b"x").decode("ascii")
        self.call({"type": "upload", "name": "x.txt", "mime": "text/plain",
                   "data": payload})
        self.assertTrue(self.session.read_roots)
        self.host.lock()
        self.assertEqual(self.session.read_roots, [])

    def test_lock_aborts_pending_approvals(self):
        events = self.host.hub.subscribe()
        answer: dict = {}
        worker = threading.Thread(
            target=lambda: answer.setdefault("approved", self.host.confirm("allow?")),
            daemon=True,
        )
        worker.start()
        seen = []
        deadline = time.monotonic() + 3
        while not seen and time.monotonic() < deadline:
            try:
                seen.append(events.get(timeout=0.2))
            except queue.Empty:
                continue
        self.assertTrue(seen)
        started = time.monotonic()
        self.host.lock()
        worker.join(timeout=2)
        self.assertLess(time.monotonic() - started, 2)
        self.assertFalse(answer["approved"])
        expired = []
        while True:
            try:
                expired.append(events.get(timeout=0.1))
            except queue.Empty:
                break
        self.assertTrue(any(row.get("state") == "expired" for row in expired))
        self.assertEqual(self.host.snapshot()["approvals"], [])

    def test_cancel_aborts_a_waiting_approval(self):
        events = self.host.hub.subscribe()
        answer: dict = {}
        worker = threading.Thread(
            target=lambda: answer.setdefault("approved", self.host.confirm("allow?")),
            daemon=True,
        )
        worker.start()
        seen = []
        deadline = time.monotonic() + 3
        while not any(row.get("type") == "approval" for row in seen) and time.monotonic() < deadline:
            try:
                seen.append(events.get(timeout=0.2))
            except queue.Empty:
                continue
        self.assertTrue(any(row.get("type") == "approval" for row in seen))
        started = time.monotonic()
        self.host.cancel()
        worker.join(timeout=2)
        self.assertLess(time.monotonic() - started, 2)
        self.assertFalse(answer["approved"])
        self.assertEqual(self.host.snapshot()["approvals"], [])

    def test_expired_approval_denies_and_late_resolve_is_a_noop(self):
        events = self.host.hub.subscribe()
        self.host._approval_timeout = 0.05
        self.assertFalse(self.host.confirm("expire me"))
        seen = []
        while True:
            try:
                seen.append(events.get(timeout=0.1))
            except queue.Empty:
                break
        request = next(row for row in seen if row.get("type") == "approval")
        self.assertTrue(any(row.get("type") == "approval" and row.get("state") == "expired" for row in seen))
        self.assertFalse(self.host.resolve("approval", request["id"], True))
        self.assertEqual(self.host.snapshot()["approvals"], [])

    def test_snapshot_restores_pending_approvals_and_prompts(self):
        events = self.host.hub.subscribe()
        answer: dict = {}

        def ask() -> None:
            answer["approved"] = self.host.confirm("run the plugin?")

        def prompt() -> None:
            answer["name"] = self.host.ask("operator name?", secret=True)

        approvals = threading.Thread(target=ask, daemon=True)
        prompts = threading.Thread(target=prompt, daemon=True)
        approvals.start()
        prompts.start()
        seen = []
        deadline = time.monotonic() + 3
        while len(seen) < 2 and time.monotonic() < deadline:
            try:
                seen.append(events.get(timeout=0.2))
            except queue.Empty:
                continue
        snapshot = self.host.snapshot()
        self.assertEqual([row["type"] for row in snapshot["approvals"]],
                         ["approval"])
        self.assertEqual(snapshot["approvals"][0]["question"], "run the plugin?")
        self.assertEqual([row["type"] for row in snapshot["prompts"]], ["prompt"])
        self.assertTrue(snapshot["prompts"][0]["secret"])
        self.host.resolve("approval", snapshot["approvals"][0]["id"], True)
        self.host.resolve("prompt", snapshot["prompts"][0]["id"], "owner")
        approvals.join(timeout=2)
        prompts.join(timeout=2)
        self.assertTrue(answer["approved"])
        self.assertEqual(answer["name"], "owner")

    def test_egress_summary_is_typed_and_payload_free(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "egress"
            egress.record(destination="example.com:443", purpose="web.lookup",
                          data_class="private", bytes_sent=12, task="task-1",
                          root=root)
            with mock.patch.dict(os.environ, {"CERYS_APP_EGRESS_DIR": str(root)}):
                result = self.call({"type": "egress", "days": 3})
            self.assertTrue(result["available"])
            self.assertEqual(result["count"], 1)
            self.assertEqual(result["classes"]["private"], 1)
            self.assertNotIn("payload", repr(result))
            self.assertEqual(result["purposes"][0]["purpose"], "web.lookup")

    def test_unknown_command(self):
        with self.assertRaises(UnknownCommand):
            self.call({"type": "definitely-not-allowed"})


if __name__ == "__main__":
    unittest.main()
