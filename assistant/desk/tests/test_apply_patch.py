"""P1.7 — transactional multi-file apply_patch (temp dirs only)."""

import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import cerys
import safety
import session as session_mod
import tools
from safety import Safety

REPO = Path(__file__).resolve().parent.parent


class ApplyPatchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.prev_project = tools.PROJECT_DIR
        tools.PROJECT_DIR = str(self.root)
        tools._READ_FILES.clear()
        (self.root / "existing.txt").write_text("old line\n", encoding="utf-8")
        (self.root / "gone.txt").write_text("bye\n", encoding="utf-8")
        (self.root / "move_me.txt").write_text("moved content\n", encoding="utf-8")
        (self.root / "m.py").write_text("x = 1\n", encoding="utf-8")

    def tearDown(self):
        tools.PROJECT_DIR = self.prev_project
        tools._READ_FILES.clear()
        self.tmp.cleanup()

    def test_add_update_delete_move_in_one_atomic_patch(self):
        for name in ("existing.txt", "gone.txt", "move_me.txt"):
            self.assertIn("File:", tools.read_file(name))
        patch = """*** Begin Patch
*** Add File: added.txt
+hello
+world
*** Update File: existing.txt
@@
-old line
+new line
*** Delete File: gone.txt
*** Update File: move_me.txt
*** Move to: moved/move_me.txt
*** End Patch
"""
        out = tools.execute_tool("apply_patch", {"patch": patch})
        self.assertIn("Applied patch", out)
        self.assertIn("A added.txt", out)
        self.assertIn("M existing.txt", out)
        self.assertIn("D gone.txt", out)
        self.assertIn("R move_me.txt -> moved/move_me.txt", out)
        self.assertEqual((self.root / "added.txt").read_text(), "hello\nworld\n")
        self.assertEqual((self.root / "existing.txt").read_text(), "new line\n")
        self.assertFalse((self.root / "gone.txt").exists())
        self.assertFalse((self.root / "move_me.txt").exists())
        self.assertEqual((self.root / "moved/move_me.txt").read_text(), "moved content\n")
        # read state updated: the added/moved-dest files can now be patched directly
        out2 = tools.execute_tool("apply_patch", {"patch": (
            "*** Begin Patch\n*** Update File: added.txt\n@@\n-world\n+there\n*** End Patch\n")})
        self.assertIn("Applied patch", out2)
        self.assertEqual((self.root / "added.txt").read_text(), "hello\nthere\n")

    def test_update_move_with_hunk(self):
        tools.read_file("move_me.txt")
        patch = ("*** Begin Patch\n*** Update File: move_me.txt\n*** Move to: renamed.txt\n"
                 "@@\n-moved content\n+new content\n*** End Patch\n")
        out = tools.execute_tool("apply_patch", {"patch": patch})
        self.assertIn("Applied patch", out)
        self.assertEqual((self.root / "renamed.txt").read_text(), "new content\n")
        self.assertFalse((self.root / "move_me.txt").exists())

    def test_read_before_edit_is_enforced(self):
        patch = "*** Begin Patch\n*** Update File: existing.txt\n@@\n-old line\n+new\n*** End Patch\n"
        out = tools.execute_tool("apply_patch", {"patch": patch})
        self.assertIn("read-before-edit", out)
        self.assertEqual((self.root / "existing.txt").read_text(), "old line\n")
        tools.read_file("existing.txt")
        out = tools.execute_tool("apply_patch", {"patch": patch})
        self.assertIn("Applied patch", out)
        self.assertEqual((self.root / "existing.txt").read_text(), "new\n")
        # delete also requires a read
        patch_del = "*** Begin Patch\n*** Delete File: gone.txt\n*** End Patch\n"
        self.assertIn("read-before-edit", tools.execute_tool("apply_patch", {"patch": patch_del}))
        self.assertTrue((self.root / "gone.txt").exists())
        tools.read_file("gone.txt")
        self.assertIn("Applied patch", tools.execute_tool("apply_patch", {"patch": patch_del}))

    def test_fuzzy_whitespace_update_reuses_edit_file_helpers(self):
        f = self.root / "f.py"
        f.write_text("class A:\n    def f(self):\n        x = 1\n", encoding="utf-8")
        tools.read_file("f.py")
        patch = ("*** Begin Patch\n*** Update File: f.py\n@@\n"
                 " def f(self):\n-    x = 1\n+    x = 5\n*** End Patch\n")
        out = tools.execute_tool("apply_patch", {"patch": patch})
        self.assertIn("Applied patch", out)
        self.assertIn("        x = 5\n", f.read_text())

    def test_failed_patch_leaves_no_partial_writes(self):
        tools.read_file("existing.txt")
        tools.read_file("m.py")
        patch = """*** Begin Patch
*** Add File: brand_new.txt
+should not exist
*** Update File: existing.txt
@@
-old line
+new line
*** Update File: m.py
@@
-this is not in the file
+x = 2
*** End Patch
"""
        out = tools.execute_tool("apply_patch", {"patch": patch})
        self.assertIn("hunk 1", out)
        self.assertIn("No files were modified", out)
        self.assertFalse((self.root / "brand_new.txt").exists())
        self.assertEqual((self.root / "existing.txt").read_text(), "old line\n")
        self.assertEqual((self.root / "m.py").read_text(), "x = 1\n")

    def test_commit_failure_rolls_back_every_file_and_removes_temps(self):
        tools.read_file("existing.txt")
        patch = """*** Begin Patch
*** Add File: new_a.txt
+alpha
*** Update File: existing.txt
@@
-old line
+new line
*** End Patch
"""
        real_replace = os.replace
        calls = {"n": 0}

        def flaky(src, dst):
            # Only count the patch commit replaces inside the project root (checkpoint
            # snapshots may also call os.replace in the cache directory).
            if Path(dst).parent == self.root:
                calls["n"] += 1
                if calls["n"] == 2:
                    raise OSError("disk full")
            return real_replace(src, dst)

        with mock.patch("tools.os.replace", side_effect=flaky):
            out = tools.execute_tool("apply_patch", {"patch": patch})
        self.assertIn("Error applying patch", out)
        self.assertIn("No files were modified", out)
        self.assertFalse((self.root / "new_a.txt").exists())
        self.assertEqual((self.root / "existing.txt").read_text(), "old line\n")
        leftovers = list(self.root.glob("*.cerys-patch")) + list(self.root.glob(".*.cerys-patch"))
        self.assertEqual(leftovers, [])

    def test_python_syntax_error_blocks_the_whole_patch(self):
        tools.read_file("m.py")
        patch = """*** Begin Patch
*** Add File: other.txt
+still should not appear
*** Update File: m.py
@@
-x = 1
+def broken(:
*** End Patch
"""
        out = tools.execute_tool("apply_patch", {"patch": patch})
        self.assertIn("compile", out)
        self.assertIn("No files were modified", out)
        self.assertFalse((self.root / "other.txt").exists())
        self.assertEqual((self.root / "m.py").read_text(), "x = 1\n")

    def test_malformed_conflicts_and_edges(self):
        self.assertIn("empty", tools.apply_patch(""))
        self.assertIn("unknown patch marker", tools.apply_patch("*** Begin Patch\n*** Nope\n*** End Patch"))
        self.assertIn("Update File", tools.apply_patch("*** Begin Patch\n*** Update File: missing.txt\n@@\n-a\n+b\n*** End Patch"))
        tools.read_file("existing.txt")
        self.assertIn("already exists", tools.apply_patch(
            "*** Begin Patch\n*** Add File: existing.txt\n+x\n*** End Patch"))
        tools.read_file("move_me.txt")
        self.assertIn("destination already exists", tools.apply_patch(
            "*** Begin Patch\n*** Update File: move_me.txt\n*** Move to: existing.txt\n*** End Patch"))
        self.assertIn("more than once", tools.apply_patch(
            "*** Begin Patch\n*** Update File: existing.txt\n@@\n-old line\n+new\n"
            "*** Update File: existing.txt\n@@\n-new\n+newer\n*** End Patch"))
        tools.read_file("gone.txt")
        self.assertIn("file not found", tools.apply_patch(
            "*** Begin Patch\n*** Delete File: nope.txt\n*** End Patch"))
        # Add File without Begin/End markers is tolerated
        out = tools.apply_patch("*** Add File: loose.txt\n+loose\n")
        self.assertIn("Applied patch", out)
        self.assertEqual((self.root / "loose.txt").read_text(), "loose\n")

    def test_diff_output_is_capped(self):
        lines = "\n".join(f"+line-{i:04d}-" + "x" * 20 for i in range(400))
        out = tools.execute_tool("apply_patch", {
            "patch": f"*** Begin Patch\n*** Add File: big.txt\n{lines}\n*** End Patch\n"})
        self.assertIn("Applied patch", out)
        self.assertIn("[...patch diff truncated]", out)
        self.assertLess(len(out), 9000)

    def test_safety_plan_attachment_sensitive_protected_and_trust(self):
        s_ask = Safety([self.root], trust=False)
        s_trust = Safety([self.root], trust=True)
        patch = "*** Begin Patch\n*** Update File: existing.txt\n@@\n-old line\n+new\n*** End Patch\n"
        self.assertEqual(s_ask.check("plan", "apply_patch", {"patch": patch})[0], "blocked")
        self.assertIn("apply_patch", safety.WRITE_TOOLS)

        # read-only attachment root: blocked, never even offered as a confirmation
        attach = self.root.parent / "attach"
        attach.mkdir(exist_ok=True)
        (attach / "note.txt").write_text("note\n")
        s_ask.add_read_root(attach)
        s_trust.add_read_root(attach)
        apatch = f"*** Begin Patch\n*** Update File: {attach / 'note.txt'}\n@@\n-note\n+x\n*** End Patch\n"
        for s in (s_ask, s_trust):
            verdict, reason = s.check("chat", "apply_patch", {"patch": apatch})
            self.assertEqual(verdict, "blocked")
            self.assertIn("read-only", reason.lower())

        # sensitive target confirms even in trust mode
        spatch = f"*** Begin Patch\n*** Update File: {self.root / '.env'}\n@@\n-a\n+b\n*** End Patch\n"
        for s in (s_ask, s_trust):
            self.assertEqual(s.check("chat", "apply_patch", {"patch": spatch})[0], "confirm")
        # protected own source confirms unless /selfedit granted
        ppatch = f"*** Begin Patch\n*** Update File: {REPO / 'cerys.py'}\n@@\n-a\n+b\n*** End Patch\n"
        verdict, reason = s_trust.check("chat", "apply_patch", {"patch": ppatch})
        self.assertEqual(verdict, "confirm")
        self.assertIn("own source", reason)
        s_trust.grant_selfedit("test", "abc")
        self.assertEqual(s_trust.check("chat", "apply_patch", {"patch": ppatch})[0], "allow")
        # ordinary patch allowed in trust mode
        self.assertEqual(s_trust.check("chat", "apply_patch", {"patch": patch})[0], "allow")
        # malformed patch is left to the tool to report (no bogus path refusal)
        self.assertEqual(s_trust.check("chat", "apply_patch", {"patch": "garbage"})[0], "allow")

    def test_session_journals_diffs_and_reverts_added_update_delete(self):
        events = []
        session = session_mod.CerysSession()
        session.subscribe(events.append)
        try:
            tools.read_file("existing.txt")
            tools.read_file("gone.txt")
            patch = """*** Begin Patch
*** Add File: new.txt
+new file
*** Update File: existing.txt
@@
-old line
+new line
*** Delete File: gone.txt
*** End Patch
"""
            cerys.RAIL.tool("apply_patch", {"patch": patch})
            out = tools.apply_patch(patch)
            cerys.RAIL.result(out)
            diffs = {e["path"] for e in events if e["type"] == "diff"}
            self.assertIn(str(self.root / "new.txt"), diffs)
            self.assertIn(str(self.root / "existing.txt"), diffs)
            self.assertIn(str(self.root / "gone.txt"), diffs)
            self.assertEqual(len(session.pending_edits()), 3)
            # revert added file removes it; update restores text; delete restores file
            self.assertTrue(session.revert(str(self.root / "new.txt")))
            self.assertFalse((self.root / "new.txt").exists())
            self.assertTrue(session.revert(str(self.root / "existing.txt")))
            self.assertEqual((self.root / "existing.txt").read_text(), "old line\n")
            self.assertTrue(session.revert(str(self.root / "gone.txt")))
            self.assertEqual((self.root / "gone.txt").read_text(), "bye\n")
            self.assertEqual(session.pending_edits(), [])
        finally:
            session.close()

    def test_apply_patch_paths_helper(self):
        patch = ("*** Begin Patch\n*** Add File: a.txt\n+x\n*** Update File: existing.txt\n"
                 "@@\n-old line\n+new\n*** Update File: move_me.txt\n*** Move to: b.txt\n*** End Patch\n")
        paths = tools.apply_patch_paths(patch)
        self.assertEqual(paths, [str(self.root / "a.txt"), str(self.root / "existing.txt"),
                                 str(self.root / "move_me.txt"), str(self.root / "b.txt")])
        self.assertEqual(tools.apply_patch_paths("garbage"), [])

    def test_patch_is_registered_with_compact_schema(self):
        schema = {t["function"]["name"]: t["function"] for t in tools.build_ollama_tools()}
        self.assertIn("apply_patch", schema)
        self.assertEqual(list(schema["apply_patch"]["parameters"]["required"]), ["patch"])


if __name__ == "__main__":
    unittest.main()
