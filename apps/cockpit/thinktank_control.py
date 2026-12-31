"""The Think Tank tab's gateway side: the owner's AI Think Tank (``~/cerys/think-tank``), wrapped in place.

The cockpit owns no think-tank logic and keeps no copy of it:

- **Reads and edits** go through the think-tank's own ``store`` and ``config`` modules (standard library only),
  imported from ``CERYS_APP_THINKTANK_ROOT`` (default ``~/cerys/think-tank``). The tab, the think-tank's own dashboard and its
  ``run.py`` see the same runs, ideas, signals, predictions, feedback and settings.
- **A run** is the think-tank's ``run.py --events`` in its own venv, as a child process in its own session. It can't
  take the cockpit down, it holds the think-tank's run lock (one run at a time across the dashboard, the command
  line and this tab), and Stop is SIGTERM: the run ends at its next step with a partial report.
- **Its model** is whatever the think-tank's settings say; by default Cerys's brain (her one model, through her
  model door). The Brain tab lights up while it runs: the door reports the model calls, and this module reports the
  research stage's web lookups (kinds only) through Cerys's ``brain_link``.

Typed commands (the gateway allowlist):

  thinktank_overview                    stats, recent runs, the live run, model routes, defaults
  thinktank_runs                        the run list
  thinktank_run         {id}            one run: stages, notes, counts, ideas, predictions, signals, sources
  thinktank_ideas       {run_id?}       ideas, with critic notes, scores, evidence and feedback
  thinktank_signals                     signals across runs
  thinktank_predictions                 predictions across runs
  thinktank_feedback    {id, rating?, notes?}
  thinktank_start       {industry, ideas?}
  thinktank_ask         {question, kind?, limits?, about_app?, debate?}   any question or situation; on this computer's models only
  thinktank_search      {id, queries}   the owner's yes to a run's searches, word for word (an empty list: none)
  thinktank_stop
  thinktank_settings                    the settings (secrets only as set/unset flags)
  thinktank_settings_set {config}       save them (the think-tank validates them)
  thinktank_key_set     {name, value}   write-only: api_key or tavily_api_key ("" clears it)
  thinktank_test        {provider?}     one tiny model call on the configured route

The Council (the think-tank's ``run.py council --events``, a child process like a run; see its docs/COUNCIL.md):

  thinktank_council                     the Council page: seats and their routes, settings, past councils, the live one
  thinktank_council_get {id}            one council: every line, the verdict, a Markdown transcript
  thinktank_council_start {idea_id? | run_id? | motion?, constraint?, rounds?, pragmatist?}
  thinktank_council_cmd {cmd, to?, text?}   the gavel: gavel | address | resume | adjourn | stop
  thinktank_council_settings_set {council}  rounds, words per turn, caps, the Pragmatist, a model per seat

Events on the normal stream: ``thinktank_event`` (start, stage, progress, log, done, error, busy, exit), and
``thinktank_council`` for a council (created, phase, turn, delta, line, drop, gavel, resumed, ending, verdict, usage,
log, done, error, busy, exit, deleted). The motion and constraint go to the child on stdin, never in its arguments.
What leaves the computer is in the network log (shared/egress.py): a run's web research as ``process:think-tank`` (it
picks its own pages), and each model address outside this computer by its host. Started in a terminal or from its own
dashboard, the think-tank writes no rows: it is not part of Cerys Desktop.

Nothing is searched before the owner has seen the exact words (``search_request`` on the stream) and said yes. The think-tank enforces it
(its privacy.py); this module only carries the question and the answer. A question and its limits go to the child on stdin, like a motion.

Locking the session or quitting stops a run (it still writes its partial report). ``--demo`` and the tests use
:class:`DemoThinkTank`: made-up runs and a run that walks through its stages, no think-tank or model needed.
"""

from __future__ import annotations

import collections
import copy
import importlib
import json
import os
import re
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from shared import egress

STAGES = [
    {"key": "research", "label": "Research"},
    {"key": "forecast", "label": "Forecast"},
    {"key": "invent", "label": "Invent"},
    {"key": "wildcard", "label": "Wildcard"},
    {"key": "critic", "label": "Critic"},
    {"key": "judge", "label": "Judge"},
    {"key": "report", "label": "Report"},
]
ASK_STAGES = [
    {"key": "understand", "label": "Understand"},
    {"key": "search", "label": "Search"},
    {"key": "think", "label": "Think"},
    {"key": "attack", "label": "Attack"},
    {"key": "improve", "label": "Improve"},
    {"key": "judge", "label": "Judge"},
    {"key": "answer", "label": "Answer"},
    {"key": "report", "label": "Save"},
]
ASK_KINDS = ("auto", "ideas", "scenario")
QUESTION_MIN, QUESTION_MAX, LIMITS_MAX = 8, 6000, 1000
MAX_SEARCHES, MAX_QUERY = 16, 160
STAGE_KEYS = frozenset(s["key"] for s in STAGES + ASK_STAGES)
ROLES = ("scout", "forecaster", "inventor", "critic", "judge")
PROVIDERS = ("cerys", "ollama", "api")
SEARCH_PROVIDERS = ("auto", "bing", "duckduckgo", "google_news", "tavily")
SCORE_KEYS = ("buildability", "timing", "newness", "competition", "market_size", "helps_people")
KEY_NAMES = ("api_key", "tavily_api_key")
EVENT_KINDS = frozenset({"created", "start", "stage", "progress", "log", "done", "error", "busy", "search_request", "search_closed"})
LEVELS = frozenset({"info", "warn", "error"})
MAX_LOG = 200
MAX_LINE = 64_000
STOP_GRACE_S = 45.0
TEST_TIMEOUT_S = 150.0
CONTROL = re.compile(r"[\x00-\x1f\x7f]")

# The Council
SEAT_KEYS = ("champion", "advocate", "pragmatist", "scribe")
COUNCIL_EVENTS = frozenset({"created", "phase", "turn", "delta", "line", "drop", "gavel", "resumed", "ending",
                            "verdict", "usage", "log", "done", "error", "busy"})
COUNCIL_COMMANDS = ("gavel", "address", "resume", "adjourn", "stop")
COUNCIL_PHASES = frozenset({"convene", "opening", "rebuttal", "closing", "verdict", "floor"})
COUNCIL_KINDS = frozenset({"speech", "chair", "verdict", "floor"})
VERDICT_WORDS = frozenset({"adopt", "amend", "kill"})
COUNCIL_SETTING_KEYS = frozenset({"rounds", "pragmatist", "words_per_turn", "max_llm_calls", "max_tokens",
                                  "seat_providers", "seat_models", "seat_temperatures"})
MAX_COUNCIL_LINES = 300
MAX_LINE_TEXT = 4000
MOTION_MIN, MOTION_MAX = 8, 4000
OWNER_MAX = 600
COUNCIL_ID = re.compile(r"^[0-9]{8}-[0-9]{6}-c[0-9a-f]{4}$")


def thinktank_root() -> Path:
    return Path(os.environ.get("CERYS_APP_THINKTANK_ROOT") or Path(__file__).resolve().parents[2] / "think-tank").expanduser()


def clean_industry(value: object) -> str:
    text = " ".join(CONTROL.sub(" ", str(value or "")).split())
    if len(text) < 2:
        raise ValueError("enter an industry (at least 2 characters)")
    if len(text) > 100:
        raise ValueError("an industry is at most 100 characters")
    return text


def _text(value: object, cap: int = 600) -> str:
    return CONTROL.sub(" ", str(value or ""))[:cap]


def _summary(summary: object) -> dict:
    """A run's summary for the UI: counts and the top ideas' titles and scores."""
    s = summary if isinstance(summary, dict) else {}
    out = {k: s.get(k) for k in ("signals", "leading_signals", "lagging_signals", "predictions", "ideas",
                                 "survivors", "cut", "budget_stopped") if k in s}
    tops = []
    for item in (s.get("top_ideas") or [])[:10]:
        if isinstance(item, dict):
            score = item.get("score")
            tops.append({"rank": item.get("rank"), "title": _text(item.get("title"), 200),
                         "score": score if isinstance(score, (int, float)) else None})
    out["top_ideas"] = tops
    if s.get("kind") == "ask":
        out.update(kind="ask", answer=_text(s.get("answer"), 400), searches=_int(s.get("searches")))
    return out


def clean_question(value: object) -> str:
    text = re.sub(r"[^\S\n]+", " ", re.sub(r"[\x00-\x09\x0b-\x1f\x7f]", " ", str(value or ""))).strip()
    if len(text) < QUESTION_MIN:
        raise ValueError("ask something (at least a few words)")
    if len(text) > QUESTION_MAX:
        raise ValueError(f"a question is at most {QUESTION_MAX} characters")
    return text


def _search_request(raw: dict) -> dict:
    items = [{"q": _text(s.get("q"), MAX_QUERY), "flags": [_text(f, 60) for f in (s.get("flags") or [])[:6]]}
             for s in (raw.get("searches") or [])[:MAX_SEARCHES] if isinstance(s, dict) and s.get("q")]
    return {"id": _int(raw.get("id")), "why": _text(raw.get("why"), 200), "searches": items}


# -- the Council: what comes back from the child is made small and safe before it reaches the UI ---------------------
def clean_motion(value: object) -> str:
    text = CONTROL.sub(" ", str(value or "")).strip() if value is not None else ""
    text = re.sub(r"[ \t]+", " ", text)
    if len(text) < MOTION_MIN:
        raise ValueError("write the motion (at least a few words)")
    if len(text) > MOTION_MAX:
        raise ValueError(f"a motion is at most {MOTION_MAX} characters")
    return text


def clean_owner(value: object, required: bool = True) -> str:
    text = " ".join(CONTROL.sub(" ", str(value or "")).split())
    if required and len(text) < 2:
        raise ValueError("say something to the council first")
    if len(text) > OWNER_MAX:
        raise ValueError(f"at most {OWNER_MAX} characters")
    return text


def _int(value: object, default: int = 0) -> int:
    try:
        return int(value)                                    # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _seat_infos(raw: object) -> list[dict]:
    out = []
    for s in raw if isinstance(raw, list) else []:
        if isinstance(s, dict) and s.get("key") in SEAT_KEYS:
            temp = s.get("temperature")
            out.append({"key": s["key"], "label": _text(s.get("label"), 40), "form": _text(s.get("form"), 20),
                        "duty": _text(s.get("duty"), 60), "role": _text(s.get("role"), 20),
                        "provider": _text(s.get("provider"), 20), "model": _text(s.get("model"), 120),
                        "temperature": temp if isinstance(temp, (int, float)) else None})
    return out[:4]


def _council_line(raw: dict) -> dict:
    speaker = raw.get("speaker") if raw.get("speaker") in SEAT_KEYS or raw.get("speaker") == "owner" else ""
    addressed = raw.get("addressed")
    return {"seq": _int(raw.get("seq")), "speaker": speaker,
            "kind": raw.get("kind") if raw.get("kind") in COUNCIL_KINDS else "speech",
            "phase": raw.get("phase") if raw.get("phase") in COUNCIL_PHASES else "",
            "round": _int(raw.get("round")),
            "addressed": addressed if addressed in SEAT_KEYS or addressed == "all" else "",
            "cut_in": bool(raw.get("cut_in")), "interrupted": bool(raw.get("interrupted")),
            "answering_owner": bool(raw.get("answering_owner")),
            "text": _text(raw.get("text"), MAX_LINE_TEXT), "created_at": _text(raw.get("created_at"), 40)}


def _point(raw: object) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    return {"seat": raw.get("seat") if raw.get("seat") in SEAT_KEYS else "", "point": _text(raw.get("point"), 400)}


def _verdict(raw: object) -> dict | None:
    if not isinstance(raw, dict) or raw.get("verdict") not in VERDICT_WORDS:
        return None
    return {"verdict": raw["verdict"], "label": _text(raw.get("label"), 40),
            "headline": _text(raw.get("headline"), 240), "reasoning": _text(raw.get("reasoning"), 900),
            "changes": [_text(c, 240) for c in (raw.get("changes") or [])[:6] if c],
            "strongest_for": _point(raw.get("strongest_for")), "strongest_against": _point(raw.get("strongest_against")),
            "pragmatist": _text(raw.get("pragmatist"), 300), "passed_because": _text(raw.get("passed_because"), 300),
            "spoken": _text(raw.get("spoken"), 600)}


def _usage(raw: object) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    return {k: _int(raw.get(k)) for k in ("calls", "tokens", "max_calls", "max_tokens")}


# ---------------------------------------------------------------------------
# The read model: the think-tank's own modules
# ---------------------------------------------------------------------------
class ThinkTankData:
    """The think-tank's data through its own ``config``/``store``/``runlock`` (imported lazily from its folder)."""

    def __init__(self, root: Path | None = None):
        self.root = Path(root) if root else thinktank_root()
        self._mods: dict[str, Any] | None = None
        self._lock = threading.Lock()
        self.error = ""

    # -- the think-tank's modules ----------------------------------------
    def mods(self) -> dict[str, Any]:
        with self._lock:
            if self._mods is None:
                if not (self.root / "thinktank" / "store.py").is_file():
                    raise ValueError(f"the think-tank isn't at {self.root} (set CERYS_APP_THINKTANK_ROOT)")
                if str(self.root) not in sys.path:
                    sys.path.append(str(self.root))
                try:
                    mods = {name: importlib.import_module(f"thinktank.{name}")
                            for name in ("config", "store", "runlock")}
                    mods["store"].init_db()
                except Exception as exc:          # noqa: BLE001 - an older think-tank without runlock, a broken one
                    raise ValueError(f"the think-tank couldn't be loaded ({type(exc).__name__}: {exc})") from exc
                self._mods = mods
            return self._mods

    @property
    def available(self) -> bool:
        try:
            self.mods()
            return True
        except ValueError as exc:
            self.error = str(exc)
            return False

    def python(self) -> Path:
        return self.root / ".venv" / "bin" / "python"

    # -- reads -------------------------------------------------------------
    def stats(self) -> dict:
        return self.mods()["store"].stats()

    def runs(self, limit: int = 50) -> list[dict]:
        out = []
        for run in self.mods()["store"].list_runs(limit):
            run = dict(run)
            run["summary"] = _summary(run.get("summary"))
            out.append(run)
        return out

    def run(self, run_id: str) -> dict | None:
        detail = self.mods()["store"].get_run_detail(run_id)
        if not detail:
            return None
        detail = dict(detail)
        detail.pop("raw_json", None)
        detail["summary"] = _summary(detail.get("summary"))
        detail["log"] = (detail.get("log") or [])[-MAX_LOG:]
        return detail

    def ideas(self, run_id: str | None = None, limit: int = 200) -> list[dict]:
        return self.mods()["store"].list_ideas(limit=limit, run_id=run_id or None)

    def signals(self, limit: int = 300) -> list[dict]:
        return self.mods()["store"].list_signals(limit=limit)

    def predictions(self, limit: int = 200) -> list[dict]:
        return self.mods()["store"].list_predictions(limit=limit)

    def feedback(self, idea_id: int, rating: int | None, notes: str) -> dict:
        store = self.mods()["store"]
        if not store.get_idea(idea_id):
            raise ValueError("that idea isn't there any more")
        created = store.add_feedback(idea_id, rating, notes)
        idea = store.get_idea(idea_id) or {}
        return {"ok": True, "feedback": created, "all_feedback": idea.get("feedback", [])}

    def delete(self, what: str, item_id) -> dict:
        """Delete one run (with everything it made), idea, signal or prediction through the think-tank's own store."""
        store = self.mods()["store"]
        fn = getattr(store, f"delete_{what}", None)
        if fn is None:
            raise ValueError("this think-tank can't delete yet (update ~/cerys/think-tank)")
        out = fn(item_id)
        deleted = out.get("deleted") if isinstance(out, dict) else bool(out)
        if not deleted:
            raise ValueError(f"that {what} isn't there any more")
        return out if isinstance(out, dict) else {"deleted": True}

    def holder(self) -> dict | None:
        """The run going anywhere (the dashboard, run.py, this tab), from the think-tank's run lock."""
        return self.mods()["runlock"].current()

    # -- settings ----------------------------------------------------------
    def settings(self) -> dict:
        cfg = self.mods()["config"]
        return cfg.sanitize_config(cfg.load_config(), cfg.load_secrets())

    def routes(self) -> dict:
        cfg = self.mods()["config"]
        return cfg.all_role_routes(cfg.load_config())

    def save_settings(self, config: dict) -> dict:
        cfg = self.mods()["config"]
        payload = {k: v for k, v in config.items() if k != "secrets_status"}
        saved = cfg.save_config(payload)
        return cfg.sanitize_config(saved, cfg.load_secrets())

    def set_key(self, name: str, value: str) -> dict:
        cfg = self.mods()["config"]
        current = cfg.load_secrets()
        current[name] = value
        saved = cfg.save_secrets(current)
        return cfg.sanitize_config(cfg.load_config(), saved)["secrets_status"]

    # -- the Council (council_meta is standard library only; the engine itself runs as `run.py council`) ----
    def _meta(self):
        self.mods()
        try:
            return importlib.import_module("thinktank.council_meta")
        except Exception as exc:                   # noqa: BLE001 - an older think-tank
            raise ValueError("this think-tank has no council yet (update ~/cerys/think-tank)") from exc

    def council_meta(self) -> dict:
        meta = self._meta()
        config = self.mods()["config"].load_config()
        ccfg = config.get("council") or {}
        seats = meta.seats_info(config, list(meta.SEATS))
        chosen = [s for s in seats if s["key"] != "pragmatist" or ccfg.get("pragmatist")]
        return {"seats": seats, "defaults": ccfg, "warning": meta.seat_warning(chosen),
                "warning_with_pragmatist": meta.seat_warning(seats), "verdicts": dict(meta.VERDICT_LABELS)}

    def councils(self, limit: int = 60) -> list[dict]:
        store = self.mods()["store"]
        return store.list_councils(limit=limit) if hasattr(store, "list_councils") else []

    def council(self, council_id: str) -> dict | None:
        return self.mods()["store"].get_council(council_id)

    def council_transcript(self, detail: dict) -> str:
        return self._meta().transcript_markdown(detail)

    def council_holder(self) -> dict | None:
        """A council going anywhere (Cerys Desktop here, or `run.py council` in a terminal), from the think-tank's lock."""
        runlock = self.mods()["runlock"]
        name = getattr(runlock, "COUNCIL_LOCK", None)
        return runlock.current(name) if name else None

    def mark_stale_councils(self) -> None:
        store = self.mods()["store"]
        if hasattr(store, "mark_stale_councils"):
            store.mark_stale_councils()

    def save_council_settings(self, council: dict) -> dict:
        cfg = self.mods()["config"]
        config = cfg.load_config()
        merged = dict(config.get("council") or {})
        for key, value in council.items():
            merged[key] = {**(merged.get(key) or {}), **value} if isinstance(value, dict) else value
        config["council"] = merged
        return cfg.save_config(config).get("council") or {}


class DemoThinkTank:
    """Made-up runs, ideas, signals and predictions for ``--demo`` and the UI smoke test (nothing is read or saved)."""

    def __init__(self):
        self.available = True
        self.error = ""
        self.root = Path("/demo/think-tank")
        self._lock = threading.Lock()
        self._feedback_id = 0
        self._config = {
            "provider": "cerys",
            "cerys": {"base_url": "http://127.0.0.1:8190/v1", "key_file": "~/.config/cerys/keys/thinktank.key"},
            "ollama": {"base_url": "http://localhost:11434", "default_model": "qwen3:8b"},
            "api": {"base_url": "https://api.openai.com/v1", "default_model": "", "input_cost_per_mtok": 0.0,
                    "output_cost_per_mtok": 0.0},
            "role_providers": {r: "" for r in ROLES},
            "role_models": {r: "" for r in ROLES},
            "search": {"provider": "auto", "max_queries": 8, "results_per_query": 4, "max_pages": 8,
                       "max_signals": 16},
            "run": {"default_industry": "developer tooling",
                    "industries": ["developer tooling", "farming", "healthcare administration"],
                    "ideas_per_report": 5, "predictions": 4, "ideas_per_inventor": 2, "include_wildcard": True,
                    "max_ideas": 8, "max_llm_calls": 30, "max_tokens": 150000, "temperature": 0.2,
                    "scoring_weights": {"buildability": 0.2, "timing": 0.2, "newness": 0.2, "competition": 0.1,
                                        "market_size": 0.15, "helps_people": 0.15}},
            "council": {"rounds": 2, "pragmatist": False, "words_per_turn": 80, "max_llm_calls": 20,
                        "max_tokens": 80000, "seat_providers": {s: "" for s in SEAT_KEYS},
                        "seat_models": {s: "" for s in SEAT_KEYS},
                        "seat_temperatures": {"champion": 0.9, "advocate": 0.6, "pragmatist": 0.4, "scribe": 0.2}},
        }
        self._secrets = {"api_key": False, "tavily_api_key": False}
        self._councils: list[dict] = []
        self._runs: list[dict] = []
        self._ideas: list[dict] = []
        self._signals: list[dict] = []
        self._predictions: list[dict] = []
        self.add_run("20261216-101500-d3m0", "farming", "2026-12-16T10:15:00+00:00")

    def python(self) -> Path:
        return Path("/nonexistent")

    def add_run(self, run_id: str, industry: str, started: str, status: str = "completed", told: dict | None = None) -> None:
        with self._lock:
            n = len(self._runs)
            sig_base = len(self._signals)
            signals = [
                {"id": sig_base + i + 1, "run_id": run_id, "signal_key": f"S{i + 1}", "kind": kind,
                 "category": cat, "title": title, "summary": summary, "quote": "", "date": "2026-12-01",
                 "source_url": f"https://example.org/{industry.replace(' ', '-')}/{i + 1}",
                 "source_title": f"Example source {i + 1}", "run_industry": industry, "run_started_at": started,
                 "source_ids": [f"G{i + 1}"]}
                for i, (kind, cat, title, summary) in enumerate([
                    ("leading", "labour", "Seasonal crews shrinking",
                     "Fewer seasonal workers are signing up two years running."),
                    ("leading", "regulation", "New water-use reporting",
                     "Regional rules ask small farms to report water use monthly."),
                    ("lagging", "prices", "Input costs stay high", "Fertiliser prices haven't come back down."),
                ])]
            self._signals = signals + self._signals
            preds = [{"id": len(self._predictions) + 1, "run_id": run_id, "pred_key": "P1",
                      "what_breaks": "Small farms miss the first water-use reports",
                      "who_it_hits": "Family farms under 50 ha", "horizon": "6–12 months",
                      "check_back_date": "2027-06-16", "confidence": 0.62, "reasoning": "Two signals agree.",
                      "outcome": "pending", "evidence": [{"id": "S2", "signal_id": "S2",
                                                          "title": "New water-use reporting", "url": ""}],
                      "evidence_sids": ["S2"], "run_industry": industry, "run_started_at": started}]
            self._predictions = preds + self._predictions
            base = len(self._ideas)
            ideas = []
            for i, (title, status_, total) in enumerate([
                    ("Water-report autopilot", "top", 7.9), ("Crew-sharing board", "top", 7.1),
                    ("Input-price alerts", "survivor", 5.6), ("Drone everything", "cut", None)]):
                scores = {k: round(5 + ((i * 3 + j) % 5) * 0.8, 1) for j, k in enumerate(SCORE_KEYS)}
                ideas.append({
                    "id": base + i + 1, "run_id": run_id, "idea_key": f"I{i + 1}",
                    "rank": i + 1 if status_ != "cut" else None, "title": title,
                    "problem": "The new monthly water-use report takes a small farm hours.",
                    "who_has_it": "Family farms under 50 ha", "solution": "Fill the report from meter photos.",
                    "software_angle": "A phone app and a small OCR model.", "why_now": "The rule starts in spring.",
                    "persona": ["engineer", "investor", "contrarian", "wildcard"][i],
                    "evidence": [{"id": "S2", "signal_id": "S2", "title": "New water-use reporting", "url": ""}],
                    "evidence_sids": ["S2"],
                    "critic": {"verdict": "drop" if status_ == "cut" else "keep",
                               "competition_level": "low" if i else "medium",
                               "competitors": [{"candidate_id": "C1", "name": "AgriForms", "note": "desktop only",
                                                "url": "https://example.com/agriforms"}],
                               "failure_reasons": ["Needs meter access"] if i else [],
                               "notes": "Real need; the rule is new."},
                    "verdict": "drop" if status_ == "cut" else "keep", "competition_level": "low",
                    "scores": scores if status_ != "cut" else {}, "total_score": total,
                    "rationale": "Clear buyer and timing." if status_ != "cut" else "",
                    "status": status_, "created_at": started, "feedback": [], "council": None, "run_industry": industry,
                    "run_started_at": started})
            self._ideas = ideas + self._ideas
            run = {"id": run_id, "industry": industry, "status": status, "stage": "done", "progress": 100,
                   "started_at": started, "finished_at": started, "provider": "cerys",
                   "models": {r: {"provider": "cerys", "model": "cerys"} for r in ROLES},
                   "report_html": f"2026-12-16-{industry.replace(' ', '-')}-{run_id[-4:]}.html",
                   "report_md": f"2026-12-16-{industry.replace(' ', '-')}-{run_id[-4:]}.md",
                   "tokens": 41_200 + n, "prompt_tokens": 36_000, "completion_tokens": 5_200 + n, "calls": 19,
                   "cost_estimate": 0.0, "error": None,
                   "notes": [] if status == "completed" else ["Stopped by you before the end."],
                   "summary": {"signals": 3, "leading_signals": 2, "lagging_signals": 1, "predictions": 1,
                               "ideas": 4, "survivors": 3, "cut": 1, "budget_stopped": False,
                               "top_ideas": [{"rank": 1, "title": "Water-report autopilot", "score": 7.9},
                                             {"rank": 2, "title": "Crew-sharing board", "score": 7.1}]},
                   "log": []}
            if told:
                run.update(kind="ask", ask={
                    "question": told["question"], "limits": told.get("limits") or "", "kind": "scenario", "about_app": bool(told.get("about_app")), "read": [],
                    "searches": told.get("searches") or [], "facts": [],
                    "frame": {"title": "The question", "goal": "Come out of it better than before.", "winning": "It is settled on your terms.", "limits": [],
                              "obvious": ["Write a letter", "Wait and see"], "unknowns": ["What the contract says"], "criteria": [{"key": "works", "name": "Works"}]},
                    "answer": {"answer": "Start with the small one: it costs nothing and tells you who moves first.", "pick": "Water-report autopilot",
                               "next": ["Ask for it in writing", "Give a date"], "plan_b": "Take the second one.", "avoid": ["Threatening"],
                               "find_out": ["What does the contract say?"], "sure": "medium", "sure_why": "one fact is missing"}})
                for idea in ideas:
                    idea.update(run_kind="ask", details={"ask": True, "angle": "a night-shift lock keeper", "steps": ["Ask", "Wait three days"], "risk": "They say no.",
                                                         "stop_if": "Nobody answers in a week.", "check": ["The date"]},
                                scores={"works": 7.5, "originality": 8.0} if idea["scores"] else {})
            self._runs.insert(0, run)

    def stats(self) -> dict:
        with self._lock:
            last = self._runs[0] if self._runs else None
            return {"runs": len(self._runs), "signals": len(self._signals), "predictions": len(self._predictions),
                    "ideas": len(self._ideas), "top_ideas": sum(1 for i in self._ideas if i["status"] == "top"),
                    "feedback": sum(len(i["feedback"]) for i in self._ideas), "councils": len(self._councils),
                    "last_run": {k: last[k] for k in ("id", "industry", "status", "started_at")} if last else None}

    def runs(self, limit: int = 50) -> list[dict]:
        with self._lock:
            return [{k: v for k, v in r.items() if k != "log"} for r in self._runs[:limit]]

    def run(self, run_id: str) -> dict | None:
        with self._lock:
            run = next((r for r in self._runs if r["id"] == run_id), None)
            if run is None:
                return None
            out = copy.deepcopy(run)
            out["ideas"] = [copy.deepcopy(i) for i in self._ideas if i["run_id"] == run_id]
            out["signals"] = [copy.deepcopy(s) for s in self._signals if s["run_id"] == run_id]
            out["predictions"] = [copy.deepcopy(p) for p in self._predictions if p["run_id"] == run_id]
            out["sources"] = [{"source_key": f"G{i}", "title": f"Example source {i}", "domain": "example.org",
                               "url": f"https://example.org/{i}", "fetched": 1, "text_chars": 4200}
                              for i in range(1, 4)]
            return out

    def ideas(self, run_id: str | None = None, limit: int = 200) -> list[dict]:
        with self._lock:
            return copy.deepcopy([i for i in self._ideas if not run_id or i["run_id"] == run_id][:limit])

    def signals(self, limit: int = 300) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._signals[:limit])

    def predictions(self, limit: int = 200) -> list[dict]:
        with self._lock:
            return copy.deepcopy(self._predictions[:limit])

    def feedback(self, idea_id: int, rating: int | None, notes: str) -> dict:
        with self._lock:
            idea = next((i for i in self._ideas if i["id"] == idea_id), None)
            if idea is None:
                raise ValueError("that idea isn't there any more")
            self._feedback_id += 1
            item = {"id": self._feedback_id, "idea_id": idea_id, "rating": rating, "notes": notes,
                    "created_at": "2026-12-16T12:00:00+00:00"}
            idea["feedback"].insert(0, item)
            return {"ok": True, "feedback": item, "all_feedback": list(idea["feedback"])}

    def delete(self, what: str, item_id) -> dict:
        with self._lock:
            if what == "council":
                if not any(c["id"] == item_id for c in self._councils):
                    raise ValueError("that council isn't there any more")
                self._councils = [c for c in self._councils if c["id"] != item_id]
                return {"deleted": True}
            if what == "run":
                if not any(r["id"] == item_id for r in self._runs):
                    raise ValueError("that run isn't there any more")
                self._runs = [r for r in self._runs if r["id"] != item_id]
                for name in ("_ideas", "_signals", "_predictions"):
                    setattr(self, name, [x for x in getattr(self, name) if x.get("run_id") != item_id])
                return {"deleted": True, "run_id": item_id}
            name = {"idea": "_ideas", "signal": "_signals", "prediction": "_predictions"}[what]
            rows = getattr(self, name)
            if not any(x["id"] == item_id for x in rows):
                raise ValueError(f"that {what} isn't there any more")
            setattr(self, name, [x for x in rows if x["id"] != item_id])
            return {"deleted": True}

    def holder(self) -> dict | None:
        return None

    def settings(self) -> dict:
        with self._lock:
            out = copy.deepcopy(self._config)
            out["secrets_status"] = {"api_key_set": self._secrets["api_key"],
                                     "api_key_in_file": self._secrets["api_key"],
                                     "tavily_api_key_set": self._secrets["tavily_api_key"],
                                     "tavily_api_key_in_file": self._secrets["tavily_api_key"]}
            return out

    def routes(self) -> dict:
        cfg = self._config
        out = {}
        for role in ROLES:
            provider = cfg["role_providers"].get(role) or cfg["provider"]
            model = "cerys" if provider == "cerys" else (cfg["role_models"].get(role)
                                                         or cfg[provider].get("default_model", ""))
            out[role] = {"provider": provider, "model": model}
        return out

    def save_settings(self, config: dict) -> dict:
        with self._lock:
            if config.get("provider") in PROVIDERS:
                self._config["provider"] = config["provider"]
            for section in ("cerys", "ollama", "api", "search", "run", "role_providers", "role_models"):
                if isinstance(config.get(section), dict):
                    self._config[section].update(config[section])
        return self.settings()

    def set_key(self, name: str, value: str) -> dict:
        with self._lock:
            self._secrets[name] = bool(value)
        return self.settings()["secrets_status"]

    # -- the Council (made up: DemoCouncil argues from a script) ---------------------------------------------
    def _demo_seat_route(self, key: str) -> dict:
        ccfg = self._config["council"]
        role = DEMO_SEATS[key]["role"]
        provider = (ccfg["seat_providers"].get(key) or self._config["role_providers"].get(role)
                    or self._config["provider"]).strip()
        if provider not in PROVIDERS:
            provider = self._config["provider"]
        if provider == "cerys":
            model = "cerys"
        else:
            model = (ccfg["seat_models"].get(key) or self._config["role_models"].get(role)
                     or self._config.get(provider, {}).get("default_model", ""))
        temp = ccfg["seat_temperatures"].get(key)
        return {"provider": provider, "model": model,
                "temperature": temp if isinstance(temp, (int, float)) else None}

    @staticmethod
    def _demo_warning(routes: list[dict]) -> str:
        if len({(r["provider"], r["model"]) for r in routes}) > 1:
            return ""
        return ("Every seat runs on the same model, so only their briefs and temperatures keep them apart. For a "
                "sharper argument, give the Devil's Advocate (or the Scribe) a different model in the council "
                "settings.")

    def council_meta(self) -> dict:
        with self._lock:
            ccfg = copy.deepcopy(self._config["council"])
            seats = [{"key": k, **m, **self._demo_seat_route(k)} for k, m in DEMO_SEATS.items()]
            chosen = [s for s in seats if s["key"] != "pragmatist" or ccfg.get("pragmatist")]
            return {"seats": seats, "defaults": ccfg, "warning": self._demo_warning(chosen),
                    "warning_with_pragmatist": self._demo_warning(seats), "verdicts": dict(DEMO_VERDICTS)}

    def councils(self, limit: int = 60) -> list[dict]:
        with self._lock:
            return [{k: copy.deepcopy(v) for k, v in c.items() if k not in ("lines", "brief")}
                    for c in self._councils[:limit]]

    def council(self, council_id: str) -> dict | None:
        with self._lock:
            found = next((c for c in self._councils if c["id"] == council_id), None)
            return copy.deepcopy(found) if found else None

    def council_transcript(self, detail: dict) -> str:
        names = {k: m["label"] for k, m in DEMO_SEATS.items()} | {"owner": "You"}
        out = [f"# Council: {detail.get('motion')}", ""]
        out += [f"**{names.get(l['speaker'], l['speaker'])}**: {l['text']}" for l in detail.get("lines") or []]
        verdict = detail.get("verdict_detail") or {}
        if verdict:
            out += ["", f"## Verdict: {DEMO_VERDICTS.get(verdict.get('verdict'), '')}", verdict.get("headline", "")]
        return "\n".join(out) + "\n"

    def council_holder(self) -> dict | None:
        return None

    def mark_stale_councils(self) -> None:
        return None

    def save_council_settings(self, council: dict) -> dict:
        with self._lock:
            cur = self._config["council"]
            for key, value in council.items():
                if key in ("seat_providers", "seat_models", "seat_temperatures") and isinstance(value, dict):
                    for seat, item in value.items():
                        if seat not in SEAT_KEYS:
                            continue
                        if key == "seat_providers":
                            cur[key][seat] = item if item in PROVIDERS else ""
                        elif key == "seat_models":
                            cur[key][seat] = str(item or "").strip()[:200]
                        else:
                            try:
                                cur[key][seat] = round(max(0.0, min(1.5, float(item))), 2)
                            except (TypeError, ValueError):
                                pass
                elif key == "rounds":
                    cur[key] = max(1, min(4, _int(value, cur[key])))
                elif key == "words_per_turn":
                    cur[key] = max(30, min(200, _int(value, cur[key])))
                elif key == "max_llm_calls":
                    cur[key] = max(6, min(80, _int(value, cur[key])))
                elif key == "max_tokens":
                    cur[key] = max(5000, min(500000, _int(value, cur[key])))
                elif key == "pragmatist":
                    cur[key] = bool(value)
            return copy.deepcopy(cur)

    def idea_title(self, idea_id: int) -> str | None:
        with self._lock:
            idea = next((i for i in self._ideas if i["id"] == idea_id), None)
            return idea["title"] if idea else None

    def add_council(self, record: dict) -> None:
        with self._lock:
            self._councils.insert(0, record)
            if record.get("idea_id") and record.get("verdict"):
                for idea in self._ideas:
                    if idea["id"] == record["idea_id"]:
                        v = record.get("verdict_detail") or {}
                        idea["council"] = {"id": record["id"], "status": record["status"], "verdict": record["verdict"],
                                           "headline": v.get("headline", ""),
                                           "passed_because": v.get("passed_because", ""),
                                           "finished_at": record.get("finished_at")}


DEMO_SEATS = {
    "champion": {"label": "Champion", "form": "core", "role": "inventor", "duty": "makes the best case"},
    "advocate": {"label": "Devil's Advocate", "form": "portal", "role": "critic", "duty": "attacks it"},
    "pragmatist": {"label": "Pragmatist", "form": "lattice", "role": "forecaster", "duty": "costs it out"},
    "scribe": {"label": "Scribe", "form": "rings", "role": "judge", "duty": "chairs and delivers the verdict"},
}
DEMO_VERDICTS = {"adopt": "Adopt", "amend": "Adopt with changes", "kill": "Kill"}


class DemoCouncil:
    """A made-up council for ``--demo`` and the UI smoke test: it argues from a script, streams its words one at a time
    and honours the gavel like the real one (``run.py council --events``), through the same event handler."""

    LINES = {
        "champion": [
            "Advocate, the deadline is real and nobody serves the phone at the pump. A form a farmer can fill from a photo "
            "saves hours every month, and that is a buyer with a date in the diary.",
            "Scribe, the farms pay because a late report costs more than a year of the app, and the desktop tools don't "
            "reach the yard.",
            "I concede the co-ops matter more than I said. But the core holds: a hard deadline, a painful form, and "
            "nothing on the phone that does it.",
        ],
        "advocate": [
            "Champion, a deadline isn't demand. The co-ops already file paperwork for their members, and a free "
            "template does half of this.",
            "Champion, photo reading fails on muddy meters, so people will type the number in. Then your moat is a "
            "form, and forms are free.",
            "I've lost the point on timing. I haven't lost it on the moat: sell it through the co-ops or it dies.",
        ],
        "pragmatist": [
            "Costed out: two people, eight weeks. At ten a month you need four hundred farms to cover the running costs.",
            "Both of you are arguing past the numbers. Two co-ops first is the cheapest proof of demand.",
        ],
        "scribe": [
            "The real disagreement is whether a deadline makes paying demand. Champion, who exactly pays?",
            "Timing is agreed and the moat is contested. Advocate, if the photo reading works, does your objection "
            "survive?",
        ],
    }
    VERDICT = {"verdict": "amend", "label": "Adopt with changes",
               "headline": "Build it, but sell it through the co-ops, not to farms one by one.",
               "reasoning": "The need survived every rebuttal; so did the Advocate's point that a form alone is free.",
               "changes": ["Launch with two co-ops as the buyer", "Prove the photo reading on real meters first"],
               "strongest_for": {"seat": "champion", "point": "A hard deadline and nothing on the phone that does it."},
               "strongest_against": {"seat": "advocate", "point": "A form alone is free; the channel is the business."},
               "pragmatist": "", "passed_because": "",
               "spoken": "The council adopts it with changes: sell through the co-ops and prove the photo reading first."}

    def __init__(self, handle: Callable[[dict], None], data: "DemoThinkTank", *, title: str, brief: str,
                 idea_id: int | None, rounds: int, pragmatist: bool, constraint: str, word_s: float = 0.035):
        self.handle = handle
        self.data = data
        self.title, self.brief, self.idea_id = title, brief, idea_id
        self.rounds = rounds
        self.seats = ["champion", "advocate"] + (["pragmatist"] if pragmatist else []) + ["scribe"]
        self.debaters = [s for s in self.seats if s != "scribe"]
        self.constraint = constraint
        self.word_s = word_s
        self.id = time.strftime("%Y%m%d-%H%M%S") + "-c" + os.urandom(2).hex()
        self.cond = threading.Condition()
        self.paused = False
        self.ending = ""
        self.owner: collections.deque = collections.deque()
        self.seq = 0
        self.lines: list[dict] = []
        self.counts: dict[str, int] = {}
        self.calls = 0

    # the owner's commands (any thread)
    def command(self, cmd: dict) -> None:
        kind = cmd.get("cmd")
        with self.cond:
            if kind == "gavel" and not self.paused and not self.ending:
                self.paused = True
                self.cond.notify_all()
                self.handle({"event": "gavel", "seq": None})
            elif kind == "address" and not self.ending:
                was = self.paused
                self.paused = True
                self.seq += 1
                line = {"seq": self.seq, "speaker": "owner", "kind": "floor", "phase": "floor", "round": 0,
                        "addressed": cmd.get("to"), "text": cmd.get("text"), "cut_in": False, "interrupted": False}
                if cmd.get("to") in self.seats:
                    self.owner.append(cmd)
                self.cond.notify_all()
                if not was:
                    self.handle({"event": "gavel", "seq": None})
                self._record(line)
            elif kind == "resume" and self.paused:
                self.paused = False
                self.cond.notify_all()
                self.handle({"event": "resumed"})
            elif kind in ("adjourn", "stop") and not self.ending:
                self.ending = kind
                self.paused = False
                self.cond.notify_all()
                self.handle({"event": "ending", "how": kind})

    def _record(self, line: dict) -> None:
        line.setdefault("created_at", datetime.now(timezone.utc).isoformat(timespec="seconds"))
        self.lines.append(line)
        self.handle({"event": "line", **line})

    def _wait(self) -> None:
        with self.cond:
            while self.paused and not self.ending:
                self.cond.wait(0.2)
            if self.ending:
                raise _DemoEnd(self.ending)

    def _say(self, seat: str, phase: str, rnd: int, *, kind: str = "speech", text: str | None = None,
             cut_in: bool = False, answering: bool = False) -> bool:
        """One line, word by word. False when the gavel cut it."""
        with self.cond:
            self.seq += 1
            seq = self.seq
        self.calls += 1
        self.handle({"event": "turn", "seq": seq, "speaker": seat, "kind": kind, "phase": phase, "round": rnd,
                     "cut_in": cut_in, "answering_owner": answering})
        if text is None:
            options = self.LINES[seat]
            n = self.counts.get(seat, 0)
            self.counts[seat] = n + 1
            text = options[n % len(options)]
        said: list[str] = []
        for word in text.split(" "):
            with self.cond:
                if self.paused or self.ending:
                    break
            said.append(word)
            self.handle({"event": "delta", "seq": seq, "text": word + " "})
            time.sleep(self.word_s)
        cut = len(said) < len(text.split(" "))
        if said or not cut:
            first = " ".join(said[:12])
            addressed = next((s for s in self.seats if s != seat and DEMO_SEATS[s]["label"].split()[-1] in first), "")
            self._record({"seq": seq, "speaker": seat, "kind": kind, "phase": phase, "round": rnd,
                          "addressed": addressed, "cut_in": cut_in, "interrupted": cut, "answering_owner": answering,
                          "text": " ".join(said)})
        else:
            self.handle({"event": "drop", "seq": seq})
        self.handle({"event": "usage", "calls": self.calls, "tokens": self.calls * 1400, "max_calls": 20,
                     "max_tokens": 80000})
        return not cut

    def _turn(self, seat: str, phase: str, rnd: int, cut_in: bool = False) -> None:
        resumed = False
        while True:
            self._wait()
            while self.owner:
                cmd = self.owner.popleft()
                self._say(cmd["to"], phase, rnd, answering=True, kind="chair" if cmd["to"] == "scribe" else "speech",
                          text=f"You asked: fair. If that holds, the money has to come from the co-ops, and I'll argue "
                               f"from there.")
                self._wait()
            if self._say(seat, phase, rnd, cut_in=cut_in and not resumed,
                         text="As I was saying: the point stands, and the owner's words only sharpen it." if resumed
                         else None):
                return
            resumed = True

    def run(self) -> dict:
        seats = [{"key": k, **DEMO_SEATS[k], "provider": "cerys", "model": "cerys", "temperature": None}
                 for k in self.seats]
        started = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.handle({"event": "created", "council_id": self.id, "motion": self.title, "idea_id": self.idea_id,
                     "seats": seats, "rounds": self.rounds, "warning": "", "started_at": started,
                     "usage": {"calls": 0, "tokens": 0, "max_calls": 20, "max_tokens": 80000}})
        if self.constraint:
            self.seq += 1
            self._record({"seq": self.seq, "speaker": "owner", "kind": "floor", "phase": "convene", "round": 0,
                          "addressed": "all", "text": self.constraint, "cut_in": False, "interrupted": False})
        status, verdict, notes = "completed", None, []
        try:
            self.handle({"event": "phase", "phase": "opening", "round": 0, "rounds": self.rounds,
                         "label": "Opening statements"})
            for seat in self.debaters:
                self._turn(seat, "opening", 0)
            for r in range(1, self.rounds + 1):
                self.handle({"event": "phase", "phase": "rebuttal", "round": r, "rounds": self.rounds,
                             "label": f"Rebuttal · round {r} of {self.rounds}"})
                self._wait()
                self._say("scribe", "rebuttal", r, kind="chair")
                self._turn("champion", "rebuttal", r)
                self._turn("advocate", "rebuttal", r)
                self._turn("champion", "rebuttal", r, cut_in=True)
                if "pragmatist" in self.debaters:
                    self._turn("pragmatist", "rebuttal", r)
            self.handle({"event": "phase", "phase": "closing", "round": 0, "rounds": self.rounds,
                         "label": "Closing statements"})
            for seat in reversed(self.debaters):
                self._turn(seat, "closing", 0)
        except _DemoEnd as end:
            if str(end) == "stop":
                status, notes = "stopped", ["Stopped by you: no verdict."]
            else:
                status, notes = "adjourned", ["Adjourned by you: the verdict is on what was said so far."]
        if status != "stopped":
            self.handle({"event": "phase", "phase": "verdict", "round": 0, "rounds": self.rounds, "label": "The verdict"})
            verdict = dict(self.VERDICT)
            if "pragmatist" in self.debaters:
                verdict["pragmatist"] = "Two people, eight weeks; four hundred farms to break even."
            with self.cond:
                self.seq += 1
                seq = self.seq
            self.handle({"event": "turn", "seq": seq, "speaker": "scribe", "kind": "verdict", "phase": "verdict",
                         "round": 0, "cut_in": False, "answering_owner": False})
            time.sleep(self.word_s * 10)
            self._record({"seq": seq, "speaker": "scribe", "kind": "verdict", "phase": "verdict", "round": 0,
                          "addressed": "", "text": verdict["spoken"], "cut_in": False, "interrupted": False})
            self.handle({"event": "verdict", "verdict": verdict})
        finished = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.data.add_council({
            "id": self.id, "motion": self.title, "brief": self.brief, "source_kind": "idea" if self.idea_id else "text",
            "idea_id": self.idea_id, "run_id": None, "status": status, "rounds": self.rounds, "seats": seats,
            "constraints": [], "verdict": (verdict or {}).get("verdict"), "verdict_detail": verdict,
            "started_at": started, "finished_at": finished, "tokens": self.calls * 1400, "calls": self.calls,
            "error": None, "notes": notes, "idea_title": self.title if self.idea_id else None, "run_industry": None,
            "lines": [_council_line(l) for l in sorted(self.lines, key=lambda l: l["seq"])]})
        self.handle({"event": "done", "council_id": self.id, "status": status, "verdict": verdict, "notes": notes,
                     "error": "", "usage": {"calls": self.calls, "tokens": self.calls * 1400, "max_calls": 20,
                                            "max_tokens": 80000}, "finished_at": finished})
        return {"status": status}


class _DemoEnd(Exception):
    pass


# ---------------------------------------------------------------------------
# The controller: commands, the live run, the Brain
# ---------------------------------------------------------------------------
class ThinkTankController:
    def __init__(self, hub: Any, data: Any = None, *, demo: bool = False,
                 report: Callable[[list[dict]], None] | None = None):
        self.hub = hub
        self.demo = demo
        self._data = data
        self._report = report
        self._lock = threading.RLock()
        self._proc: subprocess.Popen | None = None
        self._demo_stop: threading.Event | None = None
        self._live: dict[str, Any] = self._idle()
        self._web = False
        self._searched = False                     # this run got as far as the web
        self._thought = False                      # ... and as far as a model
        self._llm_logged = False                   # external model row already written at run start
        self._run_io = threading.Lock()
        self._ask_first = True                     # the owner sees each search before it goes out
        self._demo_said: list[str] | None = None
        self._run_hosts: list[str] = []            # model addresses outside this computer
        self._council_hosts: list[str] = []
        self._council_proc: subprocess.Popen | None = None
        self._council_demo: DemoCouncil | None = None
        self._council_io = threading.Lock()
        self._council: dict[str, Any] = self._council_idle()

    @staticmethod
    def _council_idle() -> dict:
        return {"running": False, "council_id": None, "motion": "", "idea_id": None, "status": "", "seats": [],
                "rounds": 0, "phase": "", "round": 0, "phase_label": "", "paused": False, "ending": "", "lines": [],
                "current": None, "usage": {}, "verdict": None, "notes": [], "error": "", "warning": "",
                "started_at": None, "log": []}

    @staticmethod
    def _idle() -> dict:
        return {"running": False, "stopping": False, "run_id": None, "industry": "", "stage": "", "progress": 0,
                "status": "", "started_at": None, "log": [], "error": "", "stages": STAGES, "summary": None, "kind": "industry", "search_request": None,
                "debate": False}

    @property
    def data(self):
        if self._data is None:
            self._data = DemoThinkTank() if self.demo else ThinkTankData()
        return self._data

    def _available(self) -> tuple[bool, str]:
        data = self.data
        ok = bool(data.available)
        return ok, "" if ok else (data.error or "the think-tank is unavailable")

    def _require(self) -> None:
        ok, error = self._available()
        if not ok:
            raise ValueError(error)

    # -- events ------------------------------------------------------------
    def _emit(self, event: dict) -> None:
        self.hub.publish({"type": "thinktank_event", **event})

    def _brain(self, events: list[dict]) -> None:
        """Kinds only, to Cerys's Brain (best effort, off this thread)."""
        if self._report is not None:
            self._report(events)
            return
        if self.demo:
            return

        def send():
            try:
                import brain_link                  # Cerys's desk, on sys.path in the real cockpit
                brain_link.BrainClient(client="desk").report(events)
            except Exception:                      # noqa: BLE001 - no brain, no light; the run goes on
                pass

        threading.Thread(target=send, name="thinktank-brain", daemon=True).start()

    def _web_light(self, on: bool) -> None:
        if on == self._web:
            return
        self._web = on
        self._brain([{"kind": "tool", "phase": "start" if on else "done", "name": "web_search", "ok": True}])

    def _handle(self, raw: dict) -> None:
        """One event from the run, made safe and small, into the live state and onto the stream."""
        kind = raw.get("event")
        if kind not in EVENT_KINDS:
            return
        ev: dict[str, Any] = {"kind": kind}
        log_web_now = False
        with self._lock:
            live = self._live
            if kind in ("created", "start"):
                live["run_id"] = _text(raw.get("run_id"), 64) or live["run_id"]
                live["industry"] = _text(raw.get("industry"), 100) or live["industry"]
                if raw.get("started_at"):
                    live["started_at"] = _text(raw.get("started_at"), 40)
                ev.update(run_id=live["run_id"], industry=live["industry"])
            elif kind == "stage":
                stage = raw.get("stage") if raw.get("stage") in STAGE_KEYS else live["stage"]
                live["stage"] = stage
                ev.update(stage=stage)
                self._thought = True
                if stage == "research" and not self._ask_first:       # the owner switched the question off: it searches at once
                    self._searched = True
                    log_web_now = True
                self._web_light(stage == "research" and not self._ask_first)
            elif kind == "search_request":
                live["search_request"] = _search_request(raw)
                ev.update(request=live["search_request"])
            elif kind == "search_closed":
                live["search_request"] = None
            elif kind == "progress":
                try:
                    live["progress"] = max(live["progress"], max(0, min(100, int(raw.get("progress") or 0))))
                except (TypeError, ValueError):
                    return
                ev.update(progress=live["progress"], stage=live["stage"])
            elif kind == "log":
                entry = {"time": _text(raw.get("time"), 40), "stage": _text(raw.get("stage"), 20),
                         "level": raw.get("level") if raw.get("level") in LEVELS else "info",
                         "message": _text(raw.get("message"), 600)}
                live["log"].append(entry)
                del live["log"][:-MAX_LOG]
                ev.update(entry=entry)
            elif kind == "done":
                live["search_request"] = None
                live["status"] = _text(raw.get("status"), 20)
                live["progress"] = 100
                live["summary"] = _summary(raw.get("summary"))
                ev.update(status=live["status"], run_id=live["run_id"], summary=live["summary"],
                          notes=[_text(n, 300) for n in (raw.get("notes") or [])[:10]])
                self._web_light(False)
            elif kind in ("error", "busy"):
                live["error"] = _text(raw.get("message"), 400)
                live["status"] = "failed" if kind == "error" else "busy"
                ev.update(message=live["error"])
        self._emit(ev)
        if log_web_now:
            self._searched = False
            self._log_egress("thinktank.web", ["process:think-tank"], "unknown")

    # -- the network log ----------------------------------------------------
    def _model_hosts(self, routes: list[Any]) -> list[str]:
        """The ``host:port`` of every model address outside this computer that ``routes`` use."""
        config, hosts = self.data.settings(), []
        for provider in sorted({str(row.get("provider") or "") for row in routes if isinstance(row, dict)}):
            url = (config.get(provider) or {}).get("base_url") if provider in PROVIDERS else ""
            if provider == "api" and not url:
                url = "https://api.openai.com/v1"                # the think-tank's own default
            if not url:
                continue
            try:
                host = egress.destination_from_url(url)
            except (egress.EgressError, ValueError):
                host = "process:think-tank"                      # an address the log can't name still went somewhere
            if not egress.is_loopback(host) and host not in hosts:
                hosts.append(host)
        return hosts

    def _log_egress(self, purpose: str, hosts: list[str], outcome: str) -> None:
        if not self.demo:
            for host in hosts:
                egress.try_record(destination=host, purpose=purpose, data_class="private", outcome=outcome,
                                  actor="think-tank")

    def _hosts(self, routes: Callable[[], Any]) -> list[str]:
        """Read before the work starts (the settings can change meanwhile); a think-tank that can't say is not a reason
        to stop it."""
        if self.demo:
            return []
        try:
            found = routes()
            return self._model_hosts(list(found.values() if isinstance(found, dict) else found))
        except Exception:                          # noqa: BLE001 - an older think-tank
            return []

    # -- reads -------------------------------------------------------------
    def live(self) -> dict:
        with self._lock:
            out = copy.deepcopy(self._live)
        return out

    def overview(self) -> dict:
        ok, error = self._available()
        if not ok:
            return {"available": False, "error": error, "live": self.live(), "stages": STAGES}
        data = self.data
        holder = data.holder()
        settings = data.settings()
        return {"available": True, "demo": self.demo, "root": str(data.root), "stats": data.stats(),
                "runs": data.runs(12), "live": self.live(), "elsewhere": self._elsewhere(holder),
                "council": self._council_brief(),
                "routes": data.routes(), "provider": settings.get("provider"),
                "industries": settings.get("run", {}).get("industries", []),
                "default_industry": settings.get("run", {}).get("default_industry", ""),
                "stages": STAGES}

    def _elsewhere(self, holder: dict | None) -> dict | None:
        """A run going outside this tab (the think-tank's dashboard or run.py)."""
        if not holder:
            return None
        with self._lock:
            if self._live["running"] and holder.get("run_id") in (None, self._live["run_id"]):
                return None
        return {"run_id": _text(holder.get("run_id"), 64), "industry": _text(holder.get("industry"), 100),
                "where": _text(holder.get("where"), 40)}

    def runs(self) -> dict:
        self._require()
        return {"runs": self.data.runs(100)}

    def run(self, run_id: object) -> dict:
        self._require()
        rid = _text(run_id, 64)
        if not rid:
            raise ValueError("run id required")
        detail = self.data.run(rid)
        if detail is None:
            raise ValueError("that run isn't there")
        with self._lock:
            if self._live["running"] and self._live["run_id"] == rid:
                detail["live"] = copy.deepcopy(self._live)
        return {"run": detail}

    def ideas(self, run_id: object = None) -> dict:
        self._require()
        return {"ideas": self.data.ideas(_text(run_id, 64) or None)}

    def signals(self) -> dict:
        self._require()
        return {"signals": self.data.signals()}

    def predictions(self) -> dict:
        self._require()
        return {"predictions": self.data.predictions()}

    def feedback(self, idea_id: object, rating: object, notes: object) -> dict:
        self._require()
        try:
            iid = int(idea_id)
        except (TypeError, ValueError):
            raise ValueError("idea id required") from None
        value: int | None = None
        if rating not in (None, ""):
            try:
                value = int(rating)
            except (TypeError, ValueError):
                raise ValueError("a rating is 1 to 5") from None
            if not 1 <= value <= 5:
                raise ValueError("a rating is 1 to 5")
        text = " ".join(_text(notes, 1000).split()) if notes else ""
        if value is None and not text:
            raise ValueError("add a rating or a note first")
        return self.data.feedback(iid, value, text)

    DELETABLE = ("run", "idea", "signal", "prediction", "council")

    def delete(self, what: object, item_id: object) -> dict:
        """The owner deletes a run (and everything it made), an idea, a signal or a prediction. A run that is going
        (here or anywhere, by the think-tank's run lock) is refused: stop it first."""
        self._require()
        kind = str(what or "")
        if kind not in self.DELETABLE:
            raise ValueError("unknown think-tank item")
        if kind == "run":
            rid = _text(item_id, 80).strip()
            if not rid or "/" in rid or "\\" in rid:
                raise ValueError("run id required")
            with self._lock:
                live = self._live.get("run_id") if self._live.get("running") else None
            holder = None
            try:
                holder = self.data.holder()
            except Exception:                      # noqa: BLE001 - no lock module: the store's own check still runs
                pass
            if rid == live or (isinstance(holder, dict) and holder.get("run_id") == rid):
                raise ValueError("that run is still going; stop it first")
            out = self.data.delete("run", rid)
        elif kind == "council":
            cid = self._council_id(item_id)
            with self._lock:
                live = self._council["council_id"] if self._council["running"] else None
            elsewhere = self._council_elsewhere()
            if cid == live or (isinstance(elsewhere, dict) and elsewhere.get("council_id") == cid):
                raise ValueError("that council is still in session; stop it first")
            out = self.data.delete("council", cid)
            self.hub.publish({"type": "thinktank_council", "event": "deleted", "id": cid})
        else:
            try:
                iid = int(item_id)
            except (TypeError, ValueError):
                raise ValueError(f"{kind} id required") from None
            out = self.data.delete(kind, iid)
        self._emit({"kind": "deleted", "what": kind, "id": item_id})
        return {"ok": True, "what": kind, "id": item_id, **{k: v for k, v in out.items() if k in ("removed", "files")}}

    # -- settings ----------------------------------------------------------
    def settings(self) -> dict:
        self._require()
        return {"config": self.data.settings(), "roles": list(ROLES), "providers": list(PROVIDERS),
                "search_providers": list(SEARCH_PROVIDERS), "score_keys": list(SCORE_KEYS)}

    def save_settings(self, config: object) -> dict:
        self._require()
        if not isinstance(config, dict):
            raise ValueError("settings must be an object")
        if len(json.dumps(config, default=str)) > 64_000:
            raise ValueError("settings are too large")
        return {"config": self.data.save_settings(config), "routes": self.data.routes()}

    def set_key(self, name: object, value: object) -> dict:
        self._require()
        if name not in KEY_NAMES:
            raise ValueError("unknown key")
        if not isinstance(value, str) or len(value) > 4096 or CONTROL.search(value.strip()):
            raise ValueError("that key doesn't look right")
        return {"secrets_status": self.data.set_key(name, value.strip())}

    def test(self, provider: object = None) -> dict:
        """One tiny model call on the configured route (the think-tank's own `run.py --test-model`)."""
        self._require()
        prov = provider if provider in PROVIDERS else None
        if self.demo:
            return {"ok": True, "provider": prov or "cerys", "model": "cerys", "latency_s": 0.4}
        python = self.data.python()
        if not python.exists():
            raise ValueError(f"the think-tank's venv is missing ({python})")
        cmd = [str(python), "run.py", "--test-model"] + (["--provider", prov] if prov else [])
        hosts = self._hosts(lambda: [{"provider": prov or self.data.settings().get("provider")}])
        outcome = "error"
        try:
            p = subprocess.run(cmd, cwd=self.data.root, env=_child_env(), capture_output=True, text=True,
                               timeout=TEST_TIMEOUT_S, stdin=subprocess.DEVNULL)
            result = json.loads(p.stdout or "{}")
            outcome = "ok" if result.get("ok") else "error"
        except subprocess.TimeoutExpired:
            outcome = "timeout"
            return {"ok": False, "error": "no answer in time (her engine may still be waking; try again)"}
        except (OSError, ValueError) as exc:
            return {"ok": False, "error": f"the test couldn't run ({type(exc).__name__})"}
        finally:
            self._log_egress("thinktank.test", hosts, outcome)
        keep = ("ok", "provider", "model", "latency_s", "error")
        return {k: (_text(v, 500) if isinstance(v, str) else v) for k, v in result.items() if k in keep}

    # -- runs --------------------------------------------------------------
    def start(self, industry: object, ideas: object = None) -> dict:
        self._require()
        name = clean_industry(industry)
        n = None
        if ideas not in (None, ""):
            try:
                n = max(1, min(10, int(ideas)))
            except (TypeError, ValueError):
                raise ValueError("ideas per report is 1 to 10") from None
        with self._lock:
            if self._live["running"]:
                raise ValueError("a run is already going here")
            holder = self.data.holder()
            if holder:
                where = _text(holder.get("where"), 40) or "elsewhere"
                raise ValueError(f"a run is already going ({_text(holder.get('industry'), 100) or 'unknown'}, "
                                 f"from {where}); stop it there or wait")
            self._live = self._idle()
            self._live.update(running=True, industry=name, status="running",
                              started_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            if self.demo:
                self._start_demo(name)
            else:
                self._start_process(name, n)
        self._emit({"kind": "launch", "industry": name})
        return {"started": True, "live": self.live()}

    def ask(self, question: object, kind: object = None, limits: object = None, about_app: object = None, debate: object = None) -> dict:
        """Any question, or a situation to get out of (the think-tank's `run.py ask`). It runs on this computer's models or not at all."""
        self._require()
        text = clean_question(question)
        told: dict[str, Any] = {"question": text, "kind": kind if kind in ASK_KINDS else "auto", "limits": _text(limits, LIMITS_MAX).strip()}
        if isinstance(about_app, bool):
            told["about_app"] = about_app
        name = " ".join(text.split())[:100]
        with self._lock:
            if self._live["running"]:
                raise ValueError("it is already busy with something; one at a time")
            if holder := self.data.holder():
                raise ValueError(f"it is already busy (from {_text(holder.get('where'), 40) or 'elsewhere'}); stop that or wait")
            self._live = self._idle()
            self._live.update(running=True, industry=name, status="running", kind="ask", stages=ASK_STAGES, debate=debate is True,
                              started_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            if self.demo:
                self._start_demo(name, told)
            else:
                self._start_process(name, None, told)
        self._emit({"kind": "launch", "industry": name, "ask": True, "stages": ASK_STAGES})
        return {"started": True, "live": self.live()}

    def answer_search(self, request_id: object, queries: object) -> dict:
        """The owner's yes to a run's searches, as they left them. Only these words go out; an empty list is a no."""
        if not isinstance(queries, list) or not all(isinstance(q, str) for q in queries):
            raise ValueError("the searches are a list of words")
        words = [w for w in (" ".join(_text(q, MAX_QUERY).split()) for q in queries[:MAX_SEARCHES]) if len(w) > 2]
        with self._lock:
            waiting = self._live.get("search_request")
            if not self._live["running"] or not waiting or waiting["id"] != request_id:
                raise ValueError("nothing is waiting for that answer any more")
            self._live["search_request"] = None
            proc = self._proc
            if words:
                self._searched = True
        if self.demo:
            self._demo_said = words
        elif proc is not None:
            try:
                with self._run_io:
                    proc.stdin.write(json.dumps({"cmd": "search", "id": request_id, "queries": words}) + "\n")   # type: ignore[union-attr]
                    proc.stdin.flush()                                                                          # type: ignore[union-attr]
                    if words:
                        # Log at the approved request, not only at process exit: a crash or stop can't erase the row.
                        self._log_egress("thinktank.web", ["process:think-tank"], "unknown")
                        with self._lock:
                            self._searched = False
            except (OSError, ValueError, RuntimeError):
                raise ValueError("the run has ended") from None
        self._web_light(bool(words))
        return {"sent": len(words), "live": self.live()}

    def _start_process(self, industry: str, ideas: int | None, told: dict | None = None) -> None:
        python = self.data.python()
        if not python.exists():
            self._live = self._idle()
            raise ValueError(f"the think-tank's venv is missing ({python})")
        cmd = [str(python), "run.py", "--industry", industry, "--events", "--origin", "Cerys Desktop"]
        if ideas:
            cmd += ["--ideas", str(ideas)]
        if told is not None:
            cmd = [str(python), "run.py", "ask", "--events", "--from-stdin", "--origin", "Cerys Desktop"]
        try:
            self._ask_first = told is not None or (self.data.settings().get("search") or {}).get("ask_first") is not False
        except Exception:                          # noqa: BLE001 - an older think-tank
            self._ask_first = False
        self._searched, self._thought, self._run_hosts = False, False, self._hosts(lambda: self.data.routes())
        self._llm_logged = False
        try:
            self._proc = subprocess.Popen(cmd, cwd=self.data.root, env=_child_env(), stdin=subprocess.PIPE,
                                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
                                          start_new_session=True)
        except OSError as exc:
            self._live = self._idle()
            raise ValueError(f"the run couldn't start ({type(exc).__name__})") from exc
        proc = self._proc
        self._llm_logged = bool(self._run_hosts)
        if self._run_hosts:
            # A run with an external model route is logged at start (crash/close cannot lose the row).
            self._log_egress("thinktank.llm", self._run_hosts, "unknown")
            self._thought = False
        if told is not None:
            try:
                proc.stdin.write(json.dumps(told) + "\n")          # type: ignore[union-attr]
                proc.stdin.flush()                                 # type: ignore[union-attr]
            except (OSError, ValueError):
                pass                              # it ended already: the reader says how
        err_tail: collections.deque = collections.deque(maxlen=20)
        threading.Thread(target=self._drain_err, args=(proc, err_tail), name="thinktank-stderr", daemon=True).start()
        threading.Thread(target=self._read, args=(proc, err_tail), name="thinktank-run", daemon=True).start()

    @staticmethod
    def _drain_err(proc: subprocess.Popen, tail: collections.deque) -> None:
        try:
            for line in proc.stderr:              # type: ignore[union-attr]
                tail.append(line[:400])
        except (OSError, ValueError):
            pass
        finally:
            try:
                proc.stderr.close()               # type: ignore[union-attr]
            except (OSError, ValueError):
                pass

    def _read(self, proc: subprocess.Popen, err_tail: collections.deque) -> None:
        try:
            for line in proc.stdout:              # type: ignore[union-attr]
                if len(line) > MAX_LINE:
                    continue
                try:
                    raw = json.loads(line)
                except ValueError:
                    continue
                if isinstance(raw, dict):
                    self._handle(raw)
        except (OSError, ValueError):
            pass
        finally:
            try:
                proc.stdout.close()               # type: ignore[union-attr]
            except (OSError, ValueError):
                pass
            try:
                with self._run_io:
                    proc.stdin.close()            # type: ignore[union-attr]
            except (OSError, ValueError, AttributeError):
                pass
        code = proc.wait()
        time.sleep(0.05)                          # let the stderr reader take the last lines
        self._finish(code, "".join(err_tail))

    def _finish(self, code: int, err: str = "") -> None:
        self._web_light(False)
        with self._lock:
            live = self._live
            if not live["status"] or live["status"] == "running":
                live["status"] = "stopped" if live["stopping"] else "failed"
                if not live["error"]:
                    last = [ln for ln in err.strip().splitlines() if ln.strip()][-1:] if err else []
                    live["error"] = _text(last[0], 300) if last else f"the run ended unexpectedly (exit {code})"
            live["running"] = False
            live["stopping"] = False
            live["search_request"] = None
            debate = live["run_id"] if live.pop("debate", False) and live["status"] == "completed" and (live["summary"] or {}).get("survivors") else None
            live["debate"] = False
            self._proc = None
            self._demo_stop = None
            ev = {"kind": "exit", "status": live["status"], "run_id": live["run_id"], "error": live["error"],
                  "code": code}
            searched, thought, hosts = self._searched, self._thought, self._run_hosts
            self._searched, self._thought, self._run_hosts = False, False, []
        outcome = "ok" if ev["status"] in ("completed", "partial") else "error"
        if searched:
            self._log_egress("thinktank.web", ["process:think-tank"], outcome)
        if thought and not self._llm_logged:       # before its first stage a run asked no model
            self._log_egress("thinktank.llm", hosts, outcome)
        self._llm_logged = False
        self._emit(ev)
        if debate:                                 # the owner asked for it: the council takes up the best answers
            try:
                self.council_start(run_id=debate)
            except ValueError as exc:
                self._emit({"kind": "log", "entry": {"time": "", "stage": "report", "level": "warn", "message": f"The council didn't start: {_text(exc, 200)}"}})

    def stop(self) -> dict:
        with self._lock:
            if not self._live["running"]:
                return {"stopping": False, "live": self.live()}
            self._live["stopping"] = True
            proc, demo_stop = self._proc, self._demo_stop
        if demo_stop is not None:
            demo_stop.set()
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError):
                pass
            threading.Thread(target=self._kill_later, args=(proc,), name="thinktank-stop", daemon=True).start()
        self._emit({"kind": "stopping", "run_id": self._live["run_id"]})
        return {"stopping": True, "live": self.live()}

    @staticmethod
    def _kill_later(proc: subprocess.Popen) -> None:
        try:
            proc.wait(timeout=STOP_GRACE_S)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def close(self) -> None:
        """Lock or quit: stop a run (it still writes its partial report on its own) and end a council (no verdict)."""
        self._council_end()
        if self._data is None and self._proc is None and self._demo_stop is None:
            return                                # never touched: don't load the think-tank just to close
        self.stop()

    # -- the Council -------------------------------------------------------------------------------------------
    # A council is the think-tank's `run.py council --events --from-stdin` as a child in its own session, like a run:
    # its events come back as JSON lines (made small and safe here, then published as `thinktank_council`), and the
    # owner's gavel goes to it as JSON lines on its stdin. One council at a time (the think-tank's council lock).
    council_demo_word_s = 0.035

    @staticmethod
    def _council_id(value: object) -> str:
        cid = _text(value, 40).strip()
        if not COUNCIL_ID.match(cid):
            raise ValueError("council id required")
        return cid

    def _council_brief(self) -> dict:
        with self._lock:
            c = self._council
            return {"running": c["running"], "council_id": c["council_id"], "motion": c["motion"],
                    "paused": c["paused"], "status": c["status"]}

    def council_live(self) -> dict:
        with self._lock:
            return copy.deepcopy(self._council)

    def _council_elsewhere(self) -> dict | None:
        """A council going outside this tab (`run.py council` in a terminal)."""
        with self._lock:
            if self._council["running"]:
                return None                       # ours: our child holds the lock
        try:
            holder = self.data.council_holder()
        except Exception:                         # noqa: BLE001 - an older think-tank: no council lock to read
            return None
        if not holder:
            return None
        return {"council_id": _text(holder.get("run_id"), 40), "motion": _text(holder.get("industry"), 100),
                "where": _text(holder.get("where"), 40)}

    def council_page(self) -> dict:
        """The Council page: the seats and their routes, the settings, past councils and the one in session."""
        self._require()
        elsewhere = self._council_elsewhere()
        with self._lock:
            running = self._council["running"]
        if not running and not elsewhere:
            try:
                self.data.mark_stale_councils()   # a council whose process died is not still "in session"
            except Exception:                     # noqa: BLE001
                pass
        return {"meta": self.data.council_meta(), "councils": self.data.councils(60), "live": self.council_live(),
                "elsewhere": elsewhere, "demo": self.demo}

    def council_get(self, council_id: object) -> dict:
        self._require()
        cid = self._council_id(council_id)
        detail = self.data.council(cid)
        if detail is None:
            raise ValueError("that council isn't there")
        with self._lock:
            if self._council["running"] and self._council["council_id"] == cid:
                detail["live"] = copy.deepcopy(self._council)
        try:
            detail["transcript"] = self.data.council_transcript(detail)
        except Exception:                         # noqa: BLE001 - the page still shows the lines
            detail["transcript"] = ""
        return {"council": detail}

    def council_start(self, idea_id: object = None, motion: object = None, constraint: object = None,
                      rounds: object = None, pragmatist: object = None, run_id: object = None) -> dict:
        """Convene a council on an idea from a run, or on any motion. The motion and constraint reach the child on its
        stdin, never in its arguments (other users of this computer can read those)."""
        self._require()
        iid: int | None = None
        text = ""
        best: dict[str, Any] | None = None
        selectors = sum(x not in (None, "") for x in (idea_id, run_id, motion))
        if selectors > 1:
            raise ValueError("choose one: an idea, a run, or a motion")
        if idea_id not in (None, ""):
            iid = _int(idea_id, -1)
            if iid < 1:
                raise ValueError("idea id required")
        elif run_id not in (None, ""):             # the best answers of one run, against each other
            run_id = _text(run_id, 64)
            detail = self.data.run(run_id)
            best = next((i for i in (detail or {}).get("ideas") or [] if i.get("status") in ("top", "survivor")), None)
            if best is None:
                raise ValueError("there is nothing in that run to debate")
            iid = int(best["id"])
        else:
            text = clean_motion(motion)
        owner = clean_owner(constraint, required=False) if constraint not in (None, "") else ""
        n_rounds: int | None = None
        if rounds not in (None, ""):
            n_rounds = _int(rounds, 0)
            if not 1 <= n_rounds <= 4:
                raise ValueError("rounds is 1 to 4")
        prag = None if pragmatist is None else bool(pragmatist)
        with self._lock:
            if self._council["running"]:
                raise ValueError("a council is already in session; one at a time")
            elsewhere = self._council_elsewhere()
            if elsewhere:
                raise ValueError(f"a council is in session from {elsewhere['where'] or 'elsewhere'}; one at a time")
            title = text.splitlines()[0][:160] if text else ""
            if iid and self.demo:
                title = self.data.idea_title(iid) or ""
                if not title:
                    raise ValueError("that idea isn't there any more")
            self._council = self._council_idle()
            self._council.update(running=True, status="running", motion=title or (_text(best.get("title"), 160) if best else "") or f"Idea {iid}", idea_id=iid,
                                 started_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
            if self.demo:
                self._start_council_demo(iid, text, owner, n_rounds, prag)
            else:
                self._start_council_process(iid, text, owner, n_rounds, prag, run_id or None)
            launch = {"motion": self._council["motion"], "idea_id": iid}
        self.hub.publish({"type": "thinktank_council", "event": "launch", **launch})
        return {"started": True, "live": self.council_live()}

    def _start_council_process(self, idea_id: int | None, motion: str, constraint: str, rounds: int | None,
                               pragmatist: bool | None, run_id: object = None) -> None:
        python = self.data.python()
        if not python.exists():
            self._council = self._council_idle()
            raise ValueError(f"the think-tank's venv is missing ({python})")
        cmd = [str(python), "run.py", "council", "--events", "--origin", "Cerys Desktop", "--from-stdin"]
        if run_id:
            cmd += ["--run", str(run_id)]
        elif idea_id:
            cmd += ["--idea", str(idea_id)]
        if rounds:
            cmd += ["--rounds", str(rounds)]
        if pragmatist is not None:
            cmd.append("--pragmatist" if pragmatist else "--no-pragmatist")
        try:
            proc = subprocess.Popen(cmd, cwd=self.data.root, env=_child_env(), stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1,
                                    start_new_session=True)
        except OSError as exc:
            self._council = self._council_idle()
            raise ValueError(f"the council couldn't start ({type(exc).__name__})") from exc
        self._council_hosts = self._hosts(lambda: self.data.council_meta()["seats"])
        first = {key: value for key, value in (("motion", motion), ("constraint", constraint)) if value}
        try:
            proc.stdin.write(json.dumps(first) + "\n")           # type: ignore[union-attr]
            proc.stdin.flush()                                   # type: ignore[union-attr]
        except (OSError, ValueError):
            pass                                  # it ended already: the reader says how
        self._council_proc = proc
        err_tail: collections.deque = collections.deque(maxlen=20)
        threading.Thread(target=self._drain_err, args=(proc, err_tail), name="council-stderr", daemon=True).start()
        threading.Thread(target=self._council_read, args=(proc, err_tail), name="council-run", daemon=True).start()

    def _start_council_demo(self, idea_id: int | None, motion: str, constraint: str, rounds: int | None,
                            pragmatist: bool | None) -> None:
        defaults = self.data.council_meta()["defaults"]
        demo = DemoCouncil(self._council_handle, self.data, title=self._council["motion"],
                           brief=motion or self._council["motion"], idea_id=idea_id,
                           rounds=rounds or defaults.get("rounds", 2),
                           pragmatist=bool(defaults.get("pragmatist")) if pragmatist is None else pragmatist,
                           constraint=constraint, word_s=self.council_demo_word_s)
        self._council_demo = demo

        def walk():
            try:
                demo.run()
            finally:
                self._council_finish(0)

        threading.Thread(target=walk, name="council-demo", daemon=True).start()

    def _council_read(self, proc: subprocess.Popen, err_tail: collections.deque) -> None:
        try:
            for line in proc.stdout:              # type: ignore[union-attr]
                if len(line) > MAX_LINE:
                    continue
                try:
                    raw = json.loads(line)
                except ValueError:
                    continue
                if isinstance(raw, dict):
                    self._council_handle(raw)
        except (OSError, ValueError):
            pass
        finally:
            try:
                proc.stdout.close()               # type: ignore[union-attr]
            except (OSError, ValueError, AttributeError):
                pass
            try:
                with self._council_io:
                    proc.stdin.close()            # type: ignore[union-attr]
            except (OSError, ValueError, AttributeError):
                pass
        code = proc.wait()
        time.sleep(0.05)
        self._council_finish(code, "".join(err_tail))

    def _council_handle(self, raw: dict) -> None:
        """One event from the council, made small and safe, into the live state and onto the stream."""
        kind = raw.get("event")
        if kind not in COUNCIL_EVENTS:
            return
        ev: dict[str, Any] = {"event": kind}
        with self._lock:
            c = self._council
            if kind == "created":
                c["council_id"] = _text(raw.get("council_id"), 40) or c["council_id"]
                c["motion"] = _text(raw.get("motion"), 200) or c["motion"]
                c["idea_id"] = _int(raw.get("idea_id")) or c["idea_id"]
                c["seats"] = _seat_infos(raw.get("seats"))
                c["rounds"] = _int(raw.get("rounds"))
                c["warning"] = _text(raw.get("warning"), 300)
                c["usage"] = _usage(raw.get("usage"))
                c["started_at"] = _text(raw.get("started_at"), 40) or c["started_at"]
                ev.update({k: c[k] for k in ("council_id", "motion", "idea_id", "seats", "rounds", "warning", "usage",
                                             "started_at")})
            elif kind == "phase":
                c["phase"] = raw.get("phase") if raw.get("phase") in COUNCIL_PHASES else ""
                c["round"] = _int(raw.get("round"))
                c["phase_label"] = _text(raw.get("label"), 80)
                ev.update(phase=c["phase"], round=c["round"], rounds=_int(raw.get("rounds")) or c["rounds"],
                          label=c["phase_label"])
            elif kind == "turn":
                line = _council_line({**raw, "text": ""})
                cur = {k: line[k] for k in ("seq", "speaker", "kind", "phase", "round", "cut_in", "answering_owner")}
                c["current"] = {**cur, "text": ""}
                ev.update(cur)
            elif kind == "delta":
                seq, text = _int(raw.get("seq")), _text(raw.get("text"), 400)
                cur = c["current"]
                if cur and cur["seq"] == seq and len(cur["text"]) < MAX_LINE_TEXT:
                    cur["text"] += text
                ev.update(seq=seq, text=text)
            elif kind == "line":
                line = _council_line(raw)
                c["lines"].append(line)
                del c["lines"][:-MAX_COUNCIL_LINES]
                if c["current"] and c["current"]["seq"] == line["seq"]:
                    c["current"] = None
                ev.update(line)
            elif kind == "drop":
                seq = _int(raw.get("seq"))
                if c["current"] and c["current"]["seq"] == seq:
                    c["current"] = None
                ev.update(seq=seq)
            elif kind == "gavel":
                c["paused"] = True
            elif kind == "resumed":
                c["paused"] = False
            elif kind == "ending":
                c["ending"] = raw.get("how") if raw.get("how") in ("adjourn", "stop") else "adjourn"
                c["paused"] = False
                ev.update(how=c["ending"])
            elif kind == "verdict":
                c["verdict"] = _verdict(raw.get("verdict"))
                ev.update(verdict=c["verdict"])
            elif kind == "usage":
                c["usage"] = _usage(raw)
                ev.update(c["usage"])
            elif kind == "log":
                entry = {"level": raw.get("level") if raw.get("level") in LEVELS else "info",
                         "message": _text(raw.get("message"), 400)}
                c["log"].append(entry)
                del c["log"][:-20]
                ev.update(entry)
            elif kind == "done":
                c["status"] = _text(raw.get("status"), 20) or "completed"
                c["verdict"] = _verdict(raw.get("verdict")) or c["verdict"]
                c["notes"] = [_text(n, 300) for n in (raw.get("notes") or [])[:10]]
                c["error"] = _text(raw.get("error"), 400)
                c["usage"] = _usage(raw.get("usage")) if raw.get("usage") else c["usage"]
                c["current"] = None
                c["paused"] = False
                ev.update({k: c[k] for k in ("council_id", "status", "verdict", "notes", "error", "usage")})
            elif kind in ("error", "busy"):
                c["error"] = _text(raw.get("message"), 400)
                c["status"] = "failed" if kind == "error" else "busy"
                ev.update(message=c["error"])
        self.hub.publish({"type": "thinktank_council", **ev})

    def _council_finish(self, code: int, err: str = "") -> None:
        with self._lock:
            c = self._council
            if not c["status"] or c["status"] == "running":
                c["status"] = "stopped" if c["ending"] == "stop" else "failed"
                if not c["error"]:
                    last = [ln for ln in err.strip().splitlines() if ln.strip()][-1:] if err else []
                    c["error"] = _text(last[0], 300) if last else f"the council ended unexpectedly (exit {code})"
            c.update(running=False, paused=False, current=None)
            self._council_proc = None
            self._council_demo = None
            ev = {"event": "exit", "status": c["status"], "council_id": c["council_id"], "error": c["error"],
                  "code": code}
            hosts, self._council_hosts = self._council_hosts if c["lines"] or c["usage"].get("calls") else [], []
        self._log_egress("thinktank.council", hosts, "ok" if c["status"] == "completed" else "error")
        self.hub.publish({"type": "thinktank_council", **ev})

    def council_command(self, cmd: object, to: object = None, text: object = None) -> dict:
        """The owner's gavel: pause now, speak to a seat (or everyone), resume, adjourn (to the verdict) or stop."""
        kind = str(cmd or "")
        if kind not in COUNCIL_COMMANDS:
            raise ValueError("unknown council command")
        with self._lock:
            c = self._council
            if not c["running"]:
                raise ValueError("no council is in session here")
            seats = [s["key"] for s in c["seats"]] or list(SEAT_KEYS)
            proc, demo = self._council_proc, self._council_demo
        payload: dict[str, Any] = {"cmd": kind}
        if kind == "address":
            target = str(to or "all")
            if target != "all" and target not in seats:
                raise ValueError("speak to a seat on this council, or to everyone")
            payload.update(to=target, text=clean_owner(text))
        if demo is not None:
            demo.command(payload)
        elif proc is not None:
            try:
                with self._council_io:
                    proc.stdin.write(json.dumps(payload) + "\n")    # type: ignore[union-attr]
                    proc.stdin.flush()                              # type: ignore[union-attr]
            except (OSError, ValueError, AttributeError, RuntimeError):
                raise ValueError("the council has ended") from None
        else:
            raise ValueError("no council is in session here")
        return {"ok": True, "live": self.council_live()}

    def council_settings(self, council: object) -> dict:
        """Save the council's settings (the think-tank checks and clamps every value)."""
        self._require()
        if not isinstance(council, dict) or not council:
            raise ValueError("council settings must be an object")
        unknown = sorted(set(council) - COUNCIL_SETTING_KEYS)
        if unknown:
            raise ValueError(f"unknown council setting: {unknown[0]}")
        if len(json.dumps(council, default=str)) > 16_000:
            raise ValueError("settings are too large")
        for key in ("seat_providers", "seat_models", "seat_temperatures"):
            if key in council and (not isinstance(council[key], dict) or set(council[key]) - set(SEAT_KEYS)):
                raise ValueError(f"{key} is per seat: {', '.join(SEAT_KEYS)}")
        saved = self.data.save_council_settings(council)
        return {"council": saved, "meta": self.data.council_meta()}

    def _council_end(self) -> None:
        """Lock or quit: end a council now, without a verdict (what was said is kept)."""
        with self._lock:
            running = self._council["running"]
            proc, demo = self._council_proc, self._council_demo
        if not running:
            return
        if demo is not None:
            demo.command({"cmd": "stop"})
        if proc is not None and proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)    # the council stops at once on SIGTERM (no verdict)
            except (ProcessLookupError, PermissionError):
                pass
            threading.Thread(target=self._kill_later, args=(proc,), name="council-stop", daemon=True).start()

    # -- the demo run ------------------------------------------------------
    def _start_demo(self, industry: str, told: dict | None = None) -> None:
        stop = threading.Event()
        self._demo_stop, self._demo_said = stop, None
        stages = ASK_STAGES if told else STAGES
        run_id = time.strftime("%Y%m%d-%H%M%S") + "-demo"

        def walk():
            self._handle({"event": "created", "run_id": run_id, "industry": industry})
            self._handle({"event": "start", "run_id": run_id, "industry": industry, "stages": stages})
            stopped = False
            for i, stage in enumerate(stages):
                if stop.is_set() and stage["key"] != "report":
                    stopped = True
                    self._handle({"event": "log", "stage": stage["key"], "level": "warn",
                                  "message": "Stopped by you: writing a report from what was found so far."})
                    continue
                self._handle({"event": "stage", "stage": stage["key"], "index": i})
                self._handle({"event": "log", "stage": stage["key"], "level": "info",
                              "message": f"{stage['label']}: working on {industry}…"})
                if stage["key"] == "search":       # it waits for the owner, like the real one
                    self._handle({"event": "search_request", "id": 1, "why": "General facts that would make the answers better",
                                  "searches": [{"q": "how tenants document ignored repairs", "flags": []}, {"q": "rent rules for Marcus", "flags": ["Marcus"]}]})
                    while self._demo_said is None and not stop.wait(0.05):
                        pass
                    self._handle({"event": "search_closed"})
                for step in range(1, 4):
                    if stop.wait(0.18):
                        break
                    self._handle({"event": "progress", "stage": stage["key"],
                                  "progress": int((i + step / 3) / len(stages) * 100)})
            status = "partial" if stopped else "completed"
            if isinstance(self.data, DemoThinkTank):
                self.data.add_run(run_id, industry, datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                  status, told and {**told, "searches": self._demo_said or []})
            self._handle({"event": "done", "run_id": run_id, "status": status, "summary": {
                "signals": 3, "predictions": 1, "ideas": 4, "survivors": 3, "cut": 1,
                "top_ideas": [{"rank": 1, "title": "Water-report autopilot", "score": 7.9}]},
                "notes": ["Stopped by you before the end."] if stopped else []})
            self._finish(0)

        threading.Thread(target=walk, name="thinktank-demo", daemon=True).start()


def _child_env() -> dict[str, str]:
    """A small environment for the think-tank's process: what it needs, none of the cockpit's own."""
    keep = ("HOME", "PATH", "LANG", "LC_ALL", "LC_CTYPE", "TZ", "USER", "LOGNAME", "XDG_RUNTIME_DIR",
            "CERYS_APP_ROOT", "CERYS_ROOT", "THINKTANK_DATA_DIR", "THINKTANK_REPORTS_DIR", "THINKTANK_API_KEY", "TAVILY_API_KEY")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["PYTHONUNBUFFERED"] = "1"
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env
