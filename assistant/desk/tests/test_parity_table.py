"""desk/parity.toml: every slash command has a row, no row names one that is gone, and a "no" says why."""

import os
import re
import tempfile
import tomllib
import unittest
from pathlib import Path

os.environ.setdefault("CERYS_DESK_CONFIG_DIR", str(Path(tempfile.mkdtemp(prefix="cerys-parity-")) / "cfg"))

import mentions

DESK = Path(__file__).resolve().parent.parent
ROWS = tomllib.loads((DESK / "parity.toml").read_text(encoding="utf-8"))["feature"]
SAME = {"/config": "/settings", "/skills": "/skill", "/exit": "/quit", "/q": "/quit"}          # other names for one


class ParityTableTest(unittest.TestCase):
    def test_every_place_says_yes_or_why_not(self):
        for row in ROWS:
            for place in ("app", "phone", "cli"):
                self.assertRegex(row[place], r"^(yes|no: .{8,})$", f"{row['name']}: {place}")
            self.assertEqual(row["cli"] == "yes", bool(row.get("commands")), f"{row['name']}: a yes for the CLI names its commands")     # /model test and the like are under /model
            self.assertLessEqual(set(row), {"name", "app", "phone", "cli", "commands", "app_commands"})
        self.assertEqual(len({r["name"] for r in ROWS}), len(ROWS))

    def test_every_slash_command_is_in_exactly_one_row(self):
        listed = [c for row in ROWS for c in row.get("commands", [])]
        self.assertEqual(sorted(listed), sorted(set(listed)), "a command in two rows")
        source = "".join((DESK / f).read_text(encoding="utf-8") for f in ("cerys.py", "session.py"))
        handled = {SAME.get(c, c) for c in re.findall(r'"(/[a-z]+)"', source)} - {"/quit"}
        self.assertEqual(handled - set(listed), set(), "a new command needs a row in desk/parity.toml")
        self.assertEqual(set(listed) - handled, set(), "a row for a command that is gone")

    def test_the_menu_shows_them_all(self):
        self.assertEqual({c for row in ROWS for c in row.get("commands", [])} - set(mentions.commands()), set(), "missing in /help, so in the menu too")

    def test_help_speaks_of_the_app(self):
        import cerys
        for word in ("Ar" + "da", "Strata", "Cockpit"):               # in two parts: the public copy has its own name for the app
            self.assertNotIn(word, cerys.HELP_TEXT)


if __name__ == "__main__":
    unittest.main()
