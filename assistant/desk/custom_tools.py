"""Owner-only declarative custom tools for the desk.

A JSON manifest in `$CERYS_DESK_CONFIG_DIR/tools/*.json` (default ~/.config/cerys/desk/tools/) declares a
local subprocess tool without editing desk/tools.py:

  {
    "name": "weather_check",
    "description": "Check something locally",
    "command": ["/path/to/program", "--flag"],   # argv only (no shell)
    "args": [],                                  # optional extra argv items
    "env": {"KEY": "value"},                     # optional extra environment
    "safety": "read" | "write" | "exec" | "web" | "neutral" | "local_write",
    "parameters": {"city": "City name"},         # or "input_schema": {JSON schema}
    "timeout_s": 30,
    "max_output_chars": 12000
  }

The tool receives a JSON object of arguments on stdin and returns text on stdout. Manifests must be
owner-only regular files (0600/0400, not symlinks) in a non-symlink directory; unknown/missing safety
categories default to "exec" (confirmed in ask mode, plan-mode blocked). Nothing is loaded at import or
startup; the loader is imported only when the tools directory exists. Each call is one bounded subprocess
(own process group, killed on timeout) with capped/redacted output and no persistent process.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import signal
import stat
import subprocess
import threading
from dataclasses import dataclass, field
from pathlib import Path

MAX_MANIFEST_BYTES = 128 * 1024
MAX_OUTPUT_CHARS = 12000
MAX_TIMEOUT_S = 120.0
DEFAULT_TIMEOUT_S = 30.0
NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")
ARG_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,40}$")
CATEGORIES = ("read", "write", "exec", "web", "neutral", "local_write")
VALID_TYPES = ("string", "integer", "number", "boolean", "array", "object")


@dataclass
class CustomTool:
    name: str
    description: str
    parameters: dict[str, str] = field(default_factory=dict)
    param_types: dict[str, str] = field(default_factory=dict)
    param_enums: dict[str, list] = field(default_factory=dict)
    command: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    safety: str = "exec"
    timeout_s: float = DEFAULT_TIMEOUT_S
    max_output_chars: int = MAX_OUTPUT_CHARS


def tools_dir() -> Path:
    override = os.environ.get("CERYS_CUSTOM_TOOLS_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    base = os.environ.get("CERYS_DESK_CONFIG_DIR")
    d = Path(base).expanduser() if base else Path.home() / ".config" / "cerys" / "desk"
    return d / "tools"


def _num(value, default: float, lo: float, hi: float) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _one_line(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _manifest_ok(path: Path) -> bool:
    try:
        st = path.lstat()
    except OSError:
        return False
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        return False
    if st.st_size > MAX_MANIFEST_BYTES:
        return False
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return False
    return (st.st_mode & 0o077) == 0      # owner-only (0600/0400)


def _dir_ok(path: Path) -> bool:
    try:
        if path.is_symlink() or not path.is_dir():
            return False
        st = path.stat()
    except OSError:
        return False
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return False
    return (st.st_mode & 0o022) == 0      # not group/other writable (no tool injection)


def _schema_params(schema: dict) -> tuple[dict[str, str], dict[str, str], dict[str, list]]:
    params: dict[str, str] = {}
    types: dict[str, str] = {}
    enums: dict[str, list] = {}
    props = schema.get("properties") if isinstance(schema.get("properties"), dict) else {}
    required = set(str(x) for x in (schema.get("required") or [])) if isinstance(schema.get("required"), list) else set()
    for name, prop in props.items():
        if not isinstance(name, str) or not ARG_RE.match(name):
            continue
        if not isinstance(prop, dict):
            prop = {}
        desc = _one_line(prop.get("description") or name, 300)
        if name not in required and not desc.lower().startswith("(optional)"):
            desc = "(optional) " + desc
        params[name] = desc
        ptype = str(prop.get("type") or "string").lower()
        if ptype not in VALID_TYPES:
            ptype = "string"
        types[name] = ptype
        enum = prop.get("enum")
        if isinstance(enum, list) and enum:
            enums[name] = enum
    return params, types, enums


def parse_manifest(path: Path) -> CustomTool | None:
    if not _manifest_ok(path):
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict):
        return None
    name = str(data.get("name") or path.stem).strip().lower()
    if not NAME_RE.match(name):
        return None
    desc = _one_line(data.get("description") or f"Custom local tool {name}", 400)
    params: dict[str, str] = {}
    types: dict[str, str] = {}
    enums: dict[str, list] = {}
    if isinstance(data.get("input_schema"), dict):
        params, types, enums = _schema_params(data["input_schema"])
    elif isinstance(data.get("parameters"), dict):
        for key, value in data["parameters"].items():
            if not isinstance(key, str) or not ARG_RE.match(key):
                continue
            if isinstance(value, dict):
                params[key], t, e = _schema_params({"properties": {key: value}, "required": [key]})
                params[key] = params[key][key]
                if t:
                    types[key] = t[key]
                if e:
                    enums[key] = e[key]
            else:
                params[key] = _one_line(value or key, 300)
        for key, ptype in (data.get("param_types") if isinstance(data.get("param_types"), dict) else {}).items():
            if key in params and str(ptype).lower() in VALID_TYPES:
                types[key] = str(ptype).lower()
        for key, values in (data.get("param_enums") if isinstance(data.get("param_enums"), dict) else {}).items():
            if key in params and isinstance(values, list) and values:
                enums[key] = values
    cmd = data.get("command")
    extra = data.get("args") or []
    if not isinstance(extra, list):
        extra = []
    if isinstance(cmd, str):
        try:
            argv = shlex.split(cmd)
        except ValueError:
            return None
    elif isinstance(cmd, list):
        argv = [str(x) for x in cmd]
    else:
        return None
    argv = [str(x) for x in argv if str(x)] + [str(x) for x in extra if str(x)]
    if not argv:
        return None
    env_raw = data.get("env") if isinstance(data.get("env"), dict) else {}
    env = {str(k): str(v) for k, v in env_raw.items()}
    safety = str(data.get("safety") or "exec").strip().lower()
    if safety not in CATEGORIES:
        safety = "exec"
    timeout_s = _num(data.get("timeout_s"), DEFAULT_TIMEOUT_S, 0.1, MAX_TIMEOUT_S)
    max_chars = int(_num(data.get("max_output_chars"), MAX_OUTPUT_CHARS, 200, 50000))
    return CustomTool(name=name, description=desc, parameters=params, param_types=types,
                      param_enums=enums, command=argv, env=env, safety=safety,
                      timeout_s=timeout_s, max_output_chars=max_chars)


def discover(directory: Path | None = None, reserved: set[str] | None = None) -> list[CustomTool]:
    d = Path(directory) if directory is not None else tools_dir()
    if not _dir_ok(d):
        return []
    reserved = reserved or set()
    out: list[CustomTool] = []
    seen: set[str] = set()
    try:
        candidates = sorted(d.glob("*.json"))
    except OSError:
        return []
    for path in candidates:
        spec = parse_manifest(path)
        if spec is None or spec.name in seen or spec.name in reserved:
            continue
        seen.add(spec.name)
        out.append(spec)
    return out


def _read_capped(stream, cap: int) -> tuple[str, int]:
    chunks: list[str] = []
    total = 0
    try:
        while True:
            chunk = stream.read(4096)
            if not chunk:
                break
            total += len(chunk)
            if total <= cap:
                chunks.append(chunk)
            else:
                room = cap - (total - len(chunk))
                if room > 0:
                    chunks.append(chunk[:room])
    except Exception:
        pass
    return "".join(chunks), total


def run(spec: CustomTool, arguments: dict, *, cwd: str | os.PathLike | None = None) -> str:
    """Run one custom tool as a bounded, isolated subprocess with JSON args on stdin."""
    argv = list(spec.command)
    env = dict(os.environ)
    env.update(spec.env)
    payload = json.dumps(arguments or {}, ensure_ascii=False)
    try:
        proc = subprocess.Popen(
            argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", env=env,
            cwd=str(cwd) if cwd else None, start_new_session=True,
        )
    except FileNotFoundError:
        return f"Error: custom tool {spec.name!r}: {argv[0]} is not installed"
    except OSError as e:
        return f"Error: custom tool {spec.name!r} couldn't start ({type(e).__name__})"
    out_box: list[tuple[str, int]] = []
    err_box: list[tuple[str, int]] = []
    out_th = threading.Thread(target=lambda: out_box.append(_read_capped(proc.stdout, spec.max_output_chars)),
                              daemon=True)
    err_th = threading.Thread(target=lambda: err_box.append(_read_capped(proc.stderr, 2000)), daemon=True)
    out_th.start()
    err_th.start()
    timed_out = False
    try:
        if proc.stdin is not None:
            try:
                proc.stdin.write(payload)
                proc.stdin.close()
            except (BrokenPipeError, OSError):
                pass
        try:
            proc.wait(timeout=spec.timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except OSError:
                try:
                    proc.terminate()
                except OSError:
                    pass
            try:
                proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    try:
                        proc.kill()
                    except OSError:
                        pass
                try:
                    proc.wait(timeout=1.0)
                except Exception:
                    pass
        for th in (out_th, err_th):
            if th.is_alive() and th is not threading.current_thread():
                th.join(timeout=1.0)
    finally:
        for stream in (proc.stdin, proc.stdout, proc.stderr):
            try:
                if stream:
                    stream.close()
            except Exception:
                pass
    if timed_out:
        text = f"Error: custom tool {spec.name!r} timed out after {spec.timeout_s:g}s"
    else:
        raw_out, out_total = out_box[0] if out_box else ("", 0)
        out = raw_out.rstrip("\n")
        err_raw, _ = err_box[0] if err_box else ("", 0)
        err = err_raw.strip()
        if proc.returncode != 0:
            detail = err[-1000:] if err else "no stderr"
            text = f"Error: custom tool {spec.name!r} exited {proc.returncode}: {detail}"
            if out.strip():
                text += "\n" + out[:2000]
        else:
            text = out or "(no output)"
            if out_total > len(out) + 1:
                cut = out_total - len(out)
                if len(text) >= spec.max_output_chars:
                    text = text[:spec.max_output_chars]
                text = f"{text}\n... [{cut} characters cut]"
    if len(text) > spec.max_output_chars + 100:
        text = text[:spec.max_output_chars] + f"\n... [{len(text) - spec.max_output_chars} chars cut]"
    try:
        from safety import redact
        text = redact(text)
    except Exception:
        pass
    return text
