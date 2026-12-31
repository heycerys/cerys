"""Cerys Desktop gateway.

A loopback-only HTTP + Server-Sent-Events facade over ``CerysSession`` and the
local entry gate. The packaged desktop app will speak the same command/event
schema over stdio or a Unix socket; this module is the dev/browser transport and
the reference implementation of the allowlist.

Security posture:

- binds ``127.0.0.1`` only;
- authenticates with the existing ``EntryGate`` session token (an HttpOnly,
  SameSite=Strict cookie for the browser, a bearer header for non-browser
  clients);
- checks ``Host`` and ``Origin`` to defeat DNS rebinding and CSRF;
- exposes a small typed command set, never a generic kernel RPC proxy;
- no telemetry, no remote assets, no password logging.

Run the scaffold without Cerys's venv:

    python3 apps/cockpit/gateway.py --demo

Run it with the real session (from Cerys's venv):

    apps/cerys/venv/bin/python apps/cockpit/gateway.py --session cerys

The first launch still requires a local login created by ``cerys-desktop auth enrol``.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import hmac
import json
import math
import os
import queue
import re
import secrets
import sys
import threading
import time
import webbrowser
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
import mimetypes

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from shared.auth.entry_gate import AuthError, EntryGate  # noqa: E402
from shared import daemon as kernel_daemon  # noqa: E402
from shared import egress as egress_ledger  # noqa: E402
from shared import state_crypto  # noqa: E402
from shared import planner_remind  # noqa: E402
from shared.planner import PlannerLocked, PlannerStore  # noqa: E402
from shared.surfaces import surfaces as module_surfaces  # noqa: E402
# By this one name in both modes: an add-on's class has to be a subclass of the same CockpitAddon.
from apps.cockpit.addon_api import CockpitAddon, classes as addon_classes  # noqa: E402
try:  # script mode (`python3 apps/cockpit/gateway.py`)
    from attachments import AttachmentError, AttachmentStore  # type: ignore  # noqa: E402
    from brain_control import BrainController  # type: ignore  # noqa: E402
    from model_control import ModelController  # type: ignore  # noqa: E402
    from thinktank_control import ThinkTankController  # type: ignore  # noqa: E402
    from editor_data import EditorConflict, EditorData  # type: ignore  # noqa: E402
    from pty_host import PtyHost, shell_surface  # type: ignore  # noqa: E402
    from settings_control import SettingsController, dispatch_settings  # type: ignore  # noqa: E402
    from running import RunningFile  # type: ignore  # noqa: E402
    from slots_control import ModelSlots, dispatch_slots  # type: ignore  # noqa: E402
    from care_control import ModelCare, dispatch_care  # type: ignore  # noqa: E402
    from agents_control import AgentView, dispatch_agents  # type: ignore  # noqa: E402
    from tasks_control import TaskList, dispatch_tasks  # type: ignore  # noqa: E402
    from telegram_control import TelegramControl, dispatch_telegram  # type: ignore  # noqa: E402
    from mcp_control import McpControl, dispatch_mcp  # type: ignore  # noqa: E402
    from freedom_control import FreedomControl, dispatch_freedom  # type: ignore  # noqa: E402
    from skills_control import SkillsControl, dispatch_skills  # type: ignore  # noqa: E402
except ImportError:  # package mode (`apps.cockpit.gateway`)
    from .attachments import AttachmentError, AttachmentStore  # noqa: E402
    from .brain_control import BrainController  # noqa: E402
    from .model_control import ModelController  # noqa: E402
    from .thinktank_control import ThinkTankController  # noqa: E402
    from .editor_data import EditorConflict, EditorData  # noqa: E402
    from .pty_host import PtyHost, shell_surface  # noqa: E402
    from .settings_control import SettingsController, dispatch_settings  # noqa: E402
    from .running import RunningFile  # noqa: E402
    from .slots_control import ModelSlots, dispatch_slots  # noqa: E402
    from .care_control import ModelCare, dispatch_care  # noqa: E402
    from .agents_control import AgentView, dispatch_agents  # noqa: E402
    from .tasks_control import TaskList, dispatch_tasks  # noqa: E402
    from .telegram_control import TelegramControl, dispatch_telegram  # noqa: E402
    from .mcp_control import McpControl, dispatch_mcp  # noqa: E402
    from .freedom_control import FreedomControl, dispatch_freedom  # noqa: E402
    from .skills_control import SkillsControl, dispatch_skills  # noqa: E402

COOKIE = "cerys_session"


def launch_workdir() -> Path | None:
    """The folder `cerys-desktop` was launched from (set by the launcher), if valid."""
    raw = (os.environ.get("CERYS_APP_WORKDIR") or "").strip()
    if not raw:
        return None
    try:
        path = Path(raw).expanduser().resolve()
    except OSError:
        return None
    return path if path.is_dir() else None


# A 2 MiB attachment is ~2.8 MiB as base64; image evidence is allowed up to
# 32 MiB decoded (~44 MiB encoded). This only stops an oversized body before
# json.loads; the attachment store and an add-on's importer enforce their own caps.
MAX_BODY = 48 * 1024 * 1024
MAX_TEXT = 20_000
MAX_STREAMS = 8
MAX_QUEUE = 512
APPROVAL_TIMEOUT = 300.0
PROMPT_TIMEOUT = 300.0

# Providers report exact token usage only when a model call finishes. While a
# turn runs, the Repl counters follow Strata's own live request telemetry (the
# Model module's read-only loopback client): exact prompt tokens read and
# tokens generated, per request. Only when Strata is not serving the turn (a
# cloud provider, or Strata down) do they fall back to projecting from the
# streamed characters. Every session snapshot replaces either with the real
# totals. Nothing here is stored or sent anywhere.
USAGE_CHARS_PER_TOKEN = 4
USAGE_EMIT_INTERVAL = 0.05
LIVE_POLL_INTERVAL = 0.25
LIVE_POLL_MAX_S = 6 * 3600.0

CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; connect-src 'self'; font-src 'self'; "
    "frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
)

ADDONS = addon_classes()                     # what this copy of Cerys Desktop has besides its own tabs

ALLOWED_COMMANDS = frozenset().union(*(kind.commands for kind in ADDONS.values())) | frozenset({
    "input", "cancel", "next_mode", "set_mode", "snapshot", "heartbeat",
    "btw_ask", "btw_clear", "queue_send_now", "queue_promote",
    "egress", "state_status", "state_unlock",
    "revert", "revert_all", "approval", "prompt",
    "surfaces",
    "editor_info", "editor_tree", "editor_read", "editor_write", "editor_mkdir",
    "editor_files", "editor_rename", "editor_delete",
    "editor_search", "editor_roots", "editor_root_set",
    "upload", "discard_upload", "attachment_save", "attachment_folder",
    "picture", "picture_save", "picture_open", "paste_picture", "complete",
    "skills_list", "skill_get", "skill_save", "skill_switch", "skill_delete",
    "mcp_list", "mcp_check", "mcp_add", "mcp_switch", "mcp_permission", "mcp_remove",
    "freedom_get", "freedom_set", "freedom_add", "freedom_remove",
    "pty_open", "pty_input", "pty_resize", "pty_close",
    "brain_state", "brain_watch", "brain_voice", "brain_voices", "brain_voice_set",
    "brain_confirm", "brain_board", "brain_board_save", "brain_board_clear", "brain_board_send",
    "brain_prefs_set",
    "data_delete",
    "thinktank_overview", "thinktank_runs", "thinktank_run", "thinktank_ideas",
    "thinktank_signals", "thinktank_predictions", "thinktank_feedback",
    "thinktank_start", "thinktank_ask", "thinktank_search", "thinktank_stop", "thinktank_settings", "thinktank_settings_set",
    "thinktank_key_set", "thinktank_test",
    "thinktank_council", "thinktank_council_get", "thinktank_council_start", "thinktank_council_cmd",
    "thinktank_council_settings_set",
    "model_connection", "model_connection_set", "model_key_set", "model_key_clear",
    "model_snapshot",
    "planner_overview", "planner_events", "planner_event_save", "planner_event_skip",
    "planner_notes", "planner_note", "planner_note_save", "planner_reminders",
    "settings_get", "settings_set", "settings_think", "settings_password", "settings_egress_clear",
    "slots_get", "slots_set", "slots_clear", "slots_activate", "slots_undo",
    "slots_retry", "slots_place_add", "slots_place_remove", "slots_plan", "slots_setup", "slots_setup_cancel",
    "slots_api_models", "slots_api_add", "slots_api_key", "slots_api_remove", "slots_use", "slots_forget",
    "care_get", "care_status", "care_load", "care_unload", "care_test", "care_stop", "care_why", "care_pref",
    "care_history", "care_history_clear",
    "agents_get", "agents_set",
    "tasks_get", "tasks_on", "tasks_save", "tasks_change", "tasks_run",
    "telegram_get", "telegram_set", "telegram_bot", "telegram_pair", "telegram_unpair", "telegram_remove", "telegram_test",
    "settings_health", "settings_keys", "settings_key_add", "settings_key_revoke",
})


class Busy(Exception):
    """A turn is already running."""


class UnknownCommand(Exception):
    """The UI asked for something outside the allowlist."""


# ---------------------------------------------------------------------------
# Event fan-out
# ---------------------------------------------------------------------------
class EventHub:
    """One bounded queue per SSE subscriber. Slow clients lose old events."""

    def __init__(self, max_queue: int = MAX_QUEUE):
        self._lock = threading.Lock()
        self._subs: dict[queue.Queue, None] = {}
        self._max = max_queue

    def subscribe(self) -> queue.Queue:
        q: queue.Queue = queue.Queue(maxsize=self._max)
        with self._lock:
            self._subs[q] = None
        return q

    def unsubscribe(self, q: queue.Queue) -> None:
        with self._lock:
            self._subs.pop(q, None)

    def publish(self, event: dict) -> None:
        with self._lock:
            subs = list(self._subs)
        for q in subs:
            try:
                q.put_nowait(event)
            except queue.Full:
                try:
                    q.get_nowait()
                except queue.Empty:
                    pass
                try:
                    q.put_nowait(event)
                except queue.Full:
                    pass


# ---------------------------------------------------------------------------
# Session host: the only bridge between the UI and CerysSession
# ---------------------------------------------------------------------------
class SessionHost:
    """Typed operations over one session, plus the blocking approval/prompt hooks.

    The webview never sees a kernel method.  Everything the UI can do is one of
    the methods below.
    """

    def __init__(self, session: Any, hub: EventHub, gate: EntryGate | None = None,
                 *, approval_timeout: float = APPROVAL_TIMEOUT,
                 prompt_timeout: float = PROMPT_TIMEOUT,
                 editor: EditorData | None = None,
                 addons: dict[str, CockpitAddon] | None = None,
                 attachments: AttachmentStore | None = None,
                 brain: BrainController | None = None,
                 thinktank: ThinkTankController | None = None,
                 model: ModelController | None = None,
                 planner: PlannerStore | None = None):
        self.session = session
        self.hub = hub
        self.gate = gate
        # The Brain module: her live activity and voice mode (Cerys's brain_link).
        self.brain = brain or BrainController(hub)
        # The Think Tank module: the owner's ~/cerys/think-tank, wrapped in place (its runs use Cerys's brain by default).
        self.thinktank = thinktank or ThinkTankController(hub)
        # The Model module: read-only Strata telemetry dashboard (local loopback only).
        self.model = model or ModelController()
        # The Planner module: calendar and notes as local owner-only files. It keeps nothing in memory.
        self.planner = planner or PlannerStore()
        # The Settings page: a front for settings that live elsewhere.
        self.settings = SettingsController(self, demo=isinstance(session, FakeSession))
        # Cerys's model slots and the switch: what Settings and the Model tab's dropdown both use.
        self.slots = ModelSlots(self, hub, demo=isinstance(session, FakeSession))
        # Her models' tests, library, settings and speed: the Model tab's "Her models" page.
        self.care = ModelCare(self, hub, demo=isinstance(session, FakeSession))
        # Agent View: every AI agent at work, from Cerys's brain.
        self.agents = AgentView(self.brain, demo=isinstance(session, FakeSession))
        # The Planner's Tasks: what Cerys's brain runs by itself.
        self.tasks = TaskList(self.brain, demo=isinstance(session, FakeSession))
        self.telegram = TelegramControl(self.brain, demo=isinstance(session, FakeSession))
        self.skills = SkillsControl(self.brain, demo=isinstance(session, FakeSession))
        self.mcp = McpControl(demo=isinstance(session, FakeSession))
        self.freedom = FreedomControl(demo=isinstance(session, FakeSession))
        self.pty = PtyHost(hub, allowed={"shell"}, resolver=self._pty_surface)
        self.addons = addons if addons is not None else {name: kind(hub, demo=isinstance(session, FakeSession)) for name, kind in ADDONS.items()}
        self.editor = editor
        self.attachments = attachments
        self._attachments_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._editor_lock = threading.Lock()
        self._busy = threading.Lock()
        self._queue: list[tuple[str, str]] = []
        self._session_until = 0.0
        self.locked = False
        self.running: RunningFile | None = None    # build_host starts it: only a real cockpit says what it runs
        self._queue_now: list[tuple[str, str]] = []   # priority overrides ("Send now" / "Promote")
        self._queue_lock = threading.Lock()
        # /btw side channel: one answer at a time, never holds _busy and never
        # touches the main transcript. The context is a bounded read-only copy
        # of recent main messages, so the side question sees the current task.
        self._btw_serial = threading.Lock()
        self._btw_thread: int | None = None
        self._btw_lock = threading.RLock()
        self._btw_generation = 0
        self._btw_worker_generation = 0
        self._btw_state: dict = {"active": False, "question": "", "text": "",
                                 "notices": []}
        self._ctx_lock = threading.Lock()
        self._main_messages: list[dict] = []
        self._main_delta: list[str] = []
        self._pending: dict[str, tuple[str, threading.Event, dict, dict]] = {}
        self._pending_lock = threading.Lock()
        # Live usage projection: the base is the last exact snapshot values,
        # the pending counters are unmeasured user/assistant characters streamed
        # since then (see _usage_observe).
        self._usage_lock = threading.Lock()
        self._usage_base_stats: dict | None = None
        self._usage_base_context: dict | None = None
        self._usage_user_chars = 0
        self._usage_stream_chars = 0
        self._usage_last_emit = 0.0
        self._usage_last_signature: tuple | None = None
        # Strata-backed turn accounting (see _live_begin / _live_tick).
        self._live_turn: dict | None = None
        self._live_stop: threading.Event | None = None
        self._rail = None
        self._approval_timeout = approval_timeout
        self._prompt_timeout = prompt_timeout
        subscribe = getattr(session, "subscribe", None)
        if subscribe is not None:
            subscribe(self._on_event)
        self._usage_seed()

    # -- editor / terminal ----------------------------------------------
    def _pty_surface(self, surface_id: str):
        if str(surface_id or "") != "shell":
            return None
        try:
            cwd = self.editor_data().root
        except ValueError:
            cwd = Path.cwd()
        return shell_surface(cwd)

    def editor_data(self) -> EditorData:
        with self._editor_lock:
            if self.editor is None:
                try:
                    self.editor = EditorData.from_default()
                except ValueError as exc:
                    raise ValueError(f"editor unavailable: {exc}") from exc
            return self.editor

    def set_editor_root(self, path: object) -> dict:
        with self._editor_lock:
            if self.editor is None:
                try:
                    self.editor = EditorData.from_default()
                except ValueError as exc:
                    raise ValueError(f"editor unavailable: {exc}") from exc
            current = self.editor.root
            root = EditorData.validate_root(path, current=current)
            self.editor = EditorData(root)
            return {"available": True, **self.editor.info(),
                    "roots": self.editor.available_roots()["roots"]}

    # -- attachments ----------------------------------------------------
    def attachment_store(self) -> AttachmentStore:
        with self._attachments_lock:
            if self.attachments is None:
                self.attachments = AttachmentStore()
            return self.attachments

    def upload(self, name: object, mime: object, data: object,
               *, batch: str | None = None) -> dict:
        """Stage one human-picked file below the owner-only attachment root."""
        store = self.attachment_store()
        meta = store.store(name, mime, data, batch=batch)
        allow = getattr(self.session, "allow_read_root", None)
        if allow is not None:
            try:
                allow(meta["path"])
            except Exception as exc:
                # Do not leave a staged file the agent can never read.
                try:
                    store.discard(meta["path"])
                except Exception:
                    pass
                raise ValueError(f"could not expose the attachment: {exc}") from exc
        return meta

    def discard_upload(self, path: object) -> dict:
        store = self.attachment_store()
        return {"discarded": store.discard(str(path or ""))}

    def clear_attachment_reads(self) -> None:
        clear = getattr(self.session, "clear_read_roots", None)
        if clear is not None:
            try:
                clear()
            except Exception:
                pass

    # -- encrypted state --------------------------------------
    @staticmethod
    def state_status() -> dict:
        """``none`` (no key set up), ``locked`` or ``unlocked``."""
        try:
            view = state_crypto.status()
        except state_crypto.StateCryptoError:
            return {"state": "locked" if state_crypto.key_path().exists() else "none"}
        return {"state": "none" if not view["keyfile_present"]
                else "unlocked" if view["unlocked"] else "locked"}

    def open_state(self, password: str) -> str:
        """After the gate accepted ``password``: open the state key with it too.

        A state key with another password is not an error and not a failed
        login. The UI then asks for it (``unlock_state``).
        """
        with self._state_lock:
            if self.state_status()["state"] == "locked":
                try:
                    self._try_state(password)
                except ValueError:
                    pass                       # the login itself still stands
            state = self.state_status()["state"]
        if state != "locked":                  # the kernel can't write its encrypted log yet otherwise
            self.start_kernel()
        return state

    def unlock_state(self, password: Any) -> dict:
        """The typed command behind "Unlock your data". Never echoes input."""
        if not isinstance(password, str) or not password:
            raise ValueError("password required")
        with self._state_lock:
            if self.state_status()["state"] == "locked":
                if self.gate is None:
                    if not self._try_state(password):
                        raise ValueError("wrong password")
                else:
                    try:
                        self.gate.attempt(lambda: self._try_state(password))
                    except AuthError as exc:
                        wait = math.ceil(exc.retry_after)
                        raise ValueError(f"{exc}; try again in {wait} s"
                                         if wait else str(exc)) from None
            state = self.state_status()
        if state["state"] == "unlocked":
            self.start_kernel()
        return state

    def _try_state(self, password: str) -> bool:
        """False for a wrong password; a storage problem raises ValueError."""
        try:
            key = state_crypto.unlock_state_key(password)
        except state_crypto.WrongPassword:
            return False
        except (state_crypto.StateCryptoError, OSError):
            raise ValueError("the state key could not be read") from None
        if self.gate is not None and self.gate.check_session(touch=False) is None:
            state_crypto.lock_state()          # Cerys Desktop was locked while this ran
            return True
        try:
            from shared import state_migrate
            state_migrate.migrate_local(key=key)      # encrypt any existing plaintext stores automatically
        except Exception:
            pass
        return True

    def start_kernel(self) -> None:
        """After a login: have ``cerysd`` running, off this thread, for the editor's ``:handoff`` and the plugins. Nothing in
        the cockpit waits for it, and Cerys doesn't go through it. ``cerys-desktop doctor`` says whether it runs."""
        if self.running is not None:           # only a real cockpit starts it, not a demo or a test
            threading.Thread(target=kernel_daemon.ensure, name="cockpit-kernel", daemon=True).start()

    def note_session(self, session: Any) -> None:
        """Remember how long the session was good for, to tell an auto-lock from ``cerys-desktop lock`` later."""
        self._session_until = min(session.expires_at, session.idle_expires_at)

    def lapse(self) -> None:
        """The session is gone. Its time ran out: an auto-lock. It ended early: someone locked Cerys Desktop on purpose."""
        self.lock(auto=time.time() >= self._session_until - 1)

    def lock(self, *, auto: bool = False) -> None:
        """Stop terminals, Cerys's turn and voice mode (the mic closes), and forget grants and the state key.

        On purpose, this also stops a Think Tank run (it keeps its partial report) and whatever an add-on runs. An auto-lock
        leaves those running: they work without the key, and their progress is not sent to
        the locked window.
        """
        with self._queue_lock:
            self._queue.clear()
            self._queue_now.clear()
        with self._ctx_lock:
            self._main_messages.clear()
            self._main_delta.clear()
        with self._btw_lock:
            self._btw_generation += 1
            self._btw_state = {"active": False, "question": "", "text": "",
                               "notices": []}
        self._abort_pending()
        self.brain.close()
        clear_model = getattr(self.model, "clear", None)
        if callable(clear_model):
            clear_model()
        try:
            self.session.cancel()
        except Exception:
            pass
        cancel_btw = getattr(self.session, "cancel_btw", None)
        if callable(cancel_btw):
            try:
                cancel_btw()
            except Exception:
                pass
        self.pty.close_all()
        if not auto:
            self.thinktank.close()
            for addon in self.addons.values():
                addon.stop()
        self.clear_attachment_reads()
        if self.attachments is not None:
            try:
                self.attachments.prune()
            except (OSError, ValueError):
                pass
        self.locked = True
        if self.gate is not None:
            self.gate.lock()
            try:
                state_crypto.lock_state()
            except Exception:  # noqa: BLE001 - lock the gate even if state is absent
                pass

    # -- live usage -----------------------------------------------------
    def _usage_seed(self) -> None:
        """Seed the live-usage baseline from the session's current snapshot."""
        current = None
        try:
            current = self.session.snapshot()
        except Exception:
            current = None
        with self._usage_lock:
            if self._usage_base_stats is not None:
                return
            if isinstance(current, dict):
                self._usage_absorb_locked(current)
            else:
                self._usage_base_stats = {}
                self._usage_base_context = {}
                self._usage_last_signature = (self._usage_signature({}, {}), ())

    @staticmethod
    def _usage_signature(stats: dict, context: dict) -> tuple:
        stat_keys = ("prompt_tokens", "completion_tokens", "tokens",
                     "total_tokens", "tool_calls")
        ctx_keys = ("used", "limit", "budget", "percent", "compactions")
        return (tuple(stats.get(key) for key in stat_keys),
                tuple(context.get(key) for key in ctx_keys))

    def _usage_absorb_locked(self, snapshot: dict) -> bool:
        stats = dict(snapshot.get("stats") or {})
        context = dict(snapshot.get("context") or {})
        changed = (self._usage_base_stats is None
                   or stats != self._usage_base_stats
                   or context != self._usage_base_context)
        if not changed:
            return False
        self._usage_base_stats = stats
        self._usage_base_context = context
        self._usage_user_chars = 0
        self._usage_stream_chars = 0
        self._usage_last_emit = 0.0
        self._usage_last_signature = (self._usage_signature(stats, context), ())
        return True

    def _usage_projection_locked(self) -> tuple[dict, dict]:
        turn = self._live_turn
        if turn and turn["requests"]:
            return self._live_projection_locked(turn)
        stats = dict(self._usage_base_stats or {})
        context = dict(self._usage_base_context or {})
        stream_tokens = self._usage_stream_chars // USAGE_CHARS_PER_TOKEN
        pending_tokens = ((self._usage_user_chars + self._usage_stream_chars)
                          // USAGE_CHARS_PER_TOKEN)
        prompt = int(stats.get("prompt_tokens", 0) or 0)
        if "completion_tokens" in stats:
            base_completion = int(stats.get("completion_tokens", 0) or 0)
        else:
            base_completion = int(stats.get("tokens", 0) or 0)
        base_total = stats.get("total_tokens")
        if base_total is None:
            base_total = prompt + base_completion
        completion = base_completion + stream_tokens
        stats["completion_tokens"] = completion
        if "tokens" in stats or "completion_tokens" in (self._usage_base_stats or {}):
            stats["tokens"] = completion
        stats["total_tokens"] = int(base_total or 0) + stream_tokens
        used = int(context.get("used", 0) or 0) + pending_tokens
        context["used"] = used
        limit = int(context.get("limit", 0) or 0)
        if limit:
            context["percent"] = round(used / limit * 100, 1)
        return stats, context

    def _usage_publish_locked(self, *, force: bool = False) -> dict | None:
        stats, context = self._usage_projection_locked()
        turn = self._live_turn_view_locked()
        signature = (self._usage_signature(stats, context),
                     tuple(sorted((turn or {}).items())))
        if signature == self._usage_last_signature:
            return None
        now = time.monotonic()
        if not force and now - self._usage_last_emit < USAGE_EMIT_INTERVAL:
            return None
        self._usage_last_emit = now
        self._usage_last_signature = signature
        event = {"type": "usage", "live": True,
                 "stats": stats, "context": context}
        if turn is not None:
            event["turn"] = turn
        return event

    def _usage_merge(self, snapshot: dict) -> dict:
        """Overlay the in-flight estimate on a snapshot that has not caught up."""
        with self._usage_lock:
            live = bool(self._live_turn and self._live_turn["requests"])
            if (self._usage_base_stats is None
                    or not (live or self._usage_stream_chars
                            or self._usage_user_chars)):
                return snapshot
            stats, context = self._usage_projection_locked()
        return {**snapshot,
                "stats": {**(snapshot.get("stats") or {}), **stats},
                "context": {**(snapshot.get("context") or {}), **context}}

    def _usage_observe(self, event: dict) -> dict | None:
        kind = event.get("type")
        if kind == "snapshot":
            with self._usage_lock:
                if self._usage_absorb_locked(event) and self._live_turn:
                    if self._live_turn.get("ended"):
                        # Exact totals for a finished turn: Strata has nothing to add.
                        self._live_turn = None
                    else:
                        # The session's totals now include every request seen so far,
                        # and any that finished before this moment.
                        self._live_turn["absorbed"].update(self._live_turn["requests"])
                        self._live_turn["absorbed_at"] = time.time()
            return None
        if kind not in ("user", "assistant_delta", "done", "error"):
            return None
        with self._usage_lock:
            seeded = self._usage_base_stats is not None
        if not seeded:
            self._usage_seed()
        if kind == "user":
            self._live_begin()
        elif kind in ("done", "error"):
            self._live_end()
        with self._usage_lock:
            if kind == "user":
                self._usage_user_chars += len(str(event.get("text") or ""))
            elif kind == "assistant_delta":
                self._usage_stream_chars += len(str(event.get("text") or ""))
            usage = self._usage_publish_locked(
                force=kind in ("user", "done", "error"))
            if kind in ("done", "error"):
                if usage is None and self._live_turn is not None:
                    # Always hand the UI the turn's final Strata count.
                    stats, context = self._usage_projection_locked()
                    usage = {"type": "usage", "live": True, "stats": stats,
                             "context": context,
                             "turn": self._live_turn_view_locked()}
                if self._live_turn is not None:
                    if self._live_turn["requests"]:
                        # Hold the Strata numbers until the exact snapshot lands.
                        self._live_turn["ended"] = True
                    else:
                        self._live_turn = None
            return usage

    def _reading(self) -> dict | None:
        """{"text", "share"} while a runner on this computer reads before its first word (desk/llm.py reading_now), else None."""
        ask = getattr(self.session, "reading", None)
        try:
            now = ask() if callable(ask) else None
        except Exception:  # noqa: BLE001 - live counters are best effort
            return None
        return {"text": str(now.get("text") or "reading")[:120], "share": now.get("share")} if isinstance(now, dict) else None

    # -- live usage from Strata -----------------------------------------
    def _live_reader(self):
        reader = getattr(self.model, "live_usage", None)
        return reader if callable(reader) else None

    def _live_read(self) -> dict | None:
        reader = self._live_reader()
        if reader is None:
            return None
        try:
            view = reader()
        except Exception:  # noqa: BLE001 - live counters are best effort
            return None
        return view if isinstance(view, dict) else None

    def _live_begin(self) -> None:
        """A turn starts: note what Strata is already doing, then follow it.

        The baseline is read synchronously, before the session sends anything,
        so every request Strata admits after it belongs to this turn.
        """
        self._live_end()
        if self._live_reader() is None:
            return
        view = self._live_read()
        baseline = set()
        if view is not None:
            for row in list(view.get("recent") or []) + list(view.get("requests") or []):
                if isinstance(row, dict) and row.get("id"):
                    baseline.add(str(row["id"]))
        stop = threading.Event()
        with self._usage_lock:
            self._live_turn = {
                "baseline": baseline, "requests": {}, "order": [],
                "absorbed": set(), "absorbed_at": 0.0, "rates": {},
                "reachable": view is not None,
            }
            self._live_stop = stop
        if LIVE_POLL_INTERVAL > 0:
            threading.Thread(target=self._live_loop, args=(stop,),
                             name="cerys-desktop-live-usage", daemon=True).start()

    def _live_end(self) -> None:
        with self._usage_lock:
            stop, self._live_stop = self._live_stop, None
            active = self._live_turn is not None
        if stop is not None:
            stop.set()
        if active:
            self._live_tick(publish=False)  # catch the last request's final count

    def _live_loop(self, stop: threading.Event) -> None:
        deadline = time.monotonic() + LIVE_POLL_MAX_S
        while not stop.wait(LIVE_POLL_INTERVAL) and time.monotonic() < deadline:
            self._live_tick()

    def _live_tick(self, *, publish: bool = True) -> dict | None:
        """Fold one Strata sample into the turn; publish the counters if they moved."""
        view = self._live_read()
        with self._usage_lock:
            turn = self._live_turn
            if turn is None:
                return None
            if view is None:                      # no Strata to follow; what a runner reads is still worth showing
                usage = self._usage_publish_locked() if publish and (self._reading() or turn.get("was_reading")) else None
                turn["was_reading"] = bool(self._reading())
        if view is None:
            if usage is not None:
                self.hub.publish(usage)
            return usage
        with self._usage_lock:
            turn = self._live_turn
            if turn is None:
                return None
            turn["reachable"] = True
            requests = turn["requests"]
            for row in view.get("recent") or []:
                rid = str(row.get("id") or "") if isinstance(row, dict) else ""
                if not rid or rid in turn["baseline"]:
                    continue
                if rid not in requests:
                    turn["order"].append(rid)
                    finished = row.get("time")
                    if (turn["absorbed_at"] and isinstance(finished, (int, float))
                            and finished <= turn["absorbed_at"]):
                        # First seen after a snapshot that already counted it.
                        turn["absorbed"].add(rid)
                requests[rid] = {
                    "prompt": int(row.get("prompt_tokens") or 0),
                    "read": int(row.get("prompt_tokens") or 0),
                    "generated": int(row.get("output_tokens") or 0),
                    "done": True, "state": "done",
                }
            for row in view.get("requests") or []:
                rid = str(row.get("id") or "") if isinstance(row, dict) else ""
                if not rid or rid in turn["baseline"]:
                    continue
                if requests.get(rid, {}).get("done"):
                    continue
                previous = requests.get(rid)
                if previous is None:
                    turn["order"].append(rid)
                requests[rid] = {
                    "prompt": max(int(row.get("prompt_tokens") or 0),
                                  previous["prompt"] if previous else 0),
                    "read": max(int(row.get("prompt_read") or 0),
                                previous["read"] if previous else 0),
                    "generated": int(row.get("generated") or 0),
                    "done": False, "state": str(row.get("state") or ""),
                }
            # Strata's per-request prompt_read only moves on its batched path;
            # the engine-wide live block carries the real prompt progress.
            # Apply it to the turn's request it describes: the same prompt
            # size, or the only request Strata is running at all.
            live = view.get("live") if isinstance(view.get("live"), dict) else {}
            progress = live.get("prompt_read")
            if (live.get("state") == "reading" and isinstance(progress, (int, float))
                    and not isinstance(progress, bool)):
                total = live.get("prompt_total") or live.get("prompt_tokens")
                running = [row for row in view.get("requests") or [] if isinstance(row, dict)]
                for rid in reversed(turn["order"]):
                    row = requests.get(rid)
                    if row is None or row["done"]:
                        continue
                    if len(running) == 1 or (total and int(total) == row["prompt"]):
                        row["read"] = max(row["read"], int(progress))
                        if total:
                            row["prompt"] = max(row["prompt"], int(total))
                    break
            # A request that left the live list without reaching `recent` yet
            # keeps its last count; it is promoted when `recent` reports it.
            rates = view.get("rates") if isinstance(view.get("rates"), dict) else {}
            turn["rates"] = {
                "decode": rates.get("answer_tok_s"),
                "prefill": rates.get("prefill_tok_s"),
            }
            if not publish:
                return None
            usage = self._usage_publish_locked()
        if usage is not None:
            self.hub.publish(usage)
        return usage

    def _live_current_locked(self, turn: dict) -> dict | None:
        for rid in reversed(turn["order"]):
            row = turn["requests"].get(rid)
            if row is not None:
                return row
        return None

    def _live_projection_locked(self, turn: dict) -> tuple[dict, dict]:
        """Session totals plus whatever Strata has done that they do not include yet."""
        stats = dict(self._usage_base_stats or {})
        context = dict(self._usage_base_context or {})
        pending = [row for rid, row in turn["requests"].items()
                   if rid not in turn["absorbed"]]
        out_tokens = sum(row["generated"] for row in pending)
        in_tokens = sum(row["prompt"] if row["done"] else row["read"]
                        for row in pending)
        prompt = int(stats.get("prompt_tokens", 0) or 0)
        if "completion_tokens" in stats:
            base_completion = int(stats.get("completion_tokens", 0) or 0)
        else:
            base_completion = int(stats.get("tokens", 0) or 0)
        base_total = stats.get("total_tokens")
        if base_total is None:
            base_total = prompt + base_completion
        stats["prompt_tokens"] = prompt + in_tokens
        stats["completion_tokens"] = base_completion + out_tokens
        if "tokens" in stats or "completion_tokens" in (self._usage_base_stats or {}):
            stats["tokens"] = stats["completion_tokens"]
        stats["total_tokens"] = int(base_total or 0) + in_tokens + out_tokens
        current = self._live_current_locked(turn)
        rid = turn["order"][-1] if turn["order"] else None
        if current is not None and rid not in turn["absorbed"]:
            # The request in flight *is* the context window right now: its
            # whole prompt plus what it has generated, exactly.
            used = max(int(current["prompt"]), int(current["read"])) + int(current["generated"])
            if used > 0:
                context["used"] = used
                limit = int(context.get("limit", 0) or 0)
                if limit:
                    context["percent"] = round(used / limit * 100, 1)
        return stats, context

    def _live_turn_view_locked(self) -> dict | None:
        turn = self._live_turn
        if turn is None:
            return None
        if reads := self._reading():
            # A model that Ollama or llama.cpp runs says nothing until its first word, so this is her desk's own estimate.
            return {"source": "runner", "tokens": 0, "requests": 0, "phase": "reading", "text": reads["text"], "share": reads["share"]}
        if not turn["requests"]:
            # Nothing from Strata yet: either it has not admitted the request,
            # or another provider is serving this turn and text is streaming.
            streaming = self._usage_stream_chars > 0
            return {"source": "estimate" if streaming or not turn["reachable"] else "waiting",
                    "tokens": self._usage_stream_chars // USAGE_CHARS_PER_TOKEN,
                    "requests": 0, "phase": "generating" if streaming else "waiting"}
        current = self._live_current_locked(turn) or {}
        reading = (not current.get("done")
                   and int(current.get("read") or 0) < int(current.get("prompt") or 0)
                   and int(current.get("generated") or 0) == 0)
        if current.get("done"):
            phase = "between"  # tools / next call
        else:
            phase = "reading" if reading else "generating"
        rates = turn["rates"]
        view = {
            "source": "strata",
            "tokens": sum(row["generated"] for row in turn["requests"].values()),
            "requests": len(turn["requests"]),
            "phase": phase,
            "prompt_read": int(current.get("read") or 0),
            "prompt_total": int(current.get("prompt") or 0),
        }
        rate = rates.get("prefill") if phase == "reading" else rates.get("decode")
        if isinstance(rate, (int, float)) and not isinstance(rate, bool) and rate > 0:
            view["tok_s"] = round(float(rate), 1)
        return view

    # -- events ---------------------------------------------------------
    def _on_event(self, event: dict) -> None:
        if not isinstance(event, dict):
            return
        # The rail may emit an approval event without an id; the blocking hook
        # below publishes the id-bearing request.  Keep only the latter.
        if event.get("type") == "approval" and not event.get("id"):
            return
        if self._btw_thread is not None and threading.get_ident() == self._btw_thread:
            self._on_btw_event(event, self._btw_worker_generation)
            return
        self._track_main(event)
        if event.get("type") == "snapshot":
            self._usage_observe(event)
            self.hub.publish(self._usage_merge(event))
            return
        usage = self._usage_observe(event)
        if usage is not None:
            self.hub.publish(usage)
        self.hub.publish(event)

    def _track_main(self, event: dict) -> None:
        """Keep a bounded read-only copy of the main conversation for /btw."""
        kind = event.get("type")
        if kind == "user":
            text = str(event.get("text") or "")[:MAX_TEXT]
            with self._ctx_lock:
                self._main_delta.clear()
                self._main_messages.append({"role": "user", "text": text})
                del self._main_messages[:-24]
        elif kind == "fresh_start":
            # She began a new conversation, for a model outside this computer: a side question must not bring the old one
            # back. The message this turn answers is the only thing that belongs to the new one.
            with self._ctx_lock:
                self._main_delta.clear()
                self._main_messages[:] = [m for m in self._main_messages[-1:] if m["role"] == "user" and self.busy()]
        elif kind == "turn_start":
            with self._ctx_lock:
                self._main_delta.clear()
        elif kind == "assistant_delta":
            text = str(event.get("text") or "")
            if text:
                with self._ctx_lock:
                    self._main_delta.append(text)
                    if sum(len(part) for part in self._main_delta) > MAX_TEXT:
                        joined = "".join(self._main_delta)[-MAX_TEXT:]
                        self._main_delta[:] = [joined]
        elif kind == "done":
            with self._ctx_lock:
                text = str(event.get("text") or "") or "".join(self._main_delta)
                self._main_delta.clear()
                text = text.strip()
                if text:
                    self._main_messages.append(
                        {"role": "assistant", "text": text[:MAX_TEXT]})
                    del self._main_messages[:-24]

    def _main_context(self, *, limit: int = 12, per_message: int = 2000,
                      total: int = 12000) -> str:
        """Read-only transcript excerpt passed to a /btw side question."""
        with self._ctx_lock:
            rows = list(self._main_messages[-limit:])
            pending = "".join(self._main_delta).strip()
        parts: list[str] = []
        for row in rows:
            body = str(row.get("text") or "").strip()
            if not body:
                continue
            if len(body) > per_message:
                body = body[:per_message].rstrip() + "…"
            who = "You" if row.get("role") == "user" else "Cerys"
            parts.append(f"{who}: {body}")
        if pending:
            body = pending[:per_message]
            if len(pending) > per_message:
                body += "…"
            parts.append(f"Cerys (still working): {body}")
        blob = "\n\n".join(parts)
        if len(blob) > total:
            blob = blob[-total:]
        return blob

    def _on_btw_event(self, event: dict, generation: int | None = None) -> None:
        """Translate side-channel rail events so the main transcript is untouched."""
        kind = event.get("type")
        if kind in ("turn_start", "user", "thinking"):
            return
        with self._btw_lock:
            if generation is not None and generation != self._btw_generation:
                return
            if kind == "assistant_delta":
                text = str(event.get("text") or "")
                if not text:
                    return
                self._btw_state["active"] = True
                self._btw_state["text"] = str(self._btw_state.get("text") or "") + text
                self.hub.publish({"type": "btw_delta", "text": text})
                return
            if kind == "notice":
                markup = str(event.get("markup") or event.get("text") or "")
                notices = list(self._btw_state.get("notices") or [])
                notices.append(markup)
                self._btw_state["notices"] = notices[-20:]
                self.hub.publish({"type": "btw_notice", "markup": markup})
                return
            if kind == "error":
                message = str(event.get("message") or "side channel error")
                notices = list(self._btw_state.get("notices") or [])
                notices.append(message)
                self._btw_state["notices"] = notices[-20:]
                self.hub.publish({"type": "btw_notice", "markup": message, "tone": "error"})
                return
            if kind in ("turn_end", "done"):
                self._finish_btw(str(event.get("text") or "") or None, generation)

    def _finish_btw(self, text: str | None = None,
                    generation: int | None = None) -> None:
        with self._btw_lock:
            if generation is not None and generation != self._btw_generation:
                return
            if not self._btw_state.get("active"):
                return
            if text and not self._btw_state.get("text"):
                self._btw_state["text"] = text
            self._btw_state["active"] = False
            answer = str(self._btw_state.get("text") or "")
            self.hub.publish({"type": "btw_end", "text": answer})

    # -- /btw side channel ----------------------------------------------
    def ask_btw(self, question: object, context: object = None) -> dict:
        """Answer a quick side question against a read-only copy of the main
        conversation. Runs beside a busy main turn; never enters the queue."""
        text = str(question or "").strip()
        if not text:
            raise ValueError("question required")
        if len(text) > MAX_TEXT:
            raise ValueError("question too long")
        ctx = (str(context).strip() if isinstance(context, str) and str(context).strip()
               else self._main_context())
        if not self._btw_serial.acquire(blocking=False):
            raise Busy("a /btw question is already running")
        try:
            with self._btw_lock:
                self._btw_generation += 1
                generation = self._btw_generation
                self._btw_state = {"active": True, "question": text, "text": "",
                                   "notices": []}
                self.hub.publish({"type": "btw_start", "question": text})
            threading.Thread(target=self._run_btw, args=(text, ctx, generation),
                             name="cockpit-btw", daemon=True).start()
        except Exception:
            self._btw_serial.release()
            raise
        return {"accepted": True}

    def _run_btw(self, question: str, context: str, generation: int) -> None:
        self._btw_thread = threading.get_ident()
        self._btw_worker_generation = generation
        try:
            btw_fn = getattr(self.session, "btw", None)
            reply: object = ""
            if callable(btw_fn):
                try:
                    reply = btw_fn(question, context=context or None)
                except TypeError:
                    reply = btw_fn(question)
            else:
                line = question
                if context:
                    line += ("\n\nMain conversation context (read-only; use it to answer, "
                             "do not change it):\n" + context)
                self.session.command("/btw " + line[:MAX_TEXT])
            self._finish_btw(str(reply or "") or None, generation)
        except Exception as exc:
            with self._btw_lock:
                if generation == self._btw_generation:
                    notices = list(self._btw_state.get("notices") or [])
                    notices.append(f"{type(exc).__name__}: {exc}")
                    self._btw_state["notices"] = notices[-20:]
                    self.hub.publish({"type": "btw_notice",
                                      "markup": f"{type(exc).__name__}: {exc}",
                                      "tone": "error"})
        finally:
            self._finish_btw(generation=generation)
            self._btw_thread = None
            self._btw_serial.release()

    def clear_btw(self) -> dict:
        with self._btw_lock:
            self._btw_generation += 1
            self._btw_state = {"active": False, "question": "", "text": "",
                               "notices": []}
            self.hub.publish({"type": "btw_clear"})
        try:
            clear = getattr(self.session, "clear_btw", None)
            if callable(clear):
                clear()
            else:
                self.session.command("/clearbtw")
        except Exception as exc:
            self.hub.publish({"type": "btw_notice",
                              "markup": f"Could not clear side channel: {exc}",
                              "tone": "error"})
        return {"cleared": True}

    # -- input ----------------------------------------------------------
    def input(self, text: str) -> None:
        """Send a message now when idle, or queue it for after the current turn (bounded, in memory only)."""
        text = (text or "").strip()
        if not text:
            raise ValueError("empty input")
        if len(text) > MAX_TEXT:
            raise ValueError("input too long")
        lowered = text.lower()
        if lowered == "/btw" or lowered.startswith("/btw "):
            question = text[4:].strip()
            if not question:
                raise ValueError("usage: /btw <question>")
            self.ask_btw(question)
            return
        if lowered == "/clearbtw":
            self.clear_btw()
            return
        if lowered.split(maxsplit=1)[0] == "/queue":
            # The line REPL's command (desk/cerys.py). Here the chips above the message box do the same.
            with self._queue_lock:
                rows = self._queued_view_locked()
            self.hub.publish({"type": "notice", "markup": (
                f"{len(rows)} queued, shown above the message box: \"send now\" stops this turn and runs one next, "
                "right-click for more." if rows else "Nothing is queued.")})
            return
        with self._queue_lock:
            if self._busy.acquire(blocking=False):
                self._start_worker_locked(text)
                return
            if len(self._queue) + len(self._queue_now) >= MAX_QUEUE:
                raise Busy(f"{MAX_QUEUE} messages are already queued; wait for a turn to finish")
            qid = secrets.token_hex(6)
            position = len(self._queue_now) + len(self._queue) + 1
            self._queue.append((qid, text))
        self.hub.publish({"type": "queued", "id": qid, "text": text,
                          "position": position, "priority": False})

    def _queued_view_locked(self) -> list[dict]:
        rows: list[dict] = []
        position = 1
        for qid, text in self._queue_now:
            rows.append({"id": qid, "text": text, "position": position,
                         "priority": True})
            position += 1
        for qid, text in self._queue:
            rows.append({"id": qid, "text": text, "position": position,
                         "priority": False})
            position += 1
        return rows

    def _publish_queue(self) -> None:
        with self._queue_lock:
            rows = self._queued_view_locked()
        self.hub.publish({"type": "queue_reordered", "queued": rows})

    def _take_from_queue_locked(self, wanted: str) -> tuple[str, str] | None:
        for bucket in (self._queue_now, self._queue):
            for index, entry in enumerate(bucket):
                if entry[0] == wanted:
                    return bucket.pop(index)
        return None

    def unqueue(self, qid: object) -> dict:
        """Take one queued message back before it is sent (the right-click Delete on a queued chip)."""
        wanted = str(qid or "")
        with self._queue_lock:
            removed = self._take_from_queue_locked(wanted) is not None
            rows = self._queued_view_locked() if removed else None
        if not removed:
            raise ValueError("that message isn't queued any more")
        self.hub.publish({"type": "dequeued", "id": wanted})
        if rows is not None:
            self.hub.publish({"type": "queue_reordered", "queued": rows})
        return {"deleted": True, "id": wanted}

    def promote_queued(self, qid: object) -> dict:
        """Move a queued message to the front of the queue (runs next, current turn keeps going)."""
        wanted = str(qid or "")
        with self._queue_lock:
            entry = self._take_from_queue_locked(wanted)
            if entry is None:
                raise ValueError("that message isn't queued any more")
            self._queue_now.insert(0, entry)
            rows = self._queued_view_locked()
        self.hub.publish({"type": "queue_reordered", "queued": rows})
        return {"promoted": True, "id": wanted, "priority": True}

    def send_queued_now(self, qid: object) -> dict:
        """Manual override: stop the current turn and run this queued message next."""
        wanted = str(qid or "")
        with self._queue_lock:
            entry = self._take_from_queue_locked(wanted)
            if entry is None:
                raise ValueError("that message isn't queued any more")
            self._queue_now.insert(0, entry)
            rows = self._queued_view_locked()
        self.hub.publish({"type": "queue_reordered", "queued": rows})
        self.cancel()
        return {"queued_now": True, "id": wanted, "priority": True}

    def _start_worker_locked(self, text: str, qid: str | None = None) -> None:
        threading.Thread(target=self._run_turns, args=(text, qid),
                         name="cockpit-turn", daemon=True).start()

    def hold(self) -> None:
        """Take the place of a turn (a model switch): messages sent meanwhile are queued. ``release`` ends it."""
        with self._queue_lock:
            if not self._busy.acquire(blocking=False):
                raise Busy("she is answering now; wait until she has finished, or stop her")

    def release(self) -> None:
        with self._queue_lock:
            waiting = self._queue_now or self._queue
            if waiting:
                qid, text = waiting.pop(0)
                self._start_worker_locked(text, qid)       # it keeps ``_busy``
            else:
                self._busy.release()

    def _run_turns(self, first_text: str, qid: str | None = None) -> None:
        """Run turns back-to-back while holding ``_busy``; no release/reacquire gap."""
        text = first_text
        while True:
            errored = False
            try:
                if qid is not None:
                    self.hub.publish({"type": "dequeued", "id": qid})
                if text.startswith("/") and self.session.command(text):
                    pass
                else:
                    self.session.send(text)
            except Exception as exc:                   # keep the stream alive
                errored = True
                self.hub.publish({"type": "error",
                                  "message": f"{type(exc).__name__}: {exc}"})
            with self._queue_lock:
                if self._queue_now:
                    qid, text = self._queue_now.pop(0)
                elif self._queue:
                    qid, text = self._queue.pop(0)
                else:
                    self._busy.release()
                    if errored:
                        try:
                            self.hub.publish(self.snapshot())
                        except Exception:
                            pass
                    return

    def cancel(self) -> None:
        # Stop must also unblock a worker waiting on an approval/prompt card right now.
        self._abort_pending()
        self.session.cancel()

    def next_mode(self) -> str:
        return str(self.session.next_mode())

    def set_mode(self, mode: str) -> bool:
        return bool(self.session.set_mode(mode))

    def heartbeat(self) -> dict:
        """Keep an active cockpit session fresh without doing any work."""
        if self.gate is None:
            return {"unlocked": True, "username": ""}
        session = self.gate.check_session(touch=True)
        if session is None:
            return {"unlocked": False, "username": ""}
        snap = self.session.snapshot() or {}       # so the top bar is right after a switch made on another device
        return {"unlocked": True, "username": session.username,
                "expires_at": session.expires_at, "local": snap.get("local") is not False,
                "model": str(snap.get("model_title") or snap.get("model") or ""),
                "busy": self.busy()}

    def snapshot(self) -> dict:
        snapshot = dict(self.session.snapshot() or {})
        snapshot["busy"] = self.busy()
        pending: list[dict] = []
        with self._pending_lock:
            rows = list(self._pending.items())
        for req_id, (kind, done, _box, event) in rows:
            if done.is_set():
                continue
            pending.append({
                "type": kind,
                "id": req_id,
                "question": str(event.get("question") or ""),
                "secret": bool(event.get("secret")),
                "state": "pending",
            })
        snapshot["approvals"] = [item for item in pending
                                 if item["type"] == "approval"]
        snapshot["prompts"] = [item for item in pending
                               if item["type"] == "prompt"]
        with self._queue_lock:
            snapshot["queued"] = self._queued_view_locked()
        with self._btw_lock:
            btw = dict(self._btw_state)
            btw["notices"] = list(btw.get("notices") or [])
        snapshot["btw"] = btw
        return self._usage_merge(snapshot)

    def revert(self, path: str) -> bool:
        return bool(self.session.revert(path))

    def revert_all(self) -> int:
        return int(self.session.revert_all())

    def made_file(self, ident: object, action: str) -> dict:
        """A file she made for the owner to take along: a copy in the downloads, or its folder. Only ever by its id; the desk finds the path."""
        fn = getattr(self.session, "save_attachment" if action == "save" else "open_attachment_folder", None)
        if fn is None:
            raise ValueError("this Cerys can't do that yet")
        if not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{32}", ident):
            raise ValueError("no such file")
        try:
            return {"path": str(fn(ident) or "")}
        except OSError as exc:
            raise ValueError(f"could not do that: {exc.strerror or type(exc).__name__}") from exc

    def picture(self, ident: object, action: str = "") -> dict:
        """Something she looked at: the picture itself, a copy in the downloads, or in their picture viewer. Only ever by its id."""
        fn = getattr(self.session, {"": "picture", "save": "save_picture", "open": "open_picture"}[action], None)
        if fn is None:
            raise ValueError("this Cerys can't do that yet")
        if not isinstance(ident, str) or not re.fullmatch(r"[0-9a-f]{32}", ident):
            raise ValueError("no such picture")
        try:
            return {"path" if action else "data": str(fn(ident) or "")}
        except OSError as exc:
            raise ValueError(f"could not do that: {exc.strerror or type(exc).__name__}") from exc

    def paste_picture(self, data: object) -> dict:
        """A picture they pasted, for their next message. Without `data` her desk reads the clipboard itself (the window doesn't always get pictures)."""
        fn = getattr(self.session, "paste_picture" if data else "paste_clipboard", None)
        if fn is None:
            raise ValueError("this Cerys can't take pictures yet")
        if not data:
            return {"text": str(fn() or "")}
        if not isinstance(data, str) or len(data) > 34_000_000:
            raise ValueError("that picture is too big")
        try:
            return {"text": str(fn(base64.b64decode(data, validate=True)) or "")}
        except (binascii.Error, ValueError):
            raise ValueError("that isn't a picture") from None

    def complete(self, text: object) -> dict:
        """The menu for what they type: /commands, her skills and @files."""
        fn = getattr(self.session, "complete", None)
        rows = fn(text[-400:]) if fn is not None and isinstance(text, str) else []
        return {"items": [{"insert": str(r["insert"]), "back": int(r["back"]), "label": str(r["label"]), "hint": str(r.get("hint") or "")} for r in rows[:40]]}

    def busy(self) -> bool:
        return self._busy.locked() or bool(getattr(self.session, "busy", lambda: False)())

    # -- blocking hooks -------------------------------------------------
    def _request(self, kind: str, payload: dict, timeout: float) -> Any:
        req_id = secrets.token_hex(8)
        done = threading.Event()
        box: dict = {}
        event = {"type": kind, "id": req_id}
        event.update(payload)
        with self._pending_lock:
            self._pending[req_id] = (kind, done, box, dict(event))
        self.hub.publish(event)
        done.wait(timeout)
        with self._pending_lock:
            entry = self._pending.get(req_id)
            if entry is not None:
                # Timeout won the race: remove it and expire it, so a late tap is a harmless no-op.
                self._pending.pop(req_id, None)
                expired = True
            else:
                expired = not done.is_set()
        if expired:
            self.hub.publish({"type": kind, "id": req_id, "state": "expired"})
            return None
        return box.get("value")

    def confirm(self, question: str) -> bool | str:
        """The rail's human approval hook. Blocks the worker, not the server. "always" (for this session) only where the rail offers it."""
        always = bool(getattr(self._rail, "offer_always", False))
        value = self._request("approval",
                              {"question": str(question)[:MAX_TEXT], "always": always},
                              self._approval_timeout)
        return "always" if always and value == "always" else bool(value)

    def ask(self, prompt: str, *, secret: bool = False) -> str:
        """The session's one-line prompt hook."""
        value = self._request("prompt",
                              {"question": str(prompt)[:MAX_TEXT],
                               "secret": bool(secret)},
                              self._prompt_timeout)
        return str(value or "")

    def prompt(self, payload: Any) -> Any:
        """Structured ask_user hook: one prompt event the existing card renders.

        The question text already includes numbered choices; header/options/
        multi_select/free_form are additive fields for future cards. Returns
        None when the prompt timed out (desk reports the timeout to the model)."""
        if not isinstance(payload, dict):
            payload = {"question": str(payload or "")}
        question = str(payload.get("question") or payload.get("prompt") or "").strip()
        if not question:
            return ""
        options = []
        for item in (payload.get("options") or [])[:20]:
            text = str(item).strip()
            if text:
                options.append(text[:200])
        event = {
            "question": question[:MAX_TEXT],
            "secret": bool(payload.get("secret")),
            "header": str(payload.get("header") or "")[:80],
            "options": options,
            "multi_select": bool(payload.get("multi_select")),
            "free_form": bool(payload.get("free_form", True)),
        }
        try:
            timeout_s = float(payload.get("timeout_s") or 0)
        except (TypeError, ValueError):
            timeout_s = 0
        timeout = timeout_s if timeout_s > 0 else self._prompt_timeout
        timeout = max(1.0, min(3600.0, timeout))
        value = self._request("prompt", event, timeout)
        if value is None:
            return None
        return value if isinstance(value, (list, tuple)) else str(value)

    def resolve(self, kind: str, req_id: str, value: Any) -> bool:
        with self._pending_lock:
            entry = self._pending.get(req_id)
            if entry is None:
                return False                       # expired or already answered: harmless no-op
            pending_kind, done, box, _event = entry
            if pending_kind != kind:
                raise ValueError("wrong request kind")
            box["value"] = value
            done.set()
            self._pending.pop(req_id, None)
        return True

    def _abort_pending(self) -> None:
        """Unblock hooks waiting on a human when the session locks, closes or is cancelled."""
        with self._pending_lock:
            rows = list(self._pending.items())
            self._pending.clear()
            for req_id, (kind, done, box, _event) in rows:
                box["value"] = False if kind == "approval" else ""
                done.set()
        for req_id, (kind, _done, _box, _event) in rows:
            try:
                self.hub.publish({"type": kind, "id": req_id, "state": "expired"})
            except Exception:
                pass

    def attach_hooks(self, cerys_module: Any) -> None:
        """Wire the same hooks the Textual TUI uses."""
        self._rail = cerys_module.RAIL
        cerys_module.RAIL.confirm = self.confirm
        cerys_module.RAIL.prompt = self.prompt
        self.session.prompt_callback = self.ask
        self.session.question_callback = self.prompt

    def close(self) -> None:
        self._abort_pending()
        for step in (
            self.slots.close,
            self.care.close,
            self.running.close if self.running is not None else None,
            self.brain.close,
            self.thinktank.close,
            getattr(self.model, "clear", None),
            self.pty.close_all,
            self.clear_attachment_reads,
        ):
            if callable(step):
                try:
                    step()
                except Exception:
                    pass
        if self.attachments is not None:
            try:
                self.attachments.prune()
            except (OSError, ValueError):
                pass
        for addon in self.addons.values():
            try:
                addon.close()
            except Exception:
                pass
        close = getattr(self.session, "close", None)
        if close is not None:
            try:
                close()
            except Exception:
                pass


# ---------------------------------------------------------------------------
# Demo session: lets the gateway and tests run without Cerys's venv
# ---------------------------------------------------------------------------
class FakeSession:
    """A tiny deterministic session for the scaffold and the hermetic tests."""

    def __init__(self) -> None:
        self._listeners: list = []
        self.prompt_callback = None
        self.confirm = None                    # the host's approval hook (build_host), for "demo approval"
        self.think = "high"
        self.far = ""                          # the demo's model outside this computer, while one is active
        self._now: dict | None = None

    def reading(self) -> dict | None:
        return self._now

    def subscribe(self, listener) -> None:
        self._listeners.append(listener)

    def emit(self, event: dict) -> None:
        for listener in list(self._listeners):
            try:
                listener(event)
            except Exception:
                pass

    def send(self, text: str) -> str:
        self.emit({"type": "user", "text": text})
        if text == "demo approval" and self.confirm is not None:
            allowed = self.confirm("run a demo action that does nothing")
            self.emit({"type": "assistant_delta", "text": f"Demo answer: {'approved' if allowed else 'denied'}"})
            self.emit({"type": "done", "text": ""})
            return ""
        self.emit({"type": "turn_start", "seconds": 0, "tools": 0, "tokens": 0})
        if text == "demo words":
            code = "\n".join(f"line_{n} = {n}" for n in range(40))
            self.emit({"type": "assistant_delta", "text": "Set `speed` in **settings**. [chuckle]\n\n1. One\n   - nested `a[i]`\n\n```python\ndef f(a):\n    return a[0]  # <b>\n```\n\n"
                                                          f"```toml\n{code}\n```\n\n<img src=x onerror=window.bad=1>"})
            self.emit({"type": "attachment", "id": "0" * 32, "name": "books & more.csv", "kind": "Table (CSV)", "size": 1234, "path": "/tmp/books & more.csv"})
            self.emit({"type": "done", "text": "Words."})
            return ""
        if text == "demo reading":                   # a computer without a graphics card, before her first word
            for share, left in ((24, 6), (50, 4)):
                self._now = {"share": share / 100, "text": f"reading her instructions, about {share}%, about {left} minutes left"}
                time.sleep(1.5)
            self._now = None
            self.emit({"type": "assistant_delta", "text": "Read."})
            self.emit({"type": "done", "text": "Read."})
            return ""
        if text == "demo pictures":
            for ident, name in (("1" * 32, "index.html (desktop), 1280x800"), ("2" * 32, "index.html <b>(phone)</b>, 390x844")):
                self.emit({"type": "tool_call", "name": "look_at", "args": {"target": "index.html"}})
                self.emit({"type": "tool_result", "text": "Looked at index.html", "failed": False})
                self.emit({"type": "picture", "id": ident, "name": name, "width": 4, "height": 2})
            self.emit({"type": "assistant_delta", "text": "Both look right."})
            self.emit({"type": "done", "text": "Both look right."})
            return ""
        self.emit({"type": "assistant_delta", "text": "Cockpit scaffold. "})
        self.emit({"type": "tool_call", "name": "edit_file", "args": {"path": "demo.txt"}})
        self.emit({"type": "diff", "path": "demo.txt", "turn": 1,
                   "text": "--- a/demo.txt\n+++ b/demo.txt\n-old line\n+new line\n"})
        self.emit({"type": "tool_result", "text": "Edited demo.txt", "failed": False})
        self.emit({"type": "tool_call", "name": "read_file", "args": {"path": "README.md"}})
        self.emit({"type": "tool_result", "text": "1 | demo", "failed": False})
        self.emit({"type": "assistant_delta",
                   "text": "Start the real session with --session cerys."})
        self.emit({"type": "done", "text": "Cockpit scaffold."})
        return ""

    def command(self, line: str) -> bool:
        if not line.startswith("/"):
            return False
        self.emit({"type": "notice", "markup": f"demo command: {line}"})
        self.emit({"type": "done", "text": ""})
        return True

    def btw(self, question: str, *, context: str | None = None) -> str:
        answer = f"Side answer about: {question}"
        if context:
            answer += f" (context: {context[:120]})"
        self.emit({"type": "turn_start"})
        self.emit({"type": "assistant_delta", "text": answer})
        self.emit({"type": "done", "text": answer})
        return answer

    def picture(self, ident: str) -> str:
        if ident == "3" * 32:
            raise ValueError("that picture isn't kept any more")
        return "data:image/svg+xml," + ("%3Csvg xmlns='http://www.w3.org/2000/svg' width='1280' height='800'%3E%3Crect width='1280' height='800' fill='%23245'/%3E%3C/svg%3E" if ident[0] == "1"
                                        else "%3Csvg xmlns='http://www.w3.org/2000/svg' width='390' height='844'%3E%3Crect width='390' height='844' fill='%23542'/%3E%3C/svg%3E")

    def save_picture(self, _ident: str) -> str:
        return "/tmp/index.html.jpg"

    def paste_clipboard(self) -> str:
        return "[picture 1] "

    def complete(self, before: str) -> list[dict]:
        rows = [("/commit", "skill: a clean commit"), ("/compact", "summarize older turns now")] if before.startswith("/") else [("src/app.py", ""), ("src/", "folder")] if "@" in before else []
        word = before.rsplit("@", 1)[-1] if "@" in before else before
        return [{"insert": label if label[0] == "/" else f"@{label}", "back": len(word) + (label[0] != "/"), "label": label, "hint": hint} for label, hint in rows if word.lower() in label]

    def clear_btw(self) -> None:
        return None

    def set_think(self, level: str) -> None:
        self.think = level

    def push_snapshot(self) -> None:
        self.emit(self.snapshot())

    def snapshot(self) -> dict:
        return {
            "type": "snapshot", "mode": "chat", "model": self.far or "demo", "provider": "none",
            "local": not self.far, "think": self.think, "voice": False, "voice_speaking": False,
            "listening": False, "listen_mode": None, "busy": False,
            "workdir": str(launch_workdir() or Path.cwd()), "focus": "", "plan": "",
            "scratchpad": "", "edits": 0, "diff_scope": "",
            "context": {"used": 0, "limit": 65536, "budget": 36044,
                        "percent": 0.0, "compactions": 0},
            "stats": {"tool_calls": 0, "tokens": 0, "prompt_tokens": 0,
                      "completion_tokens": 0, "total_tokens": 0},
            "queued": [],
            "btw": {"active": False, "question": "", "text": "", "notices": []},
        }

    def busy(self) -> bool:
        return False

    def cancel(self) -> None:
        self.emit({"type": "notice", "markup": "cancel requested (demo)"})

    def next_mode(self) -> str:
        return "chat"

    def set_mode(self, mode: str) -> bool:
        return True

    def revert(self, path: str) -> bool:
        return False

    def revert_all(self) -> int:
        return 0

    def save_attachment(self, ident: str) -> str:
        return "/tmp/downloads/books & more.csv"

    def close(self) -> None:
        pass


# ---------------------------------------------------------------------------
# Real Cerys session (lazy, so --demo needs no venv)
# ---------------------------------------------------------------------------
class CerysSessionAdapter:
    """Constructs the one CerysSession and wires its blocking hooks."""

    def __init__(self) -> None:
        # CERYS_APP_DESK_DIR: another Cerys with the same session API (the brain's assistant/desk; run the
        # gateway with that Cerys's Python, CERYS_APP_PYTHON).
        cerys = ROOT / "assistant" / "desk"
        cerys_dir = Path(os.environ.get("CERYS_APP_DESK_DIR")
                         or (cerys if cerys.is_dir() else ROOT / "apps" / "cerys")).expanduser()
        if str(cerys_dir) not in sys.path:
            sys.path.insert(0, str(cerys_dir))
        import cerys as cerys_mod
        import session as session_mod
        workdir = launch_workdir()
        if workdir is not None:
            try:
                cerys_mod.set_workdir(str(workdir))
            except Exception:
                try:
                    os.chdir(workdir)
                except OSError:
                    pass
        self.cerys = cerys_mod
        self.session = session_mod.CerysSession(capture_console=True)

    def attach(self, host: SessionHost) -> None:
        host.attach_hooks(self.cerys)
        # The TUI scans the project before the first turn; do the same off the
        # request path so a large tree cannot delay login.  The scan only reads
        # local files and never leaves the working directory.
        threading.Thread(target=self._scan_project,
                         name="cerys-project-scan", daemon=True).start()

    def _scan_project(self) -> None:
        try:
            context = self.cerys.scan_project(".")
        except Exception:
            return
        try:
            self.session.project_context = context
            self.session.push_snapshot()
        except Exception:
            pass

    def close(self) -> None:
        try:
            self.session.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Command dispatch: one allowlist for HTTP and stdio
# ---------------------------------------------------------------------------
def module_surface_view() -> dict:
    """Safe module-tab metadata from the one registry.

    The UI gets labels, readiness and the install hint only.  Commands, working
    directories and headless entry points stay in the gateway/registry.
    """
    cockpit_labels = {
        "cerys": "Repl",
        "editor": "Editor",
        **{kind.tab: kind.label for kind in ADDONS.values()},
    }
    rows = []
    for surface in module_surfaces():
        native_editor = surface.id == "editor"
        rows.append({
            "id": surface.id,
            "label": cockpit_labels.get(surface.id, surface.label),
            "detail": "native editor" if native_editor else surface.detail,
            "ready": True if native_editor else bool(surface.ready),
            "hint": "" if native_editor else surface.hint,
            "headless": bool(surface.headless),
        })
    return {"available": True, "surfaces": rows}


# What the right-click "Delete…" can remove (owner). Each goes to its owner's own delete; every one needs
# confirm=True (the UI asks first). Runs, images, files, engagements and keys keep their own commands.
DELETABLE = frozenset().union(*(kind.deletes for kind in ADDONS.values())) | frozenset({
    "thinktank_run", "thinktank_idea", "thinktank_signal", "thinktank_prediction", "thinktank_council",
    "brain_board_entry",
    "repl_queued",
    "planner_note", "planner_event", "planner_task",
})


def dispatch_delete(host: "SessionHost", data: dict) -> dict:
    what = str(data.get("what") or "")
    if what not in DELETABLE:
        raise ValueError("that can't be deleted from here")
    if data.get("confirm") is not True:
        raise ValueError("deleting is destructive; confirmation required")
    module, _, item = what.partition("_")
    if module == "thinktank":
        return host.thinktank.delete(item, data.get("id"))
    for addon in host.addons.values():
        if what in addon.deletes:
            return addon.delete(what, data)
    if module == "repl":
        return host.unqueue(data.get("id"))
    if what == "planner_task":
        return host.tasks.delete(data.get("id"))
    if module == "planner":
        return (host.planner.delete_note if item == "note" else host.planner.delete_event)(data.get("id"))
    return host.brain.board_forget(data.get("id"), data.get("at"))


def dispatch_thinktank(tt: ThinkTankController, kind: str, data: dict) -> dict:
    """The Think Tank tab's typed commands (thinktank_control.py). Values are checked there."""
    if kind == "thinktank_overview":
        return tt.overview()
    if kind == "thinktank_council":
        return tt.council_page()
    if kind == "thinktank_council_get":
        return tt.council_get(data.get("id"))
    if kind == "thinktank_council_start":
        return tt.council_start(idea_id=data.get("idea_id"), motion=data.get("motion"),
                                constraint=data.get("constraint"), rounds=data.get("rounds"),
                                pragmatist=data.get("pragmatist"), run_id=data.get("run_id"))
    if kind == "thinktank_council_cmd":
        return tt.council_command(data.get("cmd"), data.get("to"), data.get("text"))
    if kind == "thinktank_council_settings_set":
        return tt.council_settings(data.get("council"))
    if kind == "thinktank_runs":
        return tt.runs()
    if kind == "thinktank_run":
        return tt.run(data.get("id"))
    if kind == "thinktank_ideas":
        return tt.ideas(data.get("run_id"))
    if kind == "thinktank_signals":
        return tt.signals()
    if kind == "thinktank_predictions":
        return tt.predictions()
    if kind == "thinktank_feedback":
        return tt.feedback(data.get("id"), data.get("rating"), data.get("notes"))
    if kind == "thinktank_start":
        return tt.start(data.get("industry"), data.get("ideas"))
    if kind == "thinktank_ask":
        return tt.ask(data.get("question"), data.get("kind"), data.get("limits"), data.get("about_app"), data.get("debate"))
    if kind == "thinktank_search":
        return tt.answer_search(data.get("id"), data.get("queries"))
    if kind == "thinktank_stop":
        return tt.stop()
    if kind == "thinktank_settings":
        return tt.settings()
    if kind == "thinktank_settings_set":
        return tt.save_settings(data.get("config"))
    if kind == "thinktank_key_set":
        return tt.set_key(data.get("name"), data.get("value"))
    if kind == "thinktank_test":
        return tt.test(data.get("provider"))
    raise UnknownCommand(kind)


def dispatch_model(model: ModelController, kind: str, data: dict) -> dict:
    """The Model dashboard's typed commands (model_control.py). Read-only; values checked there."""
    if kind == "model_connection":
        return model.connection()
    if kind == "model_connection_set":
        fields = {}
        for name in ("url", "prefix", "telemetry_credential_env", "metrics_credential_env"):
            if name in data:
                fields[name] = data.get(name)
        return model.connection_set(**fields)
    if kind == "model_key_set":
        return model.key_set(data.get("which") or data.get("name") or "telemetry",
                             data.get("value"))
    if kind == "model_key_clear":
        return model.key_clear(data.get("which") or data.get("name") or "telemetry")
    if kind == "model_snapshot":
        return model.snapshot()
    raise UnknownCommand(kind)


def dispatch_planner(planner: PlannerStore, kind: str, data: dict) -> dict:
    """The Planner's typed commands (shared/planner.py). Values are checked there.

    A locked store answers the reads with ``locked: true`` instead of an empty
    list, so the UI can never show an encrypted calendar as an empty one.
    """
    try:
        if kind == "planner_overview":
            return {**planner.overview(data.get("today")), "reminders": planner_remind.status()}
        if kind == "planner_events":
            return planner.events(data.get("start"), data.get("end"))
        if kind == "planner_notes":
            return planner.notes(data.get("query"))
    except PlannerLocked as exc:
        return {"locked": True, "error": str(exc)}
    if kind == "planner_reminders":
        for name in ("on", "titles"):
            if data.get(name) not in (None, True, False):
                raise ValueError(f"{name} is true or false")
        return {"reminders": planner_remind.configure(on=data.get("on"), titles=data.get("titles"))}
    if kind == "planner_note":
        return {"note": planner.note(data.get("id"))}
    if kind == "planner_note_save":
        return {"note": planner.save_note(
            data.get("id"), title=data.get("title"), body=data.get("body"),
            tags=data.get("tags"), pinned=data.get("pinned"), rev=data.get("rev"))}
    if kind == "planner_event_save":
        return {"event": planner.save_event(data.get("event"), data.get("id"),
                                             updated=data.get("updated"))}
    if kind == "planner_event_skip":
        return planner.skip_event(data.get("id"), data.get("day"))
    raise UnknownCommand(kind)


def dispatch_command(host: SessionHost, data: dict) -> dict:
    """Run one typed command and return a JSON-able result.

    This is the whole UI authority surface. It is shared by the loopback HTTP
    handler and the stdio transport, so the desktop and browser paths cannot
    drift. It never forwards a kernel RPC.
    """
    kind = str(data.get("type") or "")
    if kind == "input":
        host.input(str(data.get("text") or ""))
        return {"accepted": True}
    if kind == "cancel":
        host.cancel()
        return {"cancelled": True}
    if kind == "btw_ask":
        return host.ask_btw(data.get("question") or data.get("text") or "",
                            data.get("context"))
    if kind == "btw_clear":
        return host.clear_btw()
    if kind == "queue_send_now":
        return host.send_queued_now(data.get("id"))
    if kind == "queue_promote":
        return host.promote_queued(data.get("id"))
    if kind == "next_mode":
        return {"mode": host.next_mode()}
    if kind == "set_mode":
        mode = str(data.get("mode") or "")
        if not mode:
            raise ValueError("mode required")
        return {"changed": host.set_mode(mode)}
    if kind == "snapshot":
        return host.snapshot()
    if kind == "heartbeat":
        return host.heartbeat()
    if kind == "egress":
        try:
            days = int(data.get("days", 7))
        except (TypeError, ValueError):
            raise ValueError("days must be an integer")
        days = max(1, min(days, 90))
        try:
            summary = egress_ledger.summary(days=days)
        except (ValueError, OSError) as exc:
            return {"available": False, "error": str(exc), "count": 0,
                    "missed": egress_ledger.missed(days=days)}
        return summary
    if kind == "state_status":
        return host.state_status()
    if kind == "state_unlock":
        return host.unlock_state(data.get("password"))
    if kind == "revert":
        path = str(data.get("path") or "")
        if not path:
            raise ValueError("path required")
        return {"reverted": host.revert(path)}
    if kind == "revert_all":
        return {"reverted": host.revert_all()}
    if kind in ("attachment_save", "attachment_folder"):
        return host.made_file(data.get("id"), kind.removeprefix("attachment_"))
    if kind in ("picture", "picture_save", "picture_open"):
        return host.picture(data.get("id"), kind.removeprefix("picture").strip("_"))
    if kind == "paste_picture":
        return host.paste_picture(data.get("data"))
    if kind == "complete":
        return host.complete(data.get("text"))
    if kind == "approval":
        req = str(data.get("id") or "")
        if not req:
            raise ValueError("id required")
        resolved = host.resolve("approval", req, "always" if data.get("always") is True and data.get("allow") is True else data.get("allow") is True)
        return {"resolved": bool(resolved)}
    if kind == "prompt":
        req = str(data.get("id") or "")
        if not req:
            raise ValueError("id required")
        resolved = host.resolve("prompt", req, str(data.get("value") or ""))
        return {"resolved": bool(resolved)}
    if kind == "surfaces":
        return module_surface_view()
    if kind == "editor_info":
        return {"available": True, **host.editor_data().info()}
    if kind == "editor_tree":
        return host.editor_data().tree(data.get("path") or "")
    if kind == "editor_read":
        return host.editor_data().read(data.get("path") or "")
    if kind == "editor_write":
        text = data.get("text")
        if not isinstance(text, str):
            raise ValueError("text is required")
        # ``base`` is the ``rev`` the text started from ("" for a new file). A changed file is an answer, not an
        # error: the page asks what to do, and ``base: null`` then overwrites.
        try:
            return host.editor_data().write(data.get("path") or "", text, data.get("base"))
        except EditorConflict as exc:
            return {"conflict": str(exc)}
    if kind == "editor_mkdir":
        return host.editor_data().mkdir(data.get("path") or "")
    if kind == "editor_files":
        return host.editor_data().files()
    if kind == "editor_search":
        query = data.get("query")
        if not isinstance(query, str):
            raise ValueError("query is required")
        return host.editor_data().search(query, data.get("limit", 200))
    if kind == "editor_roots":
        return {"available": True, **host.editor_data().available_roots()}
    if kind == "editor_root_set":
        path = data.get("path")
        if not isinstance(path, str) or not path.strip():
            raise ValueError("a directory path is required")
        return host.set_editor_root(path)
    if kind == "editor_rename":
        path = data.get("path")
        to = data.get("to")
        if not isinstance(path, str) or not path.strip():
            raise ValueError("path is required")
        if not isinstance(to, str) or not to.strip():
            raise ValueError("destination is required")
        return host.editor_data().rename(path, to)
    if kind == "editor_delete":
        path = data.get("path")
        if not isinstance(path, str) or not path.strip():
            raise ValueError("path is required")
        return host.editor_data().delete(path, recursive=bool(data.get("recursive")))
    if kind == "upload":
        name = data.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError("attachment name is required")
        batch = data.get("batch")
        if batch is not None and not isinstance(batch, str):
            raise ValueError("batch must be a string")
        try:
            return host.upload(name, data.get("mime"), data.get("data"),
                               batch=batch)
        except AttachmentError as exc:
            raise ValueError(str(exc)) from exc
    if kind == "discard_upload":
        path = data.get("path")
        if not isinstance(path, str) or not path.strip():
            raise ValueError("attachment path is required")
        try:
            return host.discard_upload(path)
        except AttachmentError as exc:
            raise ValueError(str(exc)) from exc
    if kind == "pty_open":
        # The integrated terminal has one fixed surface. Older builds omitted
        # the field; defaulting to "editor" made them report "unknown
        # surface" even though the shell itself was available.
        return host.pty.open(str(data.get("surface") or "shell"),
                             cols=data.get("cols"), rows=data.get("rows"))
    if kind == "pty_input":
        return host.pty.input(str(data.get("id") or ""),
                              str(data.get("data") or ""))
    if kind == "pty_resize":
        return host.pty.resize(str(data.get("id") or ""),
                               data.get("cols"), data.get("rows"))
    if kind == "pty_close":
        return host.pty.close(str(data.get("id") or ""))
    if kind == "brain_state":
        return host.brain.state()
    if kind == "brain_watch":
        return host.brain.watch(bool(data.get("on")))
    if kind == "brain_voice":
        return host.brain.voice(str(data.get("action") or ""))
    if kind == "brain_voices":
        return host.brain.voices()
    if kind == "brain_voice_set":
        return host.brain.set_voice(data.get("voice"))
    if kind == "brain_confirm":
        return host.brain.confirm(data.get("id"), bool(data.get("allow")))
    if kind == "brain_board":
        return host.brain.board()
    if kind == "brain_board_save":
        return host.brain.board_save({k: data[k] for k in ("text", "strokes") if k in data})
    if kind == "brain_board_clear":
        return host.brain.board_clear(data.get("what"))
    if kind == "brain_board_send":
        return host.brain.board_send(data.get("text"), data.get("image"))
    if kind == "brain_prefs_set":
        return host.brain.prefs_set({k: data[k] for k in ("nudges", "return_min", "keywords", "barge") if k in data})
    if kind == "data_delete":
        return dispatch_delete(host, data)
    if kind.startswith("model_"):
        return dispatch_model(host.model, kind, data)
    if kind.startswith("thinktank_"):
        return dispatch_thinktank(host.thinktank, kind, data)
    if kind.startswith("planner_"):
        return dispatch_planner(host.planner, kind, data)
    if kind.startswith("slots_") and kind in ALLOWED_COMMANDS:
        return dispatch_slots(host.slots, kind, data)
    if kind.startswith("agents_") and kind in ALLOWED_COMMANDS:
        return dispatch_agents(host.agents, kind, data)
    if kind.startswith("tasks_") and kind in ALLOWED_COMMANDS:
        return dispatch_tasks(host.tasks, kind, data)
    if kind.startswith("skill") and kind in ALLOWED_COMMANDS:
        return dispatch_skills(host.skills, kind, data)
    if kind.startswith("mcp_") and kind in ALLOWED_COMMANDS:
        return dispatch_mcp(host.mcp, kind, data)
    if kind.startswith("freedom_") and kind in ALLOWED_COMMANDS:
        return dispatch_freedom(host.freedom, kind, data)
    if kind.startswith("telegram_") and kind in ALLOWED_COMMANDS:
        return dispatch_telegram(host.telegram, kind, data)
    if kind.startswith("care_") and kind in ALLOWED_COMMANDS:
        return dispatch_care(host.care, kind, data)
    if kind.startswith("settings_") and kind in ALLOWED_COMMANDS:
        return dispatch_settings(host.settings, kind, data)
    for addon in host.addons.values():
        if kind in addon.commands:
            return addon.dispatch(kind, data)
    raise UnknownCommand(kind)


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------
LOCK_WATCH_SECONDS = 15.0


class CockpitServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, address, gate: EntryGate, host: SessionHost,
                 ui_dir: Path, *, quiet: bool = False,
                 dev_origins: list[str] | tuple[str, ...] | None = None):
        self.gate = gate
        self.host = host
        self.hub = host.hub
        self.ui_dir = Path(ui_dir)
        self.quiet = quiet
        self.allowed_origins: set[str] = set()
        self._streams = threading.BoundedSemaphore(MAX_STREAMS)
        self._watch_stop = threading.Event()
        self._seen_session = False
        super().__init__(address, Handler)
        hostname, port = self.server_address[:2]
        self.allowed_origins = {
            f"http://{hostname}:{port}",
            f"http://localhost:{port}",
        }
        self.allowed_origins.update(str(origin).rstrip("/")
                                    for origin in (dev_origins or []))
        threading.Thread(target=self._watch_lock, name="cockpit-lock-watch", daemon=True).start()

    def _watch_lock(self) -> None:
        """Lock the state key and close PTYs when the session expires even with no open SSE stream."""
        while not self._watch_stop.wait(LOCK_WATCH_SECONDS):
            try:
                session = self.gate.check_session(touch=False)
                if session is not None:
                    self.host.note_session(session)
                    self.host.locked = False
                    self._seen_session = True
                    continue
            except Exception:  # unreadable state counts as locked
                session = None
            if self._seen_session and not self.host.locked:
                try:
                    self.host.lapse()
                    self.hub.publish({"type": "locked"})
                except Exception:
                    pass
                self.host.locked = True
            self._seen_session = False

    def server_close(self) -> None:
        self._watch_stop.set()
        try:
            super().server_close()
        finally:
            pass


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    _body_read: Any = None
    server_version = "cerys-cockpit"
    sys_version = ""
    server: CockpitServer

    # -- logging / broken pipes -----------------------------------------
    def log_message(self, fmt: str, *args) -> None:
        if not self.server.quiet:
            sys.stderr.write("cockpit: " + (fmt % args) + "\n")

    def handle(self) -> None:
        """A browser closing an SSE tab is normal; don't print a traceback."""
        try:
            super().handle()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    # -- small helpers --------------------------------------------------
    def _json(self, code: int, obj: dict, *, headers: dict | None = None) -> None:
        body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if (self.headers.get("Content-Length") or "0") != "0" and self._body_read is not self.headers:
            # An unread request body would become the start of the next request on this connection.
            self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict:
        try:
            length = int(self.headers.get("Content-Length", "0") or 0)
        except ValueError as exc:
            self.close_connection = True
            raise ValueError("bad content length") from exc
        if length <= 0:
            raise ValueError("empty body")
        if length > MAX_BODY:
            self.close_connection = True
            raise ValueError("body too large")
        raw = self.rfile.read(length)
        self._body_read = self.headers         # a new object for every request
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("bad json") from exc
        if not isinstance(data, dict):
            raise ValueError("bad json")
        return data

    # -- host / origin / auth -------------------------------------------
    def _hostname(self) -> str:
        host = self.headers.get("Host", "")
        if not host:
            return ""
        if host.startswith("["):
            return host.split("]", 1)[0] + "]"
        return host.rsplit(":", 1)[0]

    def _host_ok(self) -> bool:
        return self._hostname() in ("127.0.0.1", "localhost")

    def _bearer_token(self) -> str:
        auth = self.headers.get("Authorization", "")
        if auth.startswith("Bearer "):
            return auth[7:].strip()
        return ""

    def _cookie_token(self) -> str:
        raw = self.headers.get("Cookie")
        if not raw:
            return ""
        cookie = SimpleCookie()
        try:
            cookie.load(raw)
        except Exception:
            return ""
        morsel = cookie.get(COOKIE)
        return morsel.value if morsel else ""

    def _session(self, *, touch: bool = True):
        token = self._bearer_token() or self._cookie_token()
        if not token:
            return None
        try:
            session = self.server.gate.check_session(touch=touch)
        except Exception:
            return None
        if session is None:
            return None
        if not hmac.compare_digest(session.token, token):
            return None
        self.server.host.note_session(session)
        return session

    def _origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        if origin is not None:
            return origin in self.server.allowed_origins
        # Same-origin POSTs in some browsers omit Origin. A bearer token alone is not proof of a browser
        # origin: a local service that received the host-scoped cookie can replay it as a header.
        return self.headers.get("Sec-Fetch-Site") == "same-origin"

    def _require(self, *, csrf: bool = True):
        if not self._host_ok():
            self._json(HTTPStatus.FORBIDDEN, {"error": "bad host"})
            return None
        session = self._session()
        if session is None:
            self._json(HTTPStatus.UNAUTHORIZED, {"error": "locked"})
            return None
        if csrf and not self._origin_ok():
            self._json(HTTPStatus.FORBIDDEN, {"error": "bad origin"})
            return None
        return session

    # -- static ---------------------------------------------------------
    def _serve_path(self, path: Path, ctype: str, *, csp: bool = False) -> None:
        data = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("X-Frame-Options", "DENY")
        if csp:
            self.send_header("Content-Security-Policy", CSP)
        self.end_headers()
        self.wfile.write(data)

    def _serve_static(self, request_path: str) -> None:
        base = self.server.ui_dir.resolve()
        rel = "index.html" if request_path == "/" else request_path.lstrip("/")
        target = (base / rel).resolve()
        try:
            target.relative_to(base)
        except ValueError:
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        if not target.is_file():
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        ctype = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        if target.suffix == ".js":
            ctype = "text/javascript; charset=utf-8"
        elif target.suffix == ".css":
            ctype = "text/css; charset=utf-8"
        elif target.suffix == ".html":
            ctype = "text/html; charset=utf-8"
        self._serve_path(target, ctype, csp=target.suffix == ".html")

    # -- SSE ------------------------------------------------------------
    def _sse(self, event: dict) -> None:
        data = json.dumps(event, separators=(",", ":"))
        self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
        self.wfile.flush()

    def _events(self) -> None:
        if not self._host_ok():
            self._json(HTTPStatus.FORBIDDEN, {"error": "bad host"})
            return
        session = self._session()
        if session is None:
            self._json(HTTPStatus.UNAUTHORIZED, {"error": "locked"})
            return
        origin = self.headers.get("Origin")
        if self.headers.get("Sec-Fetch-Site") == "cross-site" or (origin is not None and origin not in self.server.allowed_origins):
            self._json(HTTPStatus.FORBIDDEN, {"error": "cross-site"})
            return
        token = session.token
        if not self.server._streams.acquire(blocking=False):
            self._json(HTTPStatus.TOO_MANY_REQUESTS, {"error": "too many streams"})
            return
        q = self.server.hub.subscribe()
        try:
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "keep-alive")
            self.send_header("X-Accel-Buffering", "no")
            self.end_headers()
            self.wfile.flush()
            self._sse({"type": "hello", "username": session.username})
            try:
                self._sse(self.server.host.snapshot())
            except Exception:
                pass
            checked = time.monotonic()
            while True:
                try:
                    event = q.get(timeout=15)
                except queue.Empty:
                    event = None
                # Also between events: a busy stream must not outlive the session, and a stale stream
                # from an old session must not receive events for a new one.
                if event is None or time.monotonic() - checked >= 15:
                    checked = time.monotonic()
                    live = self.server.gate.check_session(touch=False)
                    if live is not None and hmac.compare_digest(live.token, token):
                        self.server.host.note_session(live)
                    elif live is not None:
                        self._sse({"type": "locked"})
                        break
                    else:
                        if not self.server.host.locked:
                            self.server.host.lapse()
                        self._sse({"type": "locked"})
                        break
                if event is None:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    continue
                self._sse(event)
                if event.get("type") == "locked":
                    break
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.server.hub.unsubscribe(q)
            self.server._streams.release()
            self.close_connection = True

    # -- GET ------------------------------------------------------------
    def do_GET(self) -> None:
        path = urlsplit(self.path).path
        if path == "/api/status":
            if not self._host_ok():
                self._json(HTTPStatus.FORBIDDEN, {"error": "bad host"})
                return
            session = self._session()
            if session is None:
                self._json(HTTPStatus.UNAUTHORIZED, {"error": "locked"})
                return
            self._json(HTTPStatus.OK, {
                "username": session.username,
                "expires_at": session.expires_at,
                "unlocked": True,
            })
            return
        if path == "/api/snapshot":
            if self._require(csrf=False) is None:
                return
            self._json(HTTPStatus.OK, self.server.host.snapshot())
            return
        if path == "/api/events":
            self._events()
            return
        if path.startswith("/api/"):
            self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})
            return
        self._serve_static(path)

    # -- POST -----------------------------------------------------------
    def _login(self) -> None:
        if not self._origin_ok():
            self._json(HTTPStatus.FORBIDDEN, {"error": "bad origin"})
            return
        try:
            data = self._read_json()
        except ValueError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        password = data.get("password")
        if not isinstance(password, str) or not password:
            self._json(HTTPStatus.BAD_REQUEST, {"error": "password required"})
            return
        try:
            if not self.server.gate.has_credential():
                self._json(HTTPStatus.CONFLICT, {
                    "error": "no local login; run: bin/cerys-desktop auth set-password",
                })
                return
        except AuthError as exc:
            self._json(HTTPStatus.CONFLICT, {"error": str(exc)})
            return
        try:
            session = self.server.gate.verify(password)
        except AuthError as exc:
            headers = ({"Retry-After": str(int(exc.retry_after))}
                       if exc.retry_after > 0 else None)
            self._json(HTTPStatus.UNAUTHORIZED, {"error": str(exc)},
                       headers=headers)
            return
        state = self.server.host.open_state(password)
        max_age = max(1, int(session.expires_at - time.time()))
        cookie = (f"{COOKIE}={session.token}; HttpOnly; SameSite=Strict; "
                  f"Path=/api; Max-Age={max_age}")
        self._json(HTTPStatus.OK, {
            "username": session.username,
            "expires_at": session.expires_at,
            "state": state,
        }, headers={"Set-Cookie": cookie})

    def _command(self) -> None:
        try:
            data = self._read_json()
        except ValueError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        kind = str(data.get("type") or "")
        try:
            result = dispatch_command(self.server.host, data)
        except Busy as exc:
            self._json(HTTPStatus.CONFLICT, {"error": str(exc)})
            return
        except KeyError:
            self._json(HTTPStatus.NOT_FOUND,
                       {"error": "not found or expired"})
            return
        except UnknownCommand:
            self._json(HTTPStatus.BAD_REQUEST, {
                "error": "unknown command",
                "allowed": sorted(ALLOWED_COMMANDS),
            })
            return
        except ValueError as exc:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
            return
        except Exception as exc:                       # keep the client unblocked
            if not self.server.quiet:
                sys.stderr.write(f"cockpit: command failed: {exc}\n")
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR,
                       {"error": "command failed"})
            return
        status = (HTTPStatus.ACCEPTED if kind == "input" else HTTPStatus.OK)
        self._json(status, result)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if not self._host_ok():
            self._json(HTTPStatus.FORBIDDEN, {"error": "bad host"})
            return
        if path == "/api/login":
            self._login()
            return
        if self._require() is None:
            return
        if path == "/api/lock":
            try:
                auto = self._read_json().get("auto") is True
            except ValueError:
                auto = False
            self.server.host.lock(auto=auto)
            self.server.hub.publish({"type": "locked"})
            self._json(HTTPStatus.OK, {"locked": True})
            return
        if path == "/api/command":
            self._command()
            return
        self._json(HTTPStatus.NOT_FOUND, {"error": "not found"})

    def do_OPTIONS(self) -> None:
        self._json(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "no CORS"})

    def do_PUT(self) -> None:
        self._json(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "method not allowed"})

    def do_DELETE(self) -> None:
        self._json(HTTPStatus.METHOD_NOT_ALLOWED, {"error": "method not allowed"})


# ---------------------------------------------------------------------------
# Construction / entry point
# ---------------------------------------------------------------------------
def default_ui_dir() -> Path:
    """Prefer the built Svelte app; fall back to the plain dev page."""
    ui = Path(__file__).parent / "ui"
    dist = ui / "dist"
    if (dist / "index.html").is_file():
        return dist
    return ui / "dev"


def build_host(*, gate: EntryGate | None = None, session: Any | None = None,
               demo: bool = False,
               editor: EditorData | None = None,
               addons: dict[str, CockpitAddon] | None = None,
               attachments: AttachmentStore | None = None,
               model: ModelController | None = None):
    """Build the session host without opening a socket (HTTP or stdio)."""
    gate = gate or EntryGate()
    hub = EventHub()
    adapter: CerysSessionAdapter | None = None
    if session is None:
        if demo:
            session = FakeSession()
        else:
            adapter = CerysSessionAdapter()
            session = adapter.session
    host = SessionHost(session, hub, gate, editor=editor,
                       addons=addons,
                       attachments=attachments,
                       brain=BrainController(hub, demo=demo or isinstance(session, FakeSession)),
                       thinktank=ThinkTankController(hub, demo=demo or isinstance(session, FakeSession)),
                       model=model or ModelController())
    if not demo and not isinstance(session, FakeSession):      # a demo must not speak for the real one
        host.running = RunningFile(host)
        host.running.start()
    if adapter is not None:
        adapter.attach(host)
    elif isinstance(session, FakeSession):
        session.confirm = host.confirm
    return gate, host, adapter


def build_server(*, gate: EntryGate | None = None, session: Any | None = None,
                 host_addr: str = "127.0.0.1", port: int = 0,
                 ui_dir: Path | None = None, quiet: bool = False,
                 demo: bool = False,
                 editor: EditorData | None = None,
                 addons: dict[str, CockpitAddon] | None = None,
                 attachments: AttachmentStore | None = None,
                 model: ModelController | None = None,
                 dev_origins: list[str] | tuple[str, ...] | None = None):
    """Build a server without serving it. Tests and ``main`` both use this."""
    if host_addr not in ("127.0.0.1", "localhost"):
        raise ValueError("the cockpit gateway only binds loopback")
    gate, host, adapter = build_host(
        gate=gate, session=session, demo=demo,
        editor=editor, addons=addons,
        attachments=attachments, model=model)
    server = CockpitServer(
        (host_addr, port), gate, host,
        ui_dir or default_ui_dir(),
        quiet=quiet, dev_origins=dev_origins,
    )
    return server, adapter


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cerys-cockpit")
    parser.add_argument("--port", type=int, default=0,
                        help="loopback port (0 picks a free one)")
    parser.add_argument("--demo", action="store_true",
                        help="use the deterministic fake session")
    parser.add_argument("--session", choices=("demo", "cerys"), default=None)
    parser.add_argument("--ui-dir", type=Path, default=None)
    parser.add_argument("--dev-origin", action="append", default=[],
                        help="extra loopback origin for the Vite dev server")
    parser.add_argument("--quiet", action="store_true")
    parser.add_argument("--no-open", action="store_true")
    args = parser.parse_args(argv)

    demo = args.demo or args.session == "demo"
    server, adapter = build_server(port=args.port, ui_dir=args.ui_dir,
                                   quiet=args.quiet, demo=demo,
                                   dev_origins=args.dev_origin)
    hostname, port = server.server_address[:2]
    url = f"http://{hostname}:{port}/"
    print(f"cockpit: {url}", file=sys.stderr)
    if ADDONS:
        print(f"cockpit: add-ons: {', '.join(ADDONS)}", file=sys.stderr)
    try:
        has_credential = server.gate.has_credential()
    except AuthError as exc:
        print(f"cockpit: {exc}", file=sys.stderr)
        has_credential = True
    if not has_credential:
        print("cockpit: no local login yet; run: bin/cerys-desktop auth set-password",
              file=sys.stderr)
    if not args.no_open:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        server.host.close()
        if adapter is not None:
            adapter.close()
    return 0


__all__ = [
    "ALLOWED_COMMANDS", "CerysSessionAdapter", "Busy", "CockpitServer",
    "EventHub", "FakeSession", "Handler", "SessionHost", "build_server", "main",
]


if __name__ == "__main__":                        # pragma: no cover
    raise SystemExit(main())
