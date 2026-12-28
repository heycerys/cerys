"""A file's text for an edit, and back into the file with nothing changed that wasn't edited.

She works with plain lines that end in \\n. A file can have Windows line ends, a mix of both, or bytes that aren't UTF-8 (an old Latin-1 text). Reading
it "with replacement" and writing that back changed every line end and turned each such letter into a question mark.
"""

from __future__ import annotations

import re
from difflib import SequenceMatcher

_LINE = re.compile(r"[^\n]*\n|[^\n]+$")


def load(raw: bytes) -> str:
    """The text with \\n at every line's end. A byte that isn't UTF-8 becomes a stand-in that dump() turns back into it."""
    return raw.decode("utf-8", "surrogateescape").replace("\r\n", "\n")


def shown(text: str) -> str:
    """The same text for people, programs and messages: the stand-ins as the usual question mark."""
    return text.encode("utf-8", "surrogateescape").decode("utf-8", "replace")


def is_utf8(raw: bytes) -> bool:
    try:
        raw.decode("utf-8")
        return True
    except UnicodeDecodeError:
        return False


def dump(text: str, raw: bytes = b"") -> bytes:
    """What to write for `text`, when the file held `raw` before: lines that stayed keep their line ends, new ones get what the file mostly has."""
    windows = raw.count(b"\r\n")
    unix = raw.count(b"\n") - windows
    if windows:
        text = text.replace("\r\n", "\n")
        if unix:
            text = _mixed(text, raw, "\r\n" if windows > unix else "\n")
        else:
            text = text.replace("\n", "\r\n")
    return text.encode("utf-8", "surrogateescape")


def _mixed(text: str, raw: bytes, usual: str) -> str:
    old, new = _LINE.findall(raw.decode("utf-8", "surrogateescape")), _LINE.findall(text)
    out: list[str] = []
    for what, i1, i2, j1, j2 in SequenceMatcher(None, [x.replace("\r\n", "\n") for x in old], new, autojunk=False).get_opcodes():
        out += old[i1:i2] if what == "equal" else [x.replace("\n", usual) for x in new[j1:j2]]
    return "".join(out)
