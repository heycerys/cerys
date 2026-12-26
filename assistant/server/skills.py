"""Her skills on the phone: the same folders, format and rules as in the Repls (scripts/skill_store.py; their own are in ~/.config/cerys/skills).

She sees a line for each in her prompt and loads one when a task fits; `/name what` in the chat loads it before she answers, so it is always
used. The list is part of the fixed start of the prompt: it changes only when they change their skills.
"""
import importlib.util
import os
import re
from pathlib import Path

from .config import ROOT

_spec = importlib.util.spec_from_file_location("server_skill_store", ROOT / "scripts" / "skill_store.py")
rules = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(rules)
Refused = rules.Refused


def store():
    return rules.Store(Path(os.environ.get("CERYS_CONFIG_DIR") or Path.home() / ".config" / "cerys") / "skills")


def prompt_text() -> str:
    lines = store().listing("phone")
    return ("Your skills: instructions for a kind of task. When a task fits one, call load_skill with its name first, then follow it. When they want something done their way from now on, "
            "offer to keep it as a skill (load skill-maker, then save_skill).\n" + "\n".join(lines)) if lines else ""


def asked_for(text: str | None) -> dict | None:
    """"/brief" or "/writing a mail to the landlord": the skill they chose, or None."""
    m = re.match(r"^/([a-z0-9][a-z0-9-]*)(?:\s+(.*))?$", (text or "").strip(), re.S)
    return {"name": m[1], "arguments": (m[2] or "").strip()} if m and m[1] in store().usable("phone") else None


def view(skill, text: bool = False) -> dict:
    return {"name": skill.name, "description": skill.description, "source": skill.source, "on": skill.on, "phone": "phone" in skill.where, "desk": "desk" in skill.where} \
        | ({"text": skill.instructions} if text else {})


def all_of_them() -> list[dict]:
    order = {"user": 0, "builtin": 1}
    return sorted((view(s) for s in store().all().values()), key=lambda s: (order.get(s["source"], 2), s["name"]))
