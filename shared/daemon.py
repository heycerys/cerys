"""Starting ``cerysd``, the kernel daemon: one place for the ``cerys-desktop`` launcher and the cockpit.

It is started with the owner's public key, or no approval could ever be granted. The key pair is made the first time it is
needed: an Ed25519 seed in ``~/.config/cerys-desktop/identity.key`` (0600 in a 0700 folder). It never leaves this computer, and the
daemon only gets the public half.

Nothing here asks the kernel for permission to do anything. Cerys doesn't go through it: she is a peer, not a plugin.
"""

from __future__ import annotations

import contextlib
try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]
import json
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
CERYSD = ROOT / "cerys-kernel" / "bin" / "cerysd"
MAX_LOG = 1024 * 1024
_STARTING = threading.Lock()


def _client():
    """scripts/cerys_app_client.py: paths, the identity file and signing."""
    folder = str(ROOT / "scripts")
    if folder not in sys.path:
        sys.path.insert(0, folder)
    import cerys_app_client

    return cerys_app_client


def runtime_home() -> Path:
    base = os.environ.get("XDG_RUNTIME_DIR")
    return Path(base) / "cerys-desktop" if base else state_home()


def state_home() -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    return Path(base) / "cerys-desktop" if base else Path.home() / ".local" / "state" / "cerys-desktop"


def default_socket() -> Path:
    override = os.environ.get("CERYS_APP_SOCKET")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base:
        return Path(base) / "cerys-desktop" / "cerysd.sock"
    return state_home() / "run" / "cerysd.sock"


def private_dir(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


def pid_runs(pid: int, *programs: str | Path) -> bool:
    """Is ``pid`` alive and one of ``programs`` (paths, or bare names)?

    A number in a file outlives its process, and after a restart of the computer it belongs to someone else.
    """
    if not pid_alive(pid):
        return False
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
    except FileNotFoundError:
        return not Path("/proc/self/cmdline").exists()      # no /proc here: there is only the number
    except OSError:
        return False
    names = {str(program) for program in programs}
    return any(arg in names or os.path.basename(arg) in names
               for arg in raw.decode("utf-8", "replace").split("\0")[:3] if arg)


def status(socket: Path | None = None) -> dict | None:
    """The running daemon's status file, or None."""
    socket = socket or default_socket()
    path = Path(str(socket) + ".json")
    try:
        st = path.lstat()
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or (st.st_mode & 0o077):
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        pid = int(data.get("pid") or 0)
    except (OSError, ValueError, TypeError, AttributeError):
        return None
    if not socket.exists() or not pid_runs(pid, "cerysd"):
        return None
    data["socket"] = str(socket)
    data["_alive"] = True
    return data


def issuer() -> str:
    """``human:<name>:<public key>`` for ``--issuer``; makes the key pair if there is none yet."""
    client = _client()
    path = client.identity_path()
    identity = client.load_identity(path) if path.exists() else client.create_identity(path)
    return f"{client.human_id()}:{identity.public_hex}"


def _open_log(path: Path) -> int:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, "O_NOFOLLOW", 0), 0o600)
    os.fchmod(fd, 0o600)
    if os.fstat(fd).st_size > MAX_LOG:
        os.ftruncate(fd, 0)
    return fd


def ensure(*, timeout: float = 5.0) -> tuple[dict | None, str]:
    """Attach to a running daemon or start one. Returns (status, message)."""
    with _STARTING:
        live = status()
        if live is not None:
            return live, f"attached (pid {live.get('pid')})"
        if not CERYSD.exists():
            return None, "cerysd is not built (run: nim c -d:release cerys-kernel/src/cerysd.nim)"
        socket = default_socket()
        try:
            private_dir(socket.parent)
            state = private_dir(state_home())
        except OSError as exc:
            return None, f"cerysd state directory is not usable: {exc}"
        lock_fd = -1
        try:
            lock_fd = os.open(state / "daemon.lock",
                              os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
            if fcntl is not None:
                fcntl.flock(lock_fd, fcntl.LOCK_EX)
        except OSError:
            lock_fd = -1
        try:
            live = status(socket)
            if live is not None:
                return live, f"attached (pid {live.get('pid')})"
            command = [str(CERYSD), "--state-dir", str(state), "--socket", str(socket)]
            note = ""
            try:
                command += ["--issuer", issuer()]
            except (OSError, ValueError, RuntimeError) as exc:
                note = f", without your key, so it can't take approvals: {exc}"
            log = state / "daemon.log"
            try:
                fd = _open_log(log)
            except OSError as exc:
                return None, f"cerysd log could not be opened: {exc}"
            try:
                proc = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=fd, stderr=fd,
                                        start_new_session=True, cwd=str(ROOT))
            except OSError as exc:
                return None, f"cerysd could not be started: {exc}"
            finally:
                os.close(fd)
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                live = status(socket)
                if live is not None:
                    return live, f"started (pid {live.get('pid')}){note}"
                if proc.poll() is not None:
                    return None, f"daemon exited ({proc.returncode}); see {log}"
                time.sleep(0.05)
            return None, f"daemon did not publish a status file within {timeout:.0f}s"
        finally:
            if lock_fd >= 0:
                if fcntl is not None:
                    with contextlib.suppress(OSError):
                        fcntl.flock(lock_fd, fcntl.LOCK_UN)
                with contextlib.suppress(OSError):
                    os.close(lock_fd)
