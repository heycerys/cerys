"""Managed shell sessions for the desk (Cerys CLI and Cerys Desktop's Repl tab).

Background / long-running processes, stdin (pipes or a PTY), event-driven output polling, termination,
and complete output spilled to owner-only files. Nothing starts at import or startup: this module only
keeps a small dict, and a session spawns one process (plus one reader thread blocked on the pipe/PTY —
no busy polling). Sessions are bounded, pruned, and killed on session close / process exit.

Output model:
  * every chunk is appended (bounded) to an owner-only spill file under the desk cache (`shell/`, 0600);
  * a bounded pending buffer holds what the model has not read yet; `poll` returns it in chunks and
    tells where the complete output lives;
  * waits use a condition variable with a timeout (event-driven), never sleep loops.
"""

from __future__ import annotations

import codecs
import fcntl
import os
import pty
import re
import secrets
import select
import signal
import struct
import subprocess
import termios
import threading
import time
from pathlib import Path

MAX_SESSIONS = 16
MAX_PENDING_CHARS = 64_000
DEFAULT_MAX_CHARS = 15_000
MAX_RETURN_CHARS = 100_000
WAIT_CAP_MS = 30_000
MAX_SPILL_BYTES = 8 * 1024 * 1024
MAX_KEEP_SPILLS = 40
EXITED_TTL_S = 300.0
STOP_GRACE_S = 2.0
PTY_ROWS, PTY_COLS = 24, 80

_SIGNAL_MAP = {name: getattr(signal, "SIG" + name)
               for name in ("TERM", "KILL", "INT", "HUP", "QUIT")}


def _cache_root() -> Path:
    override = os.environ.get("CERYS_CACHE_DIR")
    base = Path(override).expanduser() if override else Path.home() / ".cache" / "cerys"
    return base


def _spill_dir() -> Path:
    d = _cache_root() / "shell"
    d.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(d, 0o700)
    except OSError:
        pass
    return d


def _prune_spills(keep: Path | None = None) -> None:
    """Keep only the newest MAX_KEEP_SPILLS spill files (owner-only folder)."""
    try:
        d = _spill_dir()
        files = sorted((p for p in d.iterdir() if p.is_file() and not p.is_symlink()),
                       key=lambda p: p.stat().st_mtime, reverse=True)
    except OSError:
        return
    for old in files[MAX_KEEP_SPILLS:]:
        if keep is not None and old == keep:
            continue
        try:
            old.unlink()
        except OSError:
            pass


def _open_spill(sid: str) -> tuple[Path, int]:
    d = _spill_dir()
    path = d / f"{sid}.log"
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    return path, fd


class ShellSession:
    def __init__(self, sid: str, command: str, cwd: str, tty: bool,
                 proc: subprocess.Popen, master_fd: int | None,
                 spill_path: Path, spill_fd: int, box=None, told: int | None = None):
        self.id = sid
        self.box = box                                  # the sandbox it runs in (confined.py), None outside
        self._told = told                               # says when the command itself has started in there
        self._noted: set[str] = set()
        self.aside = ""                                 # what it left that had to be set aside
        self.command = command
        self.cwd = cwd
        self.tty = bool(tty)
        self.proc = proc
        self.pid = proc.pid
        self.master_fd = master_fd
        self.spill_path = spill_path
        self._spill_fd = spill_fd
        self._spill_bytes = 0
        self._spill_full = False
        self.started = time.monotonic()
        self.ended: float | None = None
        self.exited = False
        self.exit_code: int | None = None
        self._cond = threading.Condition()
        self._pending = ""
        self._dropped = 0
        self._closed = False
        self._reader = threading.Thread(target=self._read_loop, name=f"shell-{sid}", daemon=True)
        self._reader.start()

    # -- output plumbing ---------------------------------------------------
    def _publish(self, text: str, *, eof: bool = False, code: int | None = None) -> None:
        with self._cond:
            if text:
                self._pending += text
                if len(self._pending) > MAX_PENDING_CHARS:
                    cut = len(self._pending) - MAX_PENDING_CHARS
                    self._dropped += cut
                    self._pending = self._pending[cut:]
            if eof:
                self.ended = time.monotonic()
                self.exited = True
                self.exit_code = code
                if self.master_fd is not None:
                    try:
                        os.close(self.master_fd)
                    except OSError:
                        pass
                    self.master_fd = None
            self._cond.notify_all()

    def _spill(self, text: str) -> None:
        if self._spill_fd is None or self._spill_full or not text:
            return
        try:
            data = text.encode("utf-8", errors="replace")
            room = MAX_SPILL_BYTES - self._spill_bytes
            if room <= 0:
                self._spill_full = True
                return
            if len(data) > room:
                data = data[:room]
                self._spill_full = True
            os.write(self._spill_fd, data)
            self._spill_bytes += len(data)
        except OSError:
            self._spill_full = True

    def _read_loop(self) -> None:
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        fd = self.master_fd if self.master_fd is not None else self.proc.stdout.fileno()
        try:
            while True:
                try:
                    chunk = os.read(fd, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                text = decoder.decode(chunk)
                if text:
                    self._spill(text)
                    self._publish(text)
            tail = decoder.decode(b"", final=True)
            if tail:
                self._spill(tail)
                self._publish(tail)
        finally:
            code = None
            try:
                code = self.proc.wait()
            except Exception:
                code = self.proc.poll()
            self._spill_close()
            if self.box is not None:
                self.aside = self.box.after(long=time.monotonic() - self.started > 90)
            self._publish("", eof=True, code=code)

    def _spill_close(self) -> None:
        fd, self._spill_fd = self._spill_fd, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass

    def take(self, max_chars: int, wait_ms: int) -> tuple[str, int, bool]:
        """Wait up to wait_ms for output; return (text, dropped_count, timed_out)."""
        max_chars = max(200, min(int(max_chars or DEFAULT_MAX_CHARS), MAX_RETURN_CHARS))
        wait_ms = max(0, min(int(wait_ms or 0), WAIT_CAP_MS))
        deadline = time.monotonic() + wait_ms / 1000.0
        timed_out = False
        with self._cond:
            while not self._pending and not self.exited:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    timed_out = True
                    break
                self._cond.wait(rem)
            text = self._pending[:max_chars]
            dropped = self._dropped
            if len(self._pending) > max_chars:
                dropped += len(self._pending) - max_chars
            self._pending = ""
            self._dropped = 0
        return text, dropped, timed_out

    # -- input / signals ---------------------------------------------------
    def write(self, data: str) -> int:
        if self.exited or self.proc.poll() is not None:
            raise ProcessLookupError("exited")
        payload = data
        send_sigint = "\x03" in payload
        if send_sigint:
            payload = payload.replace("\x03", "")
        n = 0
        if payload:
            raw = payload.encode("utf-8")
            if self.master_fd is not None:
                n = os.write(self.master_fd, raw)
            else:
                if self.proc.stdin is None:
                    raise BrokenPipeError("no stdin")
                n = self.proc.stdin.write(raw)
                self.proc.stdin.flush()
        if send_sigint:
            self.signal("INT")
        return n

    def _until_up(self) -> None:
        """While the sandbox is being set up nothing hears a signal yet: a Ctrl+C right after the start would be lost."""
        told, self._told = self._told, None
        if told is not None:
            select.select([told], [], [], 5)
            os.close(told)

    def signal(self, name: str) -> bool:
        if name != "KILL":
            self._until_up()
        try:
            os.killpg(self.pid, _SIGNAL_MAP[name])
            return True
        except (ProcessLookupError, PermissionError, OSError):
            try:
                self.proc.send_signal(_SIGNAL_MAP[name])
                return True
            except (ProcessLookupError, OSError):
                return False

    def wait_for_exit(self, timeout: float) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        with self._cond:
            while not self.exited:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._cond.wait(rem)
            return self.exited

    def stop(self, sig: str = "TERM") -> None:
        if not self.exited and self.proc.poll() is None:
            self.signal(sig)
            if not self.wait_for_exit(STOP_GRACE_S) and sig != "KILL":
                self.signal("KILL")
                self.wait_for_exit(1.0)
        self.close_io()

    def close_io(self) -> None:
        """Close pipes/fds and join the reader (never leaves a process behind)."""
        if self._closed:
            return
        self._closed = True
        told, self._told = self._told, None
        if told is not None:
            os.close(told)
        try:
            if self.master_fd is not None:
                os.close(self.master_fd)
                self.master_fd = None
        except OSError:
            pass
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except Exception:
            pass
        self._spill_close()
        if self._reader.is_alive() and threading.current_thread() is not self._reader:
            self._reader.join(timeout=2.0)

    def kill_now(self) -> None:
        """Cleanup path: TERM, short grace, KILL; then close descriptors."""
        if not self.exited and self.proc.poll() is None:
            self.signal("TERM")
            if not self.wait_for_exit(0.5):
                self.signal("KILL")
                self.wait_for_exit(0.5)
        try:
            if self.proc.poll() is None:
                self.proc.kill()
        except OSError:
            pass
        self.close_io()

    def notes(self, text: str) -> list[str]:
        """What the sandbox had to do with it, each thing once."""
        if self.box is None:
            return []
        found = [self.box.explain(text) if not self.exited or self.exit_code else "", self.aside]
        new = [n for n in found if n and n not in self._noted]
        self._noted |= set(new)
        return new

    def status_line(self) -> str:
        if self.exited:
            code = self.exit_code if self.exit_code is not None else self.proc.poll()
            if self.box is not None and code is not None and 128 < code < 193:
                code = 128 - code                       # the sandbox passes a signal on as a shell does
            if code is not None and code < 0:
                state = f"exited (signal {-code})"
            else:
                state = f"exited (code {code})"
        else:
            state = f"running (pid {self.pid})"
        return f"shell {self.id} {state} · {time.monotonic() - self.started:.1f}s · spill: {self.spill_path}"


class ShellManager:
    def __init__(self):
        self._lock = threading.RLock()
        self._sessions: dict[str, ShellSession] = {}
        self._seq = 0

    def _new_id(self) -> str:
        self._seq += 1
        return f"sh{self._seq}-{secrets.token_hex(2)}"

    def _prune(self) -> None:
        now = time.monotonic()
        with self._lock:
            for sid, s in list(self._sessions.items()):
                if s.exited and now - (s.ended or now) > EXITED_TTL_S:       # since it ended: its last output is still to be read
                    self._sessions.pop(sid, None)
                    s.close_io()

    def get(self, sid: str) -> ShellSession | None:
        with self._lock:
            return self._sessions.get(str(sid or "").strip())

    def start(self, command: str, cwd: str = "", tty: bool = False, box=None) -> ShellSession:
        self._prune()
        with self._lock:
            if len(self._sessions) >= MAX_SESSIONS:
                for sid, old in sorted(self._sessions.items(), key=lambda kv: kv[1].started):
                    if old.exited:
                        self._sessions.pop(sid, None)
                        old.close_io()
                        break
            if len(self._sessions) >= MAX_SESSIONS:
                raise RuntimeError(f"too many shell sessions ({MAX_SESSIONS}); "
                                   "stop one with shell_stop or check shell_list")
            sid = self._new_id()
            spill_path, spill_fd = _open_spill(sid)
            _prune_spills(keep=spill_path)
            master_fd = None
            told = None
            import confined

            def begin(**kw) -> subprocess.Popen:
                nonlocal told
                kw |= {"start_new_session": True, "close_fds": True, "bufsize": 0}
                if box is not None:
                    told, tell = os.pipe()
                    try:
                        return box.start([confined.SHELL, "-c", command], cwd or os.getcwd(), status=tell, **kw)
                    finally:
                        os.close(tell)
                return subprocess.Popen([confined.SHELL, "-c", command], cwd=cwd or None, env=confined.outside_env(), **kw)
            try:
                if tty:
                    master_fd, slave_fd = pty.openpty()
                    try:
                        fcntl.ioctl(slave_fd, termios.TIOCSWINSZ,
                                    struct.pack("HHHH", PTY_ROWS, PTY_COLS, 0, 0))
                        proc = begin(stdin=slave_fd, stdout=slave_fd, stderr=slave_fd)
                    finally:
                        os.close(slave_fd)
                else:
                    proc = begin(stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
            except (OSError, RuntimeError) as e:
                if told is not None:
                    os.close(told)
                if master_fd is not None:
                    try:
                        os.close(master_fd)
                    except OSError:
                        pass
                try:
                    os.close(spill_fd)
                except OSError:
                    pass
                try:
                    spill_path.unlink()
                except OSError:
                    pass
                raise RuntimeError(f"couldn't start command: {e}") from None
            session = ShellSession(sid, command, cwd or os.getcwd(), tty, proc, master_fd,
                                   spill_path, spill_fd, box, told)
            self._sessions[sid] = session
            _log_online(command, session.cwd)
            return session

    def drop(self, sid: str) -> None:
        with self._lock:
            s = self._sessions.pop(sid, None)
        if s is not None:
            s.close_io()

    def list_text(self) -> str:
        self._prune()
        with self._lock:
            sessions = sorted(self._sessions.values(), key=lambda s: s.started)
        if not sessions:
            return "No shell sessions."
        lines = []
        for s in sessions:
            cmd = s.command.replace("\n", " ")[:80]
            lines.append(f"{s.status_line()}\n    cmd: {cmd}\n    cwd: {s.cwd}")
        return "Shell sessions:\n" + "\n".join(lines)

    def shutdown(self) -> None:
        with self._lock:
            sessions = list(self._sessions.values())
            self._sessions.clear()
        for s in sessions:
            try:
                s.kill_now()
            except Exception:
                pass


_MANAGER = ShellManager()


def manager() -> ShellManager:
    return _MANAGER


def _format_output(s: ShellSession, text: str, dropped: int, wait_note: bool = False) -> str:
    header = s.status_line()
    parts = [header]
    if text:
        parts.append(text)
    elif s.exited:
        parts.append("(no more output)")
    elif wait_note:
        parts.append("(no new output)")
    if dropped:
        parts.append(f"[...{dropped} chars truncated from this reply; full output: {s.spill_path}]")
    if s._spill_full:
        parts.append(f"[output spill capped at {MAX_SPILL_BYTES // (1024 * 1024)} MB]")
    parts += s.notes(text)
    return "\n".join(parts)


# ---------------------------------------------------------------------------
# Tool entry points (registered in tools.py)
# ---------------------------------------------------------------------------

def _log_online(command: str, cwd: str) -> None:
    """The programs in it that go online, for the network log. It has only just started, so how it went isn't known."""
    import net_ledger
    try:
        net_ledger.record_command(net_ledger.words().programs(command, cwd), None)
    except Exception:  # noqa: BLE001 - only for the log: it never stops a command
        pass


def shell_start(command: str, cwd: str = "", tty: bool = False, background: bool = True,
                timeout_s: int = 0, outside: object = False) -> str:
    command = str(command or "").strip()
    if not command:
        return "Error: empty command."
    # Resolve the cwd through the tools helper so relative paths mean the project root.
    import tools as _tools
    work = _tools._resolve_cwd(str(cwd or ""))
    if not work.exists():
        return f"Error: working directory not found: {work}"
    if not work.is_dir():
        return f"Error: not a directory: {work}"
    try:
        import confined
        box = None if confined.outside("shell_start", command, str(work)) else confined.box()
        s = manager().start(command, cwd=str(work), tty=bool(tty), box=box)
    except RuntimeError as e:
        return f"Error: {e}"
    if background:
        return ("Started " + s.status_line() +
                "\nUse shell_poll(session_id, wait_ms=...) to read output, "
                "shell_write to send input, shell_stop to end it."
                + (f"\n{confined.INSIDE_FIRST}" if box is not None and not box.nobody and str(outside).strip().lower() in ("true", "1", "yes") else ""))
    try:
        timeout = int(timeout_s or 0)
    except (TypeError, ValueError):
        timeout = 0
    if timeout <= 0:
        timeout = 60
    timeout = max(1, min(timeout, 3600))
    if not s.wait_for_exit(timeout):
        s.signal("TERM")
        if not s.wait_for_exit(STOP_GRACE_S):
            s.signal("KILL")
            s.wait_for_exit(1.0)
        text, dropped, _ = s.take(DEFAULT_MAX_CHARS, 0)
        head = ("timed out after " + str(timeout) + "s and was stopped")
        out = _format_output(s, text, dropped)
        manager().drop(s.id)
        return f"shell {s.id} {head}\n{out}"
    text, dropped, _ = s.take(DEFAULT_MAX_CHARS, 0)
    out = _format_output(s, text, dropped)
    manager().drop(s.id)
    return out


def shell_poll(session_id: str, wait_ms: int = 1000, max_chars: int = DEFAULT_MAX_CHARS) -> str:
    s = manager().get(session_id)
    if s is None:
        return f"Error: unknown shell session {session_id!r} (use shell_list)"
    text, dropped, _ = s.take(max_chars, wait_ms)
    return _format_output(s, text, dropped, wait_note=True)


def shell_write(session_id: str, input: str = "", wait_ms: int = 0) -> str:
    s = manager().get(session_id)
    if s is None:
        return f"Error: unknown shell session {session_id!r} (use shell_list)"
    data = "" if input is None else str(input)
    ctrl_c = "\x03" in data
    try:
        n = s.write(data) if data else 0
        _log_online(data, s.cwd)
    except ProcessLookupError:
        return f"Error: shell session {session_id} has already exited."
    except (BrokenPipeError, OSError) as e:
        return f"Error: couldn't write to shell session {session_id}: {e}"
    note = f"Wrote {n} bytes to shell {s.id}" + (" (sent Ctrl+C)" if ctrl_c else "")
    try:
        wait = int(wait_ms or 0)
    except (TypeError, ValueError):
        wait = 0
    if wait > 0:
        if ctrl_c:                                      # its last line can come just before its end: she must not read "running" then
            s.wait_for_exit(min(wait, WAIT_CAP_MS) / 1000)
            wait = 0 if s.exited else 1
        text, dropped, _ = s.take(DEFAULT_MAX_CHARS, wait)
        return note + "\n" + _format_output(s, text, dropped, wait_note=True)
    return note + "\n" + s.status_line()


def shell_stop(session_id: str, signal: str = "TERM") -> str:
    sig = str(signal or "TERM").strip().upper()
    if sig not in _SIGNAL_MAP:
        return f"Error: unsupported signal {signal!r}; use one of {', '.join(_SIGNAL_MAP)}."
    s = manager().get(session_id)
    if s is None:
        return f"Error: unknown shell session {session_id!r} (use shell_list)"
    if s.exited:
        text, dropped, _ = s.take(DEFAULT_MAX_CHARS, 0)
        return _format_output(s, text, dropped)
    s.stop(sig)
    text, dropped, _ = s.take(DEFAULT_MAX_CHARS, 0)
    return _format_output(s, text, dropped)


def shell_list() -> str:
    return manager().list_text()


def shutdown() -> None:
    _MANAGER.shutdown()
