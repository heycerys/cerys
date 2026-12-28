"""Cerys Desktop's shared stores (shared), for the few that both halves of Cerys use: the peer mailbox's sealed format and
the Planner. CERYS_APP_ROOT overrides the folder, as in desk/cerys.py. Nothing is imported until it is needed."""
from __future__ import annotations

import importlib
import os
import sys
from pathlib import Path


def shared(name: str):
    """The module `shared.<name>` from Cerys Desktop. ImportError when Cerys Desktop isn't installed."""
    root = str(Path(os.environ.get("CERYS_APP_ROOT") or Path(__file__).resolve().parents[2]))
    if root not in sys.path:
        sys.path.append(root)              # last, so nothing of hers is shadowed
    return importlib.import_module(f"shared.{name}")


def cockpit(name: str):
    """A reader of Cerys Desktop's cockpit (apps/cockpit/<name>.py)."""
    shared("version")                      # Cerys Desktop is there, and on the path
    return importlib.import_module(f"apps.cockpit.{name}")


def addons() -> list[dict]:
    """The parts this copy of Cerys Desktop has besides its own (its shared/addons.py): {"name", "label", "tab", ...}. None in the public one."""
    try:
        return shared("addons").found()
    except ImportError:
        return []


def addon(name: str, module: str):
    """addons/<name>/<module>.py of Cerys Desktop, or None when there is none. What it puts on the path goes last, so that nothing of hers is shadowed."""
    before = list(sys.path)
    try:
        return shared("addons").load(name, module)
    finally:
        sys.path[:] = before + [p for p in sys.path if p not in before]


def state_key_file() -> Path:
    """Where Cerys Desktop keeps its wrapped state key (shared/state_crypto.py key_path), known without importing Cerys Desktop: a key
    that exists means "sealed or refuse", even when the code to read it is missing."""
    if override := os.environ.get("CERYS_APP_STATE_KEY_FILE"):
        return Path(override).expanduser()
    base = os.environ.get("XDG_STATE_HOME")
    return (Path(base).expanduser() if base else Path.home() / ".local" / "state") / "cerys-desktop" / "keys" / "state.key"
