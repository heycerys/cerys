"""Cerys's Telegram in the cockpit's Settings (ADR-0040). The brain is a stand-in; the real thing is tested in Cerys's scripts/test_telegram.py."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.cockpit.gateway import ALLOWED_COMMANDS, EventHub, FakeSession, SessionHost, dispatch_command  # noqa: E402
from apps.cockpit.telegram_control import TelegramControl  # noqa: E402

STATE = {"state": "connected", "error": "", "bot": "her_bot", "paired": True, "enabled": True, "notices": True, "strangers": 0}


class BrainError(RuntimeError):
    pass


class TelegramTest(unittest.TestCase):
    def setUp(self):
        self.asked, self.answer = [], dict(STATE)
        self.host = SessionHost(FakeSession(), EventHub())
        self.addCleanup(self.host.close)
        self.brain = SimpleNamespace(_module=lambda: SimpleNamespace(BrainError=BrainError), _client=lambda: SimpleNamespace(request=self._request), error="")
        self.demo, self.host.telegram = self.host.telegram, TelegramControl(self.brain)

    def _request(self, method, path, body=None, timeout=10.0):
        self.asked.append((method, path, body))
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer

    def run_command(self, kind, **fields):
        self.assertIn(kind, ALLOWED_COMMANDS)
        return dispatch_command(self.host, {"type": kind, **fields})

    def test_only_known_fields_are_passed_on(self):
        self.answer = {**STATE, "token": "123:secret", "owner": 42}
        for kind in ("telegram_get", "telegram_set"):
            info = self.run_command(kind, enabled=True)
            self.assertTrue(info["available"])
            self.assertNotIn("secret", str(info))
            self.assertNotIn("42", str(info))

    def test_what_reaches_the_brain(self):
        self.run_command("telegram_set", notices=False, surprise=1)
        self.run_command("telegram_bot", token="  123:abc ")
        self.run_command("telegram_unpair", confirm=True)
        self.run_command("telegram_remove", confirm=True)
        self.run_command("telegram_test")
        self.assertEqual(self.asked, [("PUT", "/api/telegram", {"notices": False}), ("PUT", "/api/telegram/bot", {"token": "123:abc"}),
                                      ("DELETE", "/api/telegram/pair", None), ("DELETE", "/api/telegram/bot", None), ("POST", "/api/telegram/test", None)])

    def test_nothing_happens_by_mistake(self):
        for kind, fields in (("telegram_unpair", {}), ("telegram_remove", {"confirm": "yes"}), ("telegram_set", {}), ("telegram_set", {"enabled": 1}),
                             ("telegram_bot", {"token": ""}), ("telegram_bot", {"token": 5}), ("telegram_bot", {"token": "x" * 300})):
            with self.subTest(kind), self.assertRaises(ValueError) as caught:
                self.run_command(kind, **fields)
            self.assertNotIn("xxx", str(caught.exception))
        self.assertEqual(self.asked, [])

    def test_the_link(self):
        self.answer = {**STATE, "state": "pairing", "link": "https://t.me/her_bot?start=abc", "minutes": 10}
        self.assertEqual(self.run_command("telegram_pair")["link"], "https://t.me/her_bot?start=abc")
        self.answer["link"] = "javascript:alert(1)"
        with self.assertRaises(ValueError):
            self.run_command("telegram_pair")

    def test_a_brain_that_is_away_or_old_says_so(self):
        self.answer = BrainError("can't reach the brain (ConnectError)")
        self.assertIn("can't reach", self.run_command("telegram_get")["error"])
        self.answer = BrainError("Not Found")
        self.assertIn("too old", self.run_command("telegram_get")["error"])
        self.brain._module = lambda: None
        self.assertFalse(self.run_command("telegram_get")["available"])

    def test_the_demo_asks_nobody(self):
        self.host.telegram = self.demo
        self.assertEqual(self.run_command("telegram_get")["state"], "no_bot")
        self.run_command("telegram_bot", token="123:abc")
        self.assertIn("t.me", self.run_command("telegram_pair")["link"])
        self.assertEqual(self.run_command("telegram_get")["state"], "connected")
        self.assertEqual(self.asked, [])


if __name__ == "__main__":
    unittest.main()
