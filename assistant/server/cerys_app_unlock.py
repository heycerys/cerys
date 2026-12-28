"""Opening Cerys Desktop's encrypted data from the phone.

Cerys Desktop locks itself while the owner is out, which is when they use the phone. With the Cerys Desktop password, the phone opens the data
key for itself: it is kept in this process's memory and nowhere else. The shared runtime key is not written, so the desktop and
every other program stay locked.

- It ends 15 minutes after the last use, 12 hours after the unlock, on "Lock now", and when this service stops. The clock also
  counts the time this computer sleeps.
- Wrong passwords share the desktop login's counter and backoff (Cerys Desktop's EntryGate), so neither side helps guessing the other.
- The password is never kept, logged or repeated. The key's own memory is overwritten when it is dropped, as well as Python
  allows: copies made while decrypting may stay in memory for a while.
- While it is open, her Planner tools work in the phone's chats too.
"""
from __future__ import annotations

import logging
import math
import threading
import time

from . import cerys_app_link

IDLE_S, MAX_S = 15 * 60, 12 * 3600
log = logging.getLogger("assistant.cerys-desktop")


class UnlockError(Exception):
    """Safe to show. `wait`: seconds until the next try, or 0."""

    def __init__(self, message: str, wait: int = 0):
        super().__init__(message)
        self.wait = wait


def _clock() -> float:
    return time.clock_gettime(time.CLOCK_BOOTTIME)       # not monotonic(): that one stands still during a suspend


class PhoneKey:
    def __init__(self, clock=_clock):
        self._clock = clock
        self._lock = threading.RLock()
        self._trying = threading.Lock()
        self._key: bytearray | None = None
        self._ends_idle = self._ends = 0.0
        self._round = 0                         # goes up with every lock, so a lock during a slow unlock wins
        self._timer: threading.Timer | None = None

    def key(self) -> bytes | None:
        """The key, and the idle time starts again. None when the phone hasn't unlocked it."""
        with self._lock:
            if not self._open():
                return None
            self._ends_idle = self._clock() + IDLE_S
            return bytes(self._key)

    def peek(self) -> bytes | None:
        """The key without starting the idle time again, for a page that refreshes by itself."""
        with self._lock:
            return bytes(self._key) if self._open() else None

    def _open(self) -> bool:
        if self._key is not None and self._clock() >= min(self._ends_idle, self._ends):
            self.lock()
        return self._key is not None

    def lock(self) -> None:
        with self._lock:
            self._round += 1
            if self._key is not None:
                self._key[:] = bytes(len(self._key))
                self._key = None
                log.info("Cerys Desktop's data is locked for the phone")
            if self._timer is not None:
                self._timer.cancel()
                self._timer = None

    def state(self) -> dict:
        """For the app: {"cerys-desktop", "encryption": "none" | "locked" | "open", "minutes_left",
        "by": "phone" | "computer" | ""}. While Cerys Desktop is unlocked on the computer, it is open here too. Looking is not using."""
        try:
            crypto = cerys_app_link.shared("state_crypto")
        except ImportError:
            return {"app": False, "encryption": "none", "minutes_left": 0, "by": ""}
        if not crypto.key_path().exists():
            self.lock()
            return {"app": True, "encryption": "none", "minutes_left": 0, "by": ""}
        with self._lock:
            if not self._open():
                there = crypto.runtime_key_path().exists()
                return {"app": True, "encryption": "open" if there else "locked", "minutes_left": 0,
                        "by": "computer" if there else ""}
            left = min(self._ends_idle, self._ends) - self._clock()
            return {"app": True, "encryption": "open", "minutes_left": max(1, math.ceil(left / 60)), "by": "phone"}

    def unlock(self, password: object) -> dict:
        """Slow on purpose (Argon2id): run it in a thread."""
        if not isinstance(password, str) or not password or len(password) > 1024:
            raise UnlockError("enter your Cerys Desktop password")
        try:
            crypto, gate = cerys_app_link.shared("state_crypto"), cerys_app_link.shared("auth.entry_gate")
        except ImportError:
            raise UnlockError("Cerys Desktop isn't installed on your computer") from None
        if not crypto.key_path().exists():
            raise UnlockError("your data isn't encrypted, so there is nothing to unlock")
        if not self._trying.acquire(blocking=False):
            raise UnlockError("an unlock is already running")
        try:
            with self._lock:
                started = self._round
            found: list[bytes] = []

            def check() -> bool:
                try:
                    found.append(crypto.unwrap_key(password, crypto._read_private(crypto.key_path())))
                    return True
                except crypto.WrongPassword:
                    return False
            try:
                gate.EntryGate().attempt(check)
            except gate.AuthError as err:
                wait = math.ceil(err.retry_after)
                raise UnlockError("that password is wrong" if str(err) == "wrong password" else str(err), wait) from None
            except (crypto.StateCryptoError, OSError):
                raise UnlockError("the key file on your computer can't be read") from None
            with self._lock:
                if self._round != started:
                    raise UnlockError("it was locked again meanwhile")
                now = self._clock()
                self._key = bytearray(found[0])
                self._ends_idle, self._ends = now + IDLE_S, now + MAX_S
                self._watch()
            log.info("Cerys Desktop's data is open for the phone")
            return self.state()
        finally:
            self._trying.release()

    def _watch(self) -> None:
        """Drop the key when its time is over, also when nobody asks for it."""
        if self._timer is not None:
            self._timer.cancel()
        self._timer = threading.Timer(30, self._tick)
        self._timer.daemon = True
        self._timer.start()

    def _tick(self) -> None:
        with self._lock:
            if self._open():
                self._watch()


phone = PhoneKey()
