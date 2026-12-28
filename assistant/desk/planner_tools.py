"""Cerys's Planner tools: the owner's calendar and notes in Cerys Desktop.

The owner's rules: she reads and adds freely, asks before every change or delete, and nothing from the
Planner goes to a cloud model.

- Changes and deletes are on Safety's hard floor (safety.py PLANNER_ASK), so trust and auto mode ask too.
- The question is built here from what is stored, not from what the model says about it (`describe`). The call then
  runs only if that exact change to that exact version was shown; anything else is refused, whatever path it took.
- Every tool refuses when the model in use isn't on this machine, and in headless runs: their answers go back to a
  program (a job), not to the owner.
- Subagents don't get these tools (subagents.ROLE_TOOLS).

cerys.py binds `headless` and `model` at startup; unbound means refuse. The store is imported on first use.

The phone and voice brain loads this file too (server/tools/planner.py) and replaces `closed`, `phrase` and `hidden`
with its own; it asks with its confirmation cards instead of `describe`. Keep other desk imports out of here.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from urllib.parse import urlsplit

headless = lambda: True                    # noqa: E731 - bound by cerys.py
model = lambda: ("", "")                   # noqa: E731 - bound by cerys.py: (provider, id)

store_key = None                           # bound by the phone's side (server/tools/planner.py): its own unlock's key

MAX_ROWS = 100
MAX_TEXT = 16_000                          # characters of one note shown to her
SHOWN = 600                                # characters of new text shown in a question
_CLOCK = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")
_ITEM = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s")
_shown: set[str] = set()                   # changes the owner has been asked about (hash-free, in memory, capped)


# -- where she may use it --------------------------------------------------------------------------------------------
def closed() -> str | None:
    """Why the Planner is closed to her right now, or None."""
    if headless():
        return "the Planner is only open while you are talking with the owner, not in headless runs"
    import config
    provider = model()[0]
    cfg = config.load()
    if provider == "api":                  # a model the owner added: open only if it runs on this computer
        import llm
        return None if llm.is_local(model()) else \
            "the Planner stays on this computer, and the model in use runs somewhere else"
    url = {"cerys": cfg.get("cerys_url"), "ollama": cfg.get("ollama_url")}.get(provider) or ""
    host = (urlsplit(str(url)).hostname or "").lower()
    if not (config.is_local(provider)
            and (host in ("127.0.0.1", "localhost", "::1") or host in config.own_hosts())):
        return "the Planner stays on this computer, and the model in use runs somewhere else"
    return None


def phrase(text: str, now: datetime) -> float:
    """'tomorrow at 3 pm' as an epoch, or a ValueError."""
    import schedules
    return schedules.parse_when(text, now)


def hidden(text: str) -> bool:
    """Whether some of this text was blanked out before she saw it."""
    from safety import redact
    return redact(text) != text


def _store():
    if why := closed():
        raise ValueError(why)
    try:
        from shared.planner import PlannerStore
    except ImportError:
        raise ValueError("Cerys Desktop isn't installed here") from None
    return PlannerStore(key=store_key) if store_key else PlannerStore()


def _tool(fn):
    def run(**kwargs) -> str:
        try:
            return fn(**kwargs)
        except (ValueError, OSError) as exc:
            return f"Error: {exc}"
    run.__name__, run.__doc__ = fn.__name__, fn.__doc__
    return run


# -- words -----------------------------------------------------------------------------------------------------------
def _today() -> str:
    return f"{datetime.now():%A %Y-%m-%d %H:%M}"


def _given(value) -> bool:
    return value not in (None, "")


def _one(value) -> str:
    """One printable line, as the store keeps titles: nothing can start a new line in the owner's question."""
    return " ".join("".join(ch if ch.isprintable() else " " for ch in str(value)).split())


def _clear(value) -> str:
    """'none' empties a field; an empty argument means "leave it" (models send those for optional ones)."""
    text = str(value).strip()
    return "" if text.lower() == "none" else text


def _when(value, day: str = "") -> tuple[str, str]:
    """(day, time) from '2026-12-24', '2026-12-24 15:00', '15:00' (on `day`), or 'tomorrow at 3 pm'. A time of ''
    means all day."""
    text = str(value).strip()
    if m := _CLOCK.match(text):
        if day:
            return day, f"{int(m[1]):02d}:{m[2]}"
        raise ValueError(f"give the day too, like 2026-12-24 {text}. It is {_today()} now")
    if text.lower() in ("today", "tomorrow"):
        return (date.today() + timedelta(days=text.lower() == "tomorrow")).isoformat(), ""
    try:
        return date.fromisoformat(text).isoformat(), ""
    except ValueError:
        pass
    try:
        moment = datetime.fromisoformat(text)
        if moment.tzinfo:
            moment = moment.astimezone()
        return moment.date().isoformat(), f"{moment:%H:%M}"
    except ValueError:
        pass
    # Phrases only: its ISO reading uses today's UTC offset, which is an hour off across a daylight-saving change.
    now = datetime.now().astimezone()
    try:
        moment = datetime.fromtimestamp(phrase(text, now), now.tzinfo)
    except (ValueError, OverflowError, OSError):
        raise ValueError(f"can't read the time {text!r}; use 2026-12-24 or 2026-12-24 15:00. It is {_today()} now") from None
    return moment.date().isoformat(), f"{moment:%H:%M}"


def _stamp(day: str, clock: str) -> str:
    return f"{day}T{clock}" if clock else day


def _date(day: str) -> str:
    return f"{date.fromisoformat(day):%a %Y-%m-%d}"


def _span(event: dict) -> str:
    start, end = event["start"], event["end"]
    if event["all_day"]:
        text = f"{_date(start)}, all day" if start == end else f"{_date(start)} to {_date(end)}, all day"
    elif start[:10] == end[:10]:
        text = f"{_date(start[:10])} {start[11:]}-{end[11:]}"
    else:
        text = f"{_date(start[:10])} {start[11:]} to {_date(end[:10])} {end[11:]}"
    if event["repeat"] != "none":
        text += f", repeats {event['repeat']}" + (f" until {event['until']}" if event["until"] else "")
    return text


def _remind(value) -> str:
    """A reminder as the store words it, from the ways a model may put it: '10', '10 minutes before', '18:00'."""
    from shared.planner import REMINDERS
    text = " ".join(_one(value).lower().split())
    if text in ("0", "none", "no", "off"):
        return "at start" if text == "0" else "none"
    if m := _CLOCK.match(text):
        return f"same day {int(m[1]):02d}:{m[2]}"
    text = text.removesuffix(" before").replace("60 minutes", "1 hour").replace("24 hours", "1 day")
    return {str(minutes): word for word, minutes in REMINDERS.items()}.get(text, text)


def _reminds(event: dict) -> str:
    word = event["remind"]
    return word if event["all_day"] or word in ("none", "at start") else f"{word} before"


def _reminder_note(event: dict) -> str:
    """For her answer: a reminder nothing will show is worth saying."""
    if event["remind"] == "none":
        return ""
    from shared import planner_remind
    off = "" if planner_remind.status()["on"] else (" (but event reminders are turned off in Cerys Desktop's Planner, so it won't "
                                                    "show until the owner turns them on there)")
    return f", reminder {_reminds(event)}{off}"


def _quote(text: str, limit: int = SHOWN) -> str:
    """Text inside a question: printable, capped, and marked line by line so it can't pass for the question itself."""
    clean = "".join(ch if ch.isprintable() or ch == "\n" else " " for ch in text)
    cut = clean[:limit] + (f"… ({len(clean) - limit:,} more characters)" if len(clean) > limit else "")
    return "\n".join(f"  | {line}" for line in cut.split("\n"))


def _joined(body: str, more: str) -> str:
    """A new list item goes straight under the list; anything else starts a new paragraph."""
    if not body.strip():
        return more
    lists = _ITEM.match(body.rsplit("\n", 1)[-1]) and _ITEM.match(more)
    return body + ("\n" if lists else "\n\n") + more


def _name(row: dict) -> str:
    return f"“{_one(row['title']) or 'Untitled note'}”"


# -- reading and adding: free ----------------------------------------------------------------------------------------
def planner_agenda(start: str = "", end: str = "") -> str:
    store = _store()
    first = _when(start)[0] if _given(start) else date.today().isoformat()
    if _given(end):
        last = _when(end)[0]
    else:
        last = first if _given(start) else (date.today() + timedelta(days=7)).isoformat()
    found = store.events(first, last)
    lines = [f"Now: {_today()}", f"Calendar, {_date(first)}" + (f" to {_date(last)}" if last != first else "") + ":"]
    for event in found["events"][:MAX_ROWS]:
        lines.append(f"- {_span(event)}: {event['title']}" + (f" @ {event['location']}" if event["location"] else "")
                     + (f", reminder {_reminds(event)}" if event["remind"] != "none" else "")
                     + f" [event:{event['id']}]")
        if event["details"]:
            lines.append(_quote(event["details"], 300))
    if not found["events"]:
        lines.append("Nothing planned.")
    if len(found["events"]) > MAX_ROWS or found["truncated"]:
        lines.append(f"Only the first {MAX_ROWS} are listed; ask for fewer days.")
    return "\n".join(lines + [f"Warning: {p}" for p in found["problems"]])


def planner_notes(query: str = "", item: str = "") -> str:
    store = _store()
    if _given(item):
        note = store.note(_parse(item, "note")[1])
        body = note["body"][:MAX_TEXT]
        more = f"\n[Only the first {MAX_TEXT:,} of {len(note['body']):,} characters are shown.]" if len(note["body"]) > MAX_TEXT else ""
        return (f"{note['title'] or 'Untitled note'} [note:{note['id']}]\ntags: {', '.join(note['tags']) or 'none'} · "
                f"changed {note['updated'][:16]}\n\n{body}{more}")
    found = store.notes(query)
    lines = [f"- {n['title'] or 'Untitled note'} [note:{n['id']}]" + "".join(f" #{t}" for t in n["tags"])
             + (f": {n['preview']}" if n["preview"] else "") for n in found["notes"][:MAX_ROWS]]
    if not lines:
        lines = ["No note matches." if _given(query) else "No notes yet."]
    if len(found["notes"]) > MAX_ROWS:
        lines.append(f"{len(found['notes']) - MAX_ROWS} more; search to narrow it down.")
    return "\n".join(lines + [f"Warning: {p}" for p in found["problems"]])


def planner_add(kind: str, title: str = "", start: str = "", end: str = "", repeat: str = "", until: str = "",
                location: str = "", text: str = "", tags: str = "", remind: str = "") -> str:
    store = _store()
    kind = str(kind).strip().lower()
    if kind == "note":
        if not (str(title or "").strip() or str(text or "").strip()):
            raise ValueError("a note needs a title or text")
        note = store.save_note(title=title, body=text, tags=_tags(tags))
        return f"Added the note {_name(note)} [note:{note['id']}]"
    if kind != "event":
        raise ValueError("kind is event or note")
    if not _given(start):
        raise ValueError(f"an event needs a start. It is {_today()} now")
    event = store.save_event(_times({
        "title": title, "location": location, "details": text, "repeat": str(repeat or "none").lower(),
        "until": _when(until)[0] if _given(until) and _clear(until) else "",
        "remind": _remind(remind) if _given(remind) else "none"}, start, end, None))
    return f"Added the event {_name(event)}, {_span(event)}{_reminder_note(event)} [event:{event['id']}]"


def _tags(value) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [_one(tag) for tag in value]
    return [_one(tag) for tag in _clear(value or "").split(",") if tag.strip()]


def _times(event: dict, start, end, old: dict | None) -> dict:
    """Put start and end on an event. Without an end it keeps its length (an hour when new)."""
    if not _given(start) and not _given(end):
        return event
    if _given(start):
        day, clock = _when(start, old["start"][:10] if old else "")
    else:
        day, clock = old["start"][:10], old["start"][11:]
    if _given(end):
        last, close = _when(end, day)
        if bool(close) != bool(clock):
            raise ValueError("give a time for both the start and the end, or for neither")
    elif clock:
        length = timedelta(hours=1)
        if old and not old["all_day"]:
            length = datetime.fromisoformat(old["end"]) - datetime.fromisoformat(old["start"])
        stop = datetime.fromisoformat(f"{day}T{clock}") + length
        last, close = stop.date().isoformat(), f"{stop:%H:%M}"
    else:
        days = (date.fromisoformat(old["end"][:10]) - date.fromisoformat(old["start"][:10])).days if old else 0
        last, close = (date.fromisoformat(day) + timedelta(days=days)).isoformat(), ""
    return {**event, "all_day": not clock, "start": _stamp(day, clock), "end": _stamp(last, close)}


# -- changing and deleting: only what the owner was shown ------------------------------------------------------------
def _parse(item, want: str = "") -> tuple[str, str]:
    kind, colon, ident = str(item or "").strip().strip("[]").partition(":")
    if not colon or kind not in ("event", "note") or (want and kind != want):
        raise ValueError(f"item is an id like {want or 'event'}:20261224-… from planner_agenda or planner_notes")
    return kind, ident.strip()


def _plan_change(item: str = "", title: str = "", start: str = "", end: str = "", repeat: str = "", until: str = "",
                 location: str = "", text: str = "", append: str = "", tags: str = "", skip_day: str = "",
                 remind: str = ""):
    """(question, version, run) for one change. Nothing is written until run()."""
    store = _store()
    kind, ident = _parse(item)
    lines: list[str] = []
    if kind == "note":
        old = store.note(ident)
        new = {"title": old["title"], "body": old["body"], "tags": old["tags"]}
        if any(map(_given, (start, end, repeat, until, location, skip_day, remind))):
            raise ValueError("a note only has a title, text and tags")
        if _given(title):
            new["title"] = _one(title)
            lines.append(f"title: {_name(old)} becomes “{new['title']}”")
        if _given(tags):
            new["tags"] = _tags(tags)
            lines.append(f"tags: {', '.join(old['tags']) or 'none'} becomes {', '.join(new['tags']) or 'none'}")
        if _given(text):
            if len(old["body"]) > MAX_TEXT or hidden(old["body"]):
                raise ValueError("you were not shown all of this note, so replacing its text would lose some of it; "
                                 "use append, or ask the owner to edit it")
            new["body"] = str(text)
            lines.append(f"all of its text ({len(old['body']):,} characters) is replaced by:\n{_quote(new['body'])}")
        if _given(append):
            new["body"] = _joined(new["body"].rstrip("\n"), str(append).strip("\n"))
            lines.append(f"added at the end:\n{_quote(str(append))}")
        version = old["rev"]

        def run() -> str:
            note = store.save_note(ident, **new, pinned=old["pinned"], rev=version)
            return f"Changed the note {_name(note)} [note:{ident}]"
        what = f"the note {_name(old)}"
    else:
        old = store.event(ident)
        version = old["updated"]
        what = f"the event {_name(old)} ({_span(old)})"
        if _given(append) or _given(tags):
            raise ValueError("append and tags are for notes; use text for an event's details")
        if _given(skip_day):
            if any(map(_given, (title, start, end, repeat, until, location, text, remind))):
                raise ValueError("skip_day can't be combined with other changes")
            day = _when(skip_day)[0]

            def run() -> str:
                store.skip_event(ident, day, updated=version)
                return f"Took {_date(day)} out of {_name(old)} [event:{ident}]"
            return f"take {_date(day)} out of {what}", version, run
        new = dict(old)
        if _given(title):
            new["title"] = _one(title)
            lines.append(f"title: “{new['title']}”")
        if _given(repeat):
            new["repeat"] = _one(repeat).lower()
        if _given(until):
            new["until"] = _when(until)[0] if _clear(until) else ""
        new = _times(new, start, end, old)
        if _given(remind):
            new["remind"] = _remind(remind)
        elif new["all_day"] != old["all_day"]:
            new["remind"] = "none"                       # the old one makes no sense for the new kind; the owner sees it go
        from shared.planner import clean_event
        clean = clean_event(new)
        if _span(clean) != _span(old):
            lines.append(f"when: {_span(clean)}")
        if clean["remind"] != old["remind"]:
            lines.append(f"reminder: {_reminds(old)} becomes {_reminds(clean)}")
        if _given(location):
            new["location"] = _one(_clear(location))
            lines.append(f"location: {old['location'] or 'none'} becomes {new['location'] or 'none'}")
        if _given(text):
            new["details"] = _clear(text)
            lines.append(f"details become:\n{_quote(new['details'])}")
        if lines and old["repeat"] != "none":
            lines.append("it repeats, so this changes every day it is on")

        def run() -> str:
            event = store.save_event(new, ident, updated=version)
            return f"Changed the event {_name(event)}, {_span(event)}{_reminder_note(event)} [event:{ident}]"
    if not lines:
        raise ValueError("nothing to change; pass the fields that should be different")
    return f"change {what} in the Planner\n" + "\n".join(lines), version, run


def _plan_delete(item: str = ""):
    store = _store()
    kind, ident = _parse(item)
    if kind == "note":
        old = store.note(ident)
        version = old["rev"]
        question = f"delete the note {_name(old)} from the Planner for good ({len(old['body']):,} characters)"
        delete = lambda: store.delete_note(ident, rev=version)                      # noqa: E731
    else:
        old = store.event(ident)
        version = old["updated"]
        question = f"delete the event {_name(old)} ({_span(old)}) from the Planner for good"
        if old["repeat"] != "none":
            question += "\nit repeats, so every day it is on goes, past and future"
        delete = lambda: store.delete_event(ident, updated=version)                 # noqa: E731

    def run() -> str:
        delete()
        return f"Deleted the {kind} {_name(old)}"
    return question, version, run


_PLANS = {"planner_change": _plan_change, "planner_delete": _plan_delete}


def _ticket(tool: str, args: dict, version: str) -> str:
    return json.dumps([tool, args, version], sort_keys=True, default=str)


def describe(tool: str, args: dict) -> str | None:
    """The owner's question for a change or delete. None when the call can't do anything (it then says why itself)."""
    args = dict(args or {})
    try:
        question, version, _run = _PLANS[tool](**args)
    except (ValueError, OSError, TypeError):
        return None
    if len(_shown) > 200:
        _shown.clear()
    _shown.add(_ticket(tool, args, version))
    return question


def _run_asked(tool: str, args: dict) -> str:
    _question, version, run = _PLANS[tool](**args)
    ticket = _ticket(tool, args, version)
    if ticket not in _shown:
        return ("Error: the owner hasn't approved exactly this. It may have changed since they were asked; "
                "read it again and call the tool again")
    _shown.discard(ticket)
    return run()


@_tool
def tool_planner_change(**kwargs) -> str:
    return _run_asked("planner_change", kwargs)


@_tool
def tool_planner_delete(**kwargs) -> str:
    return _run_asked("planner_delete", kwargs)


tool_planner_agenda = _tool(planner_agenda)
tool_planner_notes = _tool(planner_notes)
tool_planner_add = _tool(planner_add)
