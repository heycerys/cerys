"""The keyboard side of the line REPL: what makes typing while she works safe, and what the prompt can do.

While they can type, prompt_toolkit owns the bottom of the screen. So:
- `LiveOut`: only finished lines are printed above the prompt. The line she is still writing (and the spinner) is part of the prompt itself; printed
  half, the next redraw would wipe it out.
- `Asker`: a question of hers ("allow it?", ask_user) is answered in the same prompt. Reading the keyboard from her thread instead got nothing: the
  prompt had it, and she waited for ever.
- the menu for `/commands`, skills and `@files` (mentions.py, the same in Cerys Desktop's Repl), a new line, Esc to stop her, pictures from the clipboard.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import sys
import textwrap
import threading

import cerys_ui as ui

_PICTURE = ("\x1b_G", "\x1b]1337;")


class LiveOut:
    """Stands in for stdout. `redraw()` is called when the unfinished line changed; `live()` is that line, for the prompt to show."""

    def __init__(self, inner, redraw=lambda: None):
        self.inner, self.redraw, self.part = inner, redraw, ""
        self._lock = threading.Lock()

    encoding = "utf-8"

    def isatty(self) -> bool:
        return bool(getattr(self.inner, "isatty", lambda: False)())

    def fileno(self) -> int:
        return self.inner.fileno()

    @staticmethod
    def _tidy(line: str) -> str:
        """What is left to see of a line that went back to its start (the spinner does)."""
        if any(mark in line for mark in _PICTURE):
            return line
        body = line.rstrip("\r") if not line.endswith("\r\x1b[K") else ""
        return body.rsplit("\r", 1)[-1].replace("\x1b[K", "")

    def write(self, text: str) -> int:
        with self._lock:
            *whole, rest = (self.part + text).split("\n")
            changed = rest != self.part
            self.part = self._tidy(rest)
            if whole:
                self.inner.write("".join(self._tidy(line) + "\n" for line in whole))
        if changed:
            self.redraw()
        return len(text)

    def flush(self) -> None:
        pass

    def live(self) -> str:
        return self.part

    def close(self) -> None:
        with self._lock:
            rest, self.part = self.part, ""
        if rest.strip():
            self.inner.write(rest + "\x1b[0m\n")
        self.inner.flush()


class Asker:
    """One question at a time, from her thread to their keyboard."""

    def __init__(self, on_change=lambda: None):
        self.on_change = on_change                  # the prompt has to look different now
        self._one = threading.Lock()
        self._done = threading.Event()
        self.now: dict | None = None
        self._answer: str | None = None

    def ask(self, label: str, *, kind: str = "question", always: bool = False, timeout: float | None = None) -> str | None:
        """Their answer; '' when they said no or stopped her, None when the time was up. kind: approval | question | secret."""
        with self._one:
            self._answer = None
            self._done.clear()
            self.now = {"label": label, "kind": kind, "always": always}
            self.on_change()
            try:
                return self._answer if self._done.wait(timeout or None) else None
            finally:
                self.now = None
                self.on_change()

    def take(self, text: str) -> bool:
        """What they sent while a question was open. False: that was no answer to it, so it is a message like any other."""
        now = self.now
        if now is None:
            return False
        if now["kind"] == "approval":
            word = text.strip().lower()
            answers = {"": "", "y": "y", "yes": "y", "ok": "y", "n": "", "no": ""} | ({"a": "a", "always": "a"} if now["always"] else {})
            if word not in answers:
                return False
            text = answers[word]
        self._answer = text
        self._done.set()
        return True

    def cancel(self) -> bool:
        if self.now is None:
            return False
        self._answer = ""
        self._done.set()
        return True


def message(mode: str, live: str, asked: dict | None, count: int = 0):
    """The prompt: her unfinished line, the rule, and what they type after."""
    from prompt_toolkit.formatted_text import ANSI, FormattedText, merge_formatted_text, to_formatted_text
    top = to_formatted_text(ANSI(live)) if live else []
    if asked is None:
        return merge_formatted_text([FormattedText(top), ui.prompt_message(mode)])
    line = f"bold {ui.SKIN.warn}"
    if asked["kind"] == "approval":
        hint = "y yes · " + ("a always in this session · " if asked["always"] else "") + "n no"
        wide = max(20, shutil.get_terminal_size().columns - 5)       # the prompt cuts a long line off instead of wrapping it
        label = "\n    ".join(w for one in asked["label"].splitlines() for w in textwrap.wrap(one, wide, break_on_hyphens=False) or [""])
        parts = [(line, f"  {ui.SKIN.g_ask} {label}\n"), ("class:modehint", f"  {hint}\n"), (line, "  allow it? ")]
    else:
        parts = [(line, f"  {ui.SKIN.g_ask} {asked['label'] or 'your answer'} "), (line, "> ")]
    return merge_formatted_text([FormattedText(top), FormattedText([("", "\n"), *parts])])


class Menu:
    """prompt_toolkit's completer over mentions.complete()."""

    def __new__(cls, complete):
        from prompt_toolkit.completion import Completer, Completion, ThreadedCompleter

        class _Menu(Completer):
            def get_completions(self, document, _event):
                for item in complete(document.text_before_cursor):
                    yield Completion(item["insert"], start_position=-item["back"], display=item["label"], display_meta=item.get("hint", ""))
        return ThreadedCompleter(_Menu())


def wants_menu():
    """Only while they type a /command or an @path, so there is no empty room kept under the prompt otherwise."""
    from prompt_toolkit.filters import Condition
    return Condition(lambda: bool(re.search(r"^/[\w-]*$|^/(?:settings|config|mcp) [^\n]*$|(?:^|[\s(\[])@[^\s]*$", _before(kb_app()))))


# -- the clipboard -----------------------------------------------------------
def _clip(*argv: str) -> bytes:
    try:
        r = subprocess.run(argv, capture_output=True, timeout=5, stdin=subprocess.DEVNULL)
        return r.stdout if r.returncode == 0 else b""
    except (OSError, subprocess.TimeoutExpired):
        return b""


def clipboard() -> tuple[str, bytes]:
    """("picture", its bytes), ("text", utf-8) or ("", b""). Read only when they press the key."""
    if shutil.which("wl-paste") and (kinds := _clip("wl-paste", "--list-types").decode("utf-8", "replace").split()):
        if kind := next((k for k in ("image/png", "image/jpeg", "image/webp", "image/bmp", "image/gif") if k in kinds), ""):
            return "picture", _clip("wl-paste", "--type", kind)
        return "text", _clip("wl-paste", "--no-newline")
    if shutil.which("xclip"):
        if b"image/png" in _clip("xclip", "-selection", "clipboard", "-t", "TARGETS", "-o"):
            return "picture", _clip("xclip", "-selection", "clipboard", "-t", "image/png", "-o")
        return "text", _clip("xclip", "-selection", "clipboard", "-o")
    if sys.platform == "darwin":
        return "text", _clip("pbpaste")
    return "", b""


def bindings(kb, *, asker: Asker, busy, stop, paste_picture) -> None:
    """Adds the keys to `kb`. busy(): is she at work; stop(): stop her; paste_picture(bytes) -> what goes into the line for it."""
    from prompt_toolkit.filters import Condition, completion_is_selected, has_completions

    asking = Condition(lambda: asker.now is not None)
    working = Condition(lambda: bool(busy()))

    @kb.add("enter", filter=completion_is_selected)
    def _choose(event) -> None:
        buffer = event.current_buffer
        buffer.complete_state = None                         # the chosen words are in the line already
        if buffer.text.startswith("/") and " " not in buffer.text.strip():
            buffer.validate_and_handle()                     # a command by itself: that was the whole message

    @kb.add("enter", filter=Condition(lambda: _before(kb_app()).endswith("\\")) & ~asking & ~completion_is_selected)
    def _slash_line(event) -> None:
        event.current_buffer.delete_before_cursor(1)
        event.current_buffer.insert_text("\n")

    @kb.add("escape", "enter", filter=~asking)
    @kb.add("c-j", filter=~asking)
    def _new_line(event) -> None:
        event.current_buffer.insert_text("\n")

    @kb.add("escape", filter=has_completions)
    def _close_menu(event) -> None:
        event.current_buffer.cancel_completion()

    @kb.add("escape", filter=asking & ~has_completions)
    def _no(_event) -> None:
        asker.cancel()

    @kb.add("escape", filter=working & ~asking & ~has_completions)
    def _stop(_event) -> None:
        stop()

    @kb.add("c-v", filter=~asking)
    def _paste(event) -> None:
        kind, data = clipboard()
        if kind == "picture" and data:
            event.current_buffer.insert_text(paste_picture(data))
        elif data:
            event.current_buffer.insert_text(re.sub(r"\r\n?", "\n", data.decode("utf-8", "replace")))


def kb_app():
    from prompt_toolkit.application.current import get_app
    return get_app()


def _before(app) -> str:
    return app.current_buffer.document.text_before_cursor
