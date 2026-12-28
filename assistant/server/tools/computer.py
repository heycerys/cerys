"""Hands tools: Cerys working on the owner's computers. The policy lives in server/hands.py."""
import time

from . import Tool, ToolError, register
from .. import hands, hands_remote, permissions

HOST = {"type": "string",
        "description": "Which computer: 'desktop' (their workstation at home; the default), or 'laptop' when it is connected."}
PATH = {"type": "string", "description": "Absolute, ~/..., or relative to their home folder."}


def _truthy(v) -> bool:
    return v if isinstance(v, bool) else str(v).strip().lower() in ("1", "true", "yes", "on")


def _remote_args(args: dict) -> dict:
    return {k: v for k, v in args.items() if k != "host"}


def _handler(tool: str, fn, target, remote_extra: dict | None = None):
    """Resolve the host, run locally or through the SSH helper agent, audit (no contents), and turn
    refusals into ToolErrors."""
    def handler(**args):
        t0 = time.monotonic()
        host = "?"
        try:
            host = hands.resolve_host(args.get("host"))
            if host == "desktop":
                result = fn(args)
            else:
                if tool == "run_command" and (no := hands.classify(args.get("command", ""), args.get("cwd", "")))[0] == "refuse":
                    raise hands.HandsError(f"I won't run that: {no[1]}")
                payload = _remote_args(args)
                if remote_extra:
                    payload.update(remote_extra)
                result = hands_remote.call(host, tool, payload)
            hands.audit(host, tool, target(args), "ok", int((time.monotonic() - t0) * 1000))
            return result
        except hands.HandsError as e:
            hands.audit(host, tool, target(args), f"refused: {e}", int((time.monotonic() - t0) * 1000))
            raise ToolError(str(e))
    return handler


def _needs_tap(args: dict) -> bool:
    try:
        host = hands.resolve_host(args.get("host"))
        here = hands.classify(args.get("command", ""), args.get("cwd", ""))[0] == "confirm"
        if host == "desktop":
            return here
        if here and (not permissions.is_trust() or permissions.listed("run_command", args)):
            return True           # the other computer would go by its own preset and knows nothing of the list here
        try:
            kind, _why = hands_remote.classify(host, args.get("command", ""), args.get("cwd", "") or "")
            return kind == "confirm"
        except hands.HandsError:
            # Can't ask the other computer: fall back to the local policy (still asks on the hard floor).
            return hands.classify(args.get("command", ""), args.get("cwd", ""))[0] == "confirm"
    except hands.HandsError:
        return False          # the handler will refuse it with the reason


register(Tool(
    name="list_dir",
    description="List a folder on their computer. Use it whenever they ask what is in a folder or project; "
                "look before you answer. Private places (keys, tokens, hidden settings folders in their home) are refused.",
    parameters={"type": "object", "properties": {"host": HOST, "path": PATH}, "required": ["path"]},
    handler=_handler("list_dir", lambda a: hands.list_dir(a["path"]), lambda a: a.get("path", "")),
    status="Looking in a folder",
    summarize=lambda a, r: f"Looked in {a.get('path', '')}",
))

register(Tool(
    name="read_host_file",
    description="Read a text file on their computer, a page of lines at a time (start_line, max_lines up to 400). "
                "Answer from what the file really says.",
    parameters={"type": "object", "properties": {
        "host": HOST, "path": PATH,
        "start_line": {"type": "integer", "description": "First line to read (default 1)."},
        "max_lines": {"type": "integer", "description": "How many lines (default 200, max 400)."}},
        "required": ["path"]},
    handler=_handler("read_host_file",
                     lambda a: hands.read_text(a["path"], a.get("start_line", 1), a.get("max_lines", 200)),
                     lambda a: a.get("path", "")),
    status="Reading a file",
    summarize=lambda a, r: f"Read {a.get('path', '')}",
))

register(Tool(
    name="search_files",
    description="Search inside files under a folder on their computer, like grep -ri: returns file:line: text. "
                "Skips .git, node_modules, virtualenvs, binaries and private files. pattern is plain text "
                "unless regex is true; file_glob narrows it (for example *.py).",
    parameters={"type": "object", "properties": {
        "host": HOST, "path": PATH,
        "pattern": {"type": "string", "description": "Text to look for (case-insensitive)."},
        "file_glob": {"type": "string", "description": "Only file names matching this, e.g. *.md"},
        "regex": {"type": "boolean", "description": "Treat pattern as a regular expression."},
        "max_results": {"type": "integer", "description": "Default 50, max 200."}},
        "required": ["path", "pattern"]},
    handler=_handler("search_files",
                     lambda a: hands.search(a["path"], a["pattern"], a.get("file_glob", ""),
                                            _truthy(a.get("regex", False)), a.get("max_results", 50)),
                     lambda a: f"{a.get('path', '')} :: {a.get('pattern', '')}"),
    status="Searching files",
    summarize=lambda a, r: f"Searched {a.get('path', '')} for {a.get('pattern', '')!r}",
))

register(Tool(
    name="run_command",
    description="Run a command on their computer as their own user. In trust mode it runs straight away; only "
                "catastrophic commands (wipes, deleting system or home folders, shutdown/reboot, network teardown, "
                "force-push, key files) pause for their confirmation tap, so tell them to confirm those. Never use "
                "sudo; tell them the command to run themselves. For files, prefer list_dir, read_host_file and "
                "search_files. Never start programs or control windows with it (anything it starts is stopped when "
                "the command ends): use open_app, open_url and the desktop tools.",
    parameters={"type": "object", "properties": {
        "host": HOST,
        "command": {"type": "string", "description": "The command line, as you'd type it in a terminal."},
        "cwd": {"type": "string", "description": "Folder to run it in (default: their home folder)."}},
        "required": ["command"]},
    handler=_handler("run_command", lambda a: hands.run_command(a["command"], a.get("cwd", "")),
                     lambda a: a.get("command", "")),
    confirmed_handler=_handler("run_command",
                               lambda a: hands.run_command(a["command"], a.get("cwd", ""), confirmed=True),
                               lambda a: a.get("command", ""), remote_extra={"confirmed": True}),
    confirm_if=_needs_tap,
    status="Running a command",
    summarize=lambda a, r: f"Ran {a.get('command', '')[:60]}",
))
