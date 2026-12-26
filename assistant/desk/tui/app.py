"""Cerys's Textual TUI REPL (ADR-0018).

The TUI is one frontend over ``session.CerysSession``: the same agent loop,
modes, tools, plans, scratchpad, subagents and voice as the CLI. It does not
own policy, memory or a second agent.
"""

from __future__ import annotations

import os
import threading

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Collapsible, Footer, Header, Input, Static

from rich.markup import escape

import cerys
import session as session_mod
from shared.auth.entry_gate import EntryGate
from shared.auth.screen import GateScreen
from shared.peers import PeerMailbox
from shared.surfaces import surfaces as registry_surfaces
from shared.workspace import TmuxWorkspace, WorkspaceError
from safety import redact


class ConfirmScreen(ModalScreen[bool]):
    """Allow/deny one tool action, mirroring the CLI's rail question."""

    CSS = """
    ConfirmScreen { align: center middle; background: $background 60%; }
    #confirm { width: 64; max-width: 92%; height: auto; border: round $warning;
               background: $surface; padding: 1 2; }
    #confirm Static { padding-bottom: 1; }
    #confirm .row { height: auto; align-horizontal: right; }
    """

    BINDINGS = [("escape", "deny", "Deny"), ("y", "allow", "Allow"),
                ("n", "deny", "Deny")]

    def __init__(self, question: str):
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm"):
            yield Static("Cerys wants to:", markup=True)
            yield Static(escape(self.question), markup=False)
            with Horizontal(classes="row"):
                yield Button("Deny (n)", id="deny")
                yield Button("Allow (y)", id="allow", variant="warning")

    def action_allow(self) -> None:
        self.dismiss(True)

    def action_deny(self) -> None:
        self.dismiss(False)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "allow")


class PromptScreen(ModalScreen[str]):
    """Ask one line, mirroring the CLI's ``input()`` prompts.

    Used by commands such as ``/selfedit rollback`` so a full-screen
    frontend never reads the raw terminal from a worker thread.
    """

    CSS = """
    PromptScreen { align: center middle; background: $background 60%; }
    #prompt { width: 68; max-width: 92%; height: auto; border: round $primary;
              background: $surface; padding: 1 2; }
    #prompt Static { padding-bottom: 1; }
    """

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, question: str, *, secret: bool = False):
        super().__init__()
        self.question = question
        self.secret = secret

    def compose(self) -> ComposeResult:
        with Vertical(id="prompt"):
            yield Static(escape(self.question), markup=False)
            yield Input(password=self.secret, id="answer")

    def on_mount(self) -> None:
        self.query_one("#answer", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        self.dismiss(event.value)

    def action_cancel(self) -> None:
        self.dismiss("")


class DiffScreen(ModalScreen[str]):
    """Review a session edit. Dismisses 'revert', 'all' or 'keep'."""

    CSS = """
    DiffScreen { align: center middle; background: $background 60%; }
    #diff { width: 90%; height: 80%; border: round $primary;
            background: $surface; padding: 0 1; }
    #diff .title { text-style: bold; padding: 1 0; }
    #diff .body { height: 1fr; border: round $panel; padding: 0 1; }
    #diff .scope { color: $text-muted; padding-top: 1; }
    #diff .row { height: auto; align-horizontal: right; padding-top: 1; }
    """

    BINDINGS = [("escape", "keep", "Keep"), ("r", "revert", "Revert"),
                ("a", "revert_all", "Revert all")]

    def __init__(self, path: str, diff: str, *, turn: int = 0,
                 scope: str = ""):
        super().__init__()
        self.path = path
        self.diff = diff
        self.turn = turn
        self.scope = scope

    def compose(self) -> ComposeResult:
        title = f"Edit · {escape(self.path)}"
        if self.turn:
            title += f" · turn {self.turn}"
        with Vertical(id="diff"):
            yield Static(title, classes="title", markup=True)
            yield Static(self.diff, classes="body", markup=False)
            if self.scope:
                yield Static(self.scope, classes="scope", markup=False)
            with Horizontal(classes="row"):
                yield Button("Keep (Esc)", id="keep", variant="primary")
                yield Button("Revert all (a)", id="revert-all", variant="warning")
                yield Button("Revert (r)", id="revert", variant="error")

    def action_keep(self) -> None:
        self.dismiss("keep")

    def action_revert(self) -> None:
        self.dismiss("revert")

    def action_revert_all(self) -> None:
        self.dismiss("all")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        mapping = {"revert": "revert", "revert-all": "all", "keep": "keep"}
        self.dismiss(mapping.get(event.button.id or "", "keep"))


class CerysTUI(App):
    """Full-screen REPL: transcript, composer, plan/scratchpad, status."""

    TITLE = "Cerys"
    SUB_TITLE = "coding agent"

    CSS = """
    Screen { layout: vertical; background: $surface; }
    #body { height: 1fr; }
    #main { width: 1fr; height: 1fr; }
    #repl-bar { height: 1; background: $panel; color: $text-muted; padding: 0 1; }
    #repl-bar #repl-identity { width: auto; color: $accent; text-style: bold; padding-right: 1; }
    #repl-bar #repl-meta { width: 1fr; content-align: right middle; color: $text-muted; }
    #transcript { height: 1fr; padding: 0 1; scrollbar-size-vertical: 1; }
    #side { width: 34; height: 1fr; border-left: solid $panel; padding: 0 1; background: $surface; }
    #side .heading { text-style: bold; color: $text-muted; padding-top: 1; }
    #plan, #scratch { height: auto; max-height: 40%; color: $text; }
    #composer {
        height: 3; margin: 0 1; border: round $panel; background: $boost;
        color: $text;
    }
    #composer:focus { border: round $accent; }
    #status { height: 1; background: $panel; color: $text-muted; padding: 0 1; }
    #module-bar { height: 1; background: $panel; color: $text-muted; padding: 0 1; }
    #module-bar .module-title { width: auto; color: $text-muted; padding: 0 1 0 0; }
    #module-bar Button {
        height: 1; min-width: 0; padding: 0 1; margin: 0 1 0 0;
        border: none; background: transparent; color: $text-muted;
    }
    #module-bar Button:hover { background: $boost; color: $text; }
    #module-bar Button.dead { color: $warning; }
    #module-bar Button.missing { color: $text-disabled; }
    #module-bar .module-state { width: 1fr; content-align: right middle; color: $text-muted; }
    .user {
        color: $text; background: $boost; border-left: thick $accent;
        padding: 0 1; margin: 1 0 0 0;
    }
    .assistant { color: $text; padding-bottom: 0; }
    .turn-meta { color: $text-muted; padding-bottom: 1; }
    .notice { color: $text-muted; }
    .error { color: $error; }
    .tool-title { color: $text-muted; }
    Collapsible { margin: 0 0 1 0; padding: 0; }
    """

    BINDINGS = [
        Binding("ctrl+q", "quit", "Quit", priority=True),
        Binding("ctrl+c", "cancel", "Stop", priority=True),
        Binding("shift+tab", "next_mode", "Mode", priority=True),
        Binding("f9", "push_to_talk", "Talk", priority=True),
        Binding("f1", "help", "Help", priority=True),
        Binding("ctrl+l", "clear", "Clear", priority=True),
    ]

    def __init__(self, *, gate: EntryGate | None = None, workspace=None):
        super().__init__()
        self.gate = gate or EntryGate()
        self.workspace = workspace or TmuxWorkspace()
        self.session: session_mod.CerysSession | None = None
        self._peer_name = (os.environ.get("CERYS_APP_PEER_NAME") or "cerys").strip().lower()
        self._peer_seen: set[str] = set()
        self._peer_unread = 0
        self._assistant: Static | None = None
        self._assistant_text: list[str] = []
        self._tool_bodies: list[Static] = []
        self._mode = "chat"
        self._snapshot: dict = {}
        self._turn_started = 0.0
        self._turn_base_tokens = 0
        self._turn_mode = "chat"
        self._turn_model = ""

    # -- layout ---------------------------------------------------------
    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with Horizontal(id="module-bar"):
            yield Static("modules", classes="module-title")
            for surface in registry_surfaces():
                yield Button(surface.label, id=f"module-{surface.id}",
                             classes="module-tab")
            yield Static("workspace", id="module-state", classes="module-state")
        with Horizontal(id="repl-bar"):
            yield Static("✳ Cerys", id="repl-identity")
            yield Static("", id="repl-meta")
        with Horizontal(id="body"):
            with Vertical(id="main"):
                yield VerticalScroll(id="transcript")
                yield Input(placeholder="Message Cerys…  (/help commands · Shift+Tab mode)",
                            id="composer")
                yield Static("", id="status")
            with Vertical(id="side"):
                yield Static("Plan", classes="heading")
                yield Static("", id="plan")
                yield Static("Scratchpad", classes="heading")
                yield Static("", id="scratch")
        yield Footer()

    # -- startup --------------------------------------------------------
    def on_mount(self) -> None:
        self._refresh_module_bar()
        self._refresh_peers()
        self.set_interval(2.0, self._refresh_module_bar)
        self.set_interval(5.0, self._refresh_peers)
        if self.gate.check_session() is None:
            self.push_screen(GateScreen(self.gate, title="Cerys"), self._after_gate)
            return
        self._start()

    def _refresh_peers(self) -> None:
        """Show new local peer messages and keep the unread count current."""
        try:
            box = PeerMailbox()
            rows = box.list(self._peer_name, limit=20, unread=True)
        except Exception:
            return
        self._peer_unread = len(rows)
        fresh = [row for row in rows if row["id"] not in self._peer_seen]
        for row in fresh:
            self._peer_seen.add(row["id"])
        for row in reversed(fresh[:3]):
            self._add_static(
                f"peer · {row['from']} · {row['topic']}: {redact(row['preview'])}"
                f"  ·  peer_read {row['id']}",
                classes="notice", markup=False)
        if len(fresh) > 3:
            self._add_static(f"{len(fresh) - 3} more peer messages · peer_list",
                             classes="notice")
        self._refresh_module_bar()

    def _refresh_module_bar(self) -> None:
        """Paint the registry modules and the live/dead workspace tabs."""
        running = False
        windows: dict[str, dict] = {}
        state = "workspace off"
        try:
            if self.workspace.available():
                data = self.workspace.status()
                if data.get("running"):
                    running = True
                    windows = {str(w["name"]): w for w in data.get("windows", [])}
                    dead = sum(1 for w in windows.values() if w.get("dead"))
                    state = f"workspace · {len(windows)} tab{'s' if len(windows) != 1 else ''}"
                    if dead:
                        state += f" · {dead} dead"
        except (WorkspaceError, OSError) as exc:
            state = f"workspace ? {str(exc)[:60]}"
        if self._peer_unread:
            state += f" · peers {self._peer_unread}"
        for surface in registry_surfaces():
            try:
                button = self.query_one(f"#module-{surface.id}", Button)
            except Exception:                          # pragma: no cover - layout
                continue
            window = windows.get(surface.id)
            dead = bool(window and window.get("dead"))
            if not surface.ready:
                label = f"{surface.label} ×"
            elif window is None:
                label = f"{surface.label} ·"
            elif dead:
                label = f"{surface.label} ✗"
            else:
                label = surface.label
            button.label = label
            button.disabled = not surface.ready or not running
            button.set_class(dead, "dead")
            button.set_class(not surface.ready, "missing")
        try:
            self.query_one("#module-state", Static).update(escape(state))
        except Exception:                              # pragma: no cover - layout
            pass

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id or ""
        if not button_id.startswith("module-"):
            return
        surface_id = button_id.removeprefix("module-")
        try:
            self.workspace.focus(surface_id)
        except (WorkspaceError, OSError) as exc:
            self._add_static(f"workspace: {exc}", classes="error", markup=False)
        else:
            self._add_static(f"focused {surface_id} in the workspace",
                             classes="notice")

    def _after_gate(self, ok: bool) -> None:
        if ok:
            self._start()
        else:
            self.exit()

    def _start(self) -> None:
        self.session = session_mod.CerysSession(capture_console=True)
        self.session.subscribe(self._on_session_event)
        self.session.prompt_callback = self._prompt_from_worker
        cerys.RAIL.confirm = self._confirm_from_worker
        self._welcome()
        self.session.push_snapshot()
        self.query_one("#composer", Input).focus()
        self.run_worker(self._scan_project, thread=True, exit_on_error=False)

    def _scan_project(self) -> None:
        try:
            context = cerys.scan_project(".")
        except Exception:                              # pragma: no cover - project
            context = ""
        if self.session is not None:
            self.session.project_context = context
            try:
                self.call_from_thread(self.session.push_snapshot)
            except Exception:                          # pragma: no cover - shutdown
                pass

    def on_unmount(self) -> None:
        if self.session is not None:
            self.session.close()

    def _welcome(self) -> None:
        self._add(Static("✳ Cerys is here. One agent, one session — this TUI and "
                         "the CLI drive the same core.", classes="notice"))
        hint = cerys._task_state_hint() if hasattr(cerys, "_task_state_hint") else ""
        if hint:
            self._add(Static(hint, classes="notice"))

    # -- transcript helpers --------------------------------------------
    def _add(self, widget) -> None:
        transcript = self.query_one("#transcript", VerticalScroll)
        transcript.mount(widget)
        self.call_after_refresh(transcript.scroll_end, animate=False)

    def _add_static(self, text: str, classes: str = "", markup: bool = True) -> None:
        self._add(Static(text, classes=classes, markup=markup))

    # -- session events (worker thread -> UI thread) -------------------
    def _on_session_event(self, event: dict) -> None:
        try:
            if threading.current_thread() is threading.main_thread():
                self._apply_event(event)
            else:
                self.call_from_thread(self._apply_event, event)
        except Exception:                              # pragma: no cover - shutdown
            pass

    def _apply_event(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "snapshot":
            self._apply_snapshot(event)
        elif kind == "user":
            self._add(Static(f"❯ You · {event.get('text', '')}", classes="user",
                             markup=False))
            self._assistant = None
        elif kind == "turn_start":
            import time as _time
            stats = self._snapshot.get("stats") or {}
            self._turn_started = _time.monotonic()
            self._turn_base_tokens = int(stats.get("total_tokens") or stats.get("tokens") or 0)
            self._turn_mode = str(self._mode or "chat")
            self._turn_model = str(self._snapshot.get("model") or "")
            self._assistant_text = []
            self._assistant = Static("", classes="assistant", markup=False)
            self._add(self._assistant)
        elif kind == "assistant_delta":
            if self._assistant is None:
                self._assistant = Static("", classes="assistant", markup=False)
                self._add(self._assistant)
                self._assistant_text = []
            self._assistant_text.append(str(event.get("text") or ""))
            self._assistant.update("".join(self._assistant_text))
            self.query_one("#transcript", VerticalScroll).scroll_end(animate=False)
        elif kind == "notice":
            self._add_static(str(event.get("markup") or ""), classes="notice")
        elif kind == "tool_call":
            self._add_tool(event)
        elif kind == "tool_result":
            self._finish_tool(event)
        elif kind == "diff":
            self._review_diff(event)
        elif kind == "error":
            self._add_static(str(event.get("message") or "Error"), classes="error",
                             markup=False)
        elif kind == "mode":
            self._mode = str(event.get("mode") or self._mode)
            self._render_status()
        elif kind == "done":
            import time as _time
            if self._turn_started:
                secs = max(0.1, _time.monotonic() - self._turn_started)
                stats = self._snapshot.get("stats") or {}
                end_tokens = int(stats.get("total_tokens") or stats.get("tokens") or 0)
                used = max(0, end_tokens - self._turn_base_tokens)
                bits = [self._turn_mode]
                if self._turn_model:
                    bits.append(self._turn_model)
                bits.append(f"{secs:.1f}s")
                if used:
                    bits.append(f"{used} tokens")
                    bits.append(f"{used / secs:.0f} tok/s")
                meta = Static("  ·  ".join(bits), classes="turn-meta", markup=False)
                self._add(meta)
                self._turn_started = 0.0
            self.query_one("#composer", Input).focus()
        elif kind == "clipboard":
            self.copy_to_clipboard(str(event.get("text") or ""))
        elif kind == "attachment":
            self._add_static(f"File: {event.get('name')}  {event.get('path')}", classes="notice", markup=False)
        elif kind == "picture":
            self._add_static(f"She looked at {event.get('name')}   /pictures opens it", classes="notice", markup=False)
        elif kind == "quit":
            self.exit()
        elif kind == "approval":
            pass                                   # handled by the blocking hook

    def _add_tool(self, event: dict) -> None:
        name = str(event.get("name") or "tool")
        args = event.get("args") or {}
        detail = args.get("command") or args.get("path") or args.get("query") or ""
        title = f"◉ {name}" + (f"  {detail}" if detail else "")
        body = Static("running…", classes="notice", markup=False)
        coll = Collapsible(body, title=title, collapsed=True)
        self._tool_bodies.append(body)
        self._add(coll)

    def _finish_tool(self, event: dict) -> None:
        text = str(event.get("text") or "(no output)")
        if len(text) > 4000:
            text = text[:4000] + "\n… (truncated)"
        body = None
        if self._tool_bodies:
            body = self._tool_bodies.pop(0)
        if body is not None:
            body.update(text)
        else:
            self._add_static(text, classes="notice", markup=False)

    def _review_diff(self, event: dict) -> None:
        path = str(event.get("path") or "")
        diff = str(event.get("text") or "")
        if not path or not diff:
            return
        turn = int(event.get("turn") or 0)
        label = f"diff · {path}" + (f" · turn {turn}" if turn else "")
        self._add_static(label, classes="notice", markup=False)
        self.push_screen(
            DiffScreen(path, diff, turn=turn, scope=session_mod.DIFF_SCOPE),
            lambda choice: self._after_diff(path, choice))

    def _after_diff(self, path: str, choice: str | None) -> None:
        if self.session is None:
            return
        if choice == "all":
            self.session.revert_all()
        elif choice == "revert":
            self.session.revert(path)

    def _apply_snapshot(self, snap: dict) -> None:
        self._snapshot = snap
        self._mode = str(snap.get("mode") or self._mode)
        self.query_one("#plan", Static).update(snap.get("plan") or "—")
        self.query_one("#scratch", Static).update(snap.get("scratchpad") or "—")
        self._render_status()

    def _render_status(self) -> None:
        snap = self._snapshot
        model = snap.get("model", "?")
        where = "local" if snap.get("local", True) else "cloud"
        voice = "voice on" if snap.get("voice") else "voice off"
        if snap.get("listening"):
            voice = "listening" if snap.get("listen_mode") == "wake" else "recording"
        busy = "  ·  working…" if snap.get("busy") else ""
        think = snap.get("think", "")
        edits = int(snap.get("edits") or 0)
        review = f"  ·  edits {edits}" if edits else ""
        workdir = snap.get("workdir", ".")
        context = snap.get("context") or {}
        ctx = ""
        if context.get("limit"):
            ctx = f"  ·  ctx {context.get('percent', 0):.0f}%"
        meta = f"✳ {model} ({where}) · thinking {think} · {workdir}"
        try:
            self.query_one("#repl-meta", Static).update(escape(meta))
        except Exception:                              # pragma: no cover - layout
            pass
        text = (f" {self._mode}  ·  {model} ({where})  ·  think {think}"
                f"  ·  {voice}{review}{ctx}  ·  {workdir}{busy}")
        self.query_one("#status", Static).update(escape(text))

    # -- input ----------------------------------------------------------
    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id != "composer":
            return
        text = event.value.strip()
        event.input.value = ""
        if not text or self.session is None:
            return
        if self.session.busy():
            self._add_static("Still working on the last request.", classes="notice")
            return
        self.run_worker(lambda: self._run(text), thread=True, exclusive=False,
                        exit_on_error=False)

    def _run(self, text: str) -> None:
        assert self.session is not None
        if text.startswith("/") and self.session.command(text):
            return
        self.session.send(text)

    # -- confirmations --------------------------------------------------
    def _confirm_from_worker(self, question: str) -> bool:
        done = threading.Event()
        answer: dict = {}

        def ask() -> None:
            self.push_screen(ConfirmScreen(question),
                             lambda value: (answer.__setitem__("v", bool(value)),
                                            done.set()))

        try:
            self.call_from_thread(ask)
        except Exception:                              # pragma: no cover - shutdown
            return False
        done.wait()
        return bool(answer.get("v", False))

    def _prompt_from_worker(self, question: str, *, secret: bool = False) -> str:
        """Ask one line from a worker thread without touching raw stdin."""
        done = threading.Event()
        answer: dict = {}

        def ask() -> None:
            self.push_screen(PromptScreen(question, secret=secret),
                             lambda value: (answer.__setitem__("v", value or ""),
                                            done.set()))

        try:
            self.call_from_thread(ask)
        except Exception:                              # pragma: no cover - shutdown
            return ""
        done.wait()
        return str(answer.get("v", ""))

    # -- bindings -------------------------------------------------------
    def action_cancel(self) -> None:
        if self.session is not None and self.session.busy():
            self.session.cancel()
            self._add_static("Stopping after this step…", classes="notice")

    def action_next_mode(self) -> None:
        if self.session is not None:
            self.session.next_mode()

    def action_help(self) -> None:
        if self.session is not None and not self.session.busy():
            self.run_worker(lambda: self._run("/help"), thread=True,
                            exit_on_error=False)

    def action_push_to_talk(self) -> None:
        if self.session is None:
            return
        self.run_worker(self._push_to_talk, thread=True, exit_on_error=False)

    def _push_to_talk(self) -> None:
        try:
            text = cerys._ptt_toggle()
        except Exception as exc:                       # pragma: no cover - device
            self._on_session_event({"type": "error",
                                    "message": f"Microphone unavailable: {exc}"})
            return
        if text:
            self._on_session_event({"type": "user", "text": text})
            assert self.session is not None
            self.session.send(text)

    def action_clear(self) -> None:
        self.query_one("#transcript", VerticalScroll).remove_children()

    def action_quit(self) -> None:
        self.exit()


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="cerys --tui")
    ap.add_argument("dir", nargs="?", help="project directory to work in")
    args = ap.parse_args(argv)
    if args.dir:
        cerys.set_workdir(args.dir)
    CerysTUI().run()
    return 0


if __name__ == "__main__":                         # pragma: no cover
    raise SystemExit(main())
