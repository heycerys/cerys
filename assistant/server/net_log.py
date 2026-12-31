"""Rows in Cerys Desktop's network log (shared/egress.py) for what the brain sends out. The desk's twin is desk/net_ledger.py.

A row says where, what for, how many bytes and whether it worked: never the words, never an address in full. It is written
after the attempt, never for an address that was refused, and it never breaks a request. Without Cerys Desktop on this computer there
is no log. A new network call in server/ or scripts/ needs a row: Cerys Desktop's scripts/check-egress.sh counts them.
"""
from __future__ import annotations

import os

from . import cerys_app_link, permissions


def _row(place: str, purpose: str, sent: int, ok: bool | None, data_class: str = "private") -> None:
    try:
        egress = cerys_app_link.shared("egress")
        if "://" in place:
            try:
                where = egress.destination_from_url(place)
            except Exception:
                where = egress.destination_from_url(place, allow_credentials=True)
        else:
            where = place
        if not egress.is_loopback(where):
            egress.try_record(destination=where, purpose=purpose, data_class=data_class, bytes_sent=sent,
                              outcome="unknown" if ok is None else "ok" if ok else "error", actor="cerys")
    except Exception:  # noqa: BLE001 - instrumentation
        pass


def request(url: str, purpose: str, sent: int, ok: bool, data_class: str = "private") -> None:
    """One request to `url`. A program on this computer gets no row. `data_class`: "internal" when nothing of the owner's is in it."""
    _row(url, purpose, sent, ok, data_class)


def program(name: str, purpose: str, ok: bool = True) -> None:
    """A program was started that goes online by itself: the row says that it ran, not where it went."""
    _row(f"process:{name}", purpose, 0, ok)


def command(text: str, cwd: str | os.PathLike, code: int) -> None:
    """A shell command of hers has run: a row for each program in it that goes online (scripts/net_words.py). The exit code is the whole
    line's, so anything but 0 is "unknown"."""
    try:
        names = permissions.net_words.programs(text, cwd)
        if not names and permissions.net_words.looks_online(text):
            names = ["unknown"]
        for name in names:
            _row(f"process:{name}", "cerys.command", 0, None if code else True)
    except Exception:  # noqa: BLE001 - instrumentation
        pass


def search(base_url: str, purpose: str, sent: int, ok: bool) -> None:
    """A web search. SearXNG runs on this computer, but it passes the words on to search engines, so it is not "local"."""
    try:
        egress = cerys_app_link.shared("egress")
        here = egress.is_loopback(egress.destination_from_url(base_url))
    except Exception:  # noqa: BLE001 - instrumentation
        return
    _row("process:searxng" if here else base_url, purpose, sent, ok)
