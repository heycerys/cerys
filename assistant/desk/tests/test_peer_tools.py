"""Local peer mailbox and Cerys peer tools. Hermetic, no network."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import peer_tools
from shared import state_crypto
from shared.peers import PeerCorruptError, PeerLockedError, PeerMailbox


class PeerMailboxTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name) / "peers"
        self.box = PeerMailbox(self.root)

    def tearDown(self):
        self.dir.cleanup()

    def test_send_list_read_and_cursor(self):
        self.box.send("tester", "cerys", "note", "hello from a peer")
        rows = self.box.list("cerys", unread=True)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["from"], "tester")
        self.assertEqual(rows[0]["preview"], "hello from a peer")
        self.assertEqual(self.box.unread_count("cerys"), 1)
        message = self.box.read("cerys", rows[0]["id"])
        self.assertEqual(message["body"], "hello from a peer")
        self.assertEqual(self.box.unread_count("cerys"), 0)

    def test_broadcast_is_visible_to_others_but_not_the_sender(self):
        self.box.send("cerys", "*", "note", "all hands")
        self.assertEqual(self.box.list("cerys"), [])
        self.assertEqual([row["body"] if "body" in row else row["preview"]
                          for row in self.box.list("other-agent")],
                         ["all hands"])

    def test_topic_filter(self):
        self.box.send("tester", "cerys", "note", "one")
        self.box.send("tester", "cerys", "question", "two")
        notes = self.box.list("cerys", topic="note")
        self.assertEqual([row["preview"] for row in notes], ["one"])

    def test_private_permissions(self):
        self.box.send("tester", "cerys", "note", "private")
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.box.inbox.stat().st_mode), 0o700)
        for path in self.box.inbox.glob("*.json"):
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_encrypted_mailbox_round_trip(self):
        key = state_crypto.new_key()
        box = PeerMailbox(self.root, key=key)
        box.send("tester", "cerys", "note", "secret hello")
        files = list(box.inbox.glob("*.enc"))
        self.assertEqual(len(files), 1)
        self.assertEqual(stat.S_IMODE(files[0].stat().st_mode), 0o600)
        self.assertNotIn(b"secret hello", files[0].read_bytes())
        rows = box.list("cerys")
        self.assertEqual([row["preview"] for row in rows], ["secret hello"])
        self.assertEqual(box.read("cerys", rows[0]["id"])["body"],
                         "secret hello")
        with self.assertRaises(PeerLockedError):
            PeerMailbox(self.root).list("cerys")

    def test_wrong_key_never_deletes_an_encrypted_message(self):
        box = PeerMailbox(self.root, key=state_crypto.new_key())
        box.send("tester", "cerys", "note", "do not delete")
        encrypted = list(box.inbox.glob("*.enc"))[0]
        with self.assertRaises(PeerCorruptError):
            PeerMailbox(self.root, key=state_crypto.new_key()).list("cerys")
        self.assertTrue(encrypted.is_file())

    def test_mailbox_migration_and_rollback_keep_the_plaintext(self):
        self.box.send("tester", "cerys", "note", "legacy one")
        self.box.send("tester", "cerys", "note", "legacy two")
        key = state_crypto.new_key()
        box = PeerMailbox(self.root, key=key)
        dry = box.migrate(apply=False)
        self.assertTrue(dry["dry_run"])
        self.assertEqual(dry["would_migrate"], 2)
        self.assertEqual(len(list(self.box.inbox.glob("*.json"))), 2)
        result = box.migrate(apply=True)
        self.assertEqual(result["migrated"], 2)
        self.assertEqual(result["errors"], [])
        self.assertEqual(len(list(self.box.inbox.glob("*.enc"))), 2)
        self.assertEqual(len(list(self.box.inbox.glob("*.rollback.sealed"))), 2)
        self.assertEqual(len(list(self.box.inbox.glob("*.plaintext.bak"))), 0)
        for backup in self.box.inbox.glob("*.rollback.sealed"):
            self.assertNotIn(b"legacy", backup.read_bytes())
        self.assertEqual(len([row for row in box.list("cerys")]), 2)
        rolled = box.rollback()
        self.assertEqual(rolled["restored"], 2)
        self.assertEqual(len(list(self.box.inbox.glob("*.enc"))), 0)
        self.assertEqual(len(list(self.box.inbox.glob("*.json"))), 2)
        self.assertEqual(len(self.box.list("cerys")), 2)

    def test_invalid_names_bodies_and_long_bodies_are_refused(self):
        with self.assertRaises(ValueError):
            self.box.send("../bad", "cerys", "note", "x")
        with self.assertRaises(ValueError):
            self.box.send("tester", "bad name", "note", "x")
        with self.assertRaises(ValueError):
            self.box.send("tester", "cerys", "note", "")
        with self.assertRaises(ValueError):
            self.box.send("tester", "cerys", "note", "x" * 9000)

    def test_pruning_keeps_the_newest_cap(self):
        box = PeerMailbox(self.root, max_messages=2)
        for index in range(4):
            box.send("tester", "cerys", "note", f"message {index}")
        rows = box.list("cerys", limit=10)
        self.assertEqual(len(rows), 2)
        self.assertIn("message 3", rows[0]["preview"])
        self.assertIn("message 2", rows[1]["preview"])


class PeerToolsTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.env = {
            "CERYS_APP_PEER_DIR": str(Path(self.dir.name) / "peers"),
            "CERYS_APP_PEER_NAME": "cerys",
        }
        self.patch = mock.patch.dict(os.environ, self.env)
        self.patch.start()

    def tearDown(self):
        self.patch.stop()
        self.dir.cleanup()

    def test_send_redacts_and_peer_read_marks_it(self):
        text = peer_tools.tool_peer_send("tester", "note",
                                         "password=hunter2 and hello")
        self.assertIn("sent", text)
        os.environ["CERYS_APP_PEER_NAME"] = "tester"
        listing = peer_tools.tool_peer_list()
        self.assertIn("cerys", listing)
        self.assertNotIn("hunter2", listing)
        message_id = PeerMailbox().list("tester")[0]["id"]
        read = peer_tools.tool_peer_read(message_id)
        self.assertIn("hello", read)
        self.assertNotIn("hunter2", read)
        self.assertEqual(PeerMailbox().unread_count("tester"), 0)

    def test_unknown_message_is_soft(self):
        self.assertIn("unknown message",
                      peer_tools.tool_peer_read("20260101T000000-deadbeef"))

    def test_list_redacts_raw_mailbox_previews(self):
        PeerMailbox().send("other", "tester", "note",
                           "password=hunter2 raw text")
        os.environ["CERYS_APP_PEER_NAME"] = "tester"
        listing = peer_tools.tool_peer_list()
        self.assertIn("raw text", listing)
        self.assertNotIn("hunter2", listing)

    def test_empty_inbox_is_soft(self):
        self.assertIn("empty", peer_tools.tool_peer_list())


if __name__ == "__main__":
    unittest.main()
