"""The one list of MCP servers, for all of Cerys: ~/.config/cerys/mcp.toml (0600). Her brain (server/mcp.py) and the Repls (mcp.py) read it here.

Before 2026-12-27 there were two: desk/mcp.toml in her settings, and config/mcp.toml beside her brain. Until the new file is there, both are
read together. The first change writes it, with everything that was in them; from then on it alone counts. CERYS_MCP_CONFIG names another file.

  [servers.<name>]
  command = ["server-bin", "--stdio"]    # a program on this computer
  url = "https://..."                    # or a server at an address
  enabled = true
  permission = "trust" | "allow" | "confirm" | "deny"     # an address asks every time unless this says otherwise
  deny_tools = ["..."]
  confirm_tools = ["..."]
  env = { KEY = "value" }                # may hold keys: values are never shown
  startup_timeout_s = 15
  call_timeout_s = 60
  max_output_chars = 12000

Standard library only: the brain loads this file by its path.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import re
import shlex
import tomllib
from urllib.parse import urlsplit
from dataclasses import dataclass, field
from pathlib import Path

NAME = re.compile(r"^[A-Za-z0-9_-]{1,32}$")
PERMISSIONS = ("trust", "allow", "confirm", "deny")
STARTUP_S, CALL_S, OUTPUT_CHARS, MOST_CHARS = 15.0, 60.0, 12000, 50000
MAX_BYTES = 1 << 20
MAX_SERVERS = 50
ROOT = Path(__file__).resolve().parent.parent


@dataclass
class ServerConfig:
    name: str
    command: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""
    enabled: bool = True
    permission: str = "trust"
    deny_tools: list[str] = field(default_factory=list)
    confirm_tools: list[str] = field(default_factory=list)
    startup_timeout_s: float = STARTUP_S
    call_timeout_s: float = CALL_S
    max_output_chars: int = OUTPUT_CHARS


# ---------- where ----------

def _desk_dir() -> Path:
    return Path(os.environ.get("CERYS_DESK_CONFIG_DIR") or Path.home() / ".config" / "cerys" / "desk").expanduser()


def path() -> Path:
    if given := os.environ.get("CERYS_MCP_CONFIG"):
        return Path(given).expanduser()
    return Path(os.environ.get("CERYS_CONFIG_DIR") or _desk_dir().parent).expanduser() / "mcp.toml"


def _older() -> list[Path]:
    if os.environ.get("CERYS_MCP_CONFIG"):
        return []
    elsewhere = os.environ.get("CERYS_DESK_CONFIG_DIR") or os.environ.get("CERYS_CONFIG_DIR")      # a test's folder: not the real brain's file too
    return [_desk_dir() / "mcp.toml", *([] if elsewhere else [ROOT / "config" / "mcp.toml"])]


def sources() -> list[Path]:
    """The files that count now."""
    return [path()] if path().exists() else [p for p in _older() if p.exists()]


# ---------- reading ----------

def _raw(p: Path) -> dict:
    """{name: table} of one file; {} when it can't be read, isn't their, or is no list of servers."""
    try:
        st = p.stat()
        if p.is_symlink() or not p.is_file() or st.st_uid != os.getuid() or st.st_size > MAX_BYTES:
            return {}
        servers = tomllib.loads(p.read_text(encoding="utf-8")).get("servers")
    except (OSError, ValueError):
        return {}
    return {str(n): s for n, s in servers.items() if isinstance(s, dict) and NAME.match(str(n))} if isinstance(servers, dict) else {}


def raw() -> dict:
    out: dict = {}
    for p in sources():
        for name, spec in _raw(p).items():
            out.setdefault(name, spec)
    return out


def _home(text: str) -> str:
    """A leading ~ is the home folder, so that no list needs a user's name in it."""
    return os.path.expanduser(text) if text == "~" or text.startswith("~/") else text


def _number(value, usual: float, low: float, high: float) -> float:
    try:
        return max(low, min(high, float(value)))
    except (TypeError, ValueError):
        return usual


def _words(value) -> list[str]:
    if isinstance(value, str):
        try:
            value = shlex.split(value)
        except ValueError:
            value = []
    return [str(x) for x in value if str(x)] if isinstance(value, list) else []


def _names(value) -> list[str]:
    return [str(x) for x in value] if isinstance(value, list) else []


def _checked_url(url: str) -> str:
    """An address a server may be reached at: HTTPS (or plain HTTP only on this computer), never credentials."""
    url = str(url or "").strip()
    if not url:
        return ""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not host or parts.username or parts.password:
        return ""
    if parts.scheme.lower() == "http" and host not in ("localhost", "127.0.0.1", "::1"):
        return ""
    return url


def parse(name: str, spec: dict) -> ServerConfig | None:
    """One table, tidied; None when it has neither a program nor an address."""
    command, url = [_home(x) for x in _words(spec.get("command"))], _checked_url(str(spec.get("url") or ""))
    if not command and not url:
        return None
    env = spec.get("env") if isinstance(spec.get("env"), dict) else {}
    enabled = spec.get("enabled", True)
    permission = str(spec.get("permission") or ("confirm" if url else "trust")).strip().lower()
    return ServerConfig(
        name=name, command=command, url=url,
        env={str(k): ":".join(_home(p) for p in str(v).split(":")) for k, v in env.items()},
        enabled=enabled.strip().lower() not in ("0", "false", "off", "no") if isinstance(enabled, str) else bool(enabled),
        permission=permission if permission in PERMISSIONS else "confirm",               # a typo asks every time, it never becomes trust
        deny_tools=_names(spec.get("deny_tools")), confirm_tools=_names(spec.get("confirm_tools")),
        startup_timeout_s=_number(spec.get("startup_timeout_s"), STARTUP_S, 0.1, 120),
        call_timeout_s=_number(spec.get("call_timeout_s"), CALL_S, 0.1, 600),
        max_output_chars=int(_number(spec.get("max_output_chars"), OUTPUT_CHARS, 500, MOST_CHARS)))


def load(p: Path | None = None) -> dict[str, ServerConfig]:
    rows = _raw(Path(p)) if p is not None else raw()
    return {name: cfg for name, spec in rows.items() if (cfg := parse(name, spec))}


# ---------- changing ----------

def _toml(value) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{json.dumps(str(k))} = {_toml(v)}" for k, v in value.items()) + " }" if value else "{}"
    if isinstance(value, list):
        return "[" + ", ".join(_toml(v) for v in value) + "]"
    return json.dumps(str(value)).replace("\x7f", "\\u007f")        # a JSON string is a TOML string


HEAD = ("# MCP servers, for all of Cerys: her brain, the phone and the Repls. Change it here, with /mcp, or in Settings > MCP servers.\n"
        "# Those two write it anew, so comments of your own don't stay.\n")


def _broken(p: Path) -> bool:
    """There is a file, and what is in it can't be understood: then nothing may be written over it."""
    if not p.exists() and not p.is_symlink():
        return False
    try:
        data = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return True
    return p.is_symlink() or p.stat().st_uid != os.getuid() or bool(data.get("servers")) and not _raw(p)


@contextlib.contextmanager
def _changing():
    """The tables as they are in the file, written back owner-only when the block ends well."""
    p = path()
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = os.open(p.parent / ".mcp.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if _broken(p):
            raise ValueError(f"{p} can't be read; look at it first, so that nothing in it is lost")
        rows = {n: dict(s) for n, s in raw().items()}
        yield rows
        text = HEAD + "".join(f"\n[servers.{name}]\n" + "".join(f"{json.dumps(str(k))} = {_toml(v)}\n" if not NAME.match(str(k)) else f"{k} = {_toml(v)}\n"
                                                                   for k, v in spec.items()) for name, spec in rows.items())
        tomllib.loads(text)
        tmp = p.with_name(p.name + ".tmp")
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, p)
    finally:
        os.close(lock)


def add(name: str, *, command: list[str] | None = None, url: str = "", env: dict | None = None) -> ServerConfig:
    if not NAME.match(name):
        raise ValueError("a name has letters, digits, - and _, at most 32")
    spec: dict = {"url": url.strip()} if url else {"command": [str(x) for x in command or []]}
    if env:
        spec["env"] = {str(k): str(v) for k, v in env.items()}
    cfg = parse(name, spec)
    if cfg is None:
        raise ValueError("it needs a program to start, or an address that begins with https:// (plain HTTP only on this computer, without credentials)")
    if url and not cfg.url:
        raise ValueError("an address elsewhere has to begin with https://, without a user name or password")
    spec["permission"] = cfg.permission
    with _changing() as rows:
        if name in rows:
            raise ValueError(f"there is a server '{name}' already")
        if len(rows) >= MAX_SERVERS:
            raise ValueError(f"{MAX_SERVERS} servers are the most")
        rows[name] = spec
    return cfg


def change(name: str, **what) -> ServerConfig:
    """enabled=True, permission="confirm"."""
    if what.get("permission", "trust") not in PERMISSIONS:
        raise ValueError("the permission is one of: " + ", ".join(PERMISSIONS))
    with _changing() as rows:
        if name not in rows:
            raise ValueError(f"there is no server '{name}'")
        rows[name].update({k: v for k, v in what.items() if k in ("enabled", "permission")})
        cfg = parse(name, rows[name])
    if cfg is None:
        raise ValueError(f"'{name}' has neither a program nor an address")
    return cfg


def remove(name: str) -> None:
    with _changing() as rows:
        if rows.pop(name, None) is None:
            raise ValueError(f"there is no server '{name}'")
