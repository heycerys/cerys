"""Tool registry.

Each tool module calls `register(Tool(...))`. The chat loop only talks to this registry, so
a new tool is a new module and the loop stays as it is.

Safety rule built into the registry: a tool with needs_confirmation=True is NEVER executed from
model output. It waits in the queue of pending actions until the owner taps Confirm in the app.
"""
import asyncio
import inspect
import json
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from .. import db


class ToolError(Exception):
    """An expected failure whose message is safe to show to the model."""


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    handler: Callable[..., Any | Awaitable[Any]]
    status: str = ""                    # short UI text, e.g. "Searching the web"
    needs_confirmation: bool = False    # executes code / starts jobs / deletes → UI tap required
    always_confirm: bool = False        # still asks even in trust mode (e.g. stopping a running job)
    summarize: Callable[[dict, str], str] = field(default=lambda args, result: "")
    # Per-call confirmation (hands' run_command: read-only runs at once, anything else needs a tap).
    confirm_if: Callable[[dict], bool] | None = None
    # What runs after the tap, if different from `handler` (it knows the owner confirmed).
    confirmed_handler: Callable[..., Any | Awaitable[Any]] | None = None
    # Exfiltration guard: a tool that reads the user's private data (files, notes, command output) marks the turn, and a
    # tool that sends something out (fetch_url: the URL itself can carry data) then waits for a tap that shows it.
    reads_private: bool = False
    confirm_after_private_read: bool = False
    # The same guard for a tool that only sometimes sends something out (a command, a web address): (args, their own words) -> what
    # in this call does, or "" (scripts/send_rule.py). What they asked for themselves doesn't wait.
    send_check: Callable[[dict, dict], str] | None = None
    # The owner's calendar and notes must not leave this computer. After a tool that `reads_planner`, tools that send
    # text out (`sends_out`: a search, a push reminder, a coding agent, an MCP server) wait for a tap that shows it.
    reads_planner: bool = False
    sends_out: bool = False
    # Builds what the card shows from what is stored: (args) -> {"question", "version"}. It is kept with the waiting
    # action, and the handler gets it back as `_shown` after the tap, to refuse if things changed in between.
    ask: Callable[[dict], dict] | None = None
    # The tool log keeps only the lengths of this tool's arguments.
    private_args: bool = False
    # Tools that return a picture for the model to see (screenshot): (args, result_text) -> cleaned JPEG bytes.
    image_results: Callable[[dict, str], list[bytes]] | None = None

    def confirmable(self) -> bool:
        return self.needs_confirmation or self.confirm_if is not None or self.confirm_after_private_read \
            or self.sends_out or self.send_check is not None

    def schema(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": self.parameters}}


REGISTRY: dict[str, Tool] = {}


def register(tool: Tool) -> Tool:
    REGISTRY[tool.name] = tool
    return tool


def schemas(exclude=(), only=None) -> list[dict]:
    return [t.schema() for t in REGISTRY.values() if t.name not in exclude and (only is None or t.name in only)]


def _check_args(tool: Tool, args: dict) -> dict:
    props = tool.parameters.get("properties", {})
    for req in tool.parameters.get("required", []):
        if req not in args:
            raise ToolError(f"missing required argument '{req}'")
    clean = {}
    for k, v in args.items():
        if k not in props:
            continue  # drop hallucinated arguments
        want = props[k].get("type")
        if want == "string" and not isinstance(v, str):
            v = str(v)
        if want == "integer":
            try:
                v = int(v)
            except (TypeError, ValueError):
                raise ToolError(f"argument '{k}' must be an integer")
        if "enum" in props[k] and v not in props[k]["enum"]:
            raise ToolError(f"argument '{k}' must be one of {props[k]['enum']}")
        clean[k] = v
    return clean


PRIVATE_READ_HELD = ("Not done: you read the user's private files or notes earlier in this answer, so opening a web page "
                     "now waits for their tap; the card shows them the exact address first. Nothing has been fetched.")


PLANNER_HELD = ("Not done: you read the user's calendar or notes earlier in this answer, and this would send text out of "
                "this computer, so it waits for their tap; the card shows them exactly what would go. Nothing was sent.")


SEND_HELD = ("Not done: you read the user's private files, notes or screen earlier in this answer, and this could send something out of this "
             "computer to a place they didn't name themselves, so it waits for their tap; the card shows them exactly what it is. Nothing was sent.")


def _outgoing(tool: Tool, args: dict, what: str = "text", read: str = "your calendar or notes") -> str:
    lines = [f"{k}: {v}" if k in ("command", "url", "app") else f"{k}: {str(v)[:600]}{'…' if len(str(v)) > 600 else ''}" for k, v in args.items()]
    return "\n".join([f"{tool.status or tool.name}. This sends {what} out of this computer:" if what == "text"
                      else f"{tool.status or tool.name}. This could send something out of this computer ({what}):", *lines,
                      f"She read {read} earlier in this answer, so check it carries nothing private."])


# ---------- messages from Telegram (server/telegram.py) ----------
# The owner's rule: from there she chats and looks things up, and everything that changes something waits for their tap in the app,
# whatever [permissions] says: a stolen Telegram account must not be a key to their computers. A tool that isn't on these lists waits, so a new
# one does until somebody decides. What a LOOKING tool finds is theirs, so the answer stays in the app (`turn["private"]`).
PUBLIC_TOOLS = frozenset({"web_search", "fetch_url", "show_image", "get_weather", "shape"})
LOOKING_TOOLS = frozenset({
    "list_dir", "read_host_file", "search_files", "run_command", "list_notes", "read_note", "list_files", "read_file", "list_windows",
    "list_workspaces", "screenshot", "clipboard_get", "planner_agenda", "planner_notes", "list_reminders", "list_scheduled_tasks",
    "list_projects", "job_status", "job_logs", "list_jobs", "look_at", "load_skill"})          # run_command: only what hands.classify calls read-only
TELEGRAM_HELD = ("Not done: they asked from Telegram, and from there everything that changes something waits for their tap in the Cerys app. The card is "
                 "waiting there. Nothing has happened yet.")


def from_telegram(turn: dict | None) -> bool:
    return bool(turn and turn.get("channel") == "telegram")


def _logged(tool: Tool | None, args: dict) -> dict:
    if tool is None or not tool.private_args or not isinstance(args, dict):
        return args
    return {k: f"<{len(str(v))} characters>" for k, v in args.items()}


def tool_images(name: str, args: dict, result: str) -> list[bytes]:
    """Cleaned JPEG pictures a tool returned for the model to see (empty for ordinary tools)."""
    tool = REGISTRY.get(name)
    if tool is None or tool.image_results is None:
        return []
    try:
        return [b for b in (tool.image_results(args or {}, str(result or "")) or []) if isinstance(b, (bytes, bytearray))]
    except Exception:  # noqa: BLE001 - a picture that can't be prepared must not break the turn
        return []


async def run(name: str, raw_args: str | dict, conversation_id: int | None,
              turn: dict | None = None) -> tuple[bool, str, str, int]:
    """Execute a tool. `turn` is the chat loop's per-answer state (the exfiltration guard reads and sets it).

    Returns (ok, result_text_for_model, short_summary_for_ui, pending_action_id). A pending action
    id is non-zero when the tool needs the user's confirmation in the app; it was not executed.
    """
    from .. import permissions as _permissions
    t0 = time.monotonic()
    args: dict = {}
    pending_id = 0
    tool = REGISTRY.get(name)
    telegram = from_telegram(turn)
    asking = _permissions.ask_here.set(True) if telegram else None
    try:
        if tool is None:
            raise ToolError(f"unknown tool '{name}'")
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args or "{}")
            except json.JSONDecodeError:
                raise ToolError("arguments were not valid JSON")
        else:
            args = raw_args or {}
        if not isinstance(args, dict):
            raise ToolError("arguments must be a JSON object")
        args = _check_args(tool, args)
        listed = _permissions.listed(name, args)          # the owner's own list: Settings > How free she is
        if listed == "block":
            raise ToolError(_permissions.freedom.refused(_permissions.freedom.says(name, args)))
        held = tool.confirm_after_private_read and bool(turn and (turn.get("private_read") or turn.get("private")))
        # Any outbound tool is held after any private read (files, clipboard, screen, notes, calendar), not only
        # after Planner reads: nothing private may leave on the model's own say-so. A tool with its own per-call
        # rule (a command, an address the owner gave themselves) is judged by that rule instead of a blanket hold.
        kept_in = (not held and tool.sends_out and tool.send_check is None
                   and bool(turn and (turn.get("planner_read") or turn.get("private_read") or turn.get("private"))))
        sending = ""
        if tool.send_check is not None and turn and turn.get("private_read") and not held:
            sending = tool.send_check(args, turn)
        elif telegram and name in ("web_search", "show_image") and turn.get("private") and not kept_in:
            sending = "a web search"
        confirm_if = tool.confirm_if(args) if tool.confirm_if is not None else False
        if telegram and name != "run_command":
            confirm_if = name not in PUBLIC_TOOLS and name not in LOOKING_TOOLS      # looking at a window list asks nothing, in ask mode either
        # The free preset, or their own list, bypasses static needs_confirmation tools unless they are marked
        # always_confirm; confirm_if still applies because it encodes the hard safety floor.
        trust_ok = bool(tool.needs_confirmation and not tool.always_confirm and not confirm_if
                        and not _permissions.wants_tap(name, args, everyday=False))
        confirm_if = confirm_if or listed == "ask"
        if (tool.needs_confirmation and not trust_ok) or confirm_if or held or kept_in or sending:
            waiting = dict(args)
            if telegram:
                waiting["_via"] = "telegram"          # the card says so, and a tool that never asks elsewhere can be confirmed
            elif listed == "ask":
                waiting["_via"] = "list"
            if kept_in:
                waiting["_shown"] = {"question": _outgoing(tool, args)}
            elif held and tool.ask is None:
                what = "a web search" if name == "web_search" else "a web address" if name == "fetch_url" else "text"
                waiting["_shown"] = {"question": _outgoing(tool, args, what, "your files, notes or screen")}
            elif sending and tool.ask is None:
                waiting["_shown"] = {"question": _outgoing(tool, args, sending, "your files, notes or screen")}
            elif tool.ask is not None:
                waiting["_shown"] = await asyncio.to_thread(tool.ask, args)
            elif (telegram or listed == "ask") and name not in ("run_command", "start_new_project"):      # those two have cards that show everything
                waiting["_shown"] = {"question": "\n".join([tool.status or name, *(f"{k}: {v}" for k, v in args.items())])}
            try:
                pending_id = db.add_pending(name, waiting, conversation_id)
            except ValueError as e:
                raise ToolError(str(e)) from None
            result = PRIVATE_READ_HELD if held else PLANNER_HELD if kept_in else SEND_HELD if sending else TELEGRAM_HELD if telegram else (
                "Not done: waiting for the user's confirmation tap in the app. Nothing has happened yet, "
                "and it will not start from model output alone.")
            summary = f"Waiting for confirmation: {tool.status or name}"
            ok = False
        else:
            if telegram and name not in PUBLIC_TOOLS:
                turn["private"] = True                # before it runs: an error can name their files too
            if inspect.iscoroutinefunction(tool.handler):
                result = await tool.handler(**args)
            else:
                result = await asyncio.to_thread(tool.handler, **args)
            result = str(result)
            summary = tool.summarize(args, result) or tool.status
            ok = True
            if telegram and name == "show_image":
                result += "\nHe asked from Telegram, and pictures don't go there: tell them it is in the Cerys app."
            if name in ("web_search", "fetch_url", "show_image") and turn is not None:
                turn["known"] = (turn.get("known") or set()) | _send_rule.found(result, args)
            if tool.reads_private and turn is not None:
                turn["private_read"] = True
            if tool.reads_planner and turn is not None:
                turn["planner_read"] = True
    except ToolError as e:
        ok, result, summary = False, f"Error: {e}", f"{name} failed: {e}"
    except Exception as e:  # unexpected bug: don't leak internals to the model beyond the type
        ok, result, summary = False, f"Error: tool crashed ({type(e).__name__})", f"{name} crashed: {e!r}"
    finally:
        if asking is not None:
            _permissions.ask_here.reset(asking)
    ms = int((time.monotonic() - t0) * 1000)
    db.log_tool(conversation_id, name, _logged(tool, args), ok, summary, ms)
    return ok, result, summary, pending_id


def can_confirm(tool: Tool | None, args: dict) -> bool:
    """A tap may run this. `_via` is set by run() only; her own arguments never get that far (_check_args)."""
    return tool is not None and (tool.confirmable() or args.get("_via") in ("telegram", "list"))


async def run_confirmed(name: str, args: dict, conversation_id: int | None) -> tuple[bool, str, str]:
    """Run a pending needs_confirmation tool after the user's explicit tap in the app."""
    tool = REGISTRY.get(name)
    if not can_confirm(tool, args):
        raise ToolError("not a confirmable action")
    shown = args.get("_shown")
    args = _check_args(tool, args)
    from .. import permissions as _permissions
    if _permissions.listed(name, args) == "block":       # put on the list while the card was waiting
        raise ToolError(_permissions.freedom.refused(_permissions.freedom.says(name, args)))
    logged = _logged(tool, args)
    if tool.ask is not None:                 # _shown stays out of the log
        args["_shown"] = shown
    fn = tool.confirmed_handler or tool.handler
    t0 = time.monotonic()
    try:
        if inspect.iscoroutinefunction(fn):
            result = await fn(**args)
        else:
            result = await asyncio.to_thread(fn, **args)
        result = str(result)
        summary = tool.summarize(args, result) or tool.status
        ok = True
    except ToolError as e:
        ok, result, summary = False, f"Error: {e}", f"{name} failed: {e}"
    except Exception as e:
        ok, result, summary = False, f"Error: tool crashed ({type(e).__name__})", f"{name} crashed: {e!r}"
    db.log_tool(conversation_id, name, logged, ok, summary, int((time.monotonic() - t0) * 1000))
    return ok, result, summary


# Import tool modules so they register themselves.
from . import web, pictures, notes, files, attach, memory, reminders, weather, peer, shape, planner, scheduled, skills  # noqa: E402,F401
from ..config import settings as _settings
if _settings.get("jobs", {}).get("enabled", True):
    from . import jobs  # noqa: E402,F401
if _settings.get("hands", {}).get("enabled", True):
    from . import computer, look  # noqa: E402,F401   (hands: list_dir, read_host_file, search_files, run_command; look_at)
    if _settings.get("hands", {}).get("gui", True):
        from . import gui  # noqa: E402,F401      (desktop GUI control)

# MCP servers from ~/.config/cerys/mcp.toml (optional; no servers configured = nothing spawned).
try:
    from . import mcp_tools  # noqa: E402,F401
except Exception:  # noqa: BLE001 - a broken MCP config must not stop the brain
    import logging as _logging
    _logging.getLogger(__name__).exception("MCP tools failed to load")

# The exfiltration guard: after any of these in one answer, fetch_url waits
# for a tap. A page she read can't then get her to put file contents into a URL without the user seeing it.
for _name in ("list_dir", "read_host_file", "search_files", "run_command", "read_note", "read_file",
              "attach_file", "clipboard_get", "screenshot", "look_at", "planner_agenda", "planner_notes"):
    if _name in REGISTRY:
        REGISTRY[_name].reads_private = True
if "fetch_url" in REGISTRY:
    REGISTRY["fetch_url"].confirm_after_private_read = True
for _name in ("web_search", "show_image"):
    if _name in REGISTRY:
        REGISTRY[_name].confirm_after_private_read = True
# After a private read, these wait when they could send something to a place they didn't name (scripts/send_rule.py).
from ..permissions import send_rule as _send_rule  # noqa: E402


def _command_sends(args: dict, turn: dict) -> str:
    return _send_rule.waits(args.get("command", ""), turn.get("asked", ""), turn.get("said", ""), turn.get("known") or set())


def _address_sends(args: dict, turn: dict) -> str:
    return "a web address you didn't give her" if _send_rule.address_waits(args.get("url") or args.get("app") or "", turn.get("said", ""), turn.get("known") or set()) else ""


def _app_sends(args: dict, turn: dict) -> str:
    """open_app takes a whole command line too, so after a private read it is checked like one."""
    text = str(args.get("app") or "")
    if _send_rule.address_waits(text, turn.get("said", ""), turn.get("known") or set()):
        return "a web address you didn't give her"
    return _send_rule.waits(text, turn.get("asked", ""), turn.get("said", ""), turn.get("known") or set())


for _name, _check in (("run_command", _command_sends), ("open_url", _address_sends), ("open_app", _app_sends)):
    if _name in REGISTRY:
        REGISTRY[_name].send_check = _check
for _name, _tool in REGISTRY.items():
    _tool.reads_planner = _name in ("planner_agenda", "planner_notes")
    _tool.private_args = _name.startswith("planner_")
    # set_reminder: its text goes to the phone through the browser maker's push service.
    _tool.sends_out = _name.startswith("mcp__") or _name in (
        "web_search", "fetch_url", "show_image", "open_url", "set_reminder", "start_job", "start_new_project")
