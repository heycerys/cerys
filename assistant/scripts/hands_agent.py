#!/usr/bin/env python3
"""Cerys's small hands helper for another computer (the laptop).

Installed on that machine as ~/.local/bin/cerys-agent (a symlink to this file in the repo). The brain
runs it over the owner's Tailscale SSH: one JSON request on stdin, one JSON line on stdout. It calls the
same server/hands.py on this computer, so the trust-mode policy, hard safety floor, privacy checks,
audit-safe messages and Hyprland 0.57 GUI control are identical everywhere. Nothing runs as root; sudo
stays refused. Stdlib only; no network of its own.

Request:  {"action": "screenshot", "args": {"monitor": "all"}}
Response: {"ok": true, "result": "...", "data": {...}?, "images": [{"mime": "image/png", "data": "<base64>"}]?}
Errors:   {"ok": false, "error": "..."}
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import socket
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import hands  # noqa: E402

MARKER = "@@CERYS_AGENT@@"
MAX_IMAGE_BYTES = 20 * 1024 * 1024
_SHOT_RE = re.compile(r"^Screenshot of .* saved to (.+?) \([^()]*\)\.$")


def _truthy(v) -> bool:
    return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")


def ensure_desktop_env() -> None:
    """Over SSH there are no Wayland/Hyprland variables. server/hands.py looks the live session up (the systemd
    user manager's environment, then Hyprland's own instance list) and checks it against the live sockets; no other
    process's environment is read. Set them here too so everything this request runs sees the same session."""
    for k, v in hands.desktop_env().items():
        os.environ[k] = v
    if not os.environ.get("XDG_RUNTIME_DIR"):
        rt = f"/run/user/{os.getuid()}"
        if os.path.isdir(rt):
            os.environ["XDG_RUNTIME_DIR"] = rt


def _int(value, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _screenshot_with_image(args: dict) -> dict:
    msg = hands.screenshot(str(args.get("path", "") or ""), str(args.get("monitor", "") or ""),
                           str(args.get("region", "") or ""))
    out: dict = {"result": msg}
    m = _SHOT_RE.match(msg.strip())
    if m:
        p = Path(m.group(1))
        try:
            if p.is_file() and not p.is_symlink():
                size = p.stat().st_size
                if 0 < size <= MAX_IMAGE_BYTES:
                    out["images"] = [{"mime": "image/png",
                                      "data": base64.b64encode(p.read_bytes()).decode("ascii")}]
        except OSError:
            pass
    return out


def dispatch(action: str, args: dict) -> dict:
    if action == "ping":
        sess = bool(hands.desktop_env())
        return {"result": f"Cerys agent ready on {socket.gethostname()}",
                "data": {"hostname": socket.gethostname(), "desktop_env": sess,
                         "wtype": bool(shutil.which("wtype")),
                         "ydotool": bool(shutil.which("ydotool")),
                         "hyprctl": bool(shutil.which("hyprctl"))}}
    if action == "classify":
        kind, reason = hands.classify(str(args.get("command", "")), str(args.get("cwd", "") or ""))
        return {"result": f"{kind}: {reason}", "data": {"kind": kind, "reason": reason}}
    if action == "list_dir":
        return {"result": hands.list_dir(str(args.get("path", "")))}
    if action == "read_host_file":
        return {"result": hands.read_text(str(args.get("path", "")),
                                          _int(args.get("start_line", 1), 1) or 1,
                                          _int(args.get("max_lines", 200), 200) or 200)}
    if action == "search_files":
        return {"result": hands.search(str(args.get("path", "")), str(args.get("pattern", "")),
                                       str(args.get("file_glob", "") or ""),
                                       _truthy(args.get("regex", False)),
                                       _int(args.get("max_results", 50), 50) or 50)}
    if action == "run_command":
        return {"result": hands.run_command(str(args.get("command", "")), str(args.get("cwd", "") or ""),
                                            confirmed=bool(args.get("confirmed", False)))}
    if action == "open_app":
        return {"result": hands.open_app(str(args.get("app", "")), bool(args.get("new_window", False)),
                                         str(args.get("workspace", "") or ""))}
    if action == "open_url":
        return {"result": hands.open_url(str(args.get("url", "")), str(args.get("workspace", "") or ""))}
    if action == "list_windows":
        return {"result": hands.list_windows()}
    if action == "list_workspaces":
        return {"result": hands.list_workspaces()}
    if action == "switch_workspace":
        return {"result": hands.switch_workspace(str(args.get("workspace", "") or ""))}
    if action == "focus_window":
        return {"result": hands.focus_window(str(args.get("window", "")))}
    if action == "close_window":
        return {"result": hands.close_window(str(args.get("window", "")))}
    if action == "type_text":
        return {"result": hands.type_text(str(args.get("text", "")), str(args.get("window", "") or ""))}
    if action == "press_keys":
        return {"result": hands.press_keys(str(args.get("keys", "")), str(args.get("window", "") or ""))}
    if action == "move_cursor":
        return {"result": hands.move_cursor(args.get("x"), args.get("y"), str(args.get("screen", "") or ""),
                                            args.get("region"))}
    if action == "click":
        return {"result": hands.click(str(args.get("button", "left") or "left"), args.get("x"), args.get("y"),
                                      _int(args.get("count", 1), 1) or 1, str(args.get("screen", "") or ""),
                                      args.get("region"))}
    if action == "clipboard_get":
        return {"result": hands.clipboard_get()}
    if action == "clipboard_set":
        return {"result": hands.clipboard_set(str(args.get("text", "")))}
    if action == "screenshot":
        return _screenshot_with_image(args)
    raise hands.HandsError(f"unknown action {action!r}")


def main() -> int:
    raw = sys.stdin.read()
    t0 = time.monotonic()
    try:
        req = json.loads(raw or "{}")
        if not isinstance(req, dict):
            raise ValueError("request must be a JSON object")
        action = str(req.get("action") or "")
        args = req.get("args") if isinstance(req.get("args"), dict) else {}
        if action in {"open_app", "open_url", "list_windows", "list_workspaces", "switch_workspace",
                      "focus_window", "close_window", "type_text", "press_keys", "move_cursor", "click",
                      "clipboard_get", "clipboard_set", "screenshot"}:
            ensure_desktop_env()
        out = dispatch(action, args)
        resp = {"ok": True, **out}
    except hands.HandsError as e:
        resp = {"ok": False, "error": str(e)}
    except Exception as e:  # noqa: BLE001 - never send a traceback to the brain
        resp = {"ok": False, "error": f"agent error ({type(e).__name__}): {str(e)[:200]}"}
    resp["ms"] = int((time.monotonic() - t0) * 1000)
    sys.stdout.write(MARKER + json.dumps(resp, ensure_ascii=False) + "\n")
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
