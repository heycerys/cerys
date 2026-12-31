"""The Planner's file store: a calendar and notes, as plain local files.

Everything lives under the owner-only state directory and nothing here opens a
socket, keeps a cache, writes a log or runs in the background (reminders are
``shared/planner_remind.py``, off by default)::

    $XDG_STATE_HOME/cerys-desktop/planner/            0700
      notes/<id>.md                          0600  Markdown with a small header
      calendar/YYYY-MM.json                  0600  events, by the month they start in

File names carry an id or a month, never a title. When the B3 state key is
unlocked, files are written sealed (``.md.enc`` / ``.json.enc``) and
a plaintext copy is removed only after the sealed one has been read back. A
keyfile that is present but locked refuses all Planner content: an empty
calendar must never be mistaken for a locked one.

A file that cannot be read (tampered, truncated, hand-edited into invalid JSON)
is reported by name and never overwritten or deleted.

Event times are wall-clock local time with no zone: a 09:00 event is at 09:00
wherever the machine is. Repeating events are stored once and expanded on read;
a monthly event on the 31st falls on the last day of shorter months.
"""

from __future__ import annotations

import calendar as _calendar
import hashlib
import json
import os
import re
import secrets
import threading
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from . import state_crypto

try:  # POSIX only; one process is still serialised by the thread lock.
    import fcntl
except ImportError:  # pragma: no cover - platform
    fcntl = None

SCHEMA = 1
MAX_NOTES = 5_000
MAX_NOTE_BYTES = 512 * 1024
MAX_EVENTS = 10_000
MAX_TITLE = 200
MAX_TAGS = 20
MAX_TAG = 40
MAX_LOCATION = 300
MAX_DETAILS = 8_000
MAX_QUERY = 200
MAX_RANGE_DAYS = 370
MAX_SPAN_DAYS = 366
MAX_OCCURRENCES = 5_000
MAX_SKIPS = 1_000
MIN_YEAR, MAX_YEAR = 1800, 2400
PREVIEW = 160

COLORS = ("silk", "mint", "ice", "amber", "rose")
REPEATS = ("none", "daily", "weekly", "monthly", "yearly")
# A timed event's reminder: minutes before it starts. An all-day event's is a
# time on its first day or the day before: "same day 09:00", "day before 18:00".
REMINDERS = {"at start": 0, "5 minutes": 5, "10 minutes": 10, "30 minutes": 30, "1 hour": 60, "1 day": 1440}

_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-[0-9a-f]{8}$")
_NOTE_STEM = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")
_MONTH = re.compile(r"^[0-9]{4}-(0[1-9]|1[0-2])$")
_DATE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_STAMP = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}$")
_DAY_REMINDER = re.compile(r"^(same day|day before) ((?:[01][0-9]|2[0-3]):[0-5][0-9])$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]+")


class PlannerLocked(ValueError):
    """The state key exists but is locked; nothing private may be shown."""


class PlannerConflict(ValueError):
    """The note or event changed on disk after the caller read it."""


class PlannerUnreadable(ValueError):
    """A file exists but cannot be trusted. It is left exactly as it is."""


LOCKED_MESSAGE = "the Planner is encrypted and locked; log in to Cerys Desktop to unlock it, or run `cerys-desktop state unlock`"


def _same(stored: str, seen: Any, what: str) -> None:
    """Refuse to act on a version the caller never saw. ``None`` skips the check."""
    if seen is not None and str(seen) != stored:
        raise PlannerConflict(f"this {what} changed somewhere else since you opened it")


def planner_root() -> Path:
    override = os.environ.get("CERYS_APP_PLANNER_DIR")
    if override:
        return Path(override).expanduser()
    return state_crypto.state_root() / "planner"


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _new_id() -> str:
    return f"{datetime.now(timezone.utc):%Y%m%d-%H%M%S}-{secrets.token_hex(4)}"


def _line(value: Any, label: str, limit: int) -> str:
    """One line of text: control characters and runs of spaces become a space."""
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text")
    text = " ".join(_CONTROL.sub(" ", value).split())
    if len(text) > limit:
        raise ValueError(f"{label} is too long ({limit} characters at most)")
    return text


def _block(value: Any, label: str) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError(f"{label} must be text")
    return value.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")


def _tags(value: Any) -> list[str]:
    if value in (None, ""):
        return []
    if not isinstance(value, (list, tuple)):
        raise ValueError("tags must be a list")
    out: list[str] = []
    for item in value:
        tag = _line(item, "tag", MAX_TAG).lstrip("#").strip().lower()
        if tag and tag not in out:
            out.append(tag)
    if len(out) > MAX_TAGS:
        raise ValueError(f"a note holds {MAX_TAGS} tags at most")
    return out


def _in_range(value: Any, label: str) -> Any:
    if not MIN_YEAR <= value.year <= MAX_YEAR:
        raise ValueError(f"{label} is out of range")
    return value


def _day(value: Any, label: str) -> date:
    text = str(value or "")
    if not _DATE.match(text):
        raise ValueError(f"{label} must be a date like 2026-12-31")
    try:
        return _in_range(date.fromisoformat(text), label)
    except ValueError:
        raise ValueError(f"{label} is not a date the Planner can use") from None


def _moment(value: Any, label: str) -> datetime:
    text = str(value or "")
    if not _STAMP.match(text):
        raise ValueError(f"{label} must be a date and time like 2026-12-31T09:00")
    try:
        return _in_range(datetime.fromisoformat(text), label)
    except ValueError:
        raise ValueError(f"{label} is not a date and time the Planner can use") from None


def _bounds(event: dict) -> tuple[datetime, datetime]:
    """Start and end as datetimes. An all-day end is that whole last day."""
    if event["all_day"]:
        start = datetime.combine(_day(event["start"], "start"), datetime.min.time())
        end = datetime.combine(_day(event["end"], "end"), datetime.min.time())
        return start, end
    return _moment(event["start"], "start"), _moment(event["end"], "end")


def clean_event(data: Any) -> dict:
    """The stored shape of one event, or a ValueError a person can act on."""
    if not isinstance(data, dict):
        raise ValueError("event details required")
    title = _line(data.get("title"), "title", MAX_TITLE)
    if not title:
        raise ValueError("give the event a title")
    all_day = data.get("all_day") is True
    event = {
        "title": title,
        "all_day": all_day,
        "start": str(data.get("start") or ""),
        "end": str(data.get("end") or data.get("start") or ""),
        "location": _line(data.get("location"), "location", MAX_LOCATION),
        "details": _block(data.get("details"), "details"),
        "color": str(data.get("color") or COLORS[0]),
        "repeat": str(data.get("repeat") or "none"),
        "until": str(data.get("until") or ""),
        "skip": [],
        "remind": str(data.get("remind") or "none"),
    }
    if len(event["details"]) > MAX_DETAILS:
        raise ValueError(f"details are too long ({MAX_DETAILS:,} characters at most)")
    if event["color"] not in COLORS:
        raise ValueError("unknown colour")
    if event["repeat"] not in REPEATS:
        raise ValueError("unknown repeat")
    if event["remind"] != "none":
        if all_day and not _DAY_REMINDER.match(event["remind"]):
            raise ValueError("an all-day event's reminder looks like “same day 09:00” or “day before 18:00”")
        if not all_day and event["remind"] not in REMINDERS:
            raise ValueError(f"a reminder is none, {', '.join(REMINDERS)}")
    start, end = _bounds(event)
    if end < start:
        raise ValueError("the event ends before it starts")
    if (end.date() - start.date()).days > MAX_SPAN_DAYS:
        raise ValueError("an event can last a year at most")
    if event["repeat"] == "none":
        event["until"] = ""
    elif event["until"]:
        if _day(event["until"], "repeat until") < start.date():
            raise ValueError("the repeat ends before the event starts")
    skip = data.get("skip") or []
    if event["repeat"] != "none" and isinstance(skip, (list, tuple)):
        event["skip"] = sorted({_day(item, "skipped day").isoformat() for item in skip})
        if len(event["skip"]) > MAX_SKIPS:
            raise ValueError("too many skipped days; end this repeat and start a new one")
    return event


# ---------------------------------------------------------------------------
# Repeats
# ---------------------------------------------------------------------------
def _nth_start(first: date, repeat: str, index: int) -> date | None:
    """The index-th day of a repeat (0 is the first), None past year 9999."""
    try:
        if repeat == "daily":
            return first + timedelta(days=index)
        if repeat == "weekly":
            return first + timedelta(weeks=index)
        months = index * (12 if repeat == "yearly" else 1)
        year, month0 = divmod(first.year * 12 + first.month - 1 + months, 12)
        last = _calendar.monthrange(year, month0 + 1)[1]
        return date(year, month0 + 1, min(first.day, last))
    except (OverflowError, ValueError, IndexError):
        return None


def _first_index(first: date, repeat: str, target: date) -> int:
    """An index at or just before the first repeat on/after ``target``."""
    days = (target - first).days
    if days <= 0:
        return 0
    if repeat == "daily":
        return days
    if repeat == "weekly":
        return days // 7
    months = (target.year - first.year) * 12 + target.month - first.month
    return max(0, (months // 12 if repeat == "yearly" else months) - 1)


def occurrences(event: dict, first_day: date, last_day: date) -> Iterator[dict]:
    """Every time ``event`` touches the days first_day..last_day, inclusive."""
    start, end = _bounds(event)
    length = end - start
    span = (end.date() - start.date()).days
    repeat = event["repeat"]
    until = _day(event["until"], "repeat until") if event["until"] else None
    skip = set(event["skip"])
    index = 0 if repeat == "none" else _first_index(
        start.date(), repeat, first_day - timedelta(days=span))
    while True:
        day = start.date() if repeat == "none" else _nth_start(start.date(), repeat, index)
        if day is None or day > last_day or (until and day > until):
            return
        begins = datetime.combine(day, start.time())
        try:
            ends = begins + length
        except OverflowError:
            return
        # A timed event that ends at midnight is not on the day that begins then.
        final = ends if event["all_day"] or not length else ends - timedelta(minutes=1)
        if final.date() >= first_day and day.isoformat() not in skip:
            fmt = "%Y-%m-%d" if event["all_day"] else "%Y-%m-%dT%H:%M"
            yield {**event, "start": begins.strftime(fmt), "end": ends.strftime(fmt),
                   "day": day.isoformat(),
                   "series_start": event["start"], "series_end": event["end"]}
        if repeat == "none":
            return
        index += 1


def reminder_time(event: dict) -> datetime | None:
    """When one occurrence's reminder is due (UTC), or None without one.

    "10 minutes before" is ten real minutes, also across a clock change. "1 day
    before" and an all-day event's time are read off the wall clock.
    """
    if event["remind"] == "none":
        return None
    if event["all_day"]:
        which, clock = _DAY_REMINDER.match(event["remind"]).groups()
        wall = datetime.fromisoformat(f"{event['start']}T{clock}") - timedelta(days=which == "day before")
        return wall.astimezone(timezone.utc)
    minutes = REMINDERS[event["remind"]]
    days, minutes = divmod(minutes, 1440)
    wall = datetime.fromisoformat(event["start"]) - timedelta(days=days)
    return wall.astimezone(timezone.utc) - timedelta(minutes=minutes)


# ---------------------------------------------------------------------------
# Note file format
# ---------------------------------------------------------------------------
def render_note(note: dict) -> str:
    """Markdown with a header. Values are JSON, which is also valid YAML."""
    head = [f"{name}: {json.dumps(note[name], ensure_ascii=False)}"
            for name in ("title", "tags", "pinned", "created", "updated")]
    return "---\n" + "\n".join(head) + "\n---\n\n" + note["body"]


def parse_note(text: str) -> dict:
    """Read a note. Tolerant of hand edits and of a plain Markdown file."""
    text = text.replace("\r\n", "\n")
    fields: dict[str, Any] = {}
    body = text
    if text.startswith("---\n"):
        head, mark, rest = text[4:].partition("\n---\n")
        if mark:
            body = rest[1:] if rest.startswith("\n") else rest
            for row in head.split("\n"):
                name, colon, raw = row.partition(":")
                if not colon:
                    continue
                raw = raw.strip()
                try:
                    fields[name.strip()] = json.loads(raw)
                except ValueError:
                    fields[name.strip()] = raw
    tags = fields.get("tags")
    if isinstance(tags, str):
        tags = [part.strip() for part in tags.strip("[]").split(",")]
    title = str(fields.get("title") or "")
    return {
        "title": " ".join(_CONTROL.sub(" ", title).split())[:MAX_TITLE],
        "tags": [str(tag).strip().lower()[:MAX_TAG] for tag in tags or []
                 if str(tag).strip()][:MAX_TAGS] if isinstance(tags, list) else [],
        "pinned": fields.get("pinned") is True,
        "created": str(fields.get("created") or ""),
        "updated": str(fields.get("updated") or ""),
        "body": body,
    }


def _preview(body: str) -> str:
    text = re.sub(r"(?m)^\s*[-+*]\s+", " ", body[:PREVIEW * 6])
    text = " ".join(re.sub(r"[#>*_`~|]+", " ", text).split())
    return text if len(text) <= PREVIEW else text[:PREVIEW - 1] + "…"


# ---------------------------------------------------------------------------
# The store
# ---------------------------------------------------------------------------
class PlannerStore:
    """Calendar and notes over plain files. Holds no content between calls."""

    def __init__(self, root: Path | str | None = None, *, key: Callable[[], bytes | None] | None = None):
        """``key``: another place to get the state key from (the phone's own unlock). When it has none, the
        session's key counts as usual."""
        self._root = Path(root).expanduser() if root else None
        self._own_key = key
        self._thread_lock = threading.Lock()

    # -- files ----------------------------------------------------------
    @property
    def root(self) -> Path:
        return self._root or planner_root()

    @property
    def notes_dir(self) -> Path:
        return self.root / "notes"

    @property
    def calendar_dir(self) -> Path:
        return self.root / "calendar"

    def _key(self) -> bytes | None:
        """The session key; None when encryption was never set up."""
        if self._own_key is not None and (key := self._own_key()) is not None:
            return key
        if not state_crypto.key_path().exists():
            return None
        try:
            key = state_crypto.load_runtime_key()
        except state_crypto.StateCryptoError as exc:
            raise PlannerLocked(str(exc)) from exc
        if key is None:
            raise PlannerLocked(LOCKED_MESSAGE)
        return key

    @contextmanager
    def _writing(self) -> Iterator[bytes | None]:
        """One writer at a time, across threads and across processes."""
        with self._thread_lock:
            key = self._key()
            try:
                for path in (self.root, self.notes_dir, self.calendar_dir):
                    state_crypto._ensure_dir(path)
                fd = os.open(self.root / ".lock",
                             os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            except (OSError, state_crypto.StateCryptoError) as exc:
                raise ValueError(f"the Planner folder is not usable: {exc}") from exc
            try:
                if fcntl is not None:
                    fcntl.flock(fd, fcntl.LOCK_EX)
                yield key
            finally:
                os.close(fd)

    @staticmethod
    def _stems(folder: Path, suffix: str, pattern: re.Pattern) -> list[str]:
        try:
            names = os.listdir(folder)
        except OSError:
            return []
        stems = set()
        for name in names:
            for ending in (suffix + ".enc", suffix):
                if name.endswith(ending):
                    stem = name[:-len(ending)]
                    if pattern.match(stem):
                        stems.add(stem)
                    break
        return sorted(stems)

    @staticmethod
    def _read(base: Path, key: bytes | None) -> str | None:
        """``base`` or its sealed copy (which wins); None when neither exists."""
        sealed = base.with_name(base.name + ".enc")
        try:
            if os.path.lexists(sealed):
                if key is None:
                    raise PlannerUnreadable(
                        f"{sealed.name} is encrypted but this copy has no state key")
                return state_crypto.read_sealed_file(sealed, key).decode("utf-8")
            if not os.path.lexists(base):
                return None
            return state_crypto._read_private(base).decode("utf-8")
        except (OSError, UnicodeDecodeError, state_crypto.StateCryptoError) as exc:
            raise PlannerUnreadable(f"{base.name} can't be read; it was left as it is") from exc

    @staticmethod
    def _write(base: Path, text: str, key: bytes | None) -> None:
        data = text.encode("utf-8")
        sealed = base.with_name(base.name + ".enc")
        try:
            if key is None:
                state_crypto._write_private(base, data)
                return
            state_crypto.write_sealed_file(sealed, key, data)
            if state_crypto.read_sealed_file(sealed, key) != data:
                raise ValueError("the encrypted copy did not read back; nothing was removed")
            base.unlink(missing_ok=True)
        except (OSError, state_crypto.StateCryptoError) as exc:
            raise ValueError(f"couldn't save: {exc}") from exc

    @staticmethod
    def _remove(base: Path) -> bool:
        found = False
        for path in (base, base.with_name(base.name + ".enc")):
            try:
                path.unlink()
                found = True
            except FileNotFoundError:
                pass
            except OSError as exc:
                raise ValueError(f"couldn't delete: {exc}") from exc
        return found

    # -- notes ----------------------------------------------------------
    def _note_path(self, note_id: Any) -> Path:
        text = str(note_id or "")
        if not _NOTE_STEM.match(text):
            raise ValueError("unknown note")
        return self.notes_dir / f"{text}.md"

    def _load_note(self, note_id: str, key: bytes | None) -> dict | None:
        path = self._note_path(note_id)
        text = self._read(path, key)
        if text is None:
            return None
        rev = hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
        return {"id": note_id, "rev": rev, **parse_note(text)}

    def notes(self, query: Any = "") -> dict:
        """Every note's header and a short preview, pinned then newest first.

        ``#word`` looks at tags only; anything else at titles, tags and text.
        """
        needle = _line(query, "search", MAX_QUERY).lower()
        key = self._key()
        rows, problems = [], []
        for stem in self._stems(self.notes_dir, ".md", _NOTE_STEM):
            try:
                note = self._load_note(stem, key)
            except PlannerUnreadable as exc:
                problems.append(str(exc))
                continue
            if note is None:
                continue
            body = note.pop("body")
            if needle.startswith("#"):
                if not any(tag.startswith(needle[1:]) for tag in note["tags"]):
                    continue
            elif needle not in "\n".join((note["title"], *note["tags"], body)).lower():
                continue
            rows.append({**note, "preview": _preview(body)})
        rows.sort(key=lambda row: (row["updated"], row["id"]), reverse=True)
        rows.sort(key=lambda row: not row["pinned"])
        return {"notes": rows, "problems": problems}

    def note(self, note_id: Any) -> dict:
        self._note_path(note_id)
        note = self._load_note(str(note_id), self._key())
        if note is None:
            raise ValueError("that note no longer exists")
        return note

    def save_note(self, note_id: Any = "", *, title: Any = "", body: Any = "",
                  tags: Any = None, pinned: Any = False, rev: Any = "") -> dict:
        """Create (no id) or replace a note. ``rev`` is the one last read."""
        note = {"title": _line(title, "title", MAX_TITLE), "body": _block(body, "note"),
                "tags": _tags(tags), "pinned": pinned is True}
        if len(note["body"].encode("utf-8")) > MAX_NOTE_BYTES:
            raise ValueError(f"a note holds {MAX_NOTE_BYTES // 1024} KB at most")
        with self._writing() as key:
            now = _now()
            if note_id:
                self._note_path(note_id)
                stored = self._load_note(str(note_id), key)
                if stored is None:
                    raise ValueError("that note no longer exists")
                _same(stored["rev"], rev or "", "note")
                note_id, created = str(note_id), stored["created"] or now
            else:
                if len(self._stems(self.notes_dir, ".md", _NOTE_STEM)) >= MAX_NOTES:
                    raise ValueError(f"the Planner holds {MAX_NOTES:,} notes at most")
                note_id, created = _new_id(), now
            note.update(created=created, updated=now)
            self._write(self._note_path(note_id), render_note(note), key)
            return self._load_note(note_id, key)

    def delete_note(self, note_id: Any, *, rev: Any = None) -> dict:
        path = self._note_path(note_id)
        with self._writing() as key:
            if rev is not None and (stored := self._load_note(str(note_id), key)):
                _same(stored["rev"], rev, "note")
            if not self._remove(path):
                raise ValueError("that note no longer exists")
        return {"deleted": True, "id": str(note_id)}

    # -- calendar -------------------------------------------------------
    def _load_month(self, month: str, key: bytes | None) -> list[dict]:
        base = self.calendar_dir / f"{month}.json"
        text = self._read(base, key)
        if text is None:
            return []
        try:
            data = json.loads(text)
            rows = []
            for row in data["events"]:
                if not _ID.match(str(row["id"])):
                    raise ValueError("bad event id")
                rows.append({"id": row["id"], **clean_event(row),
                             "created": str(row.get("created") or ""),
                             "updated": str(row.get("updated") or "")})
            return rows
        except (ValueError, KeyError, TypeError, RecursionError) as exc:
            raise PlannerUnreadable(
                f"{base.name} can't be read; it was left as it is") from exc

    def _save_month(self, month: str, rows: list[dict], key: bytes | None) -> None:
        base = self.calendar_dir / f"{month}.json"
        if not rows:
            self._remove(base)
            return
        rows = sorted(rows, key=lambda row: (row["start"], row["id"]))
        self._write(base, json.dumps({"schema": SCHEMA, "events": rows},
                                     ensure_ascii=False, indent=2) + "\n", key)

    def _load_calendar(self, key: bytes | None) -> tuple[dict[str, tuple[str, dict]], list[str]]:
        """{event id: (month, event)} plus the files that can't be read."""
        found: dict[str, tuple[str, dict]] = {}
        problems = []
        for month in self._stems(self.calendar_dir, ".json", _MONTH):
            try:
                rows = self._load_month(month, key)
            except PlannerUnreadable as exc:
                problems.append(str(exc))
                continue
            for row in rows:
                # A move between months that was cut short leaves two copies.
                seen = found.get(row["id"])
                if seen is None or row["updated"] > seen[1]["updated"]:
                    found[row["id"]] = (month, row)
        return found, problems

    def events(self, start: Any, end: Any) -> dict:
        """Everything on the days start..end, repeats expanded, in order."""
        first, last = _day(start, "start"), _day(end, "end")
        if last < first or (last - first).days > MAX_RANGE_DAYS:
            raise ValueError("ask for a year or less")
        found, problems = self._load_calendar(self._key())
        rows: list[dict] = []
        truncated = False
        for _month, event in found.values():
            if truncated:
                break
            for row in occurrences(event, first, last):
                if len(rows) >= MAX_OCCURRENCES:
                    truncated = True
                    break
                rows.append(row)
        rows.sort(key=lambda row: (row["start"][:10], not row["all_day"],
                                   row["start"], row["title"].lower(), row["id"]))
        return {"events": rows, "problems": problems, "truncated": truncated}

    def due(self, after: datetime, until: datetime) -> list[dict]:
        """Occurrences whose reminder falls in (after, until], oldest first, each with its ``due`` time.

        A reminder that was already past when its event was last saved is left
        out: adding this morning's meeting at noon should not ring.
        """
        first = after.astimezone().date()
        last = until.astimezone().date() + timedelta(days=1)       # reminders come at most a day early
        found, _problems = self._load_calendar(self._key())
        rows = []
        for _month, event in found.values():
            if event["remind"] == "none":
                continue
            try:
                saved = datetime.fromisoformat(event["updated"]) - timedelta(seconds=90)
                saved = saved.astimezone(timezone.utc)
            except ValueError:                                     # written by hand
                saved = after
            for row in occurrences(event, first, last):
                moment = reminder_time(row)
                if after < moment <= until and moment >= saved:
                    rows.append({**row, "due": moment})
        rows.sort(key=lambda row: (row["due"], row["start"], row["id"]))
        return rows

    def event(self, event_id: Any) -> dict:
        """One stored event (a repeat as a whole, not one day of it)."""
        found, _problems = self._load_calendar(self._key())
        if str(event_id or "") not in found:
            raise ValueError("that event no longer exists")
        return found[str(event_id)][1]

    def save_event(self, data: Any, event_id: Any = "", *, updated: Any = None) -> dict:
        """Create (no id) or replace an event. Editing a repeat edits it all.

        ``updated`` is the value last read; a different one on disk is refused.
        """
        event = clean_event(data)
        with self._writing() as key:
            found, _problems = self._load_calendar(key)
            now = _now()
            old_month = ""
            if event_id:
                if str(event_id) not in found:
                    raise ValueError("that event no longer exists")
                old_month, stored = found[str(event_id)]
                _same(stored["updated"], updated, "event")
                event_id, created = stored["id"], stored["created"] or now
                if (event["repeat"] == stored["repeat"]
                        and event["repeat"] != "none"
                        and (not isinstance(data, dict) or "skip" not in data)):
                    event["skip"] = stored["skip"]
            else:
                if len(found) >= MAX_EVENTS:
                    raise ValueError(f"the Planner holds {MAX_EVENTS:,} events at most")
                event_id, created = _new_id(), now
            event = {"id": event_id, **event, "created": created, "updated": now}
            self._put_event(event, old_month, key)
        return event

    def _put_event(self, event: dict, old_month: str, key: bytes | None) -> None:
        month = event["start"][:7]
        kept = [row for row in self._load_month(month, key) if row["id"] != event["id"]]
        self._save_month(month, kept + [event], key)
        if old_month and old_month != month:
            rows = self._load_month(old_month, key)
            self._save_month(old_month, [r for r in rows if r["id"] != event["id"]], key)

    def skip_event(self, event_id: Any, day: Any, *, updated: Any = None) -> dict:
        """Take one day out of a repeating event."""
        skipped = _day(day, "day")
        with self._writing() as key:
            found, _problems = self._load_calendar(key)
            if str(event_id or "") not in found:
                raise ValueError("that event no longer exists")
            month, event = found[str(event_id)]
            _same(event["updated"], updated, "event")
            if event["repeat"] == "none":
                raise ValueError("that event doesn't repeat; delete it instead")
            if not any(row["day"] == skipped.isoformat()
                       for row in occurrences(event, skipped, skipped)):
                raise ValueError("the event isn't on that day")
            cleaned = clean_event({**event, "skip": [*event["skip"], skipped.isoformat()]})
            self._put_event({**event, **cleaned, "updated": _now()}, month, key)
        return {"skipped": skipped.isoformat(), "id": event["id"]}

    def delete_event(self, event_id: Any, *, updated: Any = None) -> dict:
        text = str(event_id or "")
        with self._writing() as key:
            found, _problems = self._load_calendar(key)
            if text not in found:
                raise ValueError("that event no longer exists")
            _same(found[text][1]["updated"], updated, "event")
            for month in self._stems(self.calendar_dir, ".json", _MONTH):
                try:
                    rows = self._load_month(month, key)
                except PlannerUnreadable:
                    continue
                kept = [row for row in rows if row["id"] != text]
                if len(kept) != len(rows):
                    self._save_month(month, kept, key)
        return {"deleted": True, "id": text}

    # -- summary and encryption -----------------------------------------
    def overview(self, today: Any, days: int = 14) -> dict:
        first = _day(today, "today")
        try:
            key = self._key()
        except PlannerLocked as exc:
            return {"locked": True, "encrypted": True, "error": str(exc), "root": str(self.root)}
        notes = self.notes()
        ahead = self.events(first.isoformat(), (first + timedelta(days=days)).isoformat())
        tags: dict[str, int] = {}
        for note in notes["notes"]:
            for tag in note["tags"]:
                tags[tag] = tags.get(tag, 0) + 1
        return {
            "locked": False, "encrypted": key is not None, "root": str(self.root),
            "notes": len(notes["notes"]), "upcoming": ahead["events"][:8],
            "tags": [{"tag": tag, "count": count} for tag, count
                     in sorted(tags.items(), key=lambda row: (-row[1], row[0]))],
            "problems": notes["problems"] + ahead["problems"],
        }

    def migrate(self, *, apply: bool = False, rollback: bool = False) -> dict:
        """Seal every plaintext file, or with ``rollback`` write plaintext back.

        A dry run unless ``apply``. The old copy goes only after the new one
        has been read back, so an interrupted run can simply be repeated.
        """
        done, skipped = 0, []
        with self._writing() as key:
            if key is None:
                raise ValueError("no state key; run `cerys-desktop state init` first")
            bases = ([self.notes_dir / f"{s}.md" for s in
                      self._stems(self.notes_dir, ".md", _NOTE_STEM)]
                     + [self.calendar_dir / f"{s}.json" for s in
                        self._stems(self.calendar_dir, ".json", _MONTH)])
            for base in bases:
                sealed = base.with_name(base.name + ".enc")
                # Both copies exist only after an interrupted run; finish it.
                if not (sealed.exists() if rollback else base.exists()):
                    continue
                try:
                    text = self._read(base, key)
                    if apply and rollback:
                        self._write(base, text, None)
                        if state_crypto._read_private(base) != text.encode("utf-8"):
                            raise ValueError("the plaintext copy did not read back")
                        sealed.unlink()
                    elif apply:
                        self._write(base, text, key)
                except (OSError, ValueError):
                    skipped.append(base.name)
                    continue
                done += 1
        return {"applied": bool(apply), "rollback": bool(rollback),
                "files": done, "skipped": skipped}
