"""Parts of Cerys Desktop that are not in every copy of it.

Everything in ``addons/<name>/`` belongs to one add-on, and the rest of Cerys Desktop never names one: it asks this module what is there.
The public copy is the same code without that folder. An add-on is its ``addon.json``::

    {"name": "garden", "label": "Garden", "tab": "garden", "order": 10, "aliases": ["plants"]}

and any of these files, each for one place that asks for it:

    cockpit.py     the cockpit's commands and what it runs (apps/cockpit/addon_api.py)
    surface.py     a tab of the terminal workspace (shared/surfaces.py)
    state_cli.py   more ``cerys-desktop state`` commands (shared/state_cli.py)
    phone.py       a part of the phone's Activity page (Cerys's server/cerys_app_api.py)
    ui/index.js    its tab in the cockpit (apps/cockpit/ui/src/lib/addons.js)

Cerys Desktop trusts an add-on as much as itself: it is code of the owner's, not a plugin. One that can't be loaded is left out with a
line on stderr, and nothing else stops working.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
FOLDER = ROOT / "addons"


def found() -> list[dict[str, Any]]:
    """The add-ons of this copy, in tab order. Reads their addon.json and runs nothing."""
    rows = []
    for path in FOLDER.glob("*/addon.json"):
        try:
            row = json.loads(path.read_text(encoding="utf-8"))
            if row["name"] != path.parent.name or not all(isinstance(row[k], str) for k in ("name", "label", "tab")):
                raise ValueError("its name isn't its folder's")
            raw_aliases = row.get("aliases", [])
            if isinstance(raw_aliases, (str, bytes)) or not isinstance(raw_aliases, list):
                raw_aliases = []
            rows.append({"name": row["name"], "label": row["label"], "tab": row["tab"], "order": int(row.get("order", 100)),
                         "aliases": [str(x) for x in raw_aliases]})
        except (OSError, ValueError, KeyError, TypeError) as exc:
            print(f"cerys-desktop: the add-on {path.parent.name} is left out: {exc}", file=sys.stderr)
    return sorted(rows, key=lambda row: (row["order"], row["name"]))


def load(name: str, module: str) -> ModuleType | None:
    """``addons/<name>/<module>.py``, or None when this copy hasn't got it."""
    if not (FOLDER / name / f"{module}.py").is_file():
        return None
    if str(ROOT) not in sys.path:
        sys.path.append(str(ROOT))
    package = sys.modules.get("addons")
    if str(FOLDER) not in map(str, getattr(package, "__path__", ())):
        # Whatever else is called "addons" on the path (this very file, when shared/ is on it) must not be taken for the folder.
        package = sys.modules["addons"] = ModuleType("addons")
        package.__path__ = [str(FOLDER)]
    return importlib.import_module(f"addons.{name}.{module}")


def each(module: str) -> list[tuple[dict[str, Any], ModuleType]]:
    """(its row, the module) of every add-on that has this file."""
    out = []
    for row in found():
        try:
            loaded = load(row["name"], module)
        except Exception as exc:  # noqa: BLE001 - one broken add-on must not take Cerys Desktop with it
            print(f"cerys-desktop: {row['name']}/{module}.py is left out: {type(exc).__name__}: {exc}", file=sys.stderr)
            continue
        if loaded is not None:
            out.append((row, loaded))
    return out
