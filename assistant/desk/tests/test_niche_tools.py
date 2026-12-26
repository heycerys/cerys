"""P2.16 — notebook_edit, delete_file, move_file, read_many_files (temp dirs only)."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import notebook
import safety
import session as session_mod
import tools


class NicheBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / "proj"
        self.root.mkdir()
        self._project = tools.PROJECT_DIR
        tools.PROJECT_DIR = str(self.root)
        self._max_bytes = tools.MAX_DIRECT_FILE_BYTES

    def tearDown(self):
        tools.PROJECT_DIR = self._project
        tools.MAX_DIRECT_FILE_BYTES = self._max_bytes
        self.tmp.cleanup()

    def write(self, rel: str, text: str, mode=None) -> Path:
        p = self.root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
        if mode is not None:
            os.chmod(p, mode)
        return p


class NotebookEditTest(NicheBase):
    def make_nb(self, name="nb.ipynb", mode=0o640):
        nb = {"cells": [
            {"cell_type": "markdown", "metadata": {}, "source": ["# Title\n"]},
            {"cell_type": "code", "metadata": {"k": 1}, "source": ["x = 1\n"],
             "outputs": [{"output_type": "stream", "name": "stdout", "text": ["1\n"]}],
             "execution_count": 3}],
            "metadata": {"title": "t"}, "nbformat": 4, "nbformat_minor": 5}
        p = self.root / name
        p.write_text(json.dumps(nb, indent=1) + "\n", encoding="utf-8")
        os.chmod(p, mode)
        return p

    def test_actions_atomic_mode_and_validation(self):
        p = self.make_nb()
        tools.read_document("nb.ipynb")
        out = tools.notebook_edit("nb.ipynb", "replace", 2, "y = 2\nprint(y)\n")
        self.assertIn("updated cell 2", out)
        data = json.loads(p.read_text())
        self.assertEqual(data["cells"][1]["source"], ["y = 2\n", "print(y)\n"])
        self.assertEqual(data["cells"][1]["metadata"], {"k": 1})
        self.assertEqual(data["cells"][1]["outputs"], [])
        self.assertIsNone(data["cells"][1]["execution_count"])
        self.assertEqual(data["metadata"], {"title": "t"})
        self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o640)
        self.assertEqual(list(p.parent.glob(".*.tmp")), [])
        # insert before, insert after, append, delete, change type
        self.assertIn("inserted cell 1", tools.notebook_edit("nb.ipynb", "insert_before", 1,
                                                            "intro", "markdown"))
        self.assertEqual(json.loads(p.read_text())["cells"][0]["cell_type"], "markdown")
        self.assertIn("inserted cell 2", tools.notebook_edit("nb.ipynb", "insert_after", 1,
                                                            "after"))
        self.assertIn("appended cell", tools.notebook_edit("nb.ipynb", "append", 1,
                                                          "# tail", "markdown"))
        self.assertEqual(len(json.loads(p.read_text())["cells"]), 5)
        self.assertIn("updated cell 1", tools.notebook_edit("nb.ipynb", "replace", 1, "head",
                                                            "markdown"))
        self.assertIn("deleted cell 5", tools.notebook_edit("nb.ipynb", "delete", 5))
        self.assertEqual(len(json.loads(p.read_text())["cells"]), 4)
        for action, idx, src, ct, needle in (
                ("replace", 99, "x", "", "out of range"),
                ("delete", 0, "", "", "out of range"),
                ("insert_after", 99, "x", "", "out of range"),
                ("bogus", 1, "x", "", "action must be"),
                ("append", 1, "x", "bogus", "cell_type must be"),
                ("replace", "x", "x", "", "cell_index must be")):
            out = tools.notebook_edit("nb.ipynb", action, idx, src, ct)
            self.assertTrue(out.startswith("Error:"), (action, idx, out))
            self.assertIn(needle, out)
        self.assertTrue(tools.notebook_edit("missing.ipynb").startswith("Error:"))
        bad = self.root / "bad.ipynb"
        bad.write_text("{not json")
        tools.read_file("bad.ipynb")
        self.assertIn("not a valid notebook JSON", tools.notebook_edit("bad.ipynb"))
        notcells = self.root / "bad2.ipynb"
        notcells.write_text('{"cells": "nope"}')
        self.assertTrue(tools.notebook_edit("bad2.ipynb").startswith("Error:"))
        old = notebook.MAX_BYTES
        try:
            notebook.MAX_BYTES = 10
            self.assertIn("too large", tools.notebook_edit("nb.ipynb", "replace", 1, "x"))
        finally:
            notebook.MAX_BYTES = old

    def test_safety_and_lazy(self):
        self.assertIn("notebook_edit", safety.WRITE_TOOLS)
        s = safety.Safety([self.root], trust=True)
        self.assertEqual(s.check("plan", "notebook_edit", {"path": str(self.root / "a.ipynb")})[0],
                         "blocked")
        self.assertEqual(s.check("chat", "notebook_edit", {"path": str(self.root / "a.ipynb")})[0],
                         "allow")
        env = dict(os.environ)
        env.update({"CERYS_ENGINE_CONFIG": str(self.base / "engine.json")})
        script = ("import sys; sys.path.insert(0, %r); import tools; "
                  "print('notebook' in sys.modules)") % str(Path(tools.__file__).resolve().parent)
        r = subprocess.run([sys.executable, "-c", script], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False")


class FileOpsTest(NicheBase):
    def test_delete_file_guards(self):
        a = self.write("a.txt", "hello\n")
        self.assertIn("Deleted", tools.delete_file("a.txt"))
        self.assertFalse(a.exists())
        self.assertTrue(tools.delete_file("a.txt").startswith("Error:"))
        d = self.root / "dir"
        d.mkdir()
        self.assertIn("directory", tools.delete_file("dir"))
        target = self.write("target.txt", "keep\n")
        link = self.root / "link.txt"
        link.symlink_to(target)
        self.assertIn("symlink", tools.delete_file("link.txt"))
        self.assertTrue(target.exists())
        binary = self.root / "bin.dat"
        binary.write_bytes(b"abc\x00def")
        self.assertIn("binary", tools.delete_file("bin.dat"))
        latin = self.root / "latin.txt"
        latin.write_bytes(b"caf\xe9\n")
        self.assertIn("UTF-8", tools.delete_file("latin.txt"))
        tools.MAX_DIRECT_FILE_BYTES = 2
        self.assertIn("too large", tools.delete_file("target.txt"))
        self.assertTrue(target.exists())

    def test_move_file_guards_and_overwrite(self):
        a = self.write("a.txt", "hello\n")
        out = tools.move_file("a.txt", "sub/b.txt")
        self.assertIn("Moved a.txt", out)
        b = self.root / "sub" / "b.txt"
        self.assertEqual(b.read_text(), "hello\n")
        self.assertFalse(a.exists())
        self.write("sub/c.txt", "old\n")
        self.assertIn("already exists", tools.move_file("sub/b.txt", "sub/c.txt"))
        out = tools.move_file("sub/b.txt", "sub/c.txt", overwrite=True)
        self.assertIn("Moved", out)
        self.assertEqual((self.root / "sub" / "c.txt").read_text(), "hello\n")
        self.assertTrue(tools.move_file("sub/c.txt", "sub/c.txt").startswith("Error:"))
        self.assertTrue(tools.move_file("nope.txt", "x.txt").startswith("Error:"))
        d = self.root / "dir"
        d.mkdir()
        self.assertIn("directory", tools.move_file("dir", "dir2"))
        binp = self.root / "bin.dat"
        binp.write_bytes(b"\x00\x01")
        self.assertIn("binary", tools.move_file("bin.dat", "moved.dat"))
        # destination symlink refused
        target = self.write("t.txt", "t\n")
        link = self.root / "dst-link"
        link.symlink_to(target)
        self.assertIn("symlink", tools.move_file("t.txt", "dst-link", overwrite=True))

    def test_read_many_files_bounds_and_notes(self):
        self.write("a.txt", "alpha line\n")
        self.write("b.txt", "beta line\n")
        self.write("c.txt", "gamma line\n")
        (self.root / "bin.dat").write_bytes(b"\x00bin")
        (self.root / "dir").mkdir()
        out = tools.read_many_files(["a.txt", "b.txt", "missing.txt", "dir", "bin.dat"])
        self.assertIn("=== a.txt ===", out)
        self.assertIn("alpha line", out)
        self.assertIn("=== b.txt ===", out)
        self.assertIn("File not found", out)
        self.assertIn("[skipped: directory]", out)
        self.assertIn("binary", out.lower())
        out = tools.read_many_files("a.txt, b.txt")
        self.assertIn("beta line", out)
        limited = tools.read_many_files(["a.txt", "b.txt", "c.txt"], max_files=2)
        self.assertIn("alpha line", limited)
        self.assertNotIn("gamma line", limited)
        self.assertIn("1 more path(s) skipped", limited)
        capped = tools.read_many_files(["a.txt", "b.txt"], max_chars=1000)
        self.assertIn("alpha", capped)
        tiny = tools.read_many_files(["b.txt", "a.txt"], max_chars=1050)
        self.assertLessEqual(len(tiny), 1300)
        self.assertTrue(tools.read_many_files([]).startswith("Error:"))
        self.assertTrue(tools.read_many_files("").startswith("Error:"))
        self.assertTrue(tools.read_many_files(123).startswith("Error:"))
        self.assertIn("File not found", tools.read_many_files(["missing.txt"]))
        # schema
        schema = {t["function"]["name"]: t["function"] for t in tools.build_ollama_tools()}
        props = schema["read_many_files"]["parameters"]["properties"]
        self.assertEqual(props["paths"]["type"], "array")
        self.assertEqual(props["paths"]["items"], {"type": "string"})
        self.assertEqual(schema["notebook_edit"]["parameters"]["properties"]["action"]["enum"][0],
                         "replace")
        self.assertEqual(schema["move_file"]["parameters"]["properties"]["overwrite"]["type"],
                         "boolean")

    def test_safety_paths_and_attachments(self):
        for name in ("delete_file", "move_file", "notebook_edit"):
            self.assertIn(name, safety.WRITE_TOOLS)
        self.assertIn("read_many_files", safety.READ_TOOLS)
        inside = self.write("inside.txt", "x\n")
        outside = self.base / "outside.txt"
        outside.write_text("out\n")
        attach = self.base / "attach"
        attach.mkdir()
        att_file = attach / "att.txt"
        att_file.write_text("att\n")
        s = safety.Safety([self.root], trust=False)
        self.assertEqual(s.check("chat", "delete_file", {"path": str(inside)})[0], "allow")
        self.assertEqual(s.check("chat", "delete_file", {"path": str(outside)})[0], "confirm")
        self.assertEqual(s.check("chat", "delete_file", {"path": str(self.root / ".env")})[0],
                         "confirm")
        self.assertEqual(s.check("plan", "delete_file", {"path": str(inside)})[0], "blocked")
        self.assertEqual(s.check("plan", "move_file",
                                 {"path": str(inside), "destination": str(self.root / "b")})[0],
                         "blocked")
        self.assertEqual(s.check("chat", "move_file",
                                 {"path": str(inside), "destination": str(outside)})[0],
                         "confirm")
        self.assertEqual(s.check("plan", "read_many_files", {"paths": [str(inside)]})[0],
                         "allow")
        self.assertEqual(s.check("chat", "read_many_files", {"paths": [str(inside)]})[0],
                         "allow")
        self.assertEqual(s.check("chat", "read_many_files", {"paths": [str(inside), str(outside)]})[0],
                         "confirm")
        self.assertEqual(s.check("chat", "read_many_files", {"paths": [str(inside), str(self.root / ".env")]})[0],
                         "confirm")
        s.add_read_root(attach)
        self.assertEqual(s.check("chat", "delete_file", {"path": str(att_file)})[0], "blocked")
        self.assertEqual(s.check("chat", "move_file",
                                 {"path": str(inside), "destination": str(att_file)})[0], "blocked")
        self.assertEqual(s.check("chat", "read_many_files", {"paths": [str(att_file)]})[0],
                         "allow")
        trust = safety.Safety([self.root], trust=True)
        self.assertEqual(trust.check("chat", "move_file",
                                     {"path": str(self.root / "x"),
                                      "destination": str(safety.REPO / "x.py")})[0], "confirm")
        self.assertEqual(trust.check("chat", "read_many_files",
                                     {"paths": [str(self.root / ".env")]})[0], "confirm")

    def test_lazy_import(self):
        env = dict(os.environ)
        env.update({"CERYS_ENGINE_CONFIG": str(self.base / "engine.json")})
        script = ("import sys; sys.path.insert(0, %r); import tools; "
                  "print('notebook' in sys.modules)") % str(Path(tools.__file__).resolve().parent)
        r = subprocess.run([sys.executable, "-c", script], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False")

    def test_session_journals_delete_move_and_notebook(self):
        events = []
        s = session_mod.CerysSession()
        s.subscribe(events.append)
        try:
            a = self.write("a.txt", "before\n", mode=None)
            b = self.root / "sub" / "b.txt"
            s._last_call = {"name": "move_file",
                            "args": {"path": str(a), "destination": str(b)}}
            s._before_files = s._snapshot_files(s._last_call)
            self.assertIn("Moved", tools.move_file(str(a), str(b)))
            s._maybe_diff({})
            diffs = [e for e in events if e["type"] == "diff"]
            self.assertEqual({e["path"] for e in diffs}, {str(a), str(b)})
            self.assertIn("Diff review covers", session_mod.DIFF_SCOPE)
            self.assertIn("move_file", session_mod.DIFF_SCOPE)
            self.assertIn("move_file", session_mod._DIFF_TOOLS)
            self.assertEqual(s.revert_all(), 2)
            self.assertEqual(a.read_text(), "before\n")
            self.assertFalse(b.exists())
            # delete_file is journaled and reverted
            s._last_call = {"name": "delete_file", "args": {"path": str(a)}}
            s._before_files = s._snapshot_files(s._last_call)
            self.assertIn("Deleted", tools.delete_file(str(a)))
            s._maybe_diff({})
            self.assertFalse(a.exists())
            self.assertTrue(s.revert(str(a)))
            self.assertEqual(a.read_text(), "before\n")
            # notebook_edit is journaled and reverted
            nb = self.root / "n.ipynb"
            nb.write_text(json.dumps({"cells": [{"cell_type": "code", "metadata": {},
                                                 "source": ["x = 1\n"]}],
                                      "metadata": {}, "nbformat": 4, "nbformat_minor": 5}))
            tools.read_document(str(nb))
            s._last_call = {"name": "notebook_edit",
                            "args": {"path": str(nb), "action": "replace"}}
            s._before_files = s._snapshot_files(s._last_call)
            tools.notebook_edit(str(nb), "replace", 1, "x = 2\n")
            s._maybe_diff({})
            self.assertTrue(s.revert(str(nb)))
            self.assertEqual(json.loads(nb.read_text())["cells"][0]["source"], ["x = 1\n"])
        finally:
            s.close()


if __name__ == "__main__":
    unittest.main()
