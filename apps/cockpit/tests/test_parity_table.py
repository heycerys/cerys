"""desk/parity.toml in Cerys's folder: every command that the window may send belongs to a feature there, so the CLI can't fall behind unnoticed."""

from __future__ import annotations

import os
import tomllib
import unittest
from fnmatch import fnmatchcase
from pathlib import Path

from apps.cockpit.gateway import ADDONS, ALLOWED_COMMANDS

ROOT = Path(__file__).resolve().parents[3]
PLACES = [Path(os.environ["CERYS_APP_DESK_DIR"]).expanduser()] if os.environ.get("CERYS_APP_DESK_DIR") else [ROOT / "assistant" / "desk", ROOT / "assistant" / "desk"]
TABLE = next((p / "parity.toml" for p in PLACES if (p / "parity.toml").is_file()), None)


@unittest.skipIf(TABLE is None, "Cerys isn't beside the app here")
class ParityTable(unittest.TestCase):
    def test_every_command_of_the_window_has_a_row(self):
        rows = [r for r in tomllib.loads(TABLE.read_text(encoding="utf-8"))["feature"]]
        patterns = [p for r in rows for p in r.get("app_commands", [])]
        base = ALLOWED_COMMANDS.difference(*(kind.commands for kind in ADDONS.values()))          # an add-on speaks for itself
        self.assertEqual({c for c in base if not any(fnmatchcase(c, p) for p in patterns)}, set(), "a new command needs a row in desk/parity.toml")
        self.assertEqual({p for p in patterns if not any(fnmatchcase(c, p) for c in base)}, set(), "a row for a command that is gone")
        for r in rows:
            if r["app"] != "yes":
                self.assertFalse(r.get("app_commands"), r["name"])


if __name__ == "__main__":
    unittest.main()
