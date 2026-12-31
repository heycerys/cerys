"""A local PTY for the integrated editor terminal.

The webview cannot pass a command: the gateway opens exactly one fixed surface,
``shell``, which runs the user's ``$SHELL`` at the editor root.  Output is
forwarded as base64 chunks on the existing event hub; input and resize are
typed commands on the existing allowlist.  The shell is intentionally a real
local shell (like VS Code's terminal); it is not an app-module surface and it is
killed when the cockpit locks or closes.

The child is a tiny Python helper: it claims the PTY slave as its controlling
terminal (``TIOCSCTTY``) and then execs the shell.  Fish exits with
``tcgetpgrp failed`` without that step; a bare ``subprocess`` PTY is not a
controlling terminal.  Using a helper avoids ``pty.fork``/``preexec_fn`` in the
threaded gateway.

The generic ``PtyHost`` still accepts a resolver so tests and other surfaces can
inject a synthetic command; the production host only allows ``shell``.
"""

from __future__ import annotations

import base64
import os
import secrets
import select
import shutil
import signal
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

try:  # POSIX PTY; Windows ConPTY is a planned backend, not a silent fallback.
    import fcntl
    import pty
    import termios
    _POSIX_PTY = True
except ImportError:  # pragma: no cover - exercised on Windows
    fcntl = None
    pty = None
    termios = None
    _POSIX_PTY = False
from typing import Callable

from shared.surfaces import Surface, get_surface

DEFAULT_ALLOWED = frozenset({"shell"})
MAX_INPUT = 16 * 1024
MAX_COLS = 500
MAX_ROWS = 300
MAX_SESSIONS = 2
READ_CHUNK = 8192
CLOSE_GRACE = 2.0  # seconds a hung-up shell gets before SIGKILL
WRITE_TIMEOUT = 2.0  # seconds one input may wait for room in the tty queue

_TTY_HELPER = (
    "import fcntl, os, sys, termios\n"
    "try:\n"
    "    fcntl.ioctl(0, termios.TIOCSCTTY, 0)\n"
    "except OSError:\n"
    "    pass\n"
    "try:\n"
    "    os.execvpe(sys.argv[1], sys.argv[1:], os.environ)\n"
    "except OSError as exc:\n"
    "    os.write(2, ('shell failed to start: %s\\r\\n' % exc).encode())\n"
    "    os._exit(127)\n"
)


def _executable(path: str | None) -> bool:
    if not path:
        return False
    try:
        candidate = Path(path).expanduser()
    except (OSError, ValueError):
        return False
    return candidate.is_file() and os.access(candidate, os.X_OK)


def shell_surface(cwd: Path | str) -> Surface:
    """The integrated local shell used by the editor terminal.

    Discovery is deliberately platform/distro neutral: honour ``$SHELL`` only
    when it points at an executable, then fall through to PATH-discovered
    ``bash``/``sh`` and finally ``/bin/sh``.  A stale ``$SHELL`` (common after
    a distro migration) must not make a visible terminal look "not found".
    """
    candidates = [
        os.environ.get("SHELL"),
        shutil.which("bash"),
        shutil.which("sh"),
        "/bin/sh",
    ]
    shell = next((item for item in candidates if _executable(item)), "")
    available = bool(shell) and _POSIX_PTY
    if not _POSIX_PTY:
        hint = ("the integrated terminal needs a POSIX PTY "
                "(the Windows ConPTY backend is planned)")
    elif not shell:
        hint = "no POSIX shell found; set SHELL or install bash/sh"
    else:
        hint = ""
    return Surface(
        id="shell",
        label="Terminal",
        detail="local shell",
        cmd=(shell, "-i") if shell else (),
        cwd=Path(cwd),
        ready=available,
        hint=hint,
    )


class PtyUnavailable(ValueError):
    """The requested surface cannot be opened as a terminal pane."""


def _clamp(value: object, low: int, high: int, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, number))


def _signal_group(process: subprocess.Popen, sig: int) -> None:
    """Signal the shell's process group (the shell leads its own session)."""
    if process.poll() is not None:
        return  # reaped: the pid may already belong to someone else
    try:
        os.killpg(process.pid, sig)
    except (ProcessLookupError, PermissionError):
        pass
    except OSError:
        try:
            process.send_signal(sig)
        except OSError:
            pass


def _winsize(fd: int, rows: int, cols: int) -> None:
    if not _POSIX_PTY:
        return
    try:
        fcntl.ioctl(fd, termios.TIOCSWINSZ,
                    struct.pack("HHHH", rows, cols, 0, 0))
    except OSError:
        pass


class _Session:
    def __init__(self, session_id: str, surface: Surface, master: int,
                 process: subprocess.Popen):
        self.id = session_id
        self.surface = surface
        self.master = master
        self.process = process
        self.cols = 80
        self.rows = 24
        self._closed = False
        self._lock = threading.Lock()
        self._input_lock = threading.Lock()
        # Some interactive shells run a startup animation (fastfetch, an
        # Oh-My-Posh splash, a banner) that treats *any* key as "dismiss" and
        # swallows the bytes already queued.  The first human input therefore
        # gets one harmless Ctrl-U (kill-line, a no-op on an empty prompt)
        # first, so the animation consumes that instead of the first word.
        self._needs_startup_guard = True
        self._output_seen = False

    def write(self, text: str) -> None:
        """Write all of ``text`` or fail within WRITE_TIMEOUT.

        The master is non-blocking: the tty input queue is only a few KiB, and
        a blocking write into a program that is not reading (a large paste
        while ``sleep`` runs) used to hang forever while holding this lock,
        which in the desktop shell froze every other command too.
        """
        data = str(text).encode("utf-8", "replace")
        if len(data) > MAX_INPUT:
            raise ValueError("terminal input too large")
        deadline = time.monotonic() + WRITE_TIMEOUT
        with self._lock:
            if self._closed:
                raise KeyError("terminal session is closed")
            view = memoryview(data)
            while view:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ValueError("the terminal is not reading input; "
                                     "part of it was not sent")
                try:
                    _, ready, _ = select.select([], [self.master], [],
                                                remaining)
                except (OSError, ValueError) as exc:
                    raise KeyError("terminal session is closed") from exc
                if not ready:
                    continue
                try:
                    written = os.write(self.master, view)
                except BlockingIOError:
                    continue
                except OSError as exc:
                    raise KeyError("terminal session is closed") from exc
                view = view[written:]

    def resize(self, cols: object, rows: object) -> tuple[int, int]:
        self.cols = _clamp(cols, 2, MAX_COLS, self.cols)
        self.rows = _clamp(rows, 2, MAX_ROWS, self.rows)
        with self._lock:
            if self._closed:
                raise KeyError("terminal session is closed")
            _winsize(self.master, self.rows, self.cols)
        return self.cols, self.rows

    def close(self) -> None:
        """Hang up the terminal, then make sure the shell and its jobs are gone.

        SIGTERM is not enough: an interactive bash/sh ignores it by design (so
        ``kill 0`` cannot kill the shell), which left the old shell running
        after Restart and after a lock.  A real terminal closes with a hangup;
        SIGHUP goes to the whole group (``start_new_session`` makes the shell
        the group leader), and anything that survives the grace period is
        killed.
        """
        with self._lock:
            if self._closed:
                return
            self._closed = True
        _signal_group(self.process, signal.SIGHUP)
        threading.Thread(target=self._reap, name=f"cockpit-pty-reap-{self.id}",
                         daemon=True).start()

    def _reap(self) -> None:
        try:
            self.process.wait(timeout=CLOSE_GRACE)
        except subprocess.TimeoutExpired:
            _signal_group(self.process, signal.SIGKILL)

    @property
    def closed(self) -> bool:
        return self._closed


class PtyHost:
    """At most a couple of owner-local terminal sessions, no arbitrary argv."""

    def __init__(self, hub, *, allowed: set[str] | frozenset[str] | None = None,
                 resolver: Callable[[str], Surface | None] | None = None):
        self.hub = hub
        self.allowed = frozenset(allowed if allowed is not None else DEFAULT_ALLOWED)
        self.resolver = resolver or get_surface
        self._lock = threading.Lock()
        self._sessions: dict[str, _Session] = {}
        self._close_gen = 0

    # -- lifecycle ------------------------------------------------------
    def open(self, surface_id: str, *, cols: object = 80,
             rows: object = 24) -> dict:
        surface = self.resolver(str(surface_id or ""))
        if surface is None:
            raise PtyUnavailable(f"the terminal surface is not available: {surface_id}")
        if surface.id not in self.allowed:
            raise PtyUnavailable(
                f"{surface.label} does not expose a cockpit terminal")
        if not surface.ready or not surface.cmd:
            raise PtyUnavailable(f"the shell is unavailable: {surface.hint}")

        if not _POSIX_PTY:
            raise PtyUnavailable(
                "the integrated terminal needs a POSIX PTY; "
                "the Windows ConPTY backend is planned")
        with self._lock:
            close_gen = self._close_gen
            # A close request can race the pump thread; reap finished sessions
            # before treating the limit as real. Otherwise a Restart after a
            # failed close reports "too many terminal sessions" even though
            # nothing is running.
            for stale_id, stale in list(self._sessions.items()):
                if stale.closed or stale.process.poll() is not None:
                    self._sessions.pop(stale_id, None)
            if len(self._sessions) >= MAX_SESSIONS:
                raise PtyUnavailable("a previous terminal session is still closing; try Restart")

        width = _clamp(cols, 2, MAX_COLS, 80)
        height = _clamp(rows, 2, MAX_ROWS, 24)
        env = os.environ.copy()
        env["TERM"] = "xterm-256color"
        env["COLORTERM"] = "truecolor"
        env.setdefault("HOME", str(Path.home()))
        env.setdefault("SHELL", surface.cmd[0] if surface.cmd else "")
        env.setdefault("PATH", os.defpath)
        command = list(surface.cmd)
        # A detached desktop launch can keep an editor root that was removed.
        # Starting the shell there would fail with a bare ENOENT; fall back to
        # the home directory and let the shell show the real cwd.
        cwd = Path(surface.cwd).expanduser()
        if not cwd.is_dir():
            cwd = Path.home()
        master, slave = pty.openpty()
        try:
            os.set_blocking(master, False)
            _winsize(master, height, width)
            process = subprocess.Popen(
                [sys.executable, "-c", _TTY_HELPER, *command],
                cwd=str(cwd),
                stdin=slave,
                stdout=slave,
                stderr=slave,
                env=env,
                start_new_session=True,
                close_fds=True,
            )
        except OSError as exc:
            os.close(master)
            os.close(slave)
            raise PtyUnavailable(f"could not start the shell: {exc}") from exc
        except BaseException:
            os.close(master)
            os.close(slave)
            raise
        os.close(slave)

        session_id = secrets.token_hex(8)
        session = _Session(session_id, surface, master, process)
        session.cols = width
        session.rows = height
        rejected = None
        with self._lock:
            for stale_id, stale in list(self._sessions.items()):
                if stale.closed or stale.process.poll() is not None:
                    self._sessions.pop(stale_id, None)
            if self._close_gen != close_gen:
                rejected = "terminal session closed during open"
            elif len(self._sessions) >= MAX_SESSIONS:
                rejected = "a previous terminal session is still closing; try Restart"
            else:
                self._sessions[session_id] = session
        if rejected is not None:
            session.close()
            try:
                os.close(master)
            except OSError:
                pass
            raise PtyUnavailable(rejected)
        threading.Thread(
            target=self._pump, args=(session,),
            name=f"cockpit-pty-{surface.id}", daemon=True,
        ).start()
        shell = Path(command[0]).name if command else ""
        return {
            "id": session_id,
            "surface": surface.id,
            "label": surface.label,
            "shell": shell,
            "cwd": str(cwd),
            "cols": width,
            "rows": height,
        }

    def _pump(self, session: _Session) -> None:
        try:
            while not session.closed:
                # Poll so a close is noticed while the shell is quiet; a bare
                # blocking read() never returned and pty_exit never came.
                try:
                    ready, _, _ = select.select([session.master], [], [], 0.25)
                except (OSError, ValueError):
                    break
                if not ready:
                    continue
                try:
                    chunk = os.read(session.master, READ_CHUNK)
                except BlockingIOError:
                    continue
                except OSError:
                    break
                if not chunk:
                    break
                session._output_seen = True
                self.hub.publish({
                    "type": "pty_output",
                    "id": session.id,
                    "data": base64.b64encode(chunk).decode("ascii"),
                })
        finally:
            # Mark the session closed under its lock *before* the fd goes away:
            # otherwise a late keystroke could be written to a reused fd number,
            # i.e. into another terminal.  Closing the master is a hangup.
            with session._lock:
                session._closed = True
                try:
                    os.close(session.master)
                except OSError:
                    pass
            code = None
            try:
                code = session.process.wait(timeout=CLOSE_GRACE)
            except subprocess.TimeoutExpired:
                _signal_group(session.process, signal.SIGKILL)
                try:
                    code = session.process.wait(timeout=CLOSE_GRACE)
                except (OSError, subprocess.TimeoutExpired):
                    code = None
            with self._lock:
                self._sessions.pop(session.id, None)
            self.hub.publish({
                "type": "pty_exit",
                "id": session.id,
                "code": code,
            })

    # -- commands -------------------------------------------------------
    def _get(self, session_id: str) -> _Session:
        with self._lock:
            session = self._sessions.get(str(session_id or ""))
        if session is None:
            raise KeyError("terminal session is not open")
        return session

    def input(self, session_id: str, text: str) -> dict:
        session = self._get(session_id)
        with session._input_lock:
            if session._needs_startup_guard:
                session._needs_startup_guard = False
                try:
                    # If the human typed before the shell drew anything, give it a
                    # moment to print its banner/prompt; otherwise the animation
                    # and the human's first word can arrive in the same read().
                    deadline = time.monotonic() + 0.5
                    while not session._output_seen and time.monotonic() < deadline:
                        time.sleep(0.02)
                    # Ignore an animation that is already gone: Ctrl-U is a
                    # line-kill at an interactive prompt, so an empty line is
                    # unchanged. Give the animation a moment to consume it before
                    # the human's characters arrive in a separate write.
                    session.write("\x15")
                    time.sleep(0.12)
                except (OSError, ValueError):
                    pass
            session.write(text)
        return {"accepted": True}

    def resize(self, session_id: str, cols: object, rows: object) -> dict:
        session = self._get(session_id)
        width, height = session.resize(cols, rows)
        return {"cols": width, "rows": height}

    def close(self, session_id: str) -> dict:
        session = self._get(session_id)
        session.close()
        return {"closed": True}

    def close_all(self) -> None:
        with self._lock:
            self._close_gen += 1
            sessions = list(self._sessions.values())
        for session in sessions:
            session.close()

    def status(self) -> list[dict]:
        with self._lock:
            sessions = list(self._sessions.values())
        return [{
            "id": session.id,
            "surface": session.surface.id,
            "label": session.surface.label,
            "cols": session.cols,
            "rows": session.rows,
            "pid": session.process.pid,
        } for session in sessions]


__all__ = ["PtyHost", "PtyUnavailable", "DEFAULT_ALLOWED"]
