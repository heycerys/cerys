"""Hands on another computer (the laptop) over the owner's Tailscale SSH.

The brain talks to a small helper agent on that machine (`scripts/hands_agent.py`, installed as
~/.local/bin/cerys-agent): one JSON request on stdin, one marked JSON line on stdout. The agent runs the
same `server/hands.py` there, so trust mode, the hard safety floor, privacy checks, GUI control and the
audit-safe result texts are the same on every computer. Nothing listens on a port; SSH is the only door.

Configure a computer in config/settings.toml:
    [hands.hosts.laptop]
    ssh = "laptop"                  # Tailscale hostname or ~/.ssh/config alias
    # agent = "python3 ~/.local/bin/cerys-agent"   # optional override
No hosts configured -> only the desktop exists (exactly as before).

Privacy: requests contain only the tool arguments (never conversation text/tokens); screenshots come
back over the encrypted SSH stream and the local copy for her vision encoder is owner-only (0600 in a
0700 folder, kept to 20 per computer), pruned like the desktop's own screenshots. Errors never include
file contents. The brain's audit log records the computer, tool, target and outcome as usual.
"""
from __future__ import annotations

import base64
import json
import os
import re
import secrets
import subprocess
import time
from pathlib import Path

from . import hands, net_log
from .config import DATA_DIR
from .hands import HandsError

MARKER = "@@CERYS_AGENT@@"
_SHOT_RE = re.compile(r"^(Screenshot of .* saved to )(.+?)( \([^()]*\)\.)$")
_SHOT_WHERE_RE = re.compile(r"^Screenshot of (all screens|\S+) ")
_SHOT_REGION_RE = re.compile(r"^Screenshot of .*? region ([-\d.,]+) saved to ")
# Each computer's last screenshot (its monitor, or "all", plus optional zoomed region): her click/move_cursor
# positions there are 0-1000 across that picture, and the agent is a fresh process per request, so the brain
# tells it which picture she means.
_LAST_SHOT: dict[str, dict] = {}


def _shot_dir() -> Path:
    # Read DATA_DIR from server.config at call time so throwaway test dirs work.
    from . import config
    return Path(config.DATA_DIR) / "remote_shots"


def host_config(host: str) -> dict:
    hosts = hands.H.get("hosts") or {}
    cfg = hosts.get(host) if isinstance(hosts, dict) else None
    if not isinstance(cfg, dict):
        raise HandsError(f"'{host}' isn't set up as a computer yet (see [hands.hosts] in config/settings.toml)")
    if not (cfg.get("ssh") or cfg.get("argv")):
        raise HandsError(f"[hands.hosts.{host}] needs an ssh destination")
    return cfg


def _ssh_argv(cfg: dict, host: str) -> list[str]:
    dest = str(cfg.get("ssh") or host)
    timeout_s = int(cfg.get("connect_timeout_s") or 8)
    agent_cmd = str(cfg.get("agent") or "python3 ~/.local/bin/cerys-agent")
    return ["ssh", "-o", "BatchMode=yes", "-o", f"ConnectTimeout={timeout_s}",
            "-o", "ServerAliveInterval=10", "-o", "ServerAliveCountMax=2", dest, agent_cmd]


def _run_ssh(argv: list[str], payload: str, timeout: float):
    """Run the SSH call (tests replace this with the local agent process)."""
    try:
        return subprocess.run(argv, input=payload.encode("utf-8"), capture_output=True, timeout=timeout)
    except FileNotFoundError:
        raise HandsError("ssh isn't installed here")
    except subprocess.TimeoutExpired:
        raise HandsError(f"the other computer didn't answer in {timeout:.0f} s")


def timeout_for(action: str, args: dict | None = None) -> float:
    caps = hands.H
    if action == "run_command":
        confirmed = bool((args or {}).get("confirmed"))
        return float(caps["confirmed_timeout_s"] if confirmed else caps["command_timeout_s"]) + 20
    if action == "type_text":
        return 70.0
    if action in ("press_keys", "screenshot"):
        return 40.0
    if action in ("open_app", "open_url"):
        return 70.0                       # it waits for the window and the page, and after a crash once more
    if action == "search_files":
        return float(caps["search_time_s"]) + 20
    return 30.0


def request(host: str, action: str, args: dict | None = None, timeout: float | None = None) -> dict:
    cfg = host_config(host)
    payload = json.dumps({"action": action, "args": args or {}}, ensure_ascii=False)
    limit = timeout_for(action, args) if timeout is None else timeout
    argv = cfg.get("argv")
    if isinstance(argv, list) and argv:
        # Internal/test hook: run the agent locally instead of ssh.
        proc = subprocess.run([str(x) for x in argv], input=payload.encode("utf-8"),
                              capture_output=True, timeout=limit)
    else:
        ok = False
        try:
            proc = _run_ssh(_ssh_argv(cfg, host), payload, limit)
            ok = proc.returncode == 0
        finally:
            net_log.program("ssh", "cerys.remote_hands", ok)
    out = proc.stdout
    if isinstance(out, bytes):
        out = out.decode("utf-8", "replace")
    err = proc.stderr
    if isinstance(err, bytes):
        err = err.decode("utf-8", "replace")
    for line in reversed((out or "").splitlines()):
        if line.startswith(MARKER):
            try:
                resp = json.loads(line[len(MARKER):])
            except ValueError:
                raise HandsError(f"the {host} agent sent a reply I couldn't read")
            if not isinstance(resp, dict):
                raise HandsError(f"the {host} agent sent a reply I couldn't read")
            return resp
    detail = " ".join((err or "").strip().split())[:200]
    if proc.returncode != 0 or not (out or "").strip():
        raise HandsError(f"can't reach the {host} over Tailscale SSH"
                         + (f": {detail}" if detail else " (connection failed)"))
    raise HandsError(f"the {host} agent didn't answer (is ~/.local/bin/cerys-agent installed there?)"
                     + (f": {detail}" if detail else ": " + " ".join((out or "").strip().split())[:160]))


def _save_remote_image(host: str, image: dict) -> str | None:
    if not isinstance(image, dict):
        return None
    mime = str(image.get("mime") or "image/png")
    data = image.get("data")
    ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/webp": ".webp"}.get(mime)
    if not ext or not isinstance(data, str):
        return None
    try:
        raw = base64.b64decode(data, validate=True)
    except (ValueError, TypeError):
        return None
    if not raw or len(raw) > 25 * 1024 * 1024:
        return None
    folder = _shot_dir()
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(folder, 0o700)
    out = folder / f"{host}-shot-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}{ext}"
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(raw)
    # Keep the last 20 remote screenshots per computer (owner-only, like data/screenshots).
    try:
        shots = sorted(folder.glob(f"{host}-shot-*"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in shots[20:]:
            old.unlink(missing_ok=True)
    except OSError:
        pass
    return str(out)


def call(host: str, action: str, args: dict | None = None, timeout: float | None = None) -> str:
    args = dict(args or {})
    shot = _LAST_SHOT.get(host) or {}
    if action in ("click", "move_cursor") and isinstance(shot, dict):
        if not args.get("screen") and shot.get("monitor"):
            args["screen"] = shot["monitor"]
        if not args.get("region") and shot.get("region"):
            args["region"] = list(shot["region"])
    resp = request(host, action, args, timeout=timeout)
    if not resp.get("ok"):
        raise HandsError(str(resp.get("error") or f"the {host} refused"))
    result = str(resp.get("result") or "")
    if action == "screenshot":
        text = result.strip()
        where = _SHOT_WHERE_RE.match(text)
        if where:
            region = None
            rm = _SHOT_REGION_RE.match(text)
            if rm:
                try:
                    vals = [float(x) for x in re.split(r"[,\s]+", rm.group(1).strip()) if x]
                    if len(vals) == 4:
                        region = vals
                except ValueError:
                    region = None
            _LAST_SHOT[host] = {"monitor": "all" if where.group(1) == "all screens" else where.group(1),
                                "region": region}
    if action == "screenshot" and resp.get("images"):
        images = resp.get("images")
        first = images[0] if isinstance(images, list) and images else None
        local = _save_remote_image(host, first) if first else None
        if local:
            m = _SHOT_RE.match(result.strip())
            if m:
                result = f"{m.group(1)}{local}{m.group(3)}"
            else:
                result += f"\n[image saved locally at {local}]"
    return result


def classify(host: str, command: str, cwd: str = "") -> tuple[str, str]:
    resp = request(host, "classify", {"command": command, "cwd": cwd}, timeout=15.0)
    if not resp.get("ok"):
        raise HandsError(str(resp.get("error") or f"the {host} refused"))
    data = resp.get("data") if isinstance(resp.get("data"), dict) else {}
    kind = str(data.get("kind") or "confirm")
    if kind not in ("auto", "confirm", "refuse"):
        kind = "confirm"
    return kind, str(data.get("reason") or "")


def ping(host: str) -> dict:
    resp = request(host, "ping", {}, timeout=15.0)
    if not resp.get("ok"):
        raise HandsError(str(resp.get("error") or f"the {host} didn't answer"))
    return resp.get("data") if isinstance(resp.get("data"), dict) else {}
