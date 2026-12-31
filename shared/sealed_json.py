"""One small private JSON file that follows the state key.

Without a state key it is ``<name>`` in plain text (0600). With one, new content goes to ``<name>.enc`` and the plain file is
removed after the sealed one has been read back. While the state is locked nothing is read or written: an empty answer would
look like "there is nothing", and the next save would replace what is there.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import state_crypto


class Locked(ValueError):
    """The file is encrypted and the state is locked."""


class Unreadable(ValueError):
    """The file is there but can't be opened. It is left as it is."""


def sealed_path(path: Path) -> Path:
    return path.with_name(path.name + ".enc")


def _key(what: str) -> bytes | None:
    if not state_crypto.key_path().exists():
        return None
    try:
        key = state_crypto.load_runtime_key()
    except state_crypto.StateCryptoError as exc:
        raise Locked(str(exc)) from exc
    if key is None:
        raise Locked(f"{what} is encrypted and locked; unlock your data first")
    return key


def load(path: Path, what: str, *, max_bytes: int) -> dict[str, Any] | None:
    """The object in the file, or None when there is none. ``what`` names it in an error."""
    sealed = sealed_path(path)
    if not sealed.exists() and not sealed.is_symlink():
        return None if not path.exists() else _plain(path, what, max_bytes)
    key = _key(what)
    if key is None:
        raise Unreadable(f"{what} is encrypted, but this copy has no state key")
    try:
        return _object(state_crypto.read_sealed_file(sealed, key), what, max_bytes)
    except (OSError, state_crypto.StateCryptoError) as exc:
        raise Unreadable(f"{what} can't be read; it was left as it is") from exc


def _plain(path: Path, what: str, max_bytes: int) -> dict[str, Any]:
    try:
        return _object(state_crypto._read_private(path), what, max_bytes)
    except (OSError, state_crypto.StateCryptoError) as exc:
        raise Unreadable(f"{what} can't be read; it was left as it is") from exc


def _object(raw: bytes, what: str, max_bytes: int) -> dict[str, Any]:
    try:
        data = json.loads(raw) if len(raw) <= max_bytes else None
    except (ValueError, RecursionError):
        data = None
    if not isinstance(data, dict):
        raise Unreadable(f"{what} is damaged; it was left as it is")
    return data


def save(path: Path, data: dict[str, Any], what: str, *, max_bytes: int) -> None:
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > max_bytes:
        raise ValueError(f"{what} is too big to save")
    key = _key(what)
    try:
        if key is None:
            if sealed_path(path).exists() or sealed_path(path).is_symlink():
                raise Unreadable(f"{what} is encrypted, but this copy has no state key")
            state_crypto._write_private(path, raw)
            return
        state_crypto.write_sealed_file(sealed_path(path), key, raw)
        if state_crypto.read_sealed_file(sealed_path(path), key) != raw:
            raise ValueError(f"the encrypted copy of {what} did not read back; nothing was removed")
        path.unlink(missing_ok=True)
    except (OSError, state_crypto.StateCryptoError) as exc:
        raise ValueError(f"{what} can't be saved: {exc}") from exc


def remove(path: Path) -> None:
    """Delete the file, sealed or not. Works while locked: the owner asked for it to be gone."""
    for candidate in (path, sealed_path(path)):
        candidate.unlink(missing_ok=True)
