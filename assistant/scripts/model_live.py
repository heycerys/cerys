"""The last few answers of a model that Ollama or llama.cpp runs, in numbers, for the Model tab: her brain and the Repls count their
own requests, because those programs don't keep the figures her engine keeps.

$XDG_RUNTIME_DIR/cerys/model_live.json (0600, folder 0700): in memory only, gone when you log out. ROWS rows of counts and times;
never a word of what was said, and not which conversation it was. Without a runtime folder nothing is kept. Standard library only.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import time
from pathlib import Path

ROWS = 50
FIELDS = ("read", "reused", "written", "read_ms", "write_ms", "first_ms", "total_ms")


def path() -> Path | None:
    base = os.environ.get("XDG_RUNTIME_DIR")
    return Path(base) / "cerys" / "model_live.json" if base and Path(base).is_dir() else None


def counts(usage: dict | None, timings: dict | None, first_s: float | None, total_s: float) -> dict:
    """One answer in numbers: the runner's own (`timings`) where it gives them, else what was measured here. Unknown stays None."""
    usage, timings = usage if isinstance(usage, dict) else {}, timings if isinstance(timings, dict) else {}
    number = lambda v: v if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0 else None  # noqa: E731
    details = usage.get("prompt_tokens_details") if isinstance(usage.get("prompt_tokens_details"), dict) else {}
    first = None if first_s is None else first_s * 1000
    # a runner may hold a whole tool call back and send it at once: then there is no writing time to measure
    writing = None if first is None or total_s * 1000 - first < 50 else total_s * 1000 - first
    out = {"read": number(usage.get("prompt_tokens")), "written": number(usage.get("completion_tokens")),
           "reused": number(timings.get("cache_n", details.get("cached_tokens"))), "read_ms": number(timings.get("prompt_ms")),
           "write_ms": number(timings.get("predicted_ms")) or writing, "first_ms": first, "total_ms": total_s * 1000}
    return {k: None if v is None else round(v) for k, v in out.items()}


def add(ident: str, row: dict) -> None:
    """Never fails an answer."""
    p = path()
    if p is None:
        return
    with contextlib.suppress(OSError, ValueError):
        p.parent.mkdir(mode=0o700, exist_ok=True)
        lock = os.open(p.with_name(".model_live.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            rows = [*rows_of(None), {"model": ident, "at": round(time.time(), 1), **{k: row.get(k) for k in FIELDS}}][-ROWS:]
            tmp = p.with_name("model_live.json.tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"rows": rows}, f)
            os.replace(tmp, p)
        finally:
            os.close(lock)


def rows_of(ident: str | None) -> list[dict]:
    """The rows of one model (None: of all), oldest first."""
    p = path()
    try:
        rows = json.loads(p.read_text(encoding="utf-8"))["rows"] if p else []
        return [r for r in rows if isinstance(r, dict) and (ident is None or r.get("model") == ident)]
    except (OSError, ValueError, KeyError, TypeError):
        return []
