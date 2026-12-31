"""Read-only Model dashboard controller for the cockpit.

This module needs only the standard library and `shared/`. It talks to a local Strata telemetry
server over loopback HTTP and never writes to Strata, launches processes or
imports Strata. Credentials are read from an owner-only key file (written by
``model_key_set``) or from the configured environment variable names; values
never enter URLs, logs, errors or returned payloads.

Typed commands (wired in ``gateway.py``):

  model_connection        current connection config and credential set/unset flags
  model_connection_set    update url/prefix/env names (verified, owner-only file)
  model_key_set           write-only key set (telemetry | metrics)
  model_key_clear         remove a stored key (telemetry | metrics)
  model_snapshot          normalized read-only telemetry snapshot

The snapshot prefers ``/v1/telemetry`` schema 1, falls back to
``/metrics`` + ``/v1/status`` (or status-only) and merges extended facts from
``/metrics`` when that endpoint is authorized. Missing values stay ``None``;
nothing is turned into a made-up zero.

When Ollama or llama.cpp runs her model, there is no telemetry server: the page then shows what that program says about
its memory, and her own last answers in numbers, which her brain and the Repls count (Cerys's scripts/runners.py and model_live.py).
"""

from __future__ import annotations

import copy
import http.client
import importlib.util
import json
import math
import os
import re
import socket
import stat
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

try:  # Python 3.11+ (stdlib); discovery simply stays off when unavailable.
    import tomllib
except ImportError:  # pragma: no cover
    tomllib = None

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared import sealed_json  # noqa: E402

SCHEMA_VERSION = 1
DEFAULT_URL = "http://127.0.0.1:8080"
DEFAULT_PREFIX = ""
DEFAULT_TELEMETRY_ENV = "STRATA_TELEMETRY_KEY"
DEFAULT_METRICS_ENV = "STRATA_API_KEY"
MAX_BODY = 2 * 1024 * 1024
DEFAULT_TIMEOUT = 3.0
MAX_TIMEOUT = 30.0
MAX_CONFIG_BYTES = 8192
MAX_KEY_BYTES = 16384
MAX_STRING = 120
HISTORY_LIMIT = 60
MAX_DEVICES = 16
MAX_SLOTS = 64
MAX_REQUESTS = 50
MAX_ACTIVITY = 32
STALE_AFTER_S = 6.0
LIVE_USAGE_TIMEOUT = 0.5  # the Repl polls during a turn; never stall it on a hung server
GIB = 2 ** 30

_LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
_ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}\Z")
_PREFIX_PART = re.compile(r"[A-Za-z0-9._~-]+\Z")
_REQUEST_ID = re.compile(r"[0-9a-f]{12}\Z")
_ACTIVITY_EVENTS = frozenset(("queued", "admitted", "reading", "first_token", "finished",
                              "cancelled", "disconnected", "timeout", "error"))
_ACTIVITY_OUTCOMES = frozenset(("stop", "length", "cancel", "disconnect", "timeout", "error"))
_ACTIVITY_KEYS = ("seq", "at", "request_id", "event", "outcome")
_PCIE_LANE_GBS = {1: 0.25, 2: 0.5, 3: 0.985, 4: 1.969, 5: 3.938, 6: 7.563}
_HISTORY_KEYS = ("tok_s", "prefill_tok_s_mean", "gpu_util", "gpu_mem_used", "gpu_temp",
                 "gpu_power", "gpu_pcie_rx_mb", "cpu", "ram_used", "disk_read_mb")
_STAGE_MIN, _STAGE_MAX = 2, 16


# ---------------------------------------------------------------------------
# Errors and small value helpers
# ---------------------------------------------------------------------------
class ModelError(Exception):
    """A configuration or request error with a safe, plain message."""


class FetchError(Exception):
    def __init__(self, kind: str, message: str, http_status: int | None = None):
        super().__init__(message)
        self.kind = kind
        self.message = message
        self.http_status = http_status


def _number(value: Any) -> int | float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _int(value: Any) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def _short(value: Any, limit: int = MAX_STRING) -> str | None:
    if not isinstance(value, str):
        return None
    text = "".join(c if c.isprintable() and c not in "\x1b\x7f" else " " for c in value)
    return text.strip()[:limit]


def _obj(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _ratio(num: Any, den: Any) -> float | None:
    a, b = _number(num), _number(den)
    if a is None or b is None or b <= 0:
        return None
    result = a / b
    return round(result, 6) if math.isfinite(result) else None


def _percent(frac: Any) -> float | None:
    f = _number(frac)
    if f is None or not math.isfinite(f):
        return None
    result = f * 100.0
    return round(result, 1) if math.isfinite(result) else None


def _round(value: Any, digits: int = 3) -> float | None:
    n = _number(value)
    if n is None:
        return None
    result = round(float(n), digits)
    return result if math.isfinite(result) else None


def _present(values: list[Any]) -> list[float | int]:
    return [v for v in (_number(x) for x in values) if v is not None]


def _sum_present(values: list[Any]) -> float | int | None:
    present = _present(values)
    if not present:
        return None
    total = sum(present)
    return total if _number(total) is not None else None


def _most(values: list[Any]) -> float | int | None:
    present = _present(values)
    return max(present) if present else None


def _gib(value: Any) -> float | None:
    n = _number(value)
    if n is None:
        return None
    result = n / GIB
    return round(result, 3) if math.isfinite(result) else None


def _safe_key(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    key = value.strip()
    if not key or len(key) > 4096:
        return None
    if any(ord(c) < 33 or ord(c) > 126 for c in key):
        return None
    return key


# ---------------------------------------------------------------------------
# Connection config (owner-only files) and key storage
# ---------------------------------------------------------------------------
def state_root() -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    return (Path(base).expanduser() if base else Path.home() / ".local" / "state") / "cerys-desktop"


def connection_path() -> Path:
    return state_root() / "model-connection.json"


def keys_path() -> Path:
    return state_root() / "model-keys.json"


def validate_url(raw: Any) -> str:
    """Require a local-only HTTP(S) server root without credentials/path/query/fragment."""
    if not isinstance(raw, str):
        raise ValueError("URL must be an http(s) server root")
    if not raw or len(raw) > 256:
        raise ValueError("URL must be an http(s) server root")
    if any(ord(c) < 32 or c.isspace() for c in raw):
        raise ValueError("URL must not contain whitespace or control characters")
    if "?" in raw or "#" in raw:
        raise ValueError("URL must be the server root, without a path, query or fragment")
    try:
        parsed = urlsplit(raw)
    except ValueError as exc:
        raise ValueError("URL must be a valid http(s) server root") from exc
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("URL must be an http(s) server root")
    if "@" in parsed.netloc or parsed.username is not None or parsed.password is not None:
        raise ValueError("URL must not contain embedded credentials")
    if parsed.path not in ("", "/") or parsed.query or parsed.fragment:
        raise ValueError("URL must be the server root, without a path, query or fragment")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("invalid server port") from exc
    host = parsed.hostname.lower()
    if host not in _LOOPBACK_HOSTS:
        raise ValueError("only a loopback Strata server (127.0.0.1, localhost or ::1) is supported")
    authority = f"[{host}]" if ":" in host else host
    expected = authority + (f":{port}" if port is not None else "")
    if parsed.netloc.lower() != expected:
        raise ValueError("URL must be a loopback server root")
    return f"{parsed.scheme}://{authority}" + (f":{port}" if port is not None else "")


def validate_prefix(value: Any) -> str:
    """A saved reverse-proxy path, never an alternate origin or query."""
    if not isinstance(value, str) or len(value) > 256:
        raise ValueError("connection prefix must be a short URL path")
    if value in ("", "/"):
        return ""
    if any(ord(c) < 32 or c.isspace() for c in value) or "?" in value or "#" in value:
        raise ValueError("connection prefix must be a simple /path without query or fragment")
    if not value.startswith("/") or value.endswith("/") or "//" in value:
        raise ValueError("connection prefix must use simple /path segments without traversal")
    parts = value.split("/")
    if parts[0] or any(not _PREFIX_PART.fullmatch(part) or part in (".", "..") for part in parts[1:]):
        raise ValueError("connection prefix must use simple /path segments without traversal")
    return value


def validate_env_name(value: Any) -> str:
    if not isinstance(value, str) or not _ENV_NAME.fullmatch(value):
        raise ValueError("credential reference must be an ASCII environment variable name")
    return value


def server_url(raw: Any) -> str:
    return validate_url(raw)


def url_prefix(value: Any) -> str:
    return validate_prefix(value)


def _check_private_dir(path: Path, *, create: bool = False) -> Path | None:
    if path.is_symlink():
        raise ValueError("the Cerys Desktop state folder is a symlink")
    if not path.exists():
        if not create:
            return None
        try:
            path.mkdir(parents=True, exist_ok=True, mode=0o700)
        except OSError as exc:
            raise ValueError("could not create the Cerys Desktop state folder") from exc
    try:
        details = path.lstat()
    except OSError as exc:
        raise ValueError("could not inspect the Cerys Desktop state folder") from exc
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISDIR(details.st_mode):
        raise ValueError("the Cerys Desktop state path is not a directory")
    if hasattr(os, "getuid") and details.st_uid != os.getuid():
        raise ValueError("the Cerys Desktop state folder isn't this user's")
    if stat.S_IMODE(details.st_mode) != 0o700:
        try:
            os.chmod(path, 0o700)
        except OSError as exc:
            raise ValueError("could not make the Cerys Desktop state folder owner-only") from exc
    return path


def _read_private_json(path: Path, max_bytes: int) -> dict | None:
    parent = _check_private_dir(path.parent, create=False)
    if parent is None:
        return None
    if path.is_symlink():
        raise ValueError("refusing to use a symlinked state file")
    try:
        details = path.lstat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise ValueError("could not inspect the state file") from exc
    if stat.S_ISLNK(details.st_mode) or not stat.S_ISREG(details.st_mode):
        raise ValueError("the state file isn't a regular file")
    if hasattr(os, "getuid") and details.st_uid != os.getuid():
        raise ValueError("the state file isn't this user's")
    if details.st_size > max_bytes:
        raise ValueError("the state file is too large")
    if stat.S_IMODE(details.st_mode) & 0o077:
        try:
            os.chmod(path, 0o600)
        except OSError as exc:
            raise ValueError("could not make the state file owner-only") from exc
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ValueError("the state file is unreadable") from exc
    if len(raw) > max_bytes:
        raise ValueError("the state file is too large")
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise ValueError("the state file is not valid JSON") from exc
    if not isinstance(data, dict):
        raise ValueError("the state file is malformed")
    return data


def _write_private_json(path: Path, data: dict, max_bytes: int) -> None:
    _check_private_dir(path.parent, create=True)
    if path.is_symlink():
        raise ValueError("refusing to write through a symlink")
    if path.exists():
        try:
            details = path.lstat()
        except OSError as exc:
            raise ValueError("could not inspect the state file") from exc
        if stat.S_ISLNK(details.st_mode) or not stat.S_ISREG(details.st_mode):
            raise ValueError("the state file isn't a regular file")
        if hasattr(os, "getuid") and details.st_uid != os.getuid():
            raise ValueError("the state file isn't this user's")
    raw = (json.dumps(data, ensure_ascii=False, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
    if len(raw) > max_bytes:
        raise ValueError("the state file is too large")
    fd = None
    tmp = None
    try:
        fd, tmp = tempfile.mkstemp(prefix=".model-", dir=str(path.parent))
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as stream:
            fd = None
            stream.write(raw)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp, path)
        tmp = None
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        try:
            parent_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(parent_fd)
            finally:
                os.close(parent_fd)
        except OSError:
            pass
    except OSError as exc:
        raise ValueError("could not save the state file") from exc
    finally:
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass


def _validated_config(raw: dict) -> dict:
    if isinstance(raw.get("schema"), bool) or raw.get("schema") != 1:
        raise ValueError("connection config has an unsupported schema version")
    return {
        "schema": 1,
        "url": validate_url(raw.get("url", DEFAULT_URL)),
        "prefix": validate_prefix(raw.get("prefix", DEFAULT_PREFIX)),
        "telemetry_credential_env": validate_env_name(
            raw.get("telemetry_credential_env", DEFAULT_TELEMETRY_ENV)),
        "metrics_credential_env": validate_env_name(
            raw.get("metrics_credential_env", DEFAULT_METRICS_ENV)),
    }


def _default_config() -> dict:
    return {
        "schema": 1,
        "url": DEFAULT_URL,
        "prefix": DEFAULT_PREFIX,
        "telemetry_credential_env": DEFAULT_TELEMETRY_ENV,
        "metrics_credential_env": DEFAULT_METRICS_ENV,
    }


def _load_config(path: Path) -> tuple[dict, bool]:
    raw = _read_private_json(path, MAX_CONFIG_BYTES)
    if raw is None:
        return _default_config(), False
    return _validated_config(raw), True


def _load_keys(path: Path, *, changing: bool = False) -> dict[str, str]:
    """The stored keys. Encrypted while the owner's data is. Locked, the dashboard goes on without them; a change is
    refused, or it would drop the other key."""
    try:
        _check_private_dir(path.parent)
        raw = sealed_json.load(path, "the model key file", max_bytes=MAX_KEY_BYTES)
    except sealed_json.Locked:
        if changing:
            raise
        return {}
    if raw is None:
        return {}
    if isinstance(raw.get("schema"), bool) or raw.get("schema") != 1:
        raise ValueError("key file has an unsupported schema version")
    out: dict[str, str] = {}
    for which in ("telemetry", "metrics"):
        value = raw.get(which)
        if value is None:
            continue
        if not isinstance(value, str):
            raise ValueError("key file is malformed")
        key = _safe_key(value)
        if key is None:
            raise ValueError("key file contains an invalid credential")
        out[which] = key
    return out


def _save_keys(path: Path, keys: dict[str, str]) -> None:
    _check_private_dir(path.parent, create=True)
    if not keys:
        sealed_json.remove(path)
        return
    payload = {"schema": 1}
    for which in ("telemetry", "metrics"):
        if keys.get(which):
            payload[which] = keys[which]
    sealed_json.save(path, payload, "the model key file", max_bytes=MAX_KEY_BYTES)


def _credential_info(which: str, cfg: dict, keys: dict[str, str],
                     discovery: dict | None = None) -> tuple[str, str]:
    """Return (key, source): source is 'file', 'env', 'cerys' or 'none'. Key never leaves the controller."""
    stored = keys.get(which)
    if stored:
        return stored, "file"
    env_name = cfg["telemetry_credential_env" if which == "telemetry" else "metrics_credential_env"]
    raw = os.environ.get(env_name, "")
    if raw:
        key = _safe_key(raw)
        if key is None:
            raise ValueError(f"{env_name} contains invalid credential characters")
        return key, "env"
    if discovery:
        key = _safe_key(discovery.get("key"))
        if key:
            return key, discovery.get("key_source") or "cerys"
    return "", "none"


# ---------------------------------------------------------------------------
# Read-only discovery of Cerys's local Strata engine config
# ---------------------------------------------------------------------------
def _read_small_file(path: Path, limit: int = 262144, *, owner_only: bool = False) -> str | None:
    try:
        if path.is_symlink():
            return None
        details = path.lstat()
        if not stat.S_ISREG(details.st_mode) or details.st_size > limit:
            return None
        if hasattr(os, "getuid") and details.st_uid != os.getuid():
            return None
        if owner_only and stat.S_IMODE(details.st_mode) & 0o077:
            return None
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None


def _cerys_settings_path() -> Path | None:
    override = os.environ.get("CERYS_SETTINGS")
    if override:
        return Path(override).expanduser()
    candidates: list[Path] = []
    app_desk = (os.environ.get("CERYS_APP_DESK_DIR") or "").strip()
    if app_desk:
        base = Path(app_desk).expanduser()
        if base.name == "desk":
            candidates.append(base.parent / "config" / "settings.toml")
        candidates.extend([base / "config" / "settings.toml",
                           base.parent / "config" / "settings.toml"])
    candidates.extend([
        ROOT / "assistant" / "config" / "settings.toml",
        ROOT / "apps" / "cerys" / "config" / "settings.toml",
    ])
    for path in candidates:
        if path.is_file():
            return path
    return None


def _read_cerys_key(path: Path) -> str:
    text = _read_small_file(path, 65536, owner_only=True)
    if text is None:
        return ""
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("STRATA_API_KEY="):
            key = _safe_key(line.split("=", 1)[1].strip())
            return key or ""
    return ""


def _slot_labels(engine: dict) -> dict[str, str]:
    labels: dict[str, str] = {}
    roots: list[Path] = []
    for key in ("pin_dir", "strata_root"):
        raw = engine.get(key)
        if isinstance(raw, str) and raw.strip():
            folder = Path(raw.strip()).expanduser()
            roots.append(folder / "install")
            if key == "pin_dir":                       # she has one copy for each Strata version, side by side
                roots += sorted(p / "install" for p in folder.parent.glob("strata-*") if p != folder and not p.is_symlink())[:16]
    for folder in roots:
        if len(labels) >= 32:
            break
        try:
            files = sorted(folder.glob("strata-*.json"))[:128]
        except OSError:
            continue
        for path in files:
            text = _read_small_file(path)
            if text is None:
                continue
            try:
                data = json.loads(text)
            except (ValueError, RecursionError):
                continue
            if not isinstance(data, dict):
                continue
            name = data.get("model_name")
            if not isinstance(name, str):
                continue
            name = _short(name, 160)
            if not name or name in labels:
                continue
            title = data.get("display_name")
            if not isinstance(title, str) or not title.strip():
                title = data.get("shape_title")
            if isinstance(title, str):
                title = _short(title, 80)
                if title:
                    labels[name] = title
    return labels


def _discovered_endpoint(raw_url: Any, port_hint: Any) -> tuple[str, str] | None:
    raw = raw_url.strip() if isinstance(raw_url, str) else ""
    if raw:
        try:
            parsed = urlsplit(raw)
        except ValueError:
            return None
        if (parsed.scheme not in ("http", "https") or not parsed.hostname
                or parsed.query or parsed.fragment or "@" in parsed.netloc):
            return None
        path = parsed.path or ""
        prefix = ""
        if path in ("", "/") or path.rstrip("/") == "/v1":
            prefix = ""
        elif path.endswith("/v1"):
            prefix = path[:-3]
        else:
            return None
        try:
            url = validate_url(f"{parsed.scheme}://{parsed.netloc}")
            prefix = validate_prefix(prefix)
        except ValueError:
            return None
        return url, prefix
    port = _int(port_hint)
    if port is not None and 0 < port <= 65535:
        try:
            return validate_url(f"http://127.0.0.1:{port}"), ""
        except ValueError:
            return None
    return None


def _saved_slots(path: Path) -> list[str | None] | None:
    """The choices made in Settings (engine_models.py writes them): three names, None for an empty slot. None when there
    is no sound file, so config/settings.toml decides, by the same rule as engine_models.load_slots."""
    text = _read_small_file(path, 65536)
    if text is None:
        return None
    try:
        rows = json.loads(text)["slots"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    if not isinstance(rows, list) or len(rows) != 3:
        return None
    return [_short(row.get("name"), 160) if isinstance(row, dict) and isinstance(row.get("name"), str)
            and isinstance(row.get("kind"), str) else None for row in rows]


def _api_model(folder: Path) -> tuple[str | None, dict[str, str]]:
    """The API model she uses now, if any, and the names of all of them (Cerys's scripts/api_models.py; never a key)."""
    def read(name: str) -> dict:
        try:
            data = json.loads(_read_small_file(folder / name) or "{}")
            return data if isinstance(data, dict) else {}
        except (ValueError, RecursionError):
            return {}
    rows = read("api-models.json").get("models")
    names = {row["id"]: _short(row.get("title"), 80) or row["id"] for row in (rows if isinstance(rows, list) else [])[:32]
             if isinstance(row, dict) and isinstance(row.get("id"), str)}
    record = read("active.json")
    active = record.get("name") if record.get("kind") == "api" else None
    return (active if active in names else None), names


def _runner_entry(folder: Path, active: str | None) -> dict | None:
    """The active model's entry, when a program on this computer runs it for her (Cerys's scripts/api_models.py checks it fully)."""
    if not active:
        return None
    try:
        rows = json.loads(_read_small_file(folder / "api-models.json") or "{}").get("models")
        row = next(r for r in rows if isinstance(r, dict) and r.get("id") == active)
        if row.get("runner") not in ("ollama", "llamacpp") or row.get("on_this_computer") is not True:
            return None
        validate_url(str(row["base_url"]).removesuffix("/v1"))      # only ever this computer
        if not all(isinstance(row.get(k), str) and row[k] for k in ("title", "model", "ref")):
            return None
        return {**row, "pictures": row.get("pictures") is True, "size_bytes": _int(row.get("size_bytes")) or 0, "context": _int(row.get("context")) or 0}
    except (ValueError, KeyError, TypeError, AttributeError, StopIteration, RecursionError):
        return None


_cerys_modules: dict[Path, Any] = {}


def _cerys_module(folder: Path, name: str) -> Any:
    """One of Cerys's own files that need nothing but the standard library, loaded by its path."""
    path = folder / f"{name}.py"
    if path not in _cerys_modules:
        spec = importlib.util.spec_from_file_location(f"cockpit_cerys_{name}", path)
        if spec is None or spec.loader is None or not path.is_file():
            raise ValueError("this Cerys is too old for that")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _cerys_modules[path] = module
    return _cerys_modules[path]


def runner_core(entry: dict, state: dict, hw: dict, rows: list[dict], now: float) -> dict:
    """The same bounded snapshot shape for a model that Ollama or llama.cpp runs. What nobody counts stays empty."""
    title = {"ollama": "Ollama", "llamacpp": "llama.cpp"}[entry["runner"]]
    speed = lambda n, ms: round(n * 1000 / ms, 1) if n and ms else None  # noqa: E731
    requests = [{
        "time": r.get("at"), "duration_s": (r.get("total_ms") or 0) / 1000 or None, "prompt_tokens": r.get("read"), "reused": r.get("reused"),
        "output_tokens": r.get("written"), "prompt_ms": r.get("read_ms"), "decode_ms": r.get("write_ms"),
        "first_engine_token_s": None if r.get("first_ms") is None else r["first_ms"] / 1000, "decode_tok_s": speed(r.get("written"), r.get("write_ms")),
    } for r in reversed(rows)]
    total = lambda k: sum(r[k] for r in rows if isinstance(r.get(k), (int, float))) if any(r.get(k) is not None for r in rows) else None  # noqa: E731
    cards = hw.get("cards") or []
    metrics = {
        "time": now, "live": {"state": "idle" if state["loaded"] else "unloaded"}, "requests": requests,
        "engine": {"model": entry["title"], "max_context": state["context"] or entry["context"] or None, "engine": title, "images": entry["pictures"]},
        "hardware": {"ram_used": hw.get("ram_used") or None, "ram_total": hw.get("ram") or None,
                     "gpus": [{"index": i, "name": c["name"], "mem_used": c["used"], "mem_total": c["total"]} for i, c in enumerate(cards)],
                     **({"gpu_mem_used": cards[0]["used"], "gpu_mem_total": cards[0]["total"]} if cards else {})},
        "hardware_static": {"gpu_name": cards[0]["name"], "gpu_count": len(cards)} if cards else {},
        "totals": {"since": rows[0].get("at") if rows else None, "requests": len(rows) or None, "prompt_tokens": total("read"), "output_tokens": total("written"),
                   "decode_ms": total("write_ms"), "prompt_ms": total("read_ms"), "reused": total("reused")},
    }
    status = {"service": title, "model": entry["title"], "loaded": state["loaded"], "cache_max_tokens": state["context"] or entry["context"] or None,
              "vision": {"enabled": entry["pictures"]}}
    core = normalize_legacy(metrics, status)
    core["source"] = "runner"
    return core


def _discover_cerys() -> dict | None:
    """Read Cerys's local settings/engine.json (read-only) to find her Strata door, key and model slots."""
    if tomllib is None:
        return None
    settings_path = _cerys_settings_path()
    if settings_path is None:
        return None
    text = _read_small_file(settings_path)
    if text is None:
        return None
    try:
        data = tomllib.loads(text)
    except Exception:  # noqa: BLE001 - malformed owner config means no discovery
        return None
    if not isinstance(data, dict):
        return None
    model = data.get("model") if isinstance(data.get("model"), dict) else {}
    engine = data.get("engine") if isinstance(data.get("engine"), dict) else {}

    key_path: Path | None = None
    key_raw = model.get("key_file")
    if isinstance(key_raw, str) and key_raw.strip():
        key_path = Path(key_raw.strip()).expanduser()
        if not key_path.is_absolute():
            key_path = settings_path.parent / key_path
    config_dir = Path(os.environ.get("CERYS_CONFIG_DIR")
                      or (Path.home() / ".config" / "cerys")).expanduser()
    engine_override = os.environ.get("CERYS_ENGINE_CONFIG")
    if engine_override:
        engine_cfg_path = Path(engine_override).expanduser()
    elif key_path is not None:
        engine_cfg_path = key_path.with_name("engine.json")
    else:
        engine_cfg_path = config_dir / "engine.json"
    engine_cfg = None
    cfg_text = _read_small_file(engine_cfg_path)
    if cfg_text is not None:
        try:
            parsed_cfg = json.loads(cfg_text)
            if isinstance(parsed_cfg, dict):
                engine_cfg = parsed_cfg
        except (ValueError, RecursionError):
            engine_cfg = None

    slots = _saved_slots(engine_cfg_path.with_name("slots.json"))
    if slots is None:
        raw_slots = engine.get("slots") if isinstance(engine.get("slots"), list) else []
        slots = []
        for item in raw_slots[:16]:
            name = _short(item, 160) if isinstance(item, str) else None
            if name and name not in slots:
                slots.append(name)
    api_active, api_names = _api_model(engine_cfg_path.parent)
    runner = _runner_entry(engine_cfg_path.parent, api_active)
    if not any(slots) and engine_cfg is None and runner is None:
        return None
    endpoint = _discovered_endpoint(runner["base_url"] if runner else model.get("base_url"), engine.get("port"))
    if endpoint is None:
        return None
    active_model = None
    if engine_cfg is not None:
        raw_active = engine_cfg.get("model_name")
        if isinstance(raw_active, str):
            active_model = _short(raw_active, 160)
    default_model = None
    if isinstance(model.get("name"), str):
        default_model = _short(model.get("name"), 160)
    key = _read_cerys_key(key_path) if key_path is not None else ""
    labels = {**_slot_labels(engine), **api_names}
    return {
        "available": True,
        "source": "cerys",
        "url": endpoint[0],
        "prefix": endpoint[1],
        "key": key,
        "key_source": "cerys" if key else "none",
        "active_model": active_model,
        "api_active": api_active,
        "runner": runner,
        "scripts": settings_path.resolve().parent.parent / "scripts",
        "default_model": default_model,
        "slots": [{"id": name, "label": labels.get(name) or name} if name else None for name in slots],
    }


def _model_slots_view(discovery: dict | None, core: dict) -> dict:
    model = core.get("model") if isinstance(core.get("model"), dict) else {}
    running = _short(model.get("id"), 160)
    if not discovery or not isinstance(discovery.get("slots"), list):
        return {"source": None, "active": None, "active_model": None,
                "running_model": running, "target_model": None, "default_model": None,
                "switching": False, "items": []}
    target = discovery.get("active_model")
    target = _short(target, 160) if isinstance(target, str) else None
    active_name = discovery.get("api_active") or target or running     # an API model leaves her engine's own model chosen
    items = []
    active_number = None
    for number, slot in enumerate(discovery.get("slots")[:16], 1):
        if not isinstance(slot, dict):
            continue
        slot_id = _short(slot.get("id"), 160)
        if not slot_id:
            continue
        label = _short(slot.get("label"), 160) or slot_id
        is_active = bool(active_name and slot_id == active_name)
        if is_active and active_number is None:
            active_number = number
        items.append({"number": number, "id": slot_id, "label": label, "active": is_active})
    return {
        "source": _short(discovery.get("source"), 40),
        "active": active_number,
        "active_model": active_name,
        "running_model": running,
        "target_model": target,
        "default_model": _short(discovery.get("default_model"), 160),
        "switching": bool(target and running and target != running),
        "items": items,
    }


# ---------------------------------------------------------------------------
# Bounded loopback HTTP client: no redirects, no proxies, 2 MiB cap
# ---------------------------------------------------------------------------
class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(request.full_url, code, "redirect refused", headers, fp)


class _Client:
    def __init__(self, cfg: dict, timeout: float):
        self.base = cfg["url"] + cfg["prefix"]
        self.timeout = timeout

    def get(self, path: str, credential: str) -> dict[str, Any]:
        if path not in ("/v1/telemetry", "/metrics", "/v1/status"):
            raise FetchError("disconnected", "endpoint is not part of the read-only telemetry contract")
        headers = {"Accept": "application/json", "User-Agent": "Cerys-Desktop/0.1"}
        if credential:
            headers["Authorization"] = "Bearer " + credential
        request = urllib.request.Request(self.base + path, headers=headers, method="GET")
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect())
        try:
            with opener.open(request, timeout=self.timeout) as response:
                content_type = response.headers.get("Content-Type", "")
                media = content_type.split(";", 1)[0].strip().lower()
                if not (media == "application/json" or media.endswith("+json")):
                    raise FetchError("content_type", "server did not return JSON telemetry")
                length = response.headers.get("Content-Length")
                if length:
                    try:
                        if int(length) > MAX_BODY:
                            raise FetchError("too_large", "telemetry response exceeds the 2 MiB limit")
                    except ValueError:
                        pass
                try:
                    body = response.read(MAX_BODY + 1)
                except (TimeoutError, socket.timeout) as exc:
                    raise FetchError("timeout", "Strata server timed out") from exc
                except (OSError, http.client.HTTPException) as exc:
                    raise FetchError("disconnected", "cannot reach Strata server") from exc
        except FetchError:
            raise
        except urllib.error.HTTPError as exc:
            code = exc.code
            try:
                exc.close()
            except Exception:  # noqa: BLE001
                pass
            if code in (301, 302, 303, 307, 308):
                raise FetchError("redirect", "telemetry endpoint redirected; use the final server root", code) from exc
            if code in (401, 403):
                raise FetchError("auth", "telemetry authentication or permission failed", code) from exc
            if code == 404:
                raise FetchError("not_found", "telemetry endpoint not found", code) from exc
            raise FetchError("http", f"telemetry request failed: HTTP {code}", code) from exc
        except (TimeoutError, socket.timeout) as exc:
            raise FetchError("timeout", "Strata server timed out") from exc
        except urllib.error.URLError as exc:
            reason = exc.reason
            if isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(reason).lower():
                raise FetchError("timeout", "Strata server timed out") from exc
            raise FetchError("disconnected", "cannot reach Strata server") from exc
        except (OSError, ValueError, http.client.HTTPException) as exc:
            raise FetchError("disconnected", "cannot reach Strata server") from exc
        if len(body) > MAX_BODY:
            raise FetchError("too_large", "telemetry response exceeds the 2 MiB limit")
        try:
            data = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            raise FetchError("malformed", "server returned malformed JSON telemetry") from exc
        if not isinstance(data, dict):
            raise FetchError("malformed", "server returned a non-object telemetry response")
        return data


# ---------------------------------------------------------------------------
# Normalization and sanitization (untrusted server data is bounded here)
# ---------------------------------------------------------------------------
def complete_slots(work: dict) -> list[dict] | None:
    """Return the effective slot set only when its identity and states are sound."""
    slots, effective = work.get("slots"), work.get("slots_effective")
    if (not isinstance(slots, list) or not isinstance(effective, int) or isinstance(effective, bool)
            or effective <= 0 or len(slots) != effective):
        return None
    identities: set[int] = set()
    for row in slots:
        if not isinstance(row, dict):
            return None
        index, state = row.get("slot"), row.get("state")
        if (not isinstance(index, int) or isinstance(index, bool) or not 0 <= index < effective
                or index in identities or state not in ("idle", "reading", "decoding")):
            return None
        identities.add(index)
    return slots


def _safe_activity(value: Any) -> dict:
    if not isinstance(value, dict) or type(value.get("last_seq")) is not int or value["last_seq"] < 0 \
            or not isinstance(value.get("events"), list):
        return {"available": False, "last_seq": None, "events": []}
    last_seq = value["last_seq"]
    events = []
    previous = 0
    for row in value["events"][-MAX_ACTIVITY:]:
        if not isinstance(row, dict):
            continue
        seq, at, request_id, event = (row.get(k) for k in ("seq", "at", "request_id", "event"))
        if (type(seq) is not int or seq <= previous or seq > last_seq
                or _number(at) is None or not 0 <= at <= 4_102_444_800
                or not isinstance(request_id, str) or not _REQUEST_ID.fullmatch(request_id)
                or not isinstance(event, str) or event not in _ACTIVITY_EVENTS):
            continue
        outcome = row.get("outcome")
        if outcome is not None and (not isinstance(outcome, str) or outcome not in _ACTIVITY_OUTCOMES):
            continue
        events.append({"seq": seq, "at": at, "request_id": request_id, "event": event, "outcome": outcome})
        previous = seq
    return {"available": True, "last_seq": last_seq, "events": events}


def _safe_continuity(value: Any) -> dict | None:
    if not isinstance(value, dict):
        return None
    out: dict[str, Any] = {}
    if isinstance(value.get("regressed"), bool):
        out["regressed"] = value["regressed"]
    if isinstance(value.get("restarted"), bool):
        out["restarted"] = value["restarted"]
    gap = value.get("gap")
    if isinstance(gap, dict):
        start, end = _int(gap.get("from_seq")), _int(gap.get("to_seq"))
        if start is not None and end is not None and 0 < start <= end:
            out["gap"] = {"from_seq": start, "to_seq": end}
    return out or None


def _stage_rows(value: Any) -> list[dict]:
    if not isinstance(value, list) or not _STAGE_MIN <= len(value) <= _STAGE_MAX:
        return []
    out, next_layer = [], 0
    for i, row in enumerate(value):
        if not isinstance(row, dict):
            return []
        stage, first, last = _int(row.get("stage")), _int(row.get("layer_start")), _int(row.get("layer_end"))
        ordinal, device = _int(row.get("engine_ordinal")), row.get("device_index")
        if (stage is None or first is None or last is None or ordinal is None
                or stage != i or first != next_layer or last < first or last > 65535
                or not 0 <= ordinal <= 15
                or (device is not None and (not isinstance(device, int) or isinstance(device, bool)
                                            or not 0 <= device <= 65535))):
            return []
        out.append({"stage": stage, "layer_start": first, "layer_end": last,
                    "engine_ordinal": ordinal, "device_index": device})
        next_layer = last + 1
    return out


def _selected_devices(value: Any) -> list[int]:
    if not isinstance(value, list):
        return []
    selected: list[int] = []
    for index in value[:16]:
        if type(index) is int and 0 <= index <= 65535 and index not in selected:
            selected.append(index)
    return selected


def _replica_devices(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    rows, seen_replicas, seen_devices = [], set(), set()
    for entry in value[:16]:
        if not isinstance(entry, dict):
            continue
        replica = entry.get("replica")
        raw = entry.get("devices")
        devices = _selected_devices(raw)
        if (type(replica) is not int or not 0 <= replica < 16 or replica in seen_replicas
                or not isinstance(raw, list) or not devices or len(devices) != len(raw)
                or any(device in seen_devices for device in devices)):
            continue
        rows.append({"replica": replica, "devices": devices})
        seen_replicas.add(replica)
        seen_devices.update(devices)
    return rows


def _replica_stages(value: Any, devices: list[dict]) -> list[dict]:
    if not isinstance(value, list):
        return []
    cards = {row["replica"]: set(row["devices"]) for row in devices}
    rows, seen = [], set()
    for raw in value[:16]:
        if not isinstance(raw, dict):
            continue
        replica = raw.get("replica")
        if type(replica) is not int or not 0 <= replica < 16 or replica in seen:
            continue
        seen.add(replica)
        stages = _stage_rows(raw.get("stages"))
        allowed = cards.get(replica, set())
        for stage in stages:
            if stage["device_index"] not in allowed:
                stage["device_index"] = None
        rows.append({"replica": replica, "stages": stages,
                     "resolved": bool(stages) and all(stage["device_index"] is not None for stage in stages)})
    return rows


def _batch_sample(work: dict) -> dict | None:
    windows, rows, active = (work.get(k) for k in
                             ("batch_sample_windows", "batch_sample_rows", "batch_sample_active_rows"))
    age = _number(work.get("batch_sample_age_s"))
    span = _number(work.get("batch_sample_span_s"))
    if (not all(type(v) is int for v in (windows, rows, active))
            or not 1 <= windows <= 1_000_000_000
            or not 1 <= active <= rows <= windows * 8
            or age is None or not 0 <= age <= 86_400
            or span is None or not 0 < span <= 86_400):
        return None
    return {"effective_rows_window": rows / windows,
            "batch_active_rows_window": active / windows,
            "batch_sample_windows": windows,
            "batch_sample_rows": rows,
            "batch_sample_active_rows": active,
            "batch_sample_span_s": span,
            "batch_sample_age_s": age}


def _replica_batches(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    rows, seen = [], set()
    for raw in value[:16]:
        if not isinstance(raw, dict):
            continue
        replica = raw.get("replica")
        if type(replica) is not int or not 0 <= replica < 16 or replica in seen:
            continue
        seen.add(replica)
        sample = _batch_sample(raw)
        row = {"replica": replica, "effective_rows_window": None, "batch_active_rows_window": None,
               "batch_sample_windows": None, "batch_sample_rows": None,
               "batch_sample_active_rows": None, "batch_sample_span_s": None,
               "batch_sample_age_s": None}
        if sample:
            row.update(sample)
        rows.append(row)
    return rows


def _stage_sample(work: dict, known_stages: int) -> dict | None:
    elapsed = work.get("stage_sample_elapsed_us")
    busy = work.get("stage_in_flight_us")
    age = _number(work.get("stage_sample_age_s"))
    if (type(elapsed) is not int or not 1 <= elapsed <= 86_400_000_000
            or not isinstance(busy, list) or not 2 <= len(busy) <= 16
            or (known_stages and len(busy) != known_stages)
            or age is None or not 0 <= age <= 86_400
            or any(type(v) is not int or not 0 <= v <= elapsed for v in busy)):
        return None
    return {"stage_in_flight": [
                {"stage": i, "percent": round(100.0 * value / elapsed, 1),
                 "in_flight_ms": round(value / 1000.0, 3)}
                for i, value in enumerate(busy)],
            "stage_sample_span_s": elapsed / 1_000_000.0,
            "stage_sample_age_s": age}


def _replica_stage_samples(value: Any, replica_stages: list[dict]) -> list[dict]:
    if not isinstance(value, list):
        return []
    counts = {row["replica"]: len(row["stages"]) for row in replica_stages}
    rows, seen = [], set()
    for raw in value[:16]:
        if not isinstance(raw, dict):
            continue
        replica = raw.get("replica")
        if type(replica) is not int or not 0 <= replica < 16 or replica in seen:
            continue
        seen.add(replica)
        sample = _stage_sample(raw, counts.get(replica, 0))
        row = {"replica": replica, "stage_in_flight": [], "stage_sample_span_s": None,
               "stage_sample_age_s": None}
        if sample:
            row.update(sample)
        rows.append(row)
    return rows


def _slots(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    out = []
    for item in value[:MAX_SLOTS]:
        if not isinstance(item, dict):
            continue
        row = {
            "slot": _number(item.get("slot")), "group": _number(item.get("group")),
            "replica": item.get("replica") if type(item.get("replica")) is int
            and 0 <= item.get("replica") < 16 else None,
            "request_id": _short(item.get("request_id"), 64),
            "state": _short(item.get("state"), 24),
            "held_tokens": _number(item.get("held_tokens")),
            "prompt_tokens": _number(item.get("prompt_tokens")),
            "prompt_read": _number(item.get("prompt_read")),
            "generated": _number(item.get("generated")),
            "elapsed_s": _number(item.get("elapsed_s")),
            "tok_s": _number(item.get("tok_s")),
        }
        out.append(row)
    return out


def _live_requests(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    out = []
    for item in value[:MAX_REQUESTS]:
        if not isinstance(item, dict):
            continue
        row = {
            "id": _short(item.get("id"), 64), "state": _short(item.get("state"), 24),
            "queued_at": _number(item.get("queued_at")), "admitted_at": _number(item.get("admitted_at")),
            "slot": _number(item.get("slot")), "group": _number(item.get("group")),
            "replica": item.get("replica") if type(item.get("replica")) is int
            and 0 <= item.get("replica") < 16 else None,
            "prompt_tokens": _number(item.get("prompt_tokens")),
            "prompt_read": _number(item.get("prompt_read")),
            "generated": _number(item.get("generated")),
            "first_engine_token_s": _number(item.get("first_engine_token_s")),
        }
        out.append(row)
    return out


def _recent_requests(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    out = []
    for item in value[:MAX_REQUESTS]:
        if not isinstance(item, dict):
            continue
        raw_error = item.get("error")
        if raw_error is None:
            error = False if "error" in item else None
        else:
            error = bool(raw_error)
        out.append({
            "id": _short(item.get("id"), 64),
            "time": _number(item.get("time")), "duration_s": _number(item.get("duration_s")),
            "finish": _short(item.get("finish"), 32),
            "finish_reason": _short(item.get("finish_reason"), 32),
            "prompt_tokens": _number(item.get("prompt_tokens")),
            "reused": _number(item.get("reused")),
            "output_tokens": _number(item.get("output_tokens")),
            "prompt_ms": _number(item.get("prompt_ms")),
            "decode_ms": _number(item.get("decode_ms")),
            "first_engine_token_s": _number(item.get("first_engine_token_s")),
            "error": error,
            "decode_tok_s": _number(item.get("decode_tok_s")),
            "hit_rate": _number(item.get("hit_rate")),
            "pcie_share": _number(item.get("pcie_share")),
        })
    return out


def _devices(value: Any) -> list[dict]:
    if not isinstance(value, list):
        return []
    out = []
    for item in value[:MAX_DEVICES]:
        if not isinstance(item, dict):
            continue
        index = item.get("index")
        out.append({
            "index": index if type(index) is int and 0 <= index <= 65535 else None,
            "name": _short(item.get("name"), MAX_STRING),
            "mem_used": _number(item.get("mem_used")), "mem_total": _number(item.get("mem_total")),
            "util": _number(item.get("util")), "temp": _number(item.get("temp")),
            "power": _number(item.get("power")), "power_limit": _number(item.get("power_limit")),
            "pcie_gen": _number(item.get("pcie_gen")), "pcie_gen_max": _number(item.get("pcie_gen_max")),
            "pcie_width": _number(item.get("pcie_width")), "pcie_width_max": _number(item.get("pcie_width_max")),
            "pcie_rx_mb": _number(item.get("pcie_rx_mb")), "pcie_tx_mb": _number(item.get("pcie_tx_mb")),
            "pcie_own_gen": _number(item.get("pcie_own_gen")),
            "pcie_path": _short(item.get("pcie_path"), 24),
        })
    return out


def _history(raw: dict) -> dict:
    source = _obj(raw.get("history"))
    out: dict[str, Any] = {}
    for key in _HISTORY_KEYS:
        series = source.get(key)
        if not isinstance(series, list):
            out[key] = []
            continue
        out[key] = [_number(v) for v in series[-HISTORY_LIMIT:]]
    return out


def _series_div(series: Any, divisor: float) -> list[float | None]:
    if not isinstance(series, list):
        return []
    out: list[float | None] = []
    for value in series[-HISTORY_LIMIT:]:
        n = _number(value)
        if n is None:
            out.append(None)
        else:
            q = n / divisor
            out.append(round(q, 3) if math.isfinite(q) else None)
    return out


def _work_defaults() -> dict:
    return {
        "slots_requested": None, "slots_effective": None, "active": None, "occupied_slots": None,
        "queued": None, "waiting": None, "outside_slots": None, "groups": None,
        "requests_omitted": None, "max_queue": None, "admission_limit": None,
        "admission_reserved": None, "admission_rejected": None, "oldest_queue_s": None,
        "queue_timeout_s": None, "queue_timeouts": None, "client_disconnect_cancels": None,
        "effective_rows_window": None, "batch_active_rows_window": None,
        "batch_sample_windows": None, "batch_sample_rows": None, "batch_sample_active_rows": None,
        "batch_sample_span_s": None, "batch_sample_age_s": None,
        "stage_in_flight": [], "stage_sample_span_s": None, "stage_sample_age_s": None,
        "replica_batches": [], "replica_stage_samples": [], "slots": [], "requests": [],
        "group_occupancy": None,
    }


def _rates_defaults() -> dict:
    return {"answer_tok_s": None, "answer_window_s": None, "prefill_tok_s": None,
            "aggregate_output_tok_s": None, "aggregate_window_s": None,
            "output_tokens_server_counter": None}


def _model_defaults() -> dict:
    return {"id": None, "loaded": None, "context": None, "vision": None}


def _instance_defaults() -> dict:
    return {"id": None, "boot_time": None, "server": None, "state": None}


def _live_defaults() -> dict:
    return {"state": None, "queued": None, "phase": None, "prompt_tokens": None,
            "prompt_read": None, "prompt_total": None, "generated": None, "max_tokens": None,
            "elapsed_s": None, "tok_s": None, "tok_s_mean": None, "prefill_tok_s_mean": None,
            "reused": None, "tok_s_window_s": None}


def _engine_defaults() -> dict:
    return {
        "model": None, "max_context": None, "version": None, "engine": None, "gen": None,
        "images": None, "expert_slots": None, "experts": None, "expert_cache_mib": None,
        "expert_cache_full_mib": None, "vram_free_mib": None, "kv": None, "kv_resident": None,
        "vram_elastic": None, "vram": {}, "tier": None, "ling32": None,
    }


def _hardware_defaults() -> dict:
    return {
        "gpu_name": None, "gpu_note": None, "gpu_count": None, "gpu_vram_total_mib": None,
        "gpu_util": None, "gpu_mem_used": None, "gpu_mem_total": None, "gpu_temp": None,
        "gpu_power": None, "gpu_power_limit": None, "gpu_pcie_gen": None,
        "gpu_pcie_gen_max": None, "gpu_pcie_width": None, "gpu_pcie_width_max": None,
        "gpu_pcie_rx_mb": None, "gpu_pcie_tx_mb": None, "cpu_name": None, "cpu_pct": None,
        "cores": None, "threads": None, "sockets": None, "numa_nodes": None,
        "disk_read_mb": None, "disk_write_mb": None, "ram_used": None, "ram_total": None,
        "psutil": None,
    }


def _totals_defaults() -> dict:
    return {"since": None, "requests": None, "prompt_tokens": None, "output_tokens": None,
            "decode_ms": None, "prompt_ms": None, "reused": None,
            "drafts_offered": None, "drafts_accepted": None}


def _topology_defaults() -> dict:
    return {"mode": None, "configured_split": None, "selected_devices": [],
            "replica_devices": [], "replica_stages": [], "resolved": False, "stages": [],
            "source": None}


def _quality_defaults() -> dict:
    return {
        "telemetry": "available", "metrics": "unavailable", "details": "unavailable",
        "metrics_error": None, "request_correlation": None, "per_device": None,
        "batch_window_rows": "unavailable", "batch_window_source": None,
        "stage_in_flight": "unavailable", "stage_in_flight_source": None,
        "replica_stage_in_flight": "unavailable", "replica_stage_in_flight_source": None,
        "placement": "unavailable",
    }


def _empty_core(source: str | None = None, sampled_at: Any = None) -> dict:
    quality = _quality_defaults()
    quality["telemetry"] = "unavailable"
    return {
        "schema_version": SCHEMA_VERSION,
        "source": _short(source, 80) if source is not None else None,
        "sampled_at": _number(sampled_at),
        "instance": _instance_defaults(),
        "model": _model_defaults(),
        "work": _work_defaults(),
        "rates": _rates_defaults(),
        "topology": _topology_defaults(),
        "devices": [],
        "ram": {"used": None, "total": None},
        "recent": [],
        "totals": _totals_defaults(),
        "activity": {"available": False, "last_seq": None, "events": []},
        "activity_continuity": None,
        "quality": quality,
        "engine": _engine_defaults(),
        "hardware": _hardware_defaults(),
        "history": _history({}),
        "live": _live_defaults(),
    }


def _sanitize_ling32(raw: Any) -> dict | None:
    if not isinstance(raw, dict):
        return None
    experts = _obj(raw.get("experts"))
    mtp = _obj(raw.get("mtp"))
    last = _obj(raw.get("last_request"))
    out = {
        "tier": _short(raw.get("tier"), 40),
        "experts": {key: _number(experts.get(key)) for key in
                    ("vram_ranks", "ram_ranks", "ssd_ranks", "dyn_slots")},
        "lookahead_k": _number(raw.get("lookahead_k")),
        "prefetch": _bool(raw.get("prefetch")),
        "turbo_ssd": _bool(raw.get("turbo_ssd")),
        "spec": _short(raw.get("spec"), 40),
        "h2d_gbps": _number(raw.get("h2d_gbps")),
        "images": _bool(raw.get("images")),
        "vision": _short(raw.get("vision"), 40) if isinstance(raw.get("vision"), str) else None,
        "mtp": {
            "on": _bool(mtp.get("on")), "acceptance": _number(mtp.get("acceptance")),
            "tokens_per_verify": _number(mtp.get("tokens_per_verify")),
            "k": _number(mtp.get("k")), "drafts_accepted_total": _number(mtp.get("drafts_accepted_total")),
            "drafts_offered_total": _number(mtp.get("drafts_offered_total")),
            "acceptance_total": _number(mtp.get("acceptance_total")),
            "mode": _short(mtp.get("mode"), 20) if isinstance(mtp.get("mode"), str) else None,
            "line": _short(mtp.get("line"), 160) if isinstance(mtp.get("line"), str) else None,
        },
        "last_request": {
            "lookahead_hit_rate": _number(last.get("lookahead_hit_rate")),
            "expert_hits": _number(last.get("expert_hits")),
            "expert_lookups": _number(last.get("expert_lookups")),
            "expert_hit_rate": _number(last.get("expert_hit_rate")),
            "h2d_mb_per_tok": _number(last.get("h2d_mb_per_tok")),
            "ssd_mb_per_tok": _number(last.get("ssd_mb_per_tok")),
            "decode_tok_s": _number(last.get("decode_tok_s")),
            "prefill_tok_s": _number(last.get("prefill_tok_s")),
            "spec_accept": _number(last.get("spec_accept")),
            "tokens_per_verify": _number(last.get("tokens_per_verify")),
        },
    }
    return out


def _scalar_map(value: Any, limit: int = 32) -> dict:
    if not isinstance(value, dict):
        return {}
    out: dict[str, Any] = {}
    for key in list(value)[:limit]:
        if not isinstance(key, str) or not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", key):
            continue
        raw = value.get(key)
        if isinstance(raw, bool):
            out[key] = raw
        else:
            number = _number(raw)
            if number is not None:
                out[key] = number
    return out


def _engine_from_metrics(raw: dict) -> dict:
    engine = _obj(raw.get("engine"))
    out = _engine_defaults()
    out.update({
        "model": _short(engine.get("model")),
        "max_context": _number(engine.get("max_context")),
        "version": _short(engine.get("version"), 80),
        "engine": _short(engine.get("engine"), 80),
        "gen": _number(engine.get("gen")),
        "images": _bool(engine.get("images")),
        "expert_slots": _number(engine.get("expert_slots")),
        "experts": _number(engine.get("experts")) if not isinstance(engine.get("experts"), dict) else None,
        "expert_cache_mib": _number(engine.get("expert_cache_mib")),
        "expert_cache_full_mib": _number(engine.get("expert_cache_full_mib")),
        "vram_free_mib": _number(engine.get("vram_free_mib")),
        "kv": _short(engine.get("kv"), 40) if isinstance(engine.get("kv"), str) else None,
        "kv_resident": _number(engine.get("kv_resident")),
        "vram_elastic": _bool(engine.get("vram_elastic")),
        "vram": _scalar_map(engine.get("vram")),
        "tier": _short(engine.get("tier"), 40) if isinstance(engine.get("tier"), str) else None,
        "ling32": _sanitize_ling32(engine.get("ling32")),
    })
    if out["ling32"] and out["tier"] is None:
        out["tier"] = out["ling32"].get("tier")
    return out


def _hardware_from_metrics(raw: dict) -> dict:
    hw, static = _obj(raw.get("hardware")), _obj(raw.get("hardware_static"))
    out = _hardware_defaults()
    out.update({
        "gpu_name": _short(static.get("gpu_name")),
        "gpu_note": _short(static.get("gpu_note"), 160) if isinstance(static.get("gpu_note"), str) else None,
        "gpu_count": _number(static.get("gpu_count")),
        "gpu_vram_total_mib": _number(static.get("gpu_vram_total_mib")),
        "gpu_util": _number(hw.get("gpu_util")),
        "gpu_mem_used": _number(hw.get("gpu_mem_used")),
        "gpu_mem_total": _number(hw.get("gpu_mem_total")),
        "gpu_temp": _number(hw.get("gpu_temp")),
        "gpu_power": _number(hw.get("gpu_power")),
        "gpu_power_limit": _number(hw.get("gpu_power_limit")),
        "gpu_pcie_gen": _number(hw.get("gpu_pcie_gen")),
        "gpu_pcie_gen_max": _number(hw.get("gpu_pcie_gen_max")),
        "gpu_pcie_width": _number(hw.get("gpu_pcie_width")),
        "gpu_pcie_width_max": _number(hw.get("gpu_pcie_width_max")),
        "gpu_pcie_rx_mb": _number(hw.get("gpu_pcie_rx_mb")),
        "gpu_pcie_tx_mb": _number(hw.get("gpu_pcie_tx_mb")),
        "cpu_name": _short(static.get("cpu_name")),
        "cpu_pct": _number(hw.get("cpu_pct") if hw.get("cpu_pct") is not None else hw.get("cpu")),
        "cores": _number(static.get("cores")), "threads": _number(static.get("threads")),
        "sockets": _number(static.get("sockets")), "numa_nodes": _number(static.get("numa_nodes")),
        "disk_read_mb": _number(hw.get("disk_read_mb")),
        "disk_write_mb": _number(hw.get("disk_write_mb")),
        "ram_used": _number(hw.get("ram_used")), "ram_total": _number(hw.get("ram_total")),
        "psutil": _bool(static.get("psutil")),
    })
    return out


def _devices_from_metrics(raw: dict) -> list[dict]:
    hw, static = _obj(raw.get("hardware")), _obj(raw.get("hardware_static"))
    raw_gpus = hw.get("gpus") if isinstance(hw.get("gpus"), list) else []
    devices = _devices(raw_gpus)
    if not devices and static.get("gpu_count") == 1 and static.get("gpu_name"):
        devices = _devices([{
            "index": 0, "name": static.get("gpu_name"),
            "mem_used": hw.get("gpu_mem_used"), "mem_total": hw.get("gpu_mem_total"),
            "util": hw.get("gpu_util"), "temp": hw.get("gpu_temp"),
            "power": hw.get("gpu_power"), "power_limit": hw.get("gpu_power_limit"),
            "pcie_gen": hw.get("gpu_pcie_gen"), "pcie_gen_max": hw.get("gpu_pcie_gen_max"),
            "pcie_width": hw.get("gpu_pcie_width"), "pcie_width_max": hw.get("gpu_pcie_width_max"),
        }])
    return devices


def _live_from_metrics(raw: dict, engine_raw: dict) -> dict:
    live = _obj(raw.get("live"))
    out = _live_defaults()
    raw_state = live.get("state")
    state = raw_state if isinstance(raw_state, str) and raw_state in (
        "idle", "reading", "generating", "queued", "error", "unloaded") else None
    if engine_raw.get("error"):
        state = "error"
    out.update({
        "state": state, "queued": _number(live.get("queued")),
        "phase": _short(live.get("phase"), 40),
        "prompt_tokens": _number(live.get("prompt_tokens")),
        "prompt_read": _number(live.get("prompt_read")),
        "prompt_total": _number(live.get("prompt_total")),
        "generated": _number(live.get("generated")),
        "max_tokens": _number(live.get("max_tokens")),
        "elapsed_s": _number(live.get("elapsed_s")),
        "tok_s": _number(live.get("tok_s")),
        "tok_s_mean": _number(live.get("tok_s_mean")),
        "prefill_tok_s_mean": _number(live.get("prefill_tok_s_mean")),
        "reused": _number(live.get("reused")),
        "tok_s_window_s": _number(live.get("tok_s_window_s")),
    })
    return out


def _totals_from_metrics(raw: dict) -> dict:
    totals = _obj(raw.get("totals"))
    out = _totals_defaults()
    for key in out:
        out[key] = _number(totals.get(key))
    return out


def _rates_from_metrics(raw: dict) -> dict:
    rates = _obj(raw.get("rates"))
    out = _rates_defaults()
    for key in out:
        out[key] = _number(rates.get(key))
    return out


def _rates_from_telemetry(raw: dict) -> dict:
    rates = _obj(raw.get("rates"))
    out = _rates_defaults()
    for key in out:
        out[key] = _number(rates.get(key))
    return out


def _work_from_telemetry(raw: dict, topology: dict) -> dict:
    work = _obj(raw.get("work"))
    out = _work_defaults()
    for key in ("slots_requested", "slots_effective", "active", "queued", "waiting",
                "outside_slots", "groups", "requests_omitted", "max_queue", "admission_limit",
                "admission_reserved", "admission_rejected", "oldest_queue_s", "queue_timeout_s",
                "queue_timeouts", "client_disconnect_cancels"):
        out[key] = _number(work.get(key))
    safe_slots = _slots(work.get("slots"))
    safe_requests = _live_requests(work.get("requests"))
    batch = _batch_sample(work)
    replica_batches = _replica_batches(work.get("replica_batches"))
    replica_stages = topology.get("replica_stages") or []
    replica_mode = (str(topology.get("mode") or "").startswith("replicas")
                    or bool(replica_batches) or bool(replica_stages))
    if replica_mode:
        batch = None
    stage_sample = None if replica_mode else _stage_sample(work, len(topology.get("stages") or []))
    replica_stage_samples = (_replica_stage_samples(work.get("replica_stage_samples"), replica_stages)
                             if replica_mode else [])
    reported_slots = complete_slots({"slots": safe_slots,
                                     "slots_effective": out["slots_effective"]})
    out.update({
        "slots": safe_slots, "requests": safe_requests,
        "occupied_slots": (sum(row["state"] != "idle" for row in reported_slots)
                           if reported_slots is not None else None),
        "replica_batches": replica_batches,
        "replica_stage_samples": replica_stage_samples,
    })
    if batch:
        out.update(batch)
    if stage_sample:
        out.update(stage_sample)
    out["group_occupancy"] = _group_occupancy(out)
    return out


def _topology_from_telemetry(raw: dict) -> dict:
    topology = _obj(raw.get("topology"))
    out = _topology_defaults()
    out.update({
        "mode": _short(topology.get("mode"), 80),
        "configured_split": _short(topology.get("configured_split"), 80),
        "selected_devices": _selected_devices(topology.get("selected_devices")),
        "source": _short(topology.get("source"), 40),
    })
    stages = _stage_rows(topology.get("stages"))
    replica_devices = _replica_devices(topology.get("replica_devices"))
    replica_stages = _replica_stages(topology.get("replica_stages"), replica_devices)
    replica_mode = (str(topology.get("mode") or "").startswith("replicas")
                    or bool(replica_stages))
    if replica_mode:
        stages = []
    out["stages"] = stages
    out["replica_devices"] = replica_devices
    out["replica_stages"] = replica_stages
    out["resolved"] = topology.get("resolved") is True and bool(stages) and all(
        row["device_index"] is not None for row in stages)
    return out


def _group_occupancy(work: dict) -> list[dict] | None:
    slots = complete_slots(work)
    if slots is None:
        return None
    groups: dict[int, list[int]] = {}
    reported_count = work.get("groups")
    for row in slots:
        group = row.get("group")
        if (not isinstance(group, int) or isinstance(group, bool) or group < 0
                or (isinstance(reported_count, int) and not isinstance(reported_count, bool)
                    and reported_count > 0 and group >= reported_count)):
            return None
        busy, total = groups.get(group, [0, 0])
        groups[group] = [busy + (row["state"] != "idle"), total + 1]
    return [{"group": group, "busy": busy, "total": total}
            for group, (busy, total) in sorted(groups.items())]


def sanitize_telemetry(raw: dict[str, Any]) -> dict[str, Any]:
    """Accept only bounded, privacy-safe v1 telemetry fields."""
    instance, model = _obj(raw.get("instance")), _obj(raw.get("model"))
    quality, totals = _obj(raw.get("quality")), _obj(raw.get("totals"))
    core = _empty_core("server-v1", raw.get("sampled_at"))
    core["source"] = _short(raw.get("source"), 80)
    core["instance"] = {
        "id": _short(instance.get("id"), 64),
        "boot_time": _number(instance.get("boot_time")),
        "server": _short(instance.get("server")),
        "state": instance.get("state") if instance.get("state") in ("ready", "draining") else None,
    }
    core["model"] = {
        "id": _short(model.get("id")),
        "loaded": _bool(model.get("loaded")),
        "context": _number(model.get("context")),
        "vision": _bool(model.get("vision")),
    }
    topology = _topology_from_telemetry(raw)
    work = _work_from_telemetry(raw, topology)
    replica_mode = (str(topology.get("mode") or "").startswith("replicas")
                    or bool(work.get("replica_batches")) or bool(topology.get("replica_stages")))
    if replica_mode:
        topology = {**topology, "stages": [], "resolved": False}
    core["work"] = work
    core["topology"] = topology
    core["rates"] = _rates_from_telemetry(raw)
    core["devices"] = _devices(raw.get("devices"))
    ram = _obj(raw.get("ram"))
    core["ram"] = {"used": _number(ram.get("used")), "total": _number(ram.get("total"))}
    core["recent"] = _recent_requests(raw.get("recent"))
    core["totals"] = _totals_from_metrics({"totals": totals})
    core["activity"] = _safe_activity(raw.get("activity"))
    core["activity_continuity"] = _safe_continuity(raw.get("activity_continuity"))
    quality_raw = quality
    core["quality"].update({
        "telemetry": "unavailable" if raw.get("source") == "status-only" else "available",
        "request_correlation": _short(quality_raw.get("request_correlation"), 40),
        "per_device": _short(quality_raw.get("per_device"), 40),
        "batch_window_rows": _short(quality_raw.get("batch_window_rows"), 40) or "unavailable",
        "batch_window_source": _short(quality_raw.get("batch_window_source"), 40),
        "stage_in_flight": _short(quality_raw.get("stage_in_flight"), 40) or "unavailable",
        "stage_in_flight_source": _short(quality_raw.get("stage_in_flight_source"), 40),
        "replica_stage_in_flight": (_short(quality_raw.get("replica_stage_in_flight"), 40)
                                    or "unavailable"),
        "replica_stage_in_flight_source": _short(quality_raw.get("replica_stage_in_flight_source"), 40),
        "placement": _short(quality_raw.get("placement"), 40) or "unavailable",
    })
    # Keep the quality flags honest if the fields were present but the samples invalid.
    core["quality"]["batch_window_rows"] = (
        "measured" if core["work"].get("effective_rows_window") is not None else "unavailable")
    core["quality"]["batch_window_source"] = (
        "engine_bstat" if core["work"].get("effective_rows_window") is not None else None)
    core["quality"]["stage_in_flight"] = (
        "measured_host_span" if core["work"].get("stage_in_flight") else "unavailable")
    core["quality"]["stage_in_flight_source"] = (
        "engine_pstat_host_span" if core["work"].get("stage_in_flight") else None)
    core["quality"]["replica_stage_in_flight"] = (
        "measured_host_span" if any(row.get("stage_in_flight")
                                    for row in core["work"].get("replica_stage_samples") or [])
        else "unavailable")
    core["quality"]["replica_stage_in_flight_source"] = (
        "engine_pstat_host_span" if core["quality"]["replica_stage_in_flight"] == "measured_host_span"
        else None)
    core["quality"]["placement"] = ("reported" if topology.get("resolved") else
                                    "partial" if topology.get("stages") else "unavailable")
    return core


def normalize_legacy(metrics: dict[str, Any], status: dict[str, Any]) -> dict[str, Any]:
    """Adapt /metrics + /v1/status into the same bounded snapshot shape."""
    live, engine_raw = _obj(metrics.get("live")), _obj(metrics.get("engine"))
    hw, static = _obj(metrics.get("hardware")), _obj(metrics.get("hardware_static"))
    concurrency = _obj(status.get("concurrency"))
    core = _empty_core("legacy-adapter", metrics.get("time"))
    core["instance"] = {
        "id": None, "boot_time": _number(status.get("started")),
        "server": _short(status.get("service")), "state": None,
    }
    vision = _obj(status.get("vision")).get("enabled")
    core["model"] = {
        "id": _short(status.get("model")),
        "loaded": _bool(status.get("loaded")),
        "context": _number(status.get("cache_max_tokens")),
        "vision": _bool(vision),
    }
    slots = _slots(live.get("slots"))
    effective = _number(concurrency.get("serving"))
    work = _work_defaults()
    raw_state = live.get("state")
    if "running" in live:
        active = _number(live.get("running"))
    elif raw_state in ("reading", "generating"):
        active = 1
    elif raw_state in ("idle", "unloaded"):
        active = 0
    else:
        active = None
    work.update({
        "slots_requested": _number(concurrency.get("requested")),
        "slots_effective": effective,
        "active": active,
        "queued": _number(live.get("queued")),
        "waiting": _number(live.get("waiting")),
        "outside_slots": _number(live.get("outside_slots")),
        "groups": _number(engine_raw.get("batch_groups")),
        "slots": slots,
        "requests": [],
        "occupied_slots": None,
    })
    reported = complete_slots({"slots": slots, "slots_effective": effective})
    if reported is not None:
        work["occupied_slots"] = sum(row["state"] != "idle" for row in reported)
    work["group_occupancy"] = _group_occupancy(work)
    core["work"] = work
    core["topology"] = _topology_defaults()
    core["rates"] = _rates_from_metrics(metrics)
    core["rates"]["answer_tok_s"] = _number(live.get("tok_s"))
    core["rates"]["answer_window_s"] = _number(live.get("tok_s_window_s"))
    core["rates"]["prefill_tok_s"] = _number(live.get("prefill_tok_s_mean"))
    core["devices"] = _devices_from_metrics(metrics)
    core["ram"] = {"used": _number(hw.get("ram_used")), "total": _number(hw.get("ram_total"))}
    core["recent"] = _recent_requests(metrics.get("requests"))
    core["totals"] = _totals_from_metrics(metrics)
    core["activity"] = {"available": False, "last_seq": None, "events": []}
    core["activity_continuity"] = None
    core["engine"] = _engine_from_metrics(metrics) if isinstance(metrics.get("engine"), dict) else _engine_defaults()
    core["hardware"] = _hardware_from_metrics(metrics)
    core["history"] = _history(metrics)
    core["live"] = _live_from_metrics(metrics, engine_raw)
    core["quality"].update({
        "telemetry": "available",
        "request_correlation": "unavailable",
        "per_device": "measured" if core["devices"] else "unavailable",
        "batch_window_rows": "unavailable", "batch_window_source": None,
        "stage_in_flight": "unavailable", "stage_in_flight_source": None,
        "replica_stage_in_flight": "unavailable", "replica_stage_in_flight_source": None,
        "placement": "unavailable",
    })
    return core


def normalize_status_only(status: dict[str, Any]) -> dict[str, Any]:
    """A reachable old server can still identify its model without /metrics."""
    concurrency = _obj(status.get("concurrency"))
    core = _empty_core("status-only", time.time())
    core["instance"] = {
        "id": None, "boot_time": _number(status.get("started")),
        "server": _short(status.get("service")), "state": None,
    }
    core["model"] = {
        "id": _short(status.get("model")),
        "loaded": _bool(status.get("loaded")),
        "context": _number(status.get("cache_max_tokens")),
        "vision": _bool(_obj(status.get("vision")).get("enabled")),
    }
    core["work"]["slots_requested"] = _number(concurrency.get("requested"))
    core["work"]["slots_effective"] = _number(concurrency.get("serving"))
    core["quality"].update({"telemetry": "unavailable", "placement": "unavailable",
                            "request_correlation": "unavailable", "per_device": "unavailable",
                            "batch_window_rows": "unavailable", "stage_in_flight": "unavailable",
                            "replica_stage_in_flight": "unavailable"})
    return core


def merge_extended(core: dict, metrics: dict[str, Any]) -> dict:
    """Merge extended engine/hardware/history/live facts from /metrics into v1 telemetry."""
    out = copy.deepcopy(core)
    engine = _engine_from_metrics(metrics)
    current_engine = out.get("engine") or _engine_defaults()
    for key, value in engine.items():
        if key == "vram":
            merged = dict(value)
            merged.update({k: v for k, v in (current_engine.get("vram") or {}).items() if k not in merged})
            current_engine["vram"] = merged
        elif key == "ling32":
            if value is not None:
                current_engine["ling32"] = value
        elif current_engine.get(key) is None and value is not None:
            current_engine[key] = value
    if current_engine.get("tier") is None and current_engine.get("ling32"):
        current_engine["tier"] = current_engine["ling32"].get("tier")
    out["engine"] = current_engine

    hardware = _hardware_from_metrics(metrics)
    current_hw = out.get("hardware") or _hardware_defaults()
    for key, value in hardware.items():
        if current_hw.get(key) is None and value is not None:
            current_hw[key] = value
    out["hardware"] = current_hw

    history = _history(metrics)
    current_history = out.get("history") or _history({})
    for key in _HISTORY_KEYS:
        if not current_history.get(key) and history.get(key):
            current_history[key] = history[key]
    out["history"] = current_history

    metrics_devices = _devices_from_metrics(metrics)
    if metrics_devices:
        if not out.get("devices"):
            out["devices"] = metrics_devices
        else:
            by_index = {d.get("index"): d for d in metrics_devices if d.get("index") is not None}
            seen: set[int] = set()
            for device in out["devices"]:
                idx = device.get("index")
                extra = by_index.get(idx) if idx is not None else None
                if extra:
                    for key, value in extra.items():
                        if device.get(key) is None and value is not None:
                            device[key] = value
                    seen.add(idx)
                elif device.get("index") is None:
                    for key, value in extra.items() if extra else []:
                        if device.get(key) is None and value is not None:
                            device[key] = value
            for device in metrics_devices:
                idx = device.get("index")
                if idx is not None and idx not in seen and idx not in {
                        d.get("index") for d in out["devices"]}:
                    out["devices"].append(device)
            out["devices"] = out["devices"][:MAX_DEVICES]

    live = _live_from_metrics(metrics, _obj(metrics.get("engine")))
    current_live = out.get("live") or _live_defaults()
    for key, value in live.items():
        if current_live.get(key) is None and value is not None:
            current_live[key] = value
    out["live"] = current_live

    totals = _totals_from_metrics(metrics)
    current_totals = out.get("totals") or _totals_defaults()
    for key, value in totals.items():
        if current_totals.get(key) is None and value is not None:
            current_totals[key] = value
    out["totals"] = current_totals

    rates = _rates_from_metrics(metrics)
    current_rates = out.get("rates") or _rates_defaults()
    for key, value in rates.items():
        if current_rates.get(key) is None and value is not None:
            current_rates[key] = value
    out["rates"] = current_rates

    raw_requests = _recent_requests(metrics.get("requests"))
    if raw_requests:
        if not out.get("recent"):
            out["recent"] = raw_requests
        else:
            metrics_by_id = {r.get("id"): r for r in raw_requests if r.get("id") is not None}
            for i, row in enumerate(out["recent"]):
                extra = metrics_by_id.get(row.get("id"))
                if extra is None and i < len(raw_requests):
                    extra = raw_requests[i]
                if extra is None:
                    continue
                for key, value in extra.items():
                    if row.get(key) is None and value is not None:
                        row[key] = value
    out["quality"]["metrics"] = "available"
    out["quality"]["details"] = "available"
    return out


# ---------------------------------------------------------------------------
# Derived overview / experts facts
# ---------------------------------------------------------------------------
def request_speed(row: dict) -> float | None:
    if not isinstance(row, dict):
        return None
    direct = _number(row.get("decode_tok_s"))
    if direct is not None:
        return _round(direct, 1)
    out, ms = _number(row.get("output_tokens")), _number(row.get("decode_ms"))
    if out is None or ms is None or out < 2 or ms <= 0:
        return None
    return _round(out / (ms / 1000.0), 1)


def run_average_speed(core: dict) -> float | None:
    totals = core.get("totals") or {}
    out, ms = _number(totals.get("output_tokens")), _number(totals.get("decode_ms"))
    if out is None or ms is None or out < 2 or ms <= 0:
        return None
    return _round(out / (ms / 1000.0), 1)


def slowest_pcie_link(devices: list[dict]) -> dict | None:
    """The card whose link carries the least, all fields from that one card."""
    best = None
    for index, row in enumerate(devices):
        if not isinstance(row, dict):
            continue
        gen = _number(row.get("pcie_gen_max"))
        if gen is None:
            gen = _number(row.get("pcie_gen"))
        width = _number(row.get("pcie_width"))
        if gen not in _PCIE_LANE_GBS or width is None or width <= 0:
            continue
        rate = _PCIE_LANE_GBS[gen] * width
        if best is None or rate < best[0]:
            best = (rate, row, index)
    if best is None:
        return None
    _rate, row, index = best
    return {"card_index": row.get("index") if row.get("index") is not None else index,
            "pcie_gen": _number(row.get("pcie_gen")),
            "pcie_gen_max": _number(row.get("pcie_gen_max")),
            "pcie_width": _number(row.get("pcie_width")),
            "pcie_width_max": _number(row.get("pcie_width_max"))}


def _pcie_link(core: dict, multi: bool) -> dict:
    hw = core.get("hardware") or {}
    devices = core.get("devices") or []
    if multi:
        slow = slowest_pcie_link(devices)
        if slow is not None:
            return {**slow, "note": f"slowest of {len(devices)} cards"}
    if not multi and not any(hw.get(k) is not None for k in
                             ("gpu_pcie_gen", "gpu_pcie_gen_max", "gpu_pcie_width")):
        card = devices[0] if devices else {}
        hw_link = {"pcie_gen": card.get("pcie_gen"), "pcie_gen_max": card.get("pcie_gen_max"),
                   "pcie_width": card.get("pcie_width"), "pcie_width_max": card.get("pcie_width_max")}
    else:
        hw_link = {"pcie_gen": hw.get("gpu_pcie_gen"), "pcie_gen_max": hw.get("gpu_pcie_gen_max"),
                   "pcie_width": hw.get("gpu_pcie_width"),
                   "pcie_width_max": hw.get("gpu_pcie_width_max")}
    return {"card_index": None, **{k: _number(v) for k, v in hw_link.items()},
            "note": f"slowest of {len(devices)} cards" if multi else ""}


def _tile(key: str, label: str, value: Any, unit: str, digits: int, note: str,
          series: Any, lo: Any = None, hi: Any = None) -> dict:
    clean_series = [_number(v) for v in series[-HISTORY_LIMIT:]] if isinstance(series, list) else []
    return {"key": key, "label": label, "value": _number(value), "unit": unit,
            "digits": digits, "note": _short(note, 80) or "", "series": clean_series,
            "lo": _number(lo), "hi": _number(hi)}


def _experts_view(core: dict) -> dict:
    engine = core.get("engine") or _engine_defaults()
    ling = engine.get("ling32") or {}
    ling_experts = _obj(ling.get("experts")) if ling else {}
    slots, total = _number(engine.get("expert_slots")), _number(engine.get("experts"))
    cache_mib, full_mib = _number(engine.get("expert_cache_mib")), _number(engine.get("expert_cache_full_mib"))
    cache_gib = _round(cache_mib / 1024.0, 3) if cache_mib is not None else None
    full_gib = _round(full_mib / 1024.0, 3) if full_mib is not None else None
    return {
        "slots": slots, "total": total,
        "fraction": _ratio(slots, total) if slots is not None and total is not None and total > 0 else None,
        "cache_mib": cache_mib, "cache_full_mib": full_mib,
        "cache_gib": cache_gib, "cache_full_gib": full_gib,
        "tier": _short(ling.get("tier") if ling else engine.get("tier"), 40),
        "tiers": {key: _number(ling_experts.get(key)) for key in
                  ("vram_ranks", "ram_ranks", "ssd_ranks", "dyn_slots")} if ling else None,
        "lookahead_k": _number(ling.get("lookahead_k")) if ling else None,
        "prefetch": _bool(ling.get("prefetch")) if ling else None,
        "turbo_ssd": _bool(ling.get("turbo_ssd")) if ling else None,
        "spec": _short(ling.get("spec"), 40) if ling else None,
        "last_request": copy.deepcopy(ling.get("last_request")) if ling else None,
        "kv": {"format": _short(engine.get("kv"), 40), "resident": _number(engine.get("kv_resident"))},
        "vram_free_mib": _number(engine.get("vram_free_mib")),
        "vram": copy.deepcopy(engine.get("vram") or {}),
    }


def _memory_facts(core: dict) -> dict:
    experts = _experts_view(core)
    hw = core.get("hardware") or {}
    ram = core.get("ram") or {}
    return {
        "tier": experts.get("tier"),
        "tiers": experts.get("tiers"),
        "vram_ranks": (experts.get("tiers") or {}).get("vram_ranks"),
        "ram_ranks": (experts.get("tiers") or {}).get("ram_ranks"),
        "ssd_ranks": (experts.get("tiers") or {}).get("ssd_ranks"),
        "dyn_slots": (experts.get("tiers") or {}).get("dyn_slots"),
        "expert_slots": experts.get("slots"),
        "experts": experts.get("total"),
        "expert_cache_mib": experts.get("cache_mib"),
        "expert_cache_full_mib": experts.get("cache_full_mib"),
        "expert_cache_gib": experts.get("cache_gib"),
        "kv_format": experts.get("kv", {}).get("format"),
        "kv_resident": experts.get("kv", {}).get("resident"),
        "vram_free_mib": experts.get("vram_free_mib"),
        "vram": experts.get("vram"),
        "ram_used": ram.get("used"), "ram_total": ram.get("total"),
        "gpu_name": hw.get("gpu_name"), "gpu_note": hw.get("gpu_note"),
        "cpu_name": hw.get("cpu_name"), "cores": hw.get("cores"),
        "threads": hw.get("threads"), "sockets": hw.get("sockets"),
        "numa_nodes": hw.get("numa_nodes"),
        "lookahead_k": experts.get("lookahead_k"),
        "prefetch": experts.get("prefetch"), "turbo_ssd": experts.get("turbo_ssd"),
        "last_request": experts.get("last_request"),
    }


def _complete_live(core: dict) -> dict:
    live = core.get("live") or _live_defaults()
    work = core.get("work") or {}
    model = core.get("model") or {}
    rates = core.get("rates") or {}
    if model.get("loaded") is False:               # newer kinds of models say 4,096 until they are loaded: that isn't their window
        for part, key in ((model, "context"), (core.get("engine") or {}, "max_context")):
            if part.get(key) == 4096:
                part[key] = None
    state = live.get("state")
    if state is None:
        requests = work.get("requests") or []
        slots = work.get("slots") or []
        if model.get("loaded") is False:
            state = "unloaded"
        elif any(row.get("state") == "reading" for row in requests + slots):
            state = "reading"
        elif (any(row.get("state") in ("decoding", "generating") for row in requests + slots)
              or (_number(work.get("occupied_slots")) or 0) > 0
              or (_number(work.get("active")) or 0) > 0):
            state = "generating"
        elif (_number(work.get("queued")) or 0) > 0:
            state = "queued"
        elif model.get("loaded") is True or core.get("sampled_at") is not None:
            state = "idle"
    live["state"] = state
    if state == "reading":
        if live.get("prompt_read") is None or live.get("prompt_total") is None:
            for row in work.get("requests") or []:
                if row.get("state") == "reading":
                    if live.get("prompt_tokens") is None:
                        live["prompt_tokens"] = row.get("prompt_tokens")
                    if live.get("prompt_read") is None:
                        live["prompt_read"] = row.get("prompt_read")
                    if live.get("prompt_total") is None:
                        live["prompt_total"] = row.get("prompt_tokens")
                    break
            if live.get("prompt_read") is None or live.get("prompt_total") is None:
                for row in work.get("slots") or []:
                    if row.get("state") == "reading":
                        if live.get("prompt_tokens") is None:
                            live["prompt_tokens"] = row.get("prompt_tokens")
                        if live.get("prompt_read") is None:
                            live["prompt_read"] = row.get("prompt_read")
                        if live.get("prompt_total") is None:
                            live["prompt_total"] = row.get("prompt_tokens")
                        break
        if live.get("prefill_tok_s_mean") is None:
            live["prefill_tok_s_mean"] = rates.get("prefill_tok_s")
    elif state == "generating":
        if live.get("generated") is None:
            for row in work.get("requests") or []:
                if row.get("state") in ("decoding", "generating"):
                    live["generated"] = row.get("generated")
                    if live.get("prompt_tokens") is None:
                        live["prompt_tokens"] = row.get("prompt_tokens")
                    break
        if live.get("tok_s") is None:
            live["tok_s"] = rates.get("answer_tok_s")
        if live.get("tok_s_window_s") is None:
            live["tok_s_window_s"] = rates.get("answer_window_s")
    return live


def _build_overview(core: dict, live: dict) -> dict:
    model = core.get("model") or {}
    work = core.get("work") or {}
    rates = core.get("rates") or {}
    totals = core.get("totals") or {}
    hw = core.get("hardware") or {}
    history = core.get("history") or {}
    recent = core.get("recent") or []
    devices = core.get("devices") or []
    experts = _experts_view(core)

    state_raw = live.get("state")
    if state_raw == "error":
        state = "Error"
    elif state_raw == "reading":
        state = "Reading"
    elif state_raw == "generating":
        state = "Generating"
    elif state_raw == "queued" or ((_number(live.get("queued")) or 0) > 0
                                   and state_raw not in ("reading", "generating")):
        state = "Queued"
    else:
        state = "Idle"
    active = state in ("Reading", "Generating")
    done = total = None
    if state == "Reading":
        done, total = _number(live.get("prompt_read")), _number(live.get("prompt_total"))
    elif state == "Generating":
        done, total = _number(live.get("generated")), _number(live.get("max_tokens"))
    progress_frac = _ratio(done, total) if done is not None and total else None

    max_ctx = _number(model.get("context"))
    if max_ctx is None:
        max_ctx = _number((core.get("engine") or {}).get("max_context"))
    used_ctx = None
    prompt_live, generated_live = _number(live.get("prompt_tokens")), _number(live.get("generated"))
    if active and prompt_live is not None and generated_live is not None:
        used_ctx = prompt_live + generated_live
    elif recent:
        last = recent[0]
        pt, ot = _number(last.get("prompt_tokens")), _number(last.get("output_tokens"))
        if pt is not None and ot is not None:
            used_ctx = pt + ot
    ctx_frac = _ratio(used_ctx, max_ctx) if used_ctx is not None and max_ctx and max_ctx > 0 else None

    history_tok = history.get("tok_s") or []
    history_prefill = history.get("prefill_tok_s_mean") or []
    if state == "Generating" and live.get("tok_s") is not None:
        speed_val, speed_note = _number(live.get("tok_s")), "now"
        speed_series = history_tok
    elif state == "Reading" and live.get("prefill_tok_s_mean") is not None:
        speed_val, speed_note = _number(live.get("prefill_tok_s_mean")), "reading the prompt"
        speed_series = history_prefill or history_tok
    else:
        avg = run_average_speed(core)
        if avg is not None:
            speed_val, speed_note = avg, "average of the run"
        elif recent:
            last_speed = request_speed(recent[0])
            speed_val, speed_note = last_speed, ("last request" if last_speed is not None else "")
        else:
            speed_val, speed_note = None, ""
        speed_series = history_tok

    multi = len(devices) >= 2
    if multi:
        gpu_util = _most([d.get("util") for d in devices])
        gpu_used = _sum_present([d.get("mem_used") for d in devices])
        gpu_total = _sum_present([d.get("mem_total") for d in devices])
        gpu_temp = _most([d.get("temp") for d in devices])
        gpu_power = _sum_present([d.get("power") for d in devices])
        gpu_limit = _sum_present([d.get("power_limit") for d in devices])
        gpu_note = f"busiest of {len(devices)} cards"
        temp_note = "hottest card"
        power_note = (f"{len(devices)} cards · limit {gpu_limit:.0f} W" if isinstance(gpu_limit, (int, float))
                      else f"{len(devices)} cards")
    else:
        card = devices[0] if devices else {}
        gpu_util = hw.get("gpu_util") if hw.get("gpu_util") is not None else card.get("util")
        gpu_used = hw.get("gpu_mem_used") if hw.get("gpu_mem_used") is not None else card.get("mem_used")
        gpu_total = hw.get("gpu_mem_total") if hw.get("gpu_mem_total") is not None else card.get("mem_total")
        if gpu_total is None:
            total_mib = _number(hw.get("gpu_vram_total_mib"))
            gpu_total = total_mib * 1024 * 1024 if total_mib is not None else None
        gpu_temp = hw.get("gpu_temp") if hw.get("gpu_temp") is not None else card.get("temp")
        gpu_power = hw.get("gpu_power") if hw.get("gpu_power") is not None else card.get("power")
        gpu_limit = hw.get("gpu_power_limit") if hw.get("gpu_power_limit") is not None else card.get("power_limit")
        gpu_name = _short(hw.get("gpu_name") or card.get("name"), 80)
        gpu_note = gpu_name or ""
        temp_note = ""
        power_note = (f"of {gpu_limit:.0f} W limit" if isinstance(gpu_limit, (int, float)) else "")

    gpu_used_gib, gpu_total_gib = _gib(gpu_used), _gib(gpu_total)
    vram_frac = _ratio(gpu_used_gib, gpu_total_gib) if gpu_used_gib is not None and gpu_total_gib else None
    vram_series = _series_div(history.get("gpu_mem_used") or [], GIB)
    pcie = _pcie_link(core, multi)
    pcie_gen = pcie.get("pcie_gen") or pcie.get("pcie_gen_max")
    pcie_gen_max = pcie.get("pcie_gen_max")
    pcie_note = pcie.get("note") or ""
    if pcie_gen is not None and pcie_gen_max is not None and pcie_gen < pcie_gen_max:
        pcie_note = f"idle, max Gen{int(pcie_gen_max)}"
    pcie["note"] = pcie_note
    pcie["idle_max_gen"] = pcie_gen_max if (pcie_gen is not None and pcie_gen_max is not None
                                             and pcie_gen < pcie_gen_max) else None
    pcie["rx_mb"] = _number(hw.get("gpu_pcie_rx_mb"))

    cpu_load = hw.get("cpu_pct")
    cpu_sockets, cpu_cores, cpu_threads = _number(hw.get("sockets")), _number(hw.get("cores")), _number(hw.get("threads"))
    if cpu_sockets and cpu_sockets > 1 and cpu_cores:
        cpu_note = f"{int(cpu_sockets)} CPUs · {int(cpu_cores)} cores"
    elif cpu_cores and cpu_threads:
        cpu_note = f"{int(cpu_cores)} cores · {int(cpu_threads)} threads"
    elif cpu_threads:
        cpu_note = f"{int(cpu_threads)} threads"
    else:
        cpu_note = ""
    disk_read, disk_write = _number(hw.get("disk_read_mb")), _number(hw.get("disk_write_mb"))
    disk_note = f"write {disk_write:,.1f} MB/s".format(disk_write=disk_write) if disk_write is not None else ""
    temp_lo, temp_hi = 20, 100
    if multi:
        vram_note = f"all {len(devices)} cards"
    elif isinstance(experts.get("slots"), (int, float)):
        vram_note = f"{int(experts['slots']):,} experts cached"
    else:
        vram_note = "graphics memory"
    rx_mb = _number(hw.get("gpu_pcie_rx_mb"))
    pcie_note_text = pcie_note or (
        f"to GPU {rx_mb:,.0f} MB/s" if rx_mb is not None
        else (f"x{int(pcie['pcie_width'])}" if pcie.get("pcie_width") is not None else ""))
    tiles = [
        _tile("speed", "Speed", speed_val, "tok/s", 1, speed_note, speed_series),
        _tile("gpu_load", "GPU load", gpu_util, "%", 0, gpu_note,
              history.get("gpu_util") or [], 0, 100),
        _tile("vram", "VRAM", gpu_used_gib, "GB", 1, vram_note, vram_series, 0, gpu_total_gib),
        _tile("gpu_temp", "GPU temp", gpu_temp, "°C", 0, temp_note,
              history.get("gpu_temp") or [], temp_lo, temp_hi),
        _tile("power", "Power", gpu_power, "W", 0, power_note,
              history.get("gpu_power") or [], 0, gpu_limit),
        _tile("pcie", "PCIe", pcie_gen, "", 0, pcie_note_text,
              history.get("gpu_pcie_rx_mb") or [], 0, None),
        _tile("cpu", "CPU", cpu_load, "%", 0, cpu_note, history.get("cpu") or [], 0, 100),
        _tile("disk", "Disk", disk_read, "MB/s", 1, disk_note,
              history.get("disk_read_mb") or [], 0, None),
    ]
    tiles[5]["pcie"] = {k: pcie.get(k) for k in
                        ("card_index", "pcie_gen", "pcie_gen_max", "pcie_width",
                         "pcie_width_max", "idle_max_gen", "rx_mb", "note")}
    tiles[5]["pcie_width"] = pcie.get("pcie_width")
    tiles[5]["pcie_width_max"] = pcie.get("pcie_width_max")

    ram_used, ram_total = _gib(hw.get("ram_used")), _gib(hw.get("ram_total"))
    ram = core.get("ram") or {}
    if ram_used is None:
        ram_used = _gib(ram.get("used"))
    if ram_total is None:
        ram_total = _gib(ram.get("total"))
    ram_frac = _ratio(ram_used, ram_total) if ram_used is not None and ram_total else None

    ep = experts
    progress = {"done": done, "total": total, "fraction": progress_frac,
                "percent": _percent(progress_frac)}
    return {
        "state": state, "state_raw": state_raw,
        "phase_text": {"Idle": "Waiting for a request", "Reading": "Reading prompt",
                       "Generating": "Generating a reply", "Queued": "Requests are queued",
                       "Error": "Model unavailable"}[state],
        "progress": progress,
        "context": {"used": used_ctx, "max": max_ctx, "fraction": ctx_frac,
                    "percent": _percent(ctx_frac)},
        "speed": {"value": _number(speed_val), "note": _short(speed_note, 60) or "",
                  "series": [_number(v) for v in speed_series[-HISTORY_LIMIT:]]
                  if isinstance(speed_series, list) else []},
        "tiles": tiles,
        "vram": {"used_gib": gpu_used_gib, "total_gib": gpu_total_gib,
                 "fraction": vram_frac, "series_gib": vram_series},
        "ram": {"used_gib": ram_used, "total_gib": ram_total, "fraction": ram_frac},
        "experts": ep,
        "pcie": pcie,
        "cards": [{
            "index": d.get("index"), "name": d.get("name"),
            "util": d.get("util"), "mem_used_gib": _gib(d.get("mem_used")),
            "mem_total_gib": _gib(d.get("mem_total")), "temp": d.get("temp"),
            "power": d.get("power"), "power_limit": d.get("power_limit"),
            "pcie_gen": d.get("pcie_gen"), "pcie_gen_max": d.get("pcie_gen_max"),
            "pcie_width": d.get("pcie_width"), "pcie_width_max": d.get("pcie_width_max"),
        } for d in devices[:MAX_DEVICES]],
        "sampled_at": core.get("sampled_at"),
    }


def _complete_snapshot(core: dict, *, metrics_available: bool, metrics_status: str,
                       metrics_error: str) -> dict:
    core = copy.deepcopy(core)
    if not isinstance(core.get("engine"), dict):
        core["engine"] = _engine_defaults()
    if not isinstance(core.get("hardware"), dict):
        core["hardware"] = _hardware_defaults()
    if not isinstance(core.get("history"), dict):
        core["history"] = _history({})
    core["quality"]["metrics"] = metrics_status
    core["quality"]["details"] = "available" if metrics_available else "unavailable"
    core["quality"]["metrics_error"] = _short(metrics_error, 120) if metrics_error else None
    core["history"].setdefault("devices", [])
    core["live"] = _complete_live(core)
    core["experts"] = _experts_view(core)
    core["memory"] = _memory_facts(core)
    core["overview"] = _build_overview(core, core["live"])
    if core["quality"].get("telemetry") == "unavailable":
        core["overview"]["state"] = "Idle"
        core["overview"]["phase_text"] = "Status only"
    elif core["overview"]["state"] == "Idle" and core["model"].get("loaded") is False:
        core["overview"]["phase_text"] = "No model loaded"
    core["connection"] = {}
    return core


# ---------------------------------------------------------------------------
# Controller
# ---------------------------------------------------------------------------
_UNSET = object()


class ModelController:
    """The Model dashboard's gateway side. Read-only; no processes, no writes to Strata."""

    def __init__(self, *, timeout: float = DEFAULT_TIMEOUT,
                 config_path: Path | None = None, keys_path: Path | None = None,
                 clock: Any = None, discover: bool = True):
        if type(timeout) not in (int, float) or isinstance(timeout, bool) \
                or not 0 < timeout <= MAX_TIMEOUT:
            raise ValueError(f"timeout must be between 0 and {MAX_TIMEOUT:g} seconds")
        self.timeout = float(timeout)
        self._config_path = Path(config_path) if config_path else None
        self._keys_path = Path(keys_path) if keys_path else None
        self._discover = bool(discover) and config_path is None and keys_path is None
        self._clock = clock or time.time
        self._lock = threading.RLock()
        self._last_snapshot: dict | None = None
        self._device_history: dict[str, dict[str, list]] = {}
        self._device_instance: tuple | None = None
        self._clear_gen = 0

    def _config_file(self) -> Path:
        return self._config_path or connection_path()

    def _keys_file(self) -> Path:
        return self._keys_path or keys_path()

    # -- connection config -------------------------------------------------
    def _discovery(self, exists: bool) -> dict | None:
        if exists or not self._discover:
            return None
        flag = os.environ.get("CERYS_APP_MODEL_DISCOVERY", "").strip().lower()
        if flag in ("0", "false", "off", "no"):
            return None
        return _discover_cerys()

    @staticmethod
    def _effective_config(cfg: dict, discovery: dict | None) -> dict:
        if not discovery:
            return cfg
        return {**cfg, "url": discovery["url"], "prefix": discovery.get("prefix", "")}

    def connection(self) -> dict:
        with self._lock:
            cfg, exists = _load_config(self._config_file())
            keys = _load_keys(self._keys_file())
            discovery = self._discovery(exists)
            if discovery:
                cfg = self._effective_config(cfg, discovery)
            return self._connection_view(cfg, keys, exists, discovery)

    def _connection_view(self, cfg: dict, keys: dict[str, str], exists: bool,
                         discovery: dict | None = None) -> dict:
        info = {
            "available": True, "schema": SCHEMA_VERSION,
            "url": cfg["url"], "prefix": cfg["prefix"], "base_url": cfg["url"] + cfg["prefix"],
            "telemetry_credential_env": cfg["telemetry_credential_env"],
            "metrics_credential_env": cfg["metrics_credential_env"],
            "config_exists": exists, "discovered": discovery is not None,
            "discovery_source": discovery.get("source") if discovery else None,
            "timeout_s": self.timeout,
        }
        for which in ("telemetry", "metrics"):
            try:
                key, source = _credential_info(which, cfg, keys, discovery)
            except ValueError:
                key, source = "", "invalid"
            info[f"{which}_key_set"] = bool(key)
            info[f"{which}_key_source"] = source
        return info

    def connection_set(self, *, url: Any = _UNSET, prefix: Any = _UNSET,
                       telemetry_credential_env: Any = _UNSET,
                       metrics_credential_env: Any = _UNSET) -> dict:
        with self._lock:
            current, _exists = _load_config(self._config_file())
            candidate = dict(current)
            if url is not _UNSET:
                candidate["url"] = validate_url(url)
            if prefix is not _UNSET:
                candidate["prefix"] = validate_prefix(prefix)
            if telemetry_credential_env is not _UNSET:
                candidate["telemetry_credential_env"] = validate_env_name(telemetry_credential_env)
            if metrics_credential_env is not _UNSET:
                candidate["metrics_credential_env"] = validate_env_name(metrics_credential_env)
            validated = _validated_config(candidate)
            _write_private_json(self._config_file(), validated, MAX_CONFIG_BYTES)
            return self.connection()

    # -- write-only credential keys ----------------------------------------
    @staticmethod
    def _which(which: Any) -> str:
        value = "telemetry" if which in (None, "") else str(which)
        if value not in ("telemetry", "metrics"):
            raise ValueError("key name must be telemetry or metrics")
        return value

    def key_set(self, which: Any = "telemetry", value: Any = None) -> dict:
        name = self._which(which)
        key = _safe_key(value)
        if key is None or not isinstance(value, str) or not value.strip():
            raise ValueError("key value must be a single line of printable ASCII characters")
        with self._lock:
            keys = _load_keys(self._keys_file(), changing=True)
            keys[name] = key
            _save_keys(self._keys_file(), keys)
            return {**self.connection(), "saved": True}

    def key_clear(self, which: Any = "telemetry") -> dict:
        name = self._which(which)
        with self._lock:
            keys = _load_keys(self._keys_file(), changing=True)
            keys.pop(name, None)
            _save_keys(self._keys_file(), keys)
            return {**self.connection(), "cleared": name}

    # -- snapshot ----------------------------------------------------------
    def _failure_snapshot(self, state: str, error: str, cfg: dict, keys: dict,
                          exists: bool, *, metrics_available: bool = False,
                          metrics_status: str = "unavailable",
                          metrics_error: str = "",
                          discovery: dict | None = None) -> dict:
        now = self._clock()
        if self._last_snapshot is not None:
            payload = copy.deepcopy(self._last_snapshot)
            sampled = payload.get("sampled_at")
            age = _round(now - sampled, 3) if _number(sampled) is not None else None
            payload["model_slots"] = _model_slots_view(discovery, payload)
            payload["connection"] = self._connection_snapshot(
                cfg, keys, exists, state=state, error=error,
                sampled_at=sampled, sample_age_s=age,
                metrics_available=metrics_available, metrics_status=metrics_status,
                metrics_error=metrics_error, discovery=discovery)
            payload["quality"]["metrics"] = metrics_status
            payload["quality"]["details"] = "available" if metrics_available else "unavailable"
            payload["quality"]["metrics_error"] = _short(metrics_error, 120) if metrics_error else None
            return payload
        core = _empty_core(None, None)
        payload = _complete_snapshot(core, metrics_available=metrics_available,
                                     metrics_status=metrics_status, metrics_error=metrics_error)
        payload["model_slots"] = _model_slots_view(discovery, payload)
        payload["connection"] = self._connection_snapshot(
            cfg, keys, exists, state=state, error=error, sampled_at=None, sample_age_s=None,
            metrics_available=metrics_available, metrics_status=metrics_status,
            metrics_error=metrics_error, discovery=discovery)
        return payload

    def _connection_snapshot(self, cfg: dict, keys: dict[str, str], exists: bool, *,
                             state: str, error: str, sampled_at: Any, sample_age_s: Any,
                             metrics_available: bool, metrics_status: str,
                             metrics_error: str, discovery: dict | None = None) -> dict:
        base = self._connection_view(cfg, keys, exists, discovery)
        base.update({
            "state": state, "error": _short(error, 200) if error else None,
            "sampled_at": _number(sampled_at), "sample_age_s": _number(sample_age_s),
            "metrics_available": bool(metrics_available), "metrics_status": metrics_status,
            "metrics_error": _short(metrics_error, 160) if metrics_error else None,
        })
        return base

    def _record_device_history(self, core: dict) -> None:
        instance = core.get("instance") or {}
        sig = (instance.get("id"), instance.get("boot_time"), instance.get("server"))
        if sig != self._device_instance:
            self._device_history.clear()
            self._device_instance = sig
        devices = core.get("devices") or []
        by_index = {}
        for row in devices:
            idx = row.get("index")
            if type(idx) is int and 0 <= idx <= 65535:
                by_index[idx] = row
        selected = (core.get("topology") or {}).get("selected_devices") or []
        indices = [idx for idx in selected if type(idx) is int and 0 <= idx <= 65535]
        if not indices:
            indices = list(by_index)
        keep = {str(idx): self._device_history.get(str(idx), {"util": [], "vram_pct": []})
                for idx in indices}
        for idx in indices:
            row = by_index.get(idx) or {}
            series = self._device_history.get(str(idx), {"util": [], "vram_pct": []})
            util = _number(row.get("util"))
            used, total = _number(row.get("mem_used")), _number(row.get("mem_total"))
            vram = (100.0 * used / total if used is not None and total is not None
                    and total > 0 and 0 <= used <= total else None)
            series["util"] = (series["util"] + [util])[-HISTORY_LIMIT:]
            series["vram_pct"] = (series["vram_pct"] + [round(vram, 1) if vram is not None else None]
                                  )[-HISTORY_LIMIT:]
            keep[str(idx)] = series
        self._device_history = keep
        core["history"]["devices"] = [
            {"index": int(key), "util": list(value["util"]), "vram_pct": list(value["vram_pct"])}
            for key, value in sorted(keep.items(), key=lambda item: int(item[0]))
        ]

    def snapshot(self) -> dict:
        with self._lock:
            gen = self._clear_gen
            try:
                cfg, exists = _load_config(self._config_file())
                keys = _load_keys(self._keys_file())
            except ValueError as exc:
                cfg = _default_config()
                keys = {}
                exists = False
                return self._failure_snapshot("disconnected", str(exc), cfg, keys, exists)
            discovery = self._discovery(exists)
            if discovery:
                cfg = self._effective_config(cfg, discovery)
            now = self._clock()
            if discovery and discovery.get("runner"):
                if self._last_snapshot is not None and self._last_snapshot.get("source") != "runner":
                    self._last_snapshot = None
                is_runner = True
            else:
                if self._last_snapshot is not None and self._last_snapshot.get("source") == "runner":
                    self._last_snapshot = None
                is_runner = False
                try:
                    telemetry_key, _tsource = _credential_info("telemetry", cfg, keys, discovery)
                    metrics_key, _msource = _credential_info("metrics", cfg, keys, discovery)
                except ValueError as exc:
                    return self._failure_snapshot("disconnected", str(exc), cfg, keys, exists,
                                                  discovery=discovery)
        if is_runner:
            return self._runner_snapshot(discovery, cfg, keys, exists, now, gen=gen)
        client = _Client(cfg, self.timeout)
        metrics_available = False
        metrics_status = "unavailable"
        metrics_error = ""
        try:
            try:
                telemetry_raw = client.get("/v1/telemetry", telemetry_key)
                if type(telemetry_raw.get("schema_version")) is not int \
                        or telemetry_raw.get("schema_version") != 1:
                    raise FetchError("schema", "incompatible telemetry schema version")
                core = sanitize_telemetry(telemetry_raw)
            except FetchError as exc:
                if exc.kind != "not_found":
                    raise
                # Legacy fallback: /metrics + /v1/status, else /v1/status only.
                try:
                    legacy_metrics = client.get("/metrics", metrics_key)
                except FetchError as metrics_exc:
                    if metrics_exc.kind != "not_found":
                        raise
                    status_raw = client.get("/v1/status", metrics_key)
                    core = normalize_status_only(status_raw)
                    metrics_error = "metrics endpoint unavailable"
                else:
                    status_raw = client.get("/v1/status", metrics_key)
                    core = normalize_legacy(legacy_metrics, status_raw)
                    metrics_available = True
                    metrics_status = "available"
            else:
                try:
                    extended_metrics = client.get("/metrics", metrics_key)
                except FetchError as exc:
                    if exc.kind == "auth":
                        metrics_status = "auth_required"
                        metrics_error = "metrics authorization required"
                    else:
                        metrics_status = "unavailable"
                        metrics_error = exc.message
                else:
                    core = merge_extended(core, extended_metrics)
                    metrics_available = True
                    metrics_status = "available"
        except FetchError as exc:
            if exc.kind == "schema":
                state = "incompatible"
            elif exc.kind == "auth":
                state = "auth_required"
            else:
                state = "disconnected"
            with self._lock:
                return self._failure_snapshot(
                    state, exc.message, cfg, keys, exists,
                    metrics_available=metrics_available, metrics_status=metrics_status,
                    metrics_error=metrics_error or exc.message, discovery=discovery)

        payload = _complete_snapshot(core, metrics_available=metrics_available,
                                     metrics_status=metrics_status,
                                     metrics_error=metrics_error)
        payload["model_slots"] = _model_slots_view(discovery, payload)
        sampled = _number(payload.get("sampled_at"))
        age = _round(now - sampled, 3) if sampled is not None else None
        state = "connected"
        error = ""
        if age is not None and (age > STALE_AFTER_S or age < -5.0):
            state = "stale"
            error = "telemetry sample is stale"
        with self._lock:
            if self._clear_gen == gen:
                self._record_device_history(payload)
            payload["connection"] = self._connection_snapshot(
                cfg, keys, exists, state=state, error=error,
                sampled_at=sampled, sample_age_s=age,
                metrics_available=metrics_available, metrics_status=metrics_status,
                metrics_error=metrics_error, discovery=discovery)
            if self._clear_gen == gen:
                self._last_snapshot = copy.deepcopy(payload)
        return payload

    def _runner_snapshot(self, discovery: dict, cfg: dict, keys: dict, exists: bool, now: float,
                         *, gen: int | None = None) -> dict:
        entry, scripts = discovery["runner"], discovery["scripts"]
        try:
            state = _cerys_module(scripts, "runners").state(entry)
            hw = _cerys_module(scripts, "model_fit").hardware()
            rows = _cerys_module(scripts, "model_live").rows_of(entry["id"])
        except Exception as exc:  # noqa: BLE001 - a page about a program must not break with it
            with self._lock:
                return self._failure_snapshot("disconnected", f"her model can't be looked at ({type(exc).__name__})", cfg, keys, exists, discovery=discovery)
        if not state["running"]:
            with self._lock:
                return self._failure_snapshot("disconnected", {"ollama": "Ollama isn't running"}.get(entry["runner"], "llama.cpp isn't running"), cfg, keys, exists,
                                              discovery=discovery)
        core = runner_core(entry, state, hw, rows, now)
        payload = _complete_snapshot(core, metrics_available=True, metrics_status="available", metrics_error="")
        payload["model_slots"] = {**_model_slots_view(discovery, payload), "target_model": None, "switching": False}
        with self._lock:
            if gen is None or self._clear_gen == gen:
                self._record_device_history(payload)
            payload["connection"] = self._connection_snapshot(cfg, keys, exists, state="connected", error="", sampled_at=now, sample_age_s=0,
                                                              metrics_available=True, metrics_status="available", metrics_error="", discovery=discovery)
            if gen is None or self._clear_gen == gen:
                self._last_snapshot = copy.deepcopy(payload)
        return payload

    def live_usage(self, timeout: float = LIVE_USAGE_TIMEOUT) -> dict | None:
        """The Repl's in-flight token view: one /v1/telemetry read, nothing recorded.

        Unlike snapshot() this skips /metrics, device history and the cached
        dashboard sample, so the Repl can poll it during a turn without
        disturbing the Model dashboard. None when Strata is unreachable, needs
        a key we do not have, or speaks an unknown schema.
        """
        with self._lock:
            try:
                cfg, exists = _load_config(self._config_file())
                keys = _load_keys(self._keys_file())
            except ValueError:
                return None
            discovery = self._discovery(exists)
            if discovery and discovery.get("runner"):
                return None                             # Ollama and llama.cpp have nothing to say about an answer that is under way
            if discovery:
                cfg = self._effective_config(cfg, discovery)
            try:
                key, _source = _credential_info("telemetry", cfg, keys, discovery)
            except ValueError:
                return None
            try:
                metrics_key, _msource = _credential_info("metrics", cfg, keys, discovery)
            except ValueError:
                metrics_key = ""
        client = _Client(cfg, min(self.timeout, float(timeout)))
        try:
            raw = client.get("/v1/telemetry", key)
        except FetchError:
            return None
        if type(raw.get("schema_version")) is not int or raw.get("schema_version") != 1:
            return None
        try:
            core = sanitize_telemetry(raw)
        except Exception:  # noqa: BLE001 - a malformed sample is just "no live data"
            return None
        requests = list((core.get("work") or {}).get("requests") or [])
        live = core.get("live") or _live_defaults()
        if requests:
            # /v1/telemetry leaves out the engine's prompt progress counter;
            # only /metrics' `live` block has it (per-request `prompt_read`
            # moves only on Strata's batched path). Read it only while a
            # request is actually running.
            try:
                metrics = client.get("/metrics", metrics_key)
                live = _live_from_metrics(metrics, _obj(metrics.get("engine")))
            except Exception:  # noqa: BLE001 - progress is optional
                pass
        return {
            "sampled_at": core.get("sampled_at"),
            "live": live,
            "rates": core.get("rates") or _rates_defaults(),
            "requests": requests,
            "recent": list(core.get("recent") or []),
        }

    def clear(self) -> None:
        """Lock / close: forget cached snapshots and in-memory device history."""
        with self._lock:
            self._clear_gen += 1
            self._last_snapshot = None
            self._device_history.clear()
            self._device_instance = None

    def close(self) -> None:
        self.clear()

    # Command-name aliases for callers that mirror the gateway allowlist.
    model_connection = connection
    model_connection_set = connection_set
    model_key_set = key_set
    model_key_clear = key_clear
    model_snapshot = snapshot
