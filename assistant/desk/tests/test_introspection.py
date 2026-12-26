"""P2.15 — self-documentation / introspection tools."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cerys
import internal_docs
import safety
import tools


class IntrospectionTest(unittest.TestCase):
    def test_tools_list_filters_and_describe(self):
        listing = tools.tools_list()
        self.assertIn("read_file(", listing)
        self.assertIn("apply_patch(", listing)
        self.assertIn("[write]", listing)
        self.assertIn("[exec]", listing)
        self.assertIn("get_internal_docs", listing)
        self.assertIn("task_create", listing)
        filtered = tools.tools_list("grep")
        self.assertIn("grep_files", filtered)
        self.assertNotIn("read_file(", filtered)
        cat = tools.tools_list(category="read")
        self.assertIn("read_file", cat)
        self.assertNotIn("write_file", cat)
        self.assertIn("No tools match", tools.tools_list("zzzznotatool"))
        desc = tools.tools_describe("read_file")
        self.assertIn("category: read", desc)
        self.assertIn("plan mode: allowed", desc)
        self.assertIn("parameters:", desc)
        self.assertIn("path (string; required)", desc)
        apply_desc = tools.tools_describe("apply_patch")
        self.assertIn("category: write", apply_desc)
        self.assertIn("plan mode: blocked", apply_desc)
        self.assertIn("Unknown tool", tools.tools_describe("nope"))
        # dynamic opt-in tools are visible when enabled
        with mock.patch("tools._desktop_enabled", return_value=True):
            tools.register_extensions(force=True)
            try:
                self.assertIn("screenshot", tools.tools_list("screenshot"))
                d = tools.tools_describe("screenshot")
                self.assertIn("category: desktop", d)
            finally:
                tools._EXT["desktop_names"].clear()
        for n in tools._DESKTOP_TOOL_DEFS:
            tools.TOOLS.pop(n, None)
        tools.register_extensions(force=True)

    def test_internal_docs_topics_and_caps(self):
        index = tools.get_internal_docs()
        self.assertIn("topics:", index)
        for topic in ("tools", "modes", "safety", "config", "desktop", "mcp", "worktrees",
                      "reminders", "rag", "media_lsp", "agents", "privacy", "commands",
                      "overview"):
            text = tools.get_internal_docs(topic)
            self.assertIsInstance(text, str)
            self.assertGreater(len(text), 40, topic)
            self.assertLessEqual(len(text), internal_docs.MAX_CHARS, topic)
        self.assertIn("browser", tools.get_internal_docs("how do I automate a browser").lower())
        self.assertIn("MCP", tools.get_internal_docs("browser"))
        self.assertIn("No docs for that topic", tools.get_internal_docs("zzzznonsense"))
        self.assertIn("desktop_tools", tools.get_internal_docs("config"))

    def test_safety_lazy_and_schema(self):
        for name in ("tools_list", "tools_describe", "get_internal_docs"):
            self.assertIn(name, safety.NEUTRAL_TOOLS)
            self.assertIn(name, tools.TOOLS)
        s = safety.Safety([Path.cwd()], trust=True)
        self.assertEqual(s.check("plan", "tools_list", {})[0], "allow")
        self.assertEqual(s.check("plan", "tools_describe", {"name": "write_file"})[0], "allow")
        schema = {t["function"]["name"]: t["function"] for t in tools.build_ollama_tools()}
        self.assertIn("tools_list", schema)
        self.assertEqual(list(schema["tools_describe"]["parameters"]["required"]), ["name"])
        env = dict(os.environ)
        env.update({"CERYS_ENGINE_CONFIG": str(Path(tempfile.gettempdir()) / "no-engine.json")})
        script = ("import sys; sys.path.insert(0, %r); import tools; "
                  "print('internal_docs' in sys.modules)") % str(Path(tools.__file__).resolve().parent)
        r = subprocess.run([sys.executable, "-c", script], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False")

    def test_tools_slash_command(self):
        fake = mock.Mock()
        with mock.patch.object(cerys, "console", fake):
            self.assertTrue(cerys.handle_command("/tools", ""))
            printed = fake.print.call_args.args[0]
            self.assertIn("read_file", printed)
            self.assertTrue(cerys.handle_command("/tools desc read_file", ""))
            printed = fake.print.call_args.args[0]
            self.assertIn("category: read", printed)
            self.assertTrue(cerys.handle_command("/tools grep", ""))
            printed = fake.print.call_args.args[0]
            self.assertIn("grep_files", printed)


if __name__ == "__main__":
    unittest.main()
