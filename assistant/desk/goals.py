"""Durable goals for the desk.

Owner-only JSON store ($CERYS_DESK_CONFIG_DIR/goals.json, override CERYS_GOALS_FILE): 0600 in a
0700 directory, atomic writes, symlink refusal, secrets redacted, capped (100 goals, text
caps), completed/abandoned goals older than 90 days pruned on save. No background thread, no
network. Active/paused goals are injected compactly into the system prompt when the store exists
and can be managed with the goal_* tools or the /goals command.
"""

from __future__ import annotations

import json
import os
import time
from datetime import datetime
from pathlib import Path

STATUSES = ("active", "paused", "done", "abandoned")
MAX_GOALS = 100
MAX_TITLE = 200
MAX_DETAILS = 4000
MAX_NOTE = 1000
KEEP_CLOSED_DAYS = 90


class GoalError(ValueError):
    """A safe-to-show goal error."""


def _config_dir() -> Path:
    base = os.environ.get("CERYS_DESK_CONFIG_DIR")
    return Path(base).expanduser() if base else Path.home() / ".config" / "cerys" / "desk"


def store_path() -> Path:
    override = os.environ.get("CERYS_GOALS_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return _config_dir() / "goals.json"


def _redact(text: str) -> str:
    try:
        import safety
        return safety.redact(str(text))
    except Exception:
        return str(text)


def _clean(text: str, limit: int, *, collapse: bool = True) -> str:
    raw = str(text or "")
    if collapse:
        raw = " ".join(raw.split())
    else:
        raw = raw.strip()
    return _redact(raw)[:limit]


def _parse_id(value) -> int:
    raw = str(value or "").strip().lower()
    if raw.startswith("g"):
        raw = raw[1:]
    try:
        gid = int(raw)
    except (TypeError, ValueError):
        raise GoalError(f"invalid goal id: {value!r} (use G1, G2, ...)")
    if gid < 1:
        raise GoalError(f"invalid goal id: {value!r}")
    return gid


def _load() -> dict:
    path = store_path()
    if path.is_symlink():
        raise GoalError(f"refusing symlinked goals file: {path}")
    data = {"next_id": 1, "goals": []}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            next_id = raw.get("next_id")
            if isinstance(next_id, int) and next_id >= 1:
                data["next_id"] = next_id
            rows = raw.get("goals")
            if isinstance(rows, list):
                clean = []
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    try:
                        gid = int(row.get("id"))
                    except (TypeError, ValueError):
                        continue
                    title = _clean(row.get("title") or "", MAX_TITLE)
                    if not title or gid < 1:
                        continue
                    status = row.get("status") if row.get("status") in STATUSES else "active"
                    details = _clean(row.get("details") or "", MAX_DETAILS, collapse=False)
                    clean.append({
                        "id": gid,
                        "title": title,
                        "details": details,
                        "status": status,
                        "created": float(row.get("created") or time.time()),
                        "updated": float(row.get("updated") or row.get("created") or time.time()),
                    })
                data["goals"] = clean[-MAX_GOALS:]
                if data["goals"]:
                    data["next_id"] = max(data["next_id"],
                                          max(g["id"] for g in data["goals"]) + 1)
    except (OSError, ValueError, TypeError):
        pass
    return data


def _save(data: dict) -> None:
    path = store_path()
    if path.is_symlink():
        raise GoalError(f"refusing symlinked goals file: {path}")
    parent = path.parent
    if parent.is_symlink():
        raise GoalError(f"refusing symlinked goals directory: {parent}")
    cutoff = time.time() - KEEP_CLOSED_DAYS * 86400
    rows = []
    for g in data.get("goals") or []:
        if g.get("status") in ("done", "abandoned") and float(g.get("updated") or 0) < cutoff:
            continue
        rows.append(g)
    rows.sort(key=lambda g: g["id"])
    rows = rows[-MAX_GOALS:]
    data["goals"] = rows
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(parent, 0o700)
    except OSError:
        pass
    tmp = path.with_name(path.name + ".tmp")
    payload = json.dumps(data, indent=2)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(payload)
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _find(data: dict, gid: int) -> dict:
    for g in data.get("goals") or []:
        if g.get("id") == gid:
            return g
    raise GoalError(f"unknown goal id G{gid}")


def create(title: str, details: str = "") -> dict:
    title = _clean(title, MAX_TITLE)
    if not title:
        raise GoalError("a goal needs a title")
    details = _clean(details, MAX_DETAILS, collapse=False)
    data = _load()
    if len(data["goals"]) >= MAX_GOALS:
        raise GoalError(f"there are already {MAX_GOALS} goals; delete one first")
    gid = int(data.get("next_id") or 1)
    now = time.time()
    rec = {"id": gid, "title": title, "details": details, "status": "active",
           "created": now, "updated": now}
    data["goals"].append(rec)
    data["next_id"] = gid + 1
    _save(data)
    return rec


def get_record(goal_id) -> dict:
    """Return a copy of one stored goal record (raises GoalError)."""
    gid = _parse_id(goal_id)
    return dict(_find(_load(), gid))


def get(goal_id) -> str:
    gid = _parse_id(goal_id)
    g = _find(_load(), gid)
    lines = [f"G{g['id']} [{g['status']}] {g['title']}",
             f"created: {datetime.fromtimestamp(g['created']).strftime('%Y-%m-%d %H:%M')}",
             f"updated: {datetime.fromtimestamp(g['updated']).strftime('%Y-%m-%d %H:%M')}"]
    if g.get("details"):
        lines.append("details:\n" + g["details"])
    else:
        lines.append("details: (none)")
    return "\n".join(lines)[:MAX_DETAILS + 600]


def update(goal_id, status: str = "", title: str = "", details: str = "",
           note: str = "") -> str:
    gid = _parse_id(goal_id)
    data = _load()
    g = _find(data, gid)
    changes: list[str] = []
    if status:
        st = str(status).strip().lower()
        if st not in STATUSES:
            raise GoalError(f"unknown status {status!r}; use one of: {', '.join(STATUSES)}")
        if g["status"] != st:
            g["status"] = st
            changes.append(f"status={st}")
    if title:
        new_title = _clean(title, MAX_TITLE)
        if not new_title:
            raise GoalError("title cannot be empty")
        if g["title"] != new_title:
            g["title"] = new_title
            changes.append("title")
    if details:
        new_details = _clean(details, MAX_DETAILS, collapse=False)
        if g["details"] != new_details:
            g["details"] = new_details
            changes.append("details")
    if note:
        clean_note = _clean(note, MAX_NOTE)
        if clean_note:
            stamp = datetime.now().strftime("%Y-%m-%d")
            line = f"- [{stamp}] {clean_note}"
            g["details"] = (g["details"].rstrip() + ("\n" if g["details"].strip() else "") + line)[:MAX_DETAILS]
            changes.append("note added")
    if not changes:
        raise GoalError("nothing to update (give status, title, details or note)")
    g["updated"] = time.time()
    _save(data)
    return f"Updated goal G{gid} ({', '.join(changes)})."


def delete(goal_id) -> str:
    gid = _parse_id(goal_id)
    data = _load()
    _find(data, gid)
    data["goals"] = [g for g in data["goals"] if g["id"] != gid]
    _save(data)
    return f"Deleted goal G{gid}."


def list_goals(status: str = "") -> str:
    want = str(status or "").strip().lower()
    if want and want not in STATUSES:
        raise GoalError(f"unknown status {status!r}; use one of: {', '.join(STATUSES)}")
    rows = [g for g in _load()["goals"] if not want or g["status"] == want]
    if not rows:
        return f"No goals. (filter: {want})" if want else "No goals yet."
    order = {"active": 0, "paused": 1, "done": 2, "abandoned": 3}
    rows.sort(key=lambda g: (order.get(g["status"], 4), g["id"]))
    lines = []
    for g in rows:
        snippet = ""
        if g.get("details"):
            first = g["details"].splitlines()[0].strip()
            snippet = f" — {first[:100]}" if first else ""
        lines.append(f"G{g['id']} [{g['status']}] {g['title']}{snippet}")
    return "\n".join(lines)[:8000]


def prompt_context(max_chars: int = 1600) -> str:
    """Compact prompt block for active/paused goals (empty when none)."""
    try:
        rows = [g for g in _load()["goals"] if g["status"] in ("active", "paused")]
    except Exception:
        return ""
    if not rows:
        return ""
    order = {"active": 0, "paused": 1}
    rows.sort(key=lambda g: (order.get(g["status"], 2), g["id"]))
    lines = ["## Durable goals (persisted across sessions)"]
    for g in rows:
        line = f"- G{g['id']} [{g['status']}] {g['title']}"
        if g.get("details"):
            first = " ".join(g["details"].split())
            if first:
                line += f" — {first[:180]}"
        lines.append(line)
    lines.append("Keep statuses current with goal_update; goal_list/goal_get show details.")
    return "\n".join(lines)[:max_chars]
