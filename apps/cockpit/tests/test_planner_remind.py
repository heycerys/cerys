"""Event reminders (shared/planner_remind.py, ADR-0033). systemctl and notify-send are always stand-ins here."""

from __future__ import annotations

import json
import os
import time
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from apps.cockpit.gateway import EventHub, FakeSession, SessionHost, dispatch_command
from apps.cockpit.tests.test_planner import Base, PASSWORD, mode
from shared import planner_remind as remind
from shared import state_crypto
from shared.planner import clean_event, reminder_time

FAKE = '#!/bin/sh\nfor a in "$@"; do printf "%s|" "$a"; done >> "$FAKE_LOG"\necho >> "$FAKE_LOG"\nexit ${FAKE_EXIT:-0}\n'


class RemindBase(Base):
    def setUp(self):
        super().setUp()
        bin_dir = self.work / "bin"
        bin_dir.mkdir()
        for name in ("systemctl", "notify-send"):
            (bin_dir / name).write_text(FAKE)
            (bin_dir / name).chmod(0o755)
        os.environ.update(PATH=f"{bin_dir}:/usr/bin:/bin", FAKE_LOG=str(self.work / "log"),
                          XDG_CONFIG_HOME=str(self.work / "config"))
        self.zone("UTC")
        self.shown = []

    def zone(self, name):
        os.environ["TZ"] = name
        time.tzset()
        self.addCleanup(time.tzset)

    def at(self, stamp):
        return datetime.fromisoformat(stamp).astimezone()

    def save(self, *, written="2026-01-01T00:00:00+00:00", event_id="", **fields):
        with mock.patch("shared.planner._now", lambda: written):
            return self.store.save_event(self.event(**fields), event_id)

    def run_at(self, stamp, ok=True):
        before = len(self.shown)
        remind.run(self.at(stamp), store=self.store,
                   notify=lambda title, body: ok and (self.shown.append((title, body)) or True))
        return self.shown[before:]

    def ring(self, start, end):
        """The minutes in start..end at which something is shown, with the timer running throughout."""
        rang, moment = [], self.at(start)
        while moment <= self.at(end):
            found = remind.run(moment, store=self.store, notify=lambda *_: True)
            rang += [moment.astimezone().strftime("%m-%d %H:%M")] * found
            moment = (moment.astimezone(timezone.utc) + timedelta(minutes=1)).astimezone()
        return rang


class FieldTest(RemindBase):
    def test_old_events_load_and_wrong_reminders_are_refused(self):
        self.assertEqual(clean_event(self.event())["remind"], "none")
        for good, all_day in (("at start", False), ("1 day", False), ("same day 09:00", True), ("day before 18:00", True)):
            days = {"start": "2026-12-21", "end": "2026-12-21"} if all_day else {}
            self.assertEqual(clean_event(self.event(remind=good, all_day=all_day, **days))["remind"], good)
        for bad, all_day in (("7 minutes", False), ("same day 09:00", False), ("5 minutes", True), ("same day 25:00", True)):
            days = {"start": "2026-12-21", "end": "2026-12-21"} if all_day else {}
            with self.assertRaises(ValueError):
                clean_event(self.event(remind=bad, all_day=all_day, **days))

    def test_when_it_is_due(self):
        def due(**fields):
            return reminder_time(clean_event(self.event(**fields))).strftime("%m-%d %H:%M")
        day = {"all_day": True, "start": "2026-12-21", "end": "2026-12-22"}
        self.assertEqual(due(remind="at start"), "12-21 09:00")
        self.assertEqual(due(remind="1 hour"), "12-21 08:00")
        self.assertEqual(due(remind="1 day"), "12-20 09:00")
        self.assertEqual(due(remind="same day 07:30", **day), "12-21 07:30")
        self.assertEqual(due(remind="day before 18:00", **day), "12-20 18:00")

    def test_clock_changes(self):
        self.zone("America/New_York")
        # 02:00 became 03:00 on 2027-03-14: an hour before 03:30 is 01:30, and a day before keeps the wall time.
        self.save(start="2027-03-14T03:30", end="2027-03-14T04:00", remind="1 hour")
        self.save(start="2027-03-14T09:00", end="2027-03-14T10:00", remind="1 day")
        self.assertEqual(self.ring("2027-03-13 08:55", "2027-03-13 09:05"), ["03-13 09:00"])
        self.assertEqual(self.ring("2027-03-14 00:50", "2027-03-14 05:00"), ["03-14 01:30"])
        # 01:00-02:00 happened twice on 2026-11-01: a daily 01:30 rings once.
        self.save(start="2026-10-30T01:30", end="2026-10-30T02:00", repeat="daily", until="2026-11-02", remind="at start")
        (self.store.root / ".reminders.json").unlink()
        self.assertEqual(self.ring("2026-10-31 23:00", "2026-11-01 04:00"), ["11-01 01:30"])


class RunTest(RemindBase):
    def test_fires_once_with_the_title(self):
        self.save(remind="10 minutes")
        self.assertEqual(self.ring("2026-12-21 08:00", "2026-12-21 11:00"), ["12-21 08:50"])
        (self.store.root / ".reminders.json").unlink()
        self.assertEqual(self.run_at("2026-12-21 08:50"), [("Dentist", "Today 09:00")])
        self.assertEqual(self.run_at("2026-12-21 08:50"), [])

    def test_skipped_moved_and_deleted_events_stay_quiet(self):
        daily = self.save(repeat="daily", remind="at start")
        with mock.patch("shared.planner._now", lambda: "2026-01-01T00:00:00+00:00"):      # the test's own clock, as in save()
            self.store.skip_event(daily["id"], "2026-12-22")
        self.assertEqual(self.ring("2026-12-22 08:55", "2026-12-22 09:05"), [])
        self.assertEqual(self.ring("2026-12-23 08:55", "2026-12-23 09:05"), ["12-23 09:00"])
        moved = self.save(title="Moved", start="2026-12-24T12:00", end="2026-12-24T13:00", remind="at start")
        self.save(event_id=moved["id"], title="Moved", start="2026-12-24T15:00", end="2026-12-24T16:00", remind="at start")
        self.assertEqual(self.ring("2026-12-24 11:55", "2026-12-24 12:05"), [])
        self.assertEqual(self.ring("2026-12-24 14:55", "2026-12-24 15:05"), ["12-24 15:00"])
        self.store.delete_event(daily["id"])
        self.assertEqual(self.ring("2026-12-25 08:55", "2026-12-25 09:05"), [])

    def test_after_a_sleep_only_the_last_hour(self):
        self.save(title="Old", start="2026-12-21T07:00", end="2026-12-21T07:30", remind="at start")
        self.save(title="Recent", start="2026-12-21T08:40", end="2026-12-21T09:30", remind="at start")
        self.assertEqual([t for t, _ in self.run_at("2026-12-21 09:10")], ["Recent"])

    def test_an_event_added_late_does_not_ring(self):
        self.save(written="2026-12-21T09:20:00+00:00", remind="at start")
        self.assertEqual(self.run_at("2026-12-21 09:21"), [])

    def test_a_failed_notification_is_tried_again(self):
        self.save(title="A", remind="at start")
        self.save(title="B", remind="at start")
        self.assertEqual(self.run_at("2026-12-21 09:00", ok=False), [])
        calls = []
        remind.run(self.at("2026-12-21 09:01"), store=self.store, notify=lambda t, b: calls.append(t) or len(calls) < 2)
        self.assertEqual(sorted(t for t, _ in self.run_at("2026-12-21 09:02")), ["A", "B"])
        self.assertEqual(self.run_at("2026-12-21 09:03"), [])

    def test_locked_says_so_once_and_catches_up(self):
        state_crypto.init_state_key(PASSWORD)
        state_crypto.unlock_state_key(PASSWORD)
        self.save(remind="at start")
        state_crypto.lock_state()
        self.assertEqual([t for t, _ in self.run_at("2026-12-21 08:58")], [remind.PAUSED])
        self.assertEqual(self.run_at("2026-12-21 08:59") + self.run_at("2026-12-21 09:01"), [])
        state_crypto.unlock_state_key(PASSWORD)
        self.assertEqual([t for t, _ in self.run_at("2026-12-21 09:05")], ["Dentist"])
        state_crypto.lock_state()
        self.assertEqual([t for t, _ in self.run_at("2026-12-21 09:06")], [remind.PAUSED])


class PrivacyTest(RemindBase):
    def test_hidden_titles_stay_hidden_everywhere(self):
        self.save(title="Oncologist", location="Ward 4", remind="at start")
        remind.configure(titles=False)
        self.assertEqual(self.run_at("2026-12-21 09:00"), [(remind.HIDDEN, "")])
        remind.configure(on=True)
        remind.configure(on=False)
        self.assertFalse(remind.status()["titles"], "turning reminders off and on keeps titles hidden")
        settings = self.store.root / ".reminders.json"
        self.assertEqual(mode(settings), 0o600)
        self.assertEqual(set(json.loads(settings.read_text())), {"titles", "last", "paused"})
        settings.write_text("{damaged")
        self.assertFalse(remind.status()["titles"], "damaged settings never start showing titles")

    def test_a_title_is_never_an_option(self):
        self.assertTrue(remind._notify("--help", "x"))
        self.assertIn("|--|--help|x|", (self.work / "log").read_text())


class SwitchTest(RemindBase):
    def units(self):
        folder = self.work / "config" / "systemd" / "user"
        return sorted(p.name for p in folder.glob("*")) if folder.exists() else []

    def test_off_by_default_and_one_command_removes_it(self):
        self.assertFalse(remind.status()["on"])
        self.assertEqual(self.units(), [])
        self.assertEqual(remind.main(["reminders", "on"]), 0)
        self.assertEqual(self.units(), [f"{remind.UNIT}.service", f"{remind.UNIT}.timer"])
        service = (self.work / "config/systemd/user" / f"{remind.UNIT}.service").read_text()
        self.assertIn(f'ExecStart="{remind.CERYS_APP}" planner remind', service)
        self.assertIn(f'Environment="XDG_STATE_HOME={self.work / "state"}"', service)
        self.assertEqual(remind.main(["reminders", "off"]), 0)
        self.assertEqual(self.units(), [])
        log = (self.work / "log").read_text()
        self.assertIn(f"--user|enable|--now|{remind.UNIT}.timer|", log)
        self.assertIn(f"--user|disable|--now|{remind.UNIT}.timer|", log)
        self.assertEqual(remind.main(["reminders", "off"]), 0)

    def test_a_refusal_leaves_nothing_behind(self):
        os.environ["FAKE_EXIT"] = "1"
        with self.assertRaises(ValueError):
            remind.configure(on=True)
        self.assertEqual(self.units(), [])

    def test_the_typed_command(self):
        host = SessionHost(FakeSession(), EventHub(), planner=self.store)
        self.addCleanup(host.close)
        ask = lambda **data: dispatch_command(host, {"type": "planner_reminders", **data})["reminders"]
        self.assertEqual(ask(), {"on": False, "titles": True, "available": True})
        self.assertTrue(ask(on=True)["on"])
        self.assertFalse(ask(titles=False)["titles"])
        self.assertFalse(ask(on=False)["on"])
        with self.assertRaises(ValueError):
            ask(on="yes")
        view = dispatch_command(host, {"type": "planner_overview", "today": "2026-12-21"})
        self.assertEqual(view["reminders"]["titles"], False)


if __name__ == "__main__":
    unittest.main()
