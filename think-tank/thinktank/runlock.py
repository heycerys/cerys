"""One run at a time across processes: the dashboard, `run.py` and Cerys Desktop's Think Tank tab share one lock.

The lock is an flock on data/run.lock (0600). The kernel drops it when the holding process ends, even if it crashes,
so a stale lock can't block the next run. The file says which run holds it (run id, industry, where it started),
for the "a run is already in progress" message; it holds nothing else.
"""

from __future__ import annotations

import fcntl
import json
import os
from contextlib import contextmanager
from typing import Any, Iterator

from . import config as _config
from .utils import now_iso

LOCK_NAME = "run.lock"
COUNCIL_LOCK = "council.lock"                     # one council at a time, separate from runs (see council.py)


class RunBusy(RuntimeError):
    """Another process holds the run lock. `.holder` is what it wrote (may be {})."""

    def __init__(self, holder: dict[str, Any]):
        self.holder = holder
        rid = holder.get("run_id") or "unknown"
        where = holder.get("where") or "another process"
        super().__init__(f"A run is already in progress ({rid}, from {where}).")


def _path(name: str = LOCK_NAME):
    return _config.DATA_DIR / name                 # looked up each time (tests move the data folder)


def _open(name: str = LOCK_NAME) -> int:
    _config.ensure_dirs()
    fd = os.open(_path(name), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        os.fchmod(fd, 0o600)
    except OSError:
        pass
    return fd


def _read(fd: int) -> dict[str, Any]:
    try:
        os.lseek(fd, 0, os.SEEK_SET)
        data = json.loads(os.read(fd, 4096).decode("utf-8") or "{}")
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError, UnicodeDecodeError):
        return {}


@contextmanager
def hold(run_id: str, industry: str, where: str, name: str = LOCK_NAME) -> Iterator[None]:
    """Hold the run lock for one run (or ``name``, e.g. the council lock), or raise RunBusy at once."""
    fd = _open(name)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RunBusy(_read(fd)) from None
        info = {"run_id": run_id, "industry": industry, "where": where, "pid": os.getpid(), "started_at": now_iso()}
        os.ftruncate(fd, 0)
        os.lseek(fd, 0, os.SEEK_SET)
        os.write(fd, json.dumps(info).encode("utf-8"))
        try:
            yield
        finally:
            try:
                os.ftruncate(fd, 0)
            except OSError:
                pass
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def current(name: str = LOCK_NAME) -> dict[str, Any] | None:
    """What holds the lock now (a running run somewhere), or None when no run is going."""
    try:
        fd = _open(name)
    except OSError:
        return None
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return _read(fd) or {"run_id": None}
        fcntl.flock(fd, fcntl.LOCK_UN)
        return None
    finally:
        os.close(fd)
