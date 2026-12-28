#!/usr/bin/env python3
"""Cerys's Waybar module: always-visible status on the desktop.

Output (default / `json`): Waybar custom-module JSON with text, tooltip and CSS classes.
Actions: `open` (toggle/focus Cerys Desktop), `repl` (open Cerys REPL in a terminal),
`pending` (confirm/cancel confirmation cards), `menu` (small wofi/rofi menu), `status` (notification).

Privacy: talks only to the local brain (127.0.0.1:8190); reads the token from config/secrets.toml in
memory; never prints it, never shows conversation text or tool output. No telemetry, no storage.
Works the same on a laptop once it has the repo/secrets and waybar installed.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
SECRETS = HERE.parent / "config" / "secrets.toml"
DEFAULT_URL = "http://127.0.0.1:8190"
ICON = "󰚩"
NO_PROXY = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def brain_url() -> str:
    return (os.environ.get("CERYS_BRAIN_URL") or DEFAULT_URL).rstrip("/")


def secrets() -> tuple[str, str]:
    try:
        import tomllib
        data = tomllib.loads(SECRETS.read_text(encoding="utf-8"))
        logins = data.get("allowed_logins") or []
        return str(data.get("token") or ""), (str(logins[0]) if logins else "")
    except Exception:  # noqa: BLE001
        return "", ""


def api(method: str, path: str, body: dict | None = None, timeout: float = 1.5):
    token, login = secrets()
    if not token or not login:
        raise RuntimeError("brain token isn't set up")
    headers = {"Authorization": f"Bearer {token}", "Tailscale-User-Login": login,
               "X-Cerys-Client": "desk", "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(brain_url() + path, data=data, headers=headers, method=method)
    with NO_PROXY.open(req, timeout=timeout) as r:
        raw = r.read()
        return json.loads(raw) if raw else {}


def _hypr_clients() -> list[dict]:
    try:
        out = subprocess.run(["hyprctl", "clients", "-j"], capture_output=True, text=True, timeout=1.5)
        if out.returncode != 0:
            return []
        data = json.loads(out.stdout or "[]")
        return [c for c in data if isinstance(c, dict)]
    except Exception:  # noqa: BLE001
        return []


def _wake_active() -> bool:
    try:
        out = subprocess.run(["systemctl", "--user", "is-active", "cerys-wake.service"],
                             capture_output=True, text=True, timeout=1)
        return out.stdout.strip() == "active"
    except Exception:  # noqa: BLE001
        return False


def _voice_live() -> bool:
    rt = os.environ.get("XDG_RUNTIME_DIR")
    if not rt:
        return False
    claim = Path(rt) / "cerys" / "mic.claim"
    try:
        pid = int(claim.read_text().strip().split()[0])
        os.kill(pid, 0)
        return True
    except Exception:  # noqa: BLE001
        return False


def collect() -> dict:
    """Query the local brain for status counts only; never conversation text."""
    state = {"up": False, "engine": "off", "model": "", "pending": 0, "jobs": 0,
             "wake": _wake_active(), "voice": _voice_live(), "error": ""}
    try:
        api("GET", "/api/health", timeout=1.0)
        state["up"] = True
    except Exception as e:  # noqa: BLE001
        state["error"] = str(e)
    if state["up"]:
        try:
            model = api("GET", "/api/model", timeout=1.5)
            state["model"] = str(model.get("name") or "")
            state["engine"] = "awake" if model.get("loaded") else "asleep"
        except Exception:  # noqa: BLE001
            state["engine"] = "off"
        try:
            items = api("GET", "/api/pending").get("items") or []
            state["pending"] = sum(1 for x in items if x.get("status", "pending") == "pending")
        except Exception:  # noqa: BLE001
            pass
    try:
        items = api("GET", "/api/jobs").get("items") or []
        active = {"queued", "starting", "running"}
        state["jobs"] = sum(1 for x in items if str(x.get("status", "")).lower() in active)
    except Exception:  # noqa: BLE001
        pass
    return state


def render(state: dict) -> dict:
    if not state.get("up"):
        text = f"{ICON} Cerys off"
        classes = ["off"]
        lines = ["Cerys — brain unreachable", state.get("error") or ""]
    else:
        awake = state.get("engine") == "awake"
        text = f"{ICON} Cerys"
        classes = ["awake" if awake else "asleep"]
        if state.get("pending"):
            text += f" ?{state['pending']}"
            classes.append("pending")
        if state.get("jobs"):
            text += f" ⚙{state['jobs']}"
            classes.append("busy")
        if state.get("voice"):
            text += " ●"
            classes.append("voice")
        engine = "awake (loaded)" if awake else "asleep (loads on use)"
        lines = [
            f"Cerys — {engine}",
            f"Model: {(state.get('model') or 'unknown')[:48]}",
            f"Wake word: {'listening' if state.get('wake') else 'inactive'}",
            f"Voice mode: {'mic live' if state.get('voice') else 'idle'}",
            f"Pending confirmations: {state.get('pending', 0)}",
            f"Running jobs: {state.get('jobs', 0)}",
            "",
            "Left click: open Cerys Cockpit",
            "Middle click: open Cerys REPL",
            "Right click: menu",
        ]
    return {"text": text, "tooltip": "\n".join(x for x in lines if x != ""), "class": classes}


def _notify(text: str) -> None:
    try:
        subprocess.run(["notify-send", "-a", "Cerys", "Cerys", text], timeout=3)
    except Exception:  # noqa: BLE001
        pass


def _launch(argv: list[str]) -> None:
    try:
        subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except Exception as e:  # noqa: BLE001
        _notify(f"Couldn't launch: {type(e).__name__}")


def action_open() -> None:
    """Focus an existing Cerys Desktop/Cockpit window if there is one, else launch Cerys Desktop."""
    for c in _hypr_clients():
        hay = (str(c.get("class", "")) + " " + str(c.get("title", ""))).lower()
        if "cerys-desktop" in hay or "cockpit" in hay:
            addr = str(c.get("address", ""))
            if not re.fullmatch(r"0x[0-9a-fA-F]+", addr):
                continue
            try:
                # Hyprland 0.57+: hyprctl dispatch takes a Lua dispatcher expression.
                subprocess.run(["hyprctl", "dispatch", f'hl.dsp.focus({{ window = "address:{addr}" }})'],
                               capture_output=True, timeout=2)
                return
            except Exception:  # noqa: BLE001
                pass
    exe = shutil.which("cerys-desktop") or str(Path.home() / ".local/bin/cerys-desktop")
    _launch([exe])


def action_repl() -> None:
    exe = shutil.which("cerys") or str(HERE / "cerys")
    kitty = shutil.which("kitty")
    if kitty:
        _launch([kitty, "--title", "Cerys REPL", exe, "--cli"])
        return
    alacritty = shutil.which("alacritty")
    if alacritty:
        _launch([alacritty, "-e", exe, "--cli"])
        return
    _notify("No terminal found (kitty or alacritty)")


def _menu(lines: list[str], prompt: str) -> str:
    for tool, args in (("wofi", ["--dmenu", "--prompt", prompt, "--cache-file", "/dev/null"]),
                       ("rofi", ["-dmenu", "-p", prompt])):
        exe = shutil.which(tool)
        if exe:
            try:
                r = subprocess.run([exe, *args], input="\n".join(lines), capture_output=True,
                                   text=True, timeout=120)
                return (r.stdout or "").strip()
            except Exception:  # noqa: BLE001
                return ""
    return ""


def action_pending() -> None:
    try:
        items = [x for x in (api("GET", "/api/pending").get("items") or [])
                 if x.get("status", "pending") == "pending"]
    except Exception as e:  # noqa: BLE001
        _notify(f"Can't reach Cerys's brain: {type(e).__name__}")
        return
    if not items:
        _notify("No pending confirmations.")
        return
    entries: list[tuple[str, int, str]] = []
    lines: list[str] = []
    for x in items[:20]:
        label = f"#{x.get('id')} {x.get('tool', 'action')} — {str(x.get('summary') or '')[:80]}"
        c_line = "Confirm  " + label
        x_line = "Cancel   " + label
        lines += [c_line, x_line]
        entries.append((c_line, int(x.get("id")), "confirm"))
        entries.append((x_line, int(x.get("id")), "cancel"))
    pick = _menu(lines, "Cerys")
    for line, pid, verb in entries:
        if line == pick:
            try:
                if verb == "confirm":
                    r = api("POST", f"/api/pending/{pid}/confirm", {}, timeout=180)
                    _notify("Confirmed" if r.get("ok") else "Confirmation failed")
                else:
                    api("POST", f"/api/pending/{pid}/cancel", {}, timeout=10)
                    _notify("Cancelled")
            except Exception as e:  # noqa: BLE001
                _notify(f"Request failed: {type(e).__name__}")
            return


def action_menu() -> None:
    choices = ["Open Cerys Cockpit", "Open Cerys REPL", "Pending confirmations…", "Cerys status"]
    pick = _menu(choices, "Cerys")
    if pick == choices[0]:
        action_open()
    elif pick == choices[1]:
        action_repl()
    elif pick == choices[2]:
        action_pending()
    elif pick == choices[3]:
        state = collect()
        p = render(state)
        _notify(p["tooltip"])


def main(argv: list[str]) -> int:
    cmd = argv[1] if len(argv) > 1 else "json"
    if cmd in ("json", "--json", "status-json"):
        print(json.dumps(render(collect()), ensure_ascii=False))
        return 0
    if cmd in ("open", "toggle"):
        action_open()
    elif cmd == "repl":
        action_repl()
    elif cmd == "pending":
        action_pending()
    elif cmd == "menu":
        action_menu()
    elif cmd == "status":
        p = render(collect())
        _notify(p["tooltip"])
    else:
        print(json.dumps(render(collect()), ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
