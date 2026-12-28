"""Scheduled tasks ("cronjobs"): the brain's always-on runner for the Planner's tasks.

Two kinds:
  * command — an automated shell command (no model). It is accepted only if the hands policy would
    run it on its own (``classify`` == "auto"); anything that would need a confirmation tap is refused
    at creation, because nobody is there to tap when it fires. It is re-checked at run time too.
  * ai — a prompt she carries out. It runs only when the GPU is free (no live conversation, no model
    switch), on her engine, with no tools in this first version (so an unattended run can neither change
    anything nor send anything); tool-using AI tasks are a later step.

The runner lives here because the brain service is always up when the PC is on and is **not** sealed by
Cerys Desktop's lock, so tasks still fire while Cerys Desktop is locked (the Planner is only the editor for them). The
store is an owner-only JSON file under the data dir (0600 in a 0700 dir, atomic writes, symlink refusal,
capped, run-logs pruned), mirroring server/reminders.py + desk/goals.py.

Rails: a global on/off switch (**off until the owner turns it on**); each task enabled/paused on its own;
one run at a time per task (no overlap), ``MAX_AT_ONCE`` tasks at a time and one AI task at a time; a
per-task time limit; a missed run (PC off/asleep, or no turn on the GPU) is caught up only if it is at most
``catch_up_grace_s`` late, else it is skipped, always; a short capped run-log; results are secret-scrubbed.
The store is read again when a run starts, so a switch, pause, change or delete counts at once. The next
run is written down before a run starts, so a restart of the brain never does the same run twice.

The owner approves a task and its limits when it is created; she never creates, changes or enables one
without their tap (the schedule_task tool needs confirmation; the API is called by their own UI). Trust mode
lets nearly every command through, so one that can delete files or send data out (``risks``) also stays
paused until the owner approves exactly that, in Cerys Desktop, on the phone or with /tasks. She has no way to do it.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path

from . import memory, permissions
from .config import DATA_DIR, settings

log = logging.getLogger("assistant.scheduled")

S = settings.get("scheduler", {})
CHECK_SECONDS = int(S.get("check_seconds", 20))
CATCH_UP_GRACE = int(S.get("catch_up_grace_s", 3600))      # a run >1 h late is skipped, not caught up
KINDS = ("command", "ai")
REPEATS = ("once", "hourly", "daily", "weekday", "weekly")
NOTIFY = ("never", "on_fail", "always")
MAX_TASKS = 100
MAX_NAME = 120
MAX_BODY = 4000          # a command line or an AI prompt
MAX_CWD = 1000
MAX_RESULT = 2000        # how much of a run's output is kept
MAX_LOG = 10             # run-log entries kept per task
MIN_TIMEOUT, MAX_TIMEOUT, DEF_TIMEOUT = 5, 3600, 300
AI_MAX_TOKENS = int(S.get("ai_max_tokens", 1000))
ON_TIME_S = max(120, 3 * CHECK_SECONDS)    # later than this is a missed run (the check itself is never exact)
MAX_AT_ONCE = 3                            # a long backup must not hold up everything else
RUN_NOW_WAIT_S = 6.0                       # "Run now" answers with the result if it is there by then

_lock = threading.RLock()    # the store is read, changed and written by the app's threads and by the runner
_running: set[int] = set()   # task ids running right now (no overlap), in memory only
_ai: set[int] = set()        # those of them that use her engine
_waiting: set[int] = set()   # due, but waiting for the GPU or for a turn
_jobs: set = set()           # runs under way, so they aren't garbage-collected


class TaskError(ValueError):
    """A safe-to-show scheduler error."""


class TaskMissing(TaskError):
    """There is no such task."""


# What a command could do with nobody there to see it. Looked for in the whole line, so `bash -c "rm x"` counts and so
# does a harmless `echo rm`: that only costs the owner one more tap. What a script it starts does is not looked into.
_WORD = r"(?<![\w.-])(?:%s)(?![\w.-])"
_DELETES = re.compile(
    _WORD % r"rm|rmdir|unlink|shred|truncate|dd|trash|trash-put|trash-empty|prune|purge|git\s+clean|"
            r"rclone\s+(?:sync|delete|move)|(?:shutil\.)?rmtree|os\.(?:remove|unlink|rmdir)"
    + r"|(?<=\s)-(?:delete|-delete[\w-]*|-remove-source-files)\b|\.(?:unlink|rmdir)\(")
_SENDS = permissions.send_rule.SENDS      # one list with the guard after a private read


def risks(command: str) -> list[str]:
    """What the owner has to approve on its own before this command may run unattended, in plain words."""
    out = []
    for pattern, what in ((_DELETES, "delete files"), (_SENDS, "send data out")):
        if found := pattern.search(command or ""):
            out.append(f"can {what} ({' '.join(found.group(0).split()).rstrip('(')})")
    return out


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------
def store_path() -> Path:
    override = os.environ.get("CERYS_TASKS_FILE", "").strip()
    if override:
        return Path(override).expanduser()
    return DATA_DIR / "scheduled_tasks.json"


def _clip(text: str, limit: int) -> str:
    """Secrets taken out, and the middle when it is too long: how a run ended is what tells why it failed."""
    text = memory._redact(str(text or ""))
    if len(text) <= limit:
        return text
    head, note = limit // 4, "\n[… the middle is left out …]\n"
    return text[:head] + note + text[-(limit - head - len(note)):]


def _clean_task(row: dict) -> dict | None:
    try:
        tid = int(row["id"])
    except (TypeError, ValueError, KeyError):
        return None
    name = " ".join(str(row.get("name") or "").split())[:MAX_NAME]
    kind = row.get("kind") if row.get("kind") in KINDS else None
    if not name or tid < 1 or kind is None:
        return None
    try:
        sched = _clean_schedule(row.get("schedule") or {})
    except TaskError:
        return None
    rec = {
        "id": tid, "name": name, "kind": kind, "schedule": sched,
        "enabled": bool(row.get("enabled", False)),
        "catch_up": bool(row.get("catch_up", True)),
        "notify": row.get("notify") if row.get("notify") in NOTIFY else "on_fail",
        "timeout_s": _timeout(row.get("timeout_s")),
        "created": float(row.get("created") or time.time()),
        "updated": float(row.get("updated") or row.get("created") or time.time()),
        "last_run": (float(row["last_run"]) if row.get("last_run") else None),
        "last_status": row.get("last_status") if row.get("last_status") in ("ok", "error", "skipped") else None,
        "last_result": str(row.get("last_result") or "")[:MAX_RESULT],
        "next_run": (float(row["next_run"]) if row.get("next_run") else None),
        "log": [e for e in (row.get("log") or []) if isinstance(e, dict)][-MAX_LOG:],
    }
    if kind == "command":
        rec["command"] = str(row.get("command") or "")[:MAX_BODY]
        rec["cwd"] = str(row.get("cwd") or "")[:MAX_CWD]
        rec["approved"] = row.get("approved") is True        # the owner's second yes, for this very command
        if not rec["command"]:
            return None
    else:
        rec["prompt"] = str(row.get("prompt") or "")[:MAX_BODY]
        if not rec["prompt"]:
            return None
    return rec


def _timeout(value) -> int:
    try:
        return max(MIN_TIMEOUT, min(int(value), MAX_TIMEOUT))
    except (TypeError, ValueError):
        return DEF_TIMEOUT


def _clean_schedule(sched: dict) -> dict:
    if not isinstance(sched, dict):
        raise TaskError("a schedule is required")
    repeat = str(sched.get("repeat") or "").lower()
    if repeat not in REPEATS:
        raise TaskError(f"repeat must be one of: {', '.join(REPEATS)}")
    out: dict = {"repeat": repeat}
    if repeat == "hourly":
        out["minute"] = _int_in(sched.get("minute"), 0, 59, "minute")
    elif repeat == "once":
        out["at"] = _at_epoch(sched.get("at"))
    else:  # daily, weekday, weekly
        out["time"] = _hhmm(sched.get("time"))
        if repeat == "weekly":
            out["weekday"] = _int_in(sched.get("weekday"), 0, 6, "weekday (0=Mon..6=Sun)")
    return out


def _int_in(value, lo: int, hi: int, label: str) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise TaskError(f"{label} is required")
    if not lo <= n <= hi:
        raise TaskError(f"{label} must be {lo}..{hi}")
    return n


def _hhmm(value) -> str:
    text = str(value or "").strip()
    try:
        h, _, m = text.partition(":")
        hh, mm = int(h), int(m)
        if 0 <= hh <= 23 and 0 <= mm <= 59:
            return f"{hh:02d}:{mm:02d}"
    except (ValueError, TypeError):
        pass
    raise TaskError("time must look like 08:00 (24-hour)")


def _at_epoch(value) -> float:
    if isinstance(value, (int, float)) and not isinstance(value, bool) and value > 0:
        return float(value)                      # as it is stored
    text = str(value or "").strip()
    try:
        dt = datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        raise TaskError("a 'once' task needs a date and time like 2026-12-31T08:00")
    if dt.tzinfo is None:
        dt = dt.astimezone()
    return dt.timestamp()


def _damaged(path: Path) -> Path:
    """Where a list that can't be read is kept, so that it can be repaired by hand: one, the newest."""
    return path.with_name(path.name + ".damaged")


def _load() -> dict:
    path = store_path()
    if path.is_symlink():
        raise TaskError(f"refusing symlinked tasks file: {path}")
    data = {"enabled": False, "next_id": 1, "tasks": []}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            data["enabled"] = bool(raw.get("enabled", False))
            if isinstance(raw.get("next_id"), int) and raw["next_id"] >= 1:
                data["next_id"] = raw["next_id"]
            rows = [t for t in (_clean_task(r) for r in (raw.get("tasks") or []) if isinstance(r, dict)) if t]
            data["tasks"] = rows[-MAX_TASKS:]
            if data["tasks"]:
                data["next_id"] = max(data["next_id"], max(t["id"] for t in data["tasks"]) + 1)
    except FileNotFoundError:
        pass
    except OSError as e:
        raise TaskError(f"the list of tasks can't be read right now ({type(e).__name__})") from None      # not "no tasks": the next change would write that
    except (ValueError, TypeError):
        aside = _damaged(path)
        with contextlib.suppress(OSError):
            os.replace(path, aside)
            os.utime(aside)                          # its time to be deleted counts from now
        log.warning("the list of tasks was damaged; it is kept as %s, and a new one begins", aside.name)
    return data


def _save(data: dict) -> None:
    path = store_path()
    if path.is_symlink():
        raise TaskError(f"refusing symlinked tasks file: {path}")
    parent = path.parent
    if parent.is_symlink():
        raise TaskError(f"refusing symlinked data directory: {parent}")
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(parent, 0o700)
    except OSError:
        pass
    for t in data.get("tasks") or []:
        t["log"] = (t.get("log") or [])[-MAX_LOG:]
    data["tasks"] = (data.get("tasks") or [])[-MAX_TASKS:]
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(data, indent=2))
    try:
        os.chmod(tmp, 0o600)
    except OSError:
        pass
    os.replace(tmp, path)


def _find(data: dict, tid: int) -> dict:
    for t in data.get("tasks") or []:
        if t.get("id") == tid:
            return t
    raise TaskMissing(f"no scheduled task #{tid}")


def _parse_id(value) -> int:
    try:
        tid = int(str(value).strip().lstrip("#"))
    except (TypeError, ValueError):
        raise TaskError(f"invalid task id: {value!r}")
    if tid < 1:
        raise TaskError(f"invalid task id: {value!r}")
    return tid


# ---------------------------------------------------------------------------
# Scheduling maths
# ---------------------------------------------------------------------------
def next_run(task: dict, after: float | None = None) -> float | None:
    """The next time this task should fire, strictly after ``after`` (None once a 'once' task is done)."""
    after = time.time() if after is None else after
    sched = task["schedule"]
    repeat = sched["repeat"]
    start = datetime.fromtimestamp(after)
    if repeat == "once":
        at = sched["at"]
        return at if at > after else None
    if repeat == "hourly":
        cand = start.replace(minute=sched["minute"], second=0, microsecond=0)
        while cand.timestamp() <= after:
            cand += timedelta(hours=1)
        return cand.timestamp()
    hh, mm = (int(x) for x in sched["time"].split(":"))
    cand = start.replace(hour=hh, minute=mm, second=0, microsecond=0)
    for _ in range(0, 370):
        if cand.timestamp() > after and _day_ok(cand, repeat, sched):
            return cand.timestamp()
        cand += timedelta(days=1)
        cand = cand.replace(hour=hh, minute=mm, second=0, microsecond=0)
    return None


def _day_ok(dt: datetime, repeat: str, sched: dict) -> bool:
    if repeat == "daily":
        return True
    if repeat == "weekday":
        return dt.weekday() < 5
    if repeat == "weekly":
        return dt.weekday() == sched.get("weekday", 0)
    return True


_DAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def when_text(sched: dict) -> str:
    """A cleaned schedule in words, the same on every screen: "every weekday at 8:00 AM"."""
    repeat = sched["repeat"]
    if repeat == "once":
        return f"once, {_friendly(sched['at'])}"
    if repeat == "hourly":
        return f"every hour at :{sched['minute']:02d}"
    hh, mm = (int(x) for x in sched["time"].split(":"))
    at = f"{hh % 12 or 12}:{mm:02d} {'AM' if hh < 12 else 'PM'}"
    day = {"daily": "day", "weekday": "weekday"}.get(repeat) or _DAYS[sched["weekday"]]
    return f"every {day} at {at}"


# ---------------------------------------------------------------------------
# Public: manage
# ---------------------------------------------------------------------------
def _needs_approval(t: dict) -> bool:
    return t["kind"] == "command" and not t.get("approved") and bool(risks(t["command"]))


def _view(t: dict) -> dict:
    """A task as the API/UI sees it (no change to the stored shape)."""
    return {**t, "when": when_text(t["schedule"]), "running": t["id"] in _running, "waiting": t["id"] in _waiting,
            "risks": risks(t["command"]) if t["kind"] == "command" else [], "needs_approval": _needs_approval(t)}


def list_tasks() -> dict:
    data = _load()
    return {"enabled": data["enabled"],
            "tasks": sorted((_view(t) for t in data["tasks"]), key=lambda t: t["id"])}


def get(tid) -> dict:
    return _view(_find(_load(), _parse_id(tid)))


def set_enabled(on: bool) -> dict:
    with _lock:
        data = _load()
        if on and not data["enabled"]:           # what came due while it was off was not missed: don't run it now
            now = time.time()
            for t in data["tasks"]:
                if t["enabled"]:
                    t["next_run"] = next_run(t, now)
                    t["enabled"] = t["next_run"] is not None
        data["enabled"] = bool(on)
        _save(data)
        return {"enabled": data["enabled"]}


def _checked_command(command: str, cwd: str) -> None:
    ok, reason = command_allowed(command, cwd)
    if not ok:
        raise TaskError(f"that command can't be a scheduled task: {reason}. A scheduled command must be "
                        "one I'd run on my own; anything that needs your tap can't run while you're away.")


def _plan(t: dict, now: float) -> None:
    """Set the next run. A one-off in the past would sit there and never run, so it is refused."""
    t["next_run"] = next_run(t, now) if t["enabled"] else None
    if t["enabled"] and t["next_run"] is None:
        raise TaskError("that time has already passed")


def create(name: str, kind: str, schedule: dict, *, command: str = "", cwd: str = "",
           prompt: str = "", enabled: bool = True, catch_up: bool = True,
           notify: str | None = None, timeout_s: int = DEF_TIMEOUT, approved: bool = False) -> dict:
    """A new task. A command that can delete or send stays paused until ``approved`` (see ``risks``)."""
    kind = str(kind or "").lower()
    if kind not in KINDS:
        raise TaskError(f"kind must be one of: {', '.join(KINDS)}")
    _clean_schedule(schedule)                    # says what is wrong with it
    if kind == "command":
        _checked_command(command, cwd)
    with _lock:
        data = _load()
        if len(data["tasks"]) >= MAX_TASKS:
            raise TaskError(f"there are already {MAX_TASKS} tasks; delete one first")
        tid = int(data.get("next_id") or 1)
        now = time.time()
        clean = _clean_task({
            "id": tid, "name": name, "kind": kind, "schedule": schedule, "enabled": enabled, "catch_up": catch_up,
            # an AI task is there for its answer; a command is only worth a message when it went wrong
            "notify": notify or ("always" if kind == "ai" else "on_fail"), "timeout_s": timeout_s,
            "command": command, "cwd": cwd, "prompt": prompt, "approved": approved, "created": now, "updated": now})
        if clean is None:
            raise TaskError("that task is missing something (name, kind, schedule, and a command or prompt)")
        _plan(clean, now)
        if _needs_approval(clean):
            clean["enabled"], clean["next_run"] = False, None
        data["tasks"].append(clean)
        data["next_id"] = tid + 1
        _save(data)
        return _view(clean)


_FIELDS = ("name", "enabled", "catch_up", "notify", "timeout_s", "command", "cwd", "prompt", "schedule", "approved")


def update(tid, **fields) -> dict:
    fields = {k: v for k, v in fields.items() if k in _FIELDS and v is not None}
    if not fields:
        raise TaskError("nothing to update")
    if "schedule" in fields:
        fields["schedule"] = _clean_schedule(fields["schedule"])
    old = _find(_load(), _parse_id(tid))
    if old["kind"] == "command" and ("command" in fields or "cwd" in fields):
        _checked_command(fields.get("command", old["command"]), fields.get("cwd", old["cwd"]))
    with _lock:
        data = _load()
        t = _find(data, old["id"])
        if any(k in fields and fields[k] != t.get(k) for k in ("command", "cwd")):
            t["approved"] = False                # that yes was for the command as it stood
        clean = _clean_task({**t, **fields})
        if clean is None:
            raise TaskError("that leaves the task invalid")
        if _needs_approval(clean):
            if fields.get("enabled"):
                raise TaskError(f"it {' and '.join(risks(clean['command']))} with nobody there to see it, "
                                "so approve that first")
            clean["enabled"] = False
        now = time.time()
        clean["updated"] = now
        _plan(clean, now)
        data["tasks"] = [clean if x["id"] == clean["id"] else x for x in data["tasks"]]
        _save(data)
        _waiting.discard(clean["id"])
        return _view(clean)


def delete(tid) -> dict:
    with _lock:
        data = _load()
        t = _find(data, _parse_id(tid))
        data["tasks"] = [x for x in data["tasks"] if x["id"] != t["id"]]
        _save(data)
        _waiting.discard(t["id"])
        return {"deleted": True, "id": t["id"]}


def command_allowed(command: str, cwd: str = "") -> tuple[bool, str]:
    """True only if the hands policy would run this command on its own (no confirmation tap)."""
    try:
        from . import hands
        kind, reason = hands.classify(command, cwd)
        if kind == "auto" and hands.gui_launch_problem(command):
            return False, "it opens a window, stays in the background or waits with sleep, which only works while you're here"
        if kind == "auto" and cwd and not hands.expand(cwd).is_dir():
            return False, f"{cwd} is not a folder"
    except Exception as e:                       # pragma: no cover - defensive
        return False, f"it couldn't be checked ({type(e).__name__})"
    if kind == "auto":
        return True, ""
    return False, reason


# ---------------------------------------------------------------------------
# Public: what the runs left behind (server/retention.py)
# ---------------------------------------------------------------------------
def forget_runs(older_than: float | None = None) -> int:
    """Delete what runs printed or answered: all of it, or what is older than a time. The tasks themselves stay."""
    removed = 0
    with _lock:
        data = _load()
        aside = _damaged(store_path())               # its tasks and results are in there too
        with contextlib.suppress(OSError):
            if older_than is None or aside.stat().st_mtime < older_than:
                aside.unlink()
        for t in data["tasks"]:
            keep = [e for e in t["log"] if older_than is not None and float(e.get("ts") or 0) >= older_than]
            removed += len(t["log"]) - len(keep)
            t["log"] = keep
            if t["last_run"] and (older_than is None or t["last_run"] < older_than):
                t["last_run"], t["last_status"], t["last_result"] = None, None, ""
        if removed:
            _save(data)
    return removed


# ---------------------------------------------------------------------------
# Public: run
# ---------------------------------------------------------------------------
def gpu_free() -> bool:
    """True when no live conversation, model switch or other AI task is using the GPU (so an AI task may load/run)."""
    try:
        from . import door, llm, model_switch
        return not _ai and llm._active_chats == 0 and door.active() == 0 and not model_switch.running()
    except Exception:                            # pragma: no cover - defensive
        return False


async def _run_command(task: dict) -> tuple[str, str]:
    from . import hands
    command, cwd, limit = task["command"], task["cwd"], task["timeout_s"]
    ok, reason = command_allowed(command, cwd)
    if not ok:
        return "error", f"not run: {reason}"
    try:
        # run_command stops the command itself at the limit; this wait is only for when that fails
        out = await asyncio.wait_for(asyncio.to_thread(hands.run_command, command, cwd, False, limit), limit + 45)
    except asyncio.TimeoutError:
        return "error", f"stopped after {limit} s"
    except hands.HandsError as e:
        return "error", f"not run: {e}"
    except Exception as e:
        return "error", f"{type(e).__name__}: {e}"
    out = out.removeprefix(f"$ {command}\n")     # the task shows its command already
    return ("ok" if out.startswith("(exit 0,") else "error"), out


async def _run_ai(task: dict) -> tuple[str, str]:
    from . import llm
    limit = task["timeout_s"]
    messages = [llm._system_message(), {
        "role": "user",
        "content": task["prompt"] + "\n\n[This is a scheduled task running on its own, with no one here to "
                   "answer. Reply with the result only, briefly. You have no tools on this run.]"}]
    body = {"model": llm.model_name(), "messages": messages, "stream": False,
            "max_tokens": AI_MAX_TOKENS, "temperature": llm.M["temperature"],
            "top_p": llm.M.get("top_p", 0.95)}
    if not llm.M.get("thinking", False):
        body["reasoning_effort"] = "none"
    try:
        await llm.ensure_engine(llm.local_entry())
        resp = await asyncio.wait_for(llm._complete(body, timeout_s=limit + 15), timeout=limit)
        text = ((resp.get("choices") or [{}])[0].get("message") or {}).get("content") or ""
    except asyncio.TimeoutError:
        return "error", f"stopped after {limit} s"
    except Exception as e:
        return "error", f"{type(e).__name__}: {e}"
    return ("ok", text.strip()) if text.strip() else ("error", "she produced no answer")


async def _execute(tid: int, *, manual: bool = False) -> dict:
    """One run of a task as it stands now: a switch, pause, change or delete since it came due counts."""
    if tid in _running:
        return {"status": "skipped", "summary": "it is already running"}
    data = _load()
    task = _find(data, tid)
    if not manual and not (data["enabled"] and task["enabled"]):
        return {"status": "off", "summary": "switched off meanwhile"}
    if _needs_approval(task):
        raise TaskError(f"it {' and '.join(risks(task['command']))}, so approve that first")
    if task["kind"] == "ai" and not gpu_free():
        if not manual:
            _waiting.add(tid)
        return {"status": "defer", "summary": "the GPU is busy (a conversation, a model switch or another task)"
                                              + ("; try again in a moment" if manual else "; will try again")}
    _running.add(tid)
    if task["kind"] == "ai":
        _ai.add(tid)
    try:
        if not manual:
            _begin(tid)
        status, summary = await (_run_command(task) if task["kind"] == "command" else _run_ai(task))
        summary = _clip(summary, MAX_RESULT)
        _record(tid, status, summary, manual=manual)
        return {"status": status, "summary": summary}
    finally:
        _running.discard(tid)
        _ai.discard(tid)


def _advance(t: dict, now: float) -> None:
    t["next_run"] = next_run(t, now)
    if t["next_run"] is None:
        t["enabled"] = False                     # a one-off is done


def _begin(tid: int) -> None:
    """Before a run: write down the next one, so a restart in the middle doesn't do this one again."""
    with _lock:
        data = _load()
        _advance(_find(data, tid), time.time())
        _save(data)
    _waiting.discard(tid)


def _record(tid: int, status: str, summary: str, *, manual: bool = False) -> None:
    with _lock:
        data = _load()
        try:
            t = _find(data, tid)
        except TaskError:
            return                               # deleted while it ran: nothing of it is kept
        now = time.time()
        t["last_run"], t["last_status"], t["last_result"] = now, status, summary
        t["log"] = (t["log"] + [{"ts": round(now, 3), "status": status, "summary": t["last_result"][:200]}])[-MAX_LOG:]
        if status == "skipped" and t["enabled"]:
            _advance(t, now)
        _save(data)
    if status in ("ok", "error") and not manual:
        _maybe_notify(t, status)


def _maybe_notify(task: dict, status: str) -> None:
    policy = task.get("notify", "on_fail")
    if policy == "never" or (policy == "on_fail" and status == "ok"):
        return
    try:
        from . import push
        title = "Scheduled task" + (" failed" if status == "error" else "")
        push.notify(title, f"{task['name']}: {task.get('last_result') or status}"[:300],
                    tag=f"task-{task['id']}", url="/")
    except Exception:
        log.info("task %s: no notification sent", task["id"])
    from . import telegram                  # it imports the tools, and they import this
    telegram.notice(f"Scheduled task #{task['id']} {'has failed' if status == 'error' else 'is done'}. The rest is in the Cerys app.")


def _start(tid: int, *, manual: bool = False) -> asyncio.Task:
    job = asyncio.create_task(_execute(tid, manual=manual))
    _jobs.add(job)

    def done(j: asyncio.Task) -> None:
        _jobs.discard(j)
        if not j.cancelled() and (e := j.exception()) and not isinstance(e, TaskError):
            log.error("scheduled task %s failed: %s", tid, type(e).__name__)
    job.add_done_callback(done)
    return job


async def run_now(tid) -> dict:
    """The owner pressed Run now (the master switch and a pause don't matter then). A long run goes on by itself."""
    job = _start(_find(_load(), _parse_id(tid))["id"], manual=True)
    await asyncio.wait({job}, timeout=RUN_NOW_WAIT_S)
    return job.result() if job.done() else {"status": "running", "summary": "it is running; the result shows up in the list"}


# ---------------------------------------------------------------------------
# The runner loop
# ---------------------------------------------------------------------------
def _due(now: float) -> list[int]:
    """The tasks to start now. One that comes too late is recorded as skipped instead."""
    start: list[int] = []
    data = _load()
    if not data["enabled"]:
        return start
    for t in data["tasks"]:
        tid = t["id"]
        if not t["enabled"] or tid in _running or t["next_run"] is None or t["next_run"] > now:
            continue
        late, waited = now - t["next_run"], tid in _waiting
        if late > CATCH_UP_GRACE or (late > ON_TIME_S and not t["catch_up"] and not waited):
            _waiting.discard(tid)
            _record(tid, "skipped", f"{'no turn came up' if waited else 'missed'} (it was due {_friendly(t['next_run'])})")
        elif len(_running) + len(start) >= MAX_AT_ONCE:
            _waiting.add(tid)
        else:
            start.append(tid)
    return start


async def tick(now: float | None = None, *, wait: bool = True) -> int:
    """Start what is due and say how many ran. The loop doesn't wait for them: one may take an hour."""
    jobs = [_start(tid) for tid in _due(time.time() if now is None else now)]
    if not wait or not jobs:
        return len(jobs)
    done = await asyncio.gather(*jobs, return_exceptions=True)
    return sum(1 for r in done if isinstance(r, dict) and r["status"] not in ("defer", "off", "skipped"))


def _friendly(ts: float) -> str:
    return time.strftime("%a, %b %-d, %-I:%M %p", time.localtime(ts))


async def loop() -> None:
    while True:
        await asyncio.sleep(CHECK_SECONDS)
        try:
            await tick(wait=False)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("scheduled-task check failed")
