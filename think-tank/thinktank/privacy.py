"""What may leave this computer.

The owner's rule: what they ask, their scenarios and anything about Cerys Desktop stay here. A web search goes out only when they have seen its
exact words and said yes.

- :func:`outside` says which models of a run aren't on this computer. A private run (thinktank/ask.py, and a council on one) refuses to start
  with one of those.
- :class:`SearchGate` sits inside the search client. A search whose words weren't approved raises, whoever asked for it, and only pages that an
  approved search returned can be opened. So a forgotten check somewhere else can't send anything.
- :func:`flags` marks the words in a proposed search that look personal, for the page that asks the owner.
"""

from __future__ import annotations

import ipaddress
import re
import threading
from typing import Any, Callable, Iterable
from urllib.parse import urlsplit

from .config import role_route, seat_route

# Names that mean this computer's own projects: never in a search the think tank proposes.
OWN_NAMES = ("cerys", "cerysd", "think tank", "thinktank")
MAX_SEARCHES = 16
MAX_QUERY = 160


class NotApproved(Exception):
    """A search or page the owner didn't say yes to."""


def is_here(url: str) -> bool:
    """An address of this computer."""
    try:
        host = (urlsplit(url if "://" in url else f"http://{url}").hostname or "").lower()
    except ValueError:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _outside(config: dict[str, Any], provider: str, model: str) -> str:
    base = (config.get(provider) or {}).get("base_url") or ""
    if provider == "api" and not base:
        base = "https://api.openai.com/v1"
    if base and not is_here(base):
        return urlsplit(base if "://" in base else f"http://{base}").hostname or "another computer"
    if provider == "ollama" and re.search(r"[:-]cloud$", (model or "").strip(), re.I):
        return "Ollama's cloud"                                # served by this computer's Ollama, answered elsewhere
    return ""


def outside(config: dict[str, Any], roles: Iterable[str] = (), seats: Iterable[str] = ()) -> dict[str, str]:
    """{role or seat: where it is} for every one that isn't on this computer."""
    out = {}
    for role in roles:
        if where := _outside(config, *role_route(config, role)):
            out[role] = where
    for seat in seats:
        route = seat_route(config, seat)
        if where := _outside(config, route["provider"], route["model"]):
            out[seat] = where
    return out


def stays_here_problem(config: dict[str, Any], roles: Iterable[str] = (), seats: Iterable[str] = ()) -> str:
    """"" when everything runs here, else what to change."""
    away = outside(config, roles, seats)
    if not away:
        return ""
    who = ", ".join(f"{name} ({where})" for name, where in away.items())
    return ("This stays on this computer, but these models don't: " + who + ". Choose Cerys's brain or a local Ollama model for them in Settings.")


def _plain(text: object) -> str:
    return " ".join(str(text or "").split())[:MAX_QUERY]


def names_own(text: str) -> bool:
    return any(re.search(rf"(?<![a-z]){re.escape(name)}(?![a-z])", text.lower()) for name in OWN_NAMES)


def flags(query: str, private: str = "") -> list[str]:
    """Words in a proposed search that look personal: this computer's own names, addresses, numbers, and names from the owner's own words."""
    found: list[str] = [n for n in OWN_NAMES if re.search(rf"(?<![a-z]){re.escape(n)}(?![a-z])", query.lower())]
    found += re.findall(r"\S+@\S+|\b\d{5,}\b|\b\d[\d,.]*\d\b(?=\s*(?:dollars|euros|usd|eur))|[$€£]\s?\d[\d,.]*", query)
    # A capitalised word in the middle of the owner's sentence is probably a name of somebody or some place.
    names = {w.lower() for w in re.findall(r"(?<=[a-z,;] )([A-Z][a-z]{2,})\b", private)}
    found += [w for w in re.findall(r"[A-Za-z]{3,}", query) if w.lower() in names]
    return list(dict.fromkeys(found))[:6]


class SearchGate:
    """The searches the owner said yes to, word for word."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._queries: set[str] = set()
        self._pages: set[str] = set()

    def approve(self, queries: Iterable[str]) -> None:
        with self._lock:
            self._queries.update(q for q in map(_plain, queries) if q)

    def check(self, query: str) -> None:
        with self._lock:
            if _plain(query) not in self._queries:
                raise NotApproved("that search wasn't approved")

    def found(self, urls: Iterable[str]) -> None:
        with self._lock:
            self._pages.update(u for u in urls if u)

    def check_page(self, url: str) -> None:
        with self._lock:
            if url not in self._pages:
                raise NotApproved("that page didn't come from an approved search")


# (searches, why) -> the ones the owner said yes to, as they left them. They may have changed the words.
Approver = Callable[[list[dict[str, Any]], str], list[str]]


def ask_owner(gate: SearchGate, approver: Approver | None, queries: Iterable[str], why: str, private: str = "", *, keep_own: bool = False) -> list[str]:
    """Show the owner these searches and return what they approved (now open in the gate). Nobody to ask means no.

    A search that names Cerys isn't even proposed, unless ``keep_own``."""
    wanted = [q for q in dict.fromkeys(map(_plain, queries)) if len(q) > 2 and (keep_own or not names_own(q))][:MAX_SEARCHES]
    if not wanted or approver is None:
        return []
    said = approver([{"q": q, "flags": flags(q, private)} for q in wanted], why)
    yes = [q for q in dict.fromkeys(map(_plain, said or [])) if len(q) > 2][:MAX_SEARCHES]
    gate.approve(yes)
    return yes


class Desk:
    """Where a search request waits for the owner's answer. One at a time; :meth:`answer` may come from any thread."""

    def __init__(self, show: Callable[[dict[str, Any] | None], None], *, stop: threading.Event | None = None, wait_s: float = 1800.0) -> None:
        self._show, self._stop, self.wait_s = show, stop, wait_s
        self._cond = threading.Condition()
        self._n, self._open, self._said, self._gone = 0, 0, None, False

    def __call__(self, searches: list[dict[str, Any]], why: str) -> list[str]:
        with self._cond:
            if self._gone:
                return []
            self._n += 1
            self._open, self._said = self._n, None
            request = {"id": self._n, "searches": searches, "why": why}
        self._show(request)
        waited = 0.0
        with self._cond:
            while self._said is None and not self._gone and waited < self.wait_s and not (self._stop is not None and self._stop.is_set()):
                self._cond.wait(0.25)
                waited += 0.25
            said, self._open = self._said or [], 0
        self._show(None)
        return said

    def answer(self, request_id: object, queries: object) -> bool:
        """The owner's yes to these searches (an empty list: none). False when nothing is waiting under that number."""
        if not isinstance(queries, list) or not all(isinstance(q, str) for q in queries):
            raise ValueError("the searches are a list of words")
        with self._cond:
            if not self._open or request_id != self._open:
                return False
            self._said = queries[:MAX_SEARCHES]
            self._cond.notify_all()
            return True

    def nobody(self) -> None:
        """Whoever could answer has gone: every request from now on is a no."""
        with self._cond:
            self._gone = True
            self._cond.notify_all()
