"""The owner's calendar and notes (Cerys Desktop's Planner), by voice in Cerys Desktop and on the phone.

The logic is the desk's own (desk/planner_tools.py): the same five tools, time phrases, checks and questions over the
same store. That file is loaded here as a second instance with this side's hooks, so there is one copy to keep right.

The owner's rules: reading and adding are free; every change and delete waits for a tap in every mode, trust included;
nothing goes to a cloud model. The card's question is built from the stored item. After the tap the question is built
again, and the action runs only if it still reads the same for the same version of the item.
"""
from __future__ import annotations

import importlib.util
import json
from urllib.parse import urlsplit

from .. import cerys_app_link, reminders
from ..cerys_app_unlock import phone
from ..config import ROOT, settings
from . import Tool, ToolError, register

MAX_ARGS = 15_000      # db.add_pending keeps 20,000 characters of a waiting action, question included


def _load():
    spec = importlib.util.spec_from_file_location("server_planner_logic", ROOT / "desk" / "planner_tools.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.closed = closed
    module.phrase = reminders.parse_when
    module.store_key = phone.key             # the desktop may be locked while the phone has opened it for itself
    module.hidden = lambda text: False       # nothing is blanked out of what she reads on this side
    return module


def closed() -> str | None:
    """Why the Planner is closed to her right now, or None. Also puts Cerys Desktop's modules within reach."""
    host = (urlsplit(str(settings["model"]["base_url"])).hostname or "").lower()
    if host not in ("127.0.0.1", "localhost", "::1"):
        return "the Planner stays on this computer, and the model in use runs somewhere else"
    from .. import llm                       # here, because llm imports the tools
    if name := llm.leaves_this_computer():
        return f"the Planner stays on this computer, and {name} runs somewhere else"
    try:
        cerys_app_link.shared("planner")
    except ImportError:
        return "Cerys Desktop isn't installed here"
    return None


logic = _load()


def _why(e: Exception) -> str:
    if type(e).__name__ == "PlannerLocked":
        return ("the Planner is encrypted and locked. The user can open it with their Cerys Desktop password: on the phone in Settings, "
                "Cerys Desktop's data; on the computer by unlocking Cerys Desktop")
    return str(e)


def _free(fn):
    def run(**args) -> str:
        try:
            return fn(**args)
        except (ValueError, OSError) as e:
            raise ToolError(_why(e)) from None
    return run


def _plan(name: str, args: dict):
    try:
        return logic._PLANS[name](**args)
    except (ValueError, OSError) as e:
        raise ToolError(_why(e)) from None


def _ask(name: str):
    def ask(args: dict) -> dict:
        if len(json.dumps(args)) > MAX_ARGS:
            raise ToolError("that is too much text for one confirmation; ask the owner to edit it in Cerys Desktop")
        question, version, _run = _plan(name, args)
        return {"question": question[0].upper() + question[1:], "version": version}
    return ask


def _confirmed(name: str):
    ask = _ask(name)

    def run(_shown: dict | None = None, **args) -> str:
        if not _shown or ask(args) != _shown:
            raise ToolError("nothing was changed: it is different now from what the card showed. Read it again and ask again")
        try:
            return _plan(name, args)[2]()
        except (ValueError, OSError) as e:
            raise ToolError(str(e)) from None
    return run


def _text(what: str) -> dict:
    return {"type": "string", "description": what}


_REPEAT = {"type": "string", "enum": ["none", "daily", "weekly", "monthly", "yearly"]}
_REMIND = _text("Desktop reminder: none, at start, 5 minutes, 10 minutes, 30 minutes, 1 hour or 1 day; all-day events: "
                "same day 09:00 or day before 18:00")
_ITEM = _text("The id from planner_agenda or planner_notes, like event:20261224-…")

register(Tool(
    name="planner_agenda",
    description="Read the user's own calendar. No arguments: the next 7 days; start alone: that day.",
    parameters={"type": "object", "properties": {"start": _text("First day, 2026-12-24"), "end": _text("Last day")}},
    handler=_free(logic.planner_agenda),
    status="Checking the calendar",
))

register(Tool(
    name="planner_notes",
    description="Search the user's Planner notes, or read one in full by its id. No arguments: list them.",
    parameters={"type": "object", "properties": {"query": _text("Words to find, or #tag"),
                                                 "item": _text("A note id like note:20261224-…")}},
    handler=_free(logic.planner_notes),
    status="Checking the Planner's notes",
))

register(Tool(
    name="planner_add",
    description="Add an event to the user's calendar, or a Planner note. No need to ask first.",
    parameters={"type": "object", "properties": {
        "kind": {"type": "string", "enum": ["event", "note"]},
        "title": _text("Title"),
        "start": _text("Events: 2026-12-24 15:00, or 2026-12-24 for all day"),
        "end": _text("Events: default one hour later"),
        "repeat": _REPEAT,
        "until": _text("Last day of a repeat"),
        "location": _text("Events: where"),
        "text": _text("The note's text, or an event's details"),
        "tags": _text("Notes: separated by commas"),
        "remind": _REMIND,
    }, "required": ["kind", "title"]},
    handler=_free(logic.planner_add),
    status="Adding to the Planner",
))

register(Tool(
    name="planner_change",
    description="Change an event or note in the Planner; the user confirms with a tap. Pass only what should be "
                "different; 'none' empties a field. A repeating event changes on every day it is on.",
    parameters={"type": "object", "properties": {
        "item": _ITEM,
        "title": _text("New title"),
        "start": _text("New start; the length stays the same without end"),
        "end": _text("New end"),
        "repeat": _REPEAT,
        "until": _text("Last day of the repeat, or none"),
        "location": _text("New location, or none"),
        "text": _text("Replaces a note's whole text, or an event's details"),
        "append": _text("Notes: text to add at the end"),
        "tags": _text("Notes: the full new list"),
        "skip_day": _text("Repeating events: take out only this day"),
        "remind": _REMIND,
    }, "required": ["item"]},
    handler=_confirmed("planner_change"),
    needs_confirmation=True,
    always_confirm=True,
    ask=_ask("planner_change"),
    status="Changing the Planner",
))

register(Tool(
    name="planner_delete",
    description="Delete an event or note from the Planner for good; the user confirms with a tap. For one day of a "
                "repeating event use planner_change with skip_day.",
    parameters={"type": "object", "properties": {"item": _ITEM}, "required": ["item"]},
    handler=_confirmed("planner_delete"),
    needs_confirmation=True,
    always_confirm=True,
    ask=_ask("planner_delete"),
    status="Deleting from the Planner",
))
