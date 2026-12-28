"""Tests for desk/waybar_cerys.py — pure rendering/status logic; no real brain calls or desktop actions."""
import unittest
from unittest import mock

import waybar_cerys as wb


class RenderTest(unittest.TestCase):
    def test_off(self):
        p = wb.render({"up": False, "error": "can't reach the brain"})
        self.assertIn("off", p["class"])
        self.assertIn("off", p["text"].lower())
        self.assertIn("unreachable", p["tooltip"])

    def test_awake_with_pending_and_jobs(self):
        p = wb.render({"up": True, "engine": "awake", "model": "qwen3:14b", "pending": 2, "jobs": 1,
                       "wake": True, "voice": False})
        self.assertIn("awake", p["class"])
        self.assertIn("pending", p["class"])
        self.assertIn("busy", p["class"])
        self.assertIn("?2", p["text"])
        self.assertIn("⚙1", p["text"])
        self.assertIn("awake (loaded)", p["tooltip"])
        self.assertIn("Wake word: listening", p["tooltip"])
        self.assertIn("Pending confirmations: 2", p["tooltip"])

    def test_asleep_and_voice(self):
        p = wb.render({"up": True, "engine": "asleep", "model": "", "pending": 0, "jobs": 0,
                       "wake": False, "voice": True})
        self.assertIn("asleep", p["class"])
        self.assertIn("voice", p["class"])
        self.assertIn("●", p["text"])
        self.assertIn("Wake word: inactive", p["tooltip"])
        self.assertIn("Voice mode: mic live", p["tooltip"])

    def test_collect_counts_only_status_fields(self):
        responses = {
            ("GET", "/api/health"): {"ok": True},
            ("GET", "/api/model"): {"loaded": True, "name": "m"},
            ("GET", "/api/pending"): {"items": [
                {"id": 1, "status": "pending", "summary": "secret words"},
                {"id": 2, "status": "done", "summary": "x"}]},
            ("GET", "/api/jobs"): {"items": [{"id": 1, "status": "running"}, {"id": 2, "status": "done"}]},
        }
        with mock.patch.object(wb, "api", side_effect=lambda m, p, **k: responses[(m, p)]), \
             mock.patch.object(wb, "_wake_active", return_value=True), \
             mock.patch.object(wb, "_voice_live", return_value=False):
            s = wb.collect()
        self.assertTrue(s["up"])
        self.assertEqual(s["engine"], "awake")
        self.assertEqual(s["pending"], 1)
        self.assertEqual(s["jobs"], 1)
        out = wb.render(s)
        self.assertNotIn("secret words", out["tooltip"])


class ActionTest(unittest.TestCase):
    def test_open_focuses_with_lua_dispatch(self):
        with mock.patch.object(wb, "_hypr_clients",
                               return_value=[{"class": "cerys-cockpit", "title": "Cerys Desktop", "address": "0xabc"}]), \
             mock.patch.object(wb.subprocess, "run") as run:
            wb.action_open()
        run.assert_called_once()
        argv = run.call_args[0][0]
        self.assertEqual(argv[:2], ["hyprctl", "dispatch"])
        self.assertIn("hl.dsp.focus", argv[2])
        self.assertIn("address:0xabc", argv[2])


if __name__ == "__main__":
    unittest.main()
