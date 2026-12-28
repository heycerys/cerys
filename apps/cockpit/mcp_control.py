"""MCP servers, in Settings: other programs whose tools Cerys may use. One list with her brain and the Repls.

  mcp_list                         every server: name, a program or an address, on or off, and whether she asks first
  mcp_check      {name}            start it and show the tools it offers
  mcp_add        {name, what, confirm}     `what`: a program with its arguments, or an address
  mcp_switch     {name, on}
  mcp_permission {name, permission, confirm?}   "confirm" asks before every use, "trust" is like her own tools and needs a yes
  mcp_remove     {name, confirm}

The list is Cerys's (~/.config/cerys/mcp.toml, owner-only; assistant/desk/mcp_menu.py has the rules). A server is somebody else's program, so
nothing is added without a yes to what that means. The values of its environment can be keys: only their names come here.
"""

from __future__ import annotations

from typing import Any

FIELDS = ("name", "kind", "where", "enabled", "permission", "permission_text", "env")


class DemoMcp:
    """Made up for ``--demo`` and the browser test. Nothing is started or kept."""

    WARN_PROGRAM, WARN_ADDRESS, BRAIN_LATER = "This is somebody else's program.", "What she gives this server leaves this computer.", "Made up: nothing is restarted."
    WORDS = {"trust": "like her own tools", "confirm": "asks each time"}

    def __init__(self) -> None:
        self.rows = {"demo-video": self._row("demo-video", "video-mcp --stdio", "trust", ["VIDEO_KEY"])}

    def _row(self, name: str, what: str, permission: str, env: list[str]) -> dict:
        return {"name": name, "kind": "address" if what.startswith("http") else "program", "where": what, "enabled": True, "permission": permission,
                "permission_text": self.WORDS[permission], "env": env}

    def warning(self, what: str) -> str:
        return self.WARN_ADDRESS if what.startswith("http") else self.WARN_PROGRAM

    def servers(self) -> list[dict]:
        return list(self.rows.values())

    def _one(self, name: str) -> dict:
        if name not in self.rows:
            raise ValueError(f"there is no server '{name}'")
        return self.rows[name]

    def check(self, name: str) -> dict:
        self._one(name)
        return {"name": name, "ok": True, "error": "", "tools": [{"name": "cut", "what": "Cut a clip", "blocked": False}, {"name": "join", "what": "Join two clips", "blocked": False}]}

    def add(self, name: str, what: str) -> dict:
        self.rows[name] = self._row(name, what, "confirm" if what.startswith("http") else "trust", [])
        return self.rows[name]

    def switch(self, name: str, on: bool) -> dict:
        self._one(name)["enabled"] = on
        return self.rows[name]

    def permission(self, name: str, word: str) -> dict:
        self._one(name).update(permission=word, permission_text=self.WORDS[word])
        return self.rows[name]

    def remove(self, name: str) -> None:
        self._one(name)
        del self.rows[name]


class McpControl:
    def __init__(self, *, demo: bool = False, link: Any = None):
        self._link = link or (DemoMcp() if demo else None)

    def _menu(self) -> Any:
        if self._link is None:
            try:
                import mcp_menu
            except ImportError:
                raise ValueError("this Cerys is too old for MCP servers here") from None
            return mcp_menu
        return self._link

    @staticmethod
    def _name(value: Any) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > 32:
            raise ValueError("a server needs a short name")
        return value.strip()

    @staticmethod
    def _view(row: dict) -> dict:
        return {k: row[k] for k in FIELDS}

    def list(self) -> dict:
        try:
            menu = self._menu()
            return {"available": True, "error": "", "items": [self._view(r) for r in menu.servers()], "later": menu.BRAIN_LATER,
                    "warn": {"program": menu.WARN_PROGRAM, "address": menu.WARN_ADDRESS}}
        except (ValueError, OSError) as exc:
            return {"available": False, "error": str(exc), "items": [], "later": "", "warn": {}}

    def check(self, name: Any) -> dict:
        got = self._menu().check(self._name(name))
        return {"name": got["name"], "ok": got["ok"], "error": got["error"], "tools": [{k: t[k] for k in ("name", "what", "blocked")} for t in got["tools"]]}

    def add(self, name: Any, what: Any, confirm: Any) -> dict:
        name = self._name(name)
        if not isinstance(what, str) or not what.strip() or len(what) > 2000 or "\n" in what:
            raise ValueError("it needs a program to start, or an address")
        if confirm is not True:
            raise ValueError(self._menu().warning(what) + " That needs a yes first.")
        return self._view(self._menu().add(name, what))

    def switch(self, name: Any, on: Any) -> dict:
        if type(on) is not bool:
            raise ValueError("on is yes or no")
        return self._view(self._menu().switch(self._name(name), on))

    def permission(self, name: Any, word: Any, confirm: Any) -> dict:
        if word not in ("trust", "confirm"):
            raise ValueError("the permission is trust or confirm")
        if word == "trust" and confirm is not True:
            raise ValueError("that needs a yes first")
        return self._view(self._menu().permission(self._name(name), word))

    def remove(self, name: Any, confirm: Any) -> dict:
        if confirm is not True:
            raise ValueError("that needs a yes first")
        self._menu().remove(self._name(name))
        return {"removed": True}


def dispatch_mcp(mcp: McpControl, kind: str, data: dict) -> dict:
    if kind == "mcp_list":
        return mcp.list()
    if kind == "mcp_check":
        return mcp.check(data.get("name"))
    if kind == "mcp_add":
        return mcp.add(data.get("name"), data.get("what"), data.get("confirm"))
    if kind == "mcp_switch":
        return mcp.switch(data.get("name"), data.get("on"))
    if kind == "mcp_permission":
        return mcp.permission(data.get("name"), data.get("permission"), data.get("confirm"))
    if kind == "mcp_remove":
        return mcp.remove(data.get("name"), data.get("confirm"))
    raise KeyError(kind)
