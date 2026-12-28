"""Scheduling tools: create a scheduled task (the owner taps to confirm) and list the ones there are.

Creating or changing a task always waits for the owner's tap (``needs_confirmation``): she never sets
one up on her own. A command task is accepted only if the hands policy would run it unattended; an AI
task runs on her engine with no tools (server/scheduled.py). Pausing, running-now and deleting are done
from Cerys Desktop's Planner, the phone, /tasks in the Repl, or the API, not from here. A command that can delete
files or send data out stays paused until the owner approves that there too (scheduled.risks).
"""
from __future__ import annotations

import json

from .. import scheduled
from . import Tool, ToolError, register

MAX_ARGS = 15_000


def _build_schedule(args: dict) -> dict:
    repeat = str(args.get("repeat") or "").lower()
    if repeat == "hourly":
        return {"repeat": "hourly", "minute": args.get("minute", 0)}
    if repeat == "once":
        return {"repeat": "once", "at": args.get("at")}
    sched = {"repeat": repeat, "time": args.get("time")}
    if repeat == "weekly":
        sched["weekday"] = args.get("weekday")
    return sched


def _ask(args: dict) -> dict:
    """The card. What can't be scheduled is refused here, so the owner never taps on something that then fails."""
    if len(json.dumps(args)) > MAX_ARGS:
        raise ToolError("that is too long for one confirmation; set it up in Cerys Desktop's Planner instead")
    name = " ".join(str(args.get("name") or "").split()) or "a task"
    try:
        when = scheduled.when_text(scheduled._clean_schedule(_build_schedule(args)))
    except scheduled.TaskError as e:
        raise ToolError(str(e))
    if str(args.get("kind") or "").lower() != "command":
        body = str(args.get("prompt") or "").strip()
        return {"question": f"Schedule “{name}”: have me do “{body}” {when}? It runs on my engine when the GPU is free, with no tools."}
    body, cwd = str(args.get("command") or "").strip(), str(args.get("cwd") or "")
    ok, reason = scheduled.command_allowed(body, cwd)
    if not ok:
        raise ToolError(f"that command can't be a scheduled task: {reason}")
    found = scheduled.risks(body)
    return {"question": f"Schedule “{name}”: run the command `{body}`{f' in {cwd}' if cwd else ''} {when}? "
                        + (f"It {' and '.join(found)}, so it stays paused until you approve that in Planner → Tasks."
                           if found else "It runs on its own, with no tap each time.")}


def _confirmed(_shown: dict | None = None, **args) -> str:
    if not _shown or _ask(args) != _shown:
        raise ToolError("that changed since the card was shown; ask again")
    try:
        t = scheduled.create(
            args.get("name", ""), args.get("kind", ""), _build_schedule(args),
            command=args.get("command", ""), cwd=args.get("cwd", ""), prompt=args.get("prompt", ""))
    except scheduled.TaskError as e:
        raise ToolError(str(e))
    said = f"Scheduled “{t['name']}” (#{t['id']}), {t['when']}."
    if t["needs_approval"]:
        said += (f" It is paused: it {' and '.join(t['risks'])}, and only the owner can approve that, in Planner → Tasks "
                 "(Cerys Desktop or the phone) or with /tasks in the Repl.")
    if not scheduled.list_tasks()["enabled"]:
        said += " Scheduled tasks are switched off right now; the owner turns them on in Planner → Tasks."
    return said


def list_scheduled_tasks() -> str:
    data = scheduled.list_tasks()
    if not data["tasks"]:
        return "No scheduled tasks yet."
    head = "Scheduled tasks are ON." if data["enabled"] else "Scheduled tasks are OFF (nothing runs until you turn them on)."
    lines = [head]
    for t in data["tasks"]:
        state = "waits for the owner's approval" if t["needs_approval"] else "running" if t["running"] else "on" if t["enabled"] else "paused"
        last = f"; last {t['last_status']}" if t.get("last_status") else ""
        lines.append(f"#{t['id']} [{state}] {t['name']} — {t['kind']}, {t['when']}{last}")
    return "\n".join(lines)


register(Tool(
    name="schedule_task",
    description="Set up a scheduled task on the owner's computer; the owner confirms with a tap. kind 'command' "
                "runs a shell command with no AI (only commands that run without a confirmation are allowed); kind "
                "'ai' has you carry out a prompt on your engine when the GPU is free. Give repeat and the matching "
                "time field. Don't use this to change or delete a task.",
    parameters={"type": "object", "properties": {
        "name": {"type": "string", "description": "A short name, e.g. 'morning brief'"},
        "kind": {"type": "string", "enum": ["command", "ai"]},
        "repeat": {"type": "string", "enum": ["once", "hourly", "daily", "weekday", "weekly"]},
        "time": {"type": "string", "description": "HH:MM 24-hour, for daily/weekday/weekly (e.g. 08:00)"},
        "weekday": {"type": "integer", "description": "For weekly: 0=Monday .. 6=Sunday"},
        "minute": {"type": "integer", "description": "For hourly: the minute of each hour, 0-59"},
        "at": {"type": "string", "description": "For once: a date and time like 2026-12-31T08:00"},
        "command": {"type": "string", "description": "For kind 'command': the shell command"},
        "cwd": {"type": "string", "description": "For kind 'command': the folder to run in (optional)"},
        "prompt": {"type": "string", "description": "For kind 'ai': what you should do"},
    }, "required": ["name", "kind", "repeat"]},
    handler=_confirmed,
    needs_confirmation=True,
    always_confirm=True,
    ask=_ask,
    status="Setting up a scheduled task",
    summarize=lambda a, r: "Scheduled a task",
))

register(Tool(
    name="list_scheduled_tasks",
    description="List the owner's scheduled tasks (cronjobs): what they do, when they run, and how the last run went.",
    parameters={"type": "object", "properties": {}},
    handler=list_scheduled_tasks,
    status="Checking scheduled tasks",
))
