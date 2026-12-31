"""Cerys's egress-ledger helper.

One import point for the optional monorepo ``shared`` package, so the model
providers and web tools do not each add the repo root to ``sys.path``. A
missing ``shared`` package (a standalone Cerys checkout) disables the sink
instead of breaking the app.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

_REPO_ROOT = Path(os.environ.get("CERYS_APP_ROOT") or Path(__file__).resolve().parents[2])
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

try:
    from shared import egress as _egress
except ImportError:  # pragma: no cover - standalone checkout
    _egress = None


def record_url(url: str, purpose: str, data_class: str, *,
               bytes_sent: int = 0, outcome: str = "ok",
               actor: str = "cerys") -> bool:
    """Best-effort ledger row for one attempted external request."""
    if _egress is None:
        return False
    try:
        try:
            destination = _egress.destination_from_url(url)
        except _egress.EgressError:
            destination = _egress.destination_from_url(url, allow_credentials=True)   # never leave a request unlogged
        if _egress.is_loopback(destination):
            return False
        return _egress.try_record(
            destination=destination,
            purpose=purpose,
            data_class=data_class,
            bytes_sent=bytes_sent,
            outcome=outcome,
            actor=actor,
        )
    except Exception:  # noqa: BLE001 - instrumentation must not break a turn
        return False


def record_search(base_url: str, purpose: str, *, bytes_sent: int = 0, outcome: str = "ok") -> bool:
    """A web search. SearXNG runs on this computer, but it passes the words on to
    search engines, so a search through it is not "local" (server/net_log.py)."""
    if _egress is None:
        return False
    try:
        here = _egress.is_loopback(_egress.destination_from_url(base_url))
    except Exception:  # noqa: BLE001
        return False
    if here:
        return record_process("searxng", purpose, bytes_sent=bytes_sent, outcome=outcome)
    return record_url(base_url, purpose, "private", bytes_sent=bytes_sent, outcome=outcome)


def record_command(names: list[str], ok: bool | None) -> None:
    """A command of hers has run: a row for each program in it that goes online
    (scripts/net_words.py names them). ok=None: it isn't known, or it still runs."""
    for name in names:
        record_process(name, "cerys.command", outcome="ok" if ok else "unknown")


def words():
    """scripts/net_words.py, which the brain uses too."""
    from safety import Safety
    return Safety.shared_rule("net_words")


def record_process(name: str, purpose: str, data_class: str = "private", *,
                   bytes_sent: int = 0, outcome: str = "ok", actor: str = "cerys") -> bool:
    """A coarse row for an opaque library/provider whose endpoints we do not
    see (for example the DuckDuckGo search library)."""
    if _egress is None:
        return False
    label = str(name or "").strip().lower()
    if not label or not all(ch.isalnum() or ch in "._-" for ch in label):
        return False
    try:
        return _egress.try_record(
            destination=f"process:{label}",
            purpose=purpose,
            data_class=data_class,
            bytes_sent=bytes_sent,
            outcome=outcome,
            actor=actor,
        )
    except Exception:  # noqa: BLE001
        return False
