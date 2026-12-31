"""What an audit found in the Repls, each with the case that went wrong."""

import json
import os
import re
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import cerys
import checkpoints
import memory
import rag
import safety
import session as session_mod
import shell_sessions
import tools
import wake_daemon
import web_tools

HOME = Path.home()


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.root = self.tmp / "proj"
        self.root.mkdir()
        self.cache = self.tmp / "cache"
        for target, name, value in ((tools, "PROJECT_DIR", str(self.root)), (cerys, "CACHE_DIR", self.cache), (cerys, "WORK_DIR", str(self.root))):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        env = mock.patch.dict(os.environ, {"CERYS_CACHE_DIR": str(self.cache), "CERYS_USER_MEMORY": str(self.tmp / "workspace/notes/memory.md")})
        env.start()
        self.addCleanup(env.stop)
        self.cache.mkdir()


class DeletingHomeTest(Base):
    def test_asks_however_it_is_written(self):
        for trust in (True, False):
            s = safety.Safety([self.root], trust=trust)
            for cmd in ("rm -rf ~", "rm -rf ~; echo", 'rm -rf "$HOME"', f"rm -rf {HOME}", "rm -rf ~/*", "cd ~ && rm -rf ./*", "find ~ -delete", 'bash -c "rm -rf ~"'):
                self.assertEqual(s.check("auto", "run_shell", {"command": cmd})[0], "confirm", cmd)
            self.assertEqual(s.check("chat", "shell_start", {"command": "rm -rf $HOME/"})[0], "confirm")
            self.assertEqual(s.check("chat", "run_python", {"code": "import shutil; shutil.rmtree(Path.home())"})[0], "confirm")

    def test_a_folder_in_it_does_not(self):
        s = safety.Safety([self.root], trust=True)
        for cmd in ("rm -rf ~/projects/x", 'd=/tmp/x; rm -rf "${d}/"', "rm -rf build dist/*", "rm -rf ./*", 'find . -name "*.pyc" -delete'):
            self.assertEqual(s.check("chat", "run_shell", {"command": cmd})[0], "allow", cmd)


class UndoCopiesTest(Base):
    def test_secret_files_are_not_copied_and_undo_says_so(self):
        secret, plain = self.root / ".env", self.root / "a.txt"
        secret.write_text("API_TOKEN=very-private-value\n"), plain.write_text("one\n")
        self.assertIsNotNone(checkpoints.snapshot(self.root, "apply_patch", [secret, plain]))
        self.assertFalse([p for p in self.cache.rglob("*") if p.is_file() and b"very-private" in p.read_bytes()])
        secret.write_text("changed\n"), plain.write_text("two\n")
        said = checkpoints.rewind(self.root, 1)
        self.assertEqual((plain.read_text(), secret.read_text()), ("one\n", "changed\n"))
        self.assertIn("No copy of it was kept", said)

    def test_a_copy_an_older_version_made_goes_with_the_next_edit(self):
        with mock.patch.object(checkpoints, "is_private", return_value=False):
            (self.root / "id.key").write_text("very-private-value")
            checkpoints.snapshot(self.root, "write_file", [self.root / "id.key"])
        blobs = checkpoints.project_dir(self.root) / "blobs"
        self.assertEqual(len(list(blobs.iterdir())), 1)
        checkpoints.snapshot(self.root, "write_file", [self.root / "new.txt"])
        self.assertEqual(list(blobs.iterdir()), [])

    def test_steps_have_an_age_limit(self):
        checkpoints.snapshot(self.root, "write_file", [self.root / "a"])
        with mock.patch.object(checkpoints.time, "time", return_value=time.time() + checkpoints.MAX_AGE_S + 60):
            checkpoints.snapshot(self.root, "write_file", [self.root / "b"])
        self.assertEqual([Path(c["paths"][0]["path"]).name for c in checkpoints.list_for(self.root)], ["b"])


class RevertTest(Base):
    def test_the_same_bytes_come_back(self):
        s = session_mod.CerysSession()
        self.addCleanup(s.close)
        for name, raw in (("dos.txt", b"one\r\ntwo\r\n"), ("latin.txt", b"caf\xe9\n"), ("pic.bin", bytes(range(256)))):
            path = self.root / name
            path.write_bytes(raw)
            cerys.RAIL.tool("write_file", {"path": str(path)})
            path.write_bytes(b"other\n")
            cerys.RAIL.result("wrote")
            self.assertTrue(s.revert(str(path)), name)
            self.assertEqual(path.read_bytes(), raw)
            cerys.RAIL.tool("delete_file", {"path": str(path)})
            path.unlink()
            cerys.RAIL.result("deleted")
            self.assertEqual(s.revert_all(), 1)
            self.assertEqual(path.read_bytes(), raw)


class CommandsTest(Base):
    def test_a_time_limit_stops_everything_the_command_started(self):
        late = self.tmp / "late.txt"
        with mock.patch.object(tools, "RUN_TIMEOUT_S", 0.7):
            said = tools.run_shell(f"echo first; (sleep 2; echo on > {late}); true")
            self.assertIn("timed out", said)
            self.assertIn("first", said)
            self.assertIn("timed out", tools.run_python(f"import subprocess; subprocess.run('sleep 2; echo on > {late}', shell=True)"))
        time.sleep(2.2)
        self.assertFalse(late.exists())

    def test_ordinary_commands_are_as_before(self):
        self.assertEqual(tools.run_shell("echo hi"), "hi\n")
        self.assertIn("[stderr]\noh", tools.run_shell("echo oh >&2; exit 3"))
        self.assertEqual(tools.run_shell("true"), "[No output]")
        self.assertEqual(tools.run_python("print(1 + 1)"), "2\n")
        self.assertIn("caf", tools.run_shell(r"printf 'caf\351'"))         # not UTF-8: shown as well as it goes

    def test_the_result_of_a_long_session_can_still_be_read(self):
        s = shell_sessions.manager().start("echo RESULT", cwd=str(self.root))
        self.addCleanup(shell_sessions.shutdown)
        self.assertTrue(s.wait_for_exit(5))
        s.started -= 2 * shell_sessions.EXITED_TTL_S                      # it ran for ten minutes
        shell_sessions.shell_list()
        self.assertIn("RESULT", shell_sessions.shell_poll(s.id))
        s.ended -= 2 * shell_sessions.EXITED_TTL_S                        # and ended ten minutes ago
        shell_sessions.shell_list()
        self.assertIn("unknown shell session", shell_sessions.shell_poll(s.id))


class MemoryTest(Base):
    def setUp(self):
        super().setUp()
        self.file = memory.user_memory_path()
        self.file.parent.mkdir(parents=True)
        self.file.write_text("## Facts\n- [2026-01-01] likes tea\n- [2026-01-02] team lead is Sam\n- 2026-01-03: a steady job\n- [2026-01-04] Sam likes coffee\n")

    def test_a_word_is_a_whole_word(self):
        self.assertIn("Forgot 1", memory.forget("tea"))
        self.assertEqual(len(self.file.read_text().splitlines()), 4)
        kept = list((self.tmp / "workspace/.history/notes").iterdir())
        self.assertEqual(len(kept), 1)
        self.assertIn("likes tea", kept[0].read_text())
        self.assertEqual(kept[0].stat().st_mode & 0o777, 0o600)

    def test_several_matches_are_listed_and_kept(self):
        before = self.file.read_text()
        said = memory.forget("Sam")
        self.assertIn("Nothing was forgotten", said)
        self.assertIn("team lead is Sam", said)
        self.assertEqual(self.file.read_text(), before)
        self.assertIn("Forgot 1", memory.forget("team lead is Sam"))
        self.assertIn("Forgot 1", memory.forget("a steady job"))


class SavedChatsTest(Base):
    def typed(self, line):
        import io
        from rich.console import Console
        out = io.StringIO()
        with mock.patch.object(cerys, "console", Console(file=out, width=300, no_color=True)):
            self.assertTrue(cerys.handle_command(line, ""))
        return out.getvalue()

    def test_every_name_is_one_the_cleanup_finds(self):
        self.addCleanup(cerys.conversation.clear)
        cerys.conversation[:] = [{"role": "user", "content": "about the garden"}]
        for name in ("/save garden", "/save", "/save conversation_x.json"):
            self.typed(name)
        files = sorted(p.name for p in self.cache.iterdir())
        self.assertEqual(len(files), 3)
        self.assertTrue(all(re.fullmatch(r"conversation_[^_].*\.json", f) for f in files), files)
        self.assertEqual({p.stat().st_mode & 0o777 for p in self.cache.iterdir()}, {0o600})
        for name in ("garden", "conversation_garden.json"):
            cerys.conversation.clear()
            self.assertIn("Loaded 1", self.typed(f"/load {name}"))
        (self.cache / "older").write_text(json.dumps({"conversation": [{"role": "user", "content": "x"}] * 2}))
        self.assertIn("Loaded 2", self.typed("/load older"))              # saved before this rule

    def test_the_cache_is_the_one_it_is_told(self):
        env = {**os.environ, "CERYS_CACHE_DIR": str(self.tmp / "own")}
        r = subprocess.run([sys.executable, "-c", "import cerys; print(cerys.CACHE_DIR)"], env=env, cwd=Path(cerys.__file__).parent, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.stdout.strip().splitlines()[-1], str(self.tmp / "own"), r.stderr[-300:])


class SelfEditTest(Base):
    """/selfedit in a copy of the layout: her source is a folder of a bigger repository."""

    def test_grant_and_rollback_touch_only_her_source(self):
        repo, desk = self.tmp / "repo", self.tmp / "repo/desk"
        desk.mkdir(parents=True)
        git = lambda *a: subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *a], check=True, capture_output=True, text=True).stdout  # noqa: E731
        rule = repo / "scripts/send_rule.py"
        rule.parent.mkdir()
        (desk / "a.py").write_text("one\n"), (repo / "other.txt").write_text("one\n"), rule.write_text("one\n")
        git("init", "-q"), git("add", "-A"), git("commit", "-qm", "start")
        saved = SavedChatsTest.typed
        self.addCleanup(cerys._safety.revoke_selfedit)
        with mock.patch.object(cerys, "REPO", desk), mock.patch.object(cerys, "GIT_ROOT", repo), mock.patch.object(cerys, "ask", return_value="y"):
            self.assertIn("GRANTED", saved(self, "/selfedit make it say two"))
            (desk / "a.py").write_text("two\n"), (desk / "b.py").write_text("new\n"), (repo / "other.txt").write_text("someone else's work\n"), rule.unlink()
            git("add", "-A"), git("commit", "-qm", "both")
            self.assertIn("Rolled back", saved(self, "/selfedit rollback"))
        self.assertEqual((desk / "a.py").read_text(), "one\n")
        self.assertFalse((desk / "b.py").exists())
        self.assertEqual(rule.read_text(), "one\n")                    # her guard's shared rules come back with it
        self.assertEqual((repo / "other.txt").read_text(), "someone else's work\n")

    def test_her_real_source_is_in_a_repository(self):
        self.assertIsNotNone(cerys.GIT_ROOT)


class SmallThingsTest(Base):
    def test_the_search_model_comes_from_the_disk(self):
        asked = []

        def model(name, **kw):
            asked.append((name, kw))
            return "model"
        pinned = self.tmp / "all-MiniLM-L6-v2"
        pins = types.SimpleNamespace(MINILM={"dir": "all-MiniLM-L6-v2"}, cached=lambda pin: pinned)
        with mock.patch.dict(sys.modules, {"sentence_transformers": types.SimpleNamespace(SentenceTransformer=model)}), \
             mock.patch.object(rag, "_pins", return_value=pins), mock.patch.object(rag, "_embed_model", None):
            self.assertEqual(rag._get_embed_model(), "model")
        self.assertEqual(asked, [(str(pinned), {"local_files_only": True})])

        with mock.patch.dict(sys.modules, {"sentence_transformers": types.SimpleNamespace(SentenceTransformer=model)}), \
             mock.patch.object(rag, "_pins", return_value=types.SimpleNamespace(MINILM={"dir": "all-MiniLM-L6-v2"}, cached=lambda pin: None)), \
             mock.patch.object(rag, "_embed_model", None):
            with self.assertRaises(rag.RagError):
                rag._get_embed_model()                 # never downloads on its own

    def test_an_editor_with_her_source_open_is_not_a_repl(self):
        def running(line):
            with mock.patch.object(wake_daemon.subprocess, "run", return_value=mock.Mock(stdout=line)):
                return wake_daemon.repl_running()
        for line in ("12 nvim /home/x/desk/cerys.py\n", "12 grep -n x desk/cerys.py\n", "12 /usr/bin/python -m pytest tests/test_x.py cerys.pyc\n"):
            self.assertFalse(running(line), line)
        for line in ("12 /home/x/venv/bin/python /home/x/desk/cerys.py --tui\n", "12 python3.14 -u cerys.py\n"):
            self.assertTrue(running(line), line)

    def test_a_search_that_leaves_for_duckduckgo_says_so(self):
        # Local-only by default: with SearXNG down, no query reaches DuckDuckGo unless explicitly opted in.
        with mock.patch.object(web_tools, "_searxng_search", side_effect=web_tools.WebError("down")), \
             mock.patch.object(web_tools, "_ddg_search", return_value="[1] Duck") as ddg:
            out = web_tools.web_search("hello there")
            self.assertIn("Search error", out)
            ddg.assert_not_called()
        with mock.patch.object(web_tools, "_searxng_search", side_effect=web_tools.WebError("down")), \
             mock.patch.object(web_tools, "_ddg_search", return_value="[1] Duck"), \
             mock.patch.object(web_tools, "_search_cfg", return_value={**web_tools.SEARCH_DEFAULTS, "fallback": "ddg"}):
            self.assertIn("went to DuckDuckGo", web_tools.web_search("hello there"))
            self.assertEqual(web_tools.web_search("hello there"), "[1] Duck")      # from the cache: nothing left this time


if __name__ == "__main__":
    unittest.main()
