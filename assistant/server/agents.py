"""Agent View: every AI agent at work, live, for the phone and Cerys Desktop (adr/0036). Cerys, Claude Code, OpenCode, the Think
Tank, Cerys Desktop's add-ons, and anything else that reports: which one, on which computer, in which project, what it is doing, since when.

  POST /api/agents/report    an agent says what it does (scripts/agent_report.py: Claude Code's hooks, OpenCode's plugin, or by hand)
  GET  /api/agents           everything known now; GET /api/agents/stream sends what changes, as it changes
  PUT  /api/agents/settings  {on?, details?, hidden?}

Where it comes from: reports; Cerys's own activity feed (server/activity.py); what the Think Tank and Cerys Desktop's cockpit say about
themselves; and, on this computer, a look at the owner's running programs by name, so an agent that doesn't report still shows as
"running". That look happens only while somebody watches.

Privacy:
- A report is cut down to a whitelist here: kind, computer, project folder's name, a tool's name, a state. Prompts, answers, commands,
  file contents and paths have no field to arrive in.
- `details` (off by default) also lets a file's name through, never its folder. Names that look like secrets are never shown.
- Projects in `hidden` are never listed. `on: false` forgets everything and refuses reports.
- Kept in memory only, gone with a restart; an agent that ended is dropped after KEEP_ENDED_S. Nothing is logged.
- Only over the owner's own Tailscale network, behind the same login and token as the rest of the app.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import socket
import threading
import time
from collections import deque
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse

from . import activity
from .cerys_app_api import _body
from .security import rate_limit

log = logging.getLogger("assistant.agents")
router = APIRouter(prefix="/api/agents")

HERE = re.sub(r"[^\w.-]", "-", socket.gethostname().split(".")[0])[:40] or "this-computer"
MAX_AGENTS, MAX_STEPS, SHOWN_STEPS, MAX_WATCHERS = 60, 40, 12, 6
KEEP_ENDED_S, KEEP_IDLE_S, QUIET_S = 600, 6 * 3600, 900
PUSH_EVERY_S, BEAT_S, LOOK_EVERY_S = 0.7, 15, 6

TITLES = {"cerys": "Cerys", "claude": "Claude Code", "opencode": "OpenCode", "codex": "Codex", "gemini": "Gemini CLI", "aider": "Aider",
          "goose": "Goose", "crush": "Crush", "amp": "Amp", "qwen": "Qwen Code", "cursor-agent": "Cursor", "copilot": "Copilot CLI",
          "thinktank": "Think Tank", "council": "Think Tank council"}
EVENTS = frozenset({"start", "turn", "think", "write", "tool", "tool_done", "waiting", "answered", "idle", "error", "end", "sub_start", "sub_end"})
_KIND, _TOOL = re.compile(r"^[a-z][a-z0-9-]{0,23}$"), re.compile(r"^[A-Za-z][\w.:-]{0,63}$")
_SESSION, _DEVICE = re.compile(r"^[\w.:-]{1,80}$"), re.compile(r"^[\w.-]{1,40}$")
SECRET = re.compile(r"(^\.env|\.(pem|key|p12|pfx|kdbx|gpg|asc)$|^id_(rsa|ed25519|ecdsa|dsa)|secret|credential|password|passwd|token|^\.netrc$)", re.I)

# What a tool is for, by its name in any of these programs. The first match counts.
DOING = [(re.compile(p, re.I), words) for p, words in (
    (r"^(ask_?user|question)", "asking you something"),
    (r"(web_?search|web_?fetch|fetch_url|^browser|websearch|research)", "looking something up on the web"),
    (r"(notebook_?edit|multi_?edit|apply_patch|^edit|^write|_edit$|write_file|edit_file|save_file|^patch$|delete_file|move_file)", "editing files"),
    (r"(^bash$|shell|^run_|command|terminal|execute|code_?mode|exec$|python)", "running a command"),
    (r"(^grep$|^glob$|search|^ls$|list_|find_|symbol|codebase|^lsp$|repo_map|scan)", "searching"),
    (r"(^read|_read$|read_file|view_image|^view$|notebook_read|file_read)", "reading files"),
    (r"(^task$|^agent$|subagent|delegate|sendmessage|spawn)", "working with a helper agent"),
    (r"(todo|plan|scratchpad|^task(create|update|list|get)$)", "planning"),
    (r"(memory|remember)", "using its memory"),
    (r"(reminder|calendar|planner)", "using your calendar"),
    (r"(screenshot|window|click|type_text|press|open_app|desktop|clipboard|workspace)", "using the desktop"),
    (r"(speak|voice|shape|sketch)", "expressing itself"),
)]


def doing_for(tool: str) -> str:
    if tool.startswith("mcp__"):                       # mcp__server__tool
        return f"using {tool.split('__')[1].replace('_', ' ')[:40]}"
    return next((words for pattern, words in DOING if pattern.search(tool)), f"using {tool}")


# ---------- the owner's choices ----------

def _settings_file() -> Path:
    return Path(os.environ.get("CERYS_CONFIG_DIR") or Path.home() / ".config" / "cerys") / "agents.json"


def _load_settings() -> dict:
    try:
        raw = json.loads(_settings_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    hidden = raw.get("hidden")
    return {"on": raw.get("on") is not False, "details": raw.get("details") is True,
            "hidden": [h for h in hidden if isinstance(h, str)][:50] if isinstance(hidden, list) else []}


def _save_settings(value: dict) -> None:
    path = _settings_file()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(value, f, indent=1)
    os.replace(tmp, path)


def _line(value: object, cap: int) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in value).split())[:cap] if isinstance(value, str) else ""


# ---------- the agents ----------

class Hub:
    def __init__(self):
        self._lock = threading.RLock()
        self._agents: dict[str, dict] = {}
        self._watchers: list[dict] = []
        self.settings = _load_settings()

    # -- what comes in ----------------------------------------------------
    def report(self, data: dict) -> bool:
        """One event of one agent. False: not taken (unknown, hidden, or Agent View is off)."""
        kind, session, event = data.get("kind"), data.get("session"), data.get("event")
        device = data.get("device")
        if not (isinstance(kind, str) and _KIND.match(kind) and isinstance(session, str) and _SESSION.match(session) and event in EVENTS):
            return False
        device = device if isinstance(device, str) and _DEVICE.match(device) else "another-computer"
        project = _line(data.get("project"), 60).replace("/", "")
        tool = data.get("tool") if isinstance(data.get("tool"), str) and _TOOL.match(data["tool"]) else ""
        at = data.get("at") if isinstance(data.get("at"), (int, float)) and not isinstance(data.get("at"), bool) else None
        with self._lock:
            if not self.settings["on"] or project and project.lower() in {h.lower() for h in self.settings["hidden"]}:
                return False
            key = f"{device}/{kind}/{session}"
            if event == "end" and key not in self._agents:
                return False
            a = self._agents.get(key) or self._new(key, kind, device, session)
            if project:
                a["project"] = project
            if type(data.get("pid")) is int and data["pid"] > 1:
                a["pid"] = data["pid"]
            if a["how"] != "reports":
                a["how"] = "reports"
            late = at is not None and at < a["at"]             # reports are sent side by side, so one can arrive after a newer one
            if at is not None:
                a["at"] = max(a["at"], at)
            self._apply(a, event, tool, self._detail(data.get("detail")), data.get("ok"), late, data.get("title"))
            self._touch(a)
            self._prune()
        return True

    def _new(self, key: str, kind: str, device: str, session: str, how: str = "reports") -> dict:
        now = time.time()
        a = {"id": key, "kind": kind, "device": device, "session": session, "project": "", "title": "", "state": "idle", "doing": "", "tool": "",
             "detail": "", "started": now, "since": now, "seen": now, "tools": 0, "helpers": 0, "steps": deque(maxlen=MAX_STEPS), "how": how,
             "pid": None, "at": 0.0, "v": 0, "progress": None}
        self._agents[key] = a
        return a

    def _detail(self, value: object) -> str:
        """A file's name, when the owner wants details; never a folder, never anything that looks like a secret."""
        name = _line(value, 300).replace("\\", "/").rstrip("/").rsplit("/", 1)[-1][:80] if self.settings["details"] else ""
        return "a private file" if name and SECRET.search(name) else name

    def _apply(self, a: dict, event: str, tool: str, detail: str, ok: object, late: bool, title: object = None) -> None:
        now = time.time()
        if title:
            a["title"] = _line(title, 40)
        if event == "tool":
            a["tools"] += 1
            words = doing_for(tool) if tool else "using a tool"
            a["steps"].append({"at": now, "doing": words, "tool": tool, "detail": detail, "ok": None})
            if words == "asking you something":
                event = "waiting"
        elif event == "tool_done":
            for step in reversed(a["steps"]):
                if step["ok"] is None and step["tool"] == tool:
                    step["ok"] = ok is not False
                    break
        elif event == "error":
            a["steps"].append({"at": now, "doing": "ran into a problem", "tool": "", "detail": "", "ok": False})
        if event == "sub_start":
            a["helpers"] += 1
        elif event == "sub_end":
            a["helpers"] = max(0, a["helpers"] - 1)
        if late:
            return
        state, doing = {"start": ("idle", ""), "turn": ("working", "thinking"), "think": ("working", "thinking"), "write": ("working", "writing"),
                        "tool": ("working", a["steps"][-1]["doing"] if a["steps"] else ""), "tool_done": ("working", "thinking"),
                        "waiting": ("waiting", "waiting for you"), "answered": ("working", "thinking"), "idle": ("idle", ""),
                        "error": ("idle", "stopped with a problem"), "end": ("ended", "")}.get(event, (a["state"], a["doing"]))
        if a["state"] == "ended" and event not in ("start", "turn"):
            return
        if state == "idle" and event in ("idle", "error"):
            a["helpers"] = 0
        if (state, doing) != (a["state"], a["doing"]):
            if (state == "working") != (a["state"] == "working"):
                a["since"] = now                               # how long it has been working, or resting
            a["state"], a["doing"] = state, doing
        a["tool"], a["detail"] = (tool, detail) if event == "tool" else ("", "")

    def _touch(self, a: dict) -> None:
        a["seen"] = time.time()
        a["v"] += 1

    # -- Cerys herself, from her activity feed --------------------------------
    def cerys(self, ev: dict, origin: dict | None = None) -> None:
        """One event of server/activity.py: kinds and tool names only, as everywhere."""
        src, kind, phase = ev.get("src"), ev.get("kind"), ev.get("phase")
        event = {"turn": "turn" if phase == "start" else "idle", "think": "think", "tokens": "write", "tool": "tool" if phase == "start" else "tool_done",
                 "pending": "waiting", "error": "error"}.get(kind)
        if event is None:
            return
        row = {"kind": "cerys", "event": event, "tool": ev.get("name") or "", "ok": ev.get("ok"), "device": HERE}
        if src == "desk":
            origin = origin or {}
            row.update(session=origin.get("session") or "desk", device=origin.get("device") or HERE, project=origin.get("project") or "", pid=origin.get("pid"),
                       title=origin.get("title") or "Cerys's Repl")
        elif src == "door":
            row.update(session=f"door:{ev.get('via') or 'program'}", title=f"Cerys's model for {ev.get('via') or 'a program'}")
        else:
            row.update(session=src, title="Cerys by voice in Cerys Desktop" if src == "cerys-desktop-voice" else "Cerys's phone chat")
        self.report(row)

    # -- what is looked up while somebody watches ----------------------------
    def look(self, modules: list[dict] | None, programs: list[dict] | None) -> None:
        """`modules`: the Think Tank's runs and those of Cerys Desktop's add-ons; `programs`: agent programs running on this computer. None: couldn't look."""
        with self._lock:
            if not self.settings["on"]:
                return
            hidden = {h.lower() for h in self.settings["hidden"]}
            if modules is not None:
                found = set()
                for m in modules:
                    key = f"{HERE}/{m['kind']}/module"
                    found.add(key)
                    a = self._agents.get(key) or self._new(key, m["kind"], HERE, "module", "cerys-desktop")
                    state = {"running": "working", "paused": "idle", "stopping": "working"}.get(m.get("state"), "quiet")
                    doing = {"paused": "paused", "stopping": "stopping"}.get(m.get("state"), "running" if state == "working" else "")
                    now = (state, doing, m.get("progress"))
                    if now != (a["state"], a["doing"], a["progress"]):
                        a["state"], a["doing"], a["progress"] = now
                        self._touch(a)
                    a["seen"] = time.time()
                for key, a in list(self._agents.items()):
                    if a["how"] == "cerys-desktop" and key not in found and a["state"] != "ended":
                        self._end(a)
            if programs is not None:
                alive = {p["pid"] for p in programs}
                known = {(a["kind"], a["project"]) for a in self._agents.values() if a["how"] == "reports" and a["device"] == HERE and a["state"] != "ended"}
                pids = {a["pid"] for a in self._agents.values() if a["how"] == "reports" and a["device"] == HERE}
                for a in self._agents.values():                # it crashed or was closed without saying so
                    if a["device"] == HERE and a["pid"] and a["state"] != "ended" and a["how"] in ("reports", "seen") and a["pid"] not in alive \
                            and not Path(f"/proc/{a['pid']}").exists():
                        self._end(a)
                for p in programs:
                    key = f"{HERE}/{p['kind']}/pid-{p['pid']}"
                    reported = p["pid"] in pids or (p["kind"], p["project"]) in known
                    if reported or p["project"].lower() in hidden:
                        self._agents.pop(key, None)
                    elif key not in self._agents:
                        a = self._new(key, p["kind"], HERE, f"pid-{p['pid']}", "seen")
                        a.update(project=_line(p["project"], 60), pid=p["pid"], state="quiet", started=p["started"], since=p["started"])
                        self._touch(a)
                    else:
                        self._agents[key]["seen"] = time.time()
            self._prune()

    def _end(self, a: dict) -> None:
        a.update(state="ended", doing="", tool="", detail="", since=time.time(), helpers=0)
        self._touch(a)

    def _prune(self) -> None:
        now = time.time()
        for key, a in list(self._agents.items()):
            if a["state"] == "working" and a["how"] == "reports" and now - a["seen"] > QUIET_S:
                a.update(state="quiet", doing="")               # nothing for a while: say so instead of "working"
                a["v"] += 1
            if now - a["seen"] > (KEEP_ENDED_S if a["state"] == "ended" or a["session"].startswith("door:") else KEEP_IDLE_S):
                del self._agents[key]
        for a in sorted(self._agents.values(), key=lambda a: a["seen"])[:max(0, len(self._agents) - MAX_AGENTS)]:
            del self._agents[a["id"]]

    # -- what goes out ----------------------------------------------------
    @staticmethod
    def _row(a: dict) -> dict:
        return {k: a[k] for k in ("id", "kind", "device", "project", "state", "doing", "tool", "detail", "started", "since", "seen", "tools",
                                  "helpers", "progress", "how")} | {
            "name": a["title"] or TITLES.get(a["kind"], a["kind"].replace("-", " ").capitalize()), "steps": list(a["steps"])[-SHOWN_STEPS:][::-1]}

    def everything(self) -> dict:
        with self._lock:
            self._prune()
            return {"agents": [self._row(a) for a in self._agents.values()], "settings": dict(self.settings), "here": HERE, "now": time.time()}

    def changes(self, seen: dict[str, int]) -> dict | None:
        """What is new to a watcher; `seen` is its own memory of versions, and is brought up to date."""
        with self._lock:
            self._prune()
            changed = [self._row(a) for k, a in self._agents.items() if seen.get(k) != a["v"]]
            gone = [k for k in seen if k not in self._agents]
            seen.clear()
            seen.update({k: a["v"] for k, a in self._agents.items()})
        return {"changed": changed, "gone": gone, "now": time.time()} if changed or gone else None

    def choose(self, data: dict) -> dict:
        with self._lock:
            value = dict(self.settings)
            for key in ("on", "details"):
                if key in data:
                    if type(data[key]) is not bool:
                        raise ValueError(f"{key} is yes or no")
                    value[key] = data[key]
            if "hidden" in data:
                names = data["hidden"]
                if not isinstance(names, list) or len(names) > 50 or not all(isinstance(n, str) for n in names):
                    raise ValueError("hidden is a list of project names")
                value["hidden"] = sorted({_line(n, 60).replace("/", "") for n in names} - {""})
            _save_settings(value)
            self.settings = value
            hidden = {h.lower() for h in value["hidden"]}
            for key, a in list(self._agents.items()):
                if not value["on"] or a["project"].lower() in hidden:
                    del self._agents[key]
                elif not value["details"]:
                    a["detail"] = ""
                    for step in a["steps"]:
                        step["detail"] = ""
                    a["v"] += 1
            return dict(value)

    def forget(self) -> None:
        with self._lock:
            self._agents.clear()


hub = Hub()
activity.sinks.append(hub.cerys)


# ---------- agent programs on this computer ----------

_PROGRAMS = ("claude", "opencode", "codex", "gemini", "aider", "goose", "crush", "amp", "qwen", "cursor-agent", "copilot")
_SERVERS = {"serve", "service", "server", "mcp", "acp", "update", "upgrade", "--version", "daemon"}


def programs(proc: Path = Path("/proc")) -> list[dict]:
    """The owner's running agent programs: name, folder's name, start. Of the command line only the program's own name is used."""
    found = []
    ticks, boot = os.sysconf("SC_CLK_TCK"), 0.0
    try:
        boot = float(next(line for line in (proc / "stat").read_text().splitlines() if line.startswith("btime")).split()[1])
    except (OSError, StopIteration, ValueError):
        pass
    for p in proc.iterdir():
        if not p.name.isdigit():
            continue
        try:
            if p.stat().st_uid != os.getuid():
                continue
            argv = (p / "cmdline").read_bytes().split(b"\0")[:4]
            words = [a.decode("utf-8", "replace") for a in argv if a]
            if not words:
                continue
            names = [Path(w).name.removesuffix(".js").removesuffix(".mjs") for w in words[:2]]
            at = 0 if names[0] in _PROGRAMS else 1 if len(names) > 1 and names[0] in ("node", "bun", "python", "python3") and names[1] in _PROGRAMS else None
            if at is None or len(words) > at + 1 and words[at + 1] in _SERVERS:
                continue
            stat = (p / "stat").read_text().rsplit(")", 1)[1].split()
            found.append({"pid": int(p.name), "parent": int(stat[1]), "kind": names[at], "project": Path(os.readlink(p / "cwd")).name or "/",
                          "started": boot + int(stat[19]) / ticks if boot else time.time()})
        except (OSError, ValueError, IndexError):
            continue                                           # it ended while we looked, or isn't ours to read
    pids = {f["pid"] for f in found}
    return [{k: v for k, v in f.items() if k != "parent"} for f in found if f["parent"] not in pids]      # not its own helpers


def _look() -> None:
    from . import cerys_app_api
    modules = None
    try:
        modules = cerys_app_api._think_tank() + cerys_app_api._cockpit()
    except Exception as err:  # noqa: BLE001 - Cerys Desktop isn't there, or is closed half-way
        log.debug("Cerys Desktop's runs are unknown (%s)", type(err).__name__)
    try:
        seen = programs()
    except OSError:
        seen = None
    hub.look(modules, seen)


_looked = {"at": 0.0}


async def _look_now_and_then() -> None:
    if time.monotonic() - _looked["at"] >= LOOK_EVERY_S:
        _looked["at"] = time.monotonic()
        await run_in_threadpool(_look)


# ---------- the routes ----------

@router.post("/report", dependencies=[Depends(rate_limit("agents", 3000))])
async def report(request: Request):
    """One event, or a few as {"events": [...]}. The answer says whether file names are wanted at all, so a reporter can leave them out."""
    data = await _body(request, 65536)
    rows = data["events"] if isinstance(data.get("events"), list) else [data]
    taken = sum(hub.report(r) for r in rows[:50] if isinstance(r, dict))
    return {"taken": taken, "on": hub.settings["on"], "details": hub.settings["details"]}


@router.get("", dependencies=[Depends(rate_limit("agents_read", 240))])
async def everything():
    await _look_now_and_then()
    return hub.everything()


_watching = {"n": 0}


@router.get("/stream")
async def stream():
    if _watching["n"] >= MAX_WATCHERS:
        raise HTTPException(429, "too many are watching")

    async def gen():
        _watching["n"] += 1
        try:
            await _look_now_and_then()
            seen: dict[str, int] = {}
            hub.changes(seen)
            yield f"data: {json.dumps({'type': 'all', **hub.everything()})}\n\n"
            beat, settings = time.monotonic(), dict(hub.settings)
            while True:
                await asyncio.sleep(PUSH_EVERY_S)
                await _look_now_and_then()
                if settings != hub.settings:
                    settings = dict(hub.settings)
                    hub.changes(seen)
                    yield f"data: {json.dumps({'type': 'all', **hub.everything()})}\n\n"
                elif new := hub.changes(seen):
                    yield f"data: {json.dumps({'type': 'changes', **new})}\n\n"
                elif time.monotonic() - beat > BEAT_S:
                    yield 'data: {"type": "beat"}\n\n'
                else:
                    continue
                beat = time.monotonic()
        finally:
            _watching["n"] -= 1
    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@router.put("/settings", dependencies=[Depends(rate_limit("agents_write", 30))])
async def choose(request: Request):
    try:
        return {"settings": await run_in_threadpool(hub.choose, await _body(request))}
    except ValueError as err:
        raise HTTPException(400, str(err)) from None
