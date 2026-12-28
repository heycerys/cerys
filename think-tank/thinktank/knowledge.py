"""What the think tank knows about itself, Cerys Desktop and Cerys.

Read from their own documents each time it is needed, so it is never out of date and no copy is kept. Only the files named below are opened;
anything that looks private (LOCAL.md, *.local.md, .env, keys, "secret") is refused even if it is added to the list. What is read goes only to
models on this computer (thinktank/privacy.py).
"""

from __future__ import annotations

import math
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any

from . import __version__, store
from .config import ROOT
from .privacy import names_own
from .utils import stemmed_tokens

MAX_FILE = 400_000
SECTION = 1500                       # characters of one piece
_PRIVATE = re.compile(r"(^|/)(\.env[^/]*|local\.md|[^/]*\.local\.[^/]*|[^/]*secret[^/]*|[^/]*\.(key|pem|p12)|private_strings[^/]*)$", re.I)

ABOUT_SELF = """You are the Think Tank, a tab in Cerys Desktop. You run on this computer, on the model that Cerys runs.
What you do now:
- Ask: the owner asks anything, or describes a situation to get out of or win. You work out what winning means, set the obvious answers aside, think in several different ways, attack your own ideas, improve the ones that survive and score them twice.
- Run: you research one industry on the web, predict what breaks next, and pitch and rank product ideas for it.
- The Council: a Champion, a Devil's Advocate, a Scribe and sometimes a Pragmatist argue one idea out loud. The owner holds the gavel.
What limits you: one local model plays every part; you only know the web through searches the owner approves; nothing you predicted is checked against what happened yet; you can't build, test or change anything yourself."""

ABOUT_CERYS = """Cerys is the owner's own assistant and a trusted peer. She runs on this computer: one local model, by voice, in a desktop app, in a terminal, on the phone and on Telegram. The app's tabs: Home, Brain (her live view and voice), Think Tank (you), Model, Planner (calendar, notes, scheduled tasks), Agents, Editor, Repl (working with her) and Settings. There is a second editor for the terminal, and under it all a small kernel with approvals, a sandbox, an audit trail and encryption. Don't propose ideas that take abilities away from Cerys.
Privacy comes first in everything: no telemetry, nothing leaves the computer unless the owner turns it on.
The documents below are partly about security and plumbing. The owner lives with this every day: unless they ask about security, they mean things they can see, hear, use or enjoy, and an audit, a log or a status page isn't an answer."""


def cerys_app_root() -> Path:
    return Path(os.environ.get("CERYS_APP_ROOT") or ROOT.parent).expanduser()


def cerys_root() -> Path:
    return Path(os.environ.get("CERYS_ROOT") or ROOT.parent / "assistant").expanduser()


def _files() -> list[tuple[str, Path, str]]:
    """(name, root, pattern): the documents, and nothing else."""
    app, cerys = cerys_app_root(), cerys_root()
    return [("Cerys", app, "README.md"), ("Cerys", app, "ROADMAP.md"), ("Cerys", app, "docs/FEATURES.md"), ("Cerys", app, "docs/PRIVACY.md"),
            ("Cerys", app, "docs/ARCHITECTURE.md"), ("Cerys", app, "apps/cockpit/README.md"), ("Cerys", cerys, "README.md"),
            ("Think Tank", ROOT, "README.md"), ("Think Tank", ROOT, "docs/COUNCIL.md"), ("Think Tank", ROOT, "docs/ASK.md")]


def _read(root: Path, path: Path) -> str:
    try:
        real = path.resolve(strict=True)
        rel = real.relative_to(root.resolve())                 # a link that leads somewhere else isn't followed
        if _PRIVATE.search("/" + str(rel)) or _PRIVATE.search("/" + path.name) or not real.is_file() or real.stat().st_size > MAX_FILE:
            return ""
        return real.read_text(encoding="utf-8", errors="replace")
    except (OSError, ValueError):
        return ""


def _sections(name: str, file: str, text: str) -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    title, lines = "", []

    def flush() -> None:
        body = "\n".join(lines).strip()
        for i in range(0, len(body), SECTION):
            piece = body[i:i + SECTION].strip()
            if len(piece) > 60:
                out.append({"name": name, "file": file, "title": title, "text": piece})
    for line in text.splitlines():
        if m := re.match(r"^#{1,4}\s+(.*)", line):
            flush()
            title, lines = m[1].strip()[:120], []
        else:
            lines.append(line)
    flush()
    return out


def sections() -> list[dict[str, str]]:
    out: list[dict[str, str]] = []
    for name, root, pattern in _files():
        if not root.is_dir():
            continue
        for path in sorted(root.glob(pattern))[:120]:
            out += _sections(name, path.name, _read(root, path))
    return out


def about(text: str) -> bool:
    """Is this about Cerys Desktop, Cerys or the think tank itself?"""
    return names_own(text) or re.search(r"\b(?:yourself|this (?:tab|cockpit)|the (?:cockpit|council|planner))\b", text, re.I) is not None


def _open_items(limit: int = 1800) -> str:
    """What is unfinished, from the roadmap: the unchecked boxes."""
    text = _read(cerys_app_root(), cerys_app_root() / "ROADMAP.md")
    items = [re.sub(r"\s+", " ", m[1]).strip()[:260] for m in re.finditer(r"^- \[ \]\s+(.+?)(?=^- \[|^#|\Z)", text, re.S | re.M)]
    items += [re.sub(r"\s+", " ", m[1]).strip()[:260] for m in re.finditer(r"\*\*Open:?\*\*:?\s*(.+?)(?=\n\s*\n|\Z)", text, re.S)][:3]
    return "\n".join(f"- {x}" for x in items)[:limit]


def _own_record() -> str:
    try:
        s = store.stats()
        ideas = store.past_ideas(400)
    except Exception:                                          # noqa: BLE001 - a new data folder: nothing to tell yet
        return ""
    rated = [i for i in ideas if i.get("rating")]
    text = f"Your record so far: {s.get('runs', 0)} runs, {s.get('ideas', 0)} ideas, {s.get('councils', 0)} councils, {len(rated)} ideas rated by the owner."
    liked = [i["title"] for i in rated if i["rating"] >= 4][:5]
    if liked:
        text += " The owner liked: " + "; ".join(liked) + "."
    return text


def brief(question: str, limit: int = 9000) -> str:
    """What to know for this question: who they are, what is unfinished, and the parts of the documents that fit it best."""
    head = [f"THE THINK TANK (version {__version__})", ABOUT_SELF, _own_record(), "", "CERYS", ABOUT_CERYS]
    if items := _open_items():
        head += ["", "UNFINISHED, by the roadmap:", items]
    text = "\n".join(x for x in head if x is not None).strip()
    parts = sections()
    want = stemmed_tokens(question)
    if not parts or not want:
        return text[:limit]
    words = [stemmed_tokens(f"{p['title']} {p['text']}") for p in parts]
    seen = Counter(t for w in words for t in w)
    total = len(parts)

    def score(i: int) -> float:
        hit = want & words[i]
        titled = want & stemmed_tokens(parts[i]["title"])
        return sum(math.log(1 + total / seen[t]) for t in hit) + sum(math.log(1 + total / seen[t]) for t in titled)
    used: Counter[str] = Counter()
    for i in sorted(range(total), key=score, reverse=True):
        if score(i) <= 0:
            break
        p = parts[i]
        if used[p["file"]] >= 3:                               # not everything from one document
            continue
        piece = f"\n\n[{p['name']}, {p['file']}: {p['title'] or 'top'}]\n{p['text']}"
        if len(text) + len(piece) > limit:
            continue
        text += piece
        used[p["file"]] += 1
    return text[:limit]


def summary(question: str) -> dict[str, Any]:
    """For the page: how much was read, by document, never the text."""
    files = Counter(m[1] for m in re.finditer(r"^\[(\w[\w ]*, [^:\]]+):", brief(question), re.M))
    return {"documents": list(files)[:12]}
