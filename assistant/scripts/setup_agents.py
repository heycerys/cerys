#!/usr/bin/env python3
"""Connect the AI agents on this computer to Agent View (server/agents.py), or disconnect them.

    python3 scripts/setup_agents.py                                  # what is connected
    python3 scripts/setup_agents.py install [--url https://<computer>.<tailnet>:8443] [--secrets FILE] [--only claude,opencode]
    python3 scripts/setup_agents.py remove

On another computer: copy this file, agent_report.py and agent_view_opencode.js there, and run install with --url (the brain's
Tailscale address). What it touches, all of it the owner's own files:
- ~/.local/share/agent-view/agent_report.py: the reporter (its text says exactly what is sent)
- ~/.config/agent-view/config.json (0600): the brain's address and where its token is read from. The token itself isn't copied.
- ~/.claude/settings.json: hooks that run the reporter. Every other setting and hook stays; the file before the first change is kept as
  settings.json.before-agent-view.
- ~/.config/opencode/plugins/agent-view.js
`remove` takes out exactly these again. Running either twice changes nothing more.
"""
import argparse
import json
import os
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
HOME = Path.home()
REPORTER = HOME / ".local" / "share" / "agent-view" / "agent_report.py"
CONFIG = HOME / ".config" / "agent-view" / "config.json"
CLAUDE = HOME / ".claude" / "settings.json"
OPENCODE = HOME / ".config" / "opencode" / "plugins" / "agent-view.js"
EVENTS = ("SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse", "PostToolUseFailure", "PermissionRequest", "Notification", "Stop",
          "StopFailure", "SubagentStart", "SubagentStop", "SessionEnd")
MARK = "agent-view/agent_report.py"
# Never any output and always exit code 0, also when the file is gone: a hook must not be able to change what Claude does.
COMMAND = f'python3 -I -S "$HOME/.local/share/{MARK}" hook claude >/dev/null 2>&1 || true'


def write(path: Path, text: str, mode: int = 0o600) -> None:
    import secrets
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    real = path.resolve() if path.is_symlink() else path             # a settings file kept in a dotfiles folder stays a link
    tmp = real.with_name(f".{real.name}.{secrets.token_hex(6)}.agent-view.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, mode)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if real.exists():
            shutil.copymode(real, tmp)
        os.replace(tmp, real)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def claude_settings() -> dict | None:
    """None when the file is there but can't be read as settings: then it is left alone."""
    if not CLAUDE.exists():
        return {}
    try:
        data = json.loads(CLAUDE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("hooks", {}), dict) else None


def without(settings: dict) -> dict:
    """The settings with our hooks taken out, and nothing else changed."""
    hooks = {}
    for event, groups in (settings.get("hooks") or {}).items():
        kept = []
        for g in groups if isinstance(groups, list) else [groups]:
            if isinstance(g, dict) and isinstance(g.get("hooks"), list):
                rest = [h for h in g["hooks"] if not (isinstance(h, dict) and MARK in str(h.get("command")))]
                if rest or not g["hooks"]:
                    kept.append({**g, "hooks": rest})
            else:
                kept.append(g)
        if kept or not groups:
            hooks[event] = kept if isinstance(groups, list) else groups
    out = {k: v for k, v in settings.items() if k != "hooks"}
    return {**out, "hooks": hooks} if hooks or settings.get("hooks") == {} else out


def with_ours(settings: dict) -> dict:
    out = without(settings)
    hooks = dict(out.get("hooks") or {})
    for event in EVENTS:
        # In the background, except the last one: Claude Code doesn't wait for those when it closes.
        ours = {"type": "command", "command": COMMAND, "timeout": 5, **({} if event == "SessionEnd" else {"async": True})}
        hooks[event] = [*(hooks.get(event) or []), {"hooks": [ours]}]
    return {**out, "hooks": hooks}


def connected() -> dict:
    s = claude_settings()
    return {"reporter": REPORTER.exists(), "claude": bool(s) and MARK in json.dumps(s.get("hooks") or {}), "opencode": OPENCODE.exists()}


def install(url: str, secrets: str, only: set, device: str = "") -> list[str]:
    said = []
    write(REPORTER, (HERE / "agent_report.py").read_text(encoding="utf-8"), 0o700)
    try:
        conf = json.loads(CONFIG.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        conf = {}
    conf.update({k: v for k, v in (("url", url), ("secrets", secrets), ("device", device)) if v})
    conf.setdefault("url", "http://127.0.0.1:8190")
    write(CONFIG, json.dumps(conf, indent=1) + "\n")
    said.append("the reporter is in place")
    if "claude" in only and (shutil.which("claude") or CLAUDE.parent.is_dir()):
        now = claude_settings()
        if now is None:
            said.append(f"{CLAUDE} can't be read, so Claude Code was left alone")
        else:
            backup = CLAUDE.with_name("settings.json.before-agent-view")
            if CLAUDE.exists() and not backup.exists():
                shutil.copy2(CLAUDE, backup)
            new = with_ours(now)
            if new != now:
                write(CLAUDE, json.dumps(new, indent=2, ensure_ascii=False) + "\n")
            said.append("Claude Code is connected")
    if "opencode" in only and (shutil.which("opencode") or OPENCODE.parent.parent.is_dir()):
        write(OPENCODE, (HERE / "agent_view_opencode.js").read_text(encoding="utf-8"))
        said.append("OpenCode is connected (from its next start)")
    return said


def remove() -> list[str]:
    said, now = [], claude_settings()
    if now:
        new = without(now)
        if new != now:
            write(CLAUDE, json.dumps(new, indent=2, ensure_ascii=False) + "\n")
            said.append("Claude Code is disconnected")
    if OPENCODE.exists():
        OPENCODE.unlink()
        said.append("OpenCode is disconnected (from its next start)")
    for path in (REPORTER, CONFIG, CONFIG.with_name("answer.json")):
        if path.exists():
            path.unlink()
            said.append(f"removed {path.name}")
    return said or ["nothing was connected"]


def main() -> int:
    ap = argparse.ArgumentParser(description="Connect this computer's AI agents to Agent View.")
    ap.add_argument("do", nargs="?", choices=("status", "install", "remove"), default="status")
    ap.add_argument("--url", default="", help="the brain's address, when it runs on another computer")
    ap.add_argument("--secrets", default="", help="the file with the brain's token (default ~/cerys/assistant/config/secrets.toml)")
    ap.add_argument("--device", default="", help="what to call this computer (default: its own name)")
    ap.add_argument("--only", default="claude,opencode")
    a = ap.parse_args()
    if a.do == "status":
        for name, on in connected().items():
            print(f"{name}: {'yes' if on else 'no'}")
        return 0
    if a.url and not a.url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        print("use the brain's https:// address: the token would travel in the open", file=sys.stderr)
        return 2
    print("\n".join(install(a.url, a.secrets, set(a.only.split(",")), a.device) if a.do == "install" else remove()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
