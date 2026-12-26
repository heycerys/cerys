"""What an add-on gives the cockpit: ``addons/<name>/cockpit.py`` with a class ``Addon`` (shared/addons.py, ADR-0045)."""

from __future__ import annotations

import sys
from typing import Any

from shared import addons


class CockpitAddon:
    """One per cockpit. Its commands go through the same allowlist, login and transports as the cockpit's own."""

    name = label = tab = ""                    # from its addon.json
    commands: frozenset[str] = frozenset()     # the typed commands it answers
    deletes: frozenset[str] = frozenset()      # what the right-click "Delete…" may remove; `delete` does it
    events: frozenset[str] = frozenset()       # its events that must not reach a locked window

    def __init__(self, hub: Any, *, demo: bool = False):
        self.hub = hub

    def dispatch(self, kind: str, data: dict) -> dict:
        raise NotImplementedError

    def delete(self, what: str, data: dict) -> dict:
        raise NotImplementedError

    def running(self) -> dict | None:
        """{"state", "progress", "started_at"} while it runs something, for the phone. Never a name or a target."""
        return None

    def stop(self) -> None:
        """The owner locked the app. (An auto-lock leaves it running.)"""

    def close(self) -> None:
        """The cockpit closes."""


def classes() -> dict[str, type[CockpitAddon]]:
    out = {}
    for row, module in addons.each("cockpit"):
        kind = getattr(module, "Addon", None)
        if not (isinstance(kind, type) and issubclass(kind, CockpitAddon)):
            print(f"cerys-app: {row['name']}/cockpit.py has no Addon", file=sys.stderr)
            continue
        kind.name, kind.label, kind.tab = row["name"], row["label"], row["tab"]
        out[row["name"]] = kind
    return out
