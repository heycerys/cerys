"""The cockpit's own preferences: one small owner-only file (ADR-0034).

``$XDG_STATE_HOME/cerys-app/settings.json`` (0600) holds only what has no other home. The voice, the reminders, program
keys and the rest stay where they already live, and the Settings page calls the commands that own them.

A missing or damaged file, or a damaged field, reads as its default. A wrong value is never saved. It holds no
secret, so it is not sealed: the auto-lock time has to be readable while the app is locked.
"""

from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any

from . import addons, state_crypto

THEMES = ("moonsilk", "graphite", "parchment", "widow")       # the ones apps/cockpit/ui/src/app.css draws
START_TABS = ("home", "brain", "thinktank", "model", "planner", "agents", "editor", "cerys", *(row["tab"] for row in addons.found()))
AUTOLOCK_MINUTES = (5, 15, 30, 60)
MAX_BYTES = 16 * 1024

# name -> (default, check, what to say about a wrong value). A theme of None was never chosen here.
FIELDS: dict[str, tuple[Any, Any, str]] = {
    "theme": (None, lambda v: v in THEMES, "the theme is one of: " + ", ".join(THEMES)),
    "start_tab": ("home", lambda v: v in START_TABS, "the start tab is one of the cockpit's tabs"),
    "fullscreen": (False, lambda v: isinstance(v, bool), "fullscreen is on or off"),
    "autolock_min": (30, lambda v: type(v) is int and v in AUTOLOCK_MINUTES,
                     "auto-lock is " + ", ".join(map(str, AUTOLOCK_MINUTES[:-1])) + f" or {AUTOLOCK_MINUTES[-1]} minutes"),
}

_LOCK = threading.Lock()


def path() -> Path:
    return state_crypto.state_root() / "settings.json"


def _valid(name: str, value: Any) -> bool:
    try:
        return bool(FIELDS[name][1](value))
    except TypeError:                       # an unhashable value
        return False


def load() -> dict[str, Any]:
    try:
        raw = state_crypto._read_private(path())
        data = json.loads(raw) if len(raw) <= MAX_BYTES else {}
    except (OSError, ValueError, state_crypto.StateCryptoError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    return {name: data[name] if name in data and _valid(name, data[name]) else default
            for name, (default, _check, _why) in FIELDS.items()}


def save(changes: dict[str, Any]) -> dict[str, Any]:
    """Check every changed field, then write them together. Returns all settings."""
    for name, value in changes.items():
        if name not in FIELDS:
            raise ValueError("unknown setting")
        if not _valid(name, value):
            raise ValueError(FIELDS[name][2])
    with _LOCK:
        data = {**load(), **changes}
        try:
            state_crypto._write_private(path(), (json.dumps(data, indent=2) + "\n").encode())
        except (OSError, state_crypto.StateCryptoError) as exc:
            raise ValueError(f"the settings can't be saved: {exc}") from exc
    return data


def autolock_seconds() -> int:
    return load()["autolock_min"] * 60
