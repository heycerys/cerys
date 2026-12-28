"""Hermetic tests for the cockpit editor's root-confined file API."""

from __future__ import annotations

import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from apps.cockpit.editor_data import MAX_BYTES, EditorData, _language


class EditorDataTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.root = self.base / "root"
        (self.root / "src").mkdir(parents=True)
        (self.root / "src" / "main.py").write_text("print('hi')\n", encoding="utf-8")
        (self.root / "README.md").write_text("# hi\n", encoding="utf-8")
        (self.root / ".env").write_text("SECRET=1\n", encoding="utf-8")
        (self.root / "config.env").write_text("TOKEN=1\n", encoding="utf-8")
        (self.root / "id_rsa").write_text("key\n", encoding="utf-8")
        (self.root / "note.key").write_text("key\n", encoding="utf-8")
        (self.root / "node_modules").mkdir()
        (self.root / "node_modules" / "pkg.js").write_text("x\n", encoding="utf-8")
        (self.root / ".ssh").mkdir()
        (self.root / ".ssh" / "config").write_text("Host *\n", encoding="utf-8")
        (self.root / ".aws").mkdir()
        (self.root / ".aws" / "credentials").write_text(
            "aws_secret_access_key = nope\n", encoding="utf-8")
        (self.root / "binary.bin").write_bytes(b"\x00\x01\x02")
        (self.root / "big.txt").write_bytes(b"x" * (MAX_BYTES + 1))
        self.outside = self.base / "outside.txt"
        self.outside.write_text("outside\n", encoding="utf-8")
        (self.root / "escape.txt").symlink_to(self.outside)
        (self.root / "inside.txt").write_text("inside\n", encoding="utf-8")
        (self.root / "inside-link.txt").symlink_to(self.root / "inside.txt")
        self.editor = EditorData(self.root)

    def tearDown(self):
        self.tmp.cleanup()

    # -- listing --------------------------------------------------------
    def test_info_and_tree(self):
        self.assertEqual(self.editor.info()["root"], str(self.root.resolve()))
        tree = self.editor.tree("")
        names = {row["name"] for row in tree["entries"]}
        self.assertIn("README.md", names)
        self.assertIn("src", names)
        self.assertIn("inside-link.txt", names)
        self.assertNotIn(".env", names)
        self.assertNotIn("config.env", names)
        self.assertNotIn("id_rsa", names)
        self.assertNotIn("note.key", names)
        self.assertNotIn("node_modules", names)
        self.assertNotIn("escape.txt", names)
        self.assertNotIn(".ssh", names)
        self.assertNotIn(".aws", names)
        src = {row["name"] for row in self.editor.tree("src")["entries"]}
        self.assertEqual(src, {"main.py"})
        with self.assertRaises(ValueError):
            self.editor.read(".ssh/config")
        with self.assertRaises(ValueError):
            self.editor.read(".aws/credentials")

    def test_tree_rejects_escape(self):
        with self.assertRaises(ValueError):
            self.editor.tree("../")
        with self.assertRaises(ValueError):
            self.editor.tree(str(self.base))

    # -- read -----------------------------------------------------------
    def test_read_text(self):
        row = self.editor.read("src/main.py")
        self.assertEqual(row["text"], "print('hi')\n")
        self.assertEqual(row["language"], "python")
        row = self.editor.read("README.md")
        self.assertEqual(row["language"], "markdown")

    def test_a_script_is_known_by_its_ending_or_its_first_line(self):
        for name, first, language in (("a.sh", "", "shell"), ("a.bash", "", "shell"), ("a.fish", "", "fish"), ("a.txt", "#!/bin/bash", "text"), ("PKGBUILD", "pkgname=x", "shell"),
                                      ("one", "#!/usr/bin/env bash", "shell"), ("two", "#!/bin/sh -e", "shell"), ("three", "#!/usr/bin/env -S fish -N", "fish"),
                                      ("four", "#!/usr/bin/python3.13", "python"), ("five", "#!/usr/bin/env node", "javascript"), ("six", "bash is nice", "text"), ("seven", "#!/opt/bashful", "text")):
            with self.subTest(name=name, first=first):
                self.assertEqual(self.editor.write(f"src/{name}", first + "\n")["language"], language)
                self.assertEqual(self.editor.read(f"src/{name}")["language"], language)

    def test_what_a_file_is(self):
        for name, language in (("a.toml", "toml"), ("a.md", "markdown"), ("a.yaml", "yaml"), ("a.yml", "yaml"), ("A.TOML", "toml"), ("a.nim", "nim"), ("a.kt", "kotlin"), ("x.service", "ini"),
                               ("uv.lock", "toml"), ("Cargo.lock", "toml"), ("package-lock.json", "json"), ("Dockerfile", "dockerfile"), ("Dockerfile.dev", "dockerfile"), ("Makefile", "makefile"),
                               (".gitignore", "ini"), (".vimrc", "vim"), (".bashrc", "shell"), ("CMakeLists.txt", "cmake"), ("notes.txt", "text"), ("LICENSE", "text"), ("a.tar", "text"),
                               ("toml", "text"), ("md", "text"), ("a.b.py", "python"), ("a.svg", "xml"), ("a.patch", "diff"), ("nginx.conf", "nginx"), ("my.conf", "ini"), ("x.", "text"), (".", "text")):
            with self.subTest(name=name):
                self.assertEqual(_language(name), language)
        self.assertEqual(_language("tool", "#!/usr/bin/env ruby\n"), "ruby")

    def test_copies_of_the_history_are_refused_like_the_history(self):
        for name in (".bash_history", ".bash_history-28076.tmp", ".zsh_history.new", ".python_history"):
            with self.subTest(name=name):
                (self.root / name).write_text("a password typed by mistake\n")
                with self.assertRaises(Exception):
                    self.editor.read(name)
                self.assertNotIn(name, [row["name"] for row in self.editor.tree()["entries"]])
        self.assertEqual(self.editor.write("src/my_history.md", "x\n")["language"], "markdown")      # an ordinary file about history is one

    def test_read_refusals(self):
        for path in ("../outside.txt", "/etc/passwd", "~/.bashrc",
                     ".env", "id_rsa", "note.key", "binary.bin", "big.txt",
                     "src"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    self.editor.read(path)

    # -- write ----------------------------------------------------------
    def test_write_creates_and_preserves_mode(self):
        self.editor.write("src/new.py", "print('new')\n")
        target = self.root / "src" / "new.py"
        self.assertEqual(target.read_text(encoding="utf-8"), "print('new')\n")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o644)
        os.chmod(target, 0o600)
        self.editor.write("src/new.py", "changed\n")
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual(target.read_text(encoding="utf-8"), "changed\n")

    def test_write_is_atomic_and_leaves_no_temp(self):
        self.editor.write("README.md", "replaced\n")
        self.assertEqual((self.root / "README.md").read_text(), "replaced\n")
        leftovers = [p.name for p in self.root.iterdir()
                     if p.name.startswith(".cerys-desktop-edit-")]
        self.assertEqual(leftovers, [])

    def test_write_refusals(self):
        with self.assertRaises(ValueError):
            self.editor.write("../escape.txt", "x")
        with self.assertRaises(ValueError):
            self.editor.write("/tmp/escape.txt", "x")
        with self.assertRaises(ValueError):
            self.editor.write(".env", "x")
        with self.assertRaises(ValueError):
            self.editor.write("escape.txt", "x")
        with self.assertRaises(ValueError):
            self.editor.write("missing/new.txt", "x")
        with self.assertRaises(ValueError):
            self.editor.write("README.md", "x" * (MAX_BYTES + 1))
        with self.assertRaises(ValueError):
            self.editor.write("README.md", 42)

    def test_mkdir(self):
        self.editor.mkdir("newdir")
        self.assertTrue((self.root / "newdir").is_dir())
        with self.assertRaises(ValueError):
            self.editor.mkdir("newdir")

    def test_files_index(self):
        index = self.editor.files()
        paths = {row["path"] for row in index["files"]}
        self.assertIn("README.md", paths)
        self.assertIn("src/main.py", paths)
        self.assertNotIn(".env", paths)
        self.assertNotIn("config.env", paths)
        self.assertNotIn("node_modules/pkg.js", paths)
        self.assertNotIn("escape.txt", paths)
        self.assertFalse(index["truncated"])

    def test_rename(self):
        self.editor.rename("README.md", "docs/README.md" if (self.root / "docs").is_dir()
                           else "README2.md")
        self.assertFalse((self.root / "README.md").exists())
        with self.assertRaises(ValueError):
            self.editor.rename("src/main.py", "../escape.py")
        with self.assertRaises(ValueError):
            self.editor.rename("missing.txt", "x.txt")
        with self.assertRaises(ValueError):
            self.editor.rename("src/main.py", "README.md" if (self.root / "README.md").exists()
                               else "inside.txt")

    def test_delete(self):
        self.editor.write("tmp.txt", "bye\n")
        self.assertEqual(self.editor.delete("tmp.txt")["type"], "file")
        self.assertFalse((self.root / "tmp.txt").exists())
        (self.root / "empty").mkdir()
        self.editor.delete("empty")
        self.assertFalse((self.root / "empty").exists())
        (self.root / "full").mkdir()
        (self.root / "full" / "x.txt").write_text("x", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.editor.delete("full")
        self.editor.delete("full", recursive=True)
        self.assertFalse((self.root / "full").exists())
        with self.assertRaises(ValueError):
            self.editor.delete("../outside.txt")
        with self.assertRaises(ValueError):
            self.editor.delete("escape.txt")

    def test_project_search_is_bounded_and_confined(self):
        result = self.editor.search("print")
        self.assertEqual([row["path"] for row in result["hits"]], ["src/main.py"])
        self.assertEqual(result["hits"][0]["line"], 1)
        self.assertTrue(result["available"])
        self.assertFalse(result["truncated"])
        # Sensitive names, dependency trees, symlinks and binaries are skipped.
        self.assertEqual(self.editor.search("SECRET")["hits"], [])
        self.assertEqual(self.editor.search("outside")["hits"], [])
        self.assertEqual(self.editor.search("pkg")["hits"], [])
        self.assertEqual(self.editor.search("aws_secret_access_key")["hits"], [])
        for query in ("", "   ", None, 42, "x" * 201):
            with self.subTest(query=query):
                with self.assertRaises(ValueError):
                    self.editor.search(query)

    def test_project_search_caps_hits(self):
        for index in range(3):
            (self.root / f"needle-{index}.txt").write_text(
                "needle\n", encoding="utf-8")
        with mock.patch("apps.cockpit.editor_data.MAX_SEARCH_HITS", 2):
            result = self.editor.search("needle", limit=2)
        self.assertEqual(len(result["hits"]), 2)
        self.assertTrue(result["truncated"])

    def test_available_roots_and_validation(self):
        roots = self.editor.available_roots()
        self.assertIn(str(self.root.resolve()),
                      {row["path"] for row in roots["roots"]})
        current = next(row for row in roots["roots"] if row["current"])
        self.assertEqual(current["path"], str(self.root.resolve()))
        child = self.root / "src"
        self.assertEqual(EditorData.validate_root(child, current=self.root),
                         child.resolve())
        for path in ("/", "../outside", self.root / ".ssh",
                     self.root / "node_modules", ""):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    EditorData.validate_root(path, current=self.root)
        switched = self.editor.__class__(self.root / "src")
        self.assertEqual(switched.info()["name"], "src")

    def test_default_from_env(self):
        with mock.patch.dict(
                os.environ, {"CERYS_APP_EDITOR_ROOT": str(self.root)}):
            editor = EditorData.from_default()
        self.assertEqual(editor.root, self.root.resolve())

    def test_default_follows_launch_workdir_when_no_editor_override(self):
        env = {k: v for k, v in os.environ.items() if k != "CERYS_APP_EDITOR_ROOT"}
        env["CERYS_APP_WORKDIR"] = str(self.root / "src")
        with mock.patch.dict(os.environ, env, clear=True):
            editor = EditorData.from_default()
        self.assertEqual(editor.root, (self.root / "src").resolve())


if __name__ == "__main__":
    unittest.main()
