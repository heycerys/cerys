"""The shared surface registry (ADR-0019)."""

from __future__ import annotations

import unittest
from pathlib import Path

from shared import addons
from shared.surfaces import Surface, get_surface, headless_argv, ready_surfaces, surfaces


class SurfaceRegistryTest(unittest.TestCase):
    def test_cerys_is_first_and_every_module_is_declared(self):
        ids = [surface.id for surface in surfaces()]
        self.assertEqual(ids, ["cerys", "editor", *(row["tab"] for row in addons.found())])

    def test_every_surface_has_a_command_when_ready(self):
        for surface in surfaces():
            if surface.ready:
                self.assertTrue(surface.cmd, surface.id)
                self.assertTrue(surface.label)

    def test_lookup_is_case_insensitive_and_unknown_is_none(self):
        self.assertEqual(get_surface("CERYS").id, "cerys")
        self.assertIsNone(get_surface("nope"))

    def test_ready_surfaces_is_a_subset(self):
        everything = surfaces()
        ready = ready_surfaces()
        self.assertTrue(all(surface.ready for surface in ready))
        self.assertLessEqual(len(ready), len(everything))

    def test_cerys_headless_binds_the_root(self):
        cerys = Surface(id="cerys", label="Cerys", detail="",
                        cmd=("/usr/bin/cerys-app",), cwd=Path("/tmp"),
                        ready=True, hint="", headless="cerys-task")
        argv = headless_argv(cerys, "summarise the tree", root="/tmp/project")
        self.assertEqual(argv[argv.index("--task") + 1], "summarise the tree")
        self.assertEqual(argv[argv.index("--root") + 1], "/tmp/project")

    def test_editor_has_no_headless_path(self):
        editor = Surface(id="editor", label="Editor", detail="",
                          cmd=("/usr/bin/cerys-edit",), cwd=Path("/tmp"),
                          ready=True, hint="", headless=None)
        with self.assertRaises(ValueError):
            headless_argv(editor, "anything")

    def test_empty_task_is_refused(self):
        some = Surface(id="x", label="X", detail="", cmd=("/usr/bin/x",),
                       cwd=Path("/tmp"), ready=True, hint="", headless="cerys-task")
        with self.assertRaises(ValueError):
            headless_argv(some, "   ")

    def test_unready_surface_is_refused(self):
        missing = Surface(id="x", label="X", detail="", cmd=(), cwd=Path("/"),
                          ready=False, hint="install", headless="cerys-task")
        with self.assertRaises(ValueError):
            headless_argv(missing, "example.com")


if __name__ == "__main__":
    unittest.main()
