"""Going on with an earlier conversation: /sessions, /resume <n>, `cerys -c` and `cerys -r`, the same in both Repls.

**Off until they switch it on** (/sessions on): then each conversation is written to $CERYS_CACHE_DIR after every answer, as /save does it: owner-only,
secrets taken out, the newest 60, and gone after 90 days or with "Forget everything" (conversation_*.json, server/retention.py). /clear begins a new one.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import time
from pathlib import Path

KEEP = 60
MAX_BYTES = 20_000_000
_now = {"file": ""}                                  # this session's own file


def _here(root: str) -> str:
    return hashlib.sha1(str(Path(root).resolve()).encode()).hexdigest()[:8]


def new() -> None:
    """The next answer starts another file."""
    _now["file"] = ""


def _title(conversation: list) -> str:
    for m in conversation:
        text = str(m.get("content") or "")
        if m.get("role") == "user" and not text.startswith("[Harness]"):
            return " ".join(text.rsplit("\n\n", 1)[-1].split())[:80]
    return "(empty)"


def write(folder: Path, root: str, data: dict, redact) -> None:
    """After an answer. Never breaks it."""
    if not data.get("conversation"):
        return
    if not _now["file"]:
        _now["file"] = f"conversation_s{time.strftime('%Y%m%d-%H%M%S')}-{_here(root)}-{secrets.token_hex(2)}.json"
    path = folder / _now["file"]

    def clean(value):
        return redact(value) if isinstance(value, str) else [clean(v) for v in value] if isinstance(value, (list, tuple)) else {k: clean(v) for k, v in value.items()} if isinstance(value, dict) else value

    raw = json.dumps(clean({**data, "title": _title(data["conversation"])}), ensure_ascii=False)
    if len(raw) > MAX_BYTES:
        return
    tmp = path.with_suffix(".new")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(raw)
    os.replace(tmp, path)
    for old in sorted(folder.glob("conversation_s2*.json"), key=lambda p: p.stat().st_mtime, reverse=True)[KEEP:]:
        old.unlink(missing_ok=True)


def listed(folder: Path, root: str | None = None) -> list[dict]:
    """The newest first: {"path", "title", "root", "at", "messages"}. `root`: only those of this folder."""
    out = []
    for path in sorted(folder.glob("conversation_s2*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        if root is not None and f"-{_here(root)}-" not in path.name:
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            out.append({"path": path, "title": str(data.get("title") or _title(data.get("conversation") or [])), "root": str(data.get("work_dir") or ""),
                        "at": path.stat().st_mtime, "messages": len(data.get("conversation") or [])})
        except (OSError, ValueError, AttributeError):
            continue
    return out


def find(folder: Path, root: str, which: str = "") -> dict | None:
    """The newest of this folder, its number in the list, or one whose first words fit."""
    rows = listed(folder, root)
    if not which:
        return rows[0] if rows else None
    if which.isdigit():
        return rows[int(which) - 1] if 0 < int(which) <= len(rows) else None
    return next((r for r in rows if which.lower() in r["title"].lower()), None)


def took_up(path: Path) -> None:
    """Goes on in the same file."""
    _now["file"] = path.name if re.match(r"conversation_s2", path.name) else ""


def ago(at: float) -> str:
    m = max(0, int((time.time() - at) / 60))
    return "just now" if m < 1 else f"{m} min ago" if m < 60 else f"{m // 60} h ago" if m < 1440 else f"{m // 1440} days ago"
