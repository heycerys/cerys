"""Kitty presentation tests (no display, no real kitty instance)."""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

from shared.surfaces import Surface
from shared.workspace import KittyPresenter, WorkspaceError


def surface(name: str, *, ready: bool = True) -> Surface:
    return Surface(id=name, label=name.title(), detail="test",
                   cmd=("/bin/sh", "-c", "sleep 30"), cwd=Path("/tmp"),
                   ready=ready, hint="install it")


KITTY = sys.executable             # any program that is there: FakeRun never starts it


class FakeWorkspace:
    def __init__(self):
        self.tmux = "/usr/bin/tmux"
        self.server = "test"
        self.ensured = None
        self.grouped: list[str] = []

    def ensure(self, surfaces):
        self.ensured = list(surfaces)

    def grouped_session(self, surface_id):
        self.grouped.append(surface_id)
        return f"cerys-view-{surface_id}"


class FakeRun:
    def __init__(self, returncode=0):
        self.returncode = returncode
        self.argv = None
        self.text = ""

    def __call__(self, argv, timeout=20.0):
        self.argv = list(argv)
        path = Path(argv[argv.index("--session") + 1])
        self.text = path.read_text(encoding="utf-8")
        return subprocess.CompletedProcess(argv, self.returncode,
                                           stdout="", stderr="boom")


class KittyPresenterTest(unittest.TestCase):
    def test_session_text_maps_each_module_to_a_grouped_tmux_session(self):
        workspace = FakeWorkspace()
        presenter = KittyPresenter(workspace, kitty=KITTY,
                                   run=FakeRun())
        text = presenter.session_text([surface("cerys"), surface("editor")])
        self.assertIn("new_tab cerys", text)
        self.assertIn("new_tab editor", text)
        self.assertIn("attach-session", text)
        self.assertIn("cerys-view-cerys", text)
        self.assertIn("cerys-view-editor", text)
        self.assertEqual(workspace.grouped, ["cerys", "editor"])

    def test_open_writes_a_private_session_file_and_launches_kitty(self):
        workspace = FakeWorkspace()
        run = FakeRun()
        presenter = KittyPresenter(workspace, kitty=KITTY, run=run)
        count = presenter.open([surface("cerys"), surface("editor")])
        self.assertEqual(count, 2)
        self.assertEqual(workspace.ensured[0].id, "cerys")
        self.assertEqual(run.argv[:3], [KITTY, "--detach", "--session"])
        self.assertIn("new_tab editor", run.text)
        self.assertFalse(Path(run.argv[3]).exists())

    def test_unready_surfaces_are_skipped(self):
        workspace = FakeWorkspace()
        presenter = KittyPresenter(workspace, kitty=KITTY,
                                   run=FakeRun())
        text = presenter.session_text([surface("cerys"),
                                       surface("editor", ready=False)])
        self.assertIn("new_tab cerys", text)
        self.assertNotIn("new_tab editor", text)

    def test_no_ready_surfaces_is_an_error(self):
        presenter = KittyPresenter(FakeWorkspace(), kitty=KITTY,
                                   run=FakeRun())
        with self.assertRaises(WorkspaceError):
            presenter.open([surface("editor", ready=False)])

    def test_missing_kitty_is_an_error(self):
        presenter = KittyPresenter(FakeWorkspace(), kitty="/definitely/not/kitty",
                                   run=FakeRun())
        with self.assertRaises(WorkspaceError):
            presenter.open([surface("cerys")])

    def test_kitty_failure_surfaces_stderr(self):
        presenter = KittyPresenter(FakeWorkspace(), kitty=KITTY,
                                   run=FakeRun(returncode=2))
        with self.assertRaises(WorkspaceError) as caught:
            presenter.open([surface("cerys")])
        self.assertIn("boom", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
