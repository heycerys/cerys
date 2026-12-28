"""The speed history (off by default; /model history on, or Cerys Desktop's Model tab): how much and how fast her engine worked, per day.

Every SAMPLE_S this reads her engine's own running totals (GET /metrics on this computer) and adds what is new to today's row in
~/.config/cerys/model_history.json (scripts/model_store.py: owner-only, 90 days). Totals only: numbers of requests and
tokens, and the time they took, whoever asked. Never a word, a conversation or a program's name. While it is off, nothing is read
and nothing is written. An API model runs elsewhere and isn't counted.
"""
from __future__ import annotations

import asyncio
import importlib.util
import logging

import httpx
from fastapi.concurrency import run_in_threadpool

from . import llm

log = logging.getLogger("assistant.history")
SAMPLE_S = 30


def _load_store():
    spec = importlib.util.spec_from_file_location("server_model_store", llm.ROOT / "scripts" / "model_store.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


store = _load_store()
_last: dict = {"key": None, "totals": None}
FIELDS = {"requests": "requests", "read": "prompt_tokens", "reused": "reused", "written": "output_tokens",
          "read_ms": "prompt_ms", "write_ms": "decode_ms"}


def new_since_last(metrics: dict) -> tuple[str, dict] | None:
    """(model, counts) since the last sample. The first sample only marks where to start: what came before the history was
    switched on isn't in it. After an engine restart its totals start at nothing, so all of them are new."""
    name, totals = (metrics.get("engine") or {}).get("model"), metrics.get("totals") or {}
    if not isinstance(name, str) or not name or "requests" not in totals:
        return None
    now = {k: float(totals.get(f) or 0) for k, f in FIELDS.items()}
    key, before, first = (name, totals.get("since")), _last["totals"], _last["key"] is None
    same = _last["key"] == key
    _last.update(key=key, totals=now)
    if first:
        return None
    counts = {k: v - before[k] for k, v in now.items()} if same else now
    return (name, counts) if counts["requests"] > 0 and min(counts.values()) >= 0 else None


async def sample() -> None:
    if not await run_in_threadpool(store.history_on):
        _last.update(key=None, totals=None)
        return
    if llm._is_ollama():
        return
    async with httpx.AsyncClient(timeout=5, trust_env=False) as c:
        r = await c.get(f"{llm._root()}/metrics", headers=llm._headers())
        r.raise_for_status()
    if found := new_since_last(r.json()):
        await run_in_threadpool(store.add_history, *found)


async def loop() -> None:
    while True:
        try:
            await sample()
        except Exception as err:  # noqa: BLE001 - her engine may be off or restarting
            log.debug("no sample (%s)", type(err).__name__)
        await asyncio.sleep(SAMPLE_S)
