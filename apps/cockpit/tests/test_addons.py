"""Parts that aren't in every copy of Cerys Desktop (shared/addons.py): found by their folder, left out when broken, and never needed."""

from __future__ import annotations

import contextlib
import io
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from apps.cockpit import addon_api, gateway
from shared import addons, settings
from shared.surfaces import surfaces

ROOT = Path(__file__).resolve().parents[3]


class AddonsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.folder = self.root / "addons"
        self.folder.mkdir()
        for p in (patch.object(addons, "ROOT", self.root), patch.object(addons, "FOLDER", self.folder)):
            p.start()
            self.addCleanup(p.stop)

    def add(self, folder, files, **row):
        (self.folder / folder).mkdir()
        (self.folder / folder / "addon.json").write_text(json.dumps({"name": folder, "label": folder.title(), "tab": folder, **row}))
        for file, text in files.items():
            (self.folder / folder / file).write_text(text)

    def quiet(self, work):
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            return work(), said.getvalue()

    def test_a_copy_without_any(self):
        self.assertEqual(addons.found(), [])
        self.assertEqual(addon_api.classes(), {})
        self.assertEqual([s.id for s in surfaces()], ["cerys", "editor"])
        self.folder.rmdir()
        self.assertEqual(addons.found(), [])

    def test_another_module_of_that_name_is_not_taken_for_the_folder(self):
        self.add("garden", {"surface.py": "HERE = __file__\n"})
        with patch.dict(sys.modules, {"addons": addons}), patch.object(sys, "path", list(sys.path)):
            self.assertEqual(addons.load("garden", "surface").HERE, str(self.folder / "garden" / "surface.py"))
            self.assertIsNone(addons.load("garden", "phone"))

    def test_order_and_a_damaged_one(self):
        self.add("late", {}, order=20)
        self.add("early", {}, order=5)
        self.add("wrong", {}, name="other")
        (self.folder / "empty").mkdir()
        rows, said = self.quiet(addons.found)
        self.assertEqual([r["name"] for r in rows], ["early", "late"])
        self.assertIn("wrong is left out", said)

    def test_a_broken_one_takes_nothing_with_it(self):
        self.add("broken", {"cockpit.py": "1 / 0\n"})
        self.add("empty", {"cockpit.py": "x = 1\n"})
        with patch.dict(sys.modules), patch.object(sys, "path", [str(self.root), *sys.path]):
            for name in [m for m in sys.modules if m == "addons" or m.startswith("addons.")]:
                del sys.modules[name]
            got, said = self.quiet(addon_api.classes)
        self.assertEqual(got, {})
        self.assertIn("ZeroDivisionError", said)
        self.assertIn("has no Addon", said)


class ScriptModeTest(unittest.TestCase):
    def test_the_desktop_window_gets_them_too(self):
        """stdio.py is started as a script there, and then a module can be loaded twice under two names."""
        code = "import sys; sys.path.insert(0, sys.argv[1]); import gateway; print(*gateway.ADDONS)"
        got = subprocess.run([sys.executable, "-c", code, str(ROOT / "apps" / "cockpit")], cwd=ROOT / "apps", capture_output=True, text=True, timeout=60)
        self.assertEqual(got.stdout.split(), [row["name"] for row in addons.found()], got.stderr)
        self.assertEqual(got.stderr, "")


class BaseTest(unittest.TestCase):
    """The rest of Cerys Desktop names no add-on. What an add-on calls itself is read from its folder, so this file names none either."""

    def test_this_copy_has_what_its_add_ons_declare(self):
        for kind in gateway.ADDONS.values():
            self.assertLessEqual(kind.commands, gateway.ALLOWED_COMMANDS)
            self.assertLessEqual(kind.deletes, gateway.DELETABLE)
            self.assertIn(kind.tab, settings.START_TABS)

    def test_no_name_of_one_outside_its_folder(self):
        words = {w for row in addons.found() for w in (row["name"], row["tab"])}
        if not words:
            self.skipTest("this copy has none")
        prefixes = re.compile(r"\b(?:%s)_\w+|[\"'](?:%s)[\"']" % (("|".join(sorted(words)),) * 2))
        for folder, pattern in (("apps/cockpit", "*.py"), ("shared", "*.py"), ("apps/cockpit/ui/src", "**/*.svelte"), ("apps/cockpit/ui/src", "**/*.js")):
            for path in (ROOT / folder).glob(pattern):
                if "vendor" in path.parts:
                    continue
                found = prefixes.search(path.read_text(encoding="utf-8"))
                self.assertIsNone(found, f"{path.relative_to(ROOT)}: {found and found[0]}")


if __name__ == "__main__":
    unittest.main()
