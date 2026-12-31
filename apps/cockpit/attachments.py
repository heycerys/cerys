"""Local attachment staging for the cockpit REPL.

A browser/desktop ``File`` is read in the webview, sent as base64 to the
gateway, and written into an owner-only staging store.  Cerys then reads the
staged path with her normal read tools.  This is deliberately *not* a general
filesystem bridge: the gateway only accepts bytes (never a client path), the
store only creates files below one root, and nothing here touches the network.

Caps (enforced again by the UI):

* 2 MiB per file
* 3 files and 6 MiB per message/batch

Retention is explicit-ish: files older than seven days are pruned, and at most
50 files are kept per session directory.  Files newer than one hour are never
pruned, so an active turn cannot lose an attachment to a sweep.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import os
import re
import secrets
import stat
import threading
import time
from collections import OrderedDict
from pathlib import Path

MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_FILES_PER_BATCH = 3
MAX_BATCH_BYTES = 6 * 1024 * 1024
MAX_NAME_CHARS = 120
MAX_MIME_CHARS = 120
MAX_RETAINED = 50
RETENTION_SECONDS = 7 * 24 * 60 * 60
ACTIVE_GRACE_SECONDS = 60 * 60
MAX_BATCHES = 32

# 2 MiB of bytes expands to at most this much base64 (plus padding and JSON).
MAX_B64_CHARS = 4 * ((MAX_FILE_BYTES + 2) // 3) + 4

_CONTROL_RE = re.compile(r"[\x00-\x1f\x7f]")
# Portable (Windows-safe) forbidden characters only; Unicode names are kept.
_UNSAFE_NAME_RE = re.compile(r'[\\/:*?"<>|]')


class AttachmentError(ValueError):
    """A refusal that is safe to show to the human (never file contents)."""


def state_root() -> Path:
    """The Cerys Desktop state directory, matching the launcher and entry gate."""
    base = os.environ.get("XDG_STATE_HOME")
    if base:
        return Path(base).expanduser() / "cerys-desktop"
    return Path.home() / ".local" / "state" / "cerys-desktop"


def attachment_root() -> Path:
    override = os.environ.get("CERYS_APP_ATTACHMENT_ROOT", "").strip()
    if override:
        return Path(override).expanduser()
    return state_root() / "attachments"


def _ensure_private_dir(path: Path) -> Path:
    if path.is_symlink():
        raise AttachmentError("attachment directory is a symlink")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = path.stat()
    if not stat.S_ISDIR(st.st_mode):
        raise AttachmentError("attachment path is not a directory")
    getuid = getattr(os, "getuid", None)
    if getuid is not None and st.st_uid != getuid():
        raise AttachmentError("attachment directory is not owned by this user")
    if os.name == "posix" and stat.S_IMODE(st.st_mode) != 0o700:
        os.chmod(path, 0o700)
    return path


def safe_name(name: object) -> str:
    """A display basename: no separators, control characters or dot names."""
    raw = str(name or "")
    raw = raw.replace("\\", "/").rsplit("/", 1)[-1]
    raw = _CONTROL_RE.sub("", raw).strip()
    raw = _UNSAFE_NAME_RE.sub("_", raw)
    raw = raw.strip(" .")
    if not raw or raw in (".", ".."):
        raw = "attachment"
    if len(raw) > MAX_NAME_CHARS:
        suffix = Path(raw).suffix
        if len(suffix) > 24:
            suffix = suffix[:24]
        keep = max(1, MAX_NAME_CHARS - len(suffix))
        raw = Path(raw).stem[:keep].rstrip(" .") + suffix
    # Stay well below the 255-byte name limit on ext4/btrfs/xfs even when the
    # user's name is multibyte; the timestamp/token prefix adds ~28 bytes.
    suffix = Path(raw).suffix
    while suffix and len(suffix.encode("utf-8")) > 48:
        suffix = suffix[:-1]
    if suffix == ".":
        suffix = ""
    budget = max(1, 180 - len(suffix.encode("utf-8")))
    stem = Path(raw).stem
    while stem and len(stem.encode("utf-8")) > budget:
        stem = stem[:-1]
    raw = (stem.rstrip(" .") + suffix) or "attachment"
    return raw or "attachment"


def _safe_mime(mime: object) -> str:
    value = _CONTROL_RE.sub("", str(mime or "")).strip()
    return value[:MAX_MIME_CHARS] or "application/octet-stream"


def _decode(data: object) -> bytes:
    if not isinstance(data, str):
        raise AttachmentError("attachment data is required")
    if len(data) > MAX_B64_CHARS:
        raise AttachmentError("attachment is larger than 2 MiB")
    compact = "".join(data.split())
    if not compact:
        return b""                              # a real zero-byte file
    try:
        raw = base64.b64decode(compact, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AttachmentError("attachment data is not valid base64") from exc
    if len(raw) > MAX_FILE_BYTES:
        raise AttachmentError("attachment is larger than 2 MiB")
    return raw


class AttachmentStore:
    """One owner-only staging root; one subdirectory per host session."""

    def __init__(self, root: Path | str | None = None, *, session_id: str | None = None):
        raw_root = Path(root).expanduser() if root is not None else attachment_root()
        _ensure_private_dir(raw_root)
        self.root = raw_root.resolve()
        self.session_id = session_id or secrets.token_hex(8)
        self.session_dir = _ensure_private_dir(self.root / safe_name(self.session_id))
        self._lock = threading.Lock()
        self._batches: OrderedDict[str, list[int]] = OrderedDict()
        self._batch_for_path: dict[str, str] = {}
        self.prune()

    # -- storage --------------------------------------------------------
    def store(self, name: object, mime: object, data: object,
              *, batch: str | None = None) -> dict:
        raw = _decode(data)
        clean_name = safe_name(name)
        clean_mime = _safe_mime(mime)
        batch_key = str(batch or "").strip()[:80] or None

        with self._lock:
            if batch_key:
                record = self._batches.get(batch_key)
                count, total = (record if record else [0, 0])[:2]
                if count + 1 > MAX_FILES_PER_BATCH:
                    raise AttachmentError("at most 3 files per message")
                if total + len(raw) > MAX_BATCH_BYTES:
                    raise AttachmentError("attachments exceed 6 MiB per message")

            stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
            target = self._write(clean_name, raw, stamp)
            digest = "sha256:" + hashlib.sha256(raw).hexdigest()

            if batch_key:
                record = self._batches.get(batch_key)
                if record is None:
                    record = [0, 0]
                    self._batches[batch_key] = record
                    while len(self._batches) > MAX_BATCHES:
                        evicted_key, _ = self._batches.popitem(last=False)
                        for p, bk in list(self._batch_for_path.items()):
                            if bk == evicted_key:
                                self._batch_for_path.pop(p, None)
                record[0] += 1
                record[1] += len(raw)
                self._batch_for_path[str(target)] = batch_key

        # Retention is cheap and the active grace keeps the file just written.
        self.prune()
        return {
            "id": target.name,
            "name": clean_name,
            "path": str(target),
            "bytes": len(raw),
            "mime": clean_mime,
            "sha256": digest,
            "binary": b"\x00" in raw[:8192],
        }

    def _write(self, name: str, raw: bytes, stamp: str) -> Path:
        _ensure_private_dir(self.session_dir)
        for _ in range(8):
            token = secrets.token_hex(4)
            target = self.session_dir / f"{stamp}__{token}__{name}"
            try:
                fd = os.open(
                    target,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL
                    | getattr(os, "O_NOFOLLOW", 0),
                    0o600,
                )
            except FileExistsError:
                continue
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(raw)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(target, 0o600)
            except OSError:
                try:
                    target.unlink()
                except OSError:
                    pass
                raise
            return target
        raise AttachmentError("could not allocate a staging file name")

    def _contained(self, path: str | Path) -> Path:
        try:
            raw = Path(path).expanduser()
            # Refuse the symlink itself before resolve() follows it; a link
            # that points inside the root must not become a delete primitive.
            if raw.is_symlink():
                raise AttachmentError("attachment path is a symlink")
            target = raw.resolve(strict=False)
            target.relative_to(self.root.resolve())
        except AttachmentError:
            raise
        except (OSError, ValueError, RuntimeError) as exc:
            raise AttachmentError("attachment path is outside the staging root") from exc
        return target

    def discard(self, path: object) -> bool:
        target = self._contained(str(path or ""))
        with self._lock:
            batch_key = self._batch_for_path.pop(str(target), None)
            try:
                if target.is_dir():
                    raise AttachmentError("attachment path is not a file")
                size = target.stat().st_size
                target.unlink()
            except FileNotFoundError:
                return False
            except OSError as exc:
                raise AttachmentError(f"could not discard the attachment: {exc}") from exc
            if batch_key and batch_key in self._batches:
                record = self._batches[batch_key]
                record[0] = max(0, record[0] - 1)
                record[1] = max(0, record[1] - size)
        return True

    # -- retention ------------------------------------------------------
    def prune(self, *, now: float | None = None) -> int:
        """Remove old files and cap each session; never touch recent files."""
        now = time.time() if now is None else float(now)
        removed = 0
        try:
            sessions = [p for p in self.root.iterdir() if p.is_dir()]
        except OSError:
            return 0
        for session in sessions:
            try:
                if session.is_symlink():
                    session.unlink()
                    continue
            except OSError:
                continue
            try:
                files = [p for p in session.iterdir() if p.is_file() or p.is_symlink()]
            except OSError:
                continue
            live: list[tuple[float, Path]] = []
            for path in files:
                try:
                    if path.is_symlink():
                        path.unlink()
                        removed += 1
                        continue
                    mtime = path.stat().st_mtime
                    age = now - mtime
                except OSError:
                    continue
                if age > RETENTION_SECONDS:
                    try:
                        path.unlink()
                        with self._lock:
                            self._batch_for_path.pop(str(path), None)
                        removed += 1
                        continue
                    except OSError:
                        continue
                if age >= ACTIVE_GRACE_SECONDS:
                    live.append((mtime, path))
            live.sort(reverse=True)
            for _, path in live[MAX_RETAINED:]:
                try:
                    path.unlink()
                    with self._lock:
                        self._batch_for_path.pop(str(path), None)
                    removed += 1
                except OSError:
                    pass
        return removed


__all__ = [
    "ACTIVE_GRACE_SECONDS", "AttachmentError", "AttachmentStore",
    "MAX_BATCH_BYTES", "MAX_FILES_PER_BATCH", "MAX_FILE_BYTES",
    "RETENTION_SECONDS", "attachment_root", "safe_name",
]
