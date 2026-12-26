"""Local, owner-only reminders/timers/alarms for the desk.

Adapted from the brain's server/reminders.py time parser without the async DB/Web Push stack.
There is no background thread: reminders are stored in $CERYS_DESK_CONFIG_DIR/reminders.json (0600 in a
0700 dir, capped, pruned), and due ones are surfaced by cerys.py as notices the next time a turn
starts (like the phone showing due reminders next time the app opens). No network, no cloud push.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

KINDS = ("reminder", "timer", "alarm")
MAX_REMINDERS = 200
MAX_TEXT = 500
KEEP_NOTIFIED_DAYS = 7

_REL = re.compile(r"(?:in\s+)?(\d+(?:\.\d+)?)\s*"
                  r"(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)\b",
                  re.IGNORECASE)
_UNIT = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
         "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
         "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
         "d": 86400, "day": 86400, "days": 86400}
_CLOCK = re.compile(r"(?:(today|tomorrow)\s+)?(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?",
                    re.IGNORECASE)


class ScheduleError(ValueError):
    """A safe-to-show reminder error."""


def _config_dir() -> Path:
    base = os.environ.get("CERYS_DESK_CONFIG_DIR")
    return Path(base).expanduser() if base else Path.home() / ".config" / "cerys" / "desk"


def store_path() -> Path:
    override = os.environ.get("CERYS_REMINDERS_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return _config_dir() / "reminders.json"


def _redact(text: str) -> str:
    try:
        import safety
        return safety.redact(str(text))
    except Exception:
        return str(text)


def _parse_clock(text: str, now: datetime) -> float | None:
    m = _CLOCK.fullmatch(text.strip())
    if not m:
        return None
    day, hour, minute, ampm = m.groups()
    hour, minute = int(hour), int(minute or 0)
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    if ampm:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if ampm.lower() == "pm" else 0)
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if day == "tomorrow" or (day is None and target <= now):
        target += timedelta(days=1)
    return target.timestamp()


def parse_when(value: str, now: datetime | None = None) -> float:
    """An ISO 8601 timestamp, 'in 10 minutes', 'tomorrow at 7:30 pm', or 'at 8am' -> epoch."""
    now = now or datetime.now().astimezone()
    text = str(value or "").strip()
    if not text:
        raise ScheduleError("a time is required")
    iso = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        dt = datetime.fromisoformat(iso)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=now.tzinfo)
        return dt.timestamp()
    except ValueError:
        pass
    m = _REL.fullmatch(text)
    if m:
        return (now + timedelta(seconds=float(m.group(1)) * _UNIT[m.group(2).lower()])).timestamp()
    clock = _parse_clock(text, now)
    if clock is not None:
        return clock
    raise ScheduleError("could not understand that time; use an ISO 8601 time with an offset "
                        "or a phrase like 'in 10 minutes' or 'tomorrow at 7:30 pm'")


def friendly(ts: float) -> str:
    return time.strftime("%a, %b %-d, %-I:%M %p", time.localtime(ts))


def _load() -> dict:
    path = store_path()
    if path.is_symlink():
        raise ScheduleError(f"refusing symlinked reminders file: {path}")
    data = {"next_id": 1, "reminders": []}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            next_id = raw.get("next_id")
            if isinstance(next_id, int) and next_id >= 1:
                data["next_id"] = next_id
            rows = raw.get("reminders")
            if isinstance(rows, list):
                clean = []
                for row in rows:
                    if not isinstance(row, dict):
                        continue
                    try:
                        rid = int(row.get("id"))
                        due = float(row.get("due"))
                    except (TypeError, ValueError):
                        continue
                    text = " ".join(str(row.get("text") or "").split())[:MAX_TEXT]
                    if not text or rid < 1:
                        continue
                    kind = row.get("kind") if row.get("kind") in KINDS else "reminder"
                    clean.append({"id": rid, "text": text, "due": due, "kind": kind,
                                  "created": float(row.get("created") or time.time()),
                                  "notified": bool(row.get("notified", False))})
                data["reminders"] = clean[-MAX_REMINDERS:]
                if data["reminders"]:
                    data["next_id"] = max(data["next_id"],
                                          max(r["id"] for r in data["reminders"]) + 1)
    except (OSError, ValueError, TypeError):
        pass
    return data


def _save(data: dict) -> None:
    path = store_path()
    if path.is_symlink():
        raise ScheduleError(f"refusing symlinked reminders file: {path}")
    now = time.time()
    keep_after = now - KEEP_NOTIFIED_DAYS * 86400
    rows = []
    for r in data.get("reminders") or []:
        if r.get("notified") and float(r.get("due") or 0) < keep_after:
            continue
        rows.append(r)
    rows = rows[-MAX_REMINDERS:]
    data["reminders"] = rows
    parent = path.parent
    if parent.is_symlink():
        raise ScheduleError(f"refusing symlinked reminders directory: {parent}")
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


def create(text: str, when: str, kind: str = "reminder") -> dict:
    text = _redact(" ".join(str(text or "").split()).strip())
    if not text:
        raise ScheduleError("a reminder needs some text")
    if len(text) > MAX_TEXT:
        raise ScheduleError(f"reminder text is too long (max {MAX_TEXT} characters)")
    kind = kind if kind in KINDS else "reminder"
    due = parse_when(when)
    now = time.time()
    if due < now - 60:
        raise ScheduleError("that time is in the past")
    if due > now + 5 * 365 * 86400:
        raise ScheduleError("that is too far in the future")
    data = _load()
    live = [r for r in data["reminders"] if not r.get("notified")]
    if len(live) >= MAX_REMINDERS:
        raise ScheduleError(f"there are already {MAX_REMINDERS} upcoming reminders; cancel one first")
    rid = int(data.get("next_id") or 1)
    data["next_id"] = rid + 1
    rec = {"id": rid, "text": text, "due": due, "kind": kind, "created": now,
           "notified": False}
    data["reminders"].append(rec)
    _save(data)
    return rec


def cancel(rid) -> bool:
    try:
        rid = int(rid)
    except (TypeError, ValueError):
        return False
    data = _load()
    before = len(data["reminders"])
    data["reminders"] = [r for r in data["reminders"] if r["id"] != rid]
    if len(data["reminders"]) == before:
        return False
    _save(data)
    return True


def upcoming(now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    data = _load()
    rows = [r for r in data["reminders"] if not r.get("notified") and r["due"] >= now - 60]
    return sorted(rows, key=lambda r: (r["due"], r["id"]))


def upcoming_text() -> str:
    rows = upcoming()
    if not rows:
        return "No upcoming reminders."
    return "\n".join(f"#{r['id']} {r['kind']} due {friendly(r['due'])}: {r['text']}"
                     for r in rows)


def due_notices(now: float | None = None) -> list[dict]:
    """Due, not-yet-shown reminders; marks them notified and returns them (oldest due first)."""
    now = time.time() if now is None else now
    data = _load()
    due = [r for r in data["reminders"] if not r.get("notified") and r["due"] <= now]
    if not due:
        return []
    due.sort(key=lambda r: (r["due"], r["id"]))
    for r in due:
        r["notified"] = True
    _save(data)
    return due
