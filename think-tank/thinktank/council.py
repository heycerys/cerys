"""The Council: a live argument about one idea, in turns, chaired by the Scribe and ending in a verdict.

A mode inside the Think Tank (docs/COUNCIL.md). Give it an idea from a run, or any motion you type, and a small council
argues it out line by line while you watch, as the lines are written:

- **Seats.** The Champion makes the best case, the Devil's Advocate attacks it (the Critic's role, out loud), the
  Scribe chairs, keeps order and delivers the verdict, and the Pragmatist (optional) costs it out. Three seats to
  start, four at most. Each seat has its own brief and temperature, and can have its own model (Council settings),
  so they don't nod along like a board of yes-men.
- **Order.** Opening statements → rebuttal rounds (the Scribe frames each round and puts a question to whoever is
  dodging; a councillor addressed by name may cut in out of turn) → closing statements → the Scribe's verdict:
  adopt / amend (adopt with changes) / kill, with the strongest point from each side, and for a kill, why we passed.
- **The gavel.** The owner can pause the chamber at any moment (a line being written is cut off where it stands),
  address one councillor or everyone ("new constraint"), and resume: the addressed councillor answers first, and the
  owner's words bind every later turn. Adjourn ends the debate and goes straight to the verdict; stop ends it without.
- **Budget.** A council has its own call and token caps (Council settings). It skips rounds rather than run over,
  and always keeps enough back for the verdict.
- **Untrusted text.** The motion and every councillor's line are untrusted material in every prompt (one councillor's
  output is another's untrusted input); only the owner's words are instructions, in their own section.

Everything is saved in the think-tank's database (``councils``, ``council_lines``). Nothing leaves the machine except
the model calls to the configured provider.
"""

from __future__ import annotations

import copy
import re
import secrets as _secrets
import threading
import time
from collections import deque
from datetime import datetime
from typing import Any, Callable

from . import config as _config
from . import knowledge, store
from .config import get_secret, seat_route
from .council_meta import (  # noqa: F401 - re-exported for callers of this module
    CHAIR, COMMANDS, SEATS as SEAT_META, STATUSES, VERDICT_LABELS, VERDICTS, seat_keys, seat_warning, seats_info,
    transcript_markdown,
)
from .llm import Budget, BudgetExceeded, LLMClient, LLMError, StreamCut, list_models
from .privacy import stays_here_problem
from .utils import clean_text, now_iso

STANCES = {
    "champion": ("You argue the motion is brilliant. Make the strongest honest case for it: who it helps, why now, "
                 "why it beats the alternatives. Answer every attack with substance, not optimism."),
    "advocate": ("You are the prosecutor. Attack the motion where it is weakest: competitors, thin demand, wrong "
                 "timing, hidden costs, false assumptions, who it could hurt. When the Champion pushes back, push "
                 "back on the pushback."),
    "pragmatist": ("You cost it out: what it takes to build, how long, what it costs to run, who pays and how much, "
                   "and whether the timing holds. Side with whoever the numbers favour, and say what would change "
                   "your mind."),
    "scribe": ("You chair the council. Keep order, name the real disagreement, press whoever is dodging it, and at "
               "the end deliver a fair verdict. You take no side while the debate runs."),
}
SEATS: dict[str, dict[str, Any]] = {key: {**meta, "stance": STANCES[key]} for key, meta in SEAT_META.items()}
DEBATERS = ("champion", "advocate", "pragmatist")

CHAIR_WORDS = 45
VERDICT_WORDS = 60
VERDICT_RESERVE_CALLS = 2            # the verdict, and one retry if its JSON is unusable
VERDICT_TOKENS = 1500                # what the verdict's reply and instructions cost, on top of the transcript
MAX_TRANSCRIPT_CHARS = 14_000
MAX_MOTION_CHARS = 4_000
MAX_OWNER_TEXT = 600
PAUSE_TIMEOUT_S = 1800.0

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ADDRESS = {
    "champion": re.compile(r"\bchampion\b", re.I),
    "advocate": re.compile(r"\b(?:devil[’']?s\s+advocate|advocate|prosecutor)\b", re.I),
    "pragmatist": re.compile(r"\bpragmatist\b", re.I),
    "scribe": re.compile(r"\b(?:scribe|chair)\b", re.I),
}
_LABEL = re.compile(
    r"^\s*(?:the\s+)?(?:champion|devil[’']?s\s+advocate|advocate|pragmatist|scribe|chair)\s*(?:\([^)]{0,40}\))?\s*[:—–-]\s*",
    re.I)


class _Adjourned(Exception):
    pass


class _Stopped(Exception):
    pass


class _OutOfBudget(Exception):
    pass


class _ModelDown(Exception):
    pass


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------
def prompt_text(name: str) -> str:
    return (_config.PROMPTS_DIR / f"{name}.md").read_text(encoding="utf-8")


def fill(template: str, **values: Any) -> str:
    """Fill ``<<NAME>>`` slots in one pass, so text put into one slot is never read as another slot."""
    return re.sub(r"<<([A-Z_]+)>>",
                  lambda m: str(values[m.group(1).lower()]) if m.group(1).lower() in values else m.group(0),
                  template)


def fence_safe(text: object) -> str:
    """Untrusted text for inside a <<<FENCE … FENCE>>> block: no control characters, no way to close the fence."""
    out = _CONTROL.sub(" ", str(text or ""))
    return out.replace("<<<", "‹‹‹").replace(">>>", "›››")


def clean_line(text: object, words: int) -> str:
    """A councillor's line as spoken text: no markdown, no speaker label of its own, about ``words`` long."""
    t = _CONTROL.sub(" ", str(text or ""))
    t = re.sub(r"(?m)^\s*(?:#{1,6}\s+|[-•*]\s+|\d+[.)]\s+)", "", t)
    t = t.replace("*", "").replace("__", "").replace("`", "")
    t = " ".join(t.split())
    for _ in range(2):
        t = _LABEL.sub("", t, count=1)
    if len(t) > 1 and t[0] in "\"“" and t[-1] in "\"”":
        t = t[1:-1].strip()
    parts = t.split()
    cap = max(10, int(words * 1.5))
    if len(parts) > cap:
        t = " ".join(parts[:cap]).rstrip(",;:") + "…"
    return t


def find_addressed(text: str, speaker: str, seats: list[str] | tuple[str, ...]) -> str:
    """The seat a line speaks to: the first other seat named in its first dozen or so words ("" if none)."""
    head = " ".join(str(text or "").split()[:14])
    best: tuple[int, str] | None = None
    for seat in seats:
        if seat == speaker or seat not in _ADDRESS:
            continue
        m = _ADDRESS[seat].search(head)
        if m and (best is None or m.start() < best[0]):
            best = (m.start(), seat)
    return best[1] if best else ""


def _seat_from(value: object, seats: list[str], default: str) -> str:
    text = str(value or "").strip().lower()
    if text in seats:
        return text
    for seat in seats:
        if _ADDRESS[seat].search(text):
            return seat
    return default


# ---------------------------------------------------------------------------
# Motions
# ---------------------------------------------------------------------------
def motion_from_idea(idea_id: object) -> dict[str, Any]:
    """The brief for an idea the think tank made: the pitch, its evidence, what the Critic and Judges said, and the
    owner's ratings. All of it is material to argue about."""
    try:
        iid = int(idea_id)                                     # type: ignore[arg-type]
    except (TypeError, ValueError):
        raise ValueError("idea id required") from None
    idea = store.get_idea(iid)
    if not idea:
        raise ValueError("that idea isn't there any more")
    title = clean_text(idea.get("title") or "Untitled idea", 200)
    if idea.get("run_kind") == "ask":
        return _from_ask(store.get_run(idea["run_id"]) or {}, [idea], int(idea["id"]))
    lines = [f"Motion: adopt the idea \"{title}\"."]
    if idea.get("run_industry"):
        lines.append(f"Industry: {clean_text(idea['run_industry'], 100)}")
    for label, key in (("Problem", "problem"), ("Who has it", "who_has_it"), ("Solution", "solution"),
                       ("Software angle", "software_angle"), ("Why now", "why_now")):
        if idea.get(key):
            lines.append(f"{label}: {clean_text(idea[key], 600)}")
    evidence = [clean_text(e.get("title"), 160) for e in idea.get("evidence") or []
                if isinstance(e, dict) and e.get("title")]
    if evidence:
        lines.append("Evidence the think tank found: " + "; ".join(evidence[:5]))
    critic = idea.get("critic") or {}
    if isinstance(critic, dict) and critic:
        said = []
        if critic.get("verdict"):
            said.append(f"verdict {clean_text(critic['verdict'], 20)}")
        if critic.get("competition_level"):
            said.append(f"competition {clean_text(critic['competition_level'], 20)}")
        text = "The think tank's Critic said: " + (", ".join(said) or "no verdict")
        reasons = [clean_text(r, 160) for r in critic.get("failure_reasons") or [] if r]
        if reasons:
            text += ". Risks: " + "; ".join(reasons[:4])
        comps = [clean_text(c.get("name"), 60) for c in critic.get("competitors") or []
                 if isinstance(c, dict) and c.get("name")]
        if comps:
            text += ". Competitors it found: " + ", ".join(comps[:5])
        if critic.get("notes"):
            text += ". Notes: " + clean_text(critic["notes"], 300)
        lines.append(text)
    if isinstance(idea.get("total_score"), (int, float)):
        scores = idea.get("scores") or {}
        detail = ", ".join(f"{k.replace('_', ' ')} {v:g}" for k, v in scores.items() if isinstance(v, (int, float)))
        text = f"The Judges scored it {idea['total_score']:.1f}/10" + (f" ({detail})" if detail else "")
        if idea.get("rationale"):
            text += f": {clean_text(idea['rationale'], 300)}"
        lines.append(text)
    for fb in (idea.get("feedback") or [])[:3]:
        stars = f"{fb['rating']}/5" if fb.get("rating") else "no rating"
        note = clean_text(fb.get("notes"), 200)
        lines.append(f"The owner rated it earlier: {stars}" + (f", \"{note}\"" if note else ""))
    return {"title": title, "brief": "\n".join(lines)[:MAX_MOTION_CHARS], "source_kind": "idea",
            "idea_id": int(idea["id"]), "run_id": idea.get("run_id")}


def _from_ask(run: dict[str, Any], ideas: list[dict[str, Any]], idea_id: int | None) -> dict[str, Any]:
    """The brief for the answers to a question (ask.py). The first one is the motion; the Advocate may argue for another instead."""
    ask = run.get("ask") or {}
    frame, first = ask.get("frame") or {}, ideas[0]
    title = clean_text(first.get("title") or "Untitled", 200)
    lines = [f"Motion: do \"{title}\".", f"The owner asked: {clean_text(ask.get('question') or run.get('industry'), 900)}"]
    if frame.get("winning"):
        lines.append(f"A great outcome: {clean_text(frame['winning'], 300)}")
    if frame.get("limits"):
        lines.append("Limits: " + clean_text("; ".join(frame["limits"]), 400))
    room = 2400 // len(ideas)
    for n, idea in enumerate(ideas):
        d, critic = idea.get("details") or {}, idea.get("critic") or {}
        text = f"{'What it is' if n == 0 else 'A rival, ' + chr(34) + clean_text(idea.get('title'), 120) + chr(34)}: {clean_text(idea.get('solution'), 700)}"
        for label, value in (("Why it works", idea.get("problem")), ("Risk", d.get("risk")), ("The critic", critic.get("notes"))):
            if value:
                text += f" {label}: {clean_text(value, 260)}"
        lines.append(text[:room])
    return {"title": title, "brief": "\n".join(lines)[:MAX_MOTION_CHARS], "source_kind": "idea" if idea_id else "run", "idea_id": idea_id or int(first["id"]),
            "run_id": run.get("id"), "private": True, "about_app": bool(ask.get("about_app"))}


def motion_from_run(run_id: object) -> dict[str, Any]:
    """The best answers of one run or question, against each other: the first against its rivals."""
    detail = store.get_run_detail(str(run_id or ""))
    if not detail:
        raise ValueError("that run isn't there any more")
    ideas = [i for i in detail["ideas"] if i.get("status") in ("top", "survivor")][:4]
    if not ideas:
        raise ValueError("nothing survived in that run, so there is nothing to debate")
    if detail.get("kind") == "ask":
        return _from_ask(detail, ideas, None)
    motion = motion_from_idea(ideas[0]["id"])
    rivals = "\n".join(f"A rival, \"{clean_text(i['title'], 120)}\": {clean_text(i.get('solution'), 300)}" for i in ideas[1:])
    motion["brief"] = f"{motion['brief'][:MAX_MOTION_CHARS - len(rivals) - 1]}\n{rivals}"
    return motion


def motion_from_text(text: object, about_app: bool | None = None) -> dict[str, Any]:
    """A motion the owner typed: anything at all to argue about. About Cerys Desktop, the seats know Cerys Desktop and none of it leaves this computer."""
    body = _CONTROL.sub(" ", str(text or "")).strip()
    body = re.sub(r"[ \t]+", " ", re.sub(r"\n{3,}", "\n\n", body))
    if len(body) < 8:
        raise ValueError("write the motion (at least a few words)")
    if len(body) > MAX_MOTION_CHARS:
        raise ValueError(f"a motion is at most {MAX_MOTION_CHARS} characters")
    first = body.splitlines()[0]
    about = knowledge.about(body) if about_app is None else about_app
    return {"title": clean_text(first, 160), "brief": body, "source_kind": "text", "idea_id": None, "run_id": None, "private": about, "about_app": about}


def clean_owner_text(text: object) -> str:
    out = clean_text(_CONTROL.sub(" ", str(text or "")), MAX_OWNER_TEXT)
    if len(out) < 2:
        raise ValueError("say something to the council first")
    return out


# ---------------------------------------------------------------------------
# Seats, routes and checks
# ---------------------------------------------------------------------------



def check_council_routes(config: dict[str, Any], secrets: dict[str, str] | None, seats: list[str], private: bool = False) -> str:
    """"" when every seat has a model and its provider answers, else what to fix. ``private``: every seat must be on this computer."""
    if private and (away := stays_here_problem(config, seats=seats)):
        return away
    routes = {s: seat_route(config, s) for s in seats}
    missing = [SEATS[s]["label"] for s, r in routes.items() if not r["model"]]
    if missing:
        return f"No model for: {', '.join(missing)}. Set a default model in Settings."
    for prov in dict.fromkeys(r["provider"] for r in routes.values()):
        if prov == "api" and not get_secret("api_key", secrets):
            return "A seat uses the API provider but no API key is set. Add one in Settings first."
        if prov in ("ollama", "cerys"):
            probe = list_models(config, secrets, provider=prov)
            if probe.get("error"):
                return (f"Ollama is not reachable: {probe['error']}" if prov == "ollama" else probe["error"])
            if prov == "ollama":
                chosen = [r["model"] for r in routes.values() if r["provider"] == "ollama" and r["model"]]
                installed = [m for m in probe.get("models", []) if m]
                have = {m.removesuffix(":latest") for m in installed}
                missing = list(dict.fromkeys(m for m in chosen if m.removesuffix(":latest") not in have))
                if missing:
                    return (f"These models are not installed in Ollama: {', '.join(missing)}. "
                            f"Installed: {', '.join(installed) or 'none'}. Pull them or choose another model in Settings.")
    return ""


def new_council_id() -> str:
    return datetime.now().strftime("%Y%m%d-%H%M%S") + "-c" + _secrets.token_hex(2)


# ---------------------------------------------------------------------------
# Verdicts
# ---------------------------------------------------------------------------
def verdict_word(raw: object) -> str:
    t = " ".join(re.sub(r"[^a-z]+", " ", str(raw or "").lower()).split())
    if not t:
        return ""
    if t in VERDICTS:
        return t
    if any(w in t for w in ("change", "amend", "modif", "condition", "revis")):
        return "amend"
    if t.startswith(("adopt", "accept", "approve", "pursue", "build", "yes", "go")):
        return "adopt"
    if t.startswith(("kill", "reject", "pass", "drop", "no", "decline", "abandon")):
        return "kill"
    return ""


def validate_verdict(data: Any) -> dict[str, Any]:
    if isinstance(data, list) and data and isinstance(data[0], dict):
        data = data[0]
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    if not verdict_word(data.get("verdict")):
        raise ValueError('verdict must be "adopt", "amend" or "kill"')
    return data


def normalize_verdict(data: dict[str, Any], seats: list[str]) -> dict[str, Any]:
    word = verdict_word(data.get("verdict"))

    def point(value: Any, default: str) -> dict[str, str]:
        if isinstance(value, dict):
            return {"seat": _seat_from(value.get("seat"), seats, default),
                    "point": clean_text(value.get("point") or value.get("text"), 400)}
        return {"seat": default, "point": clean_text(value, 400)}

    changes = data.get("changes") if isinstance(data.get("changes"), list) else []
    out = {
        "verdict": word,
        "label": VERDICT_LABELS[word],
        "headline": clean_text(data.get("headline"), 240),
        "reasoning": clean_text(data.get("reasoning"), 900),
        "changes": [c for c in (clean_text(x, 240) for x in changes) if c][:6] if word == "amend" else [],
        "strongest_for": point(data.get("strongest_for"), "champion"),
        "strongest_against": point(data.get("strongest_against"), "advocate"),
        "pragmatist": clean_text(data.get("pragmatist"), 300) if "pragmatist" in seats else "",
        "passed_because": clean_text(data.get("passed_because"), 300) if word == "kill" else "",
        "spoken": clean_line(data.get("spoken") or "", VERDICT_WORDS),
    }
    if not out["headline"]:
        out["headline"] = out["spoken"][:240] or VERDICT_LABELS[word]
    if word == "kill" and not out["passed_because"]:
        out["passed_because"] = out["strongest_against"]["point"] or out["headline"]
    if not out["spoken"]:
        out["spoken"] = out["headline"]
    return out


# ---------------------------------------------------------------------------
# The council
# ---------------------------------------------------------------------------
class Council:
    """One council in session. :meth:`run` argues it out on the calling thread; :meth:`gavel`, :meth:`address`,
    :meth:`resume`, :meth:`adjourn` and :meth:`stop` may be called from any other thread at any time."""

    def __init__(self, council_id: str, motion: dict[str, Any], config: dict[str, Any],
                 secrets: dict[str, str] | None = None, *, rounds: object = None, pragmatist: object = None,
                 constraint: object = "", on_event: Callable[[dict[str, Any]], None] | None = None,
                 client: Any = None, beat_s: float = 0.8, pause_timeout_s: float = PAUSE_TIMEOUT_S) -> None:
        ccfg = config.get("council") or _config.DEFAULT_CONFIG["council"]
        self.id = council_id
        self.motion = motion
        self.config = config
        try:
            self.rounds = max(1, min(4, int(rounds if rounds not in (None, "") else ccfg["rounds"])))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            raise ValueError("rounds is 1 to 4") from None
        use_pragmatist = bool(ccfg.get("pragmatist")) if pragmatist is None else bool(pragmatist)
        self.seats = seat_keys(use_pragmatist)
        self.debaters = [s for s in self.seats if s != CHAIR]
        self.words = int(ccfg.get("words_per_turn") or 80)
        self.effort = "low" if ccfg.get("deep", True) else ""
        self.routes = {s: seat_route(config, s) for s in self.seats}
        if client is None:
            budget = Budget(int(ccfg.get("max_llm_calls") or 20), int(ccfg.get("max_tokens") or 80000))
            client = LLMClient(config, secrets, budget=budget,
                               model_overrides={s: {"provider": r["provider"], "model": r["model"]}
                                                for s, r in self.routes.items()})
        self.client = client
        self.budget = client.budget
        self.on_event = on_event
        self.beat_s = max(0.0, float(beat_s))
        self.pause_timeout_s = float(pause_timeout_s)

        self._known: str | None = None
        self._cond = threading.Condition()
        self._paused = False
        self._ending = ""                     # "" | "adjourn" | "stop"
        self._owner_queue: deque[dict[str, Any]] = deque()
        self._seq = 0
        self._failures = 0
        self.constraints: list[dict[str, Any]] = []
        self.lines: list[dict[str, Any]] = []
        self.current: dict[str, Any] | None = None
        self.phase = ""
        self.round = 0
        self.status = "running"
        self.verdict: dict[str, Any] | None = None
        self.notes: list[str] = []
        self.error = ""
        self.started_at = now_iso()
        self.finished_at: str | None = None
        first = str(constraint or "").strip()
        self._first_constraint = clean_owner_text(first) if first else ""

    # -- events --------------------------------------------------------------
    def _emit(self, event_name: str, /, **data: Any) -> None:
        if self.on_event is None:
            return
        try:
            self.on_event({"event": event_name, **data})
        except Exception:                                   # noqa: BLE001 - a listener never stops the council
            pass

    def _log(self, message: str, level: str = "info") -> None:
        self._emit("log", level=level, message=clean_text(message, 400))

    def _usage(self) -> dict[str, int]:
        b = self.budget
        return {"calls": b.calls, "tokens": b.tokens, "max_calls": b.max_calls, "max_tokens": b.max_tokens}

    def seat_info(self) -> list[dict[str, Any]]:
        return seats_info(self.config, self.seats)

    def snapshot(self) -> dict[str, Any]:
        """The live state for a client that joins (or rejoins) mid-session."""
        with self._cond:
            return {"status": self.status, "paused": self._paused, "ending": self._ending, "phase": self.phase,
                    "round": self.round, "rounds": self.rounds, "current": copy.deepcopy(self.current),
                    "usage": self._usage(), "constraints": copy.deepcopy(self.constraints)}

    # -- the owner's controls (any thread) ------------------------------------
    def gavel(self) -> bool:
        """Pause the chamber now; a line being written is cut off where it stands."""
        with self._cond:
            if self.status != "running" or self._ending or self.phase == "verdict":
                return False
            if self._paused:
                return True
            self._paused = True
            self._cond.notify_all()
            seq = (self.current or {}).get("seq")
        self._emit("gavel", seq=seq)
        return True

    def address(self, to: object, text: object) -> dict[str, Any]:
        """The owner takes the floor: to one seat (it answers first on resume) or to everyone (a new constraint).
        Either way the words bind every later turn. Pauses the chamber if it isn't already."""
        target = str(to or "all").strip().lower()
        if target not in self.seats and target != "all":
            raise ValueError("address a seat on this council, or everyone")
        words = clean_owner_text(text)
        with self._cond:
            if self.status != "running" or self._ending or self.phase == "verdict":
                raise ValueError("the council isn't taking the floor now")
            was_paused = self._paused
            self._paused = True
            self._cond.notify_all()
            seq = self._next_seq()
            entry = {"to": target, "text": words, "at": seq}
            self.constraints.append(entry)
            if target != "all":
                self._owner_queue.append(entry)
            phase, round_ = self.phase, self.round
        if not was_paused:
            self._emit("gavel", seq=None)
        line = {"seq": seq, "speaker": "owner", "kind": "floor", "phase": phase, "round": round_,
                "addressed": target, "cut_in": False, "interrupted": False, "text": words, "created_at": now_iso()}
        self._record(line)
        return line

    def resume(self) -> bool:
        with self._cond:
            if not self._paused or self.status != "running":
                return False
            self._paused = False
            self._cond.notify_all()
        self._emit("resumed")
        return True

    def adjourn(self) -> bool:
        """End the debate now and go to the verdict on what was said."""
        return self._end("adjourn")

    def stop(self) -> bool:
        """End the council now, without a verdict."""
        return self._end("stop")

    def _end(self, how: str) -> bool:
        with self._cond:
            if self.status != "running":
                return False
            if self._ending != "stop":
                self._ending = how
            self._paused = False
            self._cond.notify_all()
        self._emit("ending", how=how)
        return True

    # -- the session ------------------------------------------------------------
    def run(self) -> dict[str, Any]:
        seats = self.seat_info()
        try:
            store.create_council(self.id, self.motion["title"], self.motion["brief"], self.motion["source_kind"],
                                 self.motion.get("idea_id"), self.motion.get("run_id"), self.rounds, seats, [])
        except Exception as exc:                           # noqa: BLE001 - never left "in session" by a bad start
            with self._cond:
                self.status = "failed"
                self.error = clean_text(f"Couldn't open the council: {type(exc).__name__}: {exc}", 500)
                self.finished_at = now_iso()
            self._emit("error", message=self.error)
            self._emit("done", council_id=self.id, status="failed", verdict=None, notes=[], error=self.error,
                       usage=self._usage(), finished_at=self.finished_at)
            return {"council_id": self.id, "status": "failed", "verdict": None, "notes": [], "error": self.error,
                    "usage": self._usage(), "lines": 0}
        self._emit("created", council_id=self.id, motion=self.motion["title"], source_kind=self.motion["source_kind"],
                   idea_id=self.motion.get("idea_id"), run_id=self.motion.get("run_id"), seats=seats,
                   rounds=self.rounds, words=self.words, started_at=self.started_at, usage=self._usage(),
                   warning=seat_warning(seats))
        if self._first_constraint:
            with self._cond:
                seq = self._next_seq()
                self.constraints.append({"to": "all", "text": self._first_constraint, "at": seq})
            self._record({"seq": seq, "speaker": "owner", "kind": "floor", "phase": "convene", "round": 0,
                          "addressed": "all", "cut_in": False, "interrupted": False, "text": self._first_constraint,
                          "created_at": now_iso()})
        outcome, ending = "completed", ""
        try:
            self._debate()
        except _Adjourned:
            outcome, ending = "adjourned", " (the owner adjourned it early)"
            self.notes.append("Adjourned by you: the verdict is on what was said so far.")
        except _OutOfBudget as exc:
            outcome, ending = "adjourned", " (it was cut short to stay within budget)"
            self.notes.append(f"The council's budget ran low ({exc}), so the Scribe called it early.")
        except BudgetExceeded as exc:
            outcome, ending = "adjourned", " (it was cut short to stay within budget)"
            self.notes.append(f"The council's budget ran out ({exc}), so the Scribe called it early.")
        except _Stopped:
            outcome = "stopped"
            self.notes.append("Stopped by you: no verdict.")
        except _ModelDown as exc:
            outcome = "failed"
            self.error = clean_text(f"The model stopped answering: {exc}", 500)
        except Exception as exc:                           # noqa: BLE001 - recorded, never raised to the caller
            outcome = "failed"
            self.error = clean_text(f"{type(exc).__name__}: {exc}", 500)
        finally:
            with self._cond:
                self.current = None
        if self.error:
            self._log(self.error, "error")

        if outcome in ("completed", "adjourned"):
            try:
                self.verdict = self._deliver_verdict(ending)
            except Exception as exc:                       # noqa: BLE001
                self.verdict = None
                self.notes.append(f"The Scribe couldn't deliver a verdict ({clean_text(exc, 160)}).")
            if self.verdict is None:
                outcome = "partial" if any(l["kind"] == "speech" for l in self.lines) else "stopped"
        with self._cond:
            self.status = outcome
            self._paused = False
            self.finished_at = now_iso()
            self._cond.notify_all()
        usage = self._usage()
        try:
            store.update_council(self.id, status=outcome, verdict=(self.verdict or {}).get("verdict"),
                                 verdict_detail=self.verdict, finished_at=self.finished_at, tokens=usage["tokens"],
                                 calls=usage["calls"], error=self.error or None, notes=self.notes,
                                 constraints=self.constraints)
        except Exception as exc:                           # noqa: BLE001
            self._log(f"Couldn't save the council's ending: {clean_text(exc, 160)}", "error")
        self._emit("done", council_id=self.id, status=outcome, verdict=self.verdict, notes=self.notes,
                   error=self.error, usage=usage, finished_at=self.finished_at)
        return {"council_id": self.id, "status": outcome, "verdict": self.verdict, "notes": self.notes,
                "error": self.error, "usage": usage, "lines": len(self.lines)}

    def _debate(self) -> None:
        self._set_phase("opening", 0)
        for seat in self.debaters:
            self._turn(seat, "opening", 0)
        for r in range(1, self.rounds + 1):
            # A round costs the chair's line and one turn each; keep the closings and the verdict in reach.
            if not self._affordable(calls=2 * len(self.debaters) + 1):
                skipped = "the rebuttal rounds" if r == 1 else f"rounds {r} to {self.rounds}" if r < self.rounds \
                    else f"round {r}"
                self.notes.append(f"Skipped {skipped} to stay within budget.")
                self._log(f"Skipping {skipped}: straight to closing statements, to stay within budget.", "warn")
                break
            self._set_phase("rebuttal", r)
            on_spot = self._chair(r)
            order =["advocate", "champion"] + (["pragmatist"] if "pragmatist" in self.debaters else [])
            if on_spot in order:
                order.remove(on_spot)
                order.insert(0, on_spot)
            queue: deque[tuple[str, bool, str]] = deque((s, False, "") for s in order)
            spoke: set[str] = set()
            extra = 0
            while queue:
                seat, cut_in, by = queue.popleft()
                line = self._turn(seat, "rebuttal", r, cut_in=cut_in, by=by, on_spot=(seat == on_spot and not spoke))
                spoke.add(seat)
                target = (line or {}).get("addressed") or ""
                if not target or target == seat or target not in self.debaters:
                    continue
                waiting = [q[0] for q in queue]
                if target in waiting:
                    i = waiting.index(target)
                    del queue[i]
                    queue.appendleft((target, i > 0, seat))       # jumping the queue is cutting in
                elif extra < 1 and self._affordable(calls=1 + len(queue) + (self.rounds - r) * (len(self.debaters) + 1)
                                                    + len(self.debaters)):
                    queue.appendleft((target, True, seat))        # one extra right of reply per round
                    extra += 1
        self._set_phase("closing", 0)
        order = (["pragmatist"] if "pragmatist" in self.debaters else []) + ["advocate", "champion"]
        for seat in order:
            self._turn(seat, "closing", 0)

    def _set_phase(self, phase: str, round_: int) -> None:
        with self._cond:
            self.phase, self.round = phase, round_
        label = {"opening": "Opening statements", "closing": "Closing statements", "verdict": "The verdict",
                 "rebuttal": f"Rebuttal · round {round_} of {self.rounds}"}.get(phase, phase)
        self._emit("phase", phase=phase, round=round_, rounds=self.rounds, label=label)

    # -- turns --------------------------------------------------------------------
    def _turn(self, seat: str, phase: str, round_: int, *, cut_in: bool = False, by: str = "",
              on_spot: bool = False) -> dict[str, Any] | None:
        resumed = False
        while True:
            self._checkpoint()
            self._ensure_affordable()
            task = self._task(seat, phase, round_, cut_in=cut_in, by=by, on_spot=on_spot, resumed=resumed)
            line = self._speak(seat, "speech", phase, round_, task, self.words, cut_in=cut_in and not resumed)
            if line is None or not line.get("interrupted"):
                return line
            resumed = True                                   # cut off by the gavel: they pick it back up after

    def _chair(self, round_: int) -> str:
        """The Scribe frames the round and puts a question to someone; that seat goes first ("" if no one)."""
        self._checkpoint()
        if not self._affordable(calls=1 + len(self.debaters) * 2):
            return ""
        task =(f"You are chairing. Rebuttal round {round_} of {self.rounds} is about to start. In at most "
                f"{CHAIR_WORDS} words: name the real disagreement so far in one sentence, then put one sharp question "
                f"to the councillor who is dodging it, by title. Take no side.")
        line = self._speak(CHAIR, "chair", "rebuttal", round_, task, CHAIR_WORDS)
        target = (line or {}).get("addressed") or ""
        return target if target in self.debaters else ""

    def _checkpoint(self) -> None:
        """Between lines: wait out a pause, end if asked, and let anyone the owner addressed answer first."""
        while True:
            with self._cond:
                deadline = time.monotonic() + self.pause_timeout_s
                while self._paused and not self._ending:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        self._ending = "stop"
                        self.notes.append("The chamber sat paused too long and closed.")
                        break
                    self._cond.wait(timeout=min(left, 5.0))
                if self._ending == "adjourn":
                    raise _Adjourned()
                if self._ending == "stop":
                    raise _Stopped()
                entry = self._owner_queue.popleft() if self._owner_queue else None
                phase, round_ = self.phase, self.round
            if entry is None:
                return
            self._ensure_affordable()
            seat = entry["to"]
            task = (f"The owner banged the gavel and spoke to you directly: \"{entry['text']}\". Answer the owner "
                    "first, plainly and honestly. Then say how it changes your position.")
            if seat == CHAIR:
                task += " You still take no side in the debate itself."
            self._speak(seat, "chair" if seat == CHAIR else "speech", phase or "floor", round_, task,
                        CHAIR_WORDS * 2 if seat == CHAIR else self.words, answering_owner=True)

    def _task(self, seat: str, phase: str, round_: int, *, cut_in: bool, by: str, on_spot: bool,
              resumed: bool) -> str:
        label = lambda s: SEATS[s]["label"]                  # noqa: E731
        if resumed:
            return ("The owner's gavel cut you off mid-sentence. Pick your point back up briefly, taking whatever the "
                    "owner just said into account.")
        if phase == "opening":
            return {
                "champion": "Opening statement: make your case for the motion.",
                "advocate": ("Opening statement: make your case against the motion. You may take on the Champion's "
                             "opening directly."),
                "pragmatist": ("Opening statement: cost the motion out: build effort, time, money, who pays, and "
                               "whether the timing holds."),
            }[seat]
        if phase == "closing":
            return ("Closing statement: your final position in light of everything said. Say what you won, concede "
                    "what you lost, and say what should happen to this idea.")
        head = f"Rebuttal, round {round_} of {self.rounds}."
        if cut_in and by:
            return (f"{head} You are cutting in out of turn because the {label(by)} just addressed you: answer the "
                    f"{label(by)} head-on, briefly.")
        if on_spot:
            return f"{head} The Scribe just put a question to you: answer it directly first, then press your case."
        if by:
            return f"{head} The {label(by)} just addressed you: answer them first, then press your case."
        return (f"{head} Answer the strongest point made against your position since you last spoke, naming who made "
                "it. Then add one argument nobody has made yet.")

    def _speak(self, seat: str, kind: str, phase: str, round_: int, task: str, words: int, *,
               cut_in: bool = False, answering_owner: bool = False) -> dict[str, Any] | None:
        """One line from one seat, streamed as it's written. None if the seat had nothing to say."""
        with self._cond:
            seq = self._next_seq()
            self.current = {"seq": seq, "speaker": seat, "kind": kind, "phase": phase, "round": round_,
                            "cut_in": cut_in, "answering_owner": answering_owner, "text": ""}
            turn = {k: v for k, v in self.current.items() if k != "text"}
        self._emit("turn", **turn)
        messages = self._messages(seat, task, words)

        def on_delta(chunk: str) -> None:
            with self._cond:
                if self._paused or self._ending:
                    raise StreamCut()
                if self.current is not None and self.current.get("seq") == seq:
                    self.current["text"] += chunk
            self._emit("delta", seq=seq, text=chunk)

        try:
            result = self.client.chat_stream(messages, role=seat, temperature=self.routes[seat]["temperature"],
                                             purpose=f"council {seat} {phase}", on_delta=on_delta,
                                             max_tokens=words * 3 + 120, effort=self.effort)
        except BudgetExceeded:
            self._drop(seq)
            raise
        except LLMError as exc:
            self._drop(seq)
            self._failures += 1
            self._log(f"The {SEATS[seat]['label']} couldn't speak: {clean_text(exc, 200)}", "warn")
            if self._failures >= 2:
                raise _ModelDown(clean_text(exc, 300)) from exc
            return None
        self._failures = 0
        cut = bool(result.get("cut"))
        text = clean_line(result.get("text"), words)
        if not text:
            self._drop(seq)
            if cut:
                return {"seq": seq, "speaker": seat, "interrupted": True}
            self._log(f"The {SEATS[seat]['label']} had nothing to say.", "warn")
            return None
        line = {"seq": seq, "speaker": seat, "kind": kind, "phase": phase, "round": round_,
                "addressed": find_addressed(text, seat, self.seats), "cut_in": cut_in, "interrupted": cut,
                "answering_owner": answering_owner, "text": text, "created_at": now_iso()}
        self._record(line)
        self._emit("usage", **self._usage())
        if not cut:
            self._beat()
        return line

    def _drop(self, seq: int) -> None:
        with self._cond:
            if self.current is not None and self.current.get("seq") == seq:
                self.current = None
        self._emit("drop", seq=seq)

    def _record(self, line: dict[str, Any]) -> None:
        with self._cond:
            self.lines.append(line)
            self.lines.sort(key=lambda l: l["seq"])
            if self.current is not None and self.current.get("seq") == line["seq"]:
                self.current = None
        try:
            store.add_council_line(self.id, line)
        except Exception as exc:                           # noqa: BLE001 - the chamber goes on; the log says so
            self._log(f"Couldn't save line {line['seq']}: {clean_text(exc, 160)}", "error")
        self._emit("line", **line)

    def _beat(self) -> None:
        """A breath between speakers (wakes early for the gavel)."""
        if self.beat_s <= 0:
            return
        with self._cond:
            self._cond.wait_for(lambda: self._paused or bool(self._ending), timeout=self.beat_s)

    def _next_seq(self) -> int:
        self._seq += 1
        return self._seq

    # -- prompts --------------------------------------------------------------------
    def _system(self, seat: str, words: int) -> str:
        others = "; ".join(f"the {SEATS[s]['label']}, who {SEATS[s]['duty']}" for s in self.seats if s != seat)
        return fill(prompt_text("council_seat"), seat=SEATS[seat]["label"], stance=SEATS[seat]["stance"],
                    others=others, words=words)

    def _messages(self, seat: str, task: str, words: int) -> list[dict[str, str]]:
        user = fill(prompt_text("council_turn"), motion=fence_safe(self.motion["brief"]) + self._background(), owner=self._owner_block(),
                    transcript=self._transcript_block(), task=task)
        return [{"role": "system", "content": self._system(seat, words)}, {"role": "user", "content": user}]

    def _background(self) -> str:
        """What the seats should know about Cerys Desktop, for a motion about it: from its own documents, kept nowhere."""
        if not self.motion.get("about_app"):
            return ""
        if self._known is None:
            self._known = knowledge.brief(self.motion["brief"], 6000)
        return "\n\nBACKGROUND, from Cerys Desktop's own documents:\n" + fence_safe(self._known)

    def _owner_block(self) -> str:
        with self._cond:
            items = list(self.constraints)[-8:]
        if not items:
            return "(nothing yet: argue the motion as it stands)"
        out = []
        for c in items:
            who = "to everyone" if c["to"] == "all" else f"to the {SEATS[c['to']]['label']}"
            out.append(f"- ({who}) \"{c['text']}\"")
        return "\n".join(out)

    @staticmethod
    def _render(line: dict[str, Any]) -> str:
        if line["speaker"] == "owner":
            to = "everyone" if line.get("addressed") in ("", "all") else f"the {SEATS[line['addressed']]['label']}"
            return f"[{line['seq']}] The owner, to {to}: {fence_safe(line['text'])}"
        label = SEATS[line["speaker"]]["label"]
        tags = []
        if line["kind"] == "chair":
            tags.append("chairing")
        if line["kind"] == "verdict":
            tags.append("verdict")
        if line.get("cut_in"):
            tags.append("cutting in")
        if line.get("answering_owner"):
            tags.append("answering the owner")
        end = " [cut off by the owner's gavel]" if line.get("interrupted") else ""
        return f"[{line['seq']}] {label}{' (' + ', '.join(tags) + ')' if tags else ''}: {fence_safe(line['text'])}{end}"

    def _transcript_block(self, max_chars: int = MAX_TRANSCRIPT_CHARS) -> str:
        with self._cond:
            lines = list(self.lines)
        if not lines:
            return "(nobody has spoken yet)"
        rendered = [self._render(l) for l in lines]
        if sum(len(r) + 1 for r in rendered) <= max_chars:
            return "\n".join(rendered)
        # Keep the opening statements and as much of the latest argument as fits.
        head = [r for l, r in zip(lines, rendered) if l["phase"] in ("convene", "opening")]
        room = max_chars - sum(len(r) + 1 for r in head) - 60
        tail: list[str] = []
        for l, r in zip(reversed(lines), reversed(rendered)):
            if l["phase"] in ("convene", "opening"):
                continue
            if len(r) + 1 > room:
                break
            tail.insert(0, r)
            room -= len(r) + 1
        return "\n".join(head + ["[… earlier lines left out to save space …]"] + tail)

    # -- budget --------------------------------------------------------------------
    def _transcript_tokens(self) -> int:
        with self._cond:
            chars = sum(len(l["text"]) + 40 for l in self.lines)
        return (min(chars, MAX_TRANSCRIPT_CHARS) + len(self.motion["brief"]) + 2500) // 4

    def _affordable(self, calls: int = 1) -> bool:
        """Can the council afford ``calls`` more lines and still have the verdict in reach?"""
        b = self.budget
        if b.max_calls - b.calls - calls < VERDICT_RESERVE_CALLS:
            return False
        per_line = self._transcript_tokens() + self.words * 3 + 120
        return b.max_tokens - b.tokens >= per_line * calls + self._transcript_tokens() + VERDICT_TOKENS

    def _ensure_affordable(self) -> None:
        b = self.budget
        if b.max_calls - b.calls - 1 < VERDICT_RESERVE_CALLS:
            raise _OutOfBudget(f"{b.calls} of {b.max_calls} model calls used")
        if not self._affordable(1):
            raise _OutOfBudget(f"{b.tokens:,} of {b.max_tokens:,} tokens used")

    # -- the verdict --------------------------------------------------------------------
    def _deliver_verdict(self, ending: str) -> dict[str, Any] | None:
        self._set_phase("verdict", 0)
        if not any(l["kind"] == "speech" for l in self.lines):
            self.notes.append("No one spoke, so there is no verdict.")
            return None
        # The verdict is always in reach: it may take the calls and tokens held back for it, even past the caps.
        b = self.budget
        b.max_calls = max(b.max_calls, b.calls + VERDICT_RESERVE_CALLS)
        b.max_tokens = max(b.max_tokens, b.tokens + self._transcript_tokens() * 2 + VERDICT_TOKENS * 2)
        with self._cond:
            seq = self._next_seq()
            self.current = {"seq": seq, "speaker": CHAIR, "kind": "verdict", "phase": "verdict", "round": 0,
                            "cut_in": False, "answering_owner": False, "text": ""}
        self._emit("turn", seq=seq, speaker=CHAIR, kind="verdict", phase="verdict", round=0, cut_in=False,
                   answering_owner=False)
        user = fill(prompt_text("council_verdict"), motion=fence_safe(self.motion["brief"]) + self._background(),
                    owner=self._owner_block(), transcript=self._transcript_block(MAX_TRANSCRIPT_CHARS + 4000),
                    ending=ending)
        messages = [{"role": "system", "content": self._system(CHAIR, VERDICT_WORDS)},
                    {"role": "user", "content": user}]
        try:
            data, _meta = self.client.chat_json(messages, role=CHAIR, validator=validate_verdict,
                                                temperature=min(0.3, self.routes[CHAIR]["temperature"]),
                                                purpose="council verdict", retries=1, effort=self.effort)
        except (LLMError, BudgetExceeded) as exc:
            self._drop(seq)
            self.notes.append(f"The Scribe couldn't deliver a verdict: {clean_text(exc, 200)}")
            return None
        verdict = normalize_verdict(data, self.seats)
        self._record({"seq": seq, "speaker": CHAIR, "kind": "verdict", "phase": "verdict", "round": 0,
                      "addressed": "", "cut_in": False, "interrupted": False, "answering_owner": False,
                      "text": verdict["spoken"], "created_at": now_iso()})
        self._emit("verdict", verdict=verdict)
        self._emit("usage", **self._usage())
        return verdict



# ---------------------------------------------------------------------------
# Commands (Cerys Desktop's Think Tank tab and `run.py council --events` on stdin)
# ---------------------------------------------------------------------------
def apply_command(council: Council, cmd: object) -> dict[str, Any]:
    if not isinstance(cmd, dict):
        raise ValueError("a command is a JSON object")
    kind = cmd.get("cmd")
    if kind == "gavel":
        return {"ok": council.gavel()}
    if kind == "address":
        line = council.address(cmd.get("to"), cmd.get("text"))
        return {"ok": True, "seq": line["seq"]}
    if kind == "resume":
        return {"ok": council.resume()}
    if kind == "adjourn":
        return {"ok": council.adjourn()}
    if kind == "stop":
        return {"ok": council.stop()}
    raise ValueError(f"unknown command (use one of: {', '.join(COMMANDS)})")
