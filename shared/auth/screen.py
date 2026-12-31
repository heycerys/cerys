"""Textual login screen for the local entry gate.

Shared by the ``cerys-desktop`` launcher and Cerys's TUI so there is exactly one
password prompt. The screen only talks to ``EntryGate``; it never prints or
stores the password.
"""

from __future__ import annotations

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static

from .entry_gate import AuthError, EntryGate


class GateScreen(ModalScreen[bool]):
    """Ask for the local password, or enrol on first run.

    Dismisses ``True`` once a session is unlocked, ``False`` if the user
    cancelled. The caller decides whether cancelling is allowed.
    """

    CSS = """
    GateScreen {
        align: center middle;
        background: $background 60%;
    }
    #gate {
        width: 56;
        max-width: 90%;
        height: auto;
        border: round $primary;
        background: $surface;
        padding: 1 2;
    }
    #gate .title {
        text-style: bold;
        color: $text;
        padding-bottom: 1;
    }
    #gate .hint {
        color: $text-muted;
        padding-bottom: 1;
    }
    #gate Input {
        margin-bottom: 1;
    }
    #gate .row {
        height: auto;
        align-horizontal: right;
    }
    #gate Button {
        margin-left: 1;
    }
    #gate #message {
        color: $error;
        height: auto;
        min-height: 0;
    }
    """

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, gate: EntryGate | None = None, *,
                 allow_cancel: bool = True, title: str = "Cerys Desktop"):
        super().__init__()
        self.gate = gate or EntryGate()
        self.allow_cancel = allow_cancel
        self.title_text = title
        self._load_error = ""
        try:
            self.enrolling = not self.gate.has_credential()
        except AuthError as exc:
            self.enrolling = False
            self._load_error = str(exc)
        self._waiting = 0.0

    def compose(self) -> ComposeResult:
        with Vertical(id="gate"):
            yield Label(f"{self.title_text} — local entry", classes="title")
            if self.enrolling:
                yield Static("First run: set the local login for this machine.",
                             classes="hint")
                yield Input(placeholder="Name (owner)", id="username",
                            value="owner")
            else:
                yield Static(f"Locked · {self.gate.username()}", classes="hint")
            yield Input(placeholder="Password", password=True, id="password")
            if self.enrolling:
                yield Input(placeholder="Repeat password", password=True,
                            id="confirm")
            yield Static(self._load_error, id="message")
            with Horizontal(classes="row"):
                yield Button("Cancel" if self.allow_cancel else "Quit",
                             id="cancel")
                yield Button("Set login" if self.enrolling else "Unlock",
                             id="submit", variant="primary")

    def on_mount(self) -> None:
        self.query_one("#password", Input).focus()

    # -- actions --------------------------------------------------------
    def action_cancel(self) -> None:
        if self.allow_cancel:
            self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "cancel":
            if self.allow_cancel:
                self.action_cancel()
            else:
                self.app.exit()
        else:
            self._submit()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self._submit()

    def _message(self, text: str) -> None:
        self.query_one("#message", Static).update(text)

    def _busy(self, busy: bool) -> None:
        for wid in ("#submit", "#cancel"):
            try:
                self.query_one(wid, Button).disabled = busy
            except Exception:                          # pragma: no cover - layout
                pass

    def _submit(self) -> None:
        if self._waiting:
            return
        password_widget = self.query_one("#password", Input)
        password = password_widget.value
        try:
            if self.enrolling:
                username = self.query_one("#username", Input).value.strip() or "owner"
                confirm = self.query_one("#confirm", Input).value
                if password != confirm:
                    self._message("Passwords do not match.")
                    return
                self.gate.enrol(username, password)
                session = self.gate.verify(password)
            else:
                session = self.gate.verify(password)
        except AuthError as exc:
            password_widget.value = ""
            password_widget.focus()
            if exc.retry_after > 0:
                self._start_wait(exc.retry_after)
                self._message(f"Too many attempts — wait {exc.retry_after:.0f}s.")
            else:
                self._message(str(exc) if self.enrolling else "Login failed.")
            return
        except OSError as exc:                         # pragma: no cover - fs
            self._message(f"Could not read the local login: {exc}")
            return
        password_widget.value = ""
        self.dismiss(session is not None)

    def _start_wait(self, seconds: float) -> None:
        self._waiting = seconds
        self._busy(True)
        self.set_timer(seconds, self._end_wait)

    def _end_wait(self) -> None:
        self._waiting = 0.0
        self._busy(False)
        self._message("")
        self.query_one("#password", Input).focus()
