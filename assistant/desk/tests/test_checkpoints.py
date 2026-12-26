"""P3.4 — persistent edit checkpoints, /undo and /rewind (temp dirs only)."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cerys
import checkpoints
import config
import tools


class CheckpointBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.cache = self.base / "cache"
        self.cfg = self.base / "cfg"
        self.root = self.base / "proj"
        self.cfg.mkdir(mode=0o700)
        self.root.mkdir(mode=0o700)
        self._env = {k: os.environ.get(k) for k in
                     ("CERYS_CACHE_DIR", "CERYS_DESK_CONFIG_DIR", "CERYS_CHECKPOINTS")}
        os.environ["CERYS_CACHE_DIR"] = str(self.cache)
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(self.cfg)
        os.environ.pop("CERYS_CHECKPOINTS", None)
        self._project = tools.PROJECT_DIR
        tools.PROJECT_DIR = str(self.root)
        tools._CHECKPOINT_CACHE.update(sig=None, on=True)
        tools._READ_FILES.clear()
        self._cwd = os.getcwd()
        os.chdir(self.root)
        self._saved = (cerys.WORK_DIR, cerys._safety, list(cerys._ROOT_GRANTS), cerys.MODE)
        cerys.WORK_DIR = str(self.root)
        cerys._ROOT_GRANTS.clear()

    def tearDown(self):
        cerys._set_mode(self._saved[3] or "chat", quiet=True)
        os.chdir(self._cwd)
        cerys.WORK_DIR = self._saved[0]
        cerys._safety = self._saved[1]
        cerys._ROOT_GRANTS[:] = self._saved[2]
        tools.PROJECT_DIR = self._project
        tools._CHECKPOINT_CACHE.update(sig=None, on=True)
        tools._READ_FILES.clear()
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
        tools._CHECKPOINT_CACHE.update(sig=None, on=True)


class CheckpointTest(CheckpointBase):
    def test_write_edit_undo_and_rewind_owner_only(self):
        self.assertEqual(tools.write_file("a.txt", "one"), f"Written 3 chars to {self.root / 'a.txt'}")
        self.assertIn("Edited a.txt", tools.edit_file("a.txt", "one", "two"))
        self.assertIn("Edited a.txt", tools.edit_file("a.txt", "two", "three"))
        self.assertEqual(len(checkpoints.list_for(self.root)), 3)
        d = checkpoints.project_dir(self.root)
        self.assertEqual(d.stat().st_mode & 0o777, 0o700)
        self.assertEqual((d / "index.json").stat().st_mode & 0o777, 0o600)
        for blob in (d / "blobs").iterdir():
            self.assertEqual(blob.stat().st_mode & 0o777, 0o600)
        msg = checkpoints.rewind(self.root, 1)
        self.assertIn("Rewound 1 step (edit_file)", msg)
        self.assertEqual((self.root / "a.txt").read_text(), "two")
        fake = mock.Mock()
        cerys._safety = __import__("safety").Safety([self.root], trust=True)
        with mock.patch.object(cerys, "console", fake):
            self.assertTrue(cerys.handle_command("/undo", ""))
            self.assertIn("Rewound 1 step", fake.print.call_args.args[0])
            self.assertEqual((self.root / "a.txt").read_text(), "one")
            self.assertTrue(cerys.handle_command("/rewind 1", ""))
            self.assertFalse((self.root / "a.txt").exists())
            self.assertTrue(cerys.handle_command("/undo", ""))
            self.assertIn("Nothing to undo", fake.print.call_args.args[0])
            self.assertTrue(cerys.handle_command("/rewind 0", ""))
            self.assertIn("Usage: /rewind", fake.print.call_args.args[0])
            self.assertTrue(cerys.handle_command("/rewind abc", ""))
            self.assertIn("Usage: /rewind", fake.print.call_args.args[0])
            self.assertFalse((self.root / "a.txt").exists())

    def test_rewind_multiple_steps(self):
        tools.write_file("b.txt", "x")
        tools.edit_file("b.txt", "x", "y")
        tools.edit_file("b.txt", "y", "z")
        self.assertEqual(len(checkpoints.list_for(self.root)), 3)
        msg = checkpoints.rewind(self.root, 2)
        self.assertIn("Rewound 2 steps", msg)
        self.assertEqual((self.root / "b.txt").read_text(), "x")
        self.assertEqual(len(checkpoints.list_for(self.root)), 1)

    def test_apply_patch_add_update_delete_move_undo(self):
        (self.root / "existing.txt").write_text("old\n")
        (self.root / "gone.txt").write_text("bye\n")
        (self.root / "move_me.txt").write_text("moved\n")
        for name in ("existing.txt", "gone.txt", "move_me.txt"):
            tools.read_file(name)
        patch = ("*** Begin Patch\n"
                 "*** Add File: added.txt\n+new\n"
                 "*** Update File: existing.txt\n@@\n-old\n+new\n"
                 "*** Delete File: gone.txt\n"
                 "*** Update File: move_me.txt\n*** Move to: moved/move_me.txt\n"
                 "*** End Patch\n")
        out = tools.apply_patch(patch)
        self.assertIn("Applied patch", out)
        self.assertTrue((self.root / "added.txt").exists())
        self.assertFalse((self.root / "gone.txt").exists())
        self.assertEqual((self.root / "existing.txt").read_text(), "new\n")
        self.assertIn("rewound 1", checkpoints.rewind(self.root, 1).split(":")[0].lower())
        self.assertFalse((self.root / "added.txt").exists())
        self.assertEqual((self.root / "existing.txt").read_text(), "old\n")
        self.assertEqual((self.root / "gone.txt").read_text(), "bye\n")
        self.assertEqual((self.root / "move_me.txt").read_text(), "moved\n")
        self.assertFalse((self.root / "moved/move_me.txt").exists())

    def test_notebook_delete_move_mode_restore_and_failures(self):
        nb = self.root / "n.ipynb"
        original = json.dumps({"cells": [{"cell_type": "code", "metadata": {},
                                         "source": ["x = 1\n"]}],
                               "metadata": {}, "nbformat": 4, "nbformat_minor": 5})
        nb.write_text(original)
        tools.read_document("n.ipynb")
        tools.notebook_edit("n.ipynb", "replace", 1, "x = 2\n")
        self.assertNotEqual(nb.read_text(), original)
        checkpoints.rewind(self.root, 1)
        self.assertEqual(nb.read_text(), original)
        # delete_file restores content + mode
        f = self.root / "mode.txt"
        f.write_text("keep me\n")
        os.chmod(f, 0o640)
        tools.delete_file("mode.txt")
        self.assertFalse(f.exists())
        checkpoints.rewind(self.root, 1)
        self.assertEqual(f.read_text(), "keep me\n")
        self.assertEqual(stat.S_IMODE(f.stat().st_mode), 0o640)
        # move_file restores source and removes destination
        tools.move_file("mode.txt", "sub/moved.txt")
        self.assertTrue((self.root / "sub/moved.txt").exists())
        checkpoints.rewind(self.root, 1)
        self.assertTrue(f.exists())
        self.assertFalse((self.root / "sub/moved.txt").exists())
        # overwrite move restores both original files
        tools.write_file("src.txt", "src\n")
        tools.write_file("dst.txt", "dst\n")
        tools.move_file("src.txt", "dst.txt", overwrite=True)
        self.assertEqual((self.root / "dst.txt").read_text(), "src\n")
        checkpoints.rewind(self.root, 1)
        self.assertEqual((self.root / "src.txt").read_text(), "src\n")
        self.assertEqual((self.root / "dst.txt").read_text(), "dst\n")
        # failed edits do not create checkpoints
        tools.edit_file("src.txt", "nope-not-there", "x")
        n_before = len(checkpoints.list_for(self.root))
        tools.edit_file("src.txt", "missing", "y")
        self.assertEqual(len(checkpoints.list_for(self.root)), n_before)

    def test_disabled_by_config_and_env_and_lazy(self):
        self.write_config({"checkpoints": False})
        tools.write_file("off.txt", "hello")
        tools.edit_file("off.txt", "hello", "bye")
        self.assertEqual(checkpoints.list_for(self.root), [])
        self.assertFalse(config.load()["checkpoints"])
        # env override re-enables
        os.environ["CERYS_CHECKPOINTS"] = "1"
        tools.write_file("on.txt", "x")
        self.assertEqual(len(checkpoints.list_for(self.root)), 1)
        os.environ.pop("CERYS_CHECKPOINTS", None)
        # lazy: no import when disabled
        self.write_config({"checkpoints": False})
        env = dict(os.environ)
        env.update({"CERYS_CACHE_DIR": str(self.cache), "CERYS_DESK_CONFIG_DIR": str(self.cfg),
                    "CERYS_ENGINE_CONFIG": str(self.base / "engine.json")})
        env.pop("CERYS_CHECKPOINTS", None)
        script = (
            "import sys; sys.path.insert(0, %r); import tools; "
            "tools.PROJECT_DIR = %r; tools.write_file('lazy.txt', 'x'); "
            "print('checkpoints' in sys.modules)"
        ) % (str(Path(tools.__file__).resolve().parent), str(self.root))
        r = subprocess.run([sys.executable, "-c", script], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False")
        # env 0 disables even when config says true
        self.write_config({"checkpoints": True})
        os.environ["CERYS_CHECKPOINTS"] = "0"
        before = len(checkpoints.list_for(self.root))
        tools.write_file("envoff.txt", "x")
        self.assertEqual(len(checkpoints.list_for(self.root)), before)

    def test_stack_cap_and_large_file_skip(self):
        old_cap, old_max = checkpoints.MAX_CHECKPOINTS, checkpoints.MAX_SNAPSHOT_BYTES
        try:
            checkpoints.MAX_CHECKPOINTS = 3
            for i in range(4):
                tools.write_file("c.txt", "v" + str(i))
            cks = checkpoints.list_for(self.root)
            self.assertEqual(len(cks), 3)
            referenced = {rec["blob"] for ck in cks for rec in ck["paths"] if rec.get("blob")}
            blobs = {p.name for p in (checkpoints.project_dir(self.root) / "blobs").iterdir()}
            self.assertEqual(blobs, referenced)
            # large existing file is skipped (no checkpoint; edit still happens)
            big = self.root / "big.txt"
            big.write_text("0123456789")
            tools.read_file("big.txt")
            checkpoints.MAX_SNAPSHOT_BYTES = 3
            before = len(checkpoints.list_for(self.root))
            tools.edit_file("big.txt", "0123456789", "changed")
            self.assertEqual(len(checkpoints.list_for(self.root)), before)
            self.assertEqual(big.read_text(), "changed")
        finally:
            checkpoints.MAX_CHECKPOINTS = old_cap
            checkpoints.MAX_SNAPSHOT_BYTES = old_max


if __name__ == "__main__":
    unittest.main()
