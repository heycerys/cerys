"""Local peer mailbox shared with desktop Cerys (Cerys Desktop).

Text-only, owner-local and asynchronous: one immutable JSON file per message
under ``$CERYS_APP_PEER_DIR`` (default ``~/.local/state/cerys-desktop/peers``), directories
0700 and files 0600, capped at 200 messages / 14 days. No daemon, socket or
network. Desktop Cerys's ``peer_send``/``peer_list``/``peer_read`` tools and the
phone's message tools read and write the same directory.

The format matches ``shared/peers.py`` in the app; keep the two compatible. A
message is data, never authority: reading one never runs anything.

When Cerys Desktop's state key is set up, messages are written sealed as
``<id>.enc``. While it is locked, sending and reading are refused: never a
plaintext fallback, never an empty inbox that is really a locked one, and never
a deletion of something that couldn't be read.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import cerys_app_link
from .config import settings

MAX_BODY = 8 * 1024
DEFAULTS = {"enabled": True, "name": "cerys-phone", "desktop": "cerys", "dir": "",
            "max_messages": 200, "max_age_days": 14}
P = DEFAULTS | settings.get("peers", {})
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,31}$")
TOPIC_RE = re.compile(r"^[a-z0-9][a-z0-9_.:-]{0,47}$")


class MailboxLocked(ValueError):
    """Cerys Desktop's encrypted state is locked."""

    def __init__(self) -> None:
        super().__init__("messages are encrypted and Cerys Desktop is locked; log in to Cerys Desktop on the PC first")


class MailboxCorrupt(ValueError):
    """A sealed message could not be authenticated. It is never deleted for that."""


def enabled() -> bool:
    return bool(P.get("enabled", True))


def peer_name() -> str:
    return str(P.get("name") or "cerys-phone").strip().lower()


def desktop_name() -> str:
    return str(P.get("desktop") or "cerys").strip().lower()


def peer_root() -> Path:
    override = os.environ.get("CERYS_APP_PEER_DIR") or str(P.get("dir") or "")
    if override:
        return Path(override).expanduser()
    state = os.environ.get("XDG_STATE_HOME")
    base = Path(state) if state else Path.home() / ".local" / "state"
    return base / "cerys-desktop" / "peers"


def max_messages() -> int:
    try:
        return max(1, int(P.get("max_messages", 200)))
    except (TypeError, ValueError):
        return 200


def max_age_days() -> int:
    try:
        return max(0, int(P.get("max_age_days", 14)))
    except (TypeError, ValueError):
        return 14


def _normalize(value: Any, *, label: str, pattern: re.Pattern, limit: int) -> str:
    text = str(value or "").strip().lower()
    if not text or len(text) > limit or not pattern.match(text):
        raise ValueError(f"invalid {label}")
    return text


def _ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.chmod(0o700)


def _encode(payload: dict) -> bytes:
    return json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8") + b"\n"


def _atomic_write(path: Path, payload: bytes) -> None:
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


class PeerMailbox:
    """A compatible subset of Cerys Desktop's mailbox (send/list/read/prune + forget)."""

    def __init__(self, root: str | Path | None = None, *,
                 max_messages: int | None = None, max_age_days: int | None = None):
        self.root = Path(root).expanduser() if root else peer_root()
        self.inbox = self.root / "inbox"
        self.cursors = self.root / "read"
        self.max_messages = max(1, int(max_messages or globals()["max_messages"]()))
        self.max_age_days = max(0, int(max_age_days if max_age_days is not None
                                       else globals()["max_age_days"]()))
        # Like shared/peers.py: the default mailbox follows the state key, an explicit root stays apart from it.
        self.key: bytes | None = None
        self.locked = False
        if root is None and cerys_app_link.state_key_file().exists():
            try:
                self.key = cerys_app_link.shared("state_crypto").load_runtime_key()
            except (ImportError, RuntimeError, OSError):
                pass
            self.locked = self.key is None

    def _open(self) -> None:
        if self.locked:
            raise MailboxLocked()

    # -- setup ----------------------------------------------------------
    def _prepare(self) -> None:
        _ensure_dir(self.root)
        _ensure_dir(self.inbox)
        _ensure_dir(self.cursors)

    def _paths(self) -> list[Path]:
        try:
            paths = [p for p in self.inbox.glob("*")
                     if p.suffix in (".json", ".enc") and p.is_file() and not p.is_symlink()]
        except OSError:
            return []
        return sorted(paths, key=lambda path: path.name)

    def _read(self, path: Path) -> dict | None:
        try:
            path.chmod(0o600)
            raw = path.read_bytes()
        except OSError:
            return None
        if path.suffix == ".enc":
            if self.key is None:
                raise MailboxLocked()
            try:
                raw = cerys_app_link.shared("state_crypto").decrypt_blob(self.key, raw)
            except RuntimeError:
                raise MailboxCorrupt(f"an encrypted message can't be read: {path.name}") from None
        try:
            data = json.loads(raw.decode("utf-8"))
        except ValueError:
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
        _atomic_write(self._cursor_path(peer), _encode({
            "peer": peer,
            "last_id": message_id,
            "updated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        }))

    # -- public ---------------------------------------------------------
    def send(self, sender: str, to: str = "*", topic: str = "note",
             body: str = "", reply_to: str = "") -> dict:
        self._open()
        self._prepare()
        sender = _normalize(sender, label="sender", pattern=NAME_RE, limit=32)
        recipient = "*" if str(to or "*") == "*" else _normalize(
            to, label="recipient", pattern=NAME_RE, limit=32)
        topic = _normalize(topic, label="topic", pattern=TOPIC_RE, limit=48)
        text = str(body or "").strip()
        if not text:
            raise ValueError("message body is empty")
        if len(text) > MAX_BODY:
            raise ValueError(f"message body is too long (max {MAX_BODY} characters)")
        reply = str(reply_to or "").strip()
        if reply:
            reply = _normalize(reply, label="reply id", pattern=NAME_RE, limit=64)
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
            _atomic_write(self.inbox / f"{message_id}.enc",
                          cerys_app_link.shared("state_crypto").encrypt_blob(self.key, _encode(payload)))
        else:
            _atomic_write(self.inbox / f"{message_id}.json", _encode(payload))
        self.prune()
        return payload

    @staticmethod
    def _visible(message: dict, peer: str) -> bool:
        sender = str(message.get("from") or "")
        recipient = str(message.get("to") or "*")
        if sender == peer:
            return False
        return recipient in ("*", peer)

    def _all(self, peer: str, topic: str = "") -> list[dict]:
        self._open()
        peer = _normalize(peer, label="peer", pattern=NAME_RE, limit=32)
        wanted = str(topic or "").strip().lower()
        rows = []
        for path in self._paths():
            message = self._read(path)
            if message is None or not self._visible(message, peer):
                continue
            if wanted and str(message.get("topic") or "") != wanted:
                continue
            rows.append(message)
        return rows

    def list(self, peer: str, *, topic: str = "", limit: int = 20,
             unread: bool = False) -> list[dict]:
        rows = self._all(peer, topic)
        if unread:
            cursor = self._cursor(peer)
            if cursor:
                ids = [str(row["id"]) for row in rows]
                if cursor in ids:
                    rows = rows[ids.index(cursor) + 1:]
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
        peer = _normalize(peer, label="peer", pattern=NAME_RE, limit=32)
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

    def prune(self) -> int:
        """Delete expired and excess messages, oldest first. While locked it waits: retention runs again later."""
        if self.locked or not self.inbox.is_dir():
            return 0
        _ensure_dir(self.root)
        _ensure_dir(self.inbox)
        _ensure_dir(self.cursors)
        cutoff = datetime.now(timezone.utc) - timedelta(days=self.max_age_days)
        removed = 0
        rows = []
        for path in self._paths():
            try:
                message = self._read(path)
            except ValueError:
                continue                        # sealed and unreadable: kept
            if message is None:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
                continue
            rows.append((path, message))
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

    def forget(self, peer: str) -> int:
        """Delete messages sent by or addressed to ``peer`` and its cursor. Raises while locked: it can't tell whose
        the sealed messages are, and must not look finished."""
        peer = _normalize(peer, label="peer", pattern=NAME_RE, limit=32)
        if not self.inbox.is_dir():
            return 0
        self._open()
        removed = 0
        for path in self._paths():
            try:
                message = self._read(path)
            except ValueError:
                continue
            if message is None:
                continue
            if str(message.get("from") or "") == peer or str(message.get("to") or "") == peer:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
        try:
            self._cursor_path(peer).unlink()
        except OSError:
            pass
        return removed


def _box() -> PeerMailbox:
    return PeerMailbox()


def send(body: str, topic: str = "note", reply_to: str = "") -> dict:
    return _box().send(peer_name(), desktop_name(), topic=topic, body=body, reply_to=reply_to)


def list_unread(limit: int = 10) -> list[dict]:
    """New messages from desktop Cerys, newest first (previews only)."""
    rows = _box().list(peer_name(), limit=100, unread=True)
    return [row for row in rows if row["from"] == desktop_name()][:max(1, int(limit))]


def read(message_id: str) -> dict:
    return _box().read(peer_name(), message_id)


def prune() -> int:
    return _box().prune()


def forget() -> int:
    return _box().forget(peer_name())


__all__ = ["PeerMailbox", "MailboxLocked", "MailboxCorrupt", "enabled", "peer_root", "peer_name", "desktop_name", "max_messages",
           "max_age_days", "send", "list_unread", "read", "prune", "forget", "MAX_BODY"]
