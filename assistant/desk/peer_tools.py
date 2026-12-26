"""Cerys's local peer mailbox tools (ADR-0021).

Messages are text-only, asynchronous and owner-local.  They are not shell
commands, module runs, policy decisions or receipts.  Secrets are redacted
before a message is stored and again before it is shown back.
"""

from __future__ import annotations

import os

from shared.peers import PeerMailbox

try:  # Cerys's app-local safety module
    import safety
except Exception:  # pragma: no cover - keep the tools importable alone
    safety = None


def peer_name() -> str:
    return (os.environ.get("CERYS_APP_PEER_NAME") or "cerys").strip().lower()


def _mailbox() -> PeerMailbox:
    return PeerMailbox()


def _redact(text: str) -> str:
    if safety is None:
        return text
    return safety.redact(text)


def tool_peer_send(to: str = "*", topic: str = "note", body: str = "",
                   reply_to: str = "") -> str:
    """Send one local peer message."""
    text = _redact(str(body or "").strip())
    if not text:
        return "peer_send: a non-empty message body is required"
    try:
        message = _mailbox().send(peer_name(), to=to or "*", topic=topic,
                                  body=text, reply_to=reply_to)
    except ValueError as exc:
        return f"peer_send: {exc}"
    except OSError as exc:
        return f"peer_send: mailbox unavailable: {exc}"
    return (f"sent {message['id']} to {message['to']} "
            f"(topic {message['topic']})")


def tool_peer_list(topic: str = "", limit: int = 10,
                   unread: bool = True) -> str:
    """List local peer messages without marking them read."""
    box = _mailbox()
    try:
        peer = peer_name()
        rows = box.list(peer, topic=topic, limit=limit, unread=bool(unread))
        unread_count = box.unread_count(peer, topic=topic)
    except ValueError as exc:
        return f"peer_list: {exc}"
    except OSError as exc:
        return f"peer_list: mailbox unavailable: {exc}"
    if not rows:
        return f"peer inbox empty · {unread_count} unread"
    lines = [f"peer inbox · {unread_count} unread"]
    for row in rows:
        marker = "*" if unread and row["id"] else " "
        lines.append(
            f"{marker} {row['id']}\t{row['from']}\t{row['topic']}\t"
            f"{_redact(row['preview'])}")
    lines.append("read with peer_read <id>")
    return "\n".join(lines)


def tool_peer_read(message_id: str) -> str:
    """Read one local peer message and advance this peer's cursor."""
    box = _mailbox()
    try:
        message = box.read(peer_name(), message_id)
    except KeyError:
        return f"peer_read: unknown message {message_id}"
    except ValueError as exc:
        return f"peer_read: {exc}"
    except OSError as exc:
        return f"peer_read: mailbox unavailable: {exc}"
    body = _redact(str(message.get("body") or ""))
    reply = (f" · reply to {message['reply_to']}"
             if message.get("reply_to") else "")
    return (f"from {message.get('from')} · {message.get('topic')} · "
            f"{message.get('ts')}{reply}\n{body}")


__all__ = ["tool_peer_send", "tool_peer_list", "tool_peer_read", "peer_name"]
