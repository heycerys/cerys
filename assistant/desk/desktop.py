"""Opt-in desktop control for the desk: apps, windows, typing, mouse, clipboard, screenshots.

Adapted from the brain's server/hands.py GUI subset, without importing the server (different config,
permissions, logging and storage). Nothing here runs or is imported until the owner opts in
(`desktop_tools: true` in config.json or CERYS_DESKTOP_TOOLS=1) and calls a desktop tool.

Safety model:
  * config policy: optional allow/deny lists for apps and URL hosts (deny wins; empty allow = all),
  * the desk Safety layer confirms every desktop action in ask mode, blocks mutating ones in plan
    mode, and trust mode (default) allows normal actions; plan mode keeps list_windows/screenshot,
  * every action is appended to an owner-only audit log (time, tool, target summary, outcome, ms;
    never typed text, clipboard contents or file bytes), capped and pruned,
  * screenshots are saved owner-only under the desk cache (0600 in 0700, last 20 kept) and a
    metadata-free JPEG (Pillow, lazy) is attached to the tool result for her vision; no base64 in
    text/events,
  * browser automation is deliberately not built in: configure Playwright / Chrome DevTools through
    the existing MCP facade (desk/mcp.py, mcp.toml) instead.

Wayland/Hyprland only (yours and the laptop's desktop); clear errors elsewhere.
"""

from __future__ import annotations

import fnmatch
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import safety

eyes = safety._rule("screen")    # waiting until the screen shows what she did: the brain uses the same file
SYSTEMD_RUN = shutil.which("systemd-run")       # tests set this to None

HOME = Path.home()
DISCOVER_DESKTOP = True            # tests set this to False (they fake the desktop)
_SESSION_KEYS = ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE", "DISPLAY", "XAUTHORITY",
                 "XDG_SESSION_TYPE", "XDG_CURRENT_DESKTOP")
_SESSION_RETRY_S = 3.0
_session: dict[str, str] = {}
_session_tried = 0.0
_session_lock = threading.Lock()

GUI_WAIT_S = 12.0
HANDOFF_GRACE_S = 1.5
CLOSE_WAIT_S = 3.0
CRASH_WAIT_S = 4.0         # a window that went away: how long its program may take to end, or to show another one
AGAIN_S = 90               # the same page asked for again within this time: its window comes to the front instead
COCKPIT_CLASSES = {"cerys-cockpit"}
MAX_SHOTS = 20
MAX_AUDIT_LINES = 2000

POLICY_DEFAULTS = {
    "allow_apps": [],        # fnmatch patterns; empty = any app except deny_apps
    "deny_apps": [],         # fnmatch patterns (deny wins)
    "allow_origins": [],     # host patterns for open_url; empty = any except deny_origins
    "deny_origins": [],
    "audit_max_lines": MAX_AUDIT_LINES,
    "keep_screenshots": MAX_SHOTS,
}


class DesktopError(ValueError):
    """A refusal or failure whose message is safe to show to the model and the owner."""


# ---------------------------------------------------------------------------
# Config policy + owner-only storage
# ---------------------------------------------------------------------------

def _config_dir() -> Path:
    base = os.environ.get("CERYS_DESK_CONFIG_DIR")
    return Path(base).expanduser() if base else HOME / ".config" / "cerys" / "desk"


def cache_root() -> Path:
    override = os.environ.get("CERYS_CACHE_DIR")
    return Path(override).expanduser() if override else HOME / ".cache" / "cerys"


_policy_cache: dict = {"sig": None, "policy": None}


def policy() -> dict:
    """Desktop policy from config.json, cached by mtime. Never raises on bad config."""
    path = _config_dir() / "config.json"
    try:
        st = path.stat()
        sig = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return dict(POLICY_DEFAULTS)
    if _policy_cache["sig"] == sig and _policy_cache["policy"] is not None:
        return dict(_policy_cache["policy"])
    data = {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and isinstance(loaded.get("desktop"), dict):
            data = loaded["desktop"]
    except (OSError, ValueError):
        data = {}
    out = dict(POLICY_DEFAULTS)
    for key in ("allow_apps", "deny_apps", "allow_origins", "deny_origins"):
        val = data.get(key)
        if isinstance(val, (list, tuple)):
            out[key] = [str(x).strip().lower() for x in val if str(x).strip()]
    for key in ("audit_max_lines", "keep_screenshots"):
        try:
            n = int(data.get(key, out[key]))
            out[key] = max(10, min(10000, n))
        except (TypeError, ValueError):
            pass
    _policy_cache.update(sig=sig, policy=out)
    return dict(out)


def _matches(patterns: list[str], *values: str) -> bool:
    for pat in patterns:
        for value in values:
            if value and fnmatch.fnmatchcase(value.lower(), pat):
                return True
    return False


def _app_allowed(target: str) -> None:
    pol = policy()
    words = [str(target or "").strip().lower()]
    try:
        parts = shlex.split(str(target or ""))
        if parts:
            words.append(os.path.basename(parts[0]).lower())
    except ValueError:
        pass
    if _matches(pol["deny_apps"], *words):
        raise DesktopError(f"app is on the desktop deny list: {target}")
    if pol["allow_apps"] and not _matches(pol["allow_apps"], *words):
        raise DesktopError(f"app is not on the desktop allow list: {target}")


def _url_allowed(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:
        raise DesktopError("not a valid URL")
    if parts.scheme.lower() not in ("http", "https"):
        raise DesktopError("only http(s) URLs can be opened here")
    if not parts.hostname:
        raise DesktopError("the URL has no host")
    if parts.username or parts.password:
        raise DesktopError("URLs with credentials are not opened")
    host = parts.hostname.lower()
    pol = policy()
    if _matches(pol["deny_origins"], host):
        raise DesktopError(f"host is on the desktop deny list: {host}")
    if pol["allow_origins"] and not _matches(pol["allow_origins"], host):
        raise DesktopError(f"host is not on the desktop allow list: {host}")
    return host


def _owner_dir(path: Path) -> Path:
    if path.is_symlink():
        raise DesktopError(f"refusing symlinked storage directory: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def audit_dir() -> Path:
    return _owner_dir(cache_root() / "desktop")


def audit_path() -> Path:
    return audit_dir() / "audit.jsonl"


def shots_dir() -> Path:
    return _owner_dir(cache_root() / "desktop" / "shots")


_audit_lock = threading.Lock()


def _redact(text: str) -> str:
    try:
        import safety
        return safety.redact(str(text))
    except Exception:
        return str(text)


def audit(tool: str, target: str, outcome: str, ms: int = 0) -> None:
    """One owner-only line per action: when, tool, sanitized target, outcome, ms. Never contents."""
    rec = {"t": round(time.time(), 3), "tool": tool, "target": _redact(str(target))[:200],
           "outcome": str(outcome)[:160], "ms": int(ms)}
    line = json.dumps(rec) + "\n"
    path = audit_path()
    with _audit_lock:
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "a", encoding="utf-8") as fh:
                fh.write(line)
            os.chmod(path, 0o600)
            max_lines = int(policy().get("audit_max_lines") or MAX_AUDIT_LINES)
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
            if len(lines) > max_lines * 2:
                keep = lines[-max_lines:]
                tmp = path.with_name(path.name + ".tmp")
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write("\n".join(keep) + "\n")
                os.replace(tmp, path)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Session discovery + subprocess helpers
# ---------------------------------------------------------------------------

def _runtime_dir() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")


def _hypr_socket_ok(sig: str) -> bool:
    if not sig or "/" in sig or ".." in sig:
        return False
    try:
        return (_runtime_dir() / "hypr" / sig / ".socket.sock").exists()
    except OSError:
        return False


def _session_live(env: dict[str, str]) -> bool:
    wl = env.get("WAYLAND_DISPLAY", "")
    if not wl or not _hypr_socket_ok(env.get("HYPRLAND_INSTANCE_SIGNATURE", "")):
        return False
    try:
        return (Path(wl) if wl.startswith("/") else _runtime_dir() / wl).exists()
    except OSError:
        return False


def _discover_session(run=subprocess.run) -> dict[str, str]:
    base = {"PATH": "/usr/local/bin:/usr/bin:/bin", "XDG_RUNTIME_DIR": str(_runtime_dir()),
            "LANG": "C.UTF-8"}
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        base["DBUS_SESSION_BUS_ADDRESS"] = os.environ["DBUS_SESSION_BUS_ADDRESS"]
    found: dict[str, str] = {}
    try:
        r = run(["systemctl", "--user", "show-environment"], env=base,
                capture_output=True, text=True, timeout=3)
        for line in (r.stdout or "").splitlines():
            k, sep, v = line.partition("=")
            if sep and k in _SESSION_KEYS and v:
                found[k] = v
    except (OSError, subprocess.SubprocessError):
        pass
    if _session_live(found):
        return {"XDG_SESSION_TYPE": "wayland", **found}
    hyprctl = shutil.which("hyprctl", path=base["PATH"]) or "hyprctl"
    try:
        r = run([hyprctl, "instances", "-j"], env=base, capture_output=True, text=True, timeout=3)
        insts = json.loads(r.stdout or "[]") if r.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    for inst in sorted((i for i in insts if isinstance(i, dict)),
                       key=lambda i: i.get("time") or 0, reverse=True):
        cand = {"HYPRLAND_INSTANCE_SIGNATURE": str(inst.get("instance") or ""),
                "WAYLAND_DISPLAY": str(inst.get("wl_socket") or "")}
        if _session_live(cand):
            same = found.get("HYPRLAND_INSTANCE_SIGNATURE") == cand["HYPRLAND_INSTANCE_SIGNATURE"]
            return {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "Hyprland",
                    **({k: found[k] for k in ("DISPLAY", "XAUTHORITY") if found.get(k)} if same else {}),
                    **cand}
    return {}


def desktop_env() -> dict[str, str]:
    """The live desktop session's display variables; own env when live, else looked up."""
    global _session_tried
    own = {k: os.environ[k] for k in _SESSION_KEYS if os.environ.get(k)}
    if not DISCOVER_DESKTOP or _session_live(own):
        return own
    fallback = {k: v for k, v in own.items()
                if k != "HYPRLAND_INSTANCE_SIGNATURE" or _hypr_socket_ok(v)}
    with _session_lock:
        if _session_live(_session):
            return dict(_session)
        if time.monotonic() - _session_tried < _SESSION_RETRY_S:
            return fallback
        _session.clear()
        _session.update(_discover_session())
        _session_tried = 0.0 if _session else time.monotonic()
        return dict(_session) or fallback


def _hypr_sig() -> str:
    return desktop_env().get("HYPRLAND_INSTANCE_SIGNATURE", "")


def _env() -> dict[str, str]:
    env = {"PATH": f"{HOME}/.local/bin:{HOME}/.config/waybar/scripts:/usr/local/bin:/usr/bin:/bin",
           "HOME": str(HOME), "LANG": "C.UTF-8", "LC_ALL": "C.UTF-8", "TERM": "dumb",
           "NO_COLOR": "1", "PAGER": "cat", "GIT_PAGER": "cat", "SYSTEMD_PAGER": "",
           "SYSTEMD_COLORS": "0"}
    for k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "USER", "LOGNAME", "WAYLAND_SOCKET",
              "SWAYSOCK", "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    session = desktop_env()
    env.update(session)
    if session and not env.get("XDG_RUNTIME_DIR"):
        env["XDG_RUNTIME_DIR"] = str(_runtime_dir())
    if session and not env.get("DBUS_SESSION_BUS_ADDRESS") and (
            Path(env["XDG_RUNTIME_DIR"]) / "bus").exists():
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={env['XDG_RUNTIME_DIR']}/bus"
    return env


def _binary(name: str, hint: str = "") -> str:
    path = shutil.which(name, path=_env()["PATH"])
    if not path:
        raise DesktopError(f"'{name}' isn't installed here" + (f" ({hint})" if hint else ""))
    return path


def _run_gui(argv: list[str], timeout: float = 15,
             input_text: str | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, cwd=HOME, env=_env(), input=input_text, capture_output=True,
                              text=True, timeout=timeout)
    except FileNotFoundError:
        raise DesktopError(f"'{argv[0]}' isn't installed here")
    except subprocess.TimeoutExpired:
        raise DesktopError(f"{argv[0]} didn't finish in {timeout:.0f} s")


def _is_url(target: str) -> bool:
    return bool(re.match(r"(?i)^https?://", str(target or "").strip()))


def _own_scope(argv: list[str], env: dict[str, str]) -> list[str]:
    """In a systemd scope of its own (the same process, only its place is another). As a part of the Repl's or the wake listener's service every window she
    had opened was closed when the brain was restarted."""
    if not SYSTEMD_RUN or not shutil.which(argv[0], path=env["PATH"]) or not (Path(env.get("XDG_RUNTIME_DIR", "/nowhere")) / "systemd/private").exists():
        return argv
    return [SYSTEMD_RUN, "--user", "--scope", "--quiet", "--collect", "--slice=app.slice", "--", *argv]


def _spawn_detached(argv: list[str], soft: bool = False) -> subprocess.Popen | None:
    """Start a program in their desktop session. Popen with the session env works on any desktop/Hyprland
    version (Hyprland 0.57 replaced `hyprctl dispatch exec` with Lua dispatchers). soft: it draws with the processor."""
    env = _env() | (eyes.without_card() if soft else {})
    try:
        return subprocess.Popen(_own_scope(argv, env), cwd=HOME, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except FileNotFoundError:
        raise DesktopError(f"'{argv[0]}' isn't installed here")


# ---------------------------------------------------------------------------
# Windows (Hyprland)
# ---------------------------------------------------------------------------

_OPENED: list[dict] = []
_opened_lock = threading.Lock()
_FRONT_WORDS = {"active", "focused", "current", "front", "this window", "the active window",
                "the focused window", "the current window"}
_LAST_WORDS = {"last", "latest", "newest", "recent", "it", "that", "that one", "the window",
               "that window", "yours", "the last one", "the one you opened", "last opened"}
_BROWSERS = ("firefox", "librewolf", "zen", "floorp", "chromium", "google-chrome", "brave-browser",
             "vivaldi-stable", "microsoft-edge")
_TERMINAL_CLASSES = ("kitty", "alacritty", "foot", "org.wezfurlong.wezterm",
                     "com.mitchellh.ghostty", "konsole", "xterm", "org.gnome.terminal",
                     "gnome-terminal-server")
_CODE = ("code", "code-oss", "vscodium", "code-url-handler")
_FILE_MANAGERS = ("org.gnome.nautilus", "thunar", "nemo", "org.kde.dolphin", "pcmanfm")
_CLASS_ALIASES = {
    "browser": _BROWSERS, "web browser": _BROWSERS, "terminal": _TERMINAL_CLASSES,
    "vs code": _CODE, "vscode": _CODE, "visual studio code": _CODE,
    "file manager": _FILE_MANAGERS, "files": _FILE_MANAGERS,
    "cerys-desktop": tuple(COCKPIT_CLASSES), "cerys desktop": tuple(COCKPIT_CLASSES), "cockpit": tuple(COCKPIT_CLASSES),
    "cerys-desktop cockpit": tuple(COCKPIT_CLASSES), "chrome": ("google-chrome", "chromium"),
}
_PRETTY = {"firefox": "Firefox", "cerys-cockpit": "Cerys Desktop", "kitty": "kitty (terminal)",
           "code": "VS Code", "org.gnome.nautilus": "Files", "google-chrome": "Chrome",
           "chromium": "Chromium", "spotify": "Spotify", "discord": "Discord",
           "obsidian": "Obsidian", "thunar": "Thunar", "librewolf": "LibreWolf",
           "brave-browser": "Brave", "alacritty": "Alacritty (terminal)", "foot": "foot (terminal)"}


def _hyprland_ok() -> bool:
    if not _hypr_sig():
        return False
    try:
        _binary("hyprctl")
        return True
    except DesktopError:
        return False


def _hypr_clients() -> list[dict]:
    hyprctl = _binary("hyprctl", "needs Hyprland")
    if not _hypr_sig():
        raise DesktopError("Hyprland isn't running (not logged in to the desktop right now)")
    r = _run_gui([hyprctl, "clients", "-j"], timeout=5)
    if r.returncode != 0:
        raise DesktopError((r.stderr or r.stdout or "hyprctl clients failed").strip()[:300])
    try:
        clients = json.loads(r.stdout or "[]")
    except ValueError:
        raise DesktopError("couldn't read the window list from Hyprland")
    return [c for c in clients if isinstance(c, dict) and c.get("mapped", True) is not False]


def _is_focused(c: dict) -> bool:
    return bool(c.get("focused")) or c.get("focusHistoryID") == 0


def _cls(c: dict) -> str:
    return str(c.get("class") or c.get("initialClass") or "").lower()


def _is_cockpit(c: dict) -> bool:
    return _cls(c) in COCKPIT_CLASSES


def _app_name(c: dict) -> str:
    cls = _cls(c)
    if cls in _PRETTY:
        return _PRETTY[cls]
    addr = str(c.get("address") or "")
    with _opened_lock:
        mine = next((o["app"] for o in _OPENED if o["address"] == addr), "")
    return mine or str(c.get("class") or c.get("initialClass") or "") or "a window"


def _label(c: dict) -> str:
    title = " ".join(str(c.get("title") or "").split())
    if len(title) > 70:
        title = title[:69] + "…"
    return f'{_app_name(c)} ("{title}")' if title else _app_name(c)


def _ws_label_of(ws) -> str:
    if not isinstance(ws, dict):
        return ""
    for key in ("name", "id"):
        value = ws.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def _ws(c: dict) -> str:
    return _ws_label_of(c.get("workspace")) or "?"


def _ws_sort_key(name: str):
    try:
        return (0, int(name))
    except (TypeError, ValueError):
        return (1, str(name))


def _hypr_workspaces() -> list[dict]:
    hyprctl = shutil.which("hyprctl", path=_env()["PATH"])
    if not hyprctl or not _hypr_sig():
        return []
    try:
        r = _run_gui([hyprctl, "workspaces", "-j"], timeout=5)
        if r.returncode != 0:
            return []
        data = json.loads(r.stdout or "[]")
        return [w for w in data if isinstance(w, dict)] if isinstance(data, list) else []
    except Exception:  # noqa: BLE001
        return []


def _monitor_info_name(m: dict) -> str:
    return str(m.get("name") or "")


def _desktop_layout(clients: list[dict] | None = None, mons: list[dict] | None = None,
                    ws_rows: list[dict] | None = None) -> dict | None:
    mons = [m for m in (_monitors() if mons is None else mons)
            if isinstance(m, dict) and not m.get("disabled")]
    if not mons:
        return None
    clients = _hypr_clients() if clients is None else clients
    ws_rows = _hypr_workspaces() if ws_rows is None else ws_rows
    mon_by_id = {str(m.get("id")): _monitor_info_name(m) for m in mons}
    active_by_mon: dict[str, str] = {}
    focused_name = ""
    monitor_info = []
    for m in mons:
        name = _monitor_info_name(m)
        aw = _ws_label_of(m.get("activeWorkspace"))
        active_by_mon[name] = aw
        if m.get("focused") and not focused_name:
            focused_name = name
        try:
            x, y, w, h = _mon_rect(m)
        except Exception:  # noqa: BLE001
            x = y = w = h = 0
        monitor_info.append({"id": m.get("id"), "name": name, "focused": bool(m.get("focused")),
                             "x": x, "y": y, "width": w, "height": h, "active_workspace": aw})
    if not focused_name:
        focused_name = monitor_info[0]["name"]
        monitor_info[0]["focused"] = True
    ws: dict[str, dict] = {}
    for row in ws_rows:
        wname = _ws_label_of(row)
        if not wname:
            continue
        try:
            rw = int(row.get("windows") or 0)
        except (TypeError, ValueError):
            rw = 0
        ws[wname] = {"name": wname, "monitor": str(row.get("monitor") or ""), "windows": rw,
                     "apps": [], "clients": [], "active": False}
    for mname, wname in active_by_mon.items():
        if not wname:
            continue
        info = ws.setdefault(wname, {"name": wname, "monitor": mname, "windows": 0,
                                      "apps": [], "clients": [], "active": False})
        info["active"] = True
        info["monitor"] = info["monitor"] or mname
    for c in clients:
        wname = _ws(c)
        if wname == "?":
            continue
        info = ws.setdefault(wname, {"name": wname, "monitor": "", "windows": 0,
                                      "apps": [], "clients": [], "active": False})
        info["clients"].append(c)
        app = _app_name(c)
        if app and app not in info["apps"]:
            info["apps"].append(app)
        mid = c.get("monitor")
        mname = mon_by_id.get(str(mid), "") if mid is not None else ""
        if mname and not info["monitor"]:
            info["monitor"] = mname
        if wname in active_by_mon.values():
            info["active"] = True
    for wname, info in ws.items():
        info["windows"] = max(info["windows"], len(info["clients"]))
        if info["active"]:
            for mname, awname in active_by_mon.items():
                if awname == wname:
                    info["monitor"] = mname
                    break
    for mi in monitor_info:
        mname = mi["name"]
        aw_info = ws.get(mi["active_workspace"], {})
        total = sum(1 for c in clients if mon_by_id.get(str(c.get("monitor"))) == mname)
        if total == 0:
            total = sum(len(info["clients"]) for info in ws.values() if info.get("monitor") == mname)
        mi["active_windows"] = len(aw_info.get("clients") or [])
        mi["active_apps"] = list(aw_info.get("apps") or [])
        mi["windows"] = total
    return {"monitors": monitor_info, "focused_monitor": focused_name,
            "focused_workspace": active_by_mon.get(focused_name, ""),
            "workspaces": ws, "clients": clients}


def _recency(c: dict) -> int:
    v = c.get("focusHistoryID")
    return v if isinstance(v, int) else 999


def _by_recent(clients: list[dict]) -> list[dict]:
    return sorted(clients, key=_recency)


def _open_summary(clients: list[dict]) -> str:
    if not clients:
        return "No windows are open."
    counts: dict[str, int] = {}
    order: list[str] = []
    for c in _by_recent(clients):
        name = _app_name(c)
        if name not in counts:
            order.append(name)
        counts[name] = counts.get(name, 0) + 1
    parts = [f"{n} ×{counts[n]}" if counts[n] > 1 else n for n in order[:10]]
    return "Open windows: " + ", ".join(parts) + "."


def _remember_opened(c: dict, app: str = "", url: str = "") -> None:
    addr = str(c.get("address") or "")
    if not addr:
        return
    app = app or _app_name(c)
    with _opened_lock:
        _OPENED[:] = [o for o in _OPENED if o["address"] != addr][-19:]
        _OPENED.append({"address": addr, "app": app, "t": time.time(), "url": url, "title": c.get("title")})


def _open_already(url: str) -> tuple[dict, bool] | None:
    """The window in which she opened this page a moment ago, and whether it still has the same title. Without this a model that
    isn't sure whether it worked opens the page again, and again."""
    with _opened_lock:
        o = next((o for o in reversed(_OPENED) if o.get("url") == url and time.time() - o["t"] < AGAIN_S), None)
    c = _client(o["address"]) if o else None
    return (c, c.get("title") == o["title"]) if c is not None else None


def _forget_opened(address: str) -> None:
    with _opened_lock:
        _OPENED[:] = [o for o in _OPENED if o["address"] != address]


def _norm_query(q: str) -> str:
    return " ".join(str(q or "").lower().split()).strip(" .!?'\"")


def _find_windows(query: str, clients: list[dict] | None = None,
                  strict_last: bool = False) -> list[dict]:
    raw = _norm_query(query)
    if not raw:
        raise DesktopError("say which window (an app name like firefox, part of its title, "
                           "'active' or 'last')")
    clients = _hypr_clients() if clients is None else clients
    if raw in _FRONT_WORDS:
        front = [c for c in clients if _is_focused(c)]
        if front:
            return front
        raise DesktopError("no window is in front right now. " + _open_summary(clients))
    if raw in _LAST_WORDS:
        live = {str(c.get("address")): c for c in clients}
        with _opened_lock:
            mine = [live[o["address"]] for o in reversed(_OPENED) if o["address"] in live]
        if mine:
            return mine
        others = [c for c in _by_recent(clients) if not _is_cockpit(c)]
        if strict_last and others:
            raise DesktopError("I haven't opened a window that is still open, so name the app. "
                               + _open_summary(clients))
        if others:
            return others
        raise DesktopError("there's no window I opened that is still open. "
                           + _open_summary(clients))
    q = raw[4:] if raw.startswith("the ") else raw
    stripped = re.sub(r"\b(window|windows|app|application|program)\b", " ", q)
    stripped = " ".join(stripped.split()) or q
    tiers: list[list[dict]] = [[], [], [], [], []]
    alias = set(_CLASS_ALIASES.get(q, ()) or ()) | set(_CLASS_ALIASES.get(stripped, ()) or ())
    words = [w for w in re.findall(r"[\w.\-]+", stripped)
             if w not in {"the", "a", "my", "his", "in", "on"}]
    for c in clients:
        addr = str(c.get("address") or "").lower()
        cls = _cls(c)
        init = str(c.get("initialClass") or "").lower()
        title = str(c.get("title") or "").lower()
        pretty = _app_name(c).lower()
        if (q == addr or (q.startswith("0x") and q.lstrip("0x") == addr.lstrip("0x"))
                or (q.isdigit() and q == str(c.get("pid")))):
            tiers[0].append(c)
        elif stripped in (cls, init) or stripped == pretty or cls in alias or init in alias:
            tiers[1].append(c)
        elif len(stripped) >= 3 and (stripped in cls or (len(cls) >= 3 and cls in stripped)):
            tiers[2].append(c)
        elif stripped in title:
            tiers[3].append(c)
        elif words and all(w in f"{cls} {title} {pretty}" for w in words):
            tiers[4].append(c)
    for tier in tiers:
        if tier:
            return _by_recent(tier)
    raise DesktopError(f"no window matches {query!r}. " + _open_summary(clients))


def _layout_monitor_for_client(layout: dict | None, c: dict) -> str:
    if not layout:
        return ""
    mid = c.get("monitor")
    if mid is not None:
        for m in layout["monitors"]:
            if str(m.get("id")) == str(mid) and m.get("name"):
                return str(m["name"])
    info = layout["workspaces"].get(_ws(c))
    return str((info or {}).get("monitor") or "")


def list_windows() -> str:
    clients = _by_recent(_hypr_clients())
    if not clients:
        return "No windows are open."
    layout = _desktop_layout(clients=clients)
    lines = []
    for i, c in enumerate(clients, 1):
        mark = "*" if _is_focused(c) else " "
        mon = _layout_monitor_for_client(layout, c)
        where = f"workspace {_ws(c)}" + (f" on {mon}" if mon else "")
        lines.append(f"{mark} {i}. {_label(c)}  {where}, address {c.get('address', '?')}")
    front = next((c for c in clients if _is_focused(c)), None)
    head = (f"{len(lines)} windows open"
            + (f"; in front: {_label(front)}" if front else "") + " (* = in front):")
    out = head + "\n" + "\n".join(lines)
    if layout:
        mons = "; ".join(
            f"{m['name']}{' (focused)' if m['focused'] else ''} showing workspace {m['active_workspace'] or '?'}"
            f" ({m['active_windows']} window{'s' if m['active_windows'] != 1 else ''})"
            for m in layout["monitors"])
        fresh = _fresh_workspace(layout)
        out += (f"\nMonitors: {mons}. Focused workspace: {layout['focused_workspace'] or '?'}. "
                f"Next fresh workspace: {fresh['name']}.")
    return out


def _lua_str(value: str) -> str:
    out = ['"']
    for ch in str(value):
        code = ord(ch)
        if ch in '"\\':
            out.append("\\" + ch)
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 32 or code == 127:
            out.append(f"\\{code:03d}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _hypr_dispatch(hyprctl: str, expr: str) -> None:
    r = _run_gui([hyprctl, "dispatch", expr])
    out = (r.stdout or "").strip()
    err = (r.stderr or "").strip()
    if r.returncode != 0 or out.lower().startswith("error") or err.lower().startswith("error"):
        raise DesktopError((err or out or "Hyprland refused the command").strip()[:300])


def _focus_address(hyprctl: str, address: str) -> None:
    _hypr_dispatch(hyprctl, f"hl.dsp.focus({{ window = {_lua_str('address:' + str(address))} }})")


# --- monitors, workspaces ("workstations") and fresh places to open things ---------------------------

def _fresh_workspace(layout: dict) -> dict:
    occupied = {name for name, info in layout["workspaces"].items() if info.get("windows", 0) > 0}
    other_active = {m["active_workspace"] for m in layout["monitors"]
                    if not m["focused"] and m.get("active_workspace")}
    cur_name = layout.get("focused_workspace") or "1"
    try:
        cur = int(cur_name)
        if cur < 1:
            cur = 1
    except (TypeError, ValueError):
        cur = 1
    nums = [cur]
    for name in list(occupied) + list(other_active) + [m.get("active_workspace") for m in layout["monitors"]]:
        try:
            v = int(name)
            if v > 0:
                nums.append(v)
        except (TypeError, ValueError):
            pass
    limit = max(20, max(nums) + 20, cur + 20)

    def available(n: int) -> bool:
        name = str(n)
        return name not in occupied and name not in other_active

    candidates = [n for n in range(1, limit + 1) if available(n)]
    if not candidates:
        n = limit + 1
        while not available(n):
            n += 1
        candidates = [n]
    pick = min(candidates, key=lambda n: (abs(n - cur), n))
    return {"name": str(pick), "id": pick, "fresh": True, "current": False,
            "focused": cur_name, "occupied": sorted(occupied, key=_ws_sort_key)}


def _resolve_workspace(raw, layout: dict) -> dict:
    text = str(raw or "").strip()
    low = text.lower()
    if low in ("fresh", "next", "next available", "next free", "available", "closest", "auto", "new"):
        return _fresh_workspace(layout)
    if low in ("current", "here"):
        name = layout.get("focused_workspace") or ""
        if not name:
            raise DesktopError("there is no focused workspace right now")
        return {"name": name, "id": int(name) if name.isdigit() else None, "fresh": False,
                "current": True, "focused": name, "occupied": []}
    if text.isdigit():
        n = int(text)
        if n < 1:
            raise DesktopError("workspace numbers start at 1")
        return {"name": str(n), "id": n, "fresh": False, "current": False,
                "focused": layout.get("focused_workspace", ""), "occupied": []}
    for name in layout["workspaces"]:
        if name.lower() == low:
            return {"name": name, "id": int(name) if name.isdigit() else None, "fresh": False,
                    "current": False, "focused": layout.get("focused_workspace", ""), "occupied": []}
    names = ", ".join(sorted(layout["workspaces"], key=_ws_sort_key)) or "none"
    raise DesktopError(f"unknown workspace {raw!r}; use a number like 3, 'fresh', 'current', "
                       f"or one of: {names}")


def _focus_workspace(name: str) -> None:
    hyprctl = _binary("hyprctl", "needs Hyprland")
    val = str(int(name)) if str(name).isdigit() else _lua_str(str(name))
    _hypr_dispatch(hyprctl, f"hl.dsp.focus({{ workspace = {val} }})")
    deadline = time.monotonic() + 1.5
    last = "?"
    tried_monitor = ""
    while time.monotonic() < deadline:
        mons = [m for m in _monitors() if isinstance(m, dict) and not m.get("disabled")]
        focused = next((m for m in mons if m.get("focused")), None)
        if focused is not None:
            aw = _ws_label_of(focused.get("activeWorkspace"))
            last = aw or "?"
            if aw == str(name):
                return
        other = next((m for m in mons if _ws_label_of(m.get("activeWorkspace")) == str(name)), None)
        if other is not None:
            mname = _monitor_info_name(other)
            if mname and mname != tried_monitor:
                tried_monitor = mname
                try:
                    _hypr_dispatch(hyprctl, f"hl.dsp.focus({{ monitor = {_lua_str(mname)} }})")
                except DesktopError:
                    pass
        time.sleep(0.05)
    raise DesktopError(f"I asked to switch to workspace {name}, but the focused workspace is still {last}")


def _move_window_to_workspace(c: dict, name: str) -> dict:
    hyprctl = _binary("hyprctl", "needs Hyprland")
    addr = str(c.get("address") or "")
    if not addr:
        raise DesktopError("that window has no address")
    val = str(int(name)) if str(name).isdigit() else _lua_str(str(name))
    _hypr_dispatch(hyprctl, f"hl.dsp.window.move({{ window = {_lua_str('address:' + addr)}, "
                             f"workspace = {val} }})")
    deadline = time.monotonic() + 1.2
    last = "?"
    while time.monotonic() < deadline:
        now = _client(addr)
        if now is None:
            raise DesktopError(f"{_label(c)} closed before I could move it")
        last = _ws(now)
        if last == str(name):
            return now
        time.sleep(0.05)
    raise DesktopError(f"I moved {_label(c)} to workspace {name}, but it's on workspace {last}")


def _target_workspace(workspace: str = "") -> dict | None:
    raw = str(workspace or "").strip()
    low = raw.lower()
    explicit = bool(raw) and low not in ("fresh", "next", "next available", "next free", "available",
                                         "closest", "auto", "new", "current", "here")
    if not _hyprland_ok():
        if explicit:
            raise DesktopError("Hyprland isn't answering here, so I can't switch to a workspace")
        return None
    layout = _desktop_layout()
    if layout is None:
        if explicit:
            raise DesktopError("I can't see the monitors and workspaces right now, so I can't pick that workspace")
        return None
    target = _resolve_workspace(raw or "fresh", layout)
    if not target.get("current") and layout["focused_workspace"] != target["name"]:
        _focus_workspace(target["name"])
    after = _desktop_layout() or layout
    info = after["workspaces"].get(target["name"], {})
    mon = next((m for m in after["monitors"] if m["name"] == after["focused_monitor"]), None)
    return {**target, "monitor": (mon or {}).get("name", ""), "before": layout["focused_workspace"],
            "windows": info.get("windows", 0)}


_CHOSEN_WORKSPACE = {"name": "", "until": 0.0}


def _consume_workspace_hint(workspace: str) -> str:
    if str(workspace or "").strip():
        _CHOSEN_WORKSPACE["name"] = ""
        return workspace
    name = str(_CHOSEN_WORKSPACE.get("name") or "")
    if not name or time.monotonic() > float(_CHOSEN_WORKSPACE.get("until") or 0):
        return workspace
    try:
        layout = _desktop_layout()
    except Exception:  # noqa: BLE001
        layout = None
    if not layout or layout.get("focused_workspace") != name:
        return workspace
    _CHOSEN_WORKSPACE["name"] = ""
    _CHOSEN_WORKSPACE["until"] = 0.0
    return name


def _workspace_phrase(target: dict | None, win: dict | None = None) -> str:
    wsname = _ws(win) if win is not None else (target or {}).get("name", "?")
    if not wsname or wsname == "?":
        wsname = "?"
    mon = ""
    if win is not None:
        mid = win.get("monitor")
        mons = [m for m in _monitors() if isinstance(m, dict) and not m.get("disabled")]
        mon = next((_monitor_info_name(m) for m in mons
                    if mid is not None and str(m.get("id")) == str(mid)), "")
        if not mon and target and target.get("name") == wsname:
            mon = target.get("monitor", "")
    elif target:
        mon = target.get("monitor", "")
    text = f"workspace {wsname}" + (f" on {mon}" if mon else "")
    if target and target.get("fresh") and wsname == target.get("name"):
        text += f" (fresh, closest empty to workspace {target.get('before') or target.get('focused') or '?'})"
    elif target and target.get("current"):
        text += " (current)"
    return text


def list_workspaces() -> str:
    layout = _desktop_layout()
    if layout is None:
        raise DesktopError("Hyprland isn't running (or no monitors are connected), so I can't read the workspaces")
    lines = ["Desktop monitors and workspaces (live):"]
    for m in layout["monitors"]:
        tag = "focused, " if m["focused"] else ""
        aw = m["active_workspace"] or "?"
        apps = m["active_apps"]
        count = m["active_windows"]
        desc = f"{count} window{'s' if count != 1 else ''}" + (f" ({', '.join(apps[:4])})" if apps else " (empty)")
        other = max(0, m["windows"] - m["active_windows"])
        extra = f"; {other} more window{'s' if other != 1 else ''} on its other workspaces" if other else ""
        lines.append(f"- Monitor {m['name']} ({tag}{m['width']}x{m['height']}): showing workspace {aw}: {desc}{extra}")
    occupied = sorted((info["name"] for info in layout["workspaces"].values() if info["windows"] > 0),
                      key=_ws_sort_key)
    for name in occupied:
        info = layout["workspaces"][name]
        show = " (showing)" if info["active"] else ""
        apps = ", ".join(info["apps"][:4]) or "?"
        count = info["windows"]
        lines.append(f"- Workspace {name} on {info.get('monitor') or '?'}{show}: "
                     f"{count} window{'s' if count != 1 else ''} ({apps})")
    fresh = _fresh_workspace(layout)
    empty = []
    for n in range(1, 21):
        name = str(n)
        if name in occupied:
            continue
        if any(m["active_workspace"] == name and not m["focused"] for m in layout["monitors"]):
            continue
        empty.append(str(n))
    others = [e for e in empty if e != fresh["name"]][:6]
    lines.append(f"Focused: workspace {layout['focused_workspace'] or '?'} on {layout['focused_monitor']}. "
                 f"Occupied: {', '.join(occupied) or 'none'}. Next fresh workspace: {fresh['name']} "
                 f"(closest empty). Other empty nearby: {', '.join(others) or 'none'}.")
    return "\n".join(lines)


def switch_workspace(workspace: str) -> str:
    layout = _desktop_layout()
    if layout is None:
        raise DesktopError("Hyprland isn't running (or no monitors are connected), so I can't switch workspaces")
    target = _resolve_workspace(workspace, layout)
    if not target.get("current") and layout["focused_workspace"] != target["name"]:
        _focus_workspace(target["name"])
    after = _desktop_layout() or layout
    mons = after["monitors"]
    focused = next((m for m in mons if m["focused"]), None) or mons[0]
    aw = focused["active_workspace"] or "?"
    if aw and aw != "?":
        _CHOSEN_WORKSPACE.update(name=aw, until=time.monotonic() + 120.0)
    info = after["workspaces"].get(aw, {})
    apps = ", ".join((info.get("apps") or [])[:5])
    count = info.get("windows", 0)
    desc = f"{count} window{'s' if count != 1 else ''}" + (f" ({apps})" if apps else " (empty)")
    extra = " (fresh)" if target.get("fresh") and aw == target.get("name") else ""
    return f"Switched to workspace {aw} on {focused['name']}: {desc}{extra}."


def _client(address: str) -> dict | None:
    return next((c for c in _hypr_clients() if str(c.get("address")) == str(address)), None)


def _focus(c: dict) -> dict:
    if _is_focused(c):
        return c
    addr = str(c.get("address") or "")
    _focus_address(_binary("hyprctl"), addr)
    for _ in range(12):
        now = _client(addr)
        if now is None:
            raise DesktopError(f"{_label(c)} closed before I could switch to it")
        if _is_focused(now):
            return now
        time.sleep(0.05)
    raise DesktopError(f"I asked for {_label(c)} to come to the front, but it didn't")


def focus_window(query: str) -> str:
    matches = _find_windows(query)
    c = _focus(matches[0])
    more = len(matches) - 1
    tail = f" ({more} other matching window{'s' if more > 1 else ''} also open.)" if more else ""
    return f"{_label(c)} is in front now, on workspace {_ws(c)}.{tail}"


def _names_cockpit(query: str) -> bool:
    q = _norm_query(query)
    return any(w in q for w in ("cerys-desktop", "cerys desktop", "cockpit")) or q.startswith("0x")


def close_window(query: str) -> str:
    clients = _hypr_clients()
    matches = _find_windows(query, clients, strict_last=True)
    c = matches[0]
    if _is_cockpit(c) and not _names_cockpit(query):
        others = [x for x in clients if not _is_cockpit(x)]
        raise DesktopError("that's Cerys Desktop, the window you talk to me in, so I left it open (use "
                           "window 'cerys-desktop' only if you really want Cerys Desktop closed). "
                           + _open_summary(others))
    hyprctl = _binary("hyprctl")
    addr = str(c.get("address") or "")
    try:
        _hypr_dispatch(hyprctl, f"hl.dsp.window.close({{ window = {_lua_str('address:' + addr)} }})")
    except DesktopError:
        _focus_address(hyprctl, addr)
        _hypr_dispatch(hyprctl, "hl.dsp.window.close()")
    deadline = time.monotonic() + CLOSE_WAIT_S
    gone = False
    while time.monotonic() < deadline:
        time.sleep(0.15)
        if _client(addr) is None:
            gone = True
            break
    label, app = _label(c), _app_name(c)
    if not gone:
        return (f"I asked {label} to close, but it is still open: it's probably asking to confirm "
                "(unsaved work or several tabs). Take a screenshot before trying again.")
    _forget_opened(addr)
    live = {str(x.get("address")) for x in _hypr_clients()}
    left = [m for m in matches[1:] if str(m.get("address")) in live and _cls(m) == _cls(c)]
    tail = (f" {len(left)} more {app} window{'s are' if len(left) > 1 else ' is'} still open."
            if left else "")
    return f"Closed {label}.{tail}"


# --- starting programs -----------------------------------------------------

_APP_DIRS = [HOME / ".local/share/applications",
             HOME / ".local/share/flatpak/exports/share/applications",
             Path("/var/lib/flatpak/exports/share/applications"),
             Path("/usr/local/share/applications"), Path("/usr/share/applications")]
_entries_cache: dict = {"at": 0.0, "entries": None}
_TERMINALS = ("kitty", "alacritty", "foot")


def _parse_desktop(f: Path) -> dict | None:
    try:
        text = f.read_text(encoding="utf-8", errors="replace")[:65536]
    except OSError:
        return None
    vals: dict[str, str] = {}
    main = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("["):
            main = s == "[Desktop Entry]"
            continue
        if not main or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        vals.setdefault(k.strip(), v.strip())
    if (vals.get("Type", "Application") != "Application" or vals.get("Hidden") == "true"
            or not vals.get("Exec")):
        return None
    try:
        words = shlex.split(vals["Exec"])
    except ValueError:
        return None
    argv = [w.replace("%%", "%") for w in words if not re.fullmatch(r"%[fFuUdDnNickvm]", w)]
    if not argv:
        return None
    return {"id": f.stem, "name": vals.get("Name", f.stem), "exec": argv,
            "wmclass": vals.get("StartupWMClass", ""), "terminal": vals.get("Terminal") == "true",
            "nodisplay": vals.get("NoDisplay") == "true"}


def _desktop_entries() -> list[dict]:
    if _entries_cache["entries"] is not None and time.monotonic() - _entries_cache["at"] < 300:
        return _entries_cache["entries"]
    out, seen = [], set()
    for d in _APP_DIRS:
        try:
            files = sorted(d.glob("*.desktop"))
        except OSError:
            continue
        for f in files:
            if f.name in seen:
                continue
            seen.add(f.name)
            e = _parse_desktop(f)
            if e:
                out.append(e)
    _entries_cache.update(at=time.monotonic(), entries=out)
    return out


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(s).lower())


def _entry_for(name: str) -> dict | None:
    q = _squash(name)
    if not q:
        return None
    entries = _desktop_entries()
    tiers: list[list[dict]] = [[], [], [], []]
    for e in entries:
        parts = [_squash(p) for p in e["id"].split(".")]
        if _squash(e["name"]) == q:
            tiers[0].append(e)
        elif _squash(e["id"]) == q or q in parts:
            tiers[1].append(e)
        elif _squash(os.path.basename(e["exec"][0])) == q:
            tiers[2].append(e)
        elif len(q) >= 4 and q in _squash(e["name"]):
            tiers[3].append(e)
    for tier in tiers:
        if tier:
            return sorted(tier, key=lambda e: (e["nodisplay"], len(e["name"])))[0]
    return None


def _app_classes(argv: list[str], entry: dict | None) -> set[str]:
    base = os.path.basename(argv[0]).lower()
    classes = {base} if base not in ("flatpak", "env", "sh", "bash", "gtk-launch") else set()
    if entry:
        for v in (entry.get("wmclass"), entry.get("id"), entry.get("name")):
            if v:
                classes.add(str(v).lower())
        classes.add(entry["id"].split(".")[-1].lower() if "." in entry["id"]
                     else entry["id"].lower())
    for fam in ("firefox", "chromium", "google-chrome", "brave-browser", "code"):
        if base.startswith(fam):
            classes.add(fam)
    return {c for c in classes if c}


def _resolve_app(target: str) -> tuple[list[str], str, set[str]]:
    try:
        argv = [os.path.expanduser(w) if w.startswith("~") else w for w in shlex.split(target)]
    except ValueError as e:
        raise DesktopError(f"bad program name: {e}")
    if not argv:
        raise DesktopError("a program name is required")
    path = _env()["PATH"]
    entry = None
    if os.path.sep in argv[0] or shutil.which(argv[0], path=path):
        pass
    elif shutil.which(argv[0].lower(), path=path):
        argv[0] = argv[0].lower()
    else:
        entry = _entry_for(target)
        if entry is not None:
            argv = list(entry["exec"])
        else:
            entry = _entry_for(argv[0])
            if entry is None:
                raise DesktopError(f"'{argv[0]}' isn't installed here (no program or app by that name)")
            argv = list(entry["exec"]) + argv[1:]
        if entry["terminal"]:
            term = next((t for t in _TERMINALS if shutil.which(t, path=path)), None)
            if term is None:
                raise DesktopError(f"{entry['name']} runs in a terminal, and no terminal is installed")
            argv = [term, "-e", *argv]
    if entry is None:
        entry = _entry_for(os.path.basename(argv[0]))
    label = entry["name"] if entry else os.path.basename(argv[0])
    return argv, label, _app_classes(argv, entry)


def _wait_for_window(before: set[str], proc, classes: set[str],
                     existing: list[dict]) -> tuple[dict | None, str]:
    pid = getattr(proc, "pid", None)
    t0 = time.monotonic()
    exited_at = None
    existing_addrs = {str(e.get("address")) for e in existing}
    while time.monotonic() - t0 < GUI_WAIT_S:
        time.sleep(0.25)
        clients = _hypr_clients()
        new = [c for c in clients if str(c.get("address")) not in before]
        hit = next((c for c in new if pid and c.get("pid") == pid), None) \
            or next((c for c in new if _cls(c) in classes), None)
        if hit:
            return hit, "new"
        if new and (not classes or time.monotonic() - t0 > 3):
            return new[0], "other"
        rc = proc.poll() if proc is not None else None
        if rc is not None:
            exited_at = exited_at or time.monotonic()
            if rc != 0 and not existing:
                return None, f"it quit right away (exit code {rc}) without opening a window"
            if existing and time.monotonic() - exited_at > HANDOFF_GRACE_S:
                live = [c for c in _by_recent(clients) if str(c.get("address")) in existing_addrs]
                if live:
                    return live[0], "existing"
    if existing and proc is not None and proc.poll() == 0:
        live = [c for c in _by_recent(_hypr_clients())
                if str(c.get("address")) in existing_addrs]
        if live:
            return live[0], "existing"
    return None, "timeout"


def _browser_new_window_flag(argv: list[str]) -> bool:
    base = os.path.basename(str(argv[0])).lower() if argv else ""
    return any(base == b or base.startswith(b) for b in (
        "firefox", "librewolf", "zen", "floorp", "chromium", "google-chrome", "chrome",
        "brave-browser", "vivaldi-stable", "microsoft-edge"))


def _drawn(win: dict, classes: set[str], before: set[str], proc, page: bool) -> tuple[dict | None, str]:
    """Waits until a new window has drawn itself. A program may put another window in place of its first one (a picture while it
    starts): then that one counts."""
    at = [str(win.get("address"))]
    pid = getattr(proc, "pid", None)

    def window() -> dict | None:
        clients = _hypr_clients()
        c = next((c for c in clients if str(c.get("address")) == at[0]), None) or next(
            (c for c in clients if str(c.get("address")) not in before and (_cls(c) in classes or pid and c.get("pid") == pid)), None)
        if c is not None:
            at[0] = str(c.get("address"))
        return c

    def look() -> tuple[dict | None, str]:
        return eyes.settle(window, lambda c: _grab(eyes.rect_of(c)), eyes.PAGE_S if page else eyes.APP_S,
                           eyes.PAGE_STILL_S if page else eyes.STILL_S, eyes.PAGE_MIN_S if page else 0.0, page, work=eyes.Work())
    now, state = look()
    deadline = time.monotonic() + CRASH_WAIT_S
    while state == "gone" and time.monotonic() < deadline and (proc is None or proc.poll() is None):
        time.sleep(0.2)
        if window() is not None:
            now, state = look()
    return now or win, state


def _open_window(argv: list[str], label: str, classes: set[str], existing: list[dict], before: set[str], target: dict | None,
                 page: bool, soft: bool) -> tuple[dict | None, str, str, str, bool]:
    """Starts it once. (its window or None, how it got one or why not, what became of it, a note, did it crash?)"""
    proc = _spawn_detached(argv, soft=True) if soft else _spawn_detached(argv)
    win, how = _wait_for_window(before, proc, classes, existing)
    if win is None:
        return None, how, "", "", False
    note = ""
    if target is not None and not target.get("current") and _ws(win) != target.get("name"):
        try:
            win = _move_window_to_workspace(win, target["name"])
            if how == "existing":
                note = f" (it was already open; moved it to workspace {target['name']})"
        except DesktopError:
            pass
    try:
        win = _focus(win)
    except DesktopError:
        pass
    win, state = _drawn(win, classes, before, proc, page)
    return win, how, state, note, state == "gone" and proc is not None and proc.poll() not in (None, 0)


def _launch(argv: list[str], label: str, classes: set[str], reuse: bool, page: str = "",
            workspace: str = "", target: dict | None = None, url: str = "") -> str:
    """Start argv (or, with reuse on the current workspace, switch to the app's open window) and
    report what really happened on screen. page: the site name when this opens a web page.
    By default the window is created on the closest fresh (empty) workspace."""
    if not _hyprland_ok():
        _spawn_detached(argv)
        return f"Started {label} (I can't see the windows on this computer, so I couldn't check it opened)."
    if target is None:
        target = _target_workspace(workspace)
    clients = _hypr_clients()
    existing = _by_recent([c for c in clients if _cls(c) in classes])
    if existing and reuse:
        if target is None or target.get("current"):
            c = _focus(existing[0])
            _remember_opened(c, label)
            where = _workspace_phrase(target, c) if target is not None else f"workspace {_ws(c)}"
            return (f"{label} was already open, so I brought it to the front instead of opening another: "
                    f"{_label(c)}, {where}.")
        if not target.get("fresh") and _ws(existing[0]) == target.get("name"):
            c = _focus(existing[0])
            _remember_opened(c, label)
            return (f"{label} was already open on workspace {target['name']}, so I brought it to the front: "
                    f"{_label(c)}, {_workspace_phrase(target, c)}.")
    before = {str(c.get("address")) for c in clients}
    free = eyes.card_free_mib()
    full = free is not None and free < eyes.ROOM_MIB
    can_soft = not existing and bool(eyes.without_card())      # a copy that is running already opens the window itself
    soft = can_soft and full and (bool(page) or not classes.isdisjoint(_BROWSERS))
    for tries in (1, 2):
        win, how, state, moved_note, crashed = _open_window(argv, label, classes, existing, before, target, bool(page), soft)
        if not crashed or tries == 2 or soft or not can_soft:
            break
        soft = True                 # it crashed: once more, without the graphics card
    if win is None:
        if how != "timeout":
            raise DesktopError(f"{label} didn't open: {how}")
        return (f"I started {label}, but no window has shown up after {int(GUI_WAIT_S)} seconds. It may still be "
                "loading: check the window list in a moment instead of starting it again.")
    if crashed or state == "gone" and full:
        raise DesktopError(eyes.crashed(label, tries, free))
    if state == "gone":
        return f"{label} opened, but its window was closed again right away. The program itself didn't report an error."
    _remember_opened(win, label, url)
    tail = moved_note + eyes.said(state, soft, eyes.PAGE_S if page else eyes.APP_S)
    where = _workspace_phrase(target, win) if target is not None else f"workspace {_ws(win)}"
    if page and how == "existing" and not moved_note:
        return (f"Opened {page} in a new tab of the {label} window that was already open, now in front: "
                f"{_label(win)}, {where}.{tail}")
    if page:
        return f"Opened {page} in {label}, now in front: {_label(win)}, {where}.{tail}"
    if how == "existing":
        return (f"{label} was already open, so it went to that window, now in front: {_label(win)}, "
                f"{where}.{tail}")
    return f"{label} is open and in front: {_label(win)}, {where}.{tail}"


_BROWSER_ALIASES = frozenset({"browser", "thebrowser", "mybrowser", "webbrowser", "defaultbrowser"})


def plain_app(target: str) -> bool:
    """Only the name of an installed app, or a page: what needs no yes in the moderate preset (../scripts/freedom.py)."""
    from safety import Safety
    return Safety.shared_rule("freedom").plain_app(target, _is_url, _BROWSER_ALIASES, _entry_for, _squash)


def open_app(target: str, new_window: bool = False, workspace: str = "") -> str:
    target = str(target or "").strip()
    if not target:
        raise DesktopError("a program or URL is required")
    if _is_url(target):
        return open_url(target, workspace=workspace)
    if _squash(target) in _BROWSER_ALIASES:
        _app_allowed(target)
        return _open_default_browser(new_window, workspace)
    _app_allowed(target)
    argv, label, classes = _resolve_app(target)
    workspace = _consume_workspace_hint(workspace)
    return _launch(argv, label, classes, reuse=len(argv) == 1 and not bool(new_window), workspace=workspace)


_browser_cache: dict = {"at": 0.0, "value": None}


def _default_browser() -> tuple[list[str], str, set[str]] | None:
    if time.monotonic() - _browser_cache["at"] < 300:
        return _browser_cache["value"]
    value = None
    tool = shutil.which("xdg-settings", path=_env()["PATH"])
    if tool:
        try:
            r = _run_gui([tool, "get", "default-web-browser"], timeout=5)
            desktop_id = (r.stdout or "").strip().removesuffix(".desktop") \
                if r.returncode == 0 else ""
        except DesktopError:
            desktop_id = ""
        entry = next((e for e in _desktop_entries() if e["id"] == desktop_id), None) \
            if desktop_id else None
        if entry:
            value = (list(entry["exec"]), entry["name"], _app_classes(entry["exec"], entry))
    _browser_cache.update(at=time.monotonic(), value=value)
    return value


def _open_default_browser(new_window: bool = False, workspace: str = "") -> str:
    browser = _default_browser()
    if not browser:
        raise DesktopError("no default web browser is set here (xdg-settings "
                           "get default-web-browser is empty)")
    argv, label, classes = browser
    _app_allowed(os.path.basename(argv[0]))
    argv = list(argv)
    workspace = _consume_workspace_hint(workspace)
    target = _target_workspace(workspace) if _hyprland_ok() else None
    current = bool(target and target.get("current"))
    if (new_window or (target is not None and not current)) and _browser_new_window_flag(argv):
        argv = argv + ["--new-window"]
    return _launch(argv, label, classes, reuse=not new_window and current, workspace=workspace,
                   target=target)


def open_url(url: str, workspace: str = "") -> str:
    url = str(url or "").strip()
    _url_allowed(url)
    site = re.sub(r"(?i)^[a-z]+://", "", url).split("/")[0][:60] or "the page"
    if not workspace and _hyprland_ok() and (found := _open_already(url)):
        c = _focus(found[0])
        return (f"{site} is still open from a moment ago, now in front: {_label(c)}, workspace {_ws(c)}.{eyes.said('ready' if found[1] else '')} "
                "(Not opened a second time; pass workspace='current' if they want one more.)")
    workspace = _consume_workspace_hint(workspace)
    browser = _default_browser()
    if not browser:
        xdg = shutil.which("xdg-open", path=_env()["PATH"])
        if not xdg:
            raise DesktopError("'xdg-open' isn't installed here")
    target = _target_workspace(workspace) if _hyprland_ok() else None
    if browser:
        argv, label, classes = browser
        if target is not None and not target.get("current") and _browser_new_window_flag(argv):
            argv = argv + ["--new-window"]
        argv = argv + [url]
    else:
        argv, label, classes = [xdg, url], "the browser", {str(b) for b in _BROWSERS}
    ok = False
    try:
        opened = _launch(argv, label, classes, reuse=False, page=site, workspace=workspace, target=target, url=url)
        ok = True
        return opened
    finally:
        import net_ledger
        net_ledger.record_url(url, "cerys.open_url", "private", bytes_sent=len(url.encode("utf-8")), outcome="ok" if ok else "error")


# --- keyboard and mouse ----------------------------------------------------

_KEY_ALIASES = {"enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape",
                "tab": "Tab", "space": "space", "spacebar": "space", "backspace": "BackSpace",
                "delete": "Delete", "del": "Delete", "up": "Up", "down": "Down", "left": "Left",
                "right": "Right", "home": "Home", "end": "End", "pageup": "Prior",
                "pagedown": "Next", "pgup": "Prior", "pgdn": "Next", "insert": "Insert",
                "menu": "Menu", "super": "Super_L", "win": "Super_L", "comma": "comma",
                "period": "period", "dot": "period", "slash": "slash", "minus": "minus",
                "plus": "plus", "equal": "equal", "printscreen": "Print", "print": "Print",
                "capslock": "Caps_Lock"}
_MOD_ALIASES = {"ctrl": "ctrl", "control": "ctrl", "alt": "alt", "shift": "shift",
                "super": "logo", "meta": "logo", "win": "logo", "logo": "logo", "super_l": "logo"}
_KEYSYMS = {"Return", "Escape", "Tab", "BackSpace", "Delete", "Up", "Down", "Left", "Right",
            "Home", "End", "Prior", "Next", "Insert", "Menu", "space", "Print", "Pause",
            "Caps_Lock", "Super_L", "comma", "period", "slash", "minus", "plus", "equal",
            "semicolon", "apostrophe", "grave", "backslash", "bracketleft", "bracketright"}


def _wtype() -> str | None:
    return shutil.which("wtype", path=_env()["PATH"])


def _grab(rect: tuple[int, int, int, int] | None, scale: float = 0) -> bytes | None:
    """A small copy of a part of the screen, for comparing only: it stays in memory (scripts/screen.py)."""
    try:
        return eyes.grab(_binary("grim"), rect, _env(), scale or eyes.SCALE) if rect else None
    except DesktopError:
        return None


def _front() -> dict | None:
    return next((c for c in _hypr_clients() if _is_focused(c)), None) if _hyprland_ok() else None


def _is_browser(c: dict | None) -> bool:
    return bool(c) and _cls(c) in _BROWSERS


class _Watch:
    """What typing, keys or a click did to the window in front: `with _Watch() as w: ...`, then w.said()."""
    WAIT_S, PAGE_WAIT_S = 1.5, 4.0

    def __enter__(self) -> "_Watch":
        try:
            self.front = _front()
        except DesktopError:                   # looking on is no reason to fail
            self.front = None
        self.rect = eyes.rect_of(self.front)
        self.before = _grab(self.rect, 0.5)
        return self

    def __exit__(self, *_exc) -> None:
        return None

    def said(self) -> str:
        """What the action did, checked at once (no settle after every click or key): nothing, or another page or window is there now."""
        if self.before is None:
            return ""
        try:
            now = _front()
        except DesktopError:
            return ""
        if not now:
            return ""
        if now.get("address") != self.front.get("address"):
            return f" {_label(now)} is in front now."
        if now.get("title") != self.front.get("title"):
            return f" The window now shows: {_label(now)}."
        after = _grab(eyes.rect_of(now) or self.rect, 0.5)
        return " " + eyes.UNCHANGED if after == self.before else ""


def _input_target(window: str = "") -> str:
    if not _hyprland_ok():
        if window:
            raise DesktopError("I can't pick a window on this computer; leave window empty to use "
                               "the one in front")
        return "the window in front"
    clients = _hypr_clients()
    if window:
        c = _focus(_find_windows(window, clients)[0])
        time.sleep(0.12)
        return _label(c)
    c = next((x for x in clients if _is_focused(x)), None)
    if c is None:
        raise DesktopError("no window is in front, so the keys would go nowhere. Pass window "
                           "(e.g. 'firefox'). " + _open_summary(clients))
    if _is_cockpit(c):
        raise DesktopError("Cerys Desktop is in front (you're talking to me there), so the keys would land "
                           "in Cerys Desktop. Pass window with the app to use, e.g. window 'firefox' (or "
                           "window 'cerys-desktop' if Cerys Desktop really is the target). "
                           + _open_summary([x for x in clients if not _is_cockpit(x)]))
    return _label(c)


def _type_raw(text: str, wt: str | None, ydotool: str | None = None) -> None:
    if wt:
        r = _run_gui([wt, "--", text], timeout=60)
        if r.returncode != 0:
            raise DesktopError((r.stderr or "wtype failed").strip()[:300])
        return
    if not ydotool:
        raise DesktopError("typing needs wtype or ydotool installed (sudo pacman -S wtype)")
    r = _run_gui([_ydotool(), "type", "--", text], timeout=60)
    if r.returncode != 0:
        raise DesktopError(" ".join((r.stderr or r.stdout or "ydotool failed").split())[:300])


def type_text(text: str, window: str = "") -> str:
    text = str(text or "")
    if not text:
        raise DesktopError("nothing to type")
    if len(text) > 8000:
        raise DesktopError("that's too much text to type at once (8000 characters max)")
    wt = _wtype()
    ydotool = None if wt else shutil.which("ydotool", path=_env()["PATH"])
    if not wt and not ydotool:
        raise DesktopError("typing needs wtype or ydotool installed (sudo pacman -S wtype)")
    where = _input_target(window)
    with _Watch() as watch:
        _type_raw(text, wt, ydotool)
    return f"Typed {len(text)} characters into {where}.{watch.said()}"


def _key_argv(combo: str) -> list[str]:
    parts = [p.strip() for p in combo.replace(" ", "+").split("+") if p.strip()]
    if not parts:
        raise DesktopError("empty key combination")
    mods, key = [], parts[-1]
    for p in parts[:-1]:
        low = p.lower()
        if low not in _MOD_ALIASES:
            raise DesktopError(f"unknown modifier {p!r} (use ctrl, alt, shift, super)")
        mods.append(_MOD_ALIASES[low])
    key = _KEY_ALIASES.get(key.lower(), key)
    argv = []
    for m in mods:
        argv += ["-M", m]
    argv += ["-P", key, "-p", key]
    for m in reversed(mods):
        argv += ["-m", m]
    return argv


def _is_key(segment: str) -> bool:
    s = segment.strip()
    if "+" in s and len(s) > 1:
        parts = [p.strip() for p in s.split("+")]
        return all(p.lower() in _MOD_ALIASES for p in parts[:-1] if p) and bool(parts[-1])
    if len(s) == 1:
        return True
    return (s.lower() in _KEY_ALIASES or s in _KEYSYMS
            or bool(re.fullmatch(r"[Ff]([1-9]|1[0-9]|2[0-4])", s)) or s.startswith("XF86"))


def press_keys(keys: str, window: str = "") -> str:
    segments = [c.strip() for c in str(keys or "").split(",") if c.strip()]
    if not segments:
        raise DesktopError("give at least one key combination")
    wt = _wtype()
    if not wt:
        raise DesktopError("key presses need wtype installed (sudo pacman -S wtype)")
    steps: list[list[str] | str] = []
    for seg in segments:
        if _is_key(seg):
            argv = _key_argv(seg)
            if steps and isinstance(steps[-1], list):
                steps[-1].extend(argv)
            else:
                steps.append(argv)
        else:
            steps.append(seg)
    where = _input_target(window)
    with _Watch() as watch:
        for step in steps:
            if isinstance(step, list):
                r = _run_gui([wt, *step], timeout=30)
                if r.returncode != 0:
                    raise DesktopError((r.stderr or "wtype failed").strip()[:300])
            else:
                _type_raw(step, wt)
    done = [seg if _is_key(seg) else f"typed {seg!r}" for seg in segments]
    return f"Pressed {', '.join(done)} in {where}.{watch.said()}"


# --- mouse -----------------------------------------------------------------

_LAST_SHOT: dict = {}
YDOTOOL_UNIT = "ydotool.service"
YDOTOOL_WAIT_S = 3.0


def _mon_rect(m: dict) -> tuple[int, int, int, int]:
    w, h = int(m.get("width") or 0), int(m.get("height") or 0)
    if int(m.get("transform") or 0) % 2:
        w, h = h, w
    try:
        scale = float(m.get("scale") or 1) or 1.0
    except (TypeError, ValueError):
        scale = 1.0
    return int(m.get("x") or 0), int(m.get("y") or 0), round(w / scale), round(h / scale)


def _monitors() -> list[dict]:
    hyprctl = shutil.which("hyprctl", path=_env()["PATH"])
    if not hyprctl or not _hypr_sig():
        return []
    try:
        r = _run_gui([hyprctl, "monitors", "-j"], timeout=5)
        if r.returncode != 0:
            return []
        data = json.loads(r.stdout or "[]")
        return [m for m in data if isinstance(m, dict)] if isinstance(data, list) else []
    except Exception:
        return []


def _parse_region(region) -> tuple[float, float, float, float] | None:
    if region is None:
        return None
    if isinstance(region, (tuple, list)) and len(region) == 4:
        raw_vals = list(region)
    else:
        text = str(region).strip()
        if not text:
            return None
        parts = [p for p in re.split(r"[,\s]+", text) if p]
        if len(parts) != 4:
            raise DesktopError("region must be four numbers: x,y,width,height from 0 to 1000 across the monitor")
        raw_vals = parts
    try:
        x, y, w, h = (float(v) for v in raw_vals)
    except (TypeError, ValueError):
        raise DesktopError("region must be four numbers: x,y,width,height from 0 to 1000 across the monitor")
    if not (0 <= x < 1000 and 0 <= y < 1000 and w > 0 and h > 0
            and x + w <= 1000.001 and y + h <= 1000.001):
        raise DesktopError("region is x,y,width,height on the monitor from 0 to 1000 "
                           "(x+width and y+height can't pass 1000)")
    return x, y, w, h


def _to_screen(x, y, screen: str = "", region=None) -> tuple[int, int, str]:
    try:
        fx, fy = float(x), float(y)
    except (TypeError, ValueError):
        raise DesktopError("x and y must be numbers")
    if not (0 <= fx <= 1000 and 0 <= fy <= 1000):
        raise DesktopError("x and y are places on the last screenshot from 0 to 1000 (0,0 top "
                           "left, 1000,1000 bottom right), not screen pixels")
    mons = [m for m in _monitors() if not m.get("disabled")]
    if not mons:
        raise DesktopError("I can't get the screen layout from Hyprland here, so I can't place the pointer")
    shot_mon = str(_LAST_SHOT.get("monitor") or "")
    shot_region = _LAST_SHOT.get("region")
    want = (screen or shot_mon or "").strip()
    reg = _parse_region(region) if region is not None else None
    if reg is None and (not screen or screen.lower() == shot_mon.lower()):
        reg = shot_region

    def _not_stale(m: dict) -> None:
        stored = _LAST_SHOT.get("workspaces")
        if not isinstance(stored, dict):
            return
        name = str(m.get("name") or "")
        before = str(stored.get(name) or "")
        now = _ws_label_of(m.get("activeWorkspace"))
        if before and now and before != now:
            raise DesktopError(f"that screenshot was taken on workspace {before}, but {name} is showing "
                               f"workspace {now} now; take a fresh screenshot first")

    if want.lower() == "all" and len(mons) > 1:
        rects = [_mon_rect(m) for m in mons]
        x0, y0 = min(r[0] for r in rects), min(r[1] for r in rects)
        w = max(r[0] + r[2] for r in rects) - x0
        h = max(r[1] + r[3] for r in rects) - y0
        label = "all screens"
        rx, ry, rw, rh = reg or (0.0, 0.0, 1000.0, 1000.0)
        sx = x0 + min(max(w - 1, 0), round((rx + fx * rw / 1000) * w / 1000))
        sy = y0 + min(max(h - 1, 0), round((ry + fy * rh / 1000) * h / 1000))
        hit_mon = next((m for m, r in zip(mons, rects)
                        if r[0] <= sx < r[0] + r[2] and r[1] <= sy < r[1] + r[3]), None)
        if hit_mon is None:
            raise DesktopError("that spot is between monitors (there is no screen there); take a "
                               "screenshot of the monitor you mean and point on that")
        _not_stale(hit_mon)
    else:
        m = (next((m for m in mons if want and str(m.get("name", "")).lower() == want.lower()), None)
             or next((m for m in mons if m.get("focused")), None) or mons[0])
        _not_stale(m)
        x0, y0, w, h = _mon_rect(m)
        label = str(m.get("name") or "the screen")
        rx, ry, rw, rh = reg or (0.0, 0.0, 1000.0, 1000.0)
        mx = rx + fx * rw / 1000
        my = ry + fy * rh / 1000
        sx = x0 + min(max(w - 1, 0), round(mx * w / 1000))
        sy = y0 + min(max(h - 1, 0), round(my * h / 1000))
    return sx, sy, label


def _cursor_pos(hyprctl: str) -> tuple[int, int] | None:
    try:
        r = _run_gui([hyprctl, "cursorpos"], timeout=5)
        a, b = (r.stdout or "").strip().split(",")
        return round(float(a)), round(float(b))
    except (DesktopError, ValueError):
        return None


def _place_cursor(x, y, screen: str = "", region=None) -> tuple[int, int, int, int, str]:
    if not _hyprland_ok():
        raise DesktopError("moving the pointer needs Hyprland, and it isn't answering here")
    sx, sy, label = _to_screen(x, y, screen, region)
    hyprctl = _binary("hyprctl", "needs Hyprland")
    pos = None
    for attempt in range(2):
        _hypr_dispatch(hyprctl, f"hl.dsp.cursor.move({{ x = {sx}, y = {sy} }})")
        time.sleep(0.03)
        pos = _cursor_pos(hyprctl)
        if pos is None or (abs(pos[0] - sx) <= 2 and abs(pos[1] - sy) <= 2):
            break
    if pos is not None and (abs(pos[0] - sx) > 2 or abs(pos[1] - sy) > 2):
        raise DesktopError(f"the pointer didn't get there (it's at {pos[0]},{pos[1]} on the "
                           f"desktop, not {sx},{sy})")
    return round(float(x)), round(float(y)), sx, sy, label


def move_cursor(x, y, screen: str = "", region=None) -> str:
    px, py, sx, sy, label = _place_cursor(x, y, screen, region)
    return f"Pointer moved to {px},{py} on the screenshot ({label}, desktop pixel {sx},{sy})."


def _ydotool_socket() -> Path:
    s = os.environ.get("YDOTOOL_SOCKET")
    return Path(s) if s else _runtime_dir() / ".ydotool_socket"


def _user_systemctl(verb: str, unit: str) -> None:
    systemctl = shutil.which("systemctl", path=_env()["PATH"])
    if not systemctl:
        return
    try:
        subprocess.run([systemctl, "--user", verb, unit], env=_env(),
                       capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def _ydotool() -> str:
    yd = _binary("ydotool", "mouse clicks need it: sudo pacman -S ydotool")
    sock = _ydotool_socket()
    if sock.is_socket() or not YDOTOOL_UNIT:
        return yd
    _user_systemctl("reset-failed", YDOTOOL_UNIT)
    _user_systemctl("start", YDOTOOL_UNIT)
    deadline = time.monotonic() + YDOTOOL_WAIT_S
    while time.monotonic() < deadline:
        if sock.is_socket():
            return yd
        time.sleep(0.1)
    raise DesktopError("the click helper (ydotoold) isn't running and wouldn't start; it needs "
                       f"login access to /dev/uinput. Check: systemctl --user status "
                       f"{YDOTOOL_UNIT or 'ydotool'}")


def click(button: str = "left", x=None, y=None, count: int = 1, screen: str = "",
          region=None) -> str:
    codes = {"left": "0xC0", "right": "0xC1", "middle": "0xC2"}
    code = codes.get((button or "left").strip().lower())
    if code is None:
        raise DesktopError("button must be left, right or middle")
    if (x is None) != (y is None):
        raise DesktopError("give both x and y (or neither, to click where the pointer is)")
    ydotool = _ydotool()
    where = ""
    if x is not None and y is not None:
        px, py, sx, sy, label = _place_cursor(x, y, screen, region)
        where = f" at {px},{py} on the screenshot ({label}, desktop pixel {sx},{sy})"
        time.sleep(0.06)
    clicks = max(1, min(int(count or 1), 5))
    with _Watch() as watch:
        for i in range(clicks):
            r = _run_gui([ydotool, "click", code])
            if r.returncode != 0:
                raise DesktopError(" ".join((r.stderr or r.stdout or "ydotool click failed").split())[:300])
            if i + 1 < clicks:
                time.sleep(0.04)
    changed = watch.said()
    front = ""
    if _hyprland_ok():
        try:
            time.sleep(0.1)
            c = next((w for w in _hypr_clients() if _is_focused(w)), None)
            front = f" {_label(c)} is in front now." if c else ""
        except DesktopError:
            front = ""
    if changed.strip() == eyes.UNCHANGED:
        front += changed + (" " + eyes.closer(x, y) if where and not region and not _LAST_SHOT.get("region") and label != "all screens" else "")
    return f"Clicked {button}{where}.{front}"


# --- clipboard -------------------------------------------------------------

def clipboard_get() -> str:
    wl = _binary("wl-paste", "needs wl-clipboard")
    r = _run_gui([wl, "--no-newline"], timeout=5)
    if r.returncode != 0:
        raise DesktopError("the clipboard is empty or unavailable")
    text = r.stdout or ""
    if len(text) > 20000:
        text = text[:20000] + f"\n... [{len(text) - 20000} characters cut]"
    return text or "(clipboard is empty)"


def clipboard_set(text: str) -> str:
    wl = _binary("wl-copy", "needs wl-clipboard")
    text = str(text or "")
    r = _run_gui([wl], timeout=5, input_text=text)
    if r.returncode != 0:
        raise DesktopError((r.stderr or "wl-copy failed").strip()[:300])
    return f"Copied {len(text)} characters to the clipboard."


# --- screenshots -----------------------------------------------------------

def _prune_shots(keep: int) -> None:
    try:
        d = shots_dir()
        files = sorted((p for p in d.glob("shot-*.png") if p.is_file() and not p.is_symlink()),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[keep:]:
            try:
                old.unlink()
            except OSError:
                pass
    except (OSError, DesktopError):
        pass


def _until_drawn(mon: dict | None) -> None:
    """A picture of a page that is still loading is of no use to her, and she needs seconds to read it: wait for the page."""
    front = _front()
    if mon is None or front is None:
        return
    page = _is_browser(front)
    eyes.settle(lambda: _front(), lambda c: _grab(eyes.rect_of(c) or _mon_rect(mon)), _Watch.PAGE_WAIT_S if page else _Watch.WAIT_S,
                eyes.STILL_S, page=page, fill=page, work=eyes.Work() if page else None)


def screenshot(monitor: str = "", region: str = "") -> tuple[str, list[dict]]:
    """Take a screenshot (default focused monitor, name, or 'all'; region zooms into one monitor);
    returns text + image refs."""
    reg = _parse_region(region)
    grim = _binary("grim", "needs grim")
    monitor = str(monitor or "").strip()
    mon = None
    if monitor and monitor.lower() != "all":
        mons = _monitors()
        mon = next((m for m in mons if str(m.get("name", "")).lower() == monitor.lower()), None)
        if mon is None:
            names = ", ".join(str(m.get("name", "")) for m in mons) or "none found"
            raise DesktopError(f"no monitor named {monitor!r} (monitors: {names})")
    elif not monitor:
        mon = next((m for m in _monitors() if m.get("focused")), None)
    if reg is not None:
        if monitor.lower() == "all":
            raise DesktopError("region works on one monitor: pick a monitor name or leave monitor "
                               "empty for the focused monitor")
        if mon is None:
            raise DesktopError("I need a single monitor for a zoomed region, and Hyprland didn't tell "
                               "me the focused monitor; pass its name")
    _until_drawn(mon)
    out = shots_dir() / f"shot-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}.png"
    r = None
    if mon is not None:
        r = _run_gui([grim, "-o", str(mon.get("name", "")), str(out)], timeout=15)
        if r.returncode != 0:
            if monitor or reg is not None:
                raise DesktopError((r.stderr or "grim failed").strip()[:300])
            mon, r = None, None
    if r is None:
        r = _run_gui([grim, str(out)], timeout=15)
    if r.returncode != 0:
        raise DesktopError((r.stderr or "grim failed").strip()[:300])
    if reg is not None and mon is not None:
        try:
            from PIL import Image
            with Image.open(out) as im:
                iw, ih = im.size
                rx, ry, rw, rh = reg
                x1 = max(0, min(iw - 1, int(round(rx * iw / 1000))))
                y1 = max(0, min(ih - 1, int(round(ry * ih / 1000))))
                x2 = max(x1 + 1, min(iw, int(round((rx + rw) * iw / 1000))))
                y2 = max(y1 + 1, min(ih, int(round((ry + rh) * ih / 1000))))
                cropped = im.crop((x1, y1, x2, y2))
                cropped.load()
            cropped.save(out, format="PNG")
        except DesktopError:
            raise
        except Exception as e:  # noqa: BLE001
            raise DesktopError(f"couldn't crop the screenshot region: {type(e).__name__}: {e}")
    try:
        os.chmod(out, 0o600)
        size = out.stat().st_size
    except OSError:
        size = 0
    _prune_shots(int(policy().get("keep_screenshots") or MAX_SHOTS))
    _LAST_SHOT.clear()
    _LAST_SHOT["monitor"] = str(mon.get("name") or "") if mon is not None else "all"
    _LAST_SHOT["region"] = reg if mon is not None else None
    try:
        _LAST_SHOT["workspaces"] = {
            _monitor_info_name(m): _ws_label_of(m.get("activeWorkspace"))
            for m in _monitors() if isinstance(m, dict) and not m.get("disabled")}
    except Exception:  # noqa: BLE001
        _LAST_SHOT["workspaces"] = {}
    if mon is not None:
        where = f"{mon.get('name')} ({mon.get('width')}x{mon.get('height')})"
    else:
        where = "all screens"
    if reg is not None:
        where += " region " + ",".join(
            str(int(v)) if float(v).is_integer() else f"{v:g}" for v in reg)
    text = f"Screenshot of {where} saved to {out} ({size // 1024} KB)."
    images: list[dict] = []
    try:
        import media
        raw = out.read_bytes()
        meta = media.store_image(raw, max_side=1400, quality=82)
        images.append({"path": meta["path"], "mime": "image/jpeg"})
        text += (f" Cleaned JPEG attached ({meta['width']}x{meta['height']} → "
                 f"{meta['stored_width']}x{meta['stored_height']}).")
    except Exception as e:
        text += f" (could not prepare vision copy: {e})"
    return text, images


# ---------------------------------------------------------------------------
# Tool dispatch + audit
# ---------------------------------------------------------------------------

_TOOL_NAMES = ("open_app", "open_url", "list_windows", "list_workspaces", "switch_workspace",
               "focus_window", "close_window", "type_text", "press_keys", "move_cursor", "click",
               "clipboard_get", "clipboard_set", "screenshot")


def _target_summary(tool: str, args: dict) -> str:
    if tool == "open_app":
        return str(args.get("app") or "")[:80]
    if tool == "open_url":
        return str(args.get("url") or "")[:120]
    if tool == "switch_workspace":
        return str(args.get("workspace") or "")[:40]
    if tool in ("focus_window", "close_window"):
        return str(args.get("window") or "")[:80]
    if tool == "type_text":
        a = args.get("app") or args.get("window") or ""
        return f"{len(str(args.get('text') or ''))} chars" + (f" -> {str(a)[:60]}" if a else "")
    if tool == "press_keys":
        keys = str(args.get("keys") or "")
        segs = [k.strip() for k in keys.split(",") if k.strip()]
        if segs and all(_is_key(k) for k in segs):
            return keys[:80]
        return "keys with text"
    if tool == "move_cursor":
        return f"{args.get('x')},{args.get('y')}"
    if tool == "click":
        return f"{args.get('button', 'left')} {args.get('x', '')},{args.get('y', '')}"
    if tool == "clipboard_set":
        return f"{len(str(args.get('text') or ''))} chars"
    if tool == "clipboard_get":
        return "clipboard"
    if tool == "screenshot":
        return str(args.get("monitor") or "focused monitor")[:80] + (
            f" region {str(args.get('region'))[:40]}" if args.get("region") else "")
    return tool


def call(tool: str, **kwargs):
    """Run one desktop tool with policy, audit and safe errors. Returns str or (text, images)."""
    tool = str(tool or "")
    if tool not in _TOOL_NAMES:
        raise DesktopError(f"unknown desktop tool: {tool}")
    args = dict(kwargs)
    t0 = time.monotonic()
    target = _target_summary(tool, args)
    try:
        if tool == "open_app":
            result = open_app(args.get("app", ""), bool(args.get("new_window", False)),
                              str(args.get("workspace", "") or ""))
        elif tool == "open_url":
            result = open_url(args.get("url", ""), str(args.get("workspace", "") or ""))
        elif tool == "list_windows":
            result = list_windows()
        elif tool == "list_workspaces":
            result = list_workspaces()
        elif tool == "switch_workspace":
            result = switch_workspace(str(args.get("workspace", "") or ""))
        elif tool == "focus_window":
            result = focus_window(args.get("window", ""))
        elif tool == "close_window":
            result = close_window(args.get("window", ""))
        elif tool == "type_text":
            result = type_text(args.get("text", ""), args.get("window", "") or "")
        elif tool == "press_keys":
            result = press_keys(args.get("keys", ""), args.get("window", "") or "")
        elif tool == "move_cursor":
            result = move_cursor(args.get("x"), args.get("y"))
        elif tool == "click":
            result = click(args.get("button", "left"), args.get("x"), args.get("y"),
                           args.get("count", 1))
        elif tool == "clipboard_get":
            result = clipboard_get()
        elif tool == "clipboard_set":
            result = clipboard_set(args.get("text", ""))
        else:
            result = screenshot(args.get("monitor", ""), str(args.get("region", "") or ""))
    except DesktopError as e:
        audit(tool, target, f"refused: {e}", int((time.monotonic() - t0) * 1000))
        raise
    except Exception as e:
        audit(tool, target, f"error: {type(e).__name__}: {e}", int((time.monotonic() - t0) * 1000))
        raise DesktopError(f"{type(e).__name__}: {e}")
    audit(tool, target, "ok", int((time.monotonic() - t0) * 1000))
    return result
