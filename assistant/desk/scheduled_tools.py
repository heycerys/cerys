"""Scheduled tasks in both Repls: /tasks, and her tools schedule_task and list_scheduled_tasks.

Her brain keeps the tasks, runs them and decides what is allowed (../server/scheduled.py), so the Planner in Cerys Desktop, the phone and this
show the same. Nothing is stored here. The owner is asked before she sets one up, in every mode (safety.py PLANNER_ASK), and only for
exactly what they were shown. One that can delete files or send data out then still waits, paused, for `/tasks approve`: that is a
command the owner types, and she has no tool for it.
"""
from __future__ import annotations

import json
import time
from datetime import datetime

DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
REPEATS = ("once", "hourly", "daily", "weekday", "weekly")
HELP = ("/tasks: what runs by itself.  /tasks on|off (all of them) · /tasks show|run|pause|resume|approve|delete <n>.  "
        "New ones: ask her, or Planner → Tasks in Cerys Desktop or on the phone.")
headless = lambda: False                  # noqa: E731 - bound by cerys.py
_shown: set[str] = set()                  # what the owner was asked, so nothing else can be set up


def _ask_brain(method: str, path: str = "", body: dict | None = None) -> dict:
    from brain_link import BrainClient
    return BrainClient(client="desk").request(method, f"/api/tasks{path}", body)


def _moment(seconds: float) -> str:
    return time.strftime("%a, %b %-d, %-I:%M %p", time.localtime(seconds))


# ---------- her tools ----------

def _request(args: dict) -> dict:
    """Her flat arguments as the brain takes them; ValueError says what is wrong."""
    kind, repeat = str(args.get("kind") or "").lower(), str(args.get("repeat") or "").lower()
    if kind not in ("command", "ai"):
        raise ValueError("kind is command or ai")
    if repeat not in REPEATS:
        raise ValueError(f"repeat is one of {', '.join(REPEATS)}")
    name, body = str(args.get("name") or "").strip(), str(args.get("command" if kind == "command" else "prompt") or "").strip()
    if not name or not body:
        raise ValueError(f"a name and a {'command' if kind == 'command' else 'prompt'} are needed")
    schedule: dict = {"repeat": repeat}
    try:
        if repeat == "once":
            schedule["at"] = datetime.fromisoformat(str(args.get("at") or "")).astimezone().isoformat()
        elif repeat == "hourly":
            schedule["minute"] = int(args.get("minute") or 0)
        else:
            schedule["time"] = datetime.strptime(str(args.get("time") or ""), "%H:%M").strftime("%H:%M")
            if repeat == "weekly":
                schedule["weekday"] = DAYS.index(DAYS[int(args["weekday"])])
    except (ValueError, KeyError, IndexError, TypeError):
        raise ValueError("the time is missing or wrong: at (2026-12-31T08:00) for once, minute (0-59) for hourly, time (08:00) for "
                         "the others, and weekday (0=Monday..6=Sunday) for weekly") from None
    return {"name": name, "kind": kind, "schedule": schedule,
            **({"command": body, "cwd": str(args.get("cwd") or "").strip()} if kind == "command" else {"prompt": body})}


def _when(schedule: dict) -> str:
    if schedule["repeat"] == "once":
        return f"once, {_moment(datetime.fromisoformat(schedule['at']).timestamp())}"
    if schedule["repeat"] == "hourly":
        return f"every hour at :{schedule['minute']:02d}"
    day = {"daily": "day", "weekday": "weekday"}.get(schedule["repeat"]) or DAYS[schedule["weekday"]]
    return f"every {day} at {schedule['time']}"


def describe(args: dict) -> str | None:
    """The owner's question. None when it can't work anyway (the tool then says why itself)."""
    try:
        task = _request(args or {})
    except ValueError:
        return None
    if len(_shown) > 200:
        _shown.clear()
    _shown.add(json.dumps(task, sort_keys=True))
    what = f"run `{task['command']}`{' in ' + task['cwd'] if task['cwd'] else ''}" if task["kind"] == "command" else f"have her do “{task['prompt']}”"
    return f"schedule “{task['name']}”: {what}, {_when(task['schedule'])}, by itself"


def tool_schedule_task(**kwargs) -> str:
    from brain_link import BrainError
    if headless():
        return "Error: scheduling a task needs the owner, and nobody is here to ask"
    try:
        task = _request(kwargs)
        ticket = json.dumps(task, sort_keys=True)
        if ticket not in _shown:
            return "Error: the owner hasn't approved exactly this; call the tool again so they are asked"
        _shown.discard(ticket)
        made = _ask_brain("POST", "", task)["task"]
        on = _ask_brain("GET")["enabled"]
    except (ValueError, KeyError, BrainError) as exc:
        return f"Error: {exc}"
    said = f"Scheduled “{made['name']}” (#{made['id']}), {made['when']}."
    if made["needs_approval"]:
        said += f" It is paused: it {' and '.join(made['risks'])}, and only the owner can approve that: /tasks approve {made['id']}, or Planner → Tasks."
    return said + ("" if on else " Scheduled tasks are switched off right now; the owner turns them on with /tasks on or in Planner → Tasks.")


def tool_list_scheduled_tasks() -> str:
    from brain_link import BrainError
    try:
        return "\n".join(text for text, _style in lines(_ask_brain("GET")))
    except (KeyError, BrainError) as exc:
        return f"Error: {exc}"


# ---------- /tasks ----------

def _state(t: dict, on: bool) -> tuple[str, str]:
    if t["running"]:
        return "running now", "green"
    if t["needs_approval"]:
        return f"waits for your approval: it {' and '.join(t['risks'])} (/tasks approve {t['id']})", "bold yellow"
    if not t["enabled"]:
        return ("done" if t["schedule"]["repeat"] == "once" and t["last_run"] else "paused"), "dim"
    if t["waiting"]:
        return "due, waiting for its turn", "yellow"
    return (f"next {_moment(t['next_run'])}" if on and t["next_run"] else "on"), "" if on else "dim"


def lines(data: dict) -> list[tuple[str, str]]:
    """[(text, style)] for the list, also what her tool reads. Of a command only when it waits for the owner to read it."""
    on = data["enabled"]
    if not data["tasks"]:
        return [("Nothing runs by itself yet. Ask her for a task, or make one in Planner → Tasks.", "dim")]
    out = [("Scheduled tasks are on." if on else "Scheduled tasks are switched off: nothing runs by itself (/tasks on).", "dim" if on else "yellow")]
    for t in data["tasks"]:
        state, style = _state(t, on)
        last = {"ok": "worked", "error": "failed", "skipped": "was skipped"}.get(t["last_status"])
        out.append((f"  #{t['id']} {t['name']}, {t['when']}: {state}" + (f"; {last} {_moment(t['last_run'])}" if last else ""), style))
        if t["needs_approval"]:
            out.append((f"     {t['command']}", ""))
    return out


def command(arg: str) -> list[tuple[str, str]]:
    """/tasks as the owner typed it: [(text, style)]. BrainError goes up."""
    words = arg.lower().split()
    if not words:
        return lines(_ask_brain("GET"))
    if words in (["on"], ["off"]):
        _ask_brain("PUT", "/enabled", {"enabled": words == ["on"]})
        return lines(_ask_brain("GET"))
    if len(words) != 2 or words[0] not in ("show", "run", "pause", "resume", "approve", "delete") or not words[1].lstrip("#").isdigit():
        return [(HELP, "dim")]
    verb, n = words[0], int(words[1].lstrip("#"))
    task = next((t for t in _ask_brain("GET")["tasks"] if t["id"] == n), None)
    if task is None:
        return [(f"There is no task #{n}.", "yellow")]
    if verb == "show":
        out = [(f"#{n} {task['name']}, {task['when']}: {_state(task, True)[0]}", ""), (f"  {task['command'] or task['prompt']}", "")]
        return out + ([(line, "dim") for line in task["last_result"].splitlines()] or [("It hasn't run yet.", "dim")])
    if verb == "run":
        answer = _ask_brain("POST", f"/{n}/run")
        return [(f"{task['name']}: {answer['status']}", "red" if answer["status"] == "error" else "")] + [(line, "dim") for line in answer["summary"].splitlines()]
    if verb == "delete":
        _ask_brain("DELETE", f"/{n}")
        return [(f"Deleted “{task['name']}” and what its runs printed.", "dim")]
    change = {"pause": {"enabled": False}, "resume": {"enabled": True}, "approve": {"approved": True, "enabled": True}}[verb]
    if verb == "approve" and not task["needs_approval"]:
        return [(f"“{task['name']}” has nothing to approve.", "dim")]
    changed = _ask_brain("PUT", f"/{n}", change)["task"]
    return [(f"“{changed['name']}”: {_state(changed, _ask_brain('GET')['enabled'])[0]}", "dim")]
