"""Explicit sealed snapshots for app SQLite databases.

This is the stopped-writer path for stores whose schema we do not own or do not
want to half-seal: other programs' workspaces, ChromaDB, and first-party app DBs while
their declared-column migration is still being designed.

The API is deliberately one database at a time, by explicit path. It never
walks a directory, follows a symlink, or seals a file that is not SQLite.

At rest::

    <db>.enc        SEAL1 || nonce || ciphertext of a consistent SQLite image
    <db>            absent

While an app runs it opens the plaintext database. A clean stop runs ``seal``
again; a crash can leave the plaintext file behind. The CLI reports that state
instead of pretending a crash-proof seal exists.
"""

from __future__ import annotations

import os
import sqlite3
import stat
import tempfile
from pathlib import Path

from . import state_crypto

SUFFIX = ".enc"
SQLITE_HEADER = b"SQLite format 3\x00"


class SealedStoreError(state_crypto.StateCryptoError):
    """A refusal safe to show a human; never contains content or the key."""


def _state_key(root: Path | str | None = None) -> bytes:
    keyfile = state_crypto.key_path(root)
    if not keyfile.exists():
        raise SealedStoreError("no state key; run `cerys-desktop state init` first")
    key = state_crypto.load_runtime_key(root)
    if key is None:
        raise SealedStoreError("state is locked; run `cerys-desktop state unlock` first")
    return key


def _private_file(path: Path) -> None:
    if path.is_symlink():
        raise SealedStoreError("store must not be a symlink")
    try:
        info = path.stat()
    except OSError as exc:
        raise SealedStoreError(f"cannot inspect store: {exc}") from exc
    if not stat.S_ISREG(info.st_mode):
        raise SealedStoreError("store is not a regular file")
    if info.st_uid != os.getuid():
        raise SealedStoreError("store belongs to another user")
    if stat.S_IMODE(info.st_mode) & 0o077:
        os.chmod(path, 0o600)


def _ensure_parent(path: Path) -> None:
    parent = path.parent
    if parent.is_symlink():
        raise SealedStoreError("store directory must not be a symlink")
    parent.mkdir(parents=True, exist_ok=True)
    info = parent.stat()
    if info.st_uid != os.getuid():
        raise SealedStoreError("store directory belongs to another user")
    if stat.S_IMODE(info.st_mode) & 0o077:
        os.chmod(parent, 0o700)


def _write_private(path: Path, data: bytes) -> None:
    _ensure_parent(path)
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


def _snapshot(path: Path) -> bytes:
    """Return a consistent SQLite image while blocking writers.

    The checkpoint must be able to truncate the WAL; a busy result means a
    reader/writer is active, so we refuse instead of copying a mixed image.
    A write transaction then blocks any writer while the main file is read.
    """
    try:
        source = sqlite3.connect(str(path), timeout=0)
    except sqlite3.Error as exc:
        raise SealedStoreError(f"cannot open store: {exc}") from exc
    try:
        try:
            row = source.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        except sqlite3.OperationalError as exc:
            raise SealedStoreError(
                "store is in use; stop the owning app first") from exc
        if row is not None and int(row[0]) != 0:
            raise SealedStoreError(
                "store is in use; stop the owning app first")
        try:
            source.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise SealedStoreError(
                "store is in use; stop the owning app first") from exc
        try:
            data = path.read_bytes()
        finally:
            try:
                source.rollback()
            except sqlite3.Error:
                pass
    finally:
        source.close()
    if not data.startswith(SQLITE_HEADER):
        raise SealedStoreError("snapshot is not a SQLite database")
    return bytes(data)

def status(path: Path | str) -> dict:
    target = Path(path).expanduser()
    sealed = target.with_name(target.name + SUFFIX)
    plaintext = target.is_file() and not target.is_symlink()
    sealed_ok = sealed.is_file() and not sealed.is_symlink()
    return {
        "schema": 1,
        "path": str(target),
        "plaintext": plaintext,
        "sealed": sealed_ok,
        "plaintext_bytes": target.stat().st_size if plaintext else 0,
        "sealed_bytes": sealed.stat().st_size if sealed_ok else 0,
    }


def seal(path: Path | str, *, root: Path | str | None = None,
         key: bytes | None = None) -> dict:
    """Seal one stopped SQLite database. The plaintext is removed only after the
    sealed copy decrypts and matches the snapshot."""
    target = Path(path).expanduser()
    _private_file(target)
    _ensure_parent(target)
    with target.open("rb") as handle:
        if handle.read(len(SQLITE_HEADER)) != SQLITE_HEADER:
            raise SealedStoreError("store is not a SQLite database")
    sealed = target.with_name(target.name + SUFFIX)
    if sealed.is_symlink():
        raise SealedStoreError("sealed store must not be a symlink")
    key = key or _state_key(root)
    snapshot = _snapshot(target)
    blob = state_crypto.encrypt_blob(key, snapshot)
    if state_crypto.decrypt_blob(key, blob) != snapshot:
        raise SealedStoreError("sealed store failed verification; plaintext kept")
    _write_private(sealed, blob)
    # Verify the file on disk, not just the in-memory blob.
    if state_crypto.decrypt_blob(key, sealed.read_bytes()) != snapshot:
        raise SealedStoreError("sealed store failed on-disk verification")
    for suffix in ("", "-wal", "-shm", "-journal"):
        candidate = Path(str(target) + suffix)
        try:
            candidate.unlink()
        except FileNotFoundError:
            pass
    return {
        "schema": 1,
        "path": str(target),
        "sealed": str(sealed),
        "bytes": len(snapshot),
        "plaintext_removed": not target.exists(),
    }


def unseal(path: Path | str, *, root: Path | str | None = None,
           key: bytes | None = None, force: bool = False) -> dict:
    """Restore one sealed database for a stopped app. The `.enc` file is kept
    as a recovery snapshot; sealing again replaces it."""
    target = Path(path).expanduser()
    sealed = target.with_name(target.name + SUFFIX)
    if not sealed.is_file() or sealed.is_symlink():
        raise SealedStoreError("no sealed store at " + str(sealed))
    if target.exists() and not force:
        raise SealedStoreError(
            "plaintext store already exists; stop the app or pass --force")
    _ensure_parent(target)
    key = key or _state_key(root)
    try:
        snapshot = state_crypto.decrypt_blob(key, sealed.read_bytes())
    except state_crypto.StateCryptoError as exc:
        raise SealedStoreError(f"cannot open sealed store: {exc}") from exc
    if not snapshot.startswith(SQLITE_HEADER):
        raise SealedStoreError("sealed store is not a SQLite database")
    for suffix in ("-wal", "-shm", "-journal"):
        candidate = Path(str(target) + suffix)
        try:
            if not candidate.is_symlink():
                candidate.unlink()
        except FileNotFoundError:
            pass
    _write_private(target, snapshot)
    return {
        "schema": 1,
        "path": str(target),
        "plaintext": True,
        "bytes": len(snapshot),
        "sealed_kept": sealed.is_file(),
    }
