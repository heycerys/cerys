"""Cerys's module tools (ADR-0019), with no tmux and no subprocess."""

from __future__ import annotations

import subprocess
import unittest
from pathlib import Path
from unittest import mock

import module_tools as workspace
from shared.surfaces import Surface


def surface(sid="garden", *, ready=True, headless="garden-plan"):
    return Surface(id=sid, label=sid.title(), detail="test",
                   cmd=("/bin/echo",), cwd=Path("/tmp"), ready=ready,
                   hint="install it", headless=headless)


class ModuleListTest(unittest.TestCase):
    def test_list_shows_state_and_automation(self):
        rows = [surface("cerys", headless="cerys-task"), surface("editor", headless=None)]
        with mock.patch.object(workspace, "surfaces", return_value=rows):
            text = workspace.tool_module_list()
        self.assertIn("cerys", text)
        self.assertIn("cerys-task", text)
        self.assertIn("tab only", text)

    def test_unavailable_row_shows_the_hint(self):
        with mock.patch.object(workspace, "surfaces",
                               return_value=[surface("garden", ready=False)]):
            text = workspace.tool_module_list()
        self.assertIn("unavailable", text)
        self.assertIn("install it", text)


class ModuleOpenTest(unittest.TestCase):
    def test_open_focuses_and_includes_all_ready_surfaces(self):
        ws = mock.Mock()
        with mock.patch.object(workspace, "_workspace", return_value=ws), \
             mock.patch.object(workspace, "get_surface", return_value=surface()), \
             mock.patch.object(workspace, "ready_surfaces", return_value=[surface()]):
            text = workspace.tool_module_open("plants")
        ws.open.assert_called_once()
        self.assertIn("focused", text)

    def test_open_unknown_module(self):
        with mock.patch.object(workspace, "get_surface", return_value=None), \
             mock.patch.object(workspace, "surfaces", return_value=[]):
            text = workspace.tool_module_open("nope")
        self.assertIn("unknown module", text)

    def test_open_unready_module(self):
        with mock.patch.object(workspace, "get_surface",
                               return_value=surface(ready=False)):
            text = workspace.tool_module_open("garden")
        self.assertIn("not available", text)

    def test_open_inside_editor_is_refused(self):
        with mock.patch.object(workspace, "_in_editor", return_value=True):
            text = workspace.tool_module_open("garden")
        self.assertIn("unavailable inside the editor", text)


class ModuleRespawnTest(unittest.TestCase):
    def test_respawn_calls_the_workspace_method(self):
        ws = mock.Mock()
        with mock.patch.object(workspace, "_workspace", return_value=ws), \
             mock.patch.object(workspace, "get_surface", return_value=surface()):
            text = workspace.tool_module_respawn("garden")
        ws.respawn.assert_called_once()
        self.assertIn("respawned", text)

    def test_respawn_unknown_module(self):
        with mock.patch.object(workspace, "get_surface", return_value=None), \
             mock.patch.object(workspace, "surfaces", return_value=[]):
            text = workspace.tool_module_respawn("nope")
        self.assertIn("unknown module", text)

    def test_respawn_unready_module(self):
        with mock.patch.object(workspace, "get_surface",
                               return_value=surface(ready=False)):
            text = workspace.tool_module_respawn("garden")
        self.assertIn("not available", text)

    def test_respawn_inside_editor_is_refused(self):
        with mock.patch.object(workspace, "_in_editor", return_value=True):
            text = workspace.tool_module_respawn("garden")
        self.assertIn("unavailable inside the editor", text)

    def test_respawn_reports_workspace_errors(self):
        ws = mock.Mock()
        ws.respawn.side_effect = workspace.WorkspaceError("not open")
        with mock.patch.object(workspace, "_workspace", return_value=ws), \
             mock.patch.object(workspace, "get_surface", return_value=surface()):
            text = workspace.tool_module_respawn("garden")
        self.assertIn("not open", text)


class ModuleRunTest(unittest.TestCase):
    def setUp(self):
        # What an add-on of the app's declares (its surface.py), whichever this computer has.
        for patch in (mock.patch.object(workspace, "headless_argv", lambda surface, task, root=None: ["/usr/bin/garden", "plan", task, "--no-network"]),):
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_declared_argv_is_run(self):
        done = subprocess.CompletedProcess(["garden"], 0, stdout="planned\n", stderr="")
        with mock.patch.object(workspace, "get_surface", return_value=surface()), \
             mock.patch.object(workspace.subprocess, "run", return_value=done) as run:
            text = workspace.tool_module_run("garden", "example.com")
        argv = run.call_args.args[0]
        self.assertIn("plan", argv)
        self.assertIn("example.com", argv)
        self.assertIn("--no-network", argv)
        self.assertEqual(text, "planned")

    def test_cerys_refuses_to_run_herself(self):
        with mock.patch.object(workspace, "get_surface",
                               return_value=surface("cerys", headless="cerys-task")):
            text = workspace.tool_module_run("cerys", "do the thing")
        self.assertIn("refused", text)

    def test_editor_has_no_headless_entry(self):
        with mock.patch.object(workspace, "get_surface",
                               return_value=surface("editor", headless=None)):
            text = workspace.tool_module_run("editor", "x")
        self.assertIn("no headless", text)

    def test_empty_task_is_refused(self):
        with mock.patch.object(workspace, "get_surface", return_value=surface()):
            text = workspace.tool_module_run("garden", "  ")
        self.assertIn("needs a task", text)

    def test_failure_includes_output_and_code(self):
        done = subprocess.CompletedProcess(["garden"], 2, stdout="", stderr="bad target")
        with mock.patch.object(workspace, "get_surface", return_value=surface()), \
             mock.patch.object(workspace.subprocess, "run", return_value=done):
            text = workspace.tool_module_run("garden", "example.com")
        self.assertIn("exited 2", text)
        self.assertIn("bad target", text)

    def test_timeout_is_reported(self):
        with mock.patch.object(workspace, "get_surface", return_value=surface()), \
             mock.patch.object(workspace.subprocess, "run",
                               side_effect=subprocess.TimeoutExpired(["garden"], 300)):
            text = workspace.tool_module_run("garden", "example.com")
        self.assertIn("timed out", text)


class ModuleStatusTest(unittest.TestCase):
    def test_not_running(self):
        ws = mock.Mock()
        ws.available.return_value = True
        ws.status.return_value = {"running": False, "windows": [], "attached": 0}
        with mock.patch.object(workspace, "_workspace", return_value=ws):
            text = workspace.tool_module_status()
        self.assertIn("not running", text)

    def test_running_lists_windows(self):
        ws = mock.Mock()
        ws.available.return_value = True
        ws.status.return_value = {"running": True, "attached": 1,
                                  "windows": [{"index": 0, "name": "cerys",
                                               "active": True}]}
        with mock.patch.object(workspace, "_workspace", return_value=ws):
            text = workspace.tool_module_status()
        self.assertIn("running", text)
        self.assertIn("cerys", text)


if __name__ == "__main__":
    unittest.main()
