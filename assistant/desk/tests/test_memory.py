import os
import tempfile
import unittest
from pathlib import Path

_TMP = tempfile.mkdtemp(prefix="cerys-test-mem-")
os.environ["CERYS_DESK_CONFIG_DIR"] = str(Path(_TMP) / "cfg")

import memory


class MemoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.workdir = self.tmp.name
        # clean the isolated user memory between tests
        um = memory.user_memory_path()
        if um.is_relative_to(Path.home()):
            self.fail("this would delete the owner's real memory; CERYS_USER_MEMORY has to be a throwaway file (conftest.py)")
        if um.exists():
            um.unlink()

    def tearDown(self):
        self.tmp.cleanup()

    def test_remember_and_recall_user_scope(self):
        memory.remember("The user prefers fish shell", scope="user", workdir=self.workdir)
        out = memory.recall("fish shell", workdir=self.workdir)
        self.assertIn("fish shell", out)

    def test_remember_project_scope_writes_cerys_md(self):
        memory.remember("Auth uses JWT tokens", scope="project", workdir=self.workdir)
        p = Path(self.workdir) / "CERYS.md"
        self.assertTrue(p.exists())
        self.assertIn("JWT", p.read_text())
        self.assertIn("JWT", memory.recall("JWT", workdir=self.workdir))

    def test_secrets_redacted_before_storage(self):
        out = memory.remember("API_KEY = sk-supersecretvalue1234567890", scope="user", workdir=self.workdir)  # check_private: ok (fake key: tests redaction)
        self.assertNotIn("supersecret", out)
        stored = memory.user_memory_path().read_text()
        self.assertNotIn("supersecret", stored)

    def test_user_memory_owner_only(self):
        memory.remember("fact one", scope="user", workdir=self.workdir)
        self.assertEqual(memory.user_memory_path().stat().st_mode & 0o777, 0o600)

    def test_startup_context_reads_project_memory(self):
        p = Path(self.workdir) / "CERYS.md"
        p.write_text("# Project\nUses PostgreSQL 16 and FastAPI.")
        ctx = memory.startup_context(self.workdir)
        self.assertIn("PostgreSQL", ctx["project"])

    def test_recall_no_match_is_honest(self):
        out = memory.recall("nothing matches this zzz", workdir=self.workdir)
        self.assertIn("No memory matches", out)

    def test_startup_context_assembles_user_memory(self):
        um = memory.user_memory_path()
        um.parent.mkdir(parents=True, exist_ok=True)
        um.write_text("## Profile\nprefers fish shell\n\n## Facts\n- [2026-01-01] uses Arch")
        ctx = memory.startup_context(self.workdir)
        self.assertIn("## Profile", ctx["user"])
        self.assertIn("prefers fish shell", ctx["user"])
        self.assertIn("uses Arch", ctx["user"])


class AssembleTest(unittest.TestCase):
    """The prompt block mirrors the brain: profile pinned, newest facts first (keep in sync)."""

    def test_profile_pinned_and_newest_facts_first(self):
        text = "## Profile\nworks nights\n\n## Facts\n" + \
            "\n".join(f"- [2026-01-{i:02d}] fact {i} " + "x" * 60 for i in range(1, 60))
        block = memory._assemble_memory(text)
        self.assertIn("works nights", block)
        self.assertIn("fact 59 ", block)          # newest kept
        self.assertNotIn("fact 1 ", block)        # oldest dropped when over budget
        self.assertIn("older fact(s) not shown", block)

    def test_profile_is_capped(self):
        block = memory._assemble_memory("## Profile\n" + "p" * (memory.PROFILE_MAX + 500))
        self.assertIn("[…]", block)
        self.assertLess(len(block), memory.PROFILE_MAX + 200)

    def test_legacy_ungrouped_bullets_are_facts(self):
        block = memory._assemble_memory("- [2025-01-01] old style fact")
        self.assertIn("old style fact", block)


class FakeBrain:
    """Stands in for the one brain: an in-memory memory file the desk reaches over the client."""

    def __init__(self):
        self.text = ""
        self.fail = False

    def get_memory(self) -> str:
        if self.fail:
            raise RuntimeError("the brain is offline")
        return self.text

    def remember(self, fact: str) -> str:
        if self.fail:
            raise RuntimeError("the brain is offline")
        if fact in self.text:
            return f"Already remembered: {fact}"
        self.text = (self.text.rstrip() + f"\n- [2026-01-01] {fact}").strip() + "\n"
        return f"Remembered: {fact}"

    def forget(self, fact: str) -> str:
        if self.fail:
            raise RuntimeError("the brain is offline")
        self.text = "\n".join(l for l in self.text.splitlines() if fact not in l)
        return "Forgot 1 memory entry."


class BrainMemoryTest(unittest.TestCase):
    """User memory routes through the brain (so the laptop shares it); offline = cached read, no writes."""

    def setUp(self):
        self._saved = {k: os.environ.get(k)
                       for k in ("CERYS_USER_MEMORY", "CERYS_USER_MEMORY_CACHE", "CERYS_CACHE_DIR")}
        os.environ.pop("CERYS_USER_MEMORY", None)   # brain mode (not the local test file)
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["CERYS_USER_MEMORY_CACHE"] = str(Path(self.tmp.name) / "cache.md")
        self.fake = FakeBrain()
        memory._brain_factory = lambda: self.fake

    def tearDown(self):
        memory._brain_factory = None
        for k, v in self._saved.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
        self.tmp.cleanup()

    def test_user_remember_routes_to_brain(self):
        out = memory.remember("builds on Arch", scope="user", workdir=self.tmp.name)
        self.assertIn("Remembered", out)
        self.assertIn("builds on Arch", self.fake.text)
        self.assertIn("builds on Arch", memory._read_cache())   # cache refreshed from the brain

    def test_recall_reads_the_brain(self):
        self.fake.text = "## Facts\n- [2026-01-01] prefers fish shell\n"
        self.assertIn("fish shell", memory.recall("fish shell", workdir=self.tmp.name))

    def test_startup_context_uses_the_brain(self):
        self.fake.text = "- [2026-01-01] wakes at six\n"
        self.assertIn("wakes at six", memory.startup_context(self.tmp.name)["user"])

    def test_offline_reads_cache_and_refuses_writes(self):
        self.fake.text = "- [2026-01-01] likes espresso\n"
        memory.startup_context(self.tmp.name)            # populates the cache from the brain
        self.fake.fail = True
        text, note = memory._read_user()
        self.assertIn("likes espresso", text)
        self.assertIn("cached", note)
        out = memory.remember("new thing while offline", scope="user", workdir=self.tmp.name)
        self.assertIn("Error", out)
        self.assertNotIn("new thing", memory._read_cache())   # nothing written while offline

    def test_offline_without_cache_is_honest(self):
        self.fake.fail = True
        text, note = memory._read_user()
        self.assertEqual(text, "")
        self.assertIn("offline", note)

    def test_local_mode_bypasses_the_brain(self):
        with tempfile.TemporaryDirectory() as d:
            os.environ["CERYS_USER_MEMORY"] = str(Path(d) / "mem.md")
            try:
                memory.remember("local only fact", scope="user", workdir=d)
                self.assertIn("local only fact", memory.user_memory_path().read_text())
                self.assertEqual(self.fake.text, "")          # the brain was never touched
            finally:
                os.environ.pop("CERYS_USER_MEMORY", None)


if __name__ == "__main__":
    unittest.main()
