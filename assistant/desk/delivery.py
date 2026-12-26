"""Local delivery tools for the desk: notify and send_file.

Lazy stdlib module (brain_link/httpx only loaded when the brain channel/destination is used).
All channels are owner-local: desktop notifications via notify-send, the owner-only local peer
mailbox read by Cockpit/phone peers, the owner's local brain API (reminders / Files library), and
an owner-only outbox under $CERYS_CACHE_DIR/outbox for Cockpit handoff. Secrets are redacted
before text is stored or sent; file bytes are copied unchanged (safety.py blocks sensitive source
paths and non-root paths according to policy). No telemetry, no external network.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path

MAX_NOTIFY_CHARS = 500
MAX_TITLE_CHARS = 80
MAX_BRAIN_FILE_CHARS = 200_000
MAX_OUTBOX_BYTES = 20 * 1024 * 1024
MAX_OUTBOX_FILES = 32
AUDIT_MAX_LINES = 500

CHANNELS = ("auto", "desktop", "peer", "brain")
DESTINATIONS = ("cockpit", "brain")
_NAME_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f\x7f]')


class DeliveryError(ValueError):
    """A safe-to-show delivery error."""


def _cache_root() -> Path:
    override = os.environ.get("CERYS_CACHE_DIR")
    return Path(override).expanduser() if override else Path.home() / ".cache" / "cerys"


def outbox_dir() -> Path:
    override = os.environ.get("CERYS_OUTBOX_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return _cache_root() / "outbox"


def audit_path() -> Path:
    return _cache_root() / "delivery" / "audit.jsonl"


def _redact(text: str) -> str:
    try:
        import safety
        return safety.redact(str(text))
    except Exception:
        return str(text)


def _clean(text: str, limit: int) -> str:
    return _redact(" ".join(str(text or "").split()))[:limit]


def _safe_name(raw: str, fallback: str = "file") -> str:
    name = str(raw or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = _NAME_BAD.sub("_", name).strip(" .")
    if not name or name in (".", ".."):
        name = fallback
    if len(name) > 120:
        suffix = Path(name).suffix[:24]
        keep = max(1, 120 - len(suffix))
        name = Path(name).stem[:keep].rstrip(" .") + suffix
    return name or fallback


def _owner_dir(path: Path) -> Path:
    if path.is_symlink():
        raise DeliveryError(f"refusing symlinked directory: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def _emit_notice(markup: str) -> None:
    """Additive in-app notice for attached frontends (Cerys Cockpit/Repl via cerys.RAIL)."""
    try:
        import sys
        cerys = sys.modules.get("cerys")
        rail = getattr(cerys, "RAIL", None) if cerys is not None else None
        emit = getattr(rail, "_emit", None)
        if callable(emit) and getattr(rail, "on_event", None) is not None:
            emit("notice", markup=str(markup))
    except Exception:
        pass


def _audit(action: str, *, channels: str = "", ok: bool = True, size: int = 0) -> None:
    """Append a content-free delivery record (owner-only, capped)."""
    try:
        path = audit_path()
        parent = _owner_dir(path.parent)
        if path.is_symlink():
            return
        entry = {"ts": round(time.time(), 3), "action": action, "channels": channels,
                 "ok": bool(ok), "size": int(size)}
        lines = []
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        lines.append(json.dumps(entry, ensure_ascii=False))
        lines = lines[-AUDIT_MAX_LINES:]
        tmp = parent / (path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)
    except Exception:
        pass


def _notify_desktop(title: str, message: str) -> tuple[bool, str]:
    exe = shutil.which("notify-send")
    if not exe:
        return False, "skipped (notify-send not found)"
    try:
        r = subprocess.run([exe, "-a", "Cerys", title, message], capture_output=True, text=True,
                           errors="replace", timeout=3, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return False, "failed (timeout)"
    except OSError as e:
        return False, f"failed ({type(e).__name__})"
    if r.returncode == 0:
        return True, "sent"
    return False, f"failed (exit {r.returncode})"


def _notify_peer(title: str, message: str) -> tuple[bool, str]:
    try:
        import peer_tools
        from shared.peers import PeerMailbox
        body = message if not title or title == "Cerys" else f"{title}: {message}"
        msg = PeerMailbox().send(peer_tools.peer_name(), to="*", topic="notify",
                                 body=body[:7900])
        return True, f"sent ({msg['id']})"
    except Exception as e:
        return False, f"failed ({type(e).__name__})"


def _notify_brain(title: str, message: str) -> tuple[bool, str]:
    try:
        import brain_link
        text = message if not title or title == "Cerys" else f"{title}: {message}"
        client = brain_link.BrainClient(client="desk")
        when = datetime.now().astimezone().isoformat(timespec="seconds")
        res = client.request("POST", "/api/reminders",
                             {"text": text[:500], "when": when, "kind": "reminder"})
        item = res.get("item") if isinstance(res, dict) else None
        rid = item.get("id") if isinstance(item, dict) else None
        return True, f"sent (brain reminder #{rid})" if rid else "sent (brain)"
    except Exception as e:
        return False, f"failed ({_clean(str(e), 120)})"


def notify(message: str, title: str = "Cerys", channel: str = "auto") -> str:
    """Send an owner-local notification (desktop and/or peer mailbox, or the local brain)."""
    text = _clean(message, MAX_NOTIFY_CHARS)
    if not text:
        raise DeliveryError("a non-empty message is required")
    clean_title = _clean(title or "Cerys", MAX_TITLE_CHARS) or "Cerys"
    chan = str(channel or "auto").strip().lower()
    if chan not in CHANNELS:
        raise DeliveryError(f"unknown channel {channel!r}; use one of: {', '.join(CHANNELS)}")
    wanted = ["desktop", "peer"] if chan == "auto" else [chan]
    senders = {"desktop": _notify_desktop, "peer": _notify_peer, "brain": _notify_brain}
    parts = []
    ok_any = False
    for ch in wanted:
        ok, detail = senders[ch](clean_title, text)
        ok_any = ok_any or ok
        parts.append(f"{ch}: {detail}")
    _audit("notify", channels=",".join(wanted), ok=ok_any, size=len(text))
    shown = f"{clean_title}: {text}" if clean_title != "Cerys" else text
    _emit_notice(f"[notify] {shown}")
    return "Notified — " + "; ".join(parts)


def _outbox_copy(raw: bytes, name: str) -> tuple[Path, str]:
    root = _owner_dir(outbox_dir())
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    target = root / f"{stamp}-{secrets.token_hex(4)}-{name}"
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    except OSError:
        try:
            target.unlink()
        except OSError:
            pass
        raise
    try:
        files = sorted((p for p in root.iterdir() if p.is_file() and not p.is_symlink()),
                       key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[MAX_OUTBOX_FILES:]:
            try:
                old.unlink()
            except OSError:
                pass
    except OSError:
        pass
    return target, hashlib.sha256(raw).hexdigest()


def send_file(path, destination: str = "cockpit", name: str = "", note: str = "") -> str:
    """Hand a local file to the Cockpit outbox (with peer notice) or the local brain library."""
    p = Path(path).expanduser()
    if p.is_symlink():
        raise DeliveryError(f"refusing to send symlink: {p}")
    if not p.exists():
        raise DeliveryError(f"file not found: {p}")
    if not p.is_file():
        raise DeliveryError(f"not a regular file: {p}")
    dest = str(destination or "cockpit").strip().lower()
    if dest not in DESTINATIONS:
        raise DeliveryError(f"unknown destination {destination!r}; use one of: "
                            f"{', '.join(DESTINATIONS)}")
    clean_name = _safe_name(name or p.name, fallback="file")
    clean_note = _clean(note, 500)
    if dest == "cockpit":
        try:
            size = p.stat().st_size
        except OSError as e:
            raise DeliveryError(f"cannot read file: {e}")
        if size > MAX_OUTBOX_BYTES:
            raise DeliveryError(f"file is too large ({size / (1024 * 1024):.1f} MB > "
                                f"{MAX_OUTBOX_BYTES // (1024 * 1024)} MB)")
        try:
            raw = p.read_bytes()
        except OSError as e:
            raise DeliveryError(f"cannot read file: {e}")
        try:
            target, digest = _outbox_copy(raw, clean_name)
        except OSError as e:
            raise DeliveryError(f"outbox unavailable: {e}")
        peer_note = ""
        try:
            import peer_tools
            from shared.peers import PeerMailbox
            body = (f"File ready: {clean_name}\npath: {target}\nbytes: {len(raw)}\n"
                    f"sha256: {digest}")
            if clean_note:
                body += f"\nnote: {clean_note}"
            msg = PeerMailbox().send(peer_tools.peer_name(), to="*", topic="file", body=body[:7900])
            peer_note = f"; peer notice {msg['id']}"
        except Exception as e:
            peer_note = f"; peer notice failed ({type(e).__name__})"
        _audit("send_file", channels="cockpit", ok=True, size=len(raw))
        _emit_notice(f"[file ready] {clean_name} — {target} ({len(raw)} bytes)")
        return (f"Saved {clean_name} to the cockpit outbox: {target} "
                f"({len(raw)} bytes, sha256 {digest[:12]}){peer_note}.")
    # destination == brain: local brain Files library (text only)
    try:
        raw = p.read_bytes()
    except OSError as e:
        raise DeliveryError(f"cannot read file: {e}")
    if b"\x00" in raw[:8192]:
        raise DeliveryError("the brain Files library accepts text only (binary file refused)")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise DeliveryError("the brain Files library accepts UTF-8 text only")
    if len(text) > MAX_BRAIN_FILE_CHARS:
        raise DeliveryError(f"file is too large for the brain Files library (max "
                            f"{MAX_BRAIN_FILE_CHARS} chars)")
    lib_path = f"sent/{clean_name}"
    try:
        import brain_link
        brain_link.BrainClient(client="desk").request(
            "PUT", "/api/files/content", {"path": lib_path, "text": text})
    except Exception as e:
        _audit("send_file", channels="brain", ok=False, size=len(raw))
        raise DeliveryError(f"could not send to the brain: {_clean(str(e), 160)}")
    _audit("send_file", channels="brain", ok=True, size=len(raw))
    _emit_notice(f"[file sent] {clean_name} → brain Files library ({lib_path})")
    extra = f" (note: {clean_note})" if clean_note else ""
    return f"Sent {clean_name} to the brain Files library ({lib_path}, {len(text)} chars){extra}."
