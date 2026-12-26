#!/usr/bin/env python3
"""Tells Agent View what an AI agent on this computer is doing (server/agents.py). Standard library only, one file, so it can be
copied to any computer in the owner's own network. scripts/setup_agents.py installs it for Claude Code and OpenCode.

    agent_report.py hook claude < event.json          Claude Code's hooks run this (~/.claude/settings.json)
    agent_report.py hook opencode < event.json        so does OpenCode's plugin (scripts/agent_view_opencode.js)
    agent_report.py run [--kind codex] -- codex ...   any other program: shown while it runs
    agent_report.py send --kind mybot --session 1 --event tool --tool search [--project name]     from a script of your own

What is sent: the kind of agent, this computer's name, the project folder's name, the kind of event, the tool's name, and an id for the
session. Only when the owner switched details on, also the name of the file a tool works on: never its folder, never its content, and
nothing for names that look like secrets. Never a prompt, an answer, a command or a path. It goes to the brain on the owner's own
computer (127.0.0.1, or its Tailscale address) and nowhere else.

It never disturbs the agent: no output, no error, exit code 0, and it gives up after a second and a half.
"""
import json
import os
import re
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

CONFIG = Path(os.environ.get("AGENT_VIEW_CONFIG") or Path.home() / ".config" / "agent-view" / "config.json")
TIMEOUT_S = 1.5
SECRET = re.compile(r"(^\.env|\.(pem|key|p12|pfx|kdbx|gpg|asc)$|^id_(rsa|ed25519|ecdsa|dsa)|secret|credential|password|passwd|token|^\.netrc$)", re.I)


def read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def config() -> dict:
    """{"url", "secrets", "device"}: where the brain is, and the file its token and login are read from (never copied)."""
    c = read_json(CONFIG)
    return {"url": str(os.environ.get("AGENT_VIEW_URL") or c.get("url") or "http://127.0.0.1:8190").rstrip("/"),
            "secrets": Path(str(c.get("secrets") or Path.home() / "cerys" / "assistant" / "config" / "secrets.toml")).expanduser(),
            "device": str(c.get("device") or re.sub(r"[^\w.-]", "-", socket.gethostname().split(".")[0])[:40] or "a-computer")}


def details_wanted() -> bool:
    """The brain says so in its answers; the last answer is remembered beside the config. Without one: no."""
    return read_json(CONFIG.with_name("answer.json")).get("details") is True


def post(rows: list, conf: dict) -> bool:
    import tomllib
    try:
        with open(conf["secrets"], "rb") as f:
            s = tomllib.load(f)
        token, login = str(s.get("token") or ""), str((s.get("allowed_logins") or [""])[0])
        if not token:
            return False
        body = json.dumps({"events": [{**r, "device": conf["device"], "at": r.get("at") or time.time()} for r in rows]}).encode()
        req = urllib.request.Request(conf["url"] + "/api/agents/report", data=body, headers={
            "Authorization": "Bearer " + token, "Tailscale-User-Login": login, "Content-Type": "application/json"})
        # no proxies: this only ever goes to the owner's own computer
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=TIMEOUT_S) as r:
            answer = json.loads(r.read(65536))
    except Exception:  # noqa: BLE001 - the brain is away, or Agent View isn't there: the agent must not notice
        return False
    if (answer.get("details") is True) != details_wanted():
        try:
            path = CONFIG.with_name("answer.json")
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"details": answer.get("details") is True}, f)
        except OSError:
            pass
    return True


def project(folder) -> str:
    """The name of the project's folder: the nearest one with a .git, else the folder itself. The home folder has no name."""
    try:
        here = Path(str(folder or os.getcwd()))
        for p in (here, *here.parents):
            if (p / ".git").exists():
                here = p
                break
        return "" if here in (Path.home(), Path("/")) else here.name[:60]
    except (OSError, ValueError):
        return ""


def file_name(tool_input) -> str:
    """The file a tool works on, by name only. A command or a search never counts as one."""
    if not isinstance(tool_input, dict) or not details_wanted():
        return ""
    for key in ("file_path", "filePath", "path", "notebook_path", "file"):
        value = tool_input.get(key)
        if isinstance(value, str) and value.strip():
            name = value.replace("\\", "/").rstrip("/").rsplit("/", 1)[-1][:80]
            return "a private file" if SECRET.search(name) else name
    return ""


def agent_pid(name: str):
    """The agent this hook runs under, so the brain can tell when it is gone."""
    pid = os.getppid()
    for _ in range(6):
        try:
            words = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
            if any(Path(w.decode("utf-8", "replace")).name.removesuffix(".js") == name for w in words[:2] if w):
                return pid
            pid = int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
        except (OSError, ValueError, IndexError):
            return None
        if pid <= 1:
            return None
    return None


CLAUDE = {"SessionStart": "start", "UserPromptSubmit": "turn", "PreToolUse": "tool", "PostToolUse": "tool_done", "PostToolUseFailure": "tool_done",
          "PermissionRequest": "waiting", "Stop": "idle", "StopFailure": "error", "SessionEnd": "end", "SubagentStart": "sub_start", "SubagentStop": "sub_end"}


def claude(d: dict):
    name = d.get("hook_event_name")
    event = CLAUDE.get(name)
    if name == "Notification":
        event = {"permission_prompt": "waiting", "agent_needs_input": "waiting", "elicitation_dialog": "waiting", "idle_prompt": "idle"}.get(d.get("notification_type"))
    if name == "SessionEnd" and d.get("reason") in ("clear", "resume"):
        event = "end"
    if event is None or not d.get("session_id"):
        return None
    if d.get("agent_id") and event in ("idle", "turn", "end"):
        return None                                    # a helper finished, not the session
    row = {"kind": "claude", "session": str(d["session_id"])[:80], "event": event, "project": project(d.get("cwd")), "pid": agent_pid("claude")}
    if event in ("tool", "tool_done"):
        row.update(tool=str(d.get("tool_name") or "")[:64], detail=file_name(d.get("tool_input")), ok=name != "PostToolUseFailure")
    return row


OPENCODE = {"session.execution.started": "turn", "session.execution.succeeded": "idle", "session.execution.interrupted": "idle",
            "session.execution.failed": "error", "session.tool.called": "tool", "session.tool.success": "tool_done", "session.tool.failed": "tool_done",
            "permission.asked": "waiting", "permission.replied": "answered", "session.text.started": "write", "session.deleted": "end"}


def opencode(d: dict):
    """The plugin sends {type, session, directory, tool, input, at, pid}; the input stays on this computer."""
    event = OPENCODE.get(d.get("type"))
    if event is None or not d.get("session"):
        return None
    row = {"kind": "opencode", "session": str(d["session"])[:80], "event": event, "project": project(d.get("directory")), "pid": d.get("pid"), "at": d.get("at")}
    if event in ("tool", "tool_done"):
        row.update(tool=str(d.get("tool") or "")[:64], detail=file_name(d.get("input")), ok=d.get("type") != "session.tool.failed")
    return row


def hook(which: str) -> None:
    at = time.time()
    d = json.loads(sys.stdin.read(4 << 20) or "{}")
    rows = d if isinstance(d, list) else [d]
    made = [r for r in ({"claude": claude, "opencode": opencode}[which](x) for x in rows[:50] if isinstance(x, dict)) if r]
    if made:
        post([{**r, "at": r.get("at") or at} for r in made], config())


def option(args: list, name: str, default: str = "") -> str:
    return args[args.index(name) + 1] if name in args and args.index(name) + 1 < len(args) else default


def run(args: list) -> int:
    """Start a program and show it while it runs. Its own output, input and exit code are untouched."""
    split = args.index("--") if "--" in args else 0
    own, command = args[:split], args[split + 1 if "--" in args else 0:]
    if not command:
        print("usage: agent_report.py run [--kind name] -- program ...", file=sys.stderr)
        return 2
    kind = re.sub(r"[^a-z0-9-]", "-", (option(own, "--kind") or Path(command[0]).name).lower())[:24]
    conf, base = config(), {"kind": kind, "session": f"run-{os.getpid()}", "project": project(None)}
    try:
        child = subprocess.Popen(command)
    except OSError as err:
        print(f"{command[0]}: {err.strerror}", file=sys.stderr)
        return 127
    post([{**base, "event": "turn", "pid": child.pid}], conf)
    while True:
        try:
            code = child.wait(timeout=300)
            break
        except subprocess.TimeoutExpired:
            post([{**base, "event": "turn"}], conf)    # still there
        except KeyboardInterrupt:
            continue                                   # the program got it too, and decides
    post([{**base, "event": "end"}], conf)
    return code if code >= 0 else 128 - code


def main() -> int:
    args = sys.argv[1:]
    if args[:1] == ["run"]:
        return run(args[1:])
    if args[:1] == ["send"]:
        row = {k: option(args, "--" + k) for k in ("kind", "session", "event", "tool", "project", "detail")}
        ok = post([{**row, "project": row["project"] or project(None), "detail": row["detail"] if details_wanted() else ""}], config())
        print("sent" if ok else "Agent View didn't answer", file=sys.stderr)
        return 0 if ok else 1
    if args[:1] == ["hook"] and args[1:2] in (["claude"], ["opencode"]):
        try:
            hook(args[1])
        except Exception:  # noqa: BLE001 - see above: the agent must not notice
            pass
        return 0
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
