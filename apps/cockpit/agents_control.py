"""Agent View in Cerys Desktop: every AI agent at work, on any of the owner's computers.

  agents_get                                      who is there, and what each is doing
  agents_set {on?, details?, hidden?}             switch it off, show names of files, projects that are never shown

Cerys's brain collects it (assistant/server/agents.py says what is reported and what never is), so this page, the phone and /agents
in both Repls show the same. Only passed on here: nothing is stored or logged. On another computer it comes from the brain over the
owner's own network, as everything of Cerys's does there.
"""

from __future__ import annotations

import time
from typing import Any

FIELDS = ("id", "kind", "name", "device", "project", "state", "doing", "detail", "started", "since", "seen", "tools", "helpers", "progress", "how")
STEP = ("at", "doing", "detail", "ok")


class DemoAgents:
    """Made-up agents for ``--demo`` and the browser test."""

    def __init__(self) -> None:
        self.settings = {"on": True, "details": False, "hidden": []}
        self.calls = 0

    def request(self, method: str, _path: str, body: dict | None = None) -> dict:
        now = time.time()
        if method == "PUT":
            self.settings.update(body or {})
            return {"settings": dict(self.settings)}
        self.calls += 1

        def agent(ident, kind, name, device, project, state, doing, since, tools=0, helpers=0, progress=None, how="reports", steps=()):
            return {"id": ident, "kind": kind, "name": name, "device": device, "project": project, "state": state, "doing": doing, "tool": "", "detail": "",
                    "started": now - since, "since": now - since, "seen": now, "tools": tools, "helpers": helpers, "progress": progress, "how": how,
                    "steps": [{"at": now - 5 * i, "doing": d, "tool": "", "detail": "", "ok": ok} for i, (d, ok) in enumerate(steps)]}
        rows = [agent("a", "claude", "Claude Code", "workstation", "garden", "working", "editing files" if self.calls % 2 else "running a command", 320, 14, 2,
                      steps=(("editing files", None), ("reading files", True), ("running a command", False))),
                agent("b", "opencode", "OpenCode", "laptop", "shed", "waiting", "waiting for you", 40, 3, steps=(("running a command", None),)),
                agent("c", "thinktank", "Think Tank", "workstation", "", "working", "running", 900, progress=40, how="cerys-desktop"),
                agent("d", "cerys", "Cerys's phone chat", "workstation", "", "idle", "", 60)]
        rows = [r for r in rows if r["project"] not in self.settings["hidden"]] if self.settings["on"] else []
        return {"agents": rows, "settings": dict(self.settings), "here": "workstation", "now": now}


class AgentView:
    def __init__(self, brain: Any, *, demo: bool = False):
        self.brain, self.demo = brain, DemoAgents() if demo else None

    def _ask(self, method: str, path: str, body: dict | None = None) -> dict:
        if self.demo is not None:
            return self.demo.request(method, path, body)
        module = self.brain._module()
        if module is None:
            raise ValueError(self.brain.error or "Cerys isn't available here")
        try:
            return self.brain._client().request(method, path, body)
        except module.BrainError as exc:
            text = str(exc)
            raise ValueError("Cerys's brain is too old for Agent View; restart it" if "Not Found" in text or "404" in text else text) from None

    def get(self) -> dict:
        try:
            data = self._ask("GET", "/api/agents")
        except ValueError as exc:
            return {"available": False, "error": str(exc), "agents": [], "settings": {"on": True, "details": False, "hidden": []}, "now": time.time()}
        rows = [{**{k: a.get(k) for k in FIELDS}, "steps": [{k: s.get(k) for k in STEP} for s in a.get("steps") or []]} for a in data.get("agents") or []]
        settings = data.get("settings") if isinstance(data.get("settings"), dict) else {"on": True, "details": False, "hidden": []}
        return {"available": True, "error": "", "agents": rows, "settings": settings, "now": data.get("now") or time.time()}

    def set(self, data: dict) -> dict:
        change: dict[str, Any] = {}
        for key in ("on", "details"):
            if key in data:
                if type(data[key]) is not bool:
                    raise ValueError(f"{key} is yes or no")
                change[key] = data[key]
        if "hidden" in data:
            if not isinstance(data["hidden"], list) or not all(isinstance(n, str) for n in data["hidden"]):
                raise ValueError("hidden is a list of project names")
            change["hidden"] = data["hidden"]
        if not change:
            raise ValueError("nothing to change")
        return self._ask("PUT", "/api/agents/settings", change)


def dispatch_agents(view: AgentView, kind: str, data: dict) -> dict:
    if kind == "agents_get":
        return view.get()
    if kind == "agents_set":
        return view.set(data)
    raise KeyError(kind)
