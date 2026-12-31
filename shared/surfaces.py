"""The one machine-readable registry of Cerys Desktop's human surfaces.

The launcher, the tmux workspace and Cerys's ``module.*`` tools all read this
module, so a tab and an automation target are the same declaration.  A surface
is a userland program; nothing here grants authority — policy stays in the
kernel.

Adding a surface means adding one entry below, or an add-on's ``surface.py``
(shared/addons.py).  ``headless`` names the
automation entry point Cerys may call; a surface without one can still be
opened as a tab but cannot be run headlessly.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from shared import addons

ROOT = Path(__file__).resolve().parent.parent

# The Cerys the Repl tab and headless tasks run. CERYS_APP_DESK points at another launcher with the same flags
# (the brain's desk: assistant/desk/cerys, which brings its own Python)
_CERYS_DESK = ROOT / "assistant" / "desk" / "cerys"
_CERYS_OVERRIDE = os.environ.get("CERYS_APP_DESK", "").strip() or (str(_CERYS_DESK) if _CERYS_DESK.exists() else "")
CERYS = Path(_CERYS_OVERRIDE).expanduser() if _CERYS_OVERRIDE else ROOT / "apps" / "cerys" / "cerys"
CERYS_VENV = ROOT / "apps" / "cerys" / "venv" / "bin" / "python"
EDITOR = ROOT / "apps" / "editor" / "editorcore" / "bin" / "cerys-edit"


@dataclass(frozen=True)
class Surface:
    """One human surface and, optionally, its headless automation path."""

    id: str
    label: str
    detail: str
    cmd: tuple[str, ...]
    cwd: Path
    ready: bool
    hint: str
    headless: str | None = None
    headless_note: str = ""


def launch_workdir() -> Path:
    """The folder the human launched Cerys Desktop from (or the process cwd)."""
    raw = os.environ.get("CERYS_APP_WORKDIR") or ""
    if raw:
        try:
            path = Path(raw).expanduser().resolve()
            if path.is_dir():
                return path
        except OSError:
            pass
    return Path.cwd()


def surfaces() -> list[Surface]:
    """Every known surface, ready or not, in tab order (Repl first)."""
    workdir = launch_workdir()
    return [
        Surface(
            id="cerys",
            label="Cerys",
            detail="overseer agent · TUI REPL",
            cmd=(str(CERYS),),
            cwd=workdir,
            ready=CERYS.exists() and (bool(_CERYS_OVERRIDE) or CERYS_VENV.exists()),
            hint=("cd apps/cerys && python3 -m venv venv && "
                  "venv/bin/pip install -r requirements.txt"),
            headless="cerys-task",
            headless_note="one-shot agent; never called by Cerys herself",
        ),
        Surface(
            id="editor",
            label="Editor",
            detail="terminal editor",
            cmd=(str(EDITOR),),
            cwd=ROOT,
            ready=EDITOR.exists(),
            hint=("cd apps/editor/editorcore && "
                  "nim c -d:release src/editorapp.nim"),
            headless=None,
        ),
        *(module.surface() for _row, module in addons.each("surface")),
    ]


def get_surface(surface_id: str) -> Surface | None:
    wanted = str(surface_id or "").strip().lower()
    for surface in surfaces():
        if surface.id == wanted:
            return surface
    return None


def ready_surfaces() -> list[Surface]:
    return [surface for surface in surfaces() if surface.ready]


def headless_argv(surface: Surface, task: str, *, root: Path | str | None = None) -> list[str]:
    """Build the declared headless command for one surface.

    ``task`` is the one user/aperture-supplied string: a prompt for Cerys, a
    target for an add-on that takes one.  It is always a single argv element
    — never concatenated into a shell string.
    """
    task = str(task or "").strip()
    if not task:
        raise ValueError("a non-empty task is required")
    kind = surface.headless
    if not surface.ready:
        raise ValueError(f"{surface.label} is not available: {surface.hint}")
    if kind == "cerys-task":
        start = Path(root).expanduser().resolve() if root else Path.cwd()
        return [str(CERYS), "--task", task, "--root", str(start)]
    for _row, module in addons.each("surface"):
        if kind is not None and kind == getattr(module, "HEADLESS", None):
            return module.headless_argv(surface, task)
    if kind is None:
        raise ValueError(f"{surface.label} has no headless entry point")
    raise ValueError(f"unknown headless kind for {surface.id}: {kind}")
