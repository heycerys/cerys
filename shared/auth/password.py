"""Changing the login password, and the state key's with it (ADR-0030, ADR-0034).

The owner has one password for both. The login keeps a hash of it; the encrypted data's key is wrapped with it. Both
files change here in one step, or neither does. If the computer loses power exactly between the two, the login still
has the old password and the data the new one: nothing is lost, and the cockpit asks for the data's password.
"""

from __future__ import annotations

import os
from typing import Callable

from .. import state_crypto
from .entry_gate import AuthError, EntryGate, _ensure_dir

try:
    import fcntl
except ImportError:  # pragma: no cover - platform
    fcntl = None


class DataPasswordNeeded(AuthError):
    """The state key has a password of its own, so changing it takes that one too."""


def change_password(gate: EntryGate, old: str, new: str, *, data_password: str | None = None) -> None:
    """Change the login and re-wrap the state key, if there is one. Wrong guesses use the login's backoff."""
    _ensure_dir(gate.root)
    fd = os.open(gate.root / "password.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        if fcntl is not None:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise AuthError("the password is being changed somewhere else") from None
        key = state_crypto.key_path()
        rekey = _rekey(gate, data_password or old, new, bool(data_password)) \
            if key.exists() or key.is_symlink() else None
        gate.change_password(old, new, rekey=rekey)
    except UnicodeError:
        raise AuthError("that password has a character that can't be used") from None    # its text holds the password
    except state_crypto.StateCryptoError as exc:
        raise AuthError(f"the password was not changed: {exc}") from exc
    except OSError as exc:
        raise AuthError(f"the password was not changed: {exc.strerror or 'the disk refused it'}") from None
    finally:
        os.close(fd)


def _rekey(gate: EntryGate, data_password: str, new: str, given: bool) -> Callable[[Callable[[], None]], None]:
    def run(store: Callable[[], None]) -> None:
        try:
            state_crypto.rewrap_state_key(data_password, new, store)
        except state_crypto.WrongPassword:
            if not given:
                raise DataPasswordNeeded("your encrypted data has a different password; enter that one too") from None
            raise AuthError("wrong password for the encrypted data", retry_after=gate._record_failure()) from None
    return run
