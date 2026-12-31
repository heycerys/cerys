"""Desktop GUI control tools: open apps and URLs, manage windows, type, press keys, move/click the mouse,
clipboard and screenshots. The policy lives in server/hands.py."""
import re
import time
from pathlib import Path

from . import Tool, ToolError, register
from .. import hands, hands_remote, images, permissions

HOST = {"type": "string",
        "description": "Which computer: 'desktop' (their workstation at home; the default), or 'laptop' when it is connected."}


def _handler(tool: str, fn, target):
    def handler(**args):
        t0 = time.monotonic()
        host = "?"
        try:
            host = hands.resolve_host(args.get("host"))
            if host == "desktop":
                result = fn(args)
            else:
                result = hands_remote.call(host, tool, {k: v for k, v in args.items() if k != "host"})
            hands.audit(host, tool, target(args), "ok", int((time.monotonic() - t0) * 1000))
            return result
        except hands.HandsError as e:
            hands.audit(host, tool, target(args), f"refused: {e}", int((time.monotonic() - t0) * 1000))
            raise ToolError(str(e))
    return handler


def _needs_tap(name: str):
    """Free runs them directly, careful asks about each; moderate lets the harmless ones through (scripts/freedom.py). What `open_app` would start is
    held to the same floor as a command, in every preset."""
    def check(args: dict) -> bool:
        app = str(args.get("app") or "") if name == "open_app" else ""
        return bool(app) and hands.app_kind(app) == "confirm" or permissions.wants_tap(name, args, everyday=not app or hands.plain_app(app))
    return check


def _gui_tool(name: str, description: str, parameters: dict, fn, target, status: str, summarize=None,
              image_results=None):
    register(Tool(
        name=name,
        description=description,
        parameters=parameters,
        handler=_handler(name, fn, target),
        confirm_if=_needs_tap(name),
        status=status,
        summarize=summarize or (lambda a, r: r[:80]),
        image_results=image_results,
    ))


_SHOT_RE = re.compile(r"^Screenshot of .* saved to (.+?) \([^()]*\)\.$")


def _screenshot_images(args: dict, result: str) -> list[bytes]:
    """The picture she just took, so the next model round can actually see it."""
    m = _SHOT_RE.match(str(result or "").strip())
    if not m:
        return []
    p = Path(m.group(1))
    if not p.is_file() or p.is_symlink():
        return []
    return [images.clean_tool_image(p.read_bytes())]


WINDOW = {"type": "string",
          "description": "Which window: an app name (firefox, kitty, cerys-desktop), part of its title, 'active' for the "
                         "window in front, or 'last' for the one you opened most recently."}


def _first_line(a: dict, r: str) -> str:
    return (r or "").splitlines()[0][:100] if r else ""


_gui_tool(
    "open_app",
    "Open a program on their desktop and bring it to the front (firefox, spotify, code, a terminal, an app's menu "
    "name, or 'browser' for their default web browser). By default it switches to the closest "
    "fresh EMPTY workspace (so only the new window is there, never themselves/Cerys Desktop or unrelated windows split beside "
    "it) and opens a new window even if the app is already open. "
    "Pass workspace='current' to stay on the focused workspace, or a workspace number/name (e.g. '3') to use that "
    "one. It waits until the window has drawn itself and the result says where it is, or that it crashed: believe it, "
    "and don't open the same program again.",
    {"type": "object", "properties": {"host": HOST,
                                      "app": {"type": "string", "description": "Program/command line or app name."},
                                      "new_window": {"type": "boolean",
                                                     "description": "Open another window even if it's already open."},
                                      "workspace": {"type": "string",
                                                    "description": "Optional workspace: omit for a fresh empty one "
                                                                   "(default), 'current', or a number/name like '3'."}},
     "required": ["app"]},
    lambda a: hands.open_app(a["app"], bool(a.get("new_window", False)), a.get("workspace", "") or ""),
    lambda a: a.get("app", ""), "Opening an app", _first_line,
)

_gui_tool(
    "open_url",
    "Open a web page on their desktop in their default browser. By default it goes to the closest "
    "fresh EMPTY workspace (a new browser window there, so unrelated tabs/windows aren't in the screenshot); pass "
    "workspace='current' for a new tab in the open browser, or a workspace number/name. It waits for the page: the "
    "result says which window/workspace it went to and that it has finished loading (then you need no screenshot to "
    "check it), or that it crashed. Put the whole destination in the URL when you can (a search, a place on a map).",
    {"type": "object", "properties": {"host": HOST,
                                      "url": {"type": "string", "description": "http(s) URL."},
                                      "workspace": {"type": "string",
                                                    "description": "Optional workspace: omit for fresh (default), "
                                                                   "'current', or a number/name like '3'."}},
     "required": ["url"]},
    lambda a: hands.open_url(a["url"], a.get("workspace", "") or ""),
    lambda a: a.get("url", ""), "Opening a web page", _first_line,
)

_gui_tool(
    "list_windows",
    "List the windows open on their desktop, most recently used first; * marks the window in front. Each window shows "
    "its workspace and monitor, and the end summarizes monitors and the next fresh workspace.",
    {"type": "object", "properties": {"host": HOST}},
    lambda a: hands.list_windows(), lambda a: "windows", "Looking at open windows",
    lambda a, r: r.splitlines()[0] if r else "",
)

_gui_tool(
    "list_workspaces",
    "See their desktop's live monitors and workspaces: which workspace each "
    "monitor is showing, what windows/apps are on each workspace, which are occupied or empty, and the next fresh "
    "workspace new programs would open on. Call this before choosing a workspace or when they ask where something is.",
    {"type": "object", "properties": {"host": HOST}},
    lambda a: hands.list_workspaces(), lambda a: "workspaces", "Looking at workspaces",
    lambda a, r: r.splitlines()[0] if r else "",
)

_gui_tool(
    "switch_workspace",
    "Switch to a workspace (workstation) on their desktop, e.g. '3', a workspace name, or 'fresh' for the closest empty "
    "one. Reports the focused monitor and what windows are there. Use this when they say to go to a specific workspace; "
    "open_app/open_url already choose a fresh workspace by default.",
    {"type": "object", "properties": {"host": HOST,
                                      "workspace": {"type": "string",
                                                    "description": "Workspace number/name, or 'fresh'."}},
     "required": ["workspace"]},
    lambda a: hands.switch_workspace(a["workspace"]), lambda a: a.get("workspace", ""), "Switching workspaces",
    _first_line,
)

_gui_tool(
    "focus_window",
    "Bring a window on their desktop to the front (switch to it).",
    {"type": "object", "properties": {"host": HOST, "window": WINDOW}, "required": ["window"]},
    lambda a: hands.focus_window(a["window"]), lambda a: a.get("window", ""), "Switching windows", _first_line,
)

_gui_tool(
    "close_window",
    "Close a window on their desktop. It waits and the result says whether the window really closed (an app can "
    "stop to ask about unsaved work). 'last' or 'it' = the window you opened most recently. Cerys Desktop, where they talk "
    "to you, is only closed if they name it.",
    {"type": "object", "properties": {"host": HOST, "window": WINDOW}, "required": ["window"]},
    lambda a: hands.close_window(a["window"]), lambda a: a.get("window", ""), "Closing a window", _first_line,
)

_gui_tool(
    "type_text",
    "Type text on their desktop like the keyboard. Pass window (e.g. 'firefox') to bring that window to the front "
    "first; without it the text goes to the window already in front. The result names the window that got it.",
    {"type": "object", "properties": {"host": HOST,
                                      "text": {"type": "string", "description": "Text to type."},
                                      "window": WINDOW},
     "required": ["text"]},
    lambda a: hands.type_text(a["text"], a.get("window", "") or ""),
    lambda a: f"{len(str(a.get('text', '')))} chars" + (f" -> {a.get('window')}" if a.get("window") else ""),
    "Typing", _first_line,
)

_gui_tool(
    "press_keys",
    "Press keys and shortcuts on their desktop, comma separated, in order: e.g. 'ctrl+l' or 'ctrl+t, Return'. "
    "A part that isn't a key is typed as text, so 'ctrl+l, youtube.com, Return' goes to a web address. "
    "Modifiers: ctrl, alt, shift, super. Pass window to bring that window to the front first.",
    {"type": "object", "properties": {"host": HOST,
                                      "keys": {"type": "string", "description": "Keys, comma separated."},
                                      "window": WINDOW},
     "required": ["keys"]},
    lambda a: hands.press_keys(a["keys"], a.get("window", "") or ""),
    lambda a: a.get("keys", "") if all(hands._is_key(k) for k in str(a.get("keys", "")).split(",") if k.strip())
    else "keys with text",
    "Pressing keys", _first_line,
)

POINT_X = {"type": "integer",
           "description": "Across the last screenshot (or its zoomed region), 0 (left edge) to 1000 (right edge)."}
POINT_Y = {"type": "integer",
           "description": "Down the last screenshot (or its zoomed region), 0 (top edge) to 1000 (bottom edge)."}

_gui_tool(
    "move_cursor",
    "Move the mouse pointer to a spot you saw in the last screenshot: point at it with x and y from 0 to 1000 "
    "across that picture (0,0 top left, 1000,1000 bottom right), not screen pixels. After a zoomed region screenshot, "
    "x and y are across that zoomed picture.",
    {"type": "object", "properties": {"host": HOST, "x": POINT_X, "y": POINT_Y},
     "required": ["x", "y"]},
    lambda a: hands.move_cursor(a["x"], a["y"]), lambda a: f"{a.get('x')},{a.get('y')}", "Moving the cursor",
)

_gui_tool(
    "click",
    "Click the mouse on their desktop (left/right/middle; count 1-5) on a spot you saw in the last screenshot: point "
    "at it with x and y from 0 to 1000 across that picture (0,0 top left, 1000,1000 bottom right), not screen "
    "pixels. After a zoomed region screenshot, x and y are across that zoomed picture. Leave x and y out to click "
    "where the pointer already is. For a small target or if a click misses, take a zoomed screenshot region around "
    "it and click on that picture instead of guessing again. The result says when nothing on the screen changed.",
    {"type": "object", "properties": {
        "host": HOST,
        "button": {"type": "string", "enum": ["left", "right", "middle"]},
        "x": POINT_X, "y": POINT_Y,
        "count": {"type": "integer", "description": "Clicks (default 1, max 5)."}}},
    lambda a: hands.click(a.get("button", "left"), a.get("x"), a.get("y"), a.get("count", 1)),
    lambda a: f"{a.get('button', 'left')} {a.get('x', '')},{a.get('y', '')}", "Clicking",
)

_gui_tool(
    "clipboard_get",
    "Read the text currently on their desktop clipboard.",
    {"type": "object", "properties": {"host": HOST}},
    lambda a: hands.clipboard_get(), lambda a: "clipboard", "Reading the clipboard",
    lambda a, r: "Read the clipboard",
)

_gui_tool(
    "clipboard_set",
    "Copy text to their desktop clipboard.",
    {"type": "object", "properties": {"host": HOST, "text": {"type": "string"}}, "required": ["text"]},
    lambda a: hands.clipboard_set(a["text"]), lambda a: f"{len(str(a.get('text', '')))} chars",
    "Copying to the clipboard",
)

_gui_tool(
    "screenshot",
    "Take a screenshot of their screen and SEE it (the picture is attached to the result for you). By default it "
    "captures the focused monitor; pass a monitor name, or monitor='all' for an overview of every screen (don't "
    "click from an 'all' overview: take the monitor you mean). Pass region='x,y,width,height' (each 0-1000 on the "
    "chosen monitor) to ZOOM into part of the screen for small targets; clicks after that use x/y 0-1000 across the "
    "zoomed picture. Use it to see what is on screen before clicking/typing and to check what happened after an "
    "action. It waits until the page is drawn. Small print is hard to read on a whole screen: zoom in with region. Also "
    "saves the file on their desktop.",
    {"type": "object", "properties": {"host": HOST, "path": {"type": "string"},
                                      "monitor": {"type": "string",
                                                  "description": "Monitor name, or 'all'; default is the focused monitor."},
                                      "region": {"type": "string",
                                                 "description": "Optional zoom on one monitor: x,y,width,height from "
                                                                "0 to 1000 across that monitor, e.g. '300,200,400,300'."}}},
    lambda a: hands.screenshot(a.get("path", ""), a.get("monitor", ""), a.get("region", "") or ""),
    lambda a: a.get("path", "screenshot"),
    "Taking a screenshot",
    lambda a, r: r[:100],
    image_results=_screenshot_images,
)
