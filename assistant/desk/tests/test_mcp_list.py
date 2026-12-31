"""One list of MCP servers for her brain and the Repls (mcp_list.py), and /mcp (mcp_menu.py). Temporary folders and a made-up server only."""

import importlib.util
import json
import os
import stat
import sys
import unittest
from pathlib import Path
from unittest import mock

import mcp
import mcp_list
import mcp_menu
import mentions
import tools
from tests.test_mcp_tools import McpBase


class McpListTest(McpBase):
    def setUp(self):
        super().setUp()
        env = mock.patch.dict(os.environ, {"CERYS_CONFIG_DIR": str(self.base)})
        env.start()
        self.addCleanup(env.stop)
        tools.register_extensions(force=True)
        self.asked = []

    def run_(self, arg, yes=True):
        def confirm(text):
            self.asked.append(text)
            return yes
        return "\n".join(t for t, _ in mcp_menu.command(arg, confirm=confirm))

    @property
    def file(self) -> Path:
        return self.base / "mcp.toml"                 # beside the desk's folder, as ~/.config/cerys/mcp.toml is

    def test_the_first_change_takes_the_old_list_along(self):
        old = self.write_config(self.fake_toml(extra='confirm_tools = ["guarded"]', env='API_KEY = "k-1", "odd key" = "a\\"b"'))
        self.assertEqual((mcp_list.path(), mcp_list.sources()), (self.file, [old]))
        before = mcp_list.load()["fake"]
        mcp_list.add("notes", url="https://mcp.example.invalid/rpc")
        self.assertEqual(mcp_list.sources(), [self.file])
        self.assertEqual(stat.S_IMODE(self.file.stat().st_mode), 0o600)
        self.assertEqual(set(mcp_list.load()), {"fake", "notes"})
        self.assertEqual(mcp_list.load()["fake"], before)
        self.assertTrue(old.exists())
        old.write_text("")                            # from now on it doesn't count
        self.assertIn("fake", mcp_list.load())

    def test_her_brain_reads_the_same_file_by_the_same_rules(self):
        mcp_list.add("notes", url="https://mcp.example.invalid/rpc")
        spec = importlib.util.spec_from_file_location("other_mcp_list", mcp_list.__file__)
        other = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = other
        self.addCleanup(sys.modules.pop, spec.name)
        spec.loader.exec_module(other)
        self.assertEqual(vars(other.load()["notes"]), vars(mcp.load_config()["notes"]))
        self.assertEqual(other.load()["notes"].permission, "confirm")

    def test_what_cant_be_added(self):
        for name, what in (("bad name!", {"command": ["x"]}), ("x", {}), ("x", {"url": "ftp://a"}), ("x", {"url": "http://example.com/mcp"})):
            with self.assertRaises(ValueError):
                mcp_list.add(name, **what)
        self.assertFalse(self.file.exists())
        mcp_list.add("here", url="http://127.0.0.1:9000/mcp")
        with self.assertRaises(ValueError):
            mcp_list.add("here", command=["x"])

    def test_a_file_that_cant_be_read_is_never_overwritten(self):
        for text in ("[servers.mine]\ncommand = [ oops", '[servers."bad name"]\ncommand = ["x"]\n'):
            self.file.write_text(text)
            with self.assertRaises(ValueError):
                mcp_list.add("x", command=["y"])
            self.assertEqual(self.file.read_text(), text)
        self.file.unlink()
        self.file.symlink_to(self.base / "elsewhere.toml")
        with self.assertRaises(ValueError):
            mcp_list.add("x", command=["y"])
        self.assertFalse((self.base / "elsewhere.toml").exists())

    def test_hand_edited_addresses_need_https_without_credentials(self):
        self.file.write_text('[servers.ok]\nurl = "https://mcp.example.invalid/rpc"\n'
                             '[servers.creds]\nurl = "https://user:secret@mcp.example.invalid/rpc"\n'
                             '[servers.plain]\nurl = "http://mcp.example.invalid/rpc"\n'
                             '[servers.local]\nurl = "http://127.0.0.1:9000/mcp"\n')
        rows = mcp_list.load()
        self.assertEqual(set(rows), {"ok", "local"})
        self.assertNotIn("secret", json.dumps({k: vars(v) for k, v in rows.items()}))

    def test_a_file_with_only_comments_is_an_empty_list(self):
        self.file.write_text("# nothing here yet, only a long comment that somebody wrote for later, with an example or two\n# [servers.x]\n")
        mcp_list.add("x", command=["y"])
        mcp_list.remove("x")
        mcp_list.add("z", command=["y"])
        self.assertEqual(set(mcp_list.load()), {"z"})

    def test_odd_values_dont_break_reading(self):
        self.file.write_text('[servers.a]\ncommand = "prog --x \'a b\'"\ndeny_tools = 5\nenabled = "off"\ncall_timeout_s = "soon"\n[servers.b]\nurl = "nope"\n[servers]\nc = 3\n')
        rows = mcp_list.load()
        self.assertEqual(set(rows), {"a"})
        self.assertEqual((rows["a"].command, rows["a"].deny_tools, rows["a"].enabled, rows["a"].call_timeout_s), (["prog", "--x", "a b"], [], False, 60.0))
        link = self.base / "link.toml"
        link.symlink_to(self.file)
        self.assertEqual(mcp_list.load(link), {})

    def test_the_command_from_adding_to_removing(self):
        self.assertIn("No MCP server yet", self.run_(""))
        cmd = f"{sys.executable} {self.script}"
        self.assertIn("Nothing was added", self.run_(f"add fake {cmd}", yes=False))
        self.assertFalse(self.file.exists())
        self.assertIn("fake is added", self.run_(f"add fake {cmd}"))
        self.assertIn("outside her sandbox", self.asked[-1])
        tools.register_extensions()                   # the Repl notices by itself
        self.assertIn("mcp_call", tools.TOOLS)
        self.assertEqual(mcp.clients(), {})           # and nothing was started
        said = self.run_("check fake")
        self.assertIn("answers", said)
        self.assertIn("echo", said)
        self.assertIn("fake", mcp.clients())
        self.run_("ask fake")
        self.assertEqual((mcp.clients(), mcp.permission_status("mcp_call", {"server": "fake", "tool": "echo"})[0]), ({}, "confirm"))
        self.run_("trust fake", yes=False)
        self.assertEqual(mcp_list.load()["fake"].permission, "confirm")
        self.run_("off fake")
        tools.register_extensions()
        self.assertNotIn("mcp_call", tools.TOOLS)
        self.assertIn("off fake", self.run_(""))
        self.run_("on fake")
        self.assertIn("Nothing was removed", self.run_("remove fake", yes=False))
        self.assertIn("off the list", self.run_("remove fake"))
        self.assertEqual(mcp_list.load(), {})
        self.assertIn("Can't do that", self.run_("on fake"))

    def test_keys_are_never_shown(self):
        self.write_config(self.fake_toml(env='API_KEY = "sk-very-secret"') + '[servers.far]\nurl = "https://mcp.example.invalid/rpc?token=very-secret"\n')
        shown = self.run_("") + json.dumps(mcp_menu.servers()) + json.dumps(mentions.complete("/mcp off "))
        self.assertIn("API_KEY", shown)
        self.assertNotIn("very-secret", shown)

    def test_a_server_that_doesnt_start_says_so(self):
        mcp_list.add("gone", command=["/nonexistent/server"])
        self.assertIn("not installed", self.run_("check"))
        self.assertIn("no server", self.run_("check nobody"))

    def test_an_address_says_that_things_leave(self):
        self.run_("add far https://mcp.example.invalid/rpc")
        self.assertIn("leaves this computer", self.asked[-1])
        self.assertIn("asks each time", self.run_(""))

    def test_the_menu(self):
        mcp_list.add("notes", command=["x"])
        labels = lambda before: [i["label"] for i in mentions.complete(before)]  # noqa: E731
        self.assertEqual(labels("/mcp o"), ["on", "off"])
        self.assertEqual(labels("/mcp off n"), ["notes"])
        self.assertEqual(labels("/mcp add n"), [])


if __name__ == "__main__":
    unittest.main()
