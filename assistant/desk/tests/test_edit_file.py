import tempfile
import unittest
from pathlib import Path

import tools

SRC = "class A:\n    def f(self):\n        x = 1\n        return x\n\n    def g(self):\n        return 2\n"


class EditFileTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tools.PROJECT_DIR = self.tmp.name
        self.f = Path(self.tmp.name) / "m.py"
        self.f.write_text(SRC)
        tools.read_file("m.py")

    def tearDown(self):
        self.tmp.cleanup()

    def test_exact(self):
        self.assertIn("Edited", tools.edit_file("m.py", "return 2", "return 3"))
        self.assertIn("return 3", self.f.read_text())

    def test_whitespace_tolerant_reindents(self):
        out = tools.edit_file("m.py", "def f(self):\n    x = 1", "def f(self):\n    x = 5")
        self.assertIn("ignoring whitespace", out)
        self.assertIn("        x = 5\n", self.f.read_text())

    def test_multi_edit_is_all_or_nothing(self):
        out = tools.edit_file("m.py", edits=[{"old_text": "x = 1", "new_text": "x = 9"},
                                             {"old_text": "not there", "new_text": "y"}])
        self.assertIn("edit 2 of 2", out)
        self.assertEqual(self.f.read_text(), SRC)
        tools.edit_file("m.py", edits=[{"old_text": "x = 1", "new_text": "x = 9"}, {"old_text": "return 2", "new_text": "return 3"}])
        self.assertIn("x = 9", self.f.read_text())
        self.assertIn("return 3", self.f.read_text())

    def test_ambiguous_and_missing(self):
        self.f.write_text("a = 1\na = 1\n")
        self.assertIn("matches 2 locations", tools.edit_file("m.py", "a = 1", "b"))
        self.assertIn("Closest text", tools.edit_file("m.py", "a = 2", "b"))


class KeepsTheRestTest(unittest.TestCase):
    """An edit changes what it was asked to and not one byte more (audit of 2026-12-28)."""
    WINDOWS, LATIN = b"one\r\ntwo\r\nthree\r\n", "caf\xe9 one\ntwo\nna\xefve".encode("latin-1")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        tools.PROJECT_DIR = self.tmp.name

    def tearDown(self):
        self.tmp.cleanup()

    def file(self, raw):
        p = Path(self.tmp.name) / "a.txt"
        p.write_bytes(raw)
        tools.read_file("a.txt")
        return p

    def test_edit_file(self):
        for raw in (self.WINDOWS, self.LATIN, b"\xef\xbb\xbfone\ntwo\n", b"one\r\ntwo\nthree\r\nfour\n", b"no end two"):
            p = self.file(raw)
            out = tools.edit_file("a.txt", "two", "2")
            self.assertIn("Edited", out)
            out.encode("utf-8")                                   # and what she is told can be sent on
            self.assertEqual(p.read_bytes(), raw.replace(b"two", b"2"))

    def test_new_lines_get_the_files_own_ends(self):
        p = self.file(self.WINDOWS)
        tools.edit_file("a.txt", "two", "2\n2b")
        self.assertEqual(p.read_bytes(), b"one\r\n2\r\n2b\r\nthree\r\n")

    def test_apply_patch(self):
        for raw in (self.WINDOWS, b"caf\xe9\none\ntwo\nthree\n"):
            p = self.file(raw)
            patch = "*** Begin Patch\n*** Update File: a.txt\n{}@@\n one\n-two\n+2\n three\n*** End Patch"
            self.assertIn("Applied", tools.apply_patch(patch.format("")))
            self.assertEqual(p.read_bytes(), raw.replace(b"two", b"2"))
            p = self.file(raw)
            self.assertIn("Applied", tools.apply_patch(patch.format("*** Move to: b.txt\n")))
            moved = p.with_name("b.txt")
            self.assertEqual(moved.read_bytes(), raw.replace(b"two", b"2"))
            moved.unlink()

    def test_write_file(self):
        p = self.file(self.WINDOWS)
        tools.write_file("a.txt", "one\nnew\n")
        self.assertEqual(p.read_bytes(), b"one\r\nnew\r\n")
        p = self.file(self.LATIN)
        self.assertIn("isn't UTF-8", tools.write_file("a.txt", "caf\ufffd one\n"))
        self.assertEqual(p.read_bytes(), self.LATIN)
        self.assertIn("Written", tools.write_file("a.txt", "caf\xe9 one\n"))
        self.assertEqual(p.read_bytes(), "caf\xe9 one\n".encode())

if __name__ == "__main__":
    unittest.main()
