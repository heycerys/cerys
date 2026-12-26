"""The Planner store (shared/planner.py) and its gateway commands (ADR-0033)."""

from __future__ import annotations

import json
import os
import stat
import tempfile
import threading
import unittest
from datetime import date
from pathlib import Path
from unittest import mock

from apps.cockpit.gateway import (
    ALLOWED_COMMANDS,
    EventHub,
    FakeSession,
    SessionHost,
    dispatch_command,
)
from shared import egress, planner, state_crypto
from shared.planner import (
    PlannerConflict,
    PlannerLocked,
    PlannerStore,
    PlannerUnreadable,
    parse_note,
    render_note,
)

PASSWORD = "planner-test-only-41c7"      # check_private: ok


def mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        env = mock.patch.dict(os.environ, {
            "XDG_STATE_HOME": str(self.work / "state"),
            "XDG_RUNTIME_DIR": str(self.work / "run")})
        env.start()
        self.addCleanup(env.stop)
        for name in ("CERYS_APP_PLANNER_DIR", "CERYS_APP_STATE_KEY_FILE", "CERYS_APP_STATE_RUNTIME_KEY"):
            os.environ.pop(name, None)
        self.store = PlannerStore()

    def event(self, **fields):
        return {"title": "Dentist", "start": "2026-12-21T09:00",
                "end": "2026-12-21T10:00", **fields}

    def days(self, start, end):
        return [row["day"] for row in self.store.events(start, end)["events"]]

    def files(self):
        return sorted(p.relative_to(self.store.root).as_posix()
                      for p in self.store.root.rglob("*") if p.is_file() and p.name != ".lock")


class NoteTests(Base):
    def test_round_trip_is_readable_markdown(self):
        saved = self.store.save_note(title="Shopping: list", body="# Food\n\n- eggs\n",
                                     tags=["#Home", "home", "errands"], pinned=True)
        self.assertEqual(saved["tags"], ["home", "errands"])
        self.assertEqual(self.store.note(saved["id"]), saved)
        text = (self.store.notes_dir / f"{saved['id']}.md").read_text(encoding="utf-8")
        self.assertIn('title: "Shopping: list"', text)
        self.assertTrue(text.endswith("---\n\n# Food\n\n- eggs\n"))

    def test_bodies_survive_exactly(self):
        for body in ("", "\n", "\n\nx", "---\ntitle: no\n---\n", "a\n---\nb", "  tail  \n\n", "héllo 🌙"):
            with self.subTest(body=body):
                saved = self.store.save_note(title="t", body=body)
                self.assertEqual(self.store.note(saved["id"])["body"], body)

    def test_owner_only_and_no_title_in_the_file_name(self):
        saved = self.store.save_note(title="Secret surgery", body="x")
        path = self.store.notes_dir / f"{saved['id']}.md"
        self.assertEqual(mode(path), 0o600)
        for folder in (self.store.root, self.store.notes_dir, self.store.calendar_dir):
            self.assertEqual(mode(folder), 0o700)
        self.assertNotIn("surgery", " ".join(self.files()).lower())

    def test_list_is_pinned_then_newest_and_searches_everything(self):
        with mock.patch.object(planner, "_now", side_effect=["2026-01-01", "2026-01-02", "2026-01-03"]):
            self.store.save_note(title="old", body="the needle is here", pinned=True)
            self.store.save_note(title="middle", body="", tags=["work"])
            self.store.save_note(title="new", body="work")
        titles = lambda q="": [n["title"] for n in self.store.notes(q)["notes"]]
        self.assertEqual(titles(), ["old", "new", "middle"])
        self.assertEqual(titles("NEEDLE"), ["old"])
        self.assertEqual(titles("#work"), ["middle"])
        self.assertEqual(titles("work"), ["new", "middle"])
        self.assertEqual(titles("absent"), [])
        self.assertNotIn("body", self.store.notes()["notes"][0])

    def test_a_stale_save_is_refused_and_changes_nothing(self):
        first = self.store.save_note(title="t", body="one")
        second = self.store.save_note(first["id"], title="t", body="two", rev=first["rev"])
        with self.assertRaises(PlannerConflict):
            self.store.save_note(first["id"], title="t", body="lost", rev=first["rev"])
        self.assertEqual(self.store.note(first["id"])["body"], "two")
        self.assertEqual(second["created"], first["created"])

    def test_a_hand_edit_counts_as_a_change(self):
        saved = self.store.save_note(title="t", body="one")
        path = self.store.notes_dir / f"{saved['id']}.md"
        path.write_text(path.read_text().replace("one", "edited in vim"))
        with self.assertRaises(PlannerConflict):
            self.store.save_note(saved["id"], title="t", body="x", rev=saved["rev"])

    def test_plain_markdown_dropped_in_by_hand_is_a_note(self):
        self.store.save_note(title="t", body="")
        (self.store.notes_dir / "ideas.md").write_text("just text")
        self.assertEqual(self.store.note("ideas")["body"], "just text")
        hand = parse_note("---\ntitle: No quotes: here\ntags: [a, B]\npinned: yes\n---\nhi")
        self.assertEqual((hand["title"], hand["tags"], hand["pinned"], hand["body"]),
                         ("No quotes: here", ["a", "b"], False, "hi"))

    def test_limits_and_bad_ids(self):
        for bad in ("../../etc/passwd", "a/b", ".lock", "", None, "x" * 80):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.store.note(bad)
        with self.assertRaises(ValueError):
            self.store.save_note(title="t", body="é" * planner.MAX_NOTE_BYTES)
        with self.assertRaises(ValueError):
            self.store.save_note(title="x" * 201)
        with self.assertRaises(ValueError):
            self.store.save_note("20260101-000000-deadbeef", title="gone", rev="x")
        self.assertEqual(self.files(), [])

    def test_symlinks_are_refused_not_followed(self):
        self.store.save_note(title="t", body="")
        outside = self.work / "outside.md"
        outside.write_text("private")
        (self.store.notes_dir / "link.md").symlink_to(outside)
        with self.assertRaises(PlannerUnreadable):
            self.store.note("link")
        self.assertEqual(len(self.store.notes()["problems"]), 1)

    def test_parallel_writers_lose_nothing(self):
        threads = [threading.Thread(target=lambda n=n: PlannerStore().save_event(
            self.event(title=f"e{n}"))) for n in range(12)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(len(self.store.events("2026-12-21", "2026-12-21")["events"]), 12)


class CalendarTests(Base):
    def test_round_trip_and_month_file(self):
        saved = self.store.save_event(self.event(location="Main St", color="rose"))
        self.assertEqual(self.files(), ["calendar/2026-12.json"])
        data = json.loads((self.store.calendar_dir / "2026-12.json").read_text())
        self.assertEqual(data["events"][0]["title"], "Dentist")
        self.assertEqual(mode(self.store.calendar_dir / "2026-12.json"), 0o600)
        row = self.store.events("2026-12-21", "2026-12-21")["events"][0]
        self.assertEqual((row["id"], row["start"], row["location"]),
                         (saved["id"], "2026-12-21T09:00", "Main St"))
        self.assertEqual(self.days("2026-12-22", "2026-12-31"), [])

    def test_multi_day_event_shows_from_any_day_it_touches(self):
        self.store.save_event({"title": "Trip", "all_day": True,
                               "start": "2026-12-30", "end": "2027-01-02"})
        self.assertEqual(self.days("2027-01-02", "2027-01-31"), ["2026-12-30"])
        self.assertEqual(self.days("2027-01-03", "2027-01-31"), [])

    def test_an_event_ending_at_midnight_is_not_on_the_next_day(self):
        self.store.save_event(self.event(start="2026-12-21T22:00", end="2026-12-22T00:00"))
        self.assertEqual(self.days("2026-12-21", "2026-12-21"), ["2026-12-21"])
        self.assertEqual(self.days("2026-12-22", "2026-12-22"), [])

    def test_repeats(self):
        cases = {
            "daily": ["2026-01-31", "2026-02-01", "2026-02-02"],
            "weekly": ["2026-01-31", "2026-02-07", "2026-02-14"],
            "monthly": ["2026-01-31", "2026-02-28", "2026-03-31"],
        }
        for repeat, expected in cases.items():
            with self.subTest(repeat=repeat):
                saved = self.store.save_event({"title": "r", "all_day": True,
                                               "start": "2026-01-31", "repeat": repeat})
                self.assertEqual(self.days("2026-01-01", "2026-04-29")[:3], expected)
                self.store.delete_event(saved["id"])
        self.store.save_event({"title": "leap", "all_day": True,
                               "start": "2024-02-29", "repeat": "yearly"})
        self.assertEqual(self.days("2026-01-01", "2026-12-31"), ["2026-02-28"])
        self.assertEqual(self.days("2028-01-01", "2028-12-31"), ["2028-02-29"])

    def test_jumping_ahead_matches_walking_there(self):
        for repeat in ("daily", "weekly", "monthly", "yearly"):
            event = {"id": "x", **planner.clean_event({
                "title": "r", "all_day": True, "start": "2020-01-31",
                "end": "2020-02-03", "repeat": repeat})}
            walked = list(planner.occurrences(event, date(2020, 1, 31), date(2027, 6, 1)))
            low, high = date(2026, 2, 1), date(2027, 6, 1)
            jumped = [r["day"] for r in planner.occurrences(event, low, high)]
            self.assertEqual(jumped, [r["day"] for r in walked if r["end"] >= "2026-02-01"], repeat)

    def test_until_is_inclusive(self):
        self.store.save_event(self.event(repeat="daily", until="2026-12-23"))
        self.assertEqual(self.days("2026-12-01", "2026-12-31"),
                         ["2026-12-21", "2026-12-22", "2026-12-23"])

    def test_skipping_one_day_survives_an_edit(self):
        saved = self.store.save_event(self.event(repeat="daily", until="2026-12-23"))
        self.store.skip_event(saved["id"], "2026-12-22")
        self.store.save_event(self.event(title="Moved", repeat="daily", until="2026-12-23"), saved["id"])
        self.assertEqual(self.days("2026-12-01", "2026-12-31"), ["2026-12-21", "2026-12-23"])
        with self.assertRaises(ValueError):
            self.store.skip_event(saved["id"], "2026-12-30")

    def test_a_stale_event_edit_or_delete_is_refused(self):
        first = self.store.save_event(self.event())
        with mock.patch.object(planner, "_now", return_value="2099"):
            self.store.save_event(self.event(title="Newer"), first["id"], updated=first["updated"])
        for call in (lambda: self.store.save_event(self.event(title="Stale"), first["id"], updated=first["updated"]),
                     lambda: self.store.delete_event(first["id"], updated=first["updated"])):
            with self.assertRaises(PlannerConflict):
                call()
        self.assertEqual(self.store.event(first["id"])["title"], "Newer")
        note = self.store.save_note(title="t", body="one")
        self.store.save_note(note["id"], title="t", body="two", rev=note["rev"])
        with self.assertRaises(PlannerConflict):
            self.store.delete_note(note["id"], rev=note["rev"])
        self.assertEqual(self.store.note(note["id"])["body"], "two")

    def test_moving_an_event_to_another_month_leaves_one_copy(self):
        saved = self.store.save_event(self.event())
        self.store.save_event(self.event(start="2027-02-01T09:00", end="2027-02-01T10:00"), saved["id"])
        self.assertEqual(self.files(), ["calendar/2027-02.json"])
        self.assertEqual(self.days("2026-12-01", "2027-03-01"), ["2027-02-01"])

    def test_a_move_cut_short_shows_the_newer_copy_and_deletes_both(self):
        saved = self.store.save_event(self.event())
        old = (self.store.calendar_dir / "2026-12.json").read_text()
        self.store.save_event(self.event(start="2027-02-01T09:00", end="2027-02-01T10:00"), saved["id"])
        (self.store.calendar_dir / "2026-12.json").write_text(old.replace(saved["updated"], "2000"))
        self.assertEqual(self.days("2026-12-01", "2027-03-01"), ["2027-02-01"])
        self.store.delete_event(saved["id"])
        self.assertEqual(self.files(), [])

    def test_bad_input_is_refused(self):
        for fields in ({"title": " "}, {"start": "tomorrow"}, {"start": "2026-02-30T09:00"},
                       {"end": "2026-12-20T09:00"}, {"end": "2029-01-01T09:00"},
                       {"color": "red;}"}, {"repeat": "hourly"},
                       {"start": "0001-01-01T00:00", "end": "0001-01-01T00:00"},
                       {"repeat": "daily", "until": "2026-01-01"}, {"details": "x" * 9000}):
            with self.subTest(fields=fields), self.assertRaises(ValueError):
                self.store.save_event(self.event(**fields))
        for span in (("2026-01-01", "2028-01-01"), ("2026-02-01", "2026-01-01"), (None, None),
                     ("0001-01-01", "0001-01-02")):
            with self.subTest(span=span), self.assertRaises(ValueError):
                self.store.events(*span)
        self.assertEqual(self.files(), [])

    def test_a_broken_month_is_reported_and_never_overwritten(self):
        self.store.save_event(self.event())
        path = self.store.calendar_dir / "2026-12.json"
        path.write_text('{"events": [oops')
        found = self.store.events("2026-12-01", "2026-12-31")
        self.assertEqual((found["events"], len(found["problems"])), ([], 1))
        with self.assertRaises(PlannerUnreadable):
            self.store.save_event(self.event(title="new"))
        self.assertEqual(path.read_text(), '{"events": [oops')

    def test_a_flood_of_repeats_is_cut_off_and_says_so(self):
        with mock.patch.object(planner, "MAX_OCCURRENCES", 10):
            self.store.save_event(self.event(repeat="daily"))
            found = self.store.events("2026-12-21", "2027-03-01")
        self.assertEqual((len(found["events"]), found["truncated"]), (10, True))


class SealedTests(Base):
    def unlock(self):
        state_crypto.init_state_key(PASSWORD)
        state_crypto.unlock_state_key(PASSWORD)

    def raw(self):
        return b"".join(p.read_bytes() for p in self.store.root.rglob("*") if p.is_file())

    def test_unlocked_writes_are_sealed(self):
        self.unlock()
        note = self.store.save_note(title="Hidden title", body="hidden body")
        self.store.save_event(self.event(title="Hidden event"))
        self.assertTrue(all(name.endswith(".enc") for name in self.files()))
        self.assertNotIn(b"idden", self.raw())
        self.assertEqual(self.store.note(note["id"])["body"], "hidden body")
        self.assertEqual(self.days("2026-12-21", "2026-12-21"), ["2026-12-21"])

    def test_a_key_of_its_own_opens_only_that_store(self):
        """The phone's unlock (ADR-0035): one store gets the key, the session stays locked."""
        state_crypto.init_state_key("correct horse battery")
        raw = state_crypto.unlock_state_key("correct horse battery")
        state_crypto.lock_state()
        given = [None]
        phone, desktop = PlannerStore(key=lambda: given[0]), PlannerStore()
        with self.assertRaises(PlannerLocked):
            phone.notes(None)
        given[0] = raw
        phone.save_note(None, title="From the phone", body="sealed text", tags=[], pinned=False, rev=None)
        self.assertEqual(len(phone.notes(None)["notes"]), 1)
        with self.assertRaises(PlannerLocked):
            desktop.notes(None)
        self.assertIsNone(state_crypto.load_runtime_key())
        self.assertFalse([p for p in phone.root.rglob("*") if p.is_file() and b"sealed text" in p.read_bytes()])

    def test_locked_refuses_everything(self):
        note = self.store.save_note(title="t", body="plaintext from before")
        self.unlock()
        state_crypto.lock_state()
        for call in (lambda: self.store.notes(), lambda: self.store.note(note["id"]),
                     lambda: self.store.events("2026-12-01", "2026-12-31"),
                     lambda: self.store.save_note(title="x"),
                     lambda: self.store.save_event(self.event()),
                     lambda: self.store.delete_note(note["id"])):
            with self.assertRaises(PlannerLocked):
                call()
        view = self.store.overview("2026-12-21")
        self.assertTrue(view["locked"])
        self.assertNotIn("notes", view)

    def test_editing_an_old_plaintext_note_replaces_it_with_a_sealed_one(self):
        note = self.store.save_note(title="t", body="old words")
        self.unlock()
        self.store.save_note(note["id"], title="t", body="new words", rev=note["rev"])
        self.assertEqual(self.files(), [f"notes/{note['id']}.md.enc"])
        self.assertNotIn(b"words", self.raw())

    def test_migrate_dry_run_apply_and_rollback(self):
        note = self.store.save_note(title="t", body="words")
        self.store.save_event(self.event())
        plain = self.files()
        self.unlock()
        self.assertEqual(self.store.migrate()["files"], 2)
        self.assertEqual(self.files(), plain)
        self.assertEqual(self.store.migrate(apply=True)["files"], 2)
        self.assertEqual(self.files(), [name + ".enc" for name in plain])
        self.assertEqual(self.store.migrate(apply=True)["files"], 0)
        self.assertEqual(self.store.migrate(apply=True, rollback=True)["files"], 2)
        self.assertEqual(self.files(), plain)
        self.assertEqual(self.store.note(note["id"])["body"], "words")

    def test_migrate_finishes_an_interrupted_run(self):
        note = self.store.save_note(title="t", body="words")
        self.unlock()
        base = self.store.notes_dir / f"{note['id']}.md"
        state_crypto.encrypt_file(base, state_crypto.load_runtime_key())
        self.store.migrate(apply=True)
        self.assertEqual(self.files(), [f"notes/{note['id']}.md.enc"])

    def test_a_tampered_file_is_reported_and_kept(self):
        self.unlock()
        note = self.store.save_note(title="t", body="words")
        path = self.store.notes_dir / f"{note['id']}.md.enc"
        sealed = path.read_bytes()
        broken = sealed[:-1] + bytes([sealed[-1] ^ 1])
        path.write_bytes(broken)
        with self.assertRaises(PlannerUnreadable):
            self.store.note(note["id"])
        with self.assertRaises(PlannerUnreadable):
            self.store.save_note(note["id"], title="t", body="x", rev=note["rev"])
        self.assertEqual(path.read_bytes(), broken)


class GatewayTests(Base):
    def setUp(self):
        super().setUp()
        self.host = SessionHost(FakeSession(), EventHub())
        self.addCleanup(self.host.close)

    def run_command(self, kind, **data):
        return dispatch_command(self.host, {"type": kind, **data})

    def test_commands_are_allowlisted_and_work_end_to_end(self):
        self.assertEqual(len([c for c in ALLOWED_COMMANDS if c.startswith("planner_")]), 8)
        event = self.run_command("planner_event_save", event=self.event(repeat="daily"))["event"]
        self.run_command("planner_event_skip", id=event["id"], day="2026-12-22")
        rows = self.run_command("planner_events", start="2026-12-21", end="2026-12-23")["events"]
        self.assertEqual([r["day"] for r in rows], ["2026-12-21", "2026-12-23"])
        note = self.run_command("planner_note_save", title="n", body="b", tags=["x"])["note"]
        self.assertEqual(self.run_command("planner_note", id=note["id"])["note"]["body"], "b")
        self.assertEqual(len(self.run_command("planner_notes", query="b")["notes"]), 1)
        view = self.run_command("planner_overview", today="2026-12-21")
        self.assertEqual((view["notes"], view["tags"], view["encrypted"]),
                         (1, [{"tag": "x", "count": 1}], False))

    def test_delete_needs_confirmation(self):
        note = self.run_command("planner_note_save", title="n")["note"]
        event = self.run_command("planner_event_save", event=self.event())["event"]
        for what, item in (("planner_note", note), ("planner_event", event)):
            with self.assertRaises(ValueError):
                self.run_command("data_delete", what=what, id=item["id"])
            self.assertTrue(self.run_command("data_delete", what=what, id=item["id"], confirm=True)["deleted"])
        self.assertEqual(self.files(), [])

    def test_locked_reads_say_locked_not_empty(self):
        state_crypto.init_state_key(PASSWORD)
        for kind, data in (("planner_overview", {"today": "2026-12-21"}), ("planner_notes", {}),
                           ("planner_events", {"start": "2026-12-01", "end": "2026-12-31"})):
            view = self.run_command(kind, **data)
            self.assertTrue(view["locked"], kind)
            self.assertNotIn("events", view)
        with self.assertRaises(PlannerLocked):
            self.run_command("planner_note_save", title="n")

    def test_nothing_reaches_the_egress_ledger_or_the_event_stream(self):
        seen = self.host.hub.subscribe()
        self.run_command("planner_note_save", title="n", body="private words")
        self.run_command("planner_event_save", event=self.event())
        self.assertTrue(seen.empty())
        self.assertEqual(egress.summary(days=1)["count"], 0)


if __name__ == "__main__":
    unittest.main()
