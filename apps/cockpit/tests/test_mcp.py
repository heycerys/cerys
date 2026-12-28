"""MCP servers in Settings: what the page may ask for, what it never gets to see, and what needs a yes."""

from __future__ import annotations

import json
import unittest

from apps.cockpit.gateway import ALLOWED_COMMANDS, EventHub, FakeSession, SessionHost, dispatch_command
from apps.cockpit.mcp_control import McpControl


class Menu:
    WARN_PROGRAM, WARN_ADDRESS, BRAIN_LATER = "somebody else's program.", "leaves this computer.", "later"

    def __init__(self):
        self.calls = []

    def warning(self, what):
        return self.WARN_ADDRESS if what.startswith("http") else self.WARN_PROGRAM

    def servers(self):
        return [{"name": "a", "kind": "program", "where": "a-mcp", "enabled": True, "permission": "trust", "permission_text": "t", "env": ["KEY"], "values": {"KEY": "s3cret"}}]

    def check(self, name):
        return {"name": name, "ok": True, "error": "", "tools": [{"name": "x", "what": "y", "blocked": False, "schema": {"big": 1}}], "stderr": "s3cret"}

    def __getattr__(self, verb):
        return lambda *args: self.calls.append((verb, *args)) or self.servers()[0]


class McpPage(unittest.TestCase):
    def setUp(self):
        self.host, self.menu = SessionHost(FakeSession(), EventHub()), Menu()
        self.addCleanup(self.host.close)
        self.demo, self.host.mcp = self.host.mcp, McpControl(link=self.menu)

    def call(self, kind, **fields):
        self.assertIn(kind, ALLOWED_COMMANDS)
        return dispatch_command(self.host, {"type": kind, **fields})

    def test_only_what_a_page_may_see(self):
        shown = json.dumps([self.call("mcp_list"), self.call("mcp_check", name="a")])
        self.assertIn("KEY", shown)
        for word in ("s3cret", "schema", "stderr"):
            self.assertNotIn(word, shown)

    def test_what_needs_a_yes(self):
        for kind, fields in (("mcp_add", {"name": "b", "what": "b-mcp"}), ("mcp_remove", {"name": "a"}), ("mcp_permission", {"name": "a", "permission": "trust"})):
            for more in ({}, {"confirm": "yes"}, {"confirm": 1}):
                with self.subTest(kind=kind, more=more), self.assertRaises(ValueError):
                    self.call(kind, **fields, **more)
        self.assertEqual(self.menu.calls, [])
        self.call("mcp_add", name="b", what="b-mcp --x", confirm=True)
        self.call("mcp_permission", name="a", permission="confirm")                # the careful way needs none
        self.call("mcp_permission", name="a", permission="trust", confirm=True)
        self.call("mcp_switch", name="a", on=False)
        self.call("mcp_remove", name="a", confirm=True)
        self.assertEqual(self.menu.calls, [("add", "b", "b-mcp --x"), ("permission", "a", "confirm"), ("permission", "a", "trust"), ("switch", "a", False), ("remove", "a")])

    def test_nonsense_is_refused(self):
        for kind, fields in (("mcp_add", {"name": "", "what": "x", "confirm": True}), ("mcp_add", {"name": "x", "what": "a\nb", "confirm": True}), ("mcp_add", {"name": "x", "what": 3, "confirm": True}),
                             ("mcp_switch", {"name": "a", "on": 1}), ("mcp_permission", {"name": "a", "permission": "allow", "confirm": True}), ("mcp_check", {})):
            with self.subTest(kind=kind, fields=fields), self.assertRaises(ValueError):
                self.call(kind, **fields)
        self.assertEqual(self.menu.calls, [])

    def test_the_demo_starts_nothing_and_keeps_nothing(self):
        self.host.mcp = self.demo
        self.call("mcp_add", name="far", what="https://mcp.example.com", confirm=True)
        self.assertEqual([r["permission"] for r in self.call("mcp_list")["items"]], ["trust", "confirm"])
        self.call("mcp_remove", name="far", confirm=True)
        self.assertEqual(len(self.call("mcp_list")["items"]), 1)


if __name__ == "__main__":
    unittest.main()
