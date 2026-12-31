"""Local entry gate for Cerys Desktop.

One small, dependency-free module used by the ``cerys-desktop`` launcher and the Cerys agent.
It answers exactly one question: *has the owner unlocked this local session?*

- Password hashes are Argon2id, produced and verified by libsodium through
  ``ctypes`` (never hand-rolled; the same library the kernel uses).
- Credentials and sessions are owner-only files (0600 in a 0700 directory).
- The password is never stored, passed in argv/env, logged or sent anywhere.
- No network, no telemetry.

This is a session lock, not a data-protection boundary. A same-UID process can
read the state directory and can call the kernel socket directly.
"""

from __future__ import annotations

import contextlib
import ctypes
import ctypes.util
import fcntl
import json
import os
import secrets
import stat
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

SCHEMA = 1
DIR_MODE = 0o700
FILE_MODE = 0o600

# libsodium's "moderate" Argon2id: 256 MiB, 3 passes. The hash says its own cost, so an older one still checks out and is
# made again at the next login. The encrypted data's key costs the same (shared/state_crypto.py): one password, so the
# cheaper of the two would be the one to guess at.
OPSLIMIT = 3
MEMLIMIT = 256 * 1024 * 1024

MIN_PASSWORD = 8
MAX_PASSWORD = 1024

SESSION_TTL = 12 * 60 * 60       # absolute lifetime, seconds
SESSION_IDLE = 30 * 60           # idle lifetime, seconds, unless the owner chose another (shared/settings.py)
MAX_BACKOFF = 60                 # cap for a failed attempt, seconds


class AuthError(Exception):
    """A refusal that is safe to show a human (never contains a password)."""

    def __init__(self, message: str, retry_after: float = 0.0):
        super().__init__(message)
        self.retry_after = max(0.0, float(retry_after))


# ---------------------------------------------------------------------------
# libsodium FFI -- Argon2id only
# ---------------------------------------------------------------------------
_SODIUM = None


def _sodium():
    global _SODIUM
    if _SODIUM is not None:
        return _SODIUM

    candidates = []
    found = ctypes.util.find_library("sodium")
    if found:
        candidates.append(found)
    candidates += ["libsodium.so.26", "libsodium.so.23", "libsodium.so", "libsodium.dylib"]
    lib = None
    errors = []
    for name in candidates:
        try:
            lib = ctypes.CDLL(name)
            break
        except OSError as exc:                 # pragma: no cover - platform
            errors.append(f"{name}: {exc}")
    if lib is None:                            # pragma: no cover - platform
        raise AuthError("libsodium is not available; cannot verify the local login")

    lib.sodium_init.restype = ctypes.c_int
    if lib.sodium_init() < 0:                  # pragma: no cover - platform
        raise AuthError("libsodium failed to initialise")

    lib.crypto_pwhash_strbytes.restype = ctypes.c_size_t
    lib.crypto_pwhash_str.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulonglong,
        ctypes.c_ulonglong, ctypes.c_size_t,
    ]
    lib.crypto_pwhash_str.restype = ctypes.c_int
    lib.crypto_pwhash_str_verify.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_ulonglong,
    ]
    lib.crypto_pwhash_str_verify.restype = ctypes.c_int
    lib.crypto_pwhash_str_needs_rehash.argtypes = [
        ctypes.c_char_p, ctypes.c_ulonglong, ctypes.c_size_t,
    ]
    lib.crypto_pwhash_str_needs_rehash.restype = ctypes.c_int
    lib.sodium_memzero.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    lib.sodium_memzero.restype = None

    _SODIUM = lib
    return lib


def _password_bytes(password: str) -> bytes:
    if not isinstance(password, str):
        raise AuthError("login failed")
    data = password.encode("utf-8", "strict")
    if len(data) > MAX_PASSWORD:
        raise AuthError("login failed")
    return data


def _hash_password(password: str) -> str:
    lib = _sodium()
    raw = _password_bytes(password)
    pwd = ctypes.create_string_buffer(raw, len(raw))
    out = ctypes.create_string_buffer(lib.crypto_pwhash_strbytes())
    try:
        rc = lib.crypto_pwhash_str(out, ctypes.cast(pwd, ctypes.c_char_p),
                                   len(raw), OPSLIMIT, MEMLIMIT)
        if rc != 0:
            raise AuthError("could not store the local login")
        return out.value.decode("ascii")
    finally:
        lib.sodium_memzero(pwd, len(raw))
        lib.sodium_memzero(out, len(out))


def _verify_password(encoded: str, password: str) -> bool:
    lib = _sodium()
    raw = _password_bytes(password)
    pwd = ctypes.create_string_buffer(raw, len(raw))
    try:
        return lib.crypto_pwhash_str_verify(
            encoded.encode("ascii"), ctypes.cast(pwd, ctypes.c_char_p), len(raw)) == 0
    finally:
        lib.sodium_memzero(pwd, len(raw))


def _outdated(encoded: str) -> bool:
    return _sodium().crypto_pwhash_str_needs_rehash(encoded.encode("ascii"), OPSLIMIT, MEMLIMIT) != 0


# ---------------------------------------------------------------------------
# Owner-only paths and atomic files
# ---------------------------------------------------------------------------
def state_root(root: Path | None = None) -> Path:
    if root is not None:
        return Path(root)
    base = os.environ.get("XDG_STATE_HOME")
    if base:
        return Path(base) / "cerys-desktop" / "auth"
    return Path.home() / ".local" / "state" / "cerys-desktop" / "auth"


def runtime_root(root: Path | None = None) -> Path:
    if root is not None:
        return Path(root)
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base:
        return Path(base) / "cerys-desktop" / "auth"
    return state_root()


def _ensure_dir(path: Path) -> None:
    if path.is_symlink():
        raise AuthError("auth directory must not be a symlink")
    path.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
    st = path.lstat()
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise AuthError("auth directory is not owned by this user")
    if stat.S_IMODE(st.st_mode) != DIR_MODE:
        # We created it, or the owner did; tighten only our own directory.
        os.chmod(path, DIR_MODE)


def _check_owner_file(path: Path) -> None:
    st = path.lstat()
    if stat.S_ISLNK(st.st_mode):
        raise AuthError(f"auth file is a symlink: {path.name}")
    if st.st_uid != os.getuid():
        raise AuthError("auth file is not owned by this user")
    if not stat.S_ISREG(st.st_mode) or stat.S_IMODE(st.st_mode) != FILE_MODE:
        raise AuthError(f"auth file is not owner-only: {path.name}")


def _read_json(path: Path):
    _check_owner_file(path)
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _write_json(path: Path, data: dict) -> None:
    _ensure_dir(path.parent)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, FILE_MODE)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(data, fh, sort_keys=True, separators=(",", ":"))
            fh.write("\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, path)
        os.chmod(path, FILE_MODE)
    finally:
        try:
            tmp.unlink()
        except FileNotFoundError:
            pass


def _owner_idle() -> float:
    from shared import settings             # only here: the gate itself needs nothing but libsodium
    return settings.autolock_seconds()


def _remove(path: Path) -> bool:
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return False


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class Session:
    username: str
    token: str
    created_at: float
    expires_at: float
    idle_expires_at: float


class EntryGate:
    """Credential + session store for one local owner.

    ``root`` is the state directory; ``runtime`` defaults to the runtime
    directory (or the state directory when no runtime dir exists). Tests pass
    both explicitly.
    """

    def __init__(self, root: Path | None = None, runtime: Path | None = None,
                 *, clock: Callable[[], float] | None = None,
                 idle: Callable[[], float] | None = None):
        # The owner's auto-lock time belongs to the real gate, not to one opened on another folder.
        self._idle = idle or (_owner_idle if root is None else lambda: SESSION_IDLE)
        self.root = state_root(root)
        self.runtime = runtime_root(runtime if runtime is not None else root)
        self._clock = clock or time.time
        self.credentials = self.root / "credentials.json"
        self.attempts = self.root / "attempts.json"
        self.session_file = self.runtime / "session.json"

    # -- credential -----------------------------------------------------
    def has_credential(self) -> bool:
        try:
            data = _read_json(self.credentials)
        except FileNotFoundError:
            return False
        except json.JSONDecodeError as exc:
            raise AuthError("local login file is corrupt; run `cerys-desktop auth reset`") from exc
        return bool(data.get("hash"))

    def username(self) -> str:
        try:
            return str(_read_json(self.credentials).get("username") or "owner")
        except (FileNotFoundError, json.JSONDecodeError, AuthError, OSError):
            return "owner"

    def enrol(self, username: str, password: str) -> None:
        """Create the one local credential. Refuses to overwrite."""
        if self.has_credential():
            raise AuthError("a local login already exists; use change_password or reset")
        username = (username or "owner").strip() or "owner"
        self._check_new_password(password, password)
        now = self._clock()
        _write_json(self.credentials, {
            "schema": SCHEMA,
            "username": username,
            "hash": _hash_password(password),
            "created_at": now,
            "updated_at": now,
        })

    def change_password(self, old_password: str, new_password: str, *,
                        rekey: Callable[[Callable[[], None]], None] | None = None) -> None:
        """Replace the password. ``rekey`` gets the final write as a function and runs it together with its own
        (shared/auth/password.py re-wraps the state key there); if it raises, the old password stays."""
        self._check_not_locked()
        data = _read_json(self.credentials)
        if not _verify_password(str(data.get("hash") or ""), old_password):
            backoff = self._record_failure()
            raise AuthError("login failed", retry_after=backoff)
        self._check_new_password(new_password, new_password)
        data["hash"] = _hash_password(new_password)
        data["updated_at"] = self._clock()

        def store() -> None:
            _write_json(self.credentials, data)

        if rekey is None:
            store()
        else:
            rekey(store)
        self._clear_attempts()

    def reset(self, *, confirm: bool = False) -> None:
        """Delete the credential and any session (no recovery)."""
        if not confirm:
            raise AuthError("reset requires explicit confirmation")
        _remove(self.credentials)
        _remove(self.session_file)
        _remove(self.attempts)

    # -- login ----------------------------------------------------------
    def verify(self, password: str) -> Session:
        """Verify the password and write a session file.

        Raises ``AuthError`` with a ``retry_after`` while backing off. The core
        never sleeps; the caller decides whether to wait.
        """
        self._check_not_locked()
        data = _read_json(self.credentials)
        if not _verify_password(str(data.get("hash") or ""), password):
            backoff = self._record_failure()
            raise AuthError("login failed", retry_after=backoff)
        self._clear_attempts()
        if _outdated(str(data["hash"])):
            try:
                data["hash"] = _hash_password(password)
                _write_json(self.credentials, data)
            except (AuthError, OSError):
                pass                    # the old hash still works; the next login tries again
        return self._new_session(str(data.get("username") or "owner"))

    def check_session(self, *, touch: bool = True) -> Session | None:
        """Return the live session, or ``None`` if absent/expired.

        A session that expires is deleted. ``touch`` refreshes the idle clock;
        read-only checks may pass ``touch=False``.
        """
        try:
            data = _read_json(self.session_file)
        except FileNotFoundError:
            return None
        except (json.JSONDecodeError, AuthError):
            _remove(self.session_file)
            return None
        now = self._clock()
        try:
            expires_at = float(data["expires_at"])
            idle_expires_at = float(data["idle_expires_at"])
            created_at = float(data["created_at"])
            username = str(data["username"])
            token = str(data["token"])
        except (KeyError, TypeError, ValueError):
            _remove(self.session_file)
            return None
        if (now >= expires_at or now >= idle_expires_at or len(token) != 64
                or data.get("uid") != os.getuid()):
            _remove(self.session_file)
            return None
        if touch:
            data["last_seen"] = now
            data["idle_expires_at"] = min(expires_at, now + self._idle())
            _write_json(self.session_file, data)
            idle_expires_at = float(data["idle_expires_at"])
        return Session(username=username, token=token, created_at=created_at,
                       expires_at=expires_at, idle_expires_at=idle_expires_at)

    def unlock(self, password: str) -> Session:
        return self.verify(password)

    def lock(self) -> bool:
        """Forget the current unlock. Returns whether a session existed."""
        return _remove(self.session_file)

    # -- failures -------------------------------------------------------
    def retry_after(self) -> float:
        try:
            data = _read_json(self.attempts)
        except (FileNotFoundError, json.JSONDecodeError, ValueError, TypeError, AuthError, OSError):
            return 0.0
        try:
            until = float(data.get("locked_until") or 0)
        except (TypeError, ValueError):
            return 0.0
        return max(0.0, until - self._clock())

    def attempt(self, check: Callable[[], bool]) -> None:
        """Run a second password check (the state key's) under login's backoff.

        ``check`` returns False for a wrong password. One counter for both, so
        neither can be used to guess without waiting.
        """
        self._check_not_locked()
        if not check():
            raise AuthError("wrong password", retry_after=self._record_failure())
        self._clear_attempts()

    def _check_not_locked(self) -> None:
        wait = self.retry_after()
        if wait > 0:
            raise AuthError("too many failed attempts", retry_after=wait)

    def _record_failure(self) -> float:
        now = self._clock()
        _ensure_dir(self.attempts.parent)
        lock_path = self.attempts.with_name(self.attempts.name + ".lock")
        lock_fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, FILE_MODE)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            try:
                data = _read_json(self.attempts)
            except (FileNotFoundError, json.JSONDecodeError, ValueError, TypeError, AuthError, OSError):
                data = {}
            failures = int(data.get("failures") or 0) + 1
            backoff = min(MAX_BACKOFF, 2 ** (failures - 1))
            _write_json(self.attempts, {
                "schema": SCHEMA, "failures": failures,
                "last": now, "locked_until": now + backoff,
            })
            return float(backoff)
        finally:
            with contextlib.suppress(OSError):
                fcntl.flock(lock_fd, fcntl.LOCK_UN)
            os.close(lock_fd)

    def _clear_attempts(self) -> None:
        _remove(self.attempts)

    # -- helpers --------------------------------------------------------
    @staticmethod
    def _check_new_password(password: str, confirm: str) -> None:
        if not isinstance(password, str) or password != confirm:
            raise AuthError("passwords do not match")
        length = len(password.encode("utf-8", "strict"))
        if length < MIN_PASSWORD:
            raise AuthError(f"password must be at least {MIN_PASSWORD} characters")
        if length > MAX_PASSWORD:
            raise AuthError("password is too long")

    def _new_session(self, username: str) -> Session:
        now = self._clock()
        data = {
            "schema": SCHEMA,
            "username": username,
            "token": secrets.token_hex(32),
            "uid": os.getuid(),
            "created_at": now,
            "last_seen": now,
            "expires_at": now + SESSION_TTL,
            "idle_expires_at": now + self._idle(),
        }
        _write_json(self.session_file, data)
        return Session(username=username, token=data["token"], created_at=now,
                       expires_at=data["expires_at"],
                       idle_expires_at=data["idle_expires_at"])


# ---------------------------------------------------------------------------
# Entry-point helpers
# ---------------------------------------------------------------------------
def is_unlocked(gate: EntryGate | None = None) -> bool:
    return (gate or EntryGate()).check_session() is not None


def lock(gate: EntryGate | None = None) -> bool:
    return (gate or EntryGate()).lock()


def prompt_login(gate: EntryGate | None = None, *,
                 input_fn: Callable[[str], str] = input,
                 password_fn: Callable[[str], str] | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 stream=None) -> Session:
    """Line-oriented login/enrolment used by ``--cli`` and non-TUI callers.

    The password is read with ``getpass`` (never echoed). No password is printed.
    """
    import getpass
    import sys

    gate = gate or EntryGate()
    out = stream or sys.stderr
    read_secret = password_fn or getpass.getpass

    live = gate.check_session()
    if live is not None:
        return live

    if not gate.has_credential():
        print("Cerys Desktop — first run: set the local login.", file=out)
        username = input_fn("Name [owner]: ").strip() or "owner"
        while True:
            first = read_secret("Password: ")
            second = read_secret("Repeat password: ")
            if first != second:
                print("  passwords do not match", file=out)
                continue
            try:
                gate.enrol(username, first)
                return gate.verify(first)
            except AuthError as exc:
                if "do not match" in str(exc) or "at least" in str(exc):
                    print(f"  {exc}", file=out)
                    continue
                raise

    username = gate.username()
    while True:
        wait = gate.retry_after()
        if wait > 0:
            print(f"Too many failed attempts — wait {wait:.0f}s.", file=out)
            sleep(wait)
        try:
            password = read_secret(f"Password for {username}: ")
            return gate.verify(password)
        except AuthError as exc:
            if exc.retry_after > 0:
                sleep(exc.retry_after)
            print(f"Login failed for {username}.", file=out)


__all__ = [
    "AuthError", "EntryGate", "Session", "is_unlocked", "lock", "prompt_login",
    "state_root", "runtime_root", "SESSION_TTL", "SESSION_IDLE", "MIN_PASSWORD",
]
