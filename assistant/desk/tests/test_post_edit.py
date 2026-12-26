"""P3.1 — opt-in post-edit format/lint hooks (temp dirs, fake commands only)."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import config
import post_edit
import tools


def py(code: str) -> list[str]:
    return [sys.executable, "-c", code]


REPLACE_FOO = "import pathlib,sys; p=pathlib.Path(sys.argv[1]); p.write_text(p.read_text().replace('foo','bar'))"


class PostEditBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.cfg = self.base / "cfg"
        self.root = self.base / "proj"
        self.cfg.mkdir(mode=0o700)
        self.root.mkdir(mode=0o700)
        self._env = {k: os.environ.get(k) for k in
                     ("CERYS_DESK_CONFIG_DIR", "CERYS_CACHE_DIR", "CERYS_POST_EDIT_FORMAT",
                      "CERYS_POST_EDIT_LINT")}
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(self.cfg)
        os.environ["CERYS_CACHE_DIR"] = str(self.base / "cache")       # unset, the undo copies went into the owner's real cache
        for k in ("CERYS_POST_EDIT_FORMAT", "CERYS_POST_EDIT_LINT"):
            os.environ.pop(k, None)
        self._project = tools.PROJECT_DIR
        tools.PROJECT_DIR = str(self.root)
        tools._POST_EDIT_CACHE.update(sig=None, on=False)
        tools._READ_FILES.clear()
        post_edit._cache.update(sig=None, cfg=None)

    def tearDown(self):
        tools.PROJECT_DIR = self._project
        tools._POST_EDIT_CACHE.update(sig=None, on=False)
        tools._READ_FILES.clear()
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        post_edit._cache.update(sig=None, cfg=None)
        self.tmp.cleanup()

    def write_config(self, data):
        path = self.cfg / "config.json"
        path.write_text(json.dumps(data))
        os.chmod(path, 0o600)
        tools._POST_EDIT_CACHE.update(sig=None, on=False)
        post_edit._cache.update(sig=None, cfg=None)


class PostEditTest(PostEditBase):
    def test_disabled_default_no_import_and_untouched(self):
        out = tools.write_file("a.txt", "foo")
        self.assertEqual(out, f"Written 3 chars to {self.root / 'a.txt'}")
        self.assertEqual((self.root / "a.txt").read_text(), "foo")
        out = tools.edit_file("a.txt", "foo", "baz")
        self.assertIn("Edited a.txt", out)
        self.assertNotIn("[formatted", out)
        self.assertEqual((self.root / "a.txt").read_text(), "baz")
        env = dict(os.environ)
        env.update({"CERYS_DESK_CONFIG_DIR": str(self.cfg),
                    "CERYS_ENGINE_CONFIG": str(self.base / "engine.json")})
        env.pop("CERYS_POST_EDIT_FORMAT", None)
        env.pop("CERYS_POST_EDIT_LINT", None)
        proj = str(self.root)
        script = (
            "import sys; sys.path.insert(0, %r); import tools; "
            "tools.PROJECT_DIR = %r; r = tools.write_file('lazy.txt', 'foo'); "
            "print('post_edit' in sys.modules, open(%r).read())"
        ) % (str(Path(tools.__file__).resolve().parent), proj, proj + "/lazy.txt")
        r = subprocess.run([sys.executable, "-c", script], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False foo")

    def test_format_runs_on_write_edit_and_patch(self):
        self.write_config({"post_edit": {
            "format": True,
            "formatters": {"txt": [sys.executable, "-c", REPLACE_FOO, "{path}"]},
            "timeout_s": 5}})
        out = tools.write_file("a.txt", "foo")
        self.assertIn("Written 3 chars", out)
        self.assertIn("[formatted with", out)
        self.assertEqual((self.root / "a.txt").read_text(), "bar")
        # edit_file replaces back to foo, formatter turns it to bar again
        out = tools.edit_file("a.txt", "bar", "foo")
        self.assertIn("Edited a.txt", out)
        self.assertIn("[formatted with", out)
        self.assertEqual((self.root / "a.txt").read_text(), "bar")
        # apply_patch formats each changed file (read-before-edit satisfied)
        p = self.root / "p.txt"
        p.write_text("orig")
        self.assertIn("File:", tools.read_file("p.txt"))
        patch = "*** Begin Patch\n*** Update File: p.txt\n@@\n-orig\n+foo\n*** End Patch"
        out = tools.apply_patch(patch)
        self.assertIn("Applied patch", out)
        self.assertIn("[formatted with", out)
        self.assertEqual(p.read_text(), "bar")

    def test_env_override_and_empty_and_string_spec(self):
        self.write_config({"post_edit": {"format": False}})
        os.environ["CERYS_POST_EDIT_FORMAT"] = "1"
        self.write_config({"post_edit": {
            "format": False,
            "formatters": {"txt": f"{sys.executable} -c \"{REPLACE_FOO}\" {{path}}"}}})
        out = tools.write_file("env.txt", "foo")
        self.assertIn("[formatted with", out)
        self.assertEqual((self.root / "env.txt").read_text(), "bar")
        # string spec without a path placeholder gets path appended
        self.write_config({"post_edit": {
            "format": True,
            "formatters": {"txt": [sys.executable, "-c", "import sys; open(sys.argv[1],'w').write('ok')"]}}})
        out = tools.write_file("app.txt", "foo")
        self.assertIn("[formatted with", out)
        self.assertEqual((self.root / "app.txt").read_text(), "ok")
        # empty/bad spec does nothing safely
        self.write_config({"post_edit": {"format": True, "formatters": {"txt": []}}})
        self.assertIn("Written 3", tools.write_file("empty.txt", "foo"))
        self.assertEqual((self.root / "empty.txt").read_text(), "foo")

    def test_formatter_failure_and_timeout_are_non_fatal(self):
        self.write_config({"post_edit": {
            "format": True, "timeout_s": 1,
            "formatters": {"txt": [sys.executable, "-c",
                                   "import sys; print('boom'); sys.exit(3)"]}}})
        out = tools.write_file("fail.txt", "foo")
        self.assertIn("Written 3 chars", out)
        self.assertIn("format", out)
        self.assertIn("exit 3", out)
        self.assertIn("boom", out)
        self.assertIn("edit kept", out)
        self.assertEqual((self.root / "fail.txt").read_text(), "foo")
        self.write_config({"post_edit": {
            "format": True, "timeout_s": 1,
            "formatters": {"txt": [sys.executable, "-c", "import time; time.sleep(2)"]}}})
        out = tools.write_file("slow.txt", "foo")
        self.assertIn("timed out", out)
        self.assertEqual((self.root / "slow.txt").read_text(), "foo")
        self.write_config({"post_edit": {
            "format": True, "formatters": {"txt": ["/no/such/formatter-cerys", "{path}"]}}})
        out = tools.write_file("missing.txt", "foo")
        self.assertIn("command not found", out)
        self.assertEqual((self.root / "missing.txt").read_text(), "foo")

    def test_lint_notes_capped_redacted_and_clean(self):
        self.write_config({"post_edit": {
            "lint": True, "max_output_chars": 200,
            "linters": {"txt": py("print('API_KEY = supersecret123456'); print('x' * 5000)")}}})
        out = tools.write_file("l.txt", "foo")
        self.assertIn("[lint ", out)
        self.assertIn("[REDACTED:secret]", out)
        self.assertNotIn("supersecret123456", out)
        self.assertIn("lint output capped", out)
        self.assertEqual((self.root / "l.txt").read_text(), "foo")
        # clean linter adds no note
        self.write_config({"post_edit": {
            "lint": True, "linters": {"txt": py("pass")}}})
        out = tools.write_file("clean.txt", "foo")
        self.assertNotIn("[lint", out)
        # nonzero exit with findings still appends findings
        self.write_config({"post_edit": {
            "lint": True, "linters": {"txt": py("import sys; print('bad style'); sys.exit(1)")}}})
        out = tools.write_file("bad.txt", "foo")
        self.assertIn("[lint ", out)
        self.assertIn("bad style", out)
        # env override enables lint
        os.environ["CERYS_POST_EDIT_LINT"] = "1"
        self.write_config({"post_edit": {
            "lint": False, "linters": {"txt": py("print('env lint')")}}})
        out = tools.write_file("envlint.txt", "foo")
        self.assertIn("env lint", out)

    def test_guards_outside_root_and_builtin_detection(self):
        self.write_config({"post_edit": {
            "format": True,
            "formatters": {"txt": [sys.executable, "-c", REPLACE_FOO, "{path}"]}}})
        outside = self.base / "outside.txt"
        out = tools.write_file(str(outside), "foo")
        self.assertNotIn("[formatted", out)
        self.assertEqual(outside.read_text(), "foo")
        # direct apply on a non-regular path is a no-op
        self.assertEqual(post_edit.apply(self.root, "res", self.root), "res")
        # builtin auto-detect only picks installed binaries
        with mock.patch.object(post_edit.shutil, "which", return_value=None):
            self.assertIsNone(post_edit._builtin(".py", "format", self.root / "a.py", self.root))
            self.assertIsNone(post_edit._builtin(".py", "lint", self.root / "a.py", self.root))
        with mock.patch.object(post_edit.shutil, "which",
                               side_effect=lambda name: "/usr/bin/ruff" if name == "ruff" else None):
            name, argv = post_edit._builtin(".py", "format", self.root / "a.py", self.root)
            self.assertEqual(name, "ruff")
            self.assertIn("format", argv)
            name, argv = post_edit._builtin(".py", "lint", self.root / "a.py", self.root)
            self.assertEqual(name, "ruff")
            self.assertIn("check", argv)
        with mock.patch.object(post_edit.shutil, "which",
                               side_effect=lambda name: "/usr/bin/black" if name == "black" else None):
            name, _argv = post_edit._builtin(".py", "format", self.root / "a.py", self.root)
            self.assertEqual(name, "black")
        # config defaults + env merge (clear the test's config file first)
        self.write_config({})
        cfg = config.load()
        self.assertFalse(cfg["post_edit"]["format"])
        self.assertIn("formatters", cfg["post_edit"])
        os.environ["CERYS_POST_EDIT_FORMAT"] = "yes"
        self.assertTrue(config.load()["post_edit"]["format"])

    def test_apply_patch_multiple_files_and_skips_deleted(self):
        self.write_config({"post_edit": {
            "format": True,
            "formatters": {"txt": [sys.executable, "-c", REPLACE_FOO, "{path}"]}}})
        a = self.root / "a.txt"
        b = self.root / "b.txt"
        a.write_text("foo\n")
        b.write_text("foo\n")
        tools.read_file("a.txt")
        tools.read_file("b.txt")
        patch = ("*** Begin Patch\n"
                 "*** Update File: a.txt\n@@\n-foo\n+foo!\n"
                 "*** Delete File: b.txt\n"
                 "*** End Patch")
        out = tools.apply_patch(patch)
        self.assertIn("Applied patch", out)
        self.assertFalse(b.exists())
        self.assertEqual(a.read_text(), "bar!\n")
        self.assertIn("[formatted with", out)


if __name__ == "__main__":
    unittest.main()
