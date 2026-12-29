"""How long a model on this computer reads before its first word, from one measured reading.

Before every new conversation she reads her instructions and the descriptions of her tools. A graphics card does that in seconds; a
processor alone can need many minutes, and says nothing meanwhile. The one-click test (local_models.try_out) lets the model read
SAMPLE_TOKENS once and takes the time; from that, seconds() says what the whole of it takes. Reading gets slower the longer the text
is: measured on 2026-12-28 with a 2B model on a processor with two cores, 1,024 tokens took 22 s, 2,048 took 49 s, 3,072 took 81 s
and 4,096 took 119 s. So it is an estimate, and whoever shows it says "about". Standard library only.
"""
from __future__ import annotations

import os
import threading
import time

FULL_TOKENS, LIGHT_TOKENS = 17_300, 2_500      # the desk's front, measured with the tokenizer of that model; light mode's, about
SAMPLE_TOKENS = 1_000
SLOW_S = 60                                    # a first answer that takes longer than this is worth a question
# Fixed words, nothing of the owner's. Numbered, so that no line repeats and nothing can be reused from an earlier test.
_LINE = "Line {n}: the tide comes in over the sand, turns at the old stone wall, and goes out again before the evening."


def filler(stamp: int = 0) -> str:
    return "\n".join(_LINE.format(n=stamp + n) for n in range(1, 37))


def seconds(tokens: int, read_tps: float | None) -> float | None:
    """How long `tokens` take, when SAMPLE_TOKENS were read at `read_tps` tokens a second. None: it was never measured."""
    if not read_tps or read_tps <= 0:
        return None
    k = tokens / 1024
    return 1024 / read_tps * k * (0.886 + 0.114 * k)


def about(s: float) -> str:
    """"about 20 seconds", "about a minute", "about 18 minutes"."""
    if s < 50:
        return f"about {max(5, round(s / 5) * 5)} seconds"
    return "about a minute" if s < 90 else f"about {round(s / 60)} minutes"


def offer(read_tps: float | None) -> dict | None:
    """What to ask the owner after the test, or None when the reading is quick enough: {"full_s", "light_s", "text"}."""
    full, light = seconds(FULL_TOKENS, read_tps), seconds(LIGHT_TOKENS, read_tps)
    if full is None or full <= SLOW_S:
        return None
    return {"full_s": round(full), "light_s": round(light),
            "text": f"This computer reads slowly: her first answer in a conversation takes {about(full)}. In light mode it takes {about(light)}. "
                    "She then has ten tools instead of all of them: web search and pages, reminders, memory, reading and writing files, and commands."}


# ---------- while she reads ----------

CHARS_PER_TOKEN = 3.75                         # 64,926 characters were 17,329 tokens
SHOW_FROM_S = 5                                # a shorter wait needs no words


def _work(start: float, end: float) -> float:
    """The part of seconds() that doesn't depend on the computer, for the tokens from `start` to `end`."""
    f = lambda t: t / 1024 * (0.886 + 0.114 * t / 1024)  # noqa: E731
    return f(end) - f(start)


class Progress:
    """What a runner is reading now, by estimate: it says nothing itself until its first word. One for each process that asks.

    What was sent last is kept in memory, to know how much of the next request is new; it is never written anywhere, and it is what
    the conversation in the same process holds anyway."""

    def __init__(self, clock=time.monotonic):
        self._clock, self._lock = clock, threading.Lock()
        self._last = {"id": "", "text": ""}
        self._speed: dict[str, float] = {}     # what was really measured since, tokens a second for the first 1,024
        self._now: dict | None = None

    def begin(self, ident: str, text: str, read_tps: float | None, kept: bool) -> object:
        """`text`: all that is sent, in the order the model reads it. `kept`: the model was in memory all the time since the last request."""
        same = len(os.path.commonprefix([text, self._last["text"]])) if kept and self._last["id"] == ident else 0
        start, end = same / CHARS_PER_TOKEN, len(text) / CHARS_PER_TOKEN
        with self._lock:
            speed = self._speed.get(ident) or read_tps
            self._last = {"id": ident, "text": text}
            self._now = mine = {"id": ident, "start": start, "end": end, "at": self._clock(), "kept": kept,
                                "total_s": 1024 / speed * _work(start, end) if speed else None}
        return mine

    def end(self, mine: object, answered: bool = True) -> None:
        """The first word is there (or nothing will come). A long reading says how fast this computer really is. After a request that
        was stopped nobody knows how much of it was read, so the next one counts from nothing."""
        with self._lock:
            if self._now is mine:
                self._now = None
            if not answered:
                self._last = {"id": "", "text": ""}
            elif mine["kept"] and mine["end"] - mine["start"] > 500 and not mine.get("ended"):
                self._speed[mine["id"]] = 1024 * _work(mine["start"], mine["end"]) / max(0.05, self._clock() - mine["at"])
            mine["ended"] = True

    def forget(self) -> None:
        with self._lock:
            self._last = {"id": "", "text": ""}

    def view(self) -> dict | None:
        """{"tokens", "share": 0 to 0.99 or None, "left_s", "text"}, or None when nothing is being read, or not for long."""
        with self._lock:
            now = self._now
        if now is None:
            return None
        spent, total, tokens = self._clock() - now["at"], now["total_s"], round(now["end"] - now["start"])
        what = "reading her instructions" if now["start"] < 100 else "reading"
        if total is None:
            return {"tokens": tokens, "share": None, "left_s": None, "text": f"{what}, about {round(tokens, -2):,} tokens"} if spent > SHOW_FROM_S else None
        if max(total, spent) < SHOW_FROM_S:
            return None
        if spent >= total:
            return {"tokens": tokens, "share": 0.99, "left_s": None, "text": f"{what}, longer than expected"}
        # how much is done after a part of the time: the same curve, solved for the tokens
        lo, hi = now["start"], now["end"]
        for _ in range(24):
            mid = (lo + hi) / 2
            lo, hi = (mid, hi) if _work(now["start"], mid) / _work(now["start"], now["end"]) < spent / total else (lo, mid)
        share = min(0.99, (lo - now["start"]) / max(1, now["end"] - now["start"]))
        return {"tokens": tokens, "share": round(share, 3), "left_s": round(total - spent),
                "text": f"{what}, about {share * 100:.0f}%, {about(total - spent)} left"}
