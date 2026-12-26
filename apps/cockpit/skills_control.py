"""Cerys's skills, in Settings (ADR-0044): a page for the ones her brain keeps, the same on the phone and in both Repls.

  skills_list                                   every skill: name, when she uses it, whose it is, on or off
  skill_get     {name}                          with its text
  skill_save    {name, description, text, new?} their own, or their version of a built-in one
  skill_switch  {name, on}
  skill_delete  {name, confirm}                 only their own

The files are on Cerys's side (~/.config/cerys/skills, owner-only; assistant/scripts/skill_store.py has the rules). Nothing is kept here.
"""

from __future__ import annotations

import re
import urllib.parse
from typing import Any

FIELDS = ("name", "description", "source", "on", "phone", "desk", "text")
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,47}$")


class DemoSkills:
    """Made up for ``--demo`` and the browser test. Nothing is kept."""

    def __init__(self) -> None:
        self.rows = {name: {"name": name, "description": what, "source": "builtin", "on": True, "phone": phone, "desk": True, "text": f"# {name}\n\n1. Do it well."}
                     for name, what, phone in (("commit", "Create a clean git commit for the current work.", False), ("look", "See how something looks and make it right.", True))}

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        name, _, end = path.removeprefix("/api/skills").strip("/").partition("/")
        if not name:
            return {"items": [{k: v for k, v in row.items() if k != "text"} for row in self.rows.values()]}
        if method == "PUT":
            self.rows[name] = {"name": name, "source": "user", "on": True, "phone": True, "desk": True, "description": body["description"], "text": body["text"]}
        elif end == "switch":
            self.rows[name]["on"] = body["on"]
        elif method == "DELETE":
            del self.rows[name]
            return {"ok": True}
        return dict(self.rows[name])


class SkillsControl:
    def __init__(self, brain: Any, *, demo: bool = False):
        self.brain, self.demo = brain, DemoSkills() if demo else None

    def _ask(self, method: str, name: str = "", end: str = "", body: dict | None = None) -> dict:
        path = "/api/skills" + (f"/{urllib.parse.quote(name, safe='')}" if name else "") + end
        if self.demo is not None:
            return self.demo.request(method, path, body)
        module = self.brain._module()
        if module is None:
            raise ValueError(self.brain.error or "Cerys isn't available here")
        try:
            return self.brain._client().request(method, path, body, timeout=20)
        except module.BrainError as exc:
            text = str(exc)
            raise ValueError("Cerys's brain is too old for skills; restart it" if text == "Not Found" else text) from None

    @staticmethod
    def _name(value: Any) -> str:
        name = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-") if isinstance(value, str) else ""
        if not _NAME.match(name):
            raise ValueError("a skill needs a short name, like release-notes")
        return name

    @staticmethod
    def _view(row: dict) -> dict:
        return {k: row[k] for k in FIELDS if k in row}

    def list(self) -> dict:
        try:
            return {"available": True, "items": [self._view(r) for r in self._ask("GET").get("items") or []]}
        except ValueError as exc:
            return {"available": False, "error": str(exc), "items": []}

    def get(self, name: Any) -> dict:
        return self._view(self._ask("GET", self._name(name)))

    def save(self, data: dict) -> dict:
        description, text = data.get("description"), data.get("text")
        if not isinstance(description, str) or not isinstance(text, str) or len(description) > 1000 or len(text) > 40_000:
            raise ValueError("a skill needs a description and instructions")
        return self._view(self._ask("PUT", self._name(data.get("name")), "", {"description": description, "text": text, "new": data.get("new") is True}))

    def switch(self, name: Any, on: Any) -> dict:
        if type(on) is not bool:
            raise ValueError("on is yes or no")
        return self._view(self._ask("POST", self._name(name), "/switch", {"on": on}))

    def delete(self, name: Any) -> dict:
        self._ask("DELETE", self._name(name))
        return {"deleted": True}


def dispatch_skills(skills: SkillsControl, kind: str, data: dict) -> dict:
    if kind == "skills_list":
        return skills.list()
    if kind == "skill_get":
        return skills.get(data.get("name"))
    if kind == "skill_save":
        return skills.save(data)
    if kind == "skill_switch":
        return skills.switch(data.get("name"), data.get("on"))
    if kind == "skill_delete":
        if data.get("confirm") is not True:
            raise ValueError("that needs a yes first")
        return skills.delete(data.get("name"))
    raise KeyError(kind)
