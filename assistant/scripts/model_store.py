"""What is remembered about each of her models, in ~/.config/cerys/ beside engine.json (0600, standard library only).

  model_prefs.json    {name: {"think", "context", "light"}}: the owner's settings for one model. They follow the model, not the slot.
  model_scores.json   {name: scorecard}: the last test of each model (scripts/model_tools.py test). Numbers only.
  model_used.json     {name: "YYYY-MM-DD"}: the last day a model was the one in use, for "not used any more" in the library.
  model_history.json  speed and token counts per day and model. Only written while the owner has switched it on (off by default),
                      only on this computer, only counts and times: never a word of what was said. HISTORY_DAYS are kept.

The desk (both Repls), the brain and Cerys Desktop's cockpit read this one file set, so a setting made in one shows in all.
"""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import json
import os
from pathlib import Path

THINK = ("off", "low", "medium", "high")
MIN_CONTEXT, MAX_CONTEXT = 8192, 4 << 20
MAX_MODELS = 100
HISTORY_DAYS = 90
COUNTS = ("requests", "read", "reused", "written", "read_ms", "write_ms")


def folder() -> Path:
    return Path(os.environ.get("CERYS_CONFIG_DIR") or Path.home() / ".config" / "cerys")


def _read(file: str) -> dict:
    try:
        path = folder() / file
        data = json.loads(path.read_text(encoding="utf-8")) if path.stat().st_size < 4 << 20 else {}
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


@contextlib.contextmanager
def _changing(file: str):
    """Read, change and write one file with nobody in between; owner-only from the first byte."""
    d = folder()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = os.open(d / ".model_store.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = _read(file)
        yield data
        tmp = d / (file + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        os.replace(tmp, d / file)
    finally:
        os.close(lock)


def _name(name: object) -> str:
    if not isinstance(name, str) or not name or len(name) > 160 or not name.isprintable():
        raise ValueError("that isn't a model's name")
    return name


def _rows(file: str) -> dict[str, dict]:
    return {n: r for n, r in _read(file).items() if isinstance(r, dict)}


def _keep(data: dict, name: str, row: object) -> None:
    data.pop(name, None)
    data[name] = row
    for old in list(data)[:-MAX_MODELS]:
        del data[old]


# ---------- settings per model ----------

def pref(name: str) -> dict:
    """{"think": level or None, "context": tokens or None, "light": light mode, True or False}. None: nothing was chosen for this model."""
    row = _rows("model_prefs.json").get(name) or {}
    think, context = row.get("think"), row.get("context")
    return {"think": think if think in THINK else None,
            "context": context if type(context) is int and MIN_CONTEXT <= context <= MAX_CONTEXT else None,
            "light": row.get("light") is True}


def set_pref(name: str, **change) -> dict:
    """think="low", context=65536, light=True; None forgets that setting again."""
    _name(name)
    if (think := change.get("think")) is not None and think not in THINK:
        raise ValueError(f"thinking is one of: {', '.join(THINK)}")
    context = change.get("context")
    if context is not None and (type(context) is not int or not MIN_CONTEXT <= context <= MAX_CONTEXT):
        raise ValueError(f"a context has {MIN_CONTEXT:,} to {MAX_CONTEXT:,} tokens")
    if change.get("light") not in (None, True, False):
        raise ValueError("light mode is on or off")
    with _changing("model_prefs.json") as data:
        row = {k: v for k, v in {**(data.get(name) or {}), **change}.items() if k in ("think", "context", "light") and v not in (None, False)}
        if row:
            _keep(data, name, row)
        else:
            data.pop(name, None)
    return pref(name)


def effective_think(name: str | None, default=False) -> str:
    """The thinking level a request to this model really uses: its own setting (model_prefs.json), else the global default.

    `default` is settings [model] thinking: a bool (false -> off, true -> medium) or a level name. A saved level always wins."""
    own = pref(name)["think"] if name else None
    if own:
        return own
    if isinstance(default, str):
        word = default.strip().lower()
        if word in THINK:
            return word
        if word in ("true", "yes", "on", "1"):
            return "medium"
        return "off"
    return "medium" if default is True else "off"


def engine_effort(level: str) -> str:
    """Her engine's word for a level: 'none' when off, otherwise the level itself (the engine maps medium per family)."""
    return "none" if str(level).strip().lower() in ("off", "none", "") else str(level).strip().lower()


def stamp() -> int:
    """Changes when the settings do, so a running Repl can follow them cheaply."""
    try:
        return (folder() / "model_prefs.json").stat().st_mtime_ns
    except OSError:
        return 0


# ---------- test results, and when a model was last used ----------

def scores() -> dict[str, dict]:
    return _rows("model_scores.json")


def save_score(name: str, row: dict) -> None:
    with _changing("model_scores.json") as data:
        _keep(data, _name(name), row)


def used() -> dict[str, str]:
    return {n: d for n, d in _read("model_used.json").items() if isinstance(d, str)}


def mark_used(*names: str | None) -> None:
    today = datetime.date.today().isoformat()
    names = [n for n in names if n and used().get(n) != today]
    if names:
        with _changing("model_used.json") as data:
            for n in names:
                _keep(data, _name(n), today)


# ---------- speed history: off until the owner switches it on ----------

def history_on() -> bool:
    return _read("model_history.json").get("on") is True


def set_history(on: bool) -> None:
    with _changing("model_history.json") as data:
        data["on"] = on is True


def clear_history() -> None:
    with _changing("model_history.json") as data:
        data.pop("days", None)


def add_history(name: str, counts: dict) -> bool:
    """Add to today's row for this model. False (and nothing written) while the history is off."""
    counts = {k: max(0, int(counts.get(k) or 0)) for k in COUNTS}
    if not counts["requests"] or not history_on():
        return False
    today = datetime.date.today()
    with _changing("model_history.json") as data:
        if data.get("on") is not True:
            return False
        days = data["days"] if isinstance(data.get("days"), dict) else {}
        row = days.setdefault(today.isoformat(), {}).setdefault(_name(name), {})
        for k, v in counts.items():
            row[k] = int(row.get(k) or 0) + v
        oldest = (today - datetime.timedelta(days=HISTORY_DAYS - 1)).isoformat()
        data["days"] = {d: days[d] for d in sorted(days) if d >= oldest}
    return True


def history() -> dict:
    """{"on", "rows": newest day first, one row per model and day, with speeds in tokens a second}."""
    rows = []
    days = _read("model_history.json").get("days")
    for day, models in sorted((days if isinstance(days, dict) else {}).items(), reverse=True):
        for name, r in sorted(models.items()):
            c = {k: int(r.get(k) or 0) for k in COUNTS}
            rows.append({"day": day, "model": name, **c,
                         "write_tps": round(c["written"] * 1000 / c["write_ms"], 1) if c["write_ms"] else None,
                         "read_tps": round((c["read"] - c["reused"]) * 1000 / c["read_ms"], 1) if c["read_ms"] else None})
    return {"on": history_on(), "rows": rows}
