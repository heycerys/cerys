"""Hermetic tests for the local egress ledger (ADR-0029) and taxonomy."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from shared import data_classes, egress, state_crypto


class DataClassTest(unittest.TestCase):
    def test_validate_and_default(self):
        self.assertEqual(data_classes.validate("private"), "private")
        self.assertEqual(data_classes.validate("", default="private"), "private")
        with self.assertRaises(ValueError):
            data_classes.validate("sensitive")

    def test_highest_wins(self):
        self.assertEqual(data_classes.highest("public", "internal"), "internal")
        self.assertEqual(data_classes.highest("internal", "secret"), "secret")
        self.assertEqual(data_classes.highest("private", ""), "private")
        self.assertEqual(data_classes.highest(), "private")

    def test_surface_predicates(self):
        self.assertTrue(data_classes.may_enter_bus("internal"))
        self.assertFalse(data_classes.may_enter_bus("private"))
        self.assertFalse(data_classes.may_enter_audit("secret"))
        self.assertFalse(data_classes.may_enter_log("private"))
        self.assertTrue(data_classes.requires_encryption_at_rest("private"))
        self.assertFalse(data_classes.requires_encryption_at_rest("internal"))
        self.assertFalse(data_classes.may_enter_export("secret"))
        self.assertTrue(data_classes.may_enter_export("secret", include_secret=True))


class EgressLedgerTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "egress"
        self._env = {
            "CERYS_APP_STATE_KEY_FILE": str(Path(self._tmp.name) / "keys" / "state.key"),
            "CERYS_APP_STATE_RUNTIME_KEY": str(Path(self._tmp.name) / "run" / "state.key"),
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

    def test_record_is_owner_only_and_append_only(self):
        row = egress.record(
            destination="Example.COM:443", purpose="web.lookup",
            data_class="private", bytes_sent=321, task="task-1",
            receipt="cap_1", outcome="ok", actor="example-app",
            root=self.root,
        )
        self.assertEqual(row["destination"], "example.com:443")
        self.assertEqual(row["data_class"], "private")
        self.assertEqual(row["bytes"], 321)
        day_file = self.root / (row["ts"][:10] + ".jsonl")
        self.assertTrue(day_file.is_file())
        self.assertEqual(stat.S_IMODE(self.root.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(day_file.stat().st_mode), 0o600)
        lines = day_file.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 1)
        self.assertEqual(json.loads(lines[0])["purpose"], "web.lookup")
        self.assertNotIn("payload", lines[0])

    def test_record_accepts_ipv6_and_rejects_urls(self):
        row = egress.record(destination="[2001:db8::1]:443",
                            purpose="web.lookup", data_class="internal",
                            root=self.root)
        self.assertEqual(row["destination"], "[2001:db8::1]:443")
        with self.assertRaises(egress.EgressError):
            egress.record(destination="https://example.com/x",
                          purpose="web.lookup", data_class="internal",
                          root=self.root)

    def test_record_accepts_a_coarse_process_destination(self):
        row = egress.record(destination="process:Nmap", purpose="team.process",
                            data_class="private", root=self.root)
        self.assertEqual(row["destination"], "process:nmap")
        with self.assertRaises(egress.EgressError):
            egress.record(destination="process:../../etc/passwd",
                          purpose="team.process", data_class="private",
                          root=self.root)

    def test_invalid_rows_are_refused(self):
        cases = [
            {"destination": "host", "purpose": "web.lookup",
             "data_class": "internal"},
            {"destination": "host:0", "purpose": "web.lookup",
             "data_class": "internal"},
            {"destination": "host:443", "purpose": "Web Lookup",
             "data_class": "internal"},
            {"destination": "host:443", "purpose": "web.lookup",
             "data_class": "sensitive"},
            {"destination": "host:443", "purpose": "web.lookup",
             "data_class": "internal", "outcome": "denied"},
            {"destination": "host:443", "purpose": "web.lookup",
             "data_class": "internal", "bytes_sent": -1},
            {"destination": "host:443", "purpose": "web.lookup",
             "data_class": "internal", "actor": "Bad Actor"},
        ]
        for case in cases:
            with self.subTest(case=case):
                with self.assertRaises(egress.EgressError):
                    egress.record(root=self.root, **case)

    def test_try_record_does_not_raise(self):
        self.assertFalse(egress.try_record(
            destination="host", purpose="web.lookup", data_class="internal",
            root=self.root,
        ))
        self.assertTrue(egress.try_record(
            destination="example.com:443", purpose="web.lookup",
            data_class="internal", root=self.root,
        ))

    def test_read_is_newest_first_and_validates_lines(self):
        now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
        egress.record(destination="one.example:443", purpose="web.lookup",
                      data_class="private", at=now, root=self.root)
        egress.record(destination="two.example:443", purpose="web.scrape",
                      data_class="private", at=now + timedelta(minutes=1),
                      root=self.root)
        day_file = self.root / "2026-12-12.jsonl"
        with day_file.open("a", encoding="utf-8") as handle:
            handle.write("{not json}\n")
            handle.write(json.dumps({"schema": 1, "destination": "bad"}) + "\n")
        rows = egress.read_events(days=5, limit=10, root=self.root)
        self.assertEqual([row["destination"] for row in rows],
                         ["two.example:443", "one.example:443"])
        self.assertEqual(
            [row["destination"] for row in
             egress.read_events(days=5, limit=10, purpose="web.lookup",
                                root=self.root)],
            ["one.example:443"],
        )
        self.assertEqual(
            [row["destination"] for row in
             egress.read_events(days=5, limit=10, data_class="public",
                                root=self.root)],
            [],
        )

    def test_summary_counts_without_content(self):
        for index in range(3):
            egress.record(destination=f"h{index}.example:443",
                          purpose="web.lookup", data_class="private",
                          bytes_sent=10, outcome="ok", root=self.root)
        egress.record(destination="api.example:443", purpose="cerys.llm.router",
                      data_class="secret", bytes_sent=50, outcome="error",
                      root=self.root)
        summary = egress.summary(days=5, root=self.root)
        self.assertEqual(summary["count"], 4)
        self.assertEqual(summary["bytes"], 80)
        self.assertEqual(summary["classes"]["private"], 3)
        self.assertEqual(summary["classes"]["secret"], 1)
        self.assertEqual(summary["outcomes"]["error"], 1)
        self.assertEqual(summary["purposes"][0]["count"], 3)
        self.assertNotIn("payload", json.dumps(summary))

    def test_prune_removes_old_and_extra_segments(self):
        now = datetime(2026, 12, 12, 12, 0, tzinfo=timezone.utc)
        for offset in range(4):
            moment = now - timedelta(days=offset * 10)
            egress.record(destination="example.com:443", purpose="web.lookup",
                          data_class="internal", at=moment, root=self.root)
        self.assertEqual(len(list(self.root.glob("*.jsonl"))), 4)
        removed = egress.prune(days=15, keep=2, root=self.root)
        self.assertGreaterEqual(removed, 2)
        self.assertLessEqual(len(list(self.root.glob("*.jsonl"))), 2)

    def test_read_repairs_broad_permissions_instead_of_trusting_them(self):
        row = egress.record(destination="example.com:443", purpose="web.lookup",
                            data_class="internal", root=self.root)
        day_file = self.root / (row["ts"][:10] + ".jsonl")
        day_file.chmod(0o644)
        rows = egress.read_events(days=2, limit=5, root=self.root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(stat.S_IMODE(day_file.stat().st_mode), 0o600)

    def test_symlinked_directory_and_file_are_refused(self):
        outside = Path(self._tmp.name) / "outside"
        outside.mkdir()
        self.root.symlink_to(outside, target_is_directory=True)
        with self.assertRaises(egress.EgressError):
            egress.record(destination="example.com:443", purpose="web.lookup",
                          data_class="internal", root=self.root)
        self.root.unlink()
        self.root.mkdir()
        target = outside / "target.jsonl"
        target.write_text("", encoding="utf-8")
        today = datetime.now(timezone.utc).date().isoformat()
        (self.root / f"{today}.jsonl").symlink_to(target)
        with self.assertRaises(egress.EgressError):
            egress.record(destination="example.com:443", purpose="web.lookup",
                          data_class="internal", root=self.root)

    def test_destination_from_url_never_keeps_path_or_credentials(self):
        self.assertEqual(
            egress.destination_from_url("https://example.com/a?b=1"),
            "example.com:443",
        )
        self.assertEqual(
            egress.destination_from_url("http://[::1]:8080/x"),
            "[::1]:8080",
        )
        with self.assertRaises(egress.EgressError):
            egress.destination_from_url("https://user:pass@example.com/")
        self.assertTrue(egress.is_loopback("127.0.0.1:11434"))
        self.assertTrue(egress.is_loopback("[::1]:443"))
        self.assertFalse(egress.is_loopback("example.com:443"))


class SealedEgressLedgerTest(unittest.TestCase):
    """ADR-0031 phase 3c: optional sealed rows under the state key."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name) / "egress"
        self.keyfile = Path(self._tmp.name) / "keys" / "state.key"
        self.runtime = Path(self._tmp.name) / "run" / "state.key"
        self.keyfile.parent.mkdir(parents=True, exist_ok=True)
        self.runtime.parent.mkdir(parents=True, exist_ok=True)
        self.keyfile.write_bytes(b"wrapped")
        self.runtime.write_bytes(state_crypto.new_key())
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

    def test_rows_are_sealed_and_round_trip(self):
        row = egress.record(
            destination="secret.example:443", purpose="web.lookup",
            data_class="private", bytes_sent=12, root=self.root,
        )
        day_file = self.root / (row["ts"][:10] + ".jsonl")
        text = day_file.read_text(encoding="utf-8")
        self.assertTrue(text.startswith("SEAL1:"), text[:20])
        self.assertNotIn("secret.example", text)
        self.assertNotIn("web.lookup", text)
        rows = egress.read_events(days=2, limit=5, root=self.root)
        self.assertEqual(rows[0]["destination"], "secret.example:443")
        self.assertEqual(rows[0]["purpose"], "web.lookup")
        summary = egress.summary(days=2, root=self.root)
        self.assertEqual(summary["count"], 1)

    def test_locked_state_refuses_read_and_write(self):
        egress.record(destination="secret.example:443", purpose="web.lookup",
                      data_class="private", root=self.root)
        self.runtime.unlink()
        with self.assertRaises(egress.EgressError) as caught:
            egress.record(destination="other.example:443", purpose="web.lookup",
                          data_class="private", root=self.root)
        self.assertIn("locked", str(caught.exception))
        with self.assertRaises(egress.EgressError) as caught:
            egress.read_events(days=2, limit=5, root=self.root)
        self.assertIn("locked", str(caught.exception))
        self.assertFalse(egress.try_record(
            destination="other.example:443", purpose="web.lookup",
            data_class="private", root=self.root,
        ))

    def test_locked_rows_are_counted_and_nothing_else(self):
        row = dict(destination="secret.example:443", purpose="web.lookup", data_class="private", root=self.root)
        self.assertEqual(egress.missed(root=self.root), 0)
        self.runtime.unlink()
        for _ in range(4):
            self.assertFalse(egress.try_record(**row))
        self.assertFalse(egress.try_record(**{**row, "purpose": "Not Valid"}))    # malformed, so not a missed row
        files = list(self.root.iterdir())
        self.assertEqual([p.suffix for p in files], [".missed"])
        self.assertEqual(files[0].read_bytes(), b"....")
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
        old = self.root / "2020-01-01.missed"
        old.write_bytes(b"." * 9)
        self.assertEqual(egress.missed(days=7, root=self.root), 4)
        self.runtime.write_bytes(state_crypto.new_key())
        egress.record(**row)
        self.assertEqual({k: egress.summary(days=7, root=self.root)[k] for k in ("count", "missed")},
                         {"count": 1, "missed": 4})
        self.assertEqual(egress.prune(root=self.root), 1)
        self.assertFalse(old.exists())

    def test_legacy_plaintext_rows_still_read(self):
        self.keyfile.unlink()
        self.runtime.unlink()
        row = egress.record(destination="legacy.example:443",
                            purpose="web.lookup", data_class="internal",
                            root=self.root)
        day_file = self.root / (row["ts"][:10] + ".jsonl")
        self.assertFalse(day_file.read_text(encoding="utf-8").startswith("SEAL1:"))
        # Re-create the key and read the legacy line through the sealed reader.
        self.keyfile.write_bytes(b"wrapped")
        self.runtime.write_bytes(state_crypto.new_key())
        rows = egress.read_events(days=2, limit=5, root=self.root)
        self.assertEqual(rows[0]["destination"], "legacy.example:443")

    def test_tampered_sealed_row_is_refused(self):
        row = egress.record(destination="secret.example:443",
                            purpose="web.lookup", data_class="private",
                            root=self.root)
        day_file = self.root / (row["ts"][:10] + ".jsonl")
        text = day_file.read_text(encoding="utf-8")
        day_file.write_text(text[:-1] + ("A" if text[-1] != "A" else "B") + "\n",
                            encoding="utf-8")
        with self.assertRaises(egress.EgressError):
            egress.read_events(days=2, limit=5, root=self.root)


if __name__ == "__main__":
    unittest.main()
