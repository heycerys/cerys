"""A local, owner-only peer mailbox for the human's agents.

This is intentionally not a network service and not a policy channel.  It is a
small asynchronous inbox under the state directory: one immutable JSON file per
message, one read cursor per peer, no daemon, no socket, no telemetry.

When the B3 state key is unlocked, message bodies are stored as
``inbox/<id>.enc``; legacy ``.json`` messages are readable and can
be migrated explicitly with ``cerys-desktop state migrate-mailbox``. A keyfile that is
present but locked refuses private mailbox content instead of falling back to
plaintext.

The mailbox carries text only.  Cerys's tools redact secrets before sending and
again before showing a message; the kernel never reads this store.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import stat
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import state_crypto

ROOT = Path(__file__).resolve().parent.parent
MAX_BODY = 8 * 1024
MAX_MESSAGES = 200
MAX_AGE_DAYS = 14
MAX_TOPIC = 48
MAX_NAME = 32
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")
ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,47}$")


class PeerLockedError(ValueError):
    """The state key is initialized but locked; private mailbox content is
    unavailable. The CLI turns this into a clear "locked" message."""


class PeerCorruptError(ValueError):
    """An encrypted message could not be authenticated; never delete it
    silently (wrong key, tampering or a truncated file)."""


def peer_root() -> Path:
    override = os.environ.get("CERYS_APP_PEER_DIR")
    if override:
        return Path(override).expanduser()
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state) if state else Path.home() / ".local" / "state"
    return base / "cerys-desktop" / "peers"


def _normalize(value: Any, *, label: str, pattern: re.Pattern,
               limit: int) -> str:
    text = str(value or "").strip().lower()
    if not text or len(text) > limit or not pattern.match(text):
        raise ValueError(f"invalid {label}")
    return text


def _ensure_dir(path: Path) -> None:
    if path.is_symlink():
        raise ValueError(f"refusing symlinked mailbox directory: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = path.lstat()
    import stat as _stat
    if not _stat.S_ISDIR(st.st_mode) or st.st_uid != os.getuid():
        raise ValueError("mailbox directory is not owned by this user")
    if _stat.S_IMODE(st.st_mode) != 0o700:
        os.chmod(path, 0o700)


def _atomic_write(path: Path, payload: dict) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
            handle.write("\n")
        os.replace(tmp, path)
        path.chmod(0o600)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _atomic_write_bytes(path: Path, payload: bytes) -> None:
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, path)
        path.chmod(0o600)
    finally:
        try:
            os.unlink(tmp)
        except OSError:
            pass


def _encode_message(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8") + b"\n"


class PeerMailbox:
    def __init__(self, root: str | Path | None = None, *,
                 key: bytes | None = None,
                 max_messages: int = MAX_MESSAGES,
                 max_age_days: int = MAX_AGE_DAYS):
        self.root = Path(root).expanduser() if root else peer_root()
        self.inbox = self.root / "inbox"
        self.cursors = self.root / "read"
        self.max_messages = max(1, int(max_messages))
        self.max_age_days = max(0, int(max_age_days))
        self.key = key
        self.locked = False
        self.damaged: list[str] = []    # files the last read couldn't open; they are left as they are
        # Default-root callers follow the state key: unlocked -> encrypt,
        # keyfile-but-locked -> refuse private content, no keyfile -> legacy
        # plaintext (tests and pre-B3 installs). An explicit root stays
        # isolated unless the caller passes a key.
        if key is None and root is None:
            if state_crypto.key_path().exists():
                try:
                    self.key = state_crypto.load_runtime_key()
                except state_crypto.StateCryptoError:
                    self.key = None
                self.locked = self.key is None
            else:
                self.key = None

    # -- setup ----------------------------------------------------------
    def _prepare(self) -> None:
        _ensure_dir(self.root)
        _ensure_dir(self.inbox)
        _ensure_dir(self.cursors)

    def _require_key(self, *, write: bool = False) -> None:
        if self.locked:
            raise PeerLockedError(
                "encrypted state is locked; run `cerys-desktop state unlock` first")

    def _paths(self) -> list[Path]:
        try:
            paths = [path for path in self.inbox.glob("*")
                     if not path.is_symlink() and path.is_file()
                     and path.suffix in (".json", ".enc")]
        except OSError:
            return []
        return sorted(paths, key=lambda path: path.name)

    def _read(self, path: Path) -> dict | None:
        try:
            st = path.lstat()
            if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid():
                return None
            if st.st_mode & 0o077:
                os.chmod(path, 0o600)
            raw = path.read_bytes()
        except OSError:
            return None
        if path.suffix == ".enc":
            if self.key is None:
                raise PeerLockedError(
                    "encrypted state is locked; run `cerys-desktop state unlock` first")
            try:
                raw = state_crypto.decrypt_blob(self.key, raw)
            except state_crypto.StateCryptoError as exc:
                raise PeerCorruptError(
                    f"encrypted mailbox message is unreadable: {path.name}") from exc
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            return None
        if not isinstance(data, dict) or not data.get("id"):
            return None
        return data

    # -- cursors --------------------------------------------------------
    def _cursor_path(self, peer: str) -> Path:
        return self.cursors / f"{peer}.json"

    def _cursor(self, peer: str) -> str:
        try:
            data = json.loads(self._cursor_path(peer).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return ""
        return str(data.get("last_id") or "")

    def _mark(self, peer: str, message_id: str) -> None:
        _atomic_write(self._cursor_path(peer), {
            "peer": peer,
            "last_id": message_id,
            "updated_at": datetime.now(timezone.utc).isoformat(
                timespec="seconds"),
        })

    # -- public ---------------------------------------------------------
    def send(self, sender: str, to: str = "*", topic: str = "note",
             body: str = "", reply_to: str = "") -> dict:
        self._prepare()
        self._require_key(write=True)
        sender = _normalize(sender, label="sender", pattern=NAME_RE,
                            limit=MAX_NAME)
        if str(to or "*") == "*":
            recipient = "*"
        else:
            recipient = _normalize(to, label="recipient", pattern=NAME_RE,
                                   limit=MAX_NAME)
        topic = _normalize(topic, label="topic", pattern=TOPIC_RE,
                           limit=MAX_TOPIC)
        text = str(body or "").strip()
        if not text:
            raise ValueError("message body is empty")
        if len(text) > MAX_BODY:
            raise ValueError("message body is too long")
        reply = str(reply_to or "").strip()
        if reply:
            if not ID_RE.match(reply):
                raise ValueError("invalid reply id")
        now = datetime.now(timezone.utc)
        message_id = f"{now.strftime('%Y%m%dT%H%M%S%f')}-{secrets.token_hex(4)}"
        payload = {
            "id": message_id,
            "ts": now.isoformat(timespec="milliseconds"),
            "from": sender,
            "to": recipient,
            "topic": topic,
            "body": text,
            "reply_to": reply,
        }
        if self.key is not None:
            target = self.inbox / f"{message_id}.enc"
            _atomic_write_bytes(target,
                                state_crypto.encrypt_blob(
                                    self.key, _encode_message(payload)))
        else:
            target = self.inbox / f"{message_id}.json"
            _atomic_write(target, payload)
        self.prune()
        return payload

    def _visible(self, message: dict, peer: str) -> bool:
        sender = str(message.get("from") or "")
        recipient = str(message.get("to") or "*")
        if sender == peer:
            return False
        return recipient in ("*", peer)

    def _all(self, peer: str, topic: str = "") -> list[dict]:
        self._require_key()
        peer = _normalize(peer, label="peer", pattern=NAME_RE, limit=MAX_NAME)
        wanted = str(topic or "").strip().lower()
        rows = []
        self.damaged, readable = [], 0
        for path in self._paths():
            try:
                message = self._read(path)
                readable += message is not None
            except PeerCorruptError:    # one damaged file must not hide the others
                self.damaged.append(path.name)
                continue
            if message is None or not self._visible(message, peer):
                continue
            if wanted and str(message.get("topic") or "") != wanted:
                continue
            rows.append(message)
        if self.damaged and not readable:       # not one opens: that is the wrong key, not a damaged file
            raise PeerCorruptError(f"encrypted mailbox message is unreadable: {self.damaged[0]}")
        return rows

    def list(self, peer: str, *, topic: str = "", limit: int = 20,
             unread: bool = False) -> list[dict]:
        rows = self._all(peer, topic)
        if unread:
            cursor = self._cursor(peer)
            if cursor:
                rows = [row for row in rows if str(row["id"]) > cursor]
        limit = max(1, min(int(limit), 100))
        selected = rows[-limit:]
        selected.reverse()
        return [{
            "id": str(row.get("id")),
            "ts": str(row.get("ts") or ""),
            "from": str(row.get("from") or ""),
            "to": str(row.get("to") or "*"),
            "topic": str(row.get("topic") or ""),
            "preview": self._preview(str(row.get("body") or "")),
            "reply_to": str(row.get("reply_to") or ""),
        } for row in selected]

    @staticmethod
    def _preview(text: str, limit: int = 120) -> str:
        text = re.sub(r"\s+", " ", text).strip()
        return text if len(text) <= limit else text[:limit - 1] + "…"

    def unread_count(self, peer: str, *, topic: str = "") -> int:
        return len(self.list(peer, topic=topic, limit=100, unread=True))

    def read(self, peer: str, message_id: str) -> dict:
        peer = _normalize(peer, label="peer", pattern=NAME_RE, limit=MAX_NAME)
        message_id = str(message_id or "").strip()
        if not message_id:
            raise ValueError("message id required")
        rows = self._all(peer)
        ids = [str(row["id"]) for row in rows]
        if message_id not in ids:
            raise KeyError("message not found")
        index = ids.index(message_id)
        cursor = self._cursor(peer)
        cursor_index = ids.index(cursor) if cursor in ids else -1
        if index > cursor_index:
            self._mark(peer, message_id)
        message = dict(rows[index])
        message["body"] = str(message.get("body") or "")
        return message

    def migrate(self, *, apply: bool = False) -> dict:
        """Encrypt legacy ``inbox/*.json`` messages; the rollback copy is sealed, never plaintext.

        Dry-run by default. Apply verifies the sealed message and the sealed rollback copy before
        removing the plaintext. Rollback decrypts the sealed copy only while the state is unlocked.
        """
        self._prepare()
        self._require_key(write=True)
        if self.key is None:
            raise PeerLockedError(
                "no state key is available; run `cerys-desktop state unlock` first")
        planned: list[str] = []
        skipped: list[str] = []
        errors: list[dict] = []
        migrated = 0
        for path in sorted(self.inbox.glob("*.json")):
            if not path.is_file() or path.is_symlink():
                continue
            target = path.with_suffix(".enc")
            backup = path.with_name(path.name + ".rollback.sealed")
            if target.exists():
                skipped.append(path.name)
                continue
            payload = self._read(path)
            if payload is None:
                errors.append({"file": path.name, "error": "unreadable"})
                continue
            planned.append(path.name)
            if not apply:
                continue
            try:
                original = path.read_bytes()
                blob = state_crypto.encrypt_blob(self.key, _encode_message(payload))
                _atomic_write_bytes(target, blob)
                checked = json.loads(
                    state_crypto.decrypt_blob(self.key, target.read_bytes())
                )
                if checked != payload:
                    raise ValueError("verification mismatch")
                if not backup.exists():
                    sealed_backup = state_crypto.encrypt_blob(self.key, original)
                    _atomic_write_bytes(backup, sealed_backup)
                if state_crypto.decrypt_blob(self.key, backup.read_bytes()) != original:
                    raise ValueError("rollback copy verification mismatch")
            except (OSError, ValueError, state_crypto.StateCryptoError) as exc:
                try:
                    target.unlink()
                except OSError:
                    pass
                errors.append({"file": path.name, "error": str(exc)})
                continue
            try:
                path.unlink()
                migrated += 1
            except OSError as exc:
                errors.append({"file": path.name, "error": str(exc)})
        # Legacy plaintext rollback copies are converted to sealed copies when the key is available.
        for legacy in sorted(self.inbox.glob("*.plaintext.bak")):
            name = legacy.name[:-len(".plaintext.bak")]
            original = legacy.with_name(name)
            sealed = legacy.with_name(name + ".rollback.sealed")
            try:
                raw = legacy.read_bytes()
                if not sealed.exists():
                    blob = state_crypto.encrypt_blob(self.key, raw)
                    _atomic_write_bytes(sealed, blob)
                    if state_crypto.decrypt_blob(self.key, sealed.read_bytes()) != raw:
                        raise ValueError("rollback copy verification mismatch")
                legacy.unlink()
            except (OSError, ValueError, state_crypto.StateCryptoError) as exc:
                errors.append({"file": legacy.name, "error": str(exc)})
        return {
            "dry_run": not apply,
            "would_migrate": len(planned) if not apply else migrated,
            "migrated": migrated,
            "skipped": skipped,
            "errors": errors,
            "files": planned,
        }

    def rollback(self) -> dict:
        """Restore sealed rollback copies and remove the matching ``.enc`` (needs the state unlocked)."""
        key = self.key
        if key is None:
            try:
                key = state_crypto.load_runtime_key()
            except state_crypto.StateCryptoError as exc:
                raise PeerLockedError(str(exc)) from exc
        if key is None:
            raise PeerLockedError("state is locked; run `cerys-desktop state unlock` first")
        restored = 0
        skipped: list[str] = []
        for backup in sorted(self.inbox.glob("*.rollback.sealed")):
            name = backup.name[:-len(".rollback.sealed")]
            original = backup.with_name(name)
            if original.exists():
                skipped.append(name)
                continue
            try:
                raw = state_crypto.decrypt_blob(key, backup.read_bytes())
                _atomic_write_bytes(original, raw)
                encrypted = original.with_suffix(".enc")
                encrypted.unlink(missing_ok=True)
                backup.unlink()
                restored += 1
            except (OSError, ValueError, state_crypto.StateCryptoError):
                skipped.append(name)
        return {"restored": restored, "skipped": skipped}

    def prune(self) -> int:
        """Delete expired and excess messages, oldest first."""
        self._prepare()
        self._require_key()
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.max_age_days)
        removed = 0
        rows = []
        for path in self._paths():
            try:
                message = self._read(path)
            except PeerCorruptError:
                continue                # never deleted by itself: the key may be the wrong one
            if message is not None:
                rows.append((path, message))
            elif os.access(path, os.R_OK):      # read, and no message; not "can't be read just now"
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        for path, message in rows:
            try:
                ts = datetime.fromisoformat(str(message.get("ts") or ""))
            except ValueError:
                ts = None
            if ts is not None and ts < cutoff:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        remaining = [row for row in rows if row[0].exists()]
        excess = len(remaining) - self.max_messages
        for path, _ in remaining[:max(0, excess)]:
            try:
                path.unlink()
                removed += 1
            except OSError:
                pass
        return removed


__all__ = ["PeerMailbox", "PeerLockedError", "PeerCorruptError", "peer_root",
           "MAX_BODY", "MAX_MESSAGES"]
