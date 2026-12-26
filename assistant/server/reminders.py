"""Reminders, timers and alarms.

Cerys creates them with a tool; a background task checks due ones every `[reminders] check_seconds`
and sends a Web Push notification when the phone has notifications enabled. If it doesn't, the
reminder stays due and the app shows it the next time it is opened. Times are stored as UTC epoch
seconds; the model passes ISO 8601 with an offset (or "in 10 minutes").
"""
import asyncio
import logging
import re
import time
from datetime import datetime, timedelta

from . import db, push
from .config import settings

log = logging.getLogger("assistant.reminders")
CHECK_SECONDS = int(settings.get("reminders", {}).get("check_seconds", 15))
MAX_UPCOMING = int(settings.get("reminders", {}).get("max_upcoming", 200))
KINDS = ("reminder", "timer", "alarm")
_REL = re.compile(r"(?:in\s+)?(\d+(?:\.\d+)?)\s*"
                  r"(s|sec|secs|second|seconds|m|min|mins|minute|minutes|h|hr|hrs|hour|hours|d|day|days)\b",
                  re.IGNORECASE)
_UNIT = {"s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
         "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
         "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
         "d": 86400, "day": 86400, "days": 86400}
_CLOCK = re.compile(r"(?:(today|tomorrow)\s+)?(?:at\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)?",
                    re.IGNORECASE)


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
    text = str(value).strip()
    if not text:
        raise ValueError("a time is required")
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
    raise ValueError("could not understand that time; use an ISO 8601 time or 'in 10 minutes'")


def friendly(ts: float) -> str:
    return time.strftime("%a, %b %-d, %-I:%M %p", time.localtime(ts))


def create(text: str, when: str, kind: str = "reminder", conversation_id: int | None = None) -> dict:
    text = " ".join(str(text).split()).strip()
    if not text:
        raise ValueError("a reminder needs some text")
    if len(text) > 500:
        raise ValueError("the reminder text is too long (max 500 characters)")
    kind = kind if kind in KINDS else "reminder"
    due = parse_when(when)
    if due < time.time() - 60:
        raise ValueError("that time is in the past")
    if due > time.time() + 5 * 365 * 86400:
        raise ValueError("that is too far in the future")
    if db.count_reminders() >= int(settings.get("privacy", {}).get("max_reminders", 500)):
        raise ValueError("there are too many reminders; cancel one first")
    rid = db.add_reminder(text, due, kind, conversation_id)
    return db.get_reminder(rid)


def cancel(rid: int) -> bool:
    return db.delete_reminder(int(rid))


def upcoming_text() -> str:
    rows = db.list_reminders(MAX_UPCOMING)
    if not rows:
        return "No upcoming reminders."
    return "\n".join(f"#{r['id']} {r['kind']} due {friendly(r['due'])}: {r['text']}" for r in rows)


def _body(r: dict) -> tuple[str, str]:
    when = friendly(r["due"])
    kind = {"reminder": "Reminder", "timer": "Timer", "alarm": "Alarm"}.get(r["kind"], "Reminder")
    return kind, f"{r['text']} ({when})"


async def check_once() -> int:
    due = db.due_reminders()
    sent = 0
    for r in due:
        title, body = _body(r)
        n = await asyncio.to_thread(push.notify, title, body, tag=f"cerys-{r['id']}",
                                    url="/", alarm=r["kind"] == "alarm")
        if n:
            db.mark_reminder_notified(r["id"])
            sent += n
        else:
            log.info("reminder %s is due; no push subscription, waiting for the app", r["id"])
        # On Telegram only that there is one. It isn't marked as told by that: the app still shows what it says.
        from . import telegram                  # it imports the tools, and they import this
        telegram.notice({"timer": "A timer is done.", "alarm": "An alarm is going off."}.get(r["kind"], "A reminder is due.") + " It's in the Cerys app.",
                        once=f"reminder-{r['id']}-{int(r['due'])}")
    return sent


async def loop() -> None:
    while True:
        await asyncio.sleep(CHECK_SECONDS)
        try:
            await check_once()
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("reminder check failed")
