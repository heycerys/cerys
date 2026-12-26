"""P2.13 — task tracker, model-callable plan mode, local reminders."""

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

import cerys
import cerys_ui as ui
import safety
import schedules
import tasks
import tools


class TasksTest(unittest.TestCase):
    def setUp(self):
        tasks.reset()

    def tearDown(self):
        tasks.reset()

    def test_create_ids_deps_update_get_list(self):
        out = tools.task_create("Write parser", "handle edge cases")
        self.assertIn("Created task T1: Write parser", out)
        out = tools.task_create("Write tests", depends_on="T1")
        self.assertIn("Created task T2: Write tests (depends on T1)", out)
        self.assertIn("Created task T3", tools.task_create("Ship"))
        self.assertIn("T1 [pending] Write parser", tools.task_list())
        self.assertIn("T2 [pending] Write tests [blocked by T1]", tools.task_list())
        self.assertEqual(tools.task_get("2"), "T2 [pending] Write tests\ndepends on: T1 (pending)\nblocked by: T1")
        self.assertIn("blocks: T2", tools.task_get("T1"))
        out = tools.task_update("T1", status="in_progress")
        self.assertIn("Updated task T1 (status=in_progress)", out)
        out = tools.task_update("1", status="done", title="Parser done", details="shipped")
        self.assertIn("title", out)
        self.assertIn("details", out)
        self.assertEqual(tools.task_list("pending"), "T2 [pending] Write tests [deps T1]\nT3 [pending] Ship")
        self.assertIn("T1 [done] Parser done", tools.task_list("done"))
        # dependencies can be added and removed; cycles are refused
        self.assertIn("Updated task T3", tools.task_update("T3", add_depends_on="T2"))
        self.assertIn("[blocked by T2]", tools.task_list())
        self.assertIn("cycle", tools.task_update("T1", add_depends_on="T3"))
        self.assertIn("Updated task T3 (dependencies)", tools.task_update("T3", remove_depends_on="T2"))
        self.assertIn("T3 [pending] Ship", tools.task_list())
        self.assertNotIn("[deps T2]", tools.task_list())
        self.assertIn("unknown task id", tools.task_get("T9"))
        self.assertTrue(tools.task_create("").startswith("Error:"))
        self.assertTrue(tools.task_create("x", depends_on="T9").startswith("Error:"))
        self.assertTrue(tools.task_update("T1", status="nope").startswith("Error:"))
        self.assertTrue(tools.task_update("T1", add_depends_on="T1").startswith("Error:"))

    def test_cancel_list_filters_redaction_and_cap(self):
        tools.task_create("one")
        self.assertIn("Updated task T1", tools.task_update("T1", status="cancelled"))
        self.assertIn("T1 [cancelled] one", tools.task_list("cancelled"))
        self.assertEqual(tools.task_list("done"), "No tasks. (filter: done)")
        self.assertTrue(tools.task_list("bogus").startswith("Error:"))
        out = tools.task_create("API_KEY = supersecret123456")
        self.assertNotIn("supersecret123456", out)
        self.assertIn("[REDACTED:secret]", out)
        old = tasks.MAX_TASKS
        try:
            tasks.MAX_TASKS = 3
            tools.task_create("a")
            self.assertIn("task limit", tools.task_create("b"))
        finally:
            tasks.MAX_TASKS = old

    def test_lazy_import(self):
        env = dict(os.environ)
        env.update({"CERYS_ENGINE_CONFIG": str(Path(tempfile.gettempdir()) / "no-engine.json")})
        script = ("import sys; sys.path.insert(0, %r); import tools; "
                  "print('tasks' in sys.modules, 'schedules' in sys.modules)") % str(
                      Path(tools.__file__).resolve().parent)
        r = subprocess.run([sys.executable, "-c", script], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False False")

    def test_safety_classification(self):
        for name in ("task_create", "task_update", "task_list", "task_get",
                     "enter_plan_mode", "exit_plan_mode", "list_reminders"):
            self.assertIn(name, safety.NEUTRAL_TOOLS)
        for name in ("set_reminder", "cancel_reminder"):
            self.assertIn(name, safety.LOCAL_WRITE_TOOLS)
        self.assertIn("set_reminder", tools.TOOLS)
        self.assertIn("task_create", tools.TOOLS)


class PlanModeToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self._saved = {
            "mode": cerys.MODE, "noninteractive": cerys.NONINTERACTIVE,
            "confirm": cerys._confirm, "rail": cerys.RAIL,
            "safety": cerys._safety, "project": tools.PROJECT_DIR,
        }
        cerys._set_mode("chat", quiet=True)
        cerys.NONINTERACTIVE = False
        cerys.RAIL = ui.Rail(out=io.StringIO())
        cerys._safety = safety.Safety([self.root], trust=True)
        tools.PROJECT_DIR = str(self.root)

    def tearDown(self):
        cerys._set_mode(self._saved["mode"] or "chat", quiet=True)
        cerys.NONINTERACTIVE = self._saved["noninteractive"]
        cerys._confirm = self._saved["confirm"]
        cerys.RAIL = self._saved["rail"]
        cerys._safety = self._saved["safety"]
        tools.PROJECT_DIR = self._saved["project"]
        self.tmp.cleanup()

    def test_enter_and_exit_require_user_approval(self):
        out = tools.enter_plan_mode("investigate bug")
        self.assertIn("Switched to PLAN MODE", out)
        self.assertEqual(cerys.MODE, "plan")
        self.assertIn("Already in PLAN MODE", tools.enter_plan_mode())
        seen = []

        def deny(question):
            seen.append(question)
            return False

        cerys._confirm = deny
        out = tools.exit_plan_mode("1. fix it")
        self.assertIn("not approved", out)
        self.assertEqual(cerys.MODE, "plan")
        self.assertIn("fix it", seen[-1])

        cerys._confirm = lambda q: True
        out = tools.exit_plan_mode("1. fix it")
        self.assertIn("BUILD MODE", out)
        self.assertEqual(cerys.MODE, "build")
        self.assertIn("Not in plan mode", tools.exit_plan_mode())

    def test_headless_refuses_exit_and_safety_allows_tool_in_plan(self):
        tools.enter_plan_mode()
        cerys.NONINTERACTIVE = True
        out = tools.exit_plan_mode()
        self.assertIn("cannot ask", out)
        self.assertEqual(cerys.MODE, "plan")
        # safety: plan mode allows the mode tools so exit_plan_mode can run, while writes stay blocked
        s = safety.Safety([self.root], trust=True)
        self.assertEqual(s.check("plan", "exit_plan_mode", {})[0], "allow")
        self.assertEqual(s.check("plan", "enter_plan_mode", {})[0], "allow")
        self.assertEqual(s.check("plan", "write_file", {"path": str(self.root / "x")})[0], "blocked")


class RemindersTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.cfg = self.base / "cfg"
        self.cfg.mkdir(mode=0o700)
        self._env = {k: os.environ.get(k) for k in ("CERYS_DESK_CONFIG_DIR", "CERYS_REMINDERS_FILE")}
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(self.cfg)
        os.environ.pop("CERYS_REMINDERS_FILE", None)

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_parse_when_variants(self):
        now = datetime(2026, 12, 20, 9, 0, tzinfo=datetime.now().astimezone().tzinfo)
        iso = schedules.parse_when("2026-12-20T10:30:00+00:00", now)
        self.assertAlmostEqual(iso, datetime(2026, 12, 20, 10, 30, tzinfo=timezone.utc).timestamp(), places=0)
        rel = schedules.parse_when("in 10 minutes", now)
        self.assertAlmostEqual(rel, now.timestamp() + 600, places=3)
        tomorrow = schedules.parse_when("tomorrow at 7:30 pm", now)
        t = datetime.fromtimestamp(tomorrow, tz=now.tzinfo)
        self.assertEqual((t.hour, t.minute), (19, 30))
        self.assertEqual(t.date(), (now + timedelta(days=1)).date())
        at8 = schedules.parse_when("at 8am", now)
        self.assertEqual(datetime.fromtimestamp(at8, tz=now.tzinfo).hour, 8)
        for bad in ("", "whenever", "not a time"):
            with self.assertRaises(schedules.ScheduleError):
                schedules.parse_when(bad, now)

    def test_create_list_cancel_owner_only_and_privacy(self):
        out = tools.set_reminder("stretch", "in 10 minutes")
        self.assertIn("Reminder #1 set for", out)
        out = tools.set_reminder("API_KEY = supersecret123456", "tomorrow at 7:30 pm", kind="alarm")  # check_private: ok (fake key: tests redaction)
        self.assertIn("Reminder #2 set for", out)
        self.assertNotIn("supersecret123456", out)
        path = schedules.store_path()
        self.assertTrue(path.is_file())
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        self.assertNotIn("supersecret123456", path.read_text())
        listing = tools.list_reminders()
        self.assertIn("#1 reminder due", listing)
        self.assertIn("stretch", listing)
        self.assertIn("#2 alarm due", listing)
        self.assertIn("REDACTED", listing)
        self.assertTrue(tools.cancel_reminder(1).startswith("Reminder #1 cancelled"))
        self.assertTrue(tools.cancel_reminder(1).startswith("Error:"))
        self.assertNotIn("stretch", tools.list_reminders())
        self.assertTrue(tools.set_reminder("x", "in the past").startswith("Error:"))
        self.assertTrue(tools.set_reminder("x", "2000-01-01T00:00:00+00:00").startswith("Error:"))
        self.assertNotIn("Error:", tools.set_reminder("x", "in 10 minutes", kind="bogus"))
        self.assertTrue(tools.set_reminder("", "in 10 minutes").startswith("Error:"))
        self.assertTrue(tools.list_reminders())  # invalid kind falls back to reminder
        # cap live reminders
        old = schedules.MAX_REMINDERS
        try:
            schedules.MAX_REMINDERS = 2
            tools.cancel_reminder(2)
            tools.set_reminder("a", "in 5 minutes")
            tools.set_reminder("b", "in 6 minutes")
            self.assertIn("upcoming reminders", tools.set_reminder("c", "in 7 minutes"))
        finally:
            schedules.MAX_REMINDERS = old

    def test_due_notices_deliver_once_and_prune(self):
        with mock.patch.object(schedules, "parse_when", return_value=time.time() + 100):
            schedules.create("future thing", "any")
        data = schedules._load()
        data["reminders"].append({"id": 50, "text": "now thing", "due": time.time() - 5,
                                  "kind": "reminder", "created": time.time() - 10,
                                  "notified": False})
        schedules._save(data)
        due = schedules.due_notices()
        self.assertEqual([r["text"] for r in due], ["now thing"])
        self.assertEqual(schedules.due_notices(), [])
        self.assertNotIn("now thing", tools.list_reminders())
        self.assertIn("future thing", tools.list_reminders())
        # old notified rows are pruned on save
        data = schedules._load()
        data["reminders"].append({"id": 51, "text": "old", "due": time.time() - 30 * 86400,
                                  "kind": "reminder", "created": time.time() - 30 * 86400,
                                  "notified": True})
        schedules._save(data)
        self.assertNotIn("old", [r["text"] for r in schedules._load()["reminders"]])

    def test_symlinked_file_refused_and_bad_json_soft(self):
        path = schedules.store_path()
        target = self.base / "real.json"
        target.write_text("{}")
        path.symlink_to(target)
        self.assertTrue(tools.set_reminder("x", "in 10 minutes").startswith("Error:"))
        path.unlink()
        path.write_text("not json")
        self.assertEqual(tools.list_reminders(), "No upcoming reminders.")

    def test_cerys_turn_surfaces_due_reminders_once(self):
        now = time.time()
        schedules._save({"next_id": 2, "reminders": [
            {"id": 1, "text": "drink water", "due": now - 1, "kind": "reminder",
             "created": now - 2, "notified": False}]})
        said = []
        with mock.patch.object(cerys, "_say", side_effect=lambda text: said.append(text)):
            cerys._show_due_reminders()
            cerys._show_due_reminders()
        self.assertEqual(len(said), 1)
        self.assertIn("drink water", said[0])
        # chat() calls the surfacing hook each turn
        with mock.patch.object(cerys, "_show_due_reminders") as show, \
             mock.patch.object(cerys, "_agent_loop", return_value="ok"), \
             mock.patch.object(cerys, "RAIL", ui.Rail(out=io.StringIO())):
            old_mode = cerys.MODE
            cerys._set_mode("chat", quiet=True)
            try:
                self.assertEqual(cerys.chat("hi", ""), "ok")
            finally:
                cerys._set_mode(old_mode, quiet=True)
        show.assert_called_once()


if __name__ == "__main__":
    unittest.main()
