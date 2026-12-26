"""P2.12 — git worktrees, session directory move, worktree safety."""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cerys
import safety
import tools
import worktrees

ENV_KEYS = ("CERYS_CACHE_DIR", "CERYS_DESK_CONFIG_DIR", "CERYS_WORKTREES_DIR")


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=str(cwd), capture_output=True, text=True)


class WorktreeBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.repo = self.base / "proj"
        self.repo.mkdir()
        self.cache = self.base / "cache"
        self._env = {k: os.environ.get(k) for k in ENV_KEYS}
        os.environ["CERYS_CACHE_DIR"] = str(self.cache)
        os.environ.pop("CERYS_WORKTREES_DIR", None)
        git("init", "-q", cwd=self.repo)
        git("config", "user.email", "test@example.com", cwd=self.repo)
        git("config", "user.name", "Test", cwd=self.repo)
        (self.repo / "a.txt").write_text("one\n")
        git("add", "a.txt", cwd=self.repo)
        git("commit", "-q", "-m", "init", cwd=self.repo)
        self._cwd = os.getcwd()
        os.chdir(self.repo)
        self._project = tools.PROJECT_DIR
        tools.PROJECT_DIR = str(self.repo)
        self._workdir = cerys.WORK_DIR
        cerys.WORK_DIR = str(self.repo)
        self._safety = cerys._safety
        cerys._safety = safety.Safety([self.repo], trust=True)
        self._extra = set(safety.EXTRA_PROTECTED)
        safety.EXTRA_PROTECTED.clear()
        worktrees.reset_previous()

    def tearDown(self):
        os.chdir(self._cwd)
        cerys.WORK_DIR = self._workdir
        cerys._safety = self._safety
        tools.PROJECT_DIR = self._project
        safety.EXTRA_PROTECTED.clear()
        safety.EXTRA_PROTECTED.update(self._extra)
        worktrees.reset_previous()
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()


class WorktreeLifecycleTest(WorktreeBase):
    def test_create_list_enter_exit_remove(self):
        out = tools.worktree_create("feat")
        self.assertIn("Created git worktree 'feat'", out)
        recs = worktrees.list_worktrees()
        self.assertEqual(len(recs), 2)
        wt = next(r for r in recs if not r["main"])
        path = Path(wt["path"])
        self.assertTrue(path.is_dir())
        self.assertTrue((path / "a.txt").is_file())
        self.assertEqual(wt["branch"], "refs/heads/cerys/feat")
        self.assertTrue(str(path).startswith(str(self.cache / "worktrees")))
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        listing = tools.worktree_list()
        self.assertIn("[refs/heads/cerys/feat]", listing)
        self.assertIn("(main, current)", listing)
        # resolve by short name, branch, branch short, and path
        self.assertEqual(worktrees.resolve("feat")["path"], str(path))
        self.assertEqual(worktrees.resolve("cerys/feat")["path"], str(path))
        self.assertEqual(worktrees.resolve("cerys/feat".split("/")[-1])["path"], str(path))
        self.assertEqual(worktrees.resolve(str(path))["path"], str(path))
        with self.assertRaises(worktrees.WorktreeError):
            worktrees.resolve("nope")
        # enter then exit calls the setter (cerys.set_workdir)
        seen = []
        message = worktrees.enter("feat", lambda p: seen.append(p))
        self.assertIn("Entered worktree feat", message)
        self.assertEqual(seen, [str(path)])
        out = worktrees.exit_worktree(lambda p: seen.append(p))
        self.assertIn("working directory is now", out)
        self.assertEqual(seen[-1], str(self.repo))
        with self.assertRaises(worktrees.WorktreeError):
            worktrees.exit_worktree(lambda p: None)
        # remove refuses while "inside" that worktree
        os.chdir(path)
        try:
            with self.assertRaises(worktrees.WorktreeError) as e:
                worktrees.remove("feat")
            self.assertIn("inside that worktree", str(e.exception))
        finally:
            os.chdir(self.repo)
        removed = tools.worktree_remove("feat")
        self.assertIn("Removed git worktree feat", removed)
        self.assertFalse(path.exists())
        self.assertEqual(len(worktrees.list_worktrees()), 1)
        # branch is kept
        self.assertEqual(git("show-ref", "--verify", "--quiet", "refs/heads/cerys/feat",
                             cwd=self.repo).returncode, 0)

    def test_validation_duplicate_and_main(self):
        for bad in ("", "../evil", ".hidden", "a/b", "x" * 70, "bad name"):
            with self.assertRaises(worktrees.WorktreeError):
                worktrees.create(bad)
        tools.worktree_create("dup")
        with self.assertRaises(worktrees.WorktreeError) as e:
            worktrees.create("dup")
        self.assertIn("already exists", str(e.exception))
        with self.assertRaises(worktrees.WorktreeError) as e:
            worktrees.remove(str(self.repo))
        self.assertIn("main working tree", str(e.exception))
        with self.assertRaises(worktrees.WorktreeError):
            worktrees.list_worktrees(self.base)          # not a git repo
        out = tools.worktree_create("../bad")
        self.assertTrue(out.startswith("Error:"))

    def test_base_ref_and_remove_refuses_dirty_without_force(self):
        (self.repo / "a.txt").write_text("two\n")
        git("add", "a.txt", cwd=self.repo)
        git("commit", "-q", "-m", "second", cwd=self.repo)
        first = git("rev-list", "--max-parents=0", "HEAD", cwd=self.repo).stdout.strip()
        out = worktrees.create("old", base=first)
        self.assertIn("from " + first, out)
        wt = Path(worktrees.resolve("old")["path"])
        self.assertEqual((wt / "a.txt").read_text(), "one\n")
        (wt / "dirty.txt").write_text("unsaved\n")
        with self.assertRaises(worktrees.WorktreeError) as e:
            worktrees.remove("old")
        self.assertIn("uncommitted", str(e.exception))
        self.assertTrue(wt.exists())
        removed = tools.worktree_remove("old", force=True)
        self.assertIn("Removed git worktree old", removed)
        self.assertFalse(wt.exists())

    def test_session_move(self):
        sub = self.repo / "sub"
        sub.mkdir()
        seen = []
        out = worktrees.session_move("sub", lambda p: seen.append(p), str(self.repo))
        self.assertIn("Working directory changed", out)
        self.assertEqual(seen, [str(sub.resolve())])
        with self.assertRaises(worktrees.WorktreeError):
            worktrees.session_move("missing", lambda p: None, str(self.repo))
        (self.repo / "f.txt").write_text("x")
        with self.assertRaises(worktrees.WorktreeError):
            worktrees.session_move("f.txt", lambda p: None, str(self.repo))
        with self.assertRaises(worktrees.WorktreeError):
            worktrees.session_move("", lambda p: None, str(self.repo))

    def test_tools_wrappers_call_cerys_set_workdir(self):
        worktrees.create("wrap")
        wt = str(Path(worktrees.resolve("wrap")["path"]))
        calls = []

        def fake_set(root):
            calls.append(root)
            cerys.WORK_DIR = root

        with mock.patch.object(cerys, "set_workdir", side_effect=fake_set):
            out = tools.worktree_enter("wrap")
            self.assertIn("Entered worktree wrap", out)
            self.assertEqual(calls, [wt])
            out = tools.worktree_exit()
            self.assertIn("working directory is now", out)
            self.assertEqual(calls[-1], str(self.repo))
            out = tools.session_move(str(self.repo))
            self.assertIn("Working directory changed", out)
        # error path stays a clean tool result
        self.assertTrue(tools.worktree_enter("nope").startswith("Error:"))

    def test_own_source_worktree_stays_protected(self):
        desk = self.repo / "desk"
        desk.mkdir()
        with mock.patch.object(safety, "REPO", desk):
            worktrees.create("own")
            wt = Path(worktrees.resolve("own")["path"])
            self.assertIn(wt.resolve(), {Path(r).resolve() for r in safety.EXTRA_PROTECTED})
            self.assertTrue(safety.is_protected(wt / "cerys.py"))
            worktrees.remove("own")
            self.assertNotIn(wt.resolve(), {Path(r).resolve() for r in safety.EXTRA_PROTECTED})
        self.assertFalse(safety.is_protected(self.repo / "a.txt"))

    def test_safety_and_lazy_import(self):
        self.assertIn("worktree_list", safety.READ_TOOLS)
        self.assertIn("worktree_create", safety.WORKTREE_TOOLS)
        root = safety.Safety([self.repo], trust=False)
        for tool, args in (("worktree_create", {"name": "x"}),
                           ("worktree_remove", {"worktree": "x"}),
                           ("worktree_enter", {"worktree": "x"}),
                           ("worktree_exit", {}),
                           ("session_move", {"path": str(self.repo)})):
            self.assertEqual(root.check("chat", tool, args)[0], "confirm", tool)
            self.assertEqual(root.check("plan", tool, args)[0], "blocked", tool)
        self.assertEqual(root.check("plan", "worktree_list", {})[0], "allow")
        trust = safety.Safety([self.repo], trust=True)
        self.assertEqual(trust.check("chat", "worktree_create", {"name": "x"})[0], "allow")
        self.assertEqual(trust.check("chat", "worktree_remove", {"worktree": "x"})[0], "allow")
        self.assertEqual(trust.check("chat", "worktree_remove",
                                     {"worktree": "x", "force": True})[0], "confirm")
        # read-only attachment roots cannot be entered/moved into
        att = self.base / "attached"
        att.mkdir()
        root.add_read_root(att)
        self.assertEqual(root.check("chat", "session_move", {"path": str(att)})[0], "blocked")
        self.assertEqual(root.check("chat", "worktree_enter", {"worktree": str(att)})[0], "blocked")
        # lazy: worktrees module is not imported by importing tools
        env = dict(os.environ)
        env.update({"CERYS_ENGINE_CONFIG": str(self.base / "engine.json")})
        script = ("import sys; sys.path.insert(0, %r); import tools; "
                  "print('worktrees' in sys.modules)") % str(Path(tools.__file__).resolve().parent)
        r = subprocess.run([sys.executable, "-c", script], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False")


if __name__ == "__main__":
    unittest.main()
