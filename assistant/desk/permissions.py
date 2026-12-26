"""Owner-only rule-based permissions for the desk.

Optional, lazy stdlib-only module: nothing imports it unless permission rules are configured
(config.json `permissions.rules` or an owner-only `permissions.json`, override
CERYS_PERMISSIONS_FILE). Rules add per-tool/path policies on top of the built-in Safety classes:

    {
      "permissions": {
        "rules": [
          {"tool": "run_shell", "pattern": "^git status", "action": "allow"},
          {"tool": "write_file", "path": "docs/**", "action": "allow"},
          {"tool": "read_file", "path": "~/.ssh/**", "action": "deny"},
          {"tool": "run_shell", "pattern": "\\bcurl\\b", "action": "ask"}
        ]
      }
    }

Rule fields:
  tool     fnmatch pattern matched against the tool name (default "*"), or a list of them
  action   allow | ask | deny
  path     fnmatch pattern (or list) matched against resolved target paths; relative patterns
           match the working root and the project-relative path
  pattern  regex searched in the tool's main specifier (command/code/url/query/patch/...);
           `match` is accepted as an alias
  name     optional label shown in audit/confirm messages

Precedence is deny > ask > allow (order does not matter). A path allow rule only applies when
every target path of a multi-path call matches it. `ask` forces confirmation even in trust/auto
mode; `deny` blocks outright; `allow` skips a non-critical confirmation only — the hard floor
(sensitive files, own source without /selfedit, catastrophic commands, read-only attachments,
plan mode) is never bypassed.

A limit never disappears silently. A file that others can read (not 0600) or that is a link still counts for deny
and ask, not for allow. A deny or ask rule whose pattern can't be read asks for every call of its tool. What is
wrong is in problems(): shown once at the start of a session and in /permissions.
"""

from __future__ import annotations

import fnmatch
import json
import os
import posixpath
import re
import stat
from pathlib import Path

MAX_RULES = 200
ACTIONS = ("allow", "ask", "deny")
_PRIORITY = {"deny": 3, "ask": 2, "allow": 1}

_cache: dict = {"sig": None, "rules": [], "text": ""}
_problems: list[str] = []          # what is wrong with the file the rules came from


class PermissionError(ValueError):
    """A safe-to-show validation error."""


def _config_dir() -> Path:
    base = os.environ.get("CERYS_DESK_CONFIG_DIR")
    return Path(base).expanduser() if base else Path.home() / ".config" / "cerys" / "desk"


def _own_file(path: Path) -> bool:
    try:
        st = path.lstat()
    except OSError:
        return False
    return stat.S_ISREG(st.st_mode) and not stat.S_ISLNK(st.st_mode) and not (st.st_mode & 0o077)


def override_path() -> Path | None:
    raw = os.environ.get("CERYS_PERMISSIONS_FILE", "").strip()
    return Path(raw).expanduser() if raw else None


def source_paths() -> list[Path]:
    """Candidate rule sources in priority order (env override, permissions.json, config.json)."""
    out: list[Path] = []
    ov = override_path()
    if ov is not None:
        return [ov]
    d = _config_dir()
    out.append(d / "permissions.json")
    out.append(d / "config.json")
    return out


def _raw_rules_from(path: Path) -> list | None:
    try:
        if not stat.S_ISREG(path.stat().st_mode):
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError, TypeError) as e:
        _problems.append(f"{path} can't be read ({type(e).__name__}), so none of its rules count")
        return None
    if isinstance(data, list):
        return data
    if not isinstance(data, dict):
        return None
    if path.name != "config.json":
        raw = data.get("rules")
        return raw if isinstance(raw, list) else None
    perms = data.get("permissions")
    if isinstance(perms, list):
        return perms
    if isinstance(perms, dict) and isinstance(perms.get("rules"), list):
        return perms["rules"]
    if isinstance(data.get("rules"), list):
        return data["rules"]
    return None


def _normalize(raw: list) -> list[dict]:
    out: list[dict] = []
    for idx, item in enumerate(raw[:MAX_RULES]):
        if not isinstance(item, dict):
            continue
        if item.get("enabled", True) is False:
            continue
        name = " ".join(str(item.get("name") or "").split())[:80] or f"rule-{idx + 1}"
        action = str(item.get("action") or "").strip().lower()
        if action not in ACTIONS:
            _problems.append(f"{name}: the action is allow, ask or deny, so this rule doesn't count")
            continue
        tool = item.get("tool", "*")
        tools = [str(t).strip() for t in (tool if isinstance(tool, (list, tuple)) else [tool or "*"]) if str(t).strip()] or ["*"]
        paths_raw = item.get("path", item.get("paths"))
        if isinstance(paths_raw, str):
            paths = [paths_raw] if paths_raw.strip() else []
        elif isinstance(paths_raw, (list, tuple)):
            paths = [str(p).strip() for p in paths_raw if str(p).strip()][:8]
        else:
            paths = []
        pattern = item.get("pattern", item.get("match", ""))
        rx = None
        if isinstance(pattern, str) and pattern.strip():
            try:
                rx = re.compile(pattern)
            except re.error as e:
                if action == "allow":
                    _problems.append(f"{name}: its pattern can't be read ({e}), so this rule doesn't count")
                    continue
                _problems.append(f"{name}: its pattern can't be read ({e}), so every {' or '.join(tools)} call asks first")
                action = "ask"
        out.append({"name": name, "tool": ", ".join(tools), "tools": tools, "action": action, "paths": paths,
                    "regex": rx, "pattern": pattern if isinstance(pattern, str) else ""})
    return out


def _load_from(path: Path, strict: bool) -> list[dict]:
    raw = _raw_rules_from(path)
    if not raw:
        return []
    rules = _normalize(raw)
    if strict and not _own_file(path):
        if dropped := [r["name"] for r in rules if r["action"] == "allow"]:
            _problems.append(f"{path} isn't private to you, so its allow rules don't count ({', '.join(dropped)[:200]}). Fix: chmod 600 {path}"
                             + (" (and make it a file, not a link)" if path.is_symlink() else ""))
        rules = [r for r in rules if r["action"] != "allow"]
    return rules


def problems() -> list[str]:
    """What the owner should know about their rules file. Empty when all is well."""
    load_rules()
    return list(_problems)


def load_rules() -> list[dict]:
    """Validated rules from the active owner config, cached by file signatures."""
    sig_parts = []
    files: list[tuple[Path, bool]] = []
    ov = override_path()
    if ov is not None:
        files = [(ov, True)]
    else:
        d = _config_dir()
        p_json = d / "permissions.json"
        if p_json.exists() or p_json.is_symlink():
            files = [(p_json, True)]
        else:
            files = [(d / "config.json", False)]
    for path, strict in files:
        try:
            st = path.stat()
            sig = (str(path), st.st_mtime_ns, st.st_ctime_ns, st.st_size, bool(strict))      # ctime: a chmod counts too
        except OSError:
            sig = (str(path), None, None, bool(strict))
        sig_parts.append(sig)
    sig = tuple(sig_parts)
    if _cache["sig"] == sig:
        return _cache["rules"]
    _problems.clear()
    path, strict = files[0]
    rules = _load_from(path, strict)
    _cache.update(sig=sig, rules=rules)
    return rules


def specifier(tool: str, args: dict) -> str:
    """The main text a `pattern` rule matches for a tool call."""
    args = args or {}
    for key in ("command", "code", "input", "url", "query", "pattern", "patch", "message",
                "prompt", "text", "task", "name", "module", "action", "destination"):
        value = args.get(key)
        if isinstance(value, str) and value.strip():
            return value
    return ""


def _path_matches(pattern: str, target: Path, root: Path) -> bool:
    raw = str(pattern or "").strip()
    if not raw:
        return False
    try:
        p = Path(target).resolve()
        r = Path(root).resolve()
    except OSError:
        return False
    exp = Path(os.path.expanduser(raw))
    if exp.is_absolute():
        norm = posixpath.normpath(str(exp))
        return (fnmatch.fnmatchcase(str(p), norm)
                or fnmatch.fnmatchcase(p.as_posix(), norm))
    rel = ""
    try:
        rel = p.relative_to(r).as_posix()
    except ValueError:
        rel = ""
    name = posixpath.normpath(raw.replace("\\", "/"))
    candidates = [c for c in (rel, p.as_posix()) if c]
    for cand in candidates:
        if fnmatch.fnmatchcase(cand, name):
            return True
    try:
        abs_pat = posixpath.normpath(str((r / exp)))
    except (OSError, ValueError):
        abs_pat = ""
    if abs_pat:
        if fnmatch.fnmatchcase(str(p), abs_pat) or fnmatch.fnmatchcase(p.as_posix(), abs_pat):
            return True
    return False


def evaluate(tool: str, args: dict, *, paths: list | None = None, spec: str | None = None,
             roots: list | None = None) -> dict | None:
    """Return the winning matching rule {action, name, tool, rule} or None."""
    rules = load_rules()
    if not rules:
        return None
    tool = str(tool or "")
    spec_text = specifier(tool, args) if spec is None else str(spec or "")
    target_paths = [Path(p) for p in (paths or [])]
    root = Path(roots[0]) if roots else Path.cwd()
    best: tuple[int, dict] | None = None
    for rule in rules:
        if not any(fnmatch.fnmatchcase(tool, t) for t in rule["tools"]):
            continue
        if rule["regex"] is not None and not rule["regex"].search(spec_text):
            continue
        action = rule["action"]
        if rule["paths"]:
            if not target_paths:
                continue
            hits = [any(_path_matches(pat, p, root) for pat in rule["paths"])
                    for p in target_paths]
            if action == "allow":
                if not all(hits):
                    continue
            elif not any(hits):
                continue
        prio = _PRIORITY[action]
        if best is None or prio > best[0]:
            best = (prio, rule)
    if best is None:
        return None
    rule = best[1]
    return {"action": rule["action"], "name": rule["name"], "tool": tool, "rule": rule}


def describe_rule(rule: dict) -> str:
    bits = [f"tool={rule.get('tool') or '*'}", f"action={rule.get('action') or 'ask'}"]
    if rule.get("paths"):
        bits.append("path=" + ",".join(rule["paths"]))
    if rule.get("pattern"):
        bits.append(f"pattern={rule['pattern']!r}")
    return " ".join(bits)


def rules_text() -> str:
    """Human-readable rule list for `/permissions`."""
    files = source_paths()
    used = None
    for p in files:
        if p.exists() or p.is_symlink():
            used = p
            break
    rules = load_rules()
    where = str(used) if used else str(files[0] if files else _config_dir())
    wrong = "".join(f"\nPROBLEM: {p}" for p in problems())
    if not rules and wrong:
        return f"No permission rule from {where} counts.{wrong}"[:4000]
    if not rules:
        return (f"No permission rules configured ({where}).\n"
                "Add config.json \"permissions\": {\"rules\": [{\"tool\": \"run_shell\", "
                "\"pattern\": \"^git status\", \"action\": \"allow\"}]} or an owner-only "
                "permissions.json (0600); precedence: deny > ask > allow. The safety hard "
                "floor and plan mode are never bypassed.")
    lines = [f"Permission rules ({len(rules)}) from {where}:",
             "  precedence: deny > ask > allow; hard floor and plan mode cannot be bypassed"]
    for i, rule in enumerate(rules, 1):
        lines.append(f"  {i}. {rule['name']}: {describe_rule(rule)}")
    return ("\n".join(lines) + wrong)[:4000]
