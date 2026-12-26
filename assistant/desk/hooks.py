"""Owner-only lifecycle/tool hooks for the desk.

Lazy stdlib-only module: nothing imports it unless the owner's hooks file exists
($CERYS_DESK_CONFIG_DIR/hooks.json, override CERYS_HOOKS_FILE). The file must be regular, not a
symlink, and owner-only (no group/other bits), like custom tool manifests.

Format:
    {
      "hooks": {
        "PreToolUse":  [{"name": "no-secrets-shell", "match": "run_shell", "command": ["/path/hook"], "timeout_s": 5}],
        "PostToolUse": [{"name": "notify", "match": "write_file|edit_file", "command": ["/path/hook"]}],
        "SessionStart": [...],
        "PreCompact": [...]
      }
    }

Each hook gets one JSON object on stdin (event, tool, args, result, mode, cwd, ...), runs as an
argv list (no shell) with cwd=project root and a timeout, and its output is capped and redacted.

  PreToolUse: exit code 2, or stdout JSON {"decision":"block","reason":"..."} blocks the call.
              (Fail-open on timeout/missing command; hooks are owner config, like MCP/custom tools.)
  PostToolUse: stdout text (or JSON {"append": "..."} / {"message": "..."}) is appended to the
               tool result as a compact note; failures/timeouts never fail the tool.
  SessionStart: stdout is added once per session as `## Session hook context` in the system prompt.
  PreCompact: runs before context compaction for side effects; stdout may add a short note to the
              compaction summary prompt (best-effort, non-blocking).

No network calls are made by Cerys itself; hooks are owner-run local commands.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import stat
import subprocess
from pathlib import Path

DEFAULTS = {"timeout_s": 5, "max_output_chars": 2000}
EVENTS = ("PreToolUse", "PostToolUse", "SessionStart", "PreCompact")
_cache: dict = {"sig": None, "hooks": None}


class HookError(ValueError):
    pass


def hooks_path() -> Path:
    override = os.environ.get("CERYS_HOOKS_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    base = os.environ.get("CERYS_DESK_CONFIG_DIR")
    d = Path(base).expanduser() if base else Path.home() / ".config" / "cerys" / "desk"
    return d / "hooks.json"


def _redact(text: str) -> str:
    try:
        import safety
        return safety.redact(str(text))
    except Exception:
        return str(text)


def _cap(text: str, limit: int) -> str:
    text = _redact(str(text or "")).strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "\n[...hook output capped]"


def _normalize_entry(raw, event: str, idx: int) -> dict | None:
    if not isinstance(raw, dict):
        return None
    if raw.get("enabled", True) is False:
        return None
    cmd = raw.get("command")
    if isinstance(cmd, str):
        try:
            argv = shlex.split(cmd)
        except ValueError:
            return None
    elif isinstance(cmd, (list, tuple)):
        argv = [str(x) for x in cmd]
    else:
        return None
    argv = [a for a in argv if str(a).strip()]
    if not argv:
        return None
    match = raw.get("match", "")
    if match is not None and not isinstance(match, str):
        return None
    try:
        timeout = float(raw.get("timeout_s", DEFAULTS["timeout_s"]))
    except (TypeError, ValueError):
        timeout = float(DEFAULTS["timeout_s"])
    timeout = max(0.5, min(60.0, timeout))
    try:
        max_out = int(raw.get("max_output_chars", DEFAULTS["max_output_chars"]))
    except (TypeError, ValueError):
        max_out = DEFAULTS["max_output_chars"]
    max_out = max(200, min(20000, max_out))
    return {"name": str(raw.get("name") or f"{event}[{idx}]"), "match": match or "",
            "argv": argv, "timeout_s": timeout, "max_output_chars": max_out}


def load() -> dict[str, list[dict]]:
    """Load validated hooks from the owner-only hooks.json; empty dict if absent/invalid."""
    path = hooks_path()
    try:
        st = path.lstat()
    except OSError:
        return {}
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode) or (st.st_mode & 0o077):
        return {}
    sig = (str(path), st.st_mtime_ns, st.st_size)
    if _cache["sig"] == sig and _cache["hooks"] is not None:
        return _cache["hooks"]
    out: dict[str, list[dict]] = {e: [] for e in EVENTS}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        raw = data.get("hooks") if isinstance(data, dict) and isinstance(data.get("hooks"), dict) else data
        if isinstance(raw, dict):
            for event in EVENTS:
                rows = raw.get(event)
                if isinstance(rows, list):
                    for i, row in enumerate(rows):
                        entry = _normalize_entry(row, event, i)
                        if entry is not None:
                            out[event].append(entry)
    except (OSError, ValueError, TypeError):
        return {}
    _cache.update(sig=sig, hooks=out)
    return out


def active() -> bool:
    try:
        return any(load().values())
    except Exception:
        return False


def _matches(entry: dict, tool: str) -> bool:
    pat = entry.get("match") or ""
    if not pat:
        return True
    try:
        return bool(re.fullmatch(pat, str(tool or "")))
    except re.error:
        return False


def _exec(entry: dict, payload: dict, cwd: str) -> tuple[int | None, str, str, str]:
    """Run one hook; returns (returncode|None, stdout, stderr, error)."""
    workdir = cwd if cwd and Path(cwd).is_dir() else None
    try:
        r = subprocess.run(entry["argv"], input=json.dumps(payload, ensure_ascii=False, default=str),
                           capture_output=True, text=True, errors="replace",
                           timeout=entry["timeout_s"], cwd=workdir, env=os.environ.copy())
        return r.returncode, r.stdout or "", r.stderr or "", ""
    except subprocess.TimeoutExpired:
        return None, "", "", f"timed out after {entry['timeout_s']:g}s"
    except FileNotFoundError:
        return None, "", "", "command not found"
    except OSError as e:
        return None, "", "", str(e)[:200]


def _json_obj(text: str) -> dict | None:
    t = str(text or "").strip()
    if not t.startswith("{"):
        return None
    try:
        obj = json.loads(t)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        return None


def pre_tool_use(tool: str, args: dict, mode: str = "", cwd: str = "") -> str | None:
    """Return a block reason if a PreToolUse hook vetoes this call, else None."""
    hooks = load().get("PreToolUse") or []
    if not hooks:
        return None
    payload = {"event": "PreToolUse", "tool": str(tool), "args": args or {},
               "mode": str(mode or ""), "cwd": str(cwd or "")}
    for entry in hooks:
        if not _matches(entry, tool):
            continue
        rc, out, err, problem = _exec(entry, payload, cwd)
        if problem:
            continue  # fail-open on a broken/missing owner hook
        obj = _json_obj(out)
        if obj and str(obj.get("decision") or "").lower() in ("block", "deny"):
            reason = str(obj.get("reason") or f"blocked by hook {entry['name']}")
            return _cap(reason, entry["max_output_chars"])
        if rc == 2:
            reason = (out.strip() or err.strip() or f"blocked by hook {entry['name']}")
            return _cap(reason, entry["max_output_chars"])
    return None


def post_tool_use(tool: str, args: dict, result: str, mode: str = "", cwd: str = "") -> str:
    """Return a compact note to append to a tool result (empty when nothing to add)."""
    hooks = load().get("PostToolUse") or []
    if not hooks:
        return ""
    raw_result = str(result or "")
    payload = {"event": "PostToolUse", "tool": str(tool), "args": args or {},
               "result": raw_result[:50000], "mode": str(mode or ""), "cwd": str(cwd or "")}
    notes: list[str] = []
    for entry in hooks:
        if not _matches(entry, tool):
            continue
        rc, out, err, problem = _exec(entry, payload, cwd)
        if problem:
            notes.append(f"[hook {entry['name']} failed: {problem}]")
            continue
        obj = _json_obj(out)
        text = ""
        if obj:
            text = str(obj.get("append") or obj.get("message") or obj.get("context") or "")
        else:
            text = out.strip()
        if text.strip():
            notes.append(f"[hook {entry['name']}]\n" + _cap(text, entry["max_output_chars"]))
    return "\n".join(notes)


def session_start(cwd: str = "", mode: str = "") -> str:
    """Run SessionStart hooks; return combined context text (capped)."""
    hooks = load().get("SessionStart") or []
    if not hooks:
        return ""
    payload = {"event": "SessionStart", "cwd": str(cwd or ""), "mode": str(mode or "")}
    parts: list[str] = []
    for entry in hooks:
        rc, out, err, problem = _exec(entry, payload, cwd)
        if problem:
            continue
        obj = _json_obj(out)
        text = str(obj.get("context") or obj.get("append") or obj.get("message") or "") if obj else out
        if text.strip():
            parts.append(_cap(text, entry["max_output_chars"]))
    return "\n\n".join(parts)[:6000]


def pre_compact(payload: dict, cwd: str = "") -> str:
    """Run PreCompact hooks; return a short note for the summary prompt (capped)."""
    hooks = load().get("PreCompact") or []
    if not hooks:
        return ""
    body = {"event": "PreCompact", **(payload or {})}
    parts: list[str] = []
    for entry in hooks:
        rc, out, err, problem = _exec(entry, body, cwd)
        if problem:
            continue
        obj = _json_obj(out)
        text = str(obj.get("append") or obj.get("message") or obj.get("context") or "") if obj else out
        if text.strip():
            parts.append(_cap(text, entry["max_output_chars"]))
    return "\n".join(parts)[:2000]
