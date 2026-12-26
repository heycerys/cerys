"""Cerys's view of the workspace modules (ADR-0019).

The tools here read the same registry as the tab bar.  They can list modules,
focus a tab and run a module's *declared* headless entry point; they never
inject keystrokes into a module's TUI and never grant policy — the kernel and
each module's own scope rules remain the authority.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(os.environ.get("CERYS_APP_ROOT") or Path(__file__).resolve().parents[2])
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared import addons  # noqa: E402
from shared.surfaces import (  # noqa: E402
    Surface,
    get_surface,
    headless_argv,
    ready_surfaces,
    surfaces,
)
from shared.workspace import TmuxWorkspace, WorkspaceError  # noqa: E402

MAX_OUTPUT = 8000
ALIASES = {alias: row["tab"] for row in addons.found() for alias in row["aliases"]}


def _workspace() -> TmuxWorkspace:
    return TmuxWorkspace()


def _lookup(name: str) -> Surface | None:
    key = str(name or "").strip().lower()
    return get_surface(ALIASES.get(key, key))


def _unavailable(name: str) -> str:
    surface = _lookup(name)
    if surface is None:
        known = ", ".join(surface.id for surface in surfaces())
        return f"unknown module: {name} (known: {known})"
    return f"{surface.label} is not available: {surface.hint}"


def tool_module_list() -> str:
    """List the modules, readiness and their declared automation path."""
    lines = ["module\tlabel\tstate\tautomation"]
    for surface in surfaces():
        state = "ready" if surface.ready else "unavailable"
        automation = surface.headless or "tab only"
        lines.append(f"{surface.id}\t{surface.label}\t{state}\t{automation}")
        if not surface.ready and surface.hint:
            lines.append(f"  hint: {surface.hint}")
        elif surface.headless_note:
            lines.append(f"  note: {surface.headless_note}")
    return "\n".join(lines)


def tool_module_status(module: str = "") -> str:
    """Show whether the workspace is running and which module tabs are open."""
    ws = _workspace()
    if not ws.available():
        return "workspace: tmux is not installed; tabs are unavailable"
    try:
        data = ws.status()
    except WorkspaceError as exc:
        return f"workspace error: {exc}"
    if not data["running"]:
        return "workspace: not running (a tab opens it, or `cerys workspace`)"
    names = ", ".join(
        window["name"] + (" (dead)" if window.get("dead") else "")
        for window in data["windows"]
    )
    lines = [
        f"workspace: running · {data['attached']} client(s)",
        f"windows: {names or '(none)'}",
    ]
    wanted = str(module or "").strip().lower()
    if wanted:
        surface = _lookup(wanted)
        if surface is None:
            lines.append(f"unknown module: {module}")
        else:
            current = next((w for w in data["windows"]
                            if w["name"] == surface.id), None)
            if current is None:
                lines.append(f"{surface.id}: not open")
            elif current.get("dead"):
                lines.append(f"{surface.id}: open (process exited; "
                             "`cerys workspace --respawn " + surface.id + "`)")
            else:
                lines.append(f"{surface.id}: open")
    return "\n".join(lines)


def _in_editor() -> bool:
    """Cerys inside the editor's panel has no workspace tab to focus."""
    try:
        import tools  # noqa: PLC0415 - avoids a circular import at module load
    except Exception:
        return False
    return getattr(tools, "BUFFERS", None) is not None


def tool_module_open(module: str) -> str:
    """Focus one module's tab, starting the workspace if it is not running."""
    if _in_editor():
        return ("workspace tabs are unavailable inside the editor's panel; "
                "run `cerys workspace` in a terminal to use them")
    surface = _lookup(module)
    if surface is None:
        return _unavailable(module)
    if not surface.ready:
        return _unavailable(module)
    ws = _workspace()
    if not ws.available():
        return "workspace: tmux is not installed; tabs are unavailable"
    try:
        ws.open(surface, ready_surfaces())
    except WorkspaceError as exc:
        return f"workspace error: {exc}"
    return (f"focused {surface.label} in the workspace "
            "(the human view only; no module state was changed)")


def tool_module_respawn(module: str) -> str:
    """Restart one exited module tab in place."""
    if _in_editor():
        return ("workspace tabs are unavailable inside the editor's panel; "
                "run `cerys workspace` in a terminal to use them")
    surface = _lookup(module)
    if surface is None:
        return _unavailable(module)
    if not surface.ready:
        return _unavailable(module)
    ws = _workspace()
    if not ws.available():
        return "workspace: tmux is not installed; tabs are unavailable"
    try:
        ws.respawn(surface)
    except WorkspaceError as exc:
        return f"workspace error: {exc}"
    return (f"respawned {surface.label} in its tab "
            "(the registry command only; no keystrokes were injected)")


def tool_module_run(module: str, task: str = "") -> str:
    """Run a module's declared headless entry point and return its output."""
    surface = _lookup(module)
    if surface is None:
        return _unavailable(module)
    if surface.id == "cerys":
        return ("refused: Cerys cannot run herself headlessly from inside "
                "Cerys; the workspace keeps one agent per session")
    if not surface.ready:
        return _unavailable(module)
    if not surface.headless:
        return f"{surface.label} has no headless entry point (open it as a tab)"
    task = str(task or "").strip()
    if not task:
        return f"{surface.label} needs a task (a target or a prompt)"

    try:
        argv = headless_argv(surface, task, root=os.getcwd())
    except ValueError as exc:
        return f"{surface.label}: {exc}"

    try:
        proc = subprocess.run(
            argv,
            cwd=str(surface.cwd),
            text=True,
            capture_output=True,
            timeout=300,
        )
    except subprocess.TimeoutExpired:
        return f"{surface.label} timed out after 300s"
    except OSError as exc:
        return f"{surface.label} could not start: {exc}"

    output = ((proc.stdout or "") + (proc.stderr or "")).strip()
    if len(output) > MAX_OUTPUT:
        output = output[:MAX_OUTPUT] + "\n… (output truncated)"
    if proc.returncode != 0:
        return (f"{surface.label} exited {proc.returncode}\n"
                f"{output or '(no output)'}")
    return output or f"{surface.label} finished with no output"
