"""How free she is, in Settings: what a page may send, and what needs a yes."""

from __future__ import annotations

import json
import unittest

from apps.cockpit.freedom_control import FIELDS, FreedomControl
from apps.cockpit.gateway import ALLOWED_COMMANDS, EventHub, FakeSession, SessionHost, dispatch_command


class Menu:
    def __init__(self):
        self.calls = []

    def view(self):
        return {**{k: k for k in FIELDS}, "path": "somebody"}

    def __getattr__(self, verb):
        return lambda *args: self.calls.append((verb, *args))


class FreedomPage(unittest.TestCase):
    def setUp(self):
        self.host, self.menu = SessionHost(FakeSession(), EventHub()), Menu()
        self.addCleanup(self.host.close)
        self.demo, self.host.freedom = self.host.freedom, FreedomControl(link=self.menu)

    def call(self, command, /, **fields):
        self.assertIn(command, ALLOWED_COMMANDS)
        return dispatch_command(self.host, {"type": command, **fields})

    def test_only_what_the_page_shows(self):
        shown = self.call("freedom_get")
        self.assertEqual(set(shown), {"available", "error", *FIELDS})
        self.assertNotIn("somebody", json.dumps(shown))

    def test_only_true_is_a_yes(self):
        for yes in (None, "yes", 1, "true", []):
            self.call("freedom_set", preset="free", confirm=yes)
            self.call("freedom_add", do="allow", kind="command", value="ls", confirm=yes)
            self.call("freedom_remove", id="a", confirm=yes)
        self.assertEqual({c[-1] for c in self.menu.calls}, {False})
        self.menu.calls.clear()
        self.call("freedom_set", preset="free", confirm=True)
        self.assertEqual(self.menu.calls, [("choose", "free", True)])

    def test_nonsense_is_refused(self):
        for kind, fields in (("freedom_set", {}), ("freedom_set", {"preset": 5}), ("freedom_add", {"do": "block", "kind": "command"}), ("freedom_add", {"do": "block", "kind": "command", "value": " "}),
                             ("freedom_add", {"do": "block", "kind": "command", "value": "x" * 301}), ("freedom_remove", {}), ("freedom_remove", {"id": ["a"]})):
            with self.subTest(kind=kind, fields=fields), self.assertRaises(ValueError):
                self.call(kind, **fields)
        self.assertEqual(self.menu.calls, [])

    def test_the_demo_behaves_like_it(self):
        self.host.freedom = self.demo
        with self.assertRaises(ValueError):
            self.call("freedom_set", preset="free")
        self.assertEqual(self.call("freedom_set", preset="careful")["preset"], "careful")
        self.assertEqual(self.call("freedom_set", preset="free", confirm=True)["preset"], "free")
        rows = self.call("freedom_add", do="block", kind="command", value="git push")["rules"]
        with self.assertRaises(ValueError):
            self.call("freedom_remove", id=rows[-1]["id"])
        self.assertEqual(len(self.call("freedom_remove", id=rows[-1]["id"], confirm=True)["rules"]), len(rows) - 1)


if __name__ == "__main__":
    unittest.main()
