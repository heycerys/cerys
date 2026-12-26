"""P5.2 — semantic memory search and durable goals."""

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import cerys
import goals
import memory
import rag
import safety
import tools


class _Vec(list):
    def tolist(self):
        return list(self)


class KeywordModel:
    """Tiny deterministic embedding model: synonym pairs share an axis (no real model/network)."""

    def __init__(self):
        self.calls = 0
        self.texts = 0

    def encode(self, texts, show_progress_bar=False):
        self.calls += 1
        self.texts += len(texts)
        out = []
        for text in texts:
            low = str(text or "").lower()
            if "kubernetes" in low or "orchestration" in low:
                vec = [1.0, 0.0, 0.0]
            elif "fish" in low or "shell" in low:
                vec = [0.0, 1.0, 0.0]
            else:
                vec = [0.0, 0.0, 1.0]
            out.append(_Vec(vec))
        return out


class SemanticMemoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.workdir = self.base / "proj"
        self.workdir.mkdir()
        self._env = {k: os.environ.get(k) for k in
                     ("CERYS_USER_MEMORY", "CERYS_DESK_CONFIG_DIR", "CERYS_CACHE_DIR")}
        os.environ["CERYS_USER_MEMORY"] = str(self.base / "user-memory.md")
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(self.base / "cfg")
        os.environ["CERYS_CACHE_DIR"] = str(self.base / "cache")
        # recall_memory reads the project memory of the current folder: keep the repo's own CERYS.md out of the ranking
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.workdir)
        memory._SEMANTIC_CACHE.clear()
        self._rag_model = rag._embed_model
        self.model = KeywordModel()
        rag._embed_model = self.model

    def tearDown(self):
        rag._embed_model = self._rag_model
        memory._SEMANTIC_CACHE.clear()
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_semantic_recall_ranks_unrelated_words_up(self):
        memory.remember("The deployment uses Kubernetes clusters", scope="user", workdir=str(self.workdir))
        memory.remember("The owner prefers fish shell", scope="user", workdir=str(self.workdir))
        # lexical search finds no substring match for the query
        lexical = memory.recall("container orchestration", workdir=str(self.workdir))
        self.assertIn("No memory matches", lexical)
        out = tools.TOOLS["recall_memory"]["function"]("container orchestration", semantic=True)
        self.assertIn("Semantic memory matches", out)
        self.assertIn("Kubernetes", out)
        self.assertLess(out.index("Kubernetes"), out.index("fish shell"))
        # the function bound in cerys accepts semantic=True too
        cerys.TOOLS["recall_memory"]["function"] = memory.tool_recall
        out2 = memory.tool_recall("container orchestration", semantic=True)
        self.assertIn("Kubernetes", out2)
        self.assertIn("[1.00]", out)

    def test_memory_dedupe_forget_and_safety(self):
        self.assertIn("Remembered (user)", memory.remember(
            "The deployment uses Kubernetes clusters", scope="user", workdir=str(self.workdir)))
        out = memory.remember("The deployment uses Kubernetes clusters", scope="user",
                              workdir=str(self.workdir))
        self.assertIn("Already remembered (user)", out)
        self.assertEqual(memory.user_memory_path().read_text().count("Kubernetes"), 1)
        memory.remember("The owner prefers fish shell", scope="user", workdir=str(self.workdir))
        out = memory.forget("fish shell", scope="user", workdir=str(self.workdir))
        self.assertIn("Forgot 1 memory entry", out)
        text = memory.user_memory_path().read_text()
        self.assertNotIn("fish shell", text)
        self.assertIn("Kubernetes", text)
        self.assertIn("No memory entries matched", memory.forget(
            "nothing here", scope="user", workdir=str(self.workdir)))
        self.assertTrue(memory.forget("", workdir=str(self.workdir)).startswith("Error:"))
        (self.workdir / "CERYS.md").write_text("# Notes\n\n- keep this\n- drop that\n")
        self.assertIn("Forgot 1 memory entry", memory.forget(
            "drop that", scope="project", workdir=str(self.workdir)))
        self.assertIn("keep this", (self.workdir / "CERYS.md").read_text())
        self.assertNotIn("drop that", (self.workdir / "CERYS.md").read_text())
        self.assertEqual(memory.user_memory_path().stat().st_mode & 0o777, 0o600)
        self.assertIn("forget_memory", safety.LOCAL_WRITE_TOOLS)
        self.assertIn("forget_memory", tools.TOOLS)
        self.assertIsNotNone(tools.TOOLS["forget_memory"]["function"])
        s = safety.Safety([self.workdir], trust=True)
        self.assertEqual(s.check("plan", "forget_memory", {"fact": "x"})[0], "blocked")

    def test_semantic_fallback_and_empty_cases(self):
        self.assertEqual(memory.recall_semantic("", str(self.workdir)),
                         "Error: give a query to search memory.")
        self.assertIn("No memory entries", memory.recall_semantic("x", str(self.workdir)))
        memory.remember("The owner prefers fish shell", scope="user", workdir=str(self.workdir))
        with mock.patch.object(rag, "_get_embed_model", side_effect=ImportError("no model")):
            memory._SEMANTIC_CACHE.clear()
            out = memory.recall("fish", workdir=str(self.workdir), semantic=True)
        self.assertIn("Semantic memory search unavailable", out)
        self.assertIn("fish shell", out)
        # schema exposes the optional boolean
        schema = {t["function"]["name"]: t["function"] for t in tools.build_ollama_tools()}
        self.assertEqual(schema["recall_memory"]["parameters"]["properties"]["semantic"]["type"],
                         "boolean")
        # project memory entries are included too
        (self.workdir / "CERYS.md").write_text("# Notes\n\n- Uses Kubernetes orchestration\n")
        memory._SEMANTIC_CACHE.clear()
        out = memory.recall_semantic("container orchestration", str(self.workdir))
        self.assertIn("project CERYS.md", out)


class GoalsBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.cfg = self.base / "cfg"
        self.cfg.mkdir(mode=0o700)
        self._env = {k: os.environ.get(k) for k in
                     ("CERYS_DESK_CONFIG_DIR", "CERYS_GOALS_FILE", "CERYS_CACHE_DIR")}
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(self.cfg)
        os.environ["CERYS_CACHE_DIR"] = str(self.base / "cache")
        os.environ.pop("CERYS_GOALS_FILE", None)

    def tearDown(self):
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()


class GoalsTest(GoalsBase):
    def test_create_update_list_get_delete_owner_only(self):
        out = tools.goal_create("Ship P5", "details line\nsecond line")
        self.assertIn("Created goal G1: Ship P5", out)
        self.assertIn("Created goal G2: Learn", tools.goal_create("Learn"))
        path = goals.store_path()
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(path.parent.stat().st_mode & 0o777, 0o700)
        listing = tools.goal_list()
        self.assertIn("G1 [active] Ship P5", listing)
        self.assertIn("G2 [active] Learn", listing)
        self.assertIn("Updated goal G1 (status=done, note added)",
                      tools.goal_update("G1", status="done", note="finished it"))
        self.assertIn("G1 [done] Ship P5", tools.goal_list("done"))
        self.assertNotIn("G2", tools.goal_list("done"))
        full = tools.goal_get("1")
        self.assertIn("G1 [done] Ship P5", full)
        self.assertIn("finished it", full)
        data = json.loads(path.read_text())
        self.assertTrue(data["goals"][0]["details"].startswith("details line"))
        self.assertIn("finished it", data["goals"][0]["details"])
        self.assertIn("Updated goal G1 (title)", tools.goal_update("G1", title="Ship P5 done"))
        self.assertIn("Deleted goal G2", tools.goal_delete("G2"))
        self.assertIn("unknown goal id", tools.goal_get("G2"))
        self.assertTrue(tools.goal_update("G1").startswith("Error: nothing to update"))
        self.assertTrue(tools.goal_update("G1", status="bogus").startswith("Error: unknown status"))
        self.assertTrue(tools.goal_create("").startswith("Error:"))
        self.assertTrue(tools.goal_list("bogus").startswith("Error:"))
        self.assertIn("No goals", tools.goal_list("paused"))
        # goal_remind creates a local reminder and records it on the goal
        out = tools.goal_remind("G1", "in 10 minutes")
        self.assertIn("Reminder #1 set", out)
        self.assertIn("goal G1: Ship P5", out)
        self.assertIn("Goal G1: Ship P5", tools.list_reminders())
        self.assertIn("Reminder #1", tools.goal_get("G1"))
        self.assertTrue(tools.goal_remind("G9", "in 10 minutes").startswith("Error: unknown goal"))
        self.assertTrue(tools.goal_remind("G1", "not a time").startswith("Error:"))
        self.assertIn("goal_remind", safety.LOCAL_WRITE_TOOLS)
        self.assertEqual(safety.Safety([self.base], trust=True).check(
            "plan", "goal_remind", {"goal_id": "G1", "when": "in 10 minutes"})[0], "blocked")
        # secrets are redacted before storage/display
        out = tools.goal_create("token", "API_KEY = supersecret123456")  # check_private: ok (fake key: tests redaction)
        self.assertNotIn("supersecret123456", out)
        self.assertNotIn("supersecret123456", path.read_text())
        self.assertIn("[REDACTED:secret]", path.read_text())

    def test_caps_prune_and_symlink_refusal(self):
        old = goals.MAX_GOALS
        try:
            goals.MAX_GOALS = 2
            tools.goal_create("one")
            tools.goal_create("two")
            out = tools.goal_create("three")
            self.assertIn("already 2 goals", out)
        finally:
            goals.MAX_GOALS = old
        # closed goals older than the retention window are pruned on save
        path = goals.store_path()
        data = json.loads(path.read_text())
        for g in data["goals"]:
            g["status"] = "done"
            g["updated"] = time.time() - 200 * 86400
        path.write_text(json.dumps(data))
        os.chmod(path, 0o600)
        tools.goal_create("fresh")
        rows = json.loads(path.read_text())["goals"]
        self.assertEqual([g["title"] for g in rows], ["fresh"])
        # symlinked store refused
        target = self.base / "target.json"
        target.write_text("{}")
        link = self.base / "link.json"
        link.symlink_to(target)
        os.environ["CERYS_GOALS_FILE"] = str(link)
        self.assertTrue(tools.goal_create("nope").startswith("Error:"))
        self.assertIn("symlink", tools.goal_create("nope"))

    def test_prompt_block_slash_command_safety_and_lazy(self):
        self.assertEqual(cerys._goals_block(), "")
        tools.goal_create("Keep Cerys fast", "no regressions")
        tools.goal_create("Second", "")
        block = cerys._goals_block()
        self.assertIn("## Durable goals", block)
        self.assertIn("Keep Cerys fast", block)
        prompt = cerys.build_system_prompt("", native=False)
        self.assertIn("Keep Cerys fast", prompt)
        # completing all goals removes the prompt block (done goals stay in storage)
        tools.goal_update("G1", status="done")
        prompt = cerys.build_system_prompt("", native=False)
        self.assertIn("Second", prompt)
        tools.goal_update("G2", status="abandoned")
        self.assertEqual(cerys._goals_block(), "")
        fake = mock.Mock()
        with mock.patch.object(cerys, "console", fake):
            self.assertTrue(cerys.handle_command("/goals", "done"))
            printed = fake.print.call_args.args[0]
            self.assertIn("G1 [done] Keep Cerys fast", printed)
        for name in ("goal_list", "goal_get"):
            self.assertIn(name, safety.NEUTRAL_TOOLS)
            self.assertIn(name, tools.TOOLS)
        for name in ("goal_create", "goal_update", "goal_delete"):
            self.assertIn(name, safety.LOCAL_WRITE_TOOLS)
            self.assertIn(name, tools.TOOLS)
        s = safety.Safety([Path.cwd()], trust=True)
        self.assertEqual(s.check("plan", "goal_list", {})[0], "allow")
        self.assertEqual(s.check("plan", "goal_create", {"title": "x"})[0], "blocked")
        env = dict(os.environ)
        env.update({"CERYS_ENGINE_CONFIG": str(self.base / "no-engine.json")})
        script = ("import sys; sys.path.insert(0, %r); import tools; "
                  "print('goals' in sys.modules)") % str(Path(tools.__file__).resolve().parent)
        r = subprocess.run([sys.executable, "-c", script], env=env,
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False")


if __name__ == "__main__":
    unittest.main()
