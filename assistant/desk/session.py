"""Cerys's frontend-independent session layer.

One agent, one session, several frontends. The CLI REPL, the Textual TUI and
``VoidBridge`` all drive this object; none of them owns a copy of the agent
loop, policy checks, memory or tools.

The session turns the rail's terminal callbacks into a small event stream:

    user, turn_start, assistant_delta, thinking, notice, tool_call,
    tool_result, diff, plan, scratchpad, approval, mode, model, voice,
    error, snapshot, done

Events are plain dicts so a Nim surface or a socket client can consume the same
stream later. The session never formats terminal output itself; it only emits.
"""

from __future__ import annotations

import difflib
import io
import os
import threading
from pathlib import Path

import cerys
import cerys_ui as ui
import config
import modes
import tools

MAX_EVENT_TEXT = 20_000
MAX_EDITS = 100

# /attach: the same limits as Cerys Desktop's Attach button (apps/cockpit/attachments.py).
ATTACH_MAX_FILES = 3
ATTACH_MAX_BYTES = 2 * 1024 * 1024

QUIT_COMMANDS = {"/quit", "/exit", "/q"}

_DIFF_TOOLS = {"write_file", "edit_file", "save_file", "apply_patch",
               "notebook_edit", "delete_file", "move_file"}
_SUBAGENT_TOOLS = {"spawn_subagent", "subagent", "delegate", "research",
                   "deep_research", "subagent_spawn", "subagent_wait",
                   "subagent_status", "subagent_send", "subagent_cancel",
                   "subagent_list"}

# The honest boundary of the review surface. The TUI shows this the first time
# a diff appears, and the diff modal repeats it.
DIFF_SCOPE = (
    "Diff review covers direct file changes made by Cerys's file tools "
    "(write_file, edit_file, apply_patch, notebook_edit, delete_file, move_file, save_file) "
    "in this session. Shell/Python commands, "
    "editor buffers, plugins and other external writes are not captured."
)


class ConsoleCapture:
    """Stand-in for ``cerys.console`` that emits notices instead of writing.

    Rich markup is rendered to plain text. Used only by frontends that own the
    screen (the TUI); the CLI keeps the real console.
    """

    def __init__(self, emit):
        self._emit = emit

    def print(self, *objects, **kwargs):
        from rich.console import Console

        buf = io.StringIO()
        console = Console(file=buf, width=100, force_terminal=False,
                          no_color=True, highlight=False,
                          soft_wrap=bool(kwargs.get("soft_wrap")))
        try:
            console.print(*objects, end=str(kwargs.get("end", "\n")))
        except Exception:                              # pragma: no cover - render
            console = Console(file=buf, width=100, force_terminal=False,
                              no_color=True, highlight=False)
            console.print(" ".join(str(o) for o in objects))
        text = buf.getvalue().rstrip("\n")
        if text.strip():
            self._emit({"type": "notice", "markup": text})


class CerysSession:
    """The one agent session. Frontends subscribe, send and read snapshots."""

    def __init__(self, *, capture_console: bool = False, project_context: str = ""):
        self.project_context = project_context
        self._listeners: list = []
        self._lock = threading.RLock()
        self._emit_lock = threading.Lock()
        self._closed = False
        self._busy = threading.Event()
        self._capture = None
        self._orig_console = cerys.console
        self._orig_ask = cerys.ASK
        self._orig_rail_prompt = getattr(cerys.RAIL, "prompt", None)
        self.question_callback = None
        self._last_call: dict | None = None
        self._before_files: list[tuple[str, bytes, bool]] = []
        # Session-wide edit journal: (path, before, after, diff, turn, tool).
        # Kept beyond one turn so the human can review and undo earlier edits
        # until the session closes or the journal cap is reached.
        self._edits: list[dict] = []
        self._attached: list[Path] = []      # /attach: goes with the next message, then forgotten
        self._pictures: list[dict] = []      # pasted pictures, for the next message
        self._ran: list[str] = []            # what they ran themselves with !command since their last message
        self._turn = 0
        self._diff_notice_turn = -1
        self.prompt_callback = None

        cerys.confined.warm()
        cerys.llm.follow_api = True         # the owner is talking here (llm.py); a headless run has no CerysSession
        cerys.on_fresh_start = lambda: self.emit({"type": "fresh_start"})
        # One rail feeds every frontend. Keep any previous hooks intact.
        cerys.RAIL.on_event = self._on_rail_event
        cerys.ASK = self._ask
        cerys.RAIL.prompt = self._ask_question
        if capture_console:
            self._capture = ConsoleCapture(self.emit)
            cerys.console = self._capture

    # -- subscription ---------------------------------------------------
    def subscribe(self, listener) -> None:
        with self._lock:
            self._listeners.append(listener)

    def unsubscribe(self, listener) -> None:
        with self._lock:
            if listener in self._listeners:
                self._listeners.remove(listener)

    def emit(self, event: dict) -> None:
        if not isinstance(event, dict) or "type" not in event:
            return
        if "text" in event and isinstance(event["text"], str):
            event["text"] = event["text"][:MAX_EVENT_TEXT]
        with self._emit_lock:
            listeners = list(self._listeners)
        for listener in listeners:
            try:
                listener(event)
            except Exception:                          # pragma: no cover - UI
                pass

    # -- rail -> events -------------------------------------------------
    def _on_rail_event(self, event: dict) -> None:
        kind = event.get("type")
        if kind == "tool_call":
            self._last_call = {"name": event.get("name"),
                               "args": event.get("args") or {}}
            self._before_files = self._snapshot_files(self._last_call)
            if self._last_call["name"] in _SUBAGENT_TOOLS:
                a = self._last_call["args"]
                self.emit({"type": "subagent", "state": "start",
                           "name": self._last_call["name"],
                           "id": str(a.get("subagent_id") or ""),
                           "detail": str(a.get("task") or a.get("query")
                                         or a.get("message") or a.get("subagent_id")
                                         or "")[:200]})
        elif kind == "tool_result":
            self._maybe_diff(event)
            if self._last_call and self._last_call["name"] in _SUBAGENT_TOOLS:
                self.emit({"type": "subagent", "state": "done",
                           "name": self._last_call["name"],
                           "id": str((self._last_call["args"] or {}).get("subagent_id") or ""),
                           "detail": ""})
            if self._last_call and self._last_call["name"] == "update_plan":
                self.emit({"type": "plan", "text": self.plan_text()})
            self._last_call = None
            self.emit(event)
            self.push_snapshot()
            return
        self.emit(event)

    # -- diff review ----------------------------------------------------
    @staticmethod
    def _text(raw: bytes) -> str:
        """For showing a diff only. What /revert writes back is the bytes themselves: Windows line ends, other encodings and pictures too."""
        return raw.decode("utf-8", errors="replace").replace("\r\n", "\n")

    def _snapshot_files(self, call: dict | None) -> list[tuple[str, bytes, bool]]:
        """Remember the on-disk state before a mutating file tool runs.

        Only tools that name their target can be reviewed; shell/Python and
        editor-buffer writes are deliberately outside this boundary and the UI
        says so. apply_patch names its targets inside the patch text; paths/
        file/path remain accepted for explicit multi-file calls.
        """
        if not call or call["name"] not in _DIFF_TOOLS:
            return []
        args = call.get("args") or {}
        raw: list = []
        for key in ("path", "file", "paths", "destination"):
            value = args.get(key)
            if isinstance(value, str) and value:
                raw.append(value)
            elif isinstance(value, (list, tuple)):
                raw.extend(v for v in value if isinstance(v, str) and v)
        if call["name"] == "apply_patch":
            patch = args.get("patch")
            if isinstance(patch, str) and patch:
                try:
                    raw.extend(tools.apply_patch_paths(patch))
                except Exception:
                    pass
        snapshots: list[tuple[str, bytes, bool]] = []
        seen: set[str] = set()
        for value in raw:
            path = str(Path(value))
            if path in seen:
                continue
            seen.add(path)
            try:
                before = Path(path).read_bytes()
                existed = True
            except OSError:
                before = b""
                existed = False
            snapshots.append((path, before, existed))
        return snapshots

    def _maybe_diff(self, event: dict) -> None:
        if not self._before_files or not self._last_call:
            return
        tool = str(self._last_call.get("name") or "tool")
        for path, before, existed in self._before_files:
            try:
                after = Path(path).read_bytes()
            except OSError:
                after = b""
            if before == after:
                continue
            if b"\0" in before[:8000] or b"\0" in after[:8000]:
                diff = f"--- {path}\n+++ {path}\n(not text: {len(before)} bytes before, {len(after)} now)\n"
            else:
                diff = "".join(difflib.unified_diff(
                    self._text(before).splitlines(keepends=True), self._text(after).splitlines(keepends=True),
                    fromfile=path, tofile=path, n=3))
            if not diff:
                diff = f"--- {path}\n+++ {path}\n(only line ends or the encoding changed)\n"
            self._edits.append({
                "path": path, "before": before, "after": after, "existed": existed,
                "diff": diff[:MAX_EVENT_TEXT], "turn": self._turn, "tool": tool,
            })
            if len(self._edits) > MAX_EDITS:
                del self._edits[:len(self._edits) - MAX_EDITS]
            if self._diff_notice_turn != self._turn:
                self._diff_notice_turn = self._turn
                self.emit({"type": "notice",
                           "markup": f"[dim]{DIFF_SCOPE}[/dim]"})
            self.emit({"type": "diff", "path": path,
                       "text": diff[:MAX_EVENT_TEXT], "turn": self._turn,
                       "tool": tool, "revertible": True})
        self._before_files = []

    def pending_edits(self) -> list[dict]:
        """The review journal, without the file bodies."""
        return [{"path": e["path"], "turn": e["turn"], "tool": e["tool"],
                 "diff": e["diff"]} for e in self._edits]

    def revert(self, path: str) -> bool:
        """Undo the last journaled edit to ``path``."""
        target = Path(path)
        for index in range(len(self._edits) - 1, -1, -1):
            entry = self._edits[index]
            if Path(entry["path"]) != target:
                continue
            try:
                if entry.get("existed", True):
                    target.write_bytes(entry["before"])
                else:
                    target.unlink(missing_ok=True)
            except OSError as exc:
                self.emit({"type": "error",
                           "message": f"Could not revert {path}: {exc}"})
                return False
            del self._edits[index]
            self.emit({"type": "notice",
                       "markup": f"[yellow]Reverted {path} "
                                 f"(turn {entry['turn']}).[/yellow]"})
            self.push_snapshot()
            return True
        return False

    def revert_all(self) -> int:
        """Undo every journaled edit, newest first. Returns how many landed."""
        reverted = 0
        for entry in reversed(self._edits):
            try:
                target = Path(entry["path"])
                if entry.get("existed", True):
                    target.write_bytes(entry["before"])
                else:
                    target.unlink(missing_ok=True)
            except OSError as exc:
                self.emit({"type": "error",
                           "message": f"Could not revert {entry['path']}: {exc}"})
                continue
            reverted += 1
        self._edits.clear()
        if reverted:
            self.emit({"type": "notice",
                       "markup": f"[yellow]Reverted {reverted} edit(s).[/yellow]"})
            self.push_snapshot()
        return reverted

    def _ask(self, prompt: str, *, secret: bool = False) -> str:
        if self.prompt_callback is None:
            return cerys._default_ask(prompt, secret=secret)
        return str(self.prompt_callback(prompt, secret=secret))

    def _ask_question(self, payload: dict):
        """Structured ask_user hook for frontends (e.g. Cerys Desktop SessionHost.prompt)."""
        if self.question_callback is None:
            return cerys._cli_ask_question(payload)
        try:
            return self.question_callback(dict(payload or {}))
        except TimeoutError:
            return None
        except (EOFError, KeyboardInterrupt):
            return ""

    # -- attachments ----------------------------------------------------
    def allow_read_root(self, path: str) -> str:
        """Allow reads under one attached path; never writes or execution."""
        add = getattr(cerys, "add_read_root", None)
        if add is not None:
            return str(add(path))
        # Older builds: mutate the safety layer directly so a staged file is
        # still readable without a spurious confirmation.
        root = Path(path).expanduser().resolve()
        if root.is_file():
            root = root.parent
        safety = getattr(cerys, "_safety", None)
        if safety is not None and hasattr(safety, "read_roots"):
            if root not in safety.read_roots:
                safety.read_roots.append(root)
        return str(root)

    def clear_read_roots(self) -> None:
        self._attached.clear()
        clear = getattr(cerys, "clear_read_roots", None)
        if clear is not None:
            clear()
            return
        safety = getattr(cerys, "_safety", None)
        if safety is not None and hasattr(safety, "read_roots"):
            safety.read_roots.clear()

    # -- turn execution -------------------------------------------------
    def send(self, text: str, project_context: str | None = None) -> str:
        """Run one user turn. Blocking; frontends run it off the UI thread."""
        text = (text or "").strip()
        if not text:
            return ""
        ctx = self.project_context if project_context is None else project_context
        self._busy.set()
        self._turn += 1
        self._before_files = []
        if text.startswith("!") and text[1:].strip():
            return self._run_own(text[1:].strip())
        said, text = self._with_attachments(text)
        self.emit({"type": "user", "text": said})
        try:
            reply = cerys.run_turn(text, ctx)
        except SystemExit:                             # a command asked to quit
            reply = ""
        except Exception as exc:                       # keep the frontend alive
            self.emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
            reply = ""
        finally:
            self._busy.clear()
            self._before_files = []
            self._last_call = None
            self.push_snapshot()
        self.emit({"type": "done", "text": reply})
        return reply

    def command(self, line: str, project_context: str | None = None) -> bool:
        """Run a slash command. Returns False when it was not a command."""
        line = (line or "").strip()
        if not line.startswith("/"):
            return False
        if line.split(maxsplit=1)[0].lower() in QUIT_COMMANDS:
            self.emit({"type": "notice", "markup": ui.farewell()})
            self.emit({"type": "quit"})
            return True
        ctx = self.project_context if project_context is None else project_context
        before = self.snapshot()
        # A command can start a turn (`/plan <task>`, `/listen`, `/auto <task>`),
        # so hold the same busy flag a normal turn does: the UI stays honest and
        # Ctrl+C can still cancel the interesting part.
        self._busy.set()
        try:
            handled = self._session_command(line) or bool(cerys.handle_command(line, ctx))
        except SystemExit:
            handled = True
        except Exception as exc:
            self.emit({"type": "error", "message": f"{type(exc).__name__}: {exc}"})
            handled = True
        finally:
            self._busy.clear()
        if handled:
            after = self.snapshot()
            if after.get("mode") != before.get("mode"):
                self.emit({"type": "mode", "mode": after.get("mode")})
            if after.get("model") != before.get("model"):
                self.emit({"type": "model", "model": after.get("model"),
                           "local": after.get("local")})
            if after.get("voice") != before.get("voice"):
                self.emit({"type": "voice", "voice": bool(after.get("voice"))})
            self.emit(after)
            self.emit({"type": "done", "text": ""})
        return handled

    # -- commands about this session, the same in the line REPL and Cerys Desktop's Repl tab --
    def _session_command(self, line: str) -> bool:
        parts = line.split(maxsplit=1)
        name, arg = parts[0].lower(), (parts[1].strip() if len(parts) > 1 else "")
        handler = {"/edits": self._cmd_edits, "/diff": self._cmd_diff, "/revert": self._cmd_revert,
                   "/scratchpad": self._cmd_scratchpad, "/usage": self._cmd_usage,
                   "/attach": self._cmd_attach, "/agents": self._cmd_agents, "/tasks": self._cmd_tasks, "/telegram": self._cmd_telegram,
                   "/copy": self._cmd_copy, "/files": self._cmd_files, "/pictures": self._cmd_pictures}.get(name)
        if handler is None:
            return False
        handler(arg)
        return True

    @staticmethod
    def _say(text: str, style: str = "") -> None:
        from rich.text import Text
        cerys.console.print(Text(text, style=style))

    def _edited_files(self) -> list[str]:
        """Files in the edit journal, in the order she first changed them."""
        return list(dict.fromkeys(e["path"] for e in self._edits))

    def _pick_file(self, arg: str) -> str | None:
        files = self._edited_files()
        if arg.isdigit() and 1 <= int(arg) <= len(files):
            return files[int(arg) - 1]
        for path in files:
            if arg and Path(path).expanduser().absolute() == Path(arg).expanduser().absolute():
                return path
        self._say(f"No edited file '{arg}'. /edits lists them." if files
                  else "She has not edited any files in this session.", "yellow")
        return None

    def _cmd_edits(self, _arg: str) -> None:
        files = self._edited_files()
        if not files:
            self._say("She has not edited any files in this session.", "dim")
            return
        for number, path in enumerate(files, 1):
            count = sum(e["path"] == path for e in self._edits)
            self._say(f"  {number}  {path}  ({count} edit{'s' if count != 1 else ''})")
        self._say("/diff <n> shows the changes. /revert <n> undoes a file's last edit, /revert all undoes everything. "
                  "Changes made by shell commands are not listed.", "dim")

    def _cmd_diff(self, arg: str) -> None:
        from rich.syntax import Syntax

        files = self._edited_files()
        path = self._pick_file(arg or ("1" if len(files) == 1 else ""))
        if path is None:
            return
        for entry in self._edits:
            if entry["path"] == path:
                self._say(f"{path} (turn {entry['turn']}, {entry['tool']})", "bold")
                cerys.console.print(Syntax(entry["diff"], "diff", background_color="default", word_wrap=True))

    def _changed_since(self, path: str) -> bool:
        """Whether the file is no longer as her last edit left it, so undoing would lose somebody's work."""
        last = next(e for e in reversed(self._edits) if e["path"] == path)
        try:
            return Path(path).read_bytes() != last["after"]
        except OSError:
            return bool(last["after"])

    def _cmd_revert(self, arg: str) -> None:
        if arg.lower() == "all":
            files = self._edited_files()
            if not files:
                self._say("Nothing to revert.", "dim")
                return
            changed = [p for p in files if self._changed_since(p)]
            question = f"Undo all her edits to {len(files)} file(s)?"
            if changed:
                question += " Changed since, and those changes would be lost: " + ", ".join(changed)
            if not cerys._confirm(question):
                self._say("Nothing was reverted.", "dim")
                return
            count = self.revert_all()
            self.emit({"type": "reverted", "path": None})
            if self._capture is None:                  # a captured console already got the notice
                self._say(f"Reverted {count} edit(s).", "yellow")
            return
        if not arg:
            self._say("Usage: /revert <n|path|all>   (/edits lists the files)", "yellow")
            return
        path = self._pick_file(arg)
        if path is None:
            return
        if self._changed_since(path) and not cerys._confirm(
                f"{path} was changed after her edit. Undo her edit and lose those changes?"):
            self._say("Nothing was reverted.", "dim")
            return
        done = self.revert(path)
        if done:
            self.emit({"type": "reverted", "path": path})
        if self._capture is None:
            self._say(f"Reverted {path}." if done else f"Could not revert {path}.", "yellow" if done else "red")

    def _cmd_scratchpad(self, _arg: str) -> None:
        self._say(self.scratchpad_text() or "The scratchpad is empty.")

    def _cmd_usage(self, _arg: str) -> None:
        snap = self.snapshot()
        stats, context = snap["stats"], snap["context"]
        self._say(f"Session: {stats['total_tokens']:,} tokens ({stats['prompt_tokens']:,} read, "
                  f"{stats['completion_tokens']:,} written), {stats['tool_calls']} tool calls")
        self._say(f"Context: {context['used']:,} of {context['limit']:,} tokens ({context['percent']:.0f}%), "
                  f"compacts at about {context['budget']:,}")
        if not snap["local"]:
            self._say("This model is not on this computer: what you say to her leaves it.", "yellow")

    def _cmd_attach(self, arg: str) -> None:
        if arg.lower() == "clear":
            self._attached.clear()
            self._say("Attachments cleared.", "dim")
            return
        if arg:
            import shlex
            try:
                wanted = shlex.split(arg)
                if len(self._attached) + len(wanted) > ATTACH_MAX_FILES:
                    raise ValueError(f"at most {ATTACH_MAX_FILES} files per message")
                found = []
                for raw in wanted:
                    p = Path(cerys.WORK_DIR, Path(raw).expanduser()).resolve()
                    if p.is_file() and p.stat().st_size > ATTACH_MAX_BYTES:
                        raise ValueError(f"{p.name} is larger than 2 MiB")
                    found.append(p)
                self._attached += [p for p in map(cerys._safety.allow_read_file, found) if p not in self._attached]
            except (OSError, ValueError) as exc:
                self._say(f"Can't attach: {exc}", "yellow")
                return
        if not self._attached:
            self._say("Usage: /attach <file> [file…]   (/attach clear takes them back)", "yellow")
            return
        self._say("Goes with your next message: " + ", ".join(p.name for p in self._attached))
        if not self.snapshot()["local"]:
            self._say("This model is not on this computer: what she reads of a file leaves it.", "yellow")

    def _cmd_copy(self, arg: str) -> None:
        """The last code block of her last answer, or all of the answer."""
        import attach
        answer = next((str(m.get("content") or "") for m in reversed(cerys.conversation) if m.get("role") == "assistant" and str(m.get("content") or "").strip()), "")
        if not answer:
            self._say("She hasn't said anything to copy yet.", "dim")
            return
        found, what = attach.words.blocks(answer), "the answer"
        text = answer.strip()
        if arg.isdigit():
            if not 1 <= int(arg) <= len(found):
                self._say(f"Her last answer has {len(found) or 'no'} code block{'s' if len(found) != 1 else ''}.", "yellow")
                return
            text, what = found[int(arg) - 1], f"code block {arg}"
        elif not arg and found:
            text, what = found[-1], "the code" if len(found) == 1 else f"code block {len(found)} of {len(found)}"
        elif arg and arg.lower() != "all":
            self._say("Usage: /copy   (the last code block) · /copy <n> · /copy all", "yellow")
            return
        if self._capture is not None:                  # Cerys Desktop's window (or the TUI) has the clipboard
            self.emit({"type": "clipboard", "text": text})
        elif not ui.to_clipboard(text):
            self._say("This terminal can't reach the clipboard.", "yellow")
            return
        self._say(f"Copied {what} ({len(text.splitlines())} line{'s' if len(text.splitlines()) != 1 else ''}).", "dim")

    def _cmd_pictures(self, arg: str) -> None:
        """What she looked at in this session (pictures.py)."""
        import pictures
        for text, style in pictures.command(arg, cerys._cfg):
            self._say(text, style)

    # Cerys Desktop's cards for them: only ever by id, never by a path from the window.
    def picture(self, ident: str) -> str:
        import pictures
        try:
            return pictures.data_url(ident)
        except pictures.Gone as exc:
            raise ValueError(str(exc)) from None

    def save_picture(self, ident: str) -> str:
        import pictures
        try:
            return str(pictures.save(ident))
        except pictures.Gone as exc:
            raise ValueError(str(exc)) from None

    def open_picture(self, ident: str) -> str:
        import pictures
        try:
            pictures.show_full(ident)
        except pictures.Gone as exc:
            raise ValueError(str(exc)) from None
        return ""

    def _cmd_files(self, arg: str) -> None:
        """Files she made in this session for them to take along."""
        import attach
        words = arg.split(maxsplit=2)
        if words[:1] == ["save"] and len(words) > 1 and words[1].isdigit():
            if not 1 <= int(words[1]) <= len(attach.MADE):
                self._say("No such file. /files lists them.", "yellow")
                return
            try:
                self._say(f"Saved as {attach.save(attach.MADE[int(words[1]) - 1]['id'], words[2] if len(words) > 2 else '')}")
            except (attach.Refused, OSError) as exc:
                self._say(f"Can't save it: {exc}", "yellow")
            return
        if arg:
            self._say("/files lists what she made for you.  /files save <n> [folder] puts a copy in your downloads.", "dim")
            return
        if not attach.MADE:
            self._say("She has made no files to take along in this session. Ask for one: \"make me a csv I can take with me\".", "dim")
        for number, f in enumerate(attach.MADE, 1):
            self._say(f"  {number}  {f['name']}  ({f['kind']}, {attach.store_rules.size_words(f['size'])})  {f['path']}")

    # Cerys Desktop's card for such a file: only by its id, never by a path from the window.
    def save_attachment(self, ident: str) -> str:
        import attach
        try:
            return str(attach.save(ident))
        except attach.Refused as exc:
            raise ValueError(str(exc)) from None

    def open_attachment_folder(self, ident: str) -> None:
        import attach
        try:
            attach.open_folder(ident)
        except attach.Refused as exc:
            raise ValueError(str(exc)) from None

    def _cmd_agents(self, arg: str) -> None:
        """Agent View (../server/agents.py), as on the phone and in Cerys Desktop."""
        import time
        from brain_link import BrainClient, BrainError
        words = arg.lower().split()
        change = {("on",): {"on": True}, ("off",): {"on": False}, ("details", "on"): {"details": True}, ("details", "off"): {"details": False}}.get(tuple(words))
        try:
            brain = BrainClient(client="desk")
            if words[:1] in (["hide"], ["show"]) and len(arg.split(maxsplit=1)) == 2:
                name = arg.split(maxsplit=1)[1].strip()
                hidden = brain.request("GET", "/api/agents")["settings"]["hidden"]
                change = {"hidden": [h for h in hidden if h.lower() != name.lower()] + ([name] if words[0] == "hide" else [])}
            if words and change is None:
                self._say("/agents: who is at work.  /agents on|off · /agents details on|off (names of files) · /agents hide|show <project>", "dim")
                return
            if change is not None:
                s = brain.request("PUT", "/api/agents/settings", change)["settings"]
                self._say(f"Agent View is {'on' if s['on'] else 'off'}, names of files are {'shown' if s['details'] else 'not shown'}"
                          + (f", hidden: {', '.join(s['hidden'])}" if s["hidden"] else "") + ".", "dim")
                return
            data = brain.request("GET", "/api/agents")
        except (BrainError, KeyError) as exc:
            self._say(f"Agent View can't be read: {exc}", "yellow")
            return
        if not data["settings"]["on"]:
            self._say("Agent View is off. /agents on switches it on.", "dim")
            return
        order = {"waiting": 0, "working": 1, "quiet": 2, "idle": 3, "ended": 4}
        rows = sorted(data["agents"], key=lambda a: (order.get(a["state"], 5), -a["seen"]))
        if not rows:
            self._say("No agent is at work.", "dim")
        for a in rows:
            minutes = max(0, int((data["now"] - a["since"]) / 60))
            what = a["doing"] or {"idle": "resting", "ended": "finished", "quiet": "running, says nothing"}.get(a["state"], a["state"])
            self._say(f"  {a['name']} on {a['device']}" + (f", {a['project']}" if a["project"] else "") + f": {what}"
                      + (f" {a['detail']}" if a["detail"] else "") + (f", {a['progress']}%" if a["progress"] is not None else "")
                      + (f" ({minutes} min)" if minutes else ""), {"waiting": "bold yellow", "working": "green"}.get(a["state"], "dim"))

    def _cmd_tasks(self, arg: str) -> None:
        """What runs by itself (../server/scheduled.py), as in Cerys Desktop's Planner and on the phone."""
        import scheduled_tools
        from brain_link import BrainError
        try:
            for text, style in scheduled_tools.command(arg):
                self._say(text, style)
        except (BrainError, KeyError) as exc:
            self._say(f"The scheduled tasks: {exc}", "yellow")

    def _cmd_telegram(self, arg: str) -> None:
        """Her Telegram (../server/telegram.py), as in Cerys Desktop's Settings and on the phone."""
        import telegram_link
        from brain_link import BrainError
        try:
            for text, style in telegram_link.command(arg):
                self._say(text, style)
        except (BrainError, KeyError) as exc:
            self._say(f"Telegram: {exc}", "yellow")

    def _with_attachments(self, text: str) -> tuple[str, str]:
        """Their message with what goes along: /attach, @paths, pasted pictures, and what they ran with !command. First as the chat shows it (without
        what is in the files), then as she gets it."""
        import mentions
        attached = [f"Attached file: {p.name}\nPath: {p}\n(read it with read_file)" for p in self._attached]
        self._attached.clear()
        named, pictures, notes = mentions.expand(text) if "@" in text and not text.startswith("/") else ("", [], [])
        for note in notes:
            self._say(note, "yellow")
        pasted = [p for p in self._pictures if f"[{p['name']}]" in text]
        self._pictures.clear()
        cerys.NEXT_PICTURES[:] = pasted + pictures
        blocks = [*attached, *self._ran, *([named] if named else []), text]
        self._ran.clear()
        return "\n\n".join([*attached, text]), "\n\n".join(blocks)

    # -- what they type besides words (mentions.py) ------------------------
    def complete(self, before: str) -> list[dict]:
        """The menu for the text before their cursor, for any frontend."""
        import mentions
        return mentions.complete(str(before or "")[-400:])

    def paste_picture(self, raw: bytes) -> str:
        """Keeps a picture for their next message. Returns what stands for it in the line; taking that out leaves the picture out."""
        import media
        try:
            meta = media.store_image(raw)
        except media.MediaError as exc:
            self._say(f"That picture can't be used: {exc}", "yellow")
            return ""
        name = f"picture {len(self._pictures) + 1}"
        self._pictures.append({"path": meta["path"], "mime": "image/jpeg", "name": name})
        return f"[{name}] "

    def paste_clipboard(self) -> str:
        """The same with the picture that is in the clipboard now, for a window that didn't get it with the paste."""
        import repl_input
        kind, raw = repl_input.clipboard()
        return self.paste_picture(raw) if kind == "picture" and raw else ""

    def _run_own(self, command: str) -> str:
        """!command: they run it themselves, in the project. She sees it with their next message."""
        import tools
        self.emit({"type": "tool_call", "name": "!", "args": {"command": command}, "category": "commands"})
        try:
            out = cerys.redact(str(tools.run_own(command)))
        except Exception as exc:                       # noqa: BLE001 - keep the frontend alive
            out = f"Error: {type(exc).__name__}: {exc}"
        finally:
            self._busy.clear()
        self.emit({"type": "tool_result", "text": out, "failed": ui.looks_failed(out)})
        if self._capture is None:
            self._say(ui.printable(out).rstrip() or "(no output)")
        self._ran = [*self._ran, f"[They ran this themselves: {command}]\n{out[:8000]}"][-5:]
        self.push_snapshot()
        self.emit({"type": "done", "text": ""})
        return ""

    # -- state ----------------------------------------------------------
    def btw(self, question: str, *, context: str | None = None) -> str:
        """Answer a read-only /btw side question (never touches the main transcript)."""
        text = (question or "").strip()
        if not text:
            return ""
        return cerys.btw_chat(text, context=context)

    def clear_btw(self) -> None:
        """Clear the /btw side history without touching the main conversation."""
        cerys.btw_history.clear()
        stop = getattr(cerys, "BTW_CANCEL", None)
        if stop is not None:
            stop.set()

    def cancel_btw(self) -> None:
        """Stop only the /btw side channel; the main turn keeps running."""
        stop = getattr(cerys, "BTW_CANCEL", None)
        if stop is not None:
            stop.set()

    def cancel(self) -> None:
        """Ask the running main turn to stop at its next checkpoint."""
        cerys.CANCEL.set()

    def busy(self) -> bool:
        return self._busy.is_set()

    def mode(self) -> str:
        return cerys.MODE

    def set_mode(self, mode: str) -> bool:
        changed = cerys._set_mode(mode)
        if changed:
            self.push_snapshot()
            self.emit({"type": "mode", "mode": cerys.MODE})
        return changed

    def set_think(self, level: str) -> None:
        cerys.set_think(level)
        self.push_snapshot()

    def next_mode(self) -> str:
        cerys._set_mode(cerys.following_mode(), quiet=True)
        self.push_snapshot()
        self.emit({"type": "mode", "mode": cerys.MODE})
        return cerys.MODE

    def project_context_text(self) -> str:
        return self.project_context

    def plan_text(self) -> str:
        try:
            return tools.render_plan() or ""
        except Exception:                              # pragma: no cover - tools
            return ""

    def scratchpad_text(self, limit: int = 20) -> str:
        notes = list(getattr(cerys, "TASK_NOTES", []) or [])[-limit:]
        return "\n".join(f"- {n}" for n in notes)

    def reading(self) -> dict | None:
        """While a model on this computer reads before its first word: {"share", "left_s", "text"}, by estimate. Else None."""
        return cerys.llm.reading_now()

    def snapshot(self) -> dict:
        provider, model_id = cerys._refresh_model()      # one brain, one model: follows a switch made elsewhere
        voice = getattr(cerys, "VOICE", None)
        ears = getattr(cerys, "EARS", None)
        stats = getattr(cerys, "STATS", {}) or {}
        prompt_tokens = int(stats.get("prompt_tokens", 0) or 0)
        completion_tokens = int(stats.get("eval_tokens", 0) or 0)
        try:
            context_used = int(cerys._live_tokens())
        except Exception:
            context_used = int(stats.get("context_tokens", 0) or 0)
        try:
            context_limit = int(config.num_ctx(getattr(cerys, "_cfg", {})) or 20480)
        except Exception:
            context_limit = 20480
        try:
            context_budget = int(cerys._context_budget())
        except Exception:
            context_budget = int(context_limit * 0.55)
        return {
            "type": "snapshot",
            "mode": cerys.MODE,
            "model": model_id,
            "provider": provider,
            "model_title": cerys.llm.model_title((provider, model_id)),
            "local": cerys.llm.is_local((provider, model_id)),     # whether what is said to her stays on this computer
            "think": cerys.THINK,
            "light": cerys.LIGHT,
            "voice": bool(getattr(voice, "enabled", False)),
            "voice_speaking": bool(getattr(voice, "speaking", False)),
            "listening": bool(getattr(ears, "listening", False)),
            "listen_mode": getattr(ears, "mode", None),
            "busy": self._busy.is_set(),
            "workdir": getattr(cerys, "WORK_DIR", os.getcwd()),
            "focus": getattr(cerys, "SESSION_FOCUS", ""),
            "plan": self.plan_text(),
            "scratchpad": self.scratchpad_text(),
            "edits": len(self._edits),
            "diff_scope": DIFF_SCOPE,
            "context": {
                "used": context_used,
                "limit": context_limit,
                "budget": context_budget,
                "percent": round(context_used / context_limit * 100, 1) if context_limit else 0.0,
                "compactions": int(stats.get("compactions", 0) or 0),
            },
            "stats": {
                "tool_calls": len(stats.get("tool_calls", [])),
                "tokens": completion_tokens,
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        }

    def push_snapshot(self) -> None:
        self.emit(self.snapshot())

    def close(self) -> None:
        """Restore process globals and stop auxiliary processes. Safe to call more than once."""
        if self._closed:
            return
        self._closed = True
        try:
            tools.close_auxiliary()
        except Exception:
            pass
        if cerys.console is self._capture:
            cerys.console = self._orig_console
        cerys.ASK = self._orig_ask
        cerys.RAIL.on_event = None
        cerys.RAIL.confirm = None
        cerys.RAIL.prompt = self._orig_rail_prompt
