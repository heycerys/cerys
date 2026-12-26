"""P4.1/P4.2 — read-before-write guard and non-Python syntax gate (temp dirs only)."""

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import tools


class GuardBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "proj"
        self.cfg = self.base / "cfg"
        self.root.mkdir(mode=0o700)
        self.cfg.mkdir(mode=0o700)
        self._env = {k: os.environ.get(k) for k in
                     ("CERYS_DESK_CONFIG_DIR", "CERYS_CACHE_DIR", "CERYS_READ_BEFORE_WRITE")}
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(self.cfg)
        os.environ["CERYS_CACHE_DIR"] = str(self.base / "cache")
        os.environ.pop("CERYS_READ_BEFORE_WRITE", None)
        self._project = tools.PROJECT_DIR
        tools.PROJECT_DIR = str(self.root)
        tools._READ_FILES.clear()
        tools._RBW_CACHE.update(sig=None, on=True)

    def tearDown(self):
        tools.PROJECT_DIR = self._project
        tools._READ_FILES.clear()
        tools._RBW_CACHE.update(sig=None, on=True)
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def write_config(self, data):
        path = self.cfg / "config.json"
        path.write_text(json.dumps(data))
        os.chmod(path, 0o600)
        tools._RBW_CACHE.update(sig=None, on=True)


class ReadBeforeWriteTest(GuardBase):
    def test_new_file_allowed_existing_needs_read(self):
        self.assertIn("Written", tools.write_file("new.txt", "hello"))
        # write_file marks the path read, so a second write is allowed
        self.assertIn("Written", tools.write_file("new.txt", "hello2"))
        self.assertEqual((self.root / "new.txt").read_text(), "hello2")
        # a file created outside the tools needs a read first
        existing = self.root / "old.txt"
        existing.write_text("secret\n")
        out = tools.edit_file("old.txt", "secret", "changed")
        self.assertIn("read-before-edit", out)
        self.assertEqual(existing.read_text(), "secret\n")
        out = tools.write_file("old.txt", "overwrite\n")
        self.assertIn("read-before-write", out)
        self.assertEqual(existing.read_text(), "secret\n")
        self.assertIn("File:", tools.read_file("old.txt"))
        self.assertIn("Edited old.txt", tools.edit_file("old.txt", "secret", "changed"))
        self.assertIn("Written", tools.write_file("old.txt", "overwrite\n"))
        self.assertEqual(existing.read_text(), "overwrite\n")

    def test_apply_patch_and_notebook_need_read(self):
        (self.root / "p.txt").write_text("a\n")
        out = tools.apply_patch("*** Begin Patch\n*** Update File: p.txt\n@@\n-a\n+b\n*** End Patch\n")
        self.assertIn("read-before-edit", out)
        self.assertEqual((self.root / "p.txt").read_text(), "a\n")
        tools.read_file("p.txt")
        out = tools.apply_patch("*** Begin Patch\n*** Update File: p.txt\n@@\n-a\n+b\n*** End Patch\n")
        self.assertIn("Applied patch", out)
        # notebook_edit needs read_document/read_file first
        nb = self.root / "n.ipynb"
        nb.write_text(json.dumps({"cells": [{"cell_type": "code", "metadata": {},
                                            "source": ["x = 1\n"]}],
                                  "metadata": {}, "nbformat": 4, "nbformat_minor": 5}))
        out = tools.notebook_edit("n.ipynb", "replace", 1, "x = 2\n")
        self.assertIn("read-before-edit", out)
        tools.read_document("n.ipynb")
        self.assertIn("Notebook n.ipynb", tools.notebook_edit("n.ipynb", "replace", 1, "x = 2\n"))

    def test_env_and_config_can_disable_guard(self):
        f = self.root / "x.txt"
        f.write_text("one\n")
        os.environ["CERYS_READ_BEFORE_WRITE"] = "0"
        self.assertIn("Edited x.txt", tools.edit_file("x.txt", "one", "two"))
        out = tools.write_file("x.txt", "three\n")
        self.assertIn("Written", out)
        os.environ.pop("CERYS_READ_BEFORE_WRITE", None)
        tools._RBW_CACHE.update(sig=None, on=True)
        toolbar = self.root / "y.txt"
        toolbar.write_text("old\n")
        self.write_config({"read_before_write": False})
        self.assertIn("Edited y.txt", tools.edit_file("y.txt", "old", "new"))
        self.assertFalse(config.load()["read_before_write"])
        tools.read_file("y.txt")
        self.assertIn("Edited y.txt", tools.edit_file("y.txt", "new", "newer"))
        self.write_config({"read_before_write": True})
        self.assertTrue(config.load()["read_before_write"])


class SyntaxGateTest(GuardBase):
    def test_python_json_write_and_edit(self):
        out = tools.write_file("bad.py", "def broken(:\n")
        self.assertIn("compile", out)
        self.assertFalse((self.root / "bad.py").exists())
        out = tools.write_file("bad.json", '{"a": 1,')
        self.assertIn("invalid JSON", out)
        self.assertIn("NOT modified", out)
        self.assertFalse((self.root / "bad.json").exists())
        self.assertIn("Written", tools.write_file("ok.json", '{"a": 1}\n'))
        tools.read_file("ok.json")
        out = tools.edit_file("ok.json", '"a": 1', '"a": }')
        self.assertIn("invalid JSON", out)
        self.assertEqual((self.root / "ok.json").read_text(), '{"a": 1}\n')
        self.assertIn("Edited ok.json", tools.edit_file("ok.json", '"a": 1', '"a": 2'))
        # an already-broken JSON file can still be replaced/repaired
        broken = self.root / "broken.json"
        broken.write_text("{broken")
        tools.read_file("broken.json")
        self.assertIn("Written", tools.write_file("broken.json", '{"fixed": true}\n'))
        # apply_patch is atomic across the syntax gate
        tools.read_file("ok.json")
        patch = ("*** Begin Patch\n"
                 "*** Add File: new.txt\n+hello\n"
                 "*** Update File: ok.json\n@@\n-{\"a\": 2}\n+{\"a\": }\n"
                 "*** End Patch\n")
        out = tools.apply_patch(patch)
        self.assertIn("invalid JSON", out)
        self.assertIn("No files were modified", out)
        self.assertFalse((self.root / "new.txt").exists())
        self.assertEqual((self.root / "ok.json").read_text(), '{"a": 2}\n')

    @unittest.skipUnless(shutil.which("node"), "node not installed")
    def test_javascript_syntax_gate(self):
        out = tools.write_file("bad.js", "function f( {\n")
        self.assertIn("JavaScript syntax error", out)
        self.assertFalse((self.root / "bad.js").exists())
        self.assertIn("Written", tools.write_file("good.mjs", "export const x = 1;\n"))
        tools.read_file("good.mjs")
        out = tools.edit_file("good.mjs", "const x = 1", "const x = (")
        self.assertIn("JavaScript syntax error", out)
        self.assertEqual((self.root / "good.mjs").read_text(), "export const x = 1;\n")
        self.assertIn("Edited good.mjs", tools.edit_file("good.mjs", "1", "2"))
        # already-broken JS can be repaired
        broken = self.root / "broken.js"
        broken.write_text("function ( {\n")
        tools.read_file("broken.js")
        self.assertIn("Written", tools.write_file("broken.js", "function ok() {}\n"))
        self.assertEqual((self.root / "broken.js").read_text(), "function ok() {}\n")

    @unittest.skipUnless(shutil.which("bash"), "bash not installed")
    def test_shell_syntax_gate(self):
        out = tools.write_file("bad.sh", "if then\n")
        self.assertIn("shell syntax error", out)
        self.assertFalse((self.root / "bad.sh").exists())
        self.assertIn("Written", tools.write_file("good.sh", "#!/bin/sh\necho hi\n"))

    def _fake_tsc(self):
        real = shutil.which                       # the project's own compiler, also where one is installed for everybody
        patch = mock.patch.object(tools.shutil, "which", lambda name, *a, **k: None if name == "tsc" else real(name, *a, **k))
        patch.start()
        self.addCleanup(patch.stop)
        bindir = self.root / "node_modules" / ".bin"
        bindir.mkdir(parents=True)
        tsc = bindir / "tsc"
        tsc.write_text(
            "#!/usr/bin/env python3\n"
            "import os,sys\n"
            "path = sys.argv[-1]\n"
            "text = open(path, encoding='utf-8').read()\n"
            "if 'BAD_TS' in text:\n"
            "    print(os.path.basename(path) + '(1,1): error TS1005: expected ;')\n"
            "    sys.exit(2)\n"
            "if 'TYPE_ONLY' in text:\n"
            "    print(os.path.basename(path) + '(1,1): error TS2322: Type mismatch.')\n"
            "    sys.exit(2)\n"
            "sys.exit(0)\n")
        os.chmod(tsc, 0o755)
        return tsc

    def test_typescript_syntax_gate_via_tsc(self):
        self._fake_tsc()
        out = tools.write_file("bad.ts", "const x: number = BAD_TS;\n")
        self.assertIn("TypeScript syntax error", out)
        self.assertIn("TS1005", out)
        self.assertIn("NOT modified", out)
        self.assertFalse((self.root / "bad.ts").exists())
        # type-only diagnostics do not block edits (syntax gate)
        self.assertIn("Written", tools.write_file("type.ts", "const x: number = TYPE_ONLY;\n"))
        self.assertIn("Written", tools.write_file("good.ts", "const x: number = 1;\n"))
        tools.read_file("good.ts")
        out = tools.edit_file("good.ts", "const x: number = 1", "const x: number = BAD_TS")
        self.assertIn("TypeScript syntax error", out)
        self.assertEqual((self.root / "good.ts").read_text(), "const x: number = 1;\n")
        self.assertIn("Edited good.ts", tools.edit_file("good.ts", "1", "2"))
        # TSX goes through the same gate
        out = tools.write_file("bad.tsx", "const x = BAD_TS;\n")
        self.assertIn("TypeScript syntax error", out)
        # already-broken TS can still be repaired
        broken = self.root / "broken.ts"
        broken.write_text("const x = BAD_TS;\n")
        tools.read_file("broken.ts")
        self.assertIn("Written", tools.write_file("broken.ts", "const x = 1;\n"))
        self.assertEqual((self.root / "broken.ts").read_text(), "const x = 1;\n")

    def test_typescript_gate_nonfatal_without_tsc(self):
        with mock.patch("tools._find_tsc", return_value=None):
            self.assertIn("Written", tools.write_file("notsc.ts", "const x: number = BAD_TS;\n"))


if __name__ == "__main__":
    unittest.main()
