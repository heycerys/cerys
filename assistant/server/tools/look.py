"""look_at: a picture of a page she made or changed, off their screen (scripts/look.py says what it keeps to). She sees it, and it shows in the chat."""
import importlib.util
import threading
from pathlib import Path

from . import Tool, ToolError, register
from .. import hands, images
from ..config import ROOT

_spec = importlib.util.spec_from_file_location("server_look", ROOT / "scripts" / "look.py")
look = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(look)

_one = threading.Semaphore(2)                       # browsers at once
_shots: dict[str, bytes] = {}                       # result text -> its picture, until the chat has taken it


def _project(file: Path) -> Path:
    """The folder a page belongs to: its repository's top, else its own."""
    return next((p for p in file.parents if (p / ".git").exists() and p != hands.HOME), file.parent)


def look_at(target: str, size: str = "desktop", element: str = "", click: str = "", dark: bool = False, full: bool = False) -> str:
    try:
        root = None
        if look.address(target) is None:
            file = hands.check_read(target)
            if not file.exists():
                raise hands._missing(target)
            target, root = str(file), _project(file if file.is_file() else file / "index.html")
        with _one:
            shot = look.page(target, root=root, allow=lambda p: hands.private_reason(p) is None, size=size, element=element, click=click, dark=True if dark else None, full=bool(full))
        picture = images.clean_tool_image(shot["png"], 1600, 88)
    except (hands.HandsError, look.LookError, images.BadImage) as e:
        raise ToolError(str(e))
    text = look.words(shot, f"{Path(target).name if root else target} ({size})")
    while len(_shots) >= 8:
        _shots.pop(next(iter(_shots)))
    _shots[text] = picture
    return text


register(Tool(
    name="look_at",
    description="SEE a page you made or changed on their desktop: a page running on it (localhost:5173) or an .html/.svg file. The picture is attached for you and they see it in the chat; it also says what is "
                "too wide, broken or an error. It is drawn off their screen, so nothing opens there. After every change to how something looks: look, fix what is off, look again, before you say it is done. "
                "Also when they ask how something looks. Not for websites elsewhere (open_url and screenshot).",
    parameters={"type": "object", "properties": {
        "target": {"type": "string", "description": "localhost address of a running page, or the path of an .html or .svg file."},
        "size": {"type": "string", "description": "desktop (default), phone, tablet, or WIDTHxHEIGHT."},
        "element": {"type": "string", "description": "Only this part of the page: a CSS selector, or words in it."},
        "click": {"type": "string", "description": "Click these first, separated by ; (a CSS selector, or the words on a button)."},
        "dark": {"type": "boolean", "description": "In dark mode."},
        "full": {"type": "boolean", "description": "The whole page, not only the first screen."},
    }, "required": ["target"]},
    handler=look_at,
    status="Looking at it",
    summarize=lambda a, r: r.splitlines()[0][:110] if r else "",
    image_results=lambda a, r: [p] if (p := _shots.pop(r, None)) else [],
))
