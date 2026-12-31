"""Owner-only egress ledger.

Every outbound network action that carries user content writes **one row**:
timestamp, destination, purpose, data class, bytes, task/receipt ids and
outcome. The ledger is append-only and local; it never stores a URL, a payload,
a DNS name in a filename or a credential. A denial never writes a row, because
the connection did not happen.

The row is metadata, not authority: the kernel receipt/token is still the
permission. This module is deliberately stdlib-only and safe to
import from apps, scripts and tests.

Storage::

    $XDG_STATE_HOME/cerys-desktop/egress/YYYY-MM-DD.jsonl   (0700 dir, 0600 file)

Each line is one JSON row. When a state key is unlocked, the line is the same
JSON sealed as ``SEAL1:<base64>``; legacy plaintext lines
remain readable until an explicit migration. Set ``CERYS_APP_EGRESS_DIR`` to
isolate a test; the launcher, kernel and cockpit all read ``XDG_STATE_HOME``
the same way.

While the state is locked a row cannot be sealed, and a plaintext queue would
itself be private metadata. The row is dropped and only **counted**: one byte
appended to ``YYYY-MM-DD.missed``, so the count is the file's size and says
nothing else. ``summary`` reports it as ``missed``.
"""

from __future__ import annotations

import base64
import contextlib
try:
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]
import ipaddress
import json
import os
import re
import secrets
import stat
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import urlsplit

from . import data_classes

SCHEMA = 1
MAX_DAYS = 30
MAX_FILES = 60
MAX_ROW_BYTES = 8192
MAX_BYTES = 10**12
MAX_MISSED = 1_000_000                 # bytes in one day's counter
SEALED_PREFIX = "SEAL1:"

_OUTCOMES = ("ok", "error", "timeout", "unknown")
_PURPOSE_RE = re.compile(r"^[a-z][a-z0-9]*(?:[._-][a-z0-9]+){0,7}$")
_ACTOR_RE = re.compile(r"^[a-z][a-z0-9-]*(?::[a-z0-9_.@-]+)?$")
_ID_RE = re.compile(r"^[A-Za-z0-9_.:@/-]{0,128}$")
_DAY_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})\.jsonl$")
_MISSED_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})\.missed$")
_PROCESS_RE = re.compile(r"^process:[a-z0-9][a-z0-9._-]{0,63}$")


class EgressError(ValueError):
    """A malformed ledger write or a refused path."""


def ledger_dir() -> Path:
    override = os.environ.get("CERYS_APP_EGRESS_DIR")
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "state"
    return root / "cerys-desktop" / "egress"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _seal_state() -> tuple[bytes | None, bool]:
    """Return ``(runtime_key, locked)`` for optional row sealing.

    No wrapped keyfile means a pre-B3 install and plaintext JSONL. A keyfile
    with no runtime key means the state is locked: refuse rather than downgrade
    new rows to plaintext.
    """
    try:
        from . import state_crypto
    except Exception:  # pragma: no cover - broken install
        return None, False
    try:
        keyfile = state_crypto.key_path()
    except Exception:  # pragma: no cover - broken install
        return None, False
    if not keyfile.exists():
        return None, False
    try:
        key = state_crypto.load_runtime_key()
    except Exception as exc:
        raise EgressError(f"state key is not readable: {exc}") from exc
    return key, key is None


def _seal_line(key: bytes, line: bytes) -> bytes:
    from . import state_crypto

    return SEALED_PREFIX.encode() + base64.b64encode(
        state_crypto.encrypt_blob(key, line))


def _open_line(key: bytes, line: str) -> bytes:
    from . import state_crypto

    try:
        blob = base64.b64decode(line[len(SEALED_PREFIX):], validate=True)
        return state_crypto.decrypt_blob(key, blob)
    except Exception as exc:
        raise EgressError("egress row is not authentic") from exc


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _ensure_dir(path: Path) -> None:
    if path.is_symlink():
        raise EgressError("the egress directory must not be a symlink")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        st = path.lstat()
    except OSError as exc:
        raise EgressError(f"cannot inspect the egress directory: {exc}") from exc
    if not stat.S_ISDIR(st.st_mode):
        raise EgressError("the egress path is not a directory")
    if st.st_uid != os.getuid():
        raise EgressError("the egress directory belongs to another user")
    if st.st_mode & 0o077:
        os.chmod(path, 0o700)


def _parse_day(name: str, pattern: re.Pattern = _DAY_RE) -> datetime | None:
    match = pattern.match(name)
    if not match:
        return None
    try:
        return datetime(int(match[1]), int(match[2]), int(match[3]),
                        tzinfo=timezone.utc)
    except ValueError:
        return None


def validate_destination(value: object) -> str:
    """A bare ``host:port``, ``[ipv6]:port`` or ``process:<name>``.

    ``process:`` is the honest coarse form for a launched network-capable
    tool/library whose destination is not knowable at launch. It is never a
    URL, path or wildcard.
    """
    text = str(value or "").strip()
    if text.lower().startswith("process:"):
        name = text.split(":", 1)[1].strip().lower()
        if not _PROCESS_RE.match(f"process:{name}"):
            raise EgressError("process destination is invalid")
        return f"process:{name}"
    if not text or len(text) > 320:
        raise EgressError("destination must be host:port")
    if any(character in text for character in "*/@?# \t\r\n\0"):
        raise EgressError("destination must be host:port (no URL or path)")
    if text.startswith("["):
        host, separator, port_text = text[1:].partition("]:")
        try:
            ipaddress.IPv6Address(host)
        except ValueError as exc:
            raise EgressError("destination must be host:port") from exc
    else:
        if "[" in text or "]" in text:
            raise EgressError("destination must be host:port (no URL or path)")
        host, separator, port_text = text.rpartition(":")
    if not separator or not host or not port_text.isdigit():
        raise EgressError("destination must be host:port")
    if len(port_text) > 5 or (len(port_text) > 1 and port_text.startswith("0")):
        raise EgressError("destination port is invalid")
    port = int(port_text)
    if port < 1 or port > 65535:
        raise EgressError("destination port is out of range")
    return text.lower()


def destination_from_url(url: object, *, allow_credentials: bool = False) -> str:
    """The ledger form of a URL: host:port, no path, query or credentials."""
    parts = urlsplit(str(url or ""))
    if parts.scheme.lower() not in ("http", "https"):
        raise EgressError("only http/https URLs have an egress destination")
    if (parts.username or parts.password) and not allow_credentials:
        raise EgressError("URLs with credentials are not ledgerable")
    host = (parts.hostname or "").lower().strip(".")
    if not host:
        raise EgressError("URL has no host")
    port = parts.port or (443 if parts.scheme.lower() == "https" else 80)
    if ":" in host:
        return f"[{host}]:{port}"
    return f"{host}:{port}"


def is_loopback(destination: object) -> bool:
    """True for localhost/loopback destinations (no data left the machine)."""
    text = str(destination or "").strip().lower()
    if text.startswith("["):
        host = text[1:].split("]", 1)[0]
    else:
        host = text.rpartition(":")[0]
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False                    # a name: "127.example.org" is somebody's server


def _identifier(value: object, label: str) -> str:
    text = str(value or "").strip()
    if len(text) > 128 or not _ID_RE.match(text):
        raise EgressError(f"{label} is invalid")
    return text


def _row(
    *,
    destination: object,
    purpose: object,
    data_class: object,
    bytes_sent: object,
    task: object = "",
    receipt: object = "",
    outcome: object = "ok",
    actor: object = "",
    moment: datetime | None = None,
) -> dict[str, Any]:
    purpose_text = str(purpose or "").strip()
    if not _PURPOSE_RE.match(purpose_text):
        raise EgressError("purpose must be a short dotted name")
    try:
        cls = data_classes.validate(data_class)
    except ValueError as exc:
        raise EgressError("data class is invalid") from exc
    outcome_text = str(outcome or "ok").strip().lower()
    if outcome_text not in _OUTCOMES:
        raise EgressError("outcome must be ok, error, timeout or unknown")
    actor_text = str(actor or "").strip()
    if actor_text and not _ACTOR_RE.match(actor_text):
        raise EgressError("actor is invalid")
    try:
        sent = int(bytes_sent)
    except (TypeError, ValueError) as exc:
        raise EgressError("bytes must be an integer") from exc
    if sent < 0 or sent > MAX_BYTES:
        raise EgressError("bytes is out of range")
    stamp = moment or _now()
    return {
        "schema": SCHEMA,
        "ts": _iso(stamp),
        "id": "eg_" + secrets.token_hex(12),
        "destination": validate_destination(destination),
        "purpose": purpose_text,
        "data_class": cls,
        "bytes": sent,
        "task": _identifier(task, "task"),
        "receipt": _identifier(receipt, "receipt"),
        "outcome": outcome_text,
        "actor": actor_text,
    }


_APPEND = (os.O_WRONLY | os.O_CREAT | os.O_APPEND
           | getattr(os, "O_NOFOLLOW", 0))
_IO_LOCK = threading.Lock()


@contextlib.contextmanager
def _ledger_lock(directory: Path):
    """Serialize appends and legacy-row rewrites across threads and processes."""
    with _IO_LOCK:
        _ensure_dir(directory)
        lock_path = directory / ".lock"
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            yield
        finally:
            if fcntl is not None:
                with contextlib.suppress(OSError):
                    fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)


def _count_missed(directory: Path, day: str) -> None:
    """Count one row that could not be sealed. Never raises: the caller is
    already reporting the real refusal."""
    try:
        _ensure_dir(directory)
        fd = os.open(directory / f"{day}.missed", _APPEND, 0o600)
        try:
            os.fchmod(fd, 0o600)
            if os.fstat(fd).st_size < MAX_MISSED:
                os.write(fd, b".")
        finally:
            os.close(fd)
        _prune_if_needed(directory)
    except (EgressError, OSError):
        pass


def missed(*, days: int = 14, root: Path | str | None = None) -> int:
    """Rows not recorded in the last ``days`` days because the state was
    locked. Readable while locked."""
    directory = Path(root).expanduser() if root is not None else ledger_dir()
    cutoff = _now() - timedelta(days=days)
    total = 0
    for moment, path in _ledger_files(directory, _MISSED_RE):
        if moment >= cutoff:
            try:
                total += path.stat().st_size
            except OSError:
                pass
    return total


def record(
    *,
    destination: object,
    purpose: object,
    data_class: object,
    bytes_sent: object = 0,
    task: object = "",
    receipt: object = "",
    outcome: object = "ok",
    actor: object = "",
    at: datetime | None = None,
    root: Path | str | None = None,
) -> dict[str, Any]:
    """Append one validated row and return it.

    The caller must write **after** the egress attempt. A denial or a blocked
    URL never reaches this function. Raise :class:`EgressError` rather than
    silently dropping a malformed row.
    """
    row = _row(destination=destination, purpose=purpose, data_class=data_class,
               bytes_sent=bytes_sent, task=task, receipt=receipt,
               outcome=outcome, actor=actor, moment=at)
    line = json.dumps(row, separators=(",", ":"), ensure_ascii=False).encode()
    if len(line) + 1 > MAX_ROW_BYTES:
        raise EgressError("egress row is too large")
    key, locked = _seal_state()
    directory = Path(root).expanduser() if root is not None else ledger_dir()
    if locked:
        _count_missed(directory, row["ts"][:10])
        raise EgressError("egress ledger is encrypted and the state is locked")
    if key is not None:
        line = _seal_line(key, line)
    with _ledger_lock(directory):
        path = directory / (row["ts"][:10] + ".jsonl")
        if path.is_symlink():
            raise EgressError("the egress ledger must not be a symlink")
        fd = os.open(path, _APPEND, 0o600)
        try:
            os.fchmod(fd, 0o600)
            payload = line + b"\n"
            written = 0
            while written < len(payload):
                written += os.write(fd, payload[written:])
        finally:
            os.close(fd)
        if key is not None:
            _seal_legacy_locked(key, directory)
    _prune_if_needed(directory)
    return row


def try_record(**kwargs: Any) -> bool:
    """Best-effort variant for optional app instrumentation.

    A broken/unwritable ledger must not turn a completed request into a crash,
    but the failure is visible to the caller (and can be surfaced in a test).
    """
    try:
        record(**kwargs)
        return True
    except (EgressError, OSError):
        return False


def _ledger_files(directory: Path, pattern: re.Pattern = _DAY_RE,
                  ) -> list[tuple[datetime, Path]]:
    if not directory.is_dir() or directory.is_symlink():
        return []
    try:
        st = directory.lstat()
        if st.st_uid != os.getuid():
            return []
        if st.st_mode & 0o077:
            os.chmod(directory, 0o700)
    except OSError:
        return []
    rows = []
    for path in directory.iterdir():
        moment = _parse_day(path.name, pattern)
        if moment is None or path.is_symlink() or not path.is_file():
            continue
        try:
            st = path.lstat()
            if st.st_uid != os.getuid():
                continue
            if st.st_mode & 0o077:
                os.chmod(path, 0o600)
        except OSError:
            continue
        rows.append((moment, path))
    rows.sort(key=lambda item: item[0], reverse=True)
    return rows


def _prune_if_needed(directory: Path) -> None:  # noqa: F811
    cutoff = _now() - timedelta(days=MAX_DAYS)
    for pattern in (_DAY_RE, _MISSED_RE):
        for index, (moment, path) in enumerate(_ledger_files(directory, pattern)):
            if index >= MAX_FILES or moment < cutoff:
                try:
                    path.unlink()
                except OSError:
                    pass


def _seal_legacy_locked(key: bytes, directory: Path) -> int:
    rewritten = 0
    for _moment, path in _ledger_files(directory):
        if path.is_symlink() or not path.is_file():
            continue
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        lines = raw.splitlines()
        if not lines or all(line.startswith(SEALED_PREFIX.encode()) for line in lines if line.strip()):
            continue
        out = bytearray()
        for line in lines:
            if not line.strip():
                continue
            out += (line if line.startswith(SEALED_PREFIX.encode()) else _seal_line(key, line)) + b"\n"
        tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}-{secrets.token_hex(4)}")
        try:
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(out)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(tmp, path)
            os.chmod(path, 0o600)
            rewritten += 1
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass
    return rewritten


def seal_legacy(key: bytes, *, root: Path | str | None = None) -> int:
    """Seal any plaintext legacy rows in place when the state key is unlocked. Returns files rewritten."""
    directory = Path(root).expanduser() if root is not None else ledger_dir()
    if not directory.is_dir() or directory.is_symlink():
        return 0
    with _ledger_lock(directory):
        return _seal_legacy_locked(key, directory)


def prune(*, days: int = MAX_DAYS, keep: int = MAX_FILES,
          root: Path | str | None = None) -> int:
    """Delete ledger segments older than ``days`` or beyond ``keep``."""
    if days < 1 or days > 3650:
        raise EgressError("days is out of range")
    if keep < 1 or keep > 3650:
        raise EgressError("keep is out of range")
    directory = Path(root).expanduser() if root is not None else ledger_dir()
    cutoff = _now() - timedelta(days=days)
    removed = 0
    for pattern in (_DAY_RE, _MISSED_RE):
        for index, (moment, path) in enumerate(_ledger_files(directory, pattern)):
            if index >= keep or moment < cutoff:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
    return removed


def clear(*, root: Path | str | None = None) -> int:
    """Delete every ledger file, and the counts of missed rows. The owner's own request; works while locked."""
    directory = Path(root).expanduser() if root is not None else ledger_dir()
    removed = 0
    for pattern in (_DAY_RE, _MISSED_RE):
        for _moment, path in _ledger_files(directory, pattern):
            path.unlink(missing_ok=True)
            removed += 1
    return removed


def _valid_row(payload: object) -> dict[str, Any] | None:
    if not isinstance(payload, dict):
        return None
    if payload.get("schema") != SCHEMA:
        return None
    try:
        checked = _row(
            destination=payload.get("destination"),
            purpose=payload.get("purpose"),
            data_class=payload.get("data_class"),
            bytes_sent=payload.get("bytes", 0),
            task=payload.get("task", ""),
            receipt=payload.get("receipt", ""),
            outcome=payload.get("outcome", "unknown"),
            actor=payload.get("actor", ""),
            moment=datetime.fromisoformat(
                str(payload.get("ts", "")).replace("Z", "+00:00")
            ),
        )
    except (EgressError, TypeError, ValueError):
        return None
    checked["id"] = str(payload.get("id") or checked["id"])[:40]
    return checked


def read_events(*, days: int = 14, limit: int = 500,
                data_class: str | None = None,
                purpose: str | None = None,
                root: Path | str | None = None) -> list[dict[str, Any]]:
    """Newest-first rows, bounded by days/limit and optional filters."""
    if days < 1:
        raise EgressError("days must be positive")
    if limit < 1 or limit > 100_000:
        raise EgressError("limit is out of range")
    wanted_class = None
    if data_class:
        try:
            wanted_class = data_classes.validate(data_class)
        except ValueError as exc:
            raise EgressError("data class is invalid") from exc
    directory = Path(root).expanduser() if root is not None else ledger_dir()
    key, locked = _seal_state()
    if key is not None:
        seal_legacy(key, root=directory)
    rows: list[dict[str, Any]] = []
    for _, path in _ledger_files(directory)[:days]:
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in reversed(raw.splitlines()):
            if not line.strip():
                continue
            try:
                if line.startswith(SEALED_PREFIX):
                    if key is None:
                        raise EgressError(
                            "egress ledger is encrypted and the state is locked"
                            if locked else
                            "egress ledger is encrypted and no state key is available")
                    payload = json.loads(_open_line(key, line).decode("utf-8"))
                else:
                    if locked:
                        continue            # legacy plaintext rows stay hidden while the ledger is encrypted+locked
                    payload = json.loads(line)
            except EgressError:
                raise
            except (json.JSONDecodeError, UnicodeDecodeError):
                continue
            row = _valid_row(payload)
            if row is None:
                continue
            if wanted_class and row["data_class"] != wanted_class:
                continue
            if purpose and row["purpose"] != purpose:
                continue
            rows.append(row)
            if len(rows) >= limit:
                return rows
    return rows


def summary(*, days: int = 14, limit: int = 20_000,
            root: Path | str | None = None) -> dict[str, Any]:
    """Counts for the CLI/Home privacy card; no content is returned."""
    rows = read_events(days=days, limit=limit, root=root)
    by_class = {name: 0 for name in data_classes.CLASSES}
    by_outcome = {name: 0 for name in _OUTCOMES}
    by_purpose: dict[str, int] = {}
    by_destination: dict[str, int] = {}
    total_bytes = 0
    for row in rows:
        by_class[row["data_class"]] += 1
        by_outcome[row["outcome"]] += 1
        by_purpose[row["purpose"]] = by_purpose.get(row["purpose"], 0) + 1
        by_destination[row["destination"]] = by_destination.get(row["destination"], 0) + 1
        total_bytes += int(row["bytes"])
    top_purposes = sorted(by_purpose.items(), key=lambda item: (-item[1], item[0]))[:8]
    top_destinations = sorted(by_destination.items(),
                              key=lambda item: (-item[1], item[0]))[:8]
    return {
        "available": True,
        "days": days,
        "count": len(rows),
        "bytes": total_bytes,
        "classes": by_class,
        "outcomes": by_outcome,
        "purposes": [{"purpose": name, "count": count}
                     for name, count in top_purposes],
        "destinations": [{"destination": name, "count": count}
                         for name, count in top_destinations],
        "latest": rows[0] if rows else None,
        "missed": missed(days=days, root=root),
    }


def rows_for_cli(*, days: int = 14, limit: int = 50,
                 root: Path | str | None = None) -> Iterable[dict[str, Any]]:
    return read_events(days=days, limit=limit, root=root)
