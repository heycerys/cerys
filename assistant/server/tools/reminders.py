"""Reminder tools: set, list and cancel reminders/timers/alarms."""
from .. import reminders
from . import Tool, ToolError, register


def set_reminder(text: str, when: str, kind: str = "reminder") -> str:
    try:
        r = reminders.create(text, when, kind)
    except ValueError as e:
        raise ToolError(str(e))
    return f"Reminder #{r['id']} set for {reminders.friendly(r['due'])}."


def list_reminders() -> str:
    return reminders.upcoming_text()


def cancel_reminder(id: int) -> str:
    if not reminders.cancel(id):  # noqa: A002 - the model's argument name
        raise ToolError(f"there is no reminder #{id}")
    return f"Reminder #{id} cancelled."


register(Tool(
    name="set_reminder",
    description="Set a reminder, timer or alarm. `when` must be an ISO 8601 time with an offset (use the time on the user's message to work it out) or a phrase like 'in 10 minutes' or 'tomorrow at 7:30 pm'. Reminders notify the phone if notifications are enabled and otherwise show the next time the app opens.",
    parameters={"type": "object", "properties": {
        "text": {"type": "string", "description": "What to remind the user about"},
        "when": {"type": "string", "description": "ISO 8601 time with offset, or 'in 10 minutes'"},
        "kind": {"type": "string", "enum": ["reminder", "timer", "alarm"]},
    }, "required": ["text", "when"]},
    handler=set_reminder,
    status="Setting a reminder",
    summarize=lambda a, r: r if not r.startswith("Error") else "",
))

register(Tool(
    name="list_reminders",
    description="List the user's upcoming reminders, timers and alarms.",
    parameters={"type": "object", "properties": {}},
    handler=list_reminders,
    status="Listing reminders",
))

register(Tool(
    name="cancel_reminder",
    description="Cancel an upcoming reminder/timer/alarm by id.",
    parameters={"type": "object", "properties": {
        "id": {"type": "integer", "description": "The reminder number from list_reminders"},
    }, "required": ["id"]},
    handler=cancel_reminder,
    status="Cancelling a reminder",
    summarize=lambda a, r: r if not r.startswith("Error") else "",
))
