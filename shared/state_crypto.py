"""Encrypted state at rest — key lifecycle and file primitive.

This is the phase-1 foundation, not a migration of existing data:

* a random 32-byte state key is generated once and stored **wrapped** under
  Argon2id(password) at ``$XDG_STATE_HOME/cerys-desktop/keys/state.key`` (0600);
* ``unlock`` writes the raw key to a session-scoped, owner-only runtime file
  (``$XDG_RUNTIME_DIR/cerys-desktop/state.key``, 0600) that lives in memory, never on the
  disk beside the wrapped one (``key_home``); ``lock`` removes it;
* files are encrypted with libsodium secretbox (XSalsa20-Poly1305) and a
  random 24-byte nonce, with a versioned magic header;
* nothing is deleted or rewritten until a caller explicitly asks for it.

The raw runtime key is readable by a same-UID process, exactly like the entry
gate session. This protects a locked disk/laptop and a locked
session, not a compromised account.
"""

from __future__ import annotations

import ctypes
import ctypes.util
import os
import secrets
import stat
import struct
import tempfile
from pathlib import Path
from typing import Any, Callable

MAGIC_FILE = b"SEAL1"
MAGIC_KEY = b"SEALK2"                   # says itself how hard its password was hashed
MAGIC_KEY_1 = b"SEALK1"                 # the first format: always LEGACY
SCHEMA = 1

KEY_BYTES = 32
NONCE_BYTES = 24
MAC_BYTES = 16
SALT_BYTES = 16

# Argon2id for a new wrapped key: libsodium's "moderate". Whoever has the file can guess for ever, so every guess has to
# cost. The numbers are written into the file: raising them later leaves older files readable.
OPSLIMIT = 3
MEMLIMIT = 256 * 1024 * 1024
LEGACY = (2, 64 * 1024 * 1024)
MAX_OPSLIMIT, MAX_MEMLIMIT = 16, 1024 * 1024 * 1024      # a damaged file must not eat the computer
ALG_ARGON2ID13 = 2
_COST = struct.Struct(">II")            # passes, memory in KiB

MIN_PASSWORD = 8
MAX_PASSWORD = 1024
MAX_PLAINTEXT = 256 * 1024 * 1024


class StateCryptoError(RuntimeError):
    """A refusal safe to show a human; never contains the password or key.

    It is a ``RuntimeError`` so the UIs that already catch
    ``RuntimeError`` surface it instead of a traceback.
    """


class WrongPassword(StateCryptoError):
    """The password does not open the wrapped key (or the key file is damaged:
    authenticated encryption cannot tell the two apart)."""


# ---------------------------------------------------------------------------
# libsodium FFI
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
    for name in candidates:
        try:
            lib = ctypes.CDLL(name)
            break
        except OSError:
            continue
    if lib is None:  # pragma: no cover - platform
        raise StateCryptoError("libsodium is not available")
    lib.sodium_init.restype = ctypes.c_int
    if lib.sodium_init() < 0:  # pragma: no cover - platform
        raise StateCryptoError("libsodium failed to initialise")
    lib.crypto_pwhash.argtypes = [
        ctypes.c_void_p, ctypes.c_ulonglong, ctypes.c_char_p,
        ctypes.c_ulonglong, ctypes.c_char_p, ctypes.c_ulonglong,
        ctypes.c_size_t, ctypes.c_int,
    ]
    lib.crypto_pwhash.restype = ctypes.c_int
    lib.crypto_secretbox_easy.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulonglong,
        ctypes.c_char_p, ctypes.c_char_p,
    ]
    lib.crypto_secretbox_easy.restype = ctypes.c_int
    lib.crypto_secretbox_open_easy.argtypes = [
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_ulonglong,
        ctypes.c_char_p, ctypes.c_char_p,
    ]
    lib.crypto_secretbox_open_easy.restype = ctypes.c_int
    lib.randombytes_buf.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    lib.randombytes_buf.restype = None
    lib.sodium_memzero.argtypes = [ctypes.c_void_p, ctypes.c_size_t]
    lib.sodium_memzero.restype = None
    _SODIUM = lib
    return lib


def _password_bytes(password: str) -> bytes:
    if not isinstance(password, str):
        raise StateCryptoError("state password is invalid")
    raw = password.encode("utf-8", "strict")
    if len(raw) < MIN_PASSWORD or len(raw) > MAX_PASSWORD:
        raise StateCryptoError(
            f"state password must be {MIN_PASSWORD}-{MAX_PASSWORD} UTF-8 bytes")
    return raw


def _key_bytes(key: bytes, label: str = "state key") -> bytes:
    if not isinstance(key, (bytes, bytearray)) or len(key) != KEY_BYTES:
        raise StateCryptoError(f"{label} must be {KEY_BYTES} bytes")
    return bytes(key)


# ---------------------------------------------------------------------------
# Primitives
# ---------------------------------------------------------------------------
def new_key() -> bytes:
    """A fresh random state key (not yet wrapped)."""
    return secrets.token_bytes(KEY_BYTES)


def derive_key(password: str, salt: bytes, opslimit: int | None = None, memlimit: int | None = None) -> bytes:
    """Argon2id(password, salt) -> 32-byte key. Slow on purpose."""
    if len(salt) != SALT_BYTES:
        raise StateCryptoError("state salt must be 16 bytes")
    lib = _sodium()
    raw = _password_bytes(password)
    pwd = ctypes.create_string_buffer(raw, len(raw))
    out = ctypes.create_string_buffer(KEY_BYTES)
    try:
        rc = lib.crypto_pwhash(out, KEY_BYTES, ctypes.cast(pwd, ctypes.c_char_p),
                               len(raw), salt, opslimit or OPSLIMIT, memlimit or MEMLIMIT,
                               ALG_ARGON2ID13)
        if rc != 0:
            raise StateCryptoError("could not derive the state key")
        return out.raw
    finally:
        lib.sodium_memzero(pwd, len(raw))
        lib.sodium_memzero(out, KEY_BYTES)


def _secretbox_encrypt(key: bytes, plaintext: bytes) -> bytes:
    key = _key_bytes(key)
    if len(plaintext) > MAX_PLAINTEXT:
        raise StateCryptoError("plaintext is too large")
    lib = _sodium()
    nonce = secrets.token_bytes(NONCE_BYTES)
    cipher = ctypes.create_string_buffer(len(plaintext) + MAC_BYTES)
    rc = lib.crypto_secretbox_easy(
        cipher, plaintext, len(plaintext), nonce, key)
    if rc != 0:
        raise StateCryptoError("could not encrypt state")
    return nonce + cipher.raw


def _secretbox_decrypt(key: bytes, sealed: bytes) -> bytes:
    key = _key_bytes(key)
    if len(sealed) < NONCE_BYTES + MAC_BYTES:
        raise StateCryptoError("sealed state is truncated")
    lib = _sodium()
    nonce = sealed[:NONCE_BYTES]
    cipher = sealed[NONCE_BYTES:]
    plain = ctypes.create_string_buffer(len(cipher) - MAC_BYTES)
    rc = lib.crypto_secretbox_open_easy(
        plain, cipher, len(cipher), nonce, key)
    if rc != 0:
        raise StateCryptoError("sealed state is not authentic")
    return plain.raw


def encrypt_blob(key: bytes, plaintext: bytes) -> bytes:
    """Versioned encrypted file payload: magic + nonce + ciphertext."""
    return MAGIC_FILE + _secretbox_encrypt(key, bytes(plaintext))


def decrypt_blob(key: bytes, blob: bytes) -> bytes:
    if not blob.startswith(MAGIC_FILE):
        raise StateCryptoError("not a Cerys Desktop sealed file")
    return _secretbox_decrypt(key, blob[len(MAGIC_FILE):])


def wrap_key(password: str, key: bytes) -> bytes:
    """Password-wrap a raw key: magic + cost + salt + nonce + ciphertext."""
    key = _key_bytes(key)
    salt = secrets.token_bytes(SALT_BYTES)
    derived = derive_key(password, salt)
    derived_buf = ctypes.create_string_buffer(derived, len(derived))
    try:
        return MAGIC_KEY + _COST.pack(OPSLIMIT, MEMLIMIT // 1024) + salt + _secretbox_encrypt(derived_buf.raw, key)
    finally:
        _sodium().sodium_memzero(derived_buf, len(derived))


def unwrap_key(password: str, blob: bytes) -> bytes:
    if blob.startswith(MAGIC_KEY):
        start = len(MAGIC_KEY) + _COST.size
        if len(blob) < start:
            raise StateCryptoError("wrapped state key is truncated")
        opslimit, kib = _COST.unpack(blob[len(MAGIC_KEY):start])
        memlimit = kib * 1024
        if not (1 <= opslimit <= MAX_OPSLIMIT and 8192 <= memlimit <= MAX_MEMLIMIT):
            raise StateCryptoError("wrapped state key asks for an impossible cost")
        body = blob[start:]
    elif blob.startswith(MAGIC_KEY_1):
        (opslimit, memlimit), body = LEGACY, blob[len(MAGIC_KEY_1):]
    else:
        raise StateCryptoError("not a Cerys Desktop wrapped state key")
    if len(body) < SALT_BYTES + NONCE_BYTES + MAC_BYTES + KEY_BYTES:
        raise StateCryptoError("wrapped state key is truncated")
    salt = body[:SALT_BYTES]
    try:
        _password_bytes(password)
    except (StateCryptoError, UnicodeError):
        # `from None`: a UnicodeError carries the password itself.
        raise WrongPassword("wrong state password") from None
    derived = derive_key(password, salt, opslimit, memlimit)
    derived_buf = ctypes.create_string_buffer(derived, len(derived))
    try:
        key = _secretbox_decrypt(derived_buf.raw, body[SALT_BYTES:])
    except StateCryptoError:
        raise WrongPassword("wrong state password") from None
    finally:
        _sodium().sodium_memzero(derived_buf, len(derived))
    if len(key) != KEY_BYTES:
        raise StateCryptoError("wrapped state key has the wrong size")
    return key


# ---------------------------------------------------------------------------
# Owner-only paths
# ---------------------------------------------------------------------------
def state_root(root: Path | str | None = None) -> Path:
    if root is not None:
        return Path(root).expanduser()
    base = os.environ.get("XDG_STATE_HOME")
    root_path = Path(base).expanduser() if base else Path.home() / ".local" / "state"
    return root_path / "cerys-desktop"


def runtime_root(root: Path | str | None = None) -> Path:
    if root is not None:
        return Path(root).expanduser()
    base = os.environ.get("XDG_RUNTIME_DIR")
    if base:
        return Path(base).expanduser() / "cerys-desktop"
    return state_root()


SESSIONS, MEMORY = Path("/run/user"), Path("/dev/shm")          # folders that Linux keeps in memory


def key_home(root: Path | str | None = None) -> Path:
    """Where the opened key lies. Some sessions have no XDG_RUNTIME_DIR (su, cron, a system without systemd). The key must not go to
    the disk then: it would lie beside the wrapped one, and stay there after a crash. The kernel looks in the same places
    (cerys_kernel/sealed.nim, runtimeKeyPath)."""
    if root is not None or os.environ.get("XDG_RUNTIME_DIR"):
        return runtime_root(root)
    session = SESSIONS / str(os.getuid())
    try:
        if stat.S_ISDIR(session.lstat().st_mode) and session.lstat().st_uid == os.getuid():
            return session / "cerys-desktop"
    except OSError:
        pass
    if MEMORY.is_dir():
        return MEMORY / f"cerys-desktop-{os.getuid()}"
    raise StateCryptoError("no memory-only folder for the runtime key (/run/user or /dev/shm); refusing to write it on disk")


def key_path(root: Path | str | None = None) -> Path:
    if root is None:
        override = os.environ.get("CERYS_APP_STATE_KEY_FILE")
        if override:
            return Path(override).expanduser()
    return state_root(root) / "keys" / "state.key"


def runtime_key_path(root: Path | str | None = None) -> Path:
    if root is None:
        override = os.environ.get("CERYS_APP_STATE_RUNTIME_KEY")
        if override:
            return Path(override).expanduser()
    return key_home(root) / "state.key"


def _drop_from_disk(root: Path | str | None = None) -> bool:
    """Remove an opened key that an older version left on the disk."""
    old = state_root(root) / "state.key"
    if not (old.is_file() or old.is_symlink()):
        return False
    try:
        runtime = runtime_key_path(root)
        if old.resolve() == runtime.resolve():
            return False
    except (StateCryptoError, OSError):
        pass
    try:
        old.unlink()
        return True
    except FileNotFoundError:
        return False


def _ensure_dir(path: Path) -> None:
    if path.is_symlink():
        raise StateCryptoError("state directory must not be a symlink")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        st = path.lstat()
    except OSError as exc:
        raise StateCryptoError(f"cannot inspect state directory: {exc}") from exc
    if not stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise StateCryptoError("state directory is not owned by this user")
    if stat.S_IMODE(st.st_mode) & 0o077:
        os.chmod(path, 0o700)


def _write_private(path: Path, data: bytes) -> None:
    _ensure_dir(path.parent)
    if path.is_symlink():
        raise StateCryptoError("state file must not be a symlink")
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    owned = True
    try:
        os.fchmod(fd, 0o600)
        owned = False
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    finally:
        if owned:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _read_private(path: Path) -> bytes:
    if path.is_symlink():
        raise StateCryptoError("state file must not be a symlink")
    try:
        st = path.stat()
    except OSError as exc:
        raise StateCryptoError(f"cannot read state file: {exc}") from exc
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
        raise StateCryptoError("state file is not owned by this user")
    if stat.S_IMODE(st.st_mode) & 0o077:
        os.chmod(path, 0o600)
    return path.read_bytes()


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------
def init_state_key(password: str, *, root: Path | str | None = None) -> Path:
    """Create the wrapped key once. Refuses to overwrite (that would orphan
    every encrypted file)."""
    path = key_path(root)
    if path.exists() or path.is_symlink():
        raise StateCryptoError(f"a state key already exists: {path}")
    key = new_key()
    _write_private(path, wrap_key(password, key))
    return path


def unlock_state_key(password: str, *, root: Path | str | None = None) -> bytes:
    """Unwrap the key and write the session runtime copy. An older key file is wrapped again at today's cost."""
    wrapped = _read_private(key_path(root))
    key = unwrap_key(password, wrapped)
    _write_private(runtime_key_path(root), key)
    _drop_from_disk(root)
    if wrapped.startswith(MAGIC_KEY_1):
        try:
            rewrap_state_key(password, password, lambda: None, root=root)
        except (StateCryptoError, OSError):
            pass                        # the old file still opens; the next unlock tries again
    return key


def _sync_dir(path: Path) -> None:
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def rewrap_state_key(old_password: str, new_password: str, commit: Callable[[], None], *,
                     root: Path | str | None = None) -> None:
    """Put the same state key under a new password, together with ``commit``.

    ``commit`` stores whatever has to change with it (the login). The data key itself never changes, so every sealed
    file stays readable. The new key file is written, read back and opened before it takes the old one's place, and
    the old one returns if ``commit`` fails. There is always one complete key file, whatever interrupts this.
    """
    path = key_path(root)
    before = _read_private(path)
    key = unwrap_key(old_password, before)
    staged = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.new")
    try:
        _write_private(staged, wrap_key(new_password, key))
        if unwrap_key(new_password, _read_private(staged)) != key:
            raise StateCryptoError("the new key file could not be checked; nothing was changed")
        os.replace(staged, path)
        _sync_dir(path.parent)
        try:
            commit()
        except BaseException:
            _write_private(path, before)
            _sync_dir(path.parent)
            raise
    finally:
        try:
            staged.unlink()
        except FileNotFoundError:
            pass


def load_runtime_key(root: Path | str | None = None) -> bytes | None:
    """The session key, or None when locked. Never prompts."""
    path = runtime_key_path(root)
    if not path.exists():
        return None
    key = _read_private(path)
    if len(key) != KEY_BYTES:
        raise StateCryptoError("runtime state key has the wrong size")
    return key


def lock_state(root: Path | str | None = None) -> bool:
    dropped = _drop_from_disk(root)
    try:
        runtime_key_path(root).unlink()
        return True
    except (FileNotFoundError, StateCryptoError):
        return dropped


def status(root: Path | str | None = None) -> dict[str, Any]:
    key = key_path(root)
    try:
        runtime = runtime_key_path(root)
        unlocked = runtime.exists()
        runtime_str = str(runtime)
    except StateCryptoError:
        unlocked = False
        runtime_str = ""
    return {
        "schema": SCHEMA,
        "keyfile": str(key),
        "keyfile_present": key.exists(),
        "unlocked": unlocked,
        "runtime_key": runtime_str,
    }


# ---------------------------------------------------------------------------
# File helpers (explicit output; never delete the input)
# ---------------------------------------------------------------------------
def write_sealed_file(path: Path | str, key: bytes, plaintext: bytes) -> Path:
    """Atomically write ``plaintext`` as a sealed file at ``path`` (0600).

    Callers that own a store format (dossiers, evidence, indexes) use this
    instead of re-implementing the atomic private write.
    """
    target = Path(path).expanduser()
    _write_private(target, encrypt_blob(key, bytes(plaintext)))
    return target


def read_sealed_file(path: Path | str, key: bytes) -> bytes:
    """Read and authenticate one sealed file; a refusal is never partial data."""
    return decrypt_blob(key, _read_private(Path(path).expanduser()))


def encrypt_file(path: Path | str, key: bytes, *,
                 output: Path | str | None = None) -> Path:
    source = Path(path).expanduser()
    if source.is_symlink() or not source.is_file():
        raise StateCryptoError("encrypt source must be a regular file")
    if source.stat().st_size > MAX_PLAINTEXT:
        raise StateCryptoError("encrypt source is too large")
    target = Path(output).expanduser() if output else source.with_name(
        source.name + ".enc")
    _write_private(target, encrypt_blob(key, source.read_bytes()))
    return target


def decrypt_file(path: Path | str, key: bytes, *,
                 output: Path | str | None = None) -> Path:
    source = Path(path).expanduser()
    if source.is_symlink() or not source.is_file():
        raise StateCryptoError("decrypt source must be a regular file")
    target = Path(output).expanduser() if output else source.with_name(
        source.name + ".plain")
    _write_private(target, decrypt_blob(key, _read_private(source)))
    return target
