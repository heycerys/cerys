"""The pictures she looked at, shown to the owner too: in the terminal itself where it can draw, as a card in Cerys Desktop's Repl.

Whatever a tool showed her (look_at, look_at_terminal, screenshot, view_image, pages of a PDF) is a cleaned JPEG in $CERYS_CACHE_DIR/images already
(media.py: owner-only, at most 200 and 7 days, gone with "Forget everything"). Nothing more is stored for this: here is only which ones this session
had, in memory. Kitty, Ghostty, WezTerm and Konsole draw with the kitty protocol, iTerm2 with its own; anywhere else, and in tmux, there is a line that
opens the picture. CERYS_PICTURES=0 or `/pictures off` keeps to that line everywhere. Loaded when the first picture comes.
"""
from __future__ import annotations

import base64
import io
import os
import re
import shutil
import struct
import subprocess
from pathlib import Path

import config
import media

SEEN: list[dict] = []                               # {"id", "name", "path", "width", "height"}, newest last
MAX_LISTED = 100
COLS, ROWS = 64, 22                                 # a thumbnail is at most this many cells
_NAME = re.compile(r"^img_([0-9a-f]{32})\.jpg$")


class Gone(ValueError):
    """Safe to show."""


def add(ref: dict) -> dict | None:
    """A picture from a tool result, as the frontends know it. None for anything that isn't one of ours."""
    path = Path(str((ref or {}).get("path") or ""))
    m = _NAME.match(path.name)
    if not m or path.parent != media.images_dir() or not path.is_file():
        return None
    try:
        from PIL import Image
        with Image.open(path) as im:
            width, height = im.size
    except Exception:  # noqa: BLE001 - a picture that can't be read isn't shown
        return None
    meta = {"id": m[1], "name": " ".join(str(ref.get("name") or "Picture").split())[:120], "path": str(path), "width": width, "height": height}
    SEEN[:] = [p for p in SEEN if p["id"] != m[1]][-(MAX_LISTED - 1):] + [meta]
    return meta


def find(ident: str) -> Path:
    """The file for an id. Only ever one of our own names, never a path."""
    if isinstance(ident, str) and re.fullmatch(r"[0-9a-f]{32}", ident):
        path = media.images_dir() / f"img_{ident}.jpg"
        if path.is_file() and not path.is_symlink():
            return path
    raise Gone("that picture isn't kept any more")


def data_url(ident: str) -> str:
    return "data:image/jpeg;base64," + base64.b64encode(find(ident).read_bytes()).decode()


def save(ident: str) -> Path:
    """A copy in their downloads."""
    import attach
    source, name = find(ident), next((p["name"] for p in SEEN if p["id"] == ident), "picture")
    stem = re.sub(r"[^\w.-]+", "-", name).strip("-.")[:60] or "picture"
    return attach.store_rules.copy_to(source, attach.downloads(), f"{stem}.jpg")


def show_full(ident: str) -> None:
    """In their own picture viewer."""
    subprocess.Popen(["xdg-open", str(find(ident))], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


# -- in the terminal ---------------------------------------------------------
def wanted() -> bool:
    if (env := os.environ.get("CERYS_PICTURES", "").strip().lower()):
        return env not in ("0", "off", "no", "false")
    return config.load().get("pictures", True) is not False


def protocol(env=None) -> str:
    """"kitty", "iterm" or "" (it can't draw)."""
    env = os.environ if env is None else env
    if env.get("TMUX") or env.get("STY"):
        return ""
    term, program = env.get("TERM", ""), env.get("TERM_PROGRAM", "")
    if env.get("KITTY_WINDOW_ID") or term in ("xterm-kitty", "xterm-ghostty") or program in ("ghostty", "WezTerm") or env.get("KONSOLE_VERSION"):
        return "kitty"
    return "iterm" if program == "iTerm.app" else ""


def _cell(fd: int) -> tuple[float, float]:
    """A character's size in pixels, as the terminal says, else the usual one."""
    try:
        import fcntl
        import termios
        rows, cols, w, h = struct.unpack("HHHH", fcntl.ioctl(fd, termios.TIOCGWINSZ, b"\0" * 8))
        if rows and cols and w and h:
            return w / cols, h / rows
    except OSError:
        pass
    return 9.0, 19.0


def drawn(path: str | Path, kind: str, room: int, cell: tuple[float, float] = (9.0, 19.0), indent: int = 4) -> str:
    """The picture as a terminal takes it, small enough for `room` columns; '' when it can't be drawn. The lines it needs are made first and the cursor
    ends below it, so nothing is written over whatever the terminal does with its own cursor."""
    from PIL import Image
    cols = max(8, min(COLS, room))
    with Image.open(path) as im:
        im = im.convert("RGB")
        scale = min(cols * cell[0] / im.width, ROWS * cell[1] / im.height, 1.0)
        width, height = max(1, round(im.width * scale)), max(1, round(im.height * scale))
        c, r = max(1, round(width / cell[0])), max(1, round(height / cell[1]))
        im = im.resize((width, height), Image.LANCZOS)
        out = io.BytesIO()
        im.save(out, "PNG", optimize=True)
    data = base64.b64encode(out.getvalue()).decode()
    if kind == "kitty":
        parts = [data[i:i + 4096] for i in range(0, len(data), 4096)]
        picture = "".join(f"\x1b_G{f'a=T,f=100,t=d,c={c},r={r},C=1,q=2,' if i == 0 else 'q=2,'}m={int(i < len(parts) - 1)};{p}\x1b\\" for i, p in enumerate(parts))
    elif kind == "iterm":
        picture = f"\x1b]1337;File=inline=1;width={c};height={r};preserveAspectRatio=1;doNotMoveCursor=1:{data}\x07"
    else:
        return ""
    # ESC D makes a line without being one: the whole picture has to reach the terminal as one line, or the prompt is drawn in between (repl_input.LiveOut).
    return "\x1bD" * r + f"\x1b[{r}A\x1b[{indent}C" + picture + "\r" + (f"\x1b[{r - 1}B" if r > 1 else "") + "\n"


def for_terminal(meta: dict, out, room: int) -> str:
    kind = protocol()
    if not kind or not wanted():
        return ""
    try:
        if not out.isatty():
            return ""
        return drawn(meta["path"], kind, room, _cell(out.fileno()))
    except Exception:  # noqa: BLE001 - the line below it still opens the picture
        return ""


def link(path: str | Path, words: str) -> str:
    """Words that open the file on a click, where the terminal can."""
    return f"\x1b]8;;{Path(path).as_uri()}\x1b\\{words}\x1b]8;;\x1b\\" if shutil.which("xdg-open") or os.uname().sysname == "Darwin" else words


def command(arg: str, cfg: dict) -> list[tuple[str, str]]:
    """/pictures, for both Repls: lines to say, with their style. `cfg`: the running settings (cerys._cfg)."""
    words = arg.split()
    if words in (["on"], ["off"]):
        cfg["pictures"] = words == ["on"]
        config.change("pictures", cfg["pictures"])
        return [("Pictures are drawn in the terminal." if words == ["on"] else "Pictures are only a line that opens them.", "dim")]
    if words and words[-1].isdigit() and words[:-1] in ([], ["save"], ["open"]):
        if not 1 <= int(words[-1]) <= len(SEEN):
            return [("There is no picture with that number. /pictures lists them.", "yellow")]
        ident = SEEN[int(words[-1]) - 1]["id"]
        try:
            if words[0] == "save":
                return [(f"Saved as {save(ident)}", "")]
            show_full(ident)
        except (Gone, OSError) as e:
            return [(str(e), "yellow")]
        return []
    if words:
        return [("/pictures: what she looked at.  /pictures <n> opens one · /pictures save <n> · /pictures on|off (drawn in the terminal)", "dim")]
    if not SEEN:
        return [("She hasn't looked at anything in this session. After a change to a page she looks by herself, or ask: \"show me how it looks on a phone\".", "dim")]
    return [(f"  {n}  {p['name']}  ({p['width']}x{p['height']})", "") for n, p in enumerate(SEEN, 1)] + [("/pictures <n> opens one, /pictures save <n> puts a copy in your downloads.", "dim")]
