"""Newline-delimited JSON transport for the packaged cockpit (ADR-0020).

The Tauri shell spawns this module and talks over stdin/stdout. There is no
HTTP listener in desktop mode. The command surface is exactly
``gateway.dispatch_command`` plus ``status``, ``login``, ``lock`` and ``quit``;
the webview never sees a kernel RPC method.

Protocol, one JSON object per line:

  stdin   {"cid": "...", "type": "login", "password": "..."}
          {"cid": "...", "type": "pty_input", "id": "<session>", "data": "ls\\r"}
  stdout  {"type": "result", "cid": "...", "id": "...", "ok": true, "result": {...}}
          {"type": "error",  "cid": "...", "id": "...", "ok": false, "error": "..."}
          {"type": "event",  "event": {"type": "assistant_delta", ...}}
          {"type": "hello",  "username": "owner"}

``cid`` is the client's correlation id and is echoed on the result (also as
``id``, for older clients).  ``id`` inside a command belongs to the command: a
PTY session, an approval/prompt request, an entity, a dossier, an engagement.
A client must never put its correlation id in ``id``; doing so replaced the
terminal session id with a random UUID, so every keystroke, approval and
dossier open failed with "not found or expired" in the desktop shell only.
Requests that carry no ``cid`` still correlate on ``id`` (the hermetic tests).

Commands other than the PTY/auth set run on a small worker pool, like the
threaded HTTP gateway, so a slow read (a live API-key check, a large
workspace) cannot stall terminal keystrokes.  PTY commands stay on the reader
thread so keystrokes reach the shell in order.

The login password never leaves stdin, is never logged and is not written to
argv or the environment.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

try:  # script mode: python3 apps/cockpit/stdio.py
    from gateway import ADDONS, Busy, UnknownCommand, build_host, dispatch_command
except ImportError:  # package mode: apps.cockpit.stdio
    from .gateway import ADDONS, Busy, UnknownCommand, build_host, dispatch_command


class Writer:
    """Serialize writes so an event and a result cannot interleave."""

    def __init__(self, stream=None) -> None:
        self._lock = threading.Lock()
        self._stream = stream if stream is not None else sys.stdout
        self.closed = False

    def send(self, payload: dict[str, Any]) -> None:
        line = json.dumps(payload, separators=(",", ":"), default=str)
        with self._lock:
            if self.closed:
                return
            try:
                self._stream.write(line + "\n")
                self._stream.flush()
            except (BrokenPipeError, OSError):
                self.closed = True

    def result(self, req_id: Any, result: Any) -> None:
        self.send({"type": "result", "cid": req_id, "id": req_id, "ok": True,
                   "result": result})

    def error(self, req_id: Any, message: str) -> None:
        self.send({"type": "error", "cid": req_id, "id": req_id, "ok": False,
                   "error": str(message)})


def claim_protocol_stdout():
    """Take stdout for the JSON protocol alone; throw the rest of fd 1 away.

    Cerys's terminal rail, stray ``print()`` calls and child processes all
    write to fd 1.  On the shared pipe they glue text onto the front of JSON
    lines, which the desktop shell then drops as unparseable.  The protocol
    keeps a private duplicate of the pipe.  Everything else is a second copy
    of the conversation and goes to /dev/null: stderr is ``cockpit.log`` in a
    debug build, and private content must not reach a log (ADR-0028).  Real
    diagnostics are written to stderr and still arrive there.
    """
    sys.stdout.flush()
    proto_fd = os.dup(1)
    null = os.open(os.devnull, os.O_WRONLY)
    os.dup2(null, 1)
    os.close(null)
    return os.fdopen(proto_fd, "w", encoding="utf-8", buffering=1)


# Keystrokes must reach the shell in the order they were typed, so the PTY
# commands run on the reader thread; everything else goes to the pool.
# Runs that go on during an auto-lock. What they find is private, so it stays here until the next login, when each page asks.
RUN_EVENTS = frozenset({"thinktank_event", "thinktank_council"}).union(*(kind.events for kind in ADDONS.values()))
INLINE_COMMANDS = frozenset({"pty_open", "pty_input", "pty_resize", "pty_close"})
WORKERS = 4
LOCK_WATCH_SECONDS = 15.0


def correlation_id(data: dict) -> Any:
    """The client's correlation id: ``cid``, else ``id`` (older clients)."""
    cid = data.get("cid")
    return cid if cid is not None else data.get("id")


def run_command(writer: Writer, host, data: dict, req_id: Any) -> None:
    kind = str(data.get("type") or "")
    try:
        payload = dispatch_command(host, data)
    except Busy as exc:
        writer.error(req_id, str(exc))
    except UnknownCommand:
        writer.error(req_id, f"unknown command: {kind}")
    except KeyError:
        writer.error(req_id, "not found or expired")
    except ValueError as exc:
        writer.error(req_id, str(exc))
    except Exception as exc:  # noqa: BLE001 - keep the shell responsive
        sys.stderr.write(
            f"cockpit stdio: command failed: {type(exc).__name__}\n")
        writer.error(req_id, "command failed")
    else:
        writer.result(req_id, payload)


def run(demo: bool = False) -> int:
    # Start in the folder `cerys-app` was launched from (the launcher sets
    # CERYS_APP_WORKDIR). The desktop shell may otherwise spawn us from the repo.
    launch = (os.environ.get("CERYS_APP_WORKDIR") or "").strip()
    if launch:
        try:
            target = Path(launch).expanduser().resolve()
            if target.is_dir():
                os.chdir(target)
        except OSError:
            pass
    writer = Writer(claim_protocol_stdout())
    gate, host, adapter = build_host(demo=demo)
    events = host.hub.subscribe()
    pool = ThreadPoolExecutor(max_workers=WORKERS,
                              thread_name_prefix="cockpit-cmd")
    stop = threading.Event()
    # Set while the webview holds a session we vouched for.  A lapse (idle or
    # absolute timeout) then tears down terminals and scans like a real lock.
    unlocked = threading.Event()
    lapse_lock = threading.Lock()

    def pump() -> None:
        # One pipe for the life of the process.  This loop used to stop at the
        # first "locked" event, so after lock -> login nothing streamed again:
        # no terminal output, no Cerys deltas, no scan events.
        while not writer.closed:
            try:
                event = events.get(timeout=0.5)
            except queue.Empty:
                if stop.is_set():
                    return
                continue
            if event.get("type") in RUN_EVENTS and not unlocked.is_set():
                continue
            writer.send({"type": "event", "event": event})

    def lapse() -> None:
        with lapse_lock:
            if not unlocked.is_set():
                return
            unlocked.clear()
        host.lapse()
        host.hub.publish({"type": "locked"})

    def watch() -> None:
        while not stop.wait(LOCK_WATCH_SECONDS):
            if not unlocked.is_set():
                continue
            try:
                session = gate.check_session(touch=False)
                alive = session is not None
                if alive:
                    host.note_session(session)
            except Exception:  # noqa: BLE001 - unreadable state is a lock
                alive = False
            if not alive:
                lapse()

    threading.Thread(target=pump, name="cockpit-events", daemon=True).start()
    threading.Thread(target=watch, name="cockpit-lock-watch", daemon=True).start()

    try:
        for raw in sys.stdin:
            raw = raw.strip()
            if not raw:
                continue
            try:
                data = json.loads(raw)
            except (UnicodeDecodeError, json.JSONDecodeError):
                writer.error(None, "bad json")
                continue
            if not isinstance(data, dict):
                writer.error(None, "expected a JSON object")
                continue
            req_id = correlation_id(data)
            kind = str(data.get("type") or "")

            if kind == "status":
                session = gate.check_session(touch=False)
                if session is not None:
                    host.note_session(session)
                    if not unlocked.is_set():
                        host.start_kernel()
                    unlocked.set()
                writer.result(req_id, {
                    "unlocked": session is not None,
                    "username": session.username if session else "",
                })
                continue

            if kind == "login":
                password = data.get("password")
                if not isinstance(password, str) or not password:
                    writer.error(req_id, "password required")
                    continue
                try:
                    session = gate.verify(password)
                except Exception as exc:  # AuthError or a storage problem
                    writer.error(req_id, str(exc))
                    continue
                state = host.open_state(password)
                host.note_session(session)
                unlocked.set()
                writer.result(req_id, {"username": session.username,
                                       "expires_at": session.expires_at,
                                       "state": state})
                writer.send({"type": "hello", "username": session.username})
                writer.send({"type": "event", "event": host.snapshot()})
                continue

            if kind == "quit":
                writer.result(req_id, {"quitting": True})
                break

            session = gate.check_session()
            if session is None:
                lapse()
                writer.error(req_id, "locked")
                continue
            host.note_session(session)

            if kind == "lock":
                with lapse_lock:
                    unlocked.clear()
                host.lock(auto=data.get("auto") is True)
                host.hub.publish({"type": "locked"})
                writer.result(req_id, {"locked": True})
                continue

            if kind in INLINE_COMMANDS:
                run_command(writer, host, data, req_id)
            else:
                pool.submit(run_command, writer, host, data, req_id)
    finally:
        stop.set()
        pool.shutdown(wait=False, cancel_futures=True)
        writer.closed = True
        host.hub.unsubscribe(events)
        host.close()
        if adapter is not None:
            adapter.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cerys-cockpit-stdio")
    parser.add_argument("--demo", action="store_true",
                        help="use the deterministic fake session")
    parser.add_argument("--session", choices=("demo", "cerys"), default=None)
    args = parser.parse_args(argv)
    return run(demo=args.demo or args.session == "demo")


if __name__ == "__main__":                        # pragma: no cover
    raise SystemExit(main())
