"""P0.2 — rich grep/glob and read_file quality (temp project only)."""

import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import tools
from safety import Safety


class SearchBase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.root = Path(cls.tmp.name).resolve() / "proj"
        (cls.root / "src" / "sub").mkdir(parents=True)
        (cls.root / "node_modules" / "pkg").mkdir(parents=True)
        (cls.root / ".hidden").mkdir()
        (cls.root / ".git").mkdir()
        (cls.root / "src" / "a.py").write_text("def foo():\n    return 1\n# tail\n")
        (cls.root / "src" / "sub" / "b.ts").write_text("foo bar\nFOO upper\nconst x = 1;\n")
        (cls.root / "src" / "c.py").write_text("def bar():\n    return foo(2)\n")
        (cls.root / "node_modules" / "pkg" / "n.py").write_text("foo junk\n")
        (cls.root / ".hidden" / "h.py").write_text("foo hidden\n")
        (cls.root / ".git" / "config.py").write_text("foo git\n")
        (cls.root / "ignored.py").write_text("foo ignored\n")
        (cls.root / ".gitignore").write_text("ignored.py\n")
        (cls.root / "binary.dat").write_bytes(b"foo\x00bar\x00")
        now = time.time()
        # make ordering deterministic: c.py newest, a.py oldest
        os.utime(cls.root / "src" / "a.py", (now - 300, now - 300))
        os.utime(cls.root / "src" / "c.py", (now - 100, now - 100))
        os.utime(cls.root / "src" / "sub" / "b.ts", (now - 200, now - 200))
        cls._old_project = tools.PROJECT_DIR
        tools.PROJECT_DIR = str(cls.root)

    @classmethod
    def tearDownClass(cls):
        tools.PROJECT_DIR = cls._old_project
        cls.tmp.cleanup()

    def fresh(self, name: str, text: str) -> Path:
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p


@unittest.skipUnless(shutil.which("rg"), "ripgrep isn't installed")
class GrepTest(SearchBase):
    def test_regex_literal_and_case(self):
        out = tools.grep_files(r"def\s+foo", path="src")
        self.assertIn("src/a.py:1:def foo():", out)
        lit = tools.grep_files("foo(2)", path="src", literal=True)
        self.assertIn("src/c.py:2:    return foo(2)", lit)
        self.assertIn("(literal)", lit)
        # regex metacharacters behave differently from literal: foo(2) as regex matches "foo2"
        self.assertIn("No matches", tools.grep_files("foo(2)", path="src"))
        self.fresh("src/foo2.txt", "foo2\n")
        self.assertIn("src/foo2.txt:1:foo2", tools.grep_files("foo(2)", path="src"))
        (self.root / "src" / "foo2.txt").unlink()
        case = tools.grep_files("FOO", path="src", case_sensitive=True)
        self.assertIn("src/sub/b.ts:2:FOO upper", case)
        self.assertNotIn("foo bar", case)
        default = tools.grep_files("FOO", path="src")
        self.assertIn("foo bar", default)
        self.assertIn("FOO upper", default)

    def test_context_lines(self):
        out = tools.grep_files("return 1", path="src", context=1)
        self.assertIn("src/a.py-1-def foo():", out)
        self.assertIn("src/a.py:2:    return 1", out)
        self.assertIn("src/a.py-3-# tail", out)

    def test_multiline(self):
        out = tools.grep_files(r"foo\(\):\n    return", path="src", multiline=True)
        self.assertIn("src/a.py:1:def foo():", out)
        self.assertIn("src/a.py:2:    return 1", out)
        dot = tools.grep_files(r"bar.*foo", path="src", multiline=True)
        self.assertIn("src/c.py", dot)
        flat = tools.grep_files(r"foo\(\):\n    return", path="src", multiline=False)
        self.assertIn("multiline", flat.lower())

    def test_output_modes(self):
        files = tools.grep_files("foo", path="src", output_mode="files_with_matches")
        self.assertIn("src/a.py", files)
        self.assertIn("src/c.py", files)
        self.assertIn("src/sub/b.ts", files)
        counts = tools.grep_files("foo", path="src", output_mode="count")
        self.assertIn("src/sub/b.ts:2", counts)
        self.assertIn("src/a.py:1", counts)
        bad = tools.grep_files("foo", path="src", output_mode="nonsense")
        self.assertIn("invalid output_mode", bad)

    def test_glob_and_type_filters(self):
        out = tools.grep_files("foo", path="src", file_glob="*.py")
        self.assertIn("src/a.py", out)
        self.assertNotIn("b.ts", out)
        typed = tools.grep_files("foo", path="src", type="py")
        self.assertIn("src/a.py", typed)
        self.assertNotIn("b.ts", typed)

    def test_paging_limits_and_no_matches(self):
        full = tools.grep_files("foo", path="src", head_limit=100)
        n = len(full.splitlines()) - 1
        self.assertGreaterEqual(n, 3)
        page1 = tools.grep_files("foo", path="src", head_limit=1)
        self.assertIn("more results follow", page1)
        self.assertIn("offset=1", page1)
        page2 = tools.grep_files("foo", path="src", head_limit=1, offset=1)
        self.assertNotEqual(page1.splitlines()[1], page2.splitlines()[1])
        too_far = tools.grep_files("foo", path="src", offset=999)
        self.assertIn("No matches at offset", too_far)
        self.assertIn("No matches", tools.grep_files("zzz-not-there", path="src"))

    def test_respects_gitignore_binary_and_shows_relative_paths(self):
        out = tools.grep_files("foo", path=".")
        self.assertNotIn("ignored.py", out)
        self.assertNotIn("binary.dat", out)
        self.assertNotIn("node_modules", out)
        self.assertNotIn(str(self.root), out)
        self.assertIn("src/a.py:", out)

    def test_invalid_regex_reports_literal_hint(self):
        out = tools.grep_files("[unclosed", path="src")
        self.assertIn("Error:", out)
        self.assertIn("literal", out.lower())

    def test_long_line_is_capped(self):
        self.fresh("src/long.txt", "needle " + "x" * 5000 + "\n")
        out = tools.grep_files("needle", path="src", file_glob="*.txt")
        line = [l for l in out.splitlines() if "long.txt" in l][0]
        self.assertLess(len(line), 700)
        self.assertIn("needle", line)

    def test_python_fallback_parity(self):
        with mock.patch.object(tools, "_HAS_RG", False):
            rx = tools.grep_files(r"def\s+foo", path="src")
            self.assertIn("src/a.py:1:def foo():", rx)
            lit = tools.grep_files("foo(2)", path="src", literal=True)
            self.assertIn("src/c.py:2:    return foo(2)", lit)
            self.assertIn("(literal)", lit)
            case = tools.grep_files("FOO", path="src", case_sensitive=True)
            self.assertIn("src/sub/b.ts:2:FOO upper", case)
            self.assertNotIn("foo bar", case)
            ctx = tools.grep_files("return 1", path="src", context=1)
            self.assertIn("src/a.py-1-def foo():", ctx)
            self.assertIn("src/a.py:2:    return 1", ctx)
            multi = tools.grep_files(r"foo\(\):\n    return", path="src", multiline=True)
            self.assertIn("src/a.py:1:def foo():", multi)
            self.assertIn("src/a.py:2:    return 1", multi)
            files = tools.grep_files("foo", path="src", output_mode="files_with_matches")
            self.assertIn("src/a.py", files)
            counts = tools.grep_files("foo", path="src", output_mode="count")
            self.assertIn("src/sub/b.ts:2", counts)
            globbed = tools.grep_files("foo", path="src", file_glob="*.py")
            self.assertNotIn("b.ts", globbed)
            paged = tools.grep_files("foo", path="src", head_limit=1)
            self.assertIn("more results follow", paged)
            self.assertIn("No matches", tools.grep_files("zzz-not-there", path="src"))
            # hidden / junk / binary skipped like ripgrep
            allout = tools.grep_files("foo", path=".")
            self.assertNotIn("ignored.py", allout)
            self.assertNotIn("binary.dat", allout)
            self.assertNotIn("node_modules", allout)
            bad = tools.grep_files("[unclosed", path="src")
            self.assertIn("Error:", bad)
            self.assertIn("literal", bad.lower())


@unittest.skipUnless(shutil.which("rg"), "ripgrep isn't installed")
class GlobTest(SearchBase):
    def test_glob_newest_first_and_skips_junk(self):
        out = tools.glob_files("*.py")
        self.assertIn("src/c.py", out)
        self.assertIn("src/a.py", out)
        self.assertNotIn("node_modules", out)
        self.assertNotIn(".git", out)
        self.assertNotIn(".hidden", out)
        self.assertNotIn("ignored.py", out)   # rg --files respects .gitignore
        self.assertLess(out.index("src/c.py"), out.index("src/a.py"))  # newest first

    def test_glob_hidden_toggle(self):
        out = tools.glob_files("*.py", hidden=True)
        self.assertIn(".hidden/h.py", out)
        self.assertNotIn("node_modules", out)
        self.assertNotIn(".git", out)
        default = tools.glob_files("*.py")
        self.assertNotIn(".hidden/h.py", default)

    def test_glob_scoped_and_paging(self):
        out = tools.glob_files("src/**/*.ts")
        self.assertIn("src/sub/b.ts", out)
        self.assertNotIn("src/a.py", out)
        p1 = tools.glob_files("*.py", limit=1)
        p2 = tools.glob_files("*.py", limit=1, offset=1)
        self.assertIn("showing 1-1", p1)
        self.assertIn("src/c.py", p1)                 # newest first
        self.assertIn("showing 2-2", p2)
        self.assertNotIn("src/c.py", p2)
        self.assertIn("No files", tools.glob_files("*.nope"))
        self.assertIn("Error", tools.glob_files("../escape"))
        self.assertIn("Error", tools.glob_files(""))

    def test_glob_python_fallback(self):
        with mock.patch.object(tools, "_HAS_RG", False):
            out = tools.glob_files("*.py")
            self.assertIn("src/c.py", out)
            self.assertIn("src/a.py", out)
            self.assertNotIn("node_modules", out)
            self.assertNotIn(".hidden", out)
            out_h = tools.glob_files("*.py", hidden=True)
            self.assertIn(".hidden/h.py", out_h)
            scoped = tools.glob_files("src/**/*.ts")
            self.assertIn("src/sub/b.ts", scoped)
            paged = tools.glob_files("*.py", limit=1, offset=1)
            self.assertIn("showing 2-2", paged)
            self.assertIn("No files", tools.glob_files("*.nope"))


class ReadFileTest(SearchBase):
    def test_numbered_and_range(self):
        out = tools.read_file("src/a.py")
        self.assertIn("File:", out)
        self.assertIn("1 | def foo():", out)
        self.assertIn("3 | # tail", out)
        rng = tools.read_file("src/a.py", start_line=2, end_line=2)
        self.assertIn("(lines 2-2 of 3)", rng)
        self.assertIn("2 |     return 1", rng)
        self.assertNotIn("def foo", rng)

    def test_past_end_and_bad_range(self):
        self.assertIn("past the end", tools.read_file("src/a.py", start_line=99))
        self.assertIn("end_line is before", tools.read_file("src/a.py", start_line=3, end_line=2))

    def test_truncation_gives_continuation(self):
        lines = [f"line {i:04d} " + "x" * 80 for i in range(1, 1201)]
        self.fresh("big.txt", "\n".join(lines) + "\n")
        out = tools.read_file("big.txt")
        self.assertIn("truncated at line", out)
        self.assertIn("continue with read_file", out)
        self.assertIn("of 1200", out)
        # next page starts right after the line the notice names
        import re
        m = re.search(r"truncated at line (\d+) of 1200; continue with read_file\(path='big.txt', start_line=(\d+)\)", out)
        self.assertIsNotNone(m, out[-300:])
        nxt = tools.read_file("big.txt", start_line=int(m.group(2)), end_line=int(m.group(2)) + 2)
        self.assertIn(f"line {int(m.group(1)) + 1:04d}", nxt)

    def test_range_truncation_gives_continuation(self):
        lines = [f"row {i:04d} " + "y" * 100 for i in range(1, 2001)]
        self.fresh("range.txt", "\n".join(lines) + "\n")
        out = tools.read_file("range.txt", start_line=1, end_line=2000)
        self.assertIn("truncated at line", out)
        self.assertIn("continue with read_file", out)
        self.assertIn("end_line=2000", out)

    def test_binary_rejected_with_media_hint(self):
        out = tools.read_file("binary.dat")
        self.assertIn("binary", out.lower())
        self.assertIn("view_image", out)
        self.assertIn("read_document", out)

    def test_oversized_refused(self):
        p = self.root / "huge.txt"
        with open(p, "wb") as fh:
            fh.truncate(21 * 1024 * 1024)
        out = tools.read_file("huge.txt")
        self.assertIn("too large", out)

    def test_list_directory_paging(self):
        for i in range(5):
            self.fresh(f"many/f{i}.txt", "x")
        out = tools.list_directory("many", limit=2)
        self.assertIn("f0.txt", out)
        self.assertIn("more", out)
        nxt = tools.list_directory("many", limit=2, offset=2)
        self.assertIn("f2.txt", nxt)
        self.assertNotIn("f0.txt", nxt)


class SearchSafetyTest(unittest.TestCase):
    def test_safety_still_checks_paths_and_tools_classified(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            root = Path(tmp.name) / "proj"
            root.mkdir()
            s = Safety([root], trust=True)
            for tool in ("grep_files", "glob_files", "read_file", "list_directory"):
                self.assertIn(tool, __import__("safety").READ_TOOLS)
            self.assertEqual(s.check("plan", "grep_files", {"pattern": "x", "path": str(root)})[0], "allow")
            outside = s.check("chat", "grep_files", {"pattern": "x", "path": str(Path.home() / ".ssh")})
            self.assertEqual(outside[0], "confirm")
            hidden = s.check("plan", "grep_files", {"pattern": "x",
                                                    "path": str(Path.home() / ".ssh" / "id_rsa")})
            self.assertEqual(hidden[0], "confirm")
        finally:
            tmp.cleanup()

    def test_schema_has_new_params_and_types(self):
        by_name = {t["function"]["name"]: t["function"]["parameters"] for t in tools.build_ollama_tools()}
        g = by_name["grep_files"]["properties"]
        for p in ("literal", "case_sensitive", "context", "multiline", "output_mode",
                  "head_limit", "offset", "type"):
            self.assertIn(p, g)
        self.assertEqual(g["literal"]["type"], "boolean")
        self.assertEqual(g["context"]["type"], "integer")
        self.assertEqual(g["output_mode"]["enum"], ["content", "files_with_matches", "count"])
        self.assertIn("pattern", by_name["grep_files"]["required"])
        gl = by_name["glob_files"]["properties"]
        self.assertEqual(gl["hidden"]["type"], "boolean")
        self.assertEqual(gl["limit"]["type"], "integer")
        self.assertEqual(by_name["glob_files"]["required"], ["pattern"])


if __name__ == "__main__":
    unittest.main()
