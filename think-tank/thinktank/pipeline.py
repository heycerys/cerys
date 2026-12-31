"""The think tank pipeline: research -> forecast -> invent -> wildcard -> critic -> judge -> report."""

from __future__ import annotations

import copy
import json
import math
import os
import random
import re
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable

from . import config as _config
from . import store
from .config import PROMPTS_DIR, ROLE_KEYS, all_role_routes, ensure_dirs
from .llm import BudgetExceeded, LLMClient, LLMError, Stopped
from .report import SCORE_KEYS, render_html, render_markdown
from .privacy import SearchGate, ask_owner
from .search import SearchClient
from .utils import (
    canonical_url, clean_text, clamp_number, default_check_back, domain_of,
    is_duplicate, jaccard, now_iso, parse_confidence, parse_date, safe_http_url,
    slugify, stemmed_tokens, text_similarity, today_iso, tokens,
)

STAGES = [
    {"key": "research", "label": "Research"},
    {"key": "forecast", "label": "Forecast"},
    {"key": "invent", "label": "Invent"},
    {"key": "wildcard", "label": "Wildcard"},
    {"key": "critic", "label": "Critic"},
    {"key": "judge", "label": "Judge"},
    {"key": "report", "label": "Report"},
]
STAGE_KEYS = [s["key"] for s in STAGES]

PERSONAS = [
    {
        "key": "engineer",
        "label": "Engineer",
        "desc": "Focus on what a small team can actually ship with software and AI in a few weeks. Practical, concrete, technical.",
    },
    {
        "key": "investor",
        "label": "Investor",
        "desc": "Focus on market size, timing, business model and where money is moving.",
    },
    {
        "key": "contrarian",
        "label": "Contrarian",
        "desc": "Challenge the obvious answer. Look for overlooked groups and non-consensus problems.",
    },
    {
        "key": "insider",
        "label": "Insider",
        "desc": "You have worked twenty years on the floor of exactly this industry. Focus on the dull, unglamorous step everyone there works around by hand and no outsider has noticed.",
    },
]

# In-memory live run state for the dashboard (single-process server).
LIVE_RUNS: dict[str, dict[str, Any]] = {}


def public_copy(value: Any) -> Any:
    """Deep copy stripping private keys (prefixed with '_')."""
    if isinstance(value, dict):
        return {k: public_copy(v) for k, v in value.items() if not str(k).startswith("_")}
    if isinstance(value, list):
        return [public_copy(v) for v in value]
    return copy.deepcopy(value)


# ---------------- validation helpers ----------------

def _extract_list(data: Any, field: str, require_nonempty: bool = False) -> list[Any]:
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get(field)
        if items is None:
            items = None
            for key in (field + "s", "items", "results", "data"):
                if isinstance(data.get(key), list):
                    items = data[key]
                    break
        if items is None:
            for value in data.values():
                if isinstance(value, list):
                    items = value
                    break
        if isinstance(items, dict):
            items = list(items.values())
    else:
        raise ValueError("expected a JSON object")
    if not isinstance(items, list):
        raise ValueError(f"missing list '{field}'")
    if require_nonempty and not items:
        raise ValueError(f"'{field}' is empty")
    return items


def validate_queries(data: Any) -> dict[str, Any]:
    items = _extract_list(data, "queries", require_nonempty=True)
    queries = [clean_text(q, 200) for q in items if isinstance(q, (str, int, float))]
    queries = [q for q in queries if q]
    if not queries:
        raise ValueError("no usable queries")
    return {"queries": queries}


def validate_list(field: str, require_nonempty: bool = False):
    def validator(data: Any) -> dict[str, Any]:
        items = _extract_list(data, field, require_nonempty=require_nonempty)
        return {field: [item for item in items if isinstance(item, dict)]}
    return validator


def validate_critic(data: Any) -> dict[str, Any]:
    if isinstance(data, list) and data and isinstance(data[0], dict):
        data = data[0]
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    if not any(k in data for k in ("verdict", "competitors", "notes", "failure_reasons", "competition_level")):
        raise ValueError("critic reply missing verdict/notes")
    return data


# ---------------- prompt helpers ----------------

def prompt_text(name: str) -> str:
    path = PROMPTS_DIR / f"{name}.md"
    return path.read_text(encoding="utf-8")


def fill_prompt(template: str, **values: Any) -> str:
    out = template
    for key, value in values.items():
        out = out.replace(f"<<{key.upper()}>>", str(value))
    return out


def extract_ids(value: Any, prefix: str = "G") -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        raw = value
    elif isinstance(value, list):
        raw = " ".join(str(v) for v in value)
    elif isinstance(value, dict):
        raw = " ".join(str(v) for v in value.values())
    else:
        raw = str(value)
    found = re.findall(rf"\b{prefix}(\d+)\b", raw, flags=re.IGNORECASE)
    out: list[str] = []
    for number in found:
        key = f"{prefix}{int(number)}"
        if key not in out:
            out.append(key)
    return out


def validate_secret_free(config: dict[str, Any]) -> None:
    """Placeholder guard: config passed to LLMClient contains no secret values by design."""
    return None


# ---------------- pipeline ----------------

class Pipeline:
    private = False                          # an Ask is: then nothing about it may leave this computer unasked

    def __init__(
        self,
        run_id: str,
        industry: str,
        config: dict[str, Any],
        secrets: dict[str, str] | None = None,
        verbose: bool = False,
        emit: Callable[[str], None] | None = None,
        on_event: Callable[[dict[str, Any]], None] | None = None,
        stop: threading.Event | None = None,
        approver: Any = None,
    ) -> None:
        """``approver`` (privacy.Approver) shows the owner each search before it goes out; without one, and with search.ask_first on, there are
        no searches. ``on_event`` gets the run's live events as small dicts (start, stage, progress, log, done) for Cerys Desktop's
        Think Tank tab (`run.py --events`). ``stop``, once set, ends the run at the next step like a budget stop:
        status partial, and a report from what exists."""
        ensure_dirs()
        self.run_id = run_id
        self.industry = industry.strip()
        self.config = config
        self.secrets = secrets or {}
        self.verbose = verbose
        self.emit = emit
        self.on_event = on_event
        self.stop = stop
        self._last_progress = -1
        self.client = LLMClient(config, self.secrets, stop=stop)
        self.stages = STAGES
        self.approver = approver
        self.gate = SearchGate() if config["search"].get("ask_first", True) or self.private else None
        self.search = SearchClient(config, self.secrets, gate=self.gate)
        self.year = int(today_iso()[:4])
        self.started_at = now_iso()
        self.finished_at: str | None = None
        self.status = "running"
        self.fatal_error = ""
        self.budget_stopped = False
        self.notes: list[str] = []
        self.queries: list[str] = []
        self.candidates: list[dict[str, Any]] = []
        self.sources: list[dict[str, Any]] = []
        self.source_by_id: dict[str, dict[str, Any]] = {}
        self.signals: list[dict[str, Any]] = []
        self.predictions: list[dict[str, Any]] = []
        self.ideas: list[dict[str, Any]] = []
        self.wildcard_trend = ""
        self.report_html = ""
        self.report_md = ""
        self.state: dict[str, Any] = {}
        self._stage_idx = 0
        self._current_stage = "starting"

    # ---------- live state / logs ----------

    def _init_live(self) -> None:
        state = {
            "run_id": self.run_id,
            "industry": self.industry,
            "status": "running",
            "stage": "starting",
            "stage_index": 0,
            "stages": self.stages,
            "progress": 0,
            "log": [],
            "started_at": self.started_at,
            "finished_at": None,
        }
        LIVE_RUNS[self.run_id] = state
        self._event("start", run_id=self.run_id, industry=self.industry, stages=self.stages,
                    started_at=self.started_at)
        # Keep the in-memory registry small.
        if len(LIVE_RUNS) > 25:
            for old in list(LIVE_RUNS.keys())[: len(LIVE_RUNS) - 25]:
                if LIVE_RUNS[old].get("status") != "running":
                    LIVE_RUNS.pop(old, None)
        self.state = state

    def _event(self, kind: str, **data: Any) -> None:
        if self.on_event:
            try:
                self.on_event({"event": kind, **data})
            except Exception:
                pass

    def _check_stop(self) -> None:
        """The user asked to stop: end the run here (the report step still runs, to keep what was found)."""
        if self.stop is not None and self.stop.is_set() and self._current_stage != "report":
            raise Stopped("stopped by you")

    def _log(self, message: str, level: str = "info") -> None:
        entry = {"time": now_iso(), "stage": self._current_stage, "level": level,
                 "message": clean_text(message, 600)}
        if self.state:
            self.state["log"].append(entry)
            if len(self.state["log"]) > 600:
                self.state["log"] = self.state["log"][-600:]
        if self.verbose:
            prefix = {"warn": "!", "error": "x"}.get(level, "·")
            line = f"[{self._current_stage:<9}] {prefix} {entry['message']}"
            print(line, flush=True)
        if self.emit:
            try:
                self.emit(line if self.verbose else entry["message"])
            except Exception:
                pass
        self._event("log", stage=entry["stage"], level=level, message=entry["message"], time=entry["time"])

    def _begin_stage(self, key: str) -> None:
        self._current_stage = key
        self._stage_idx = next((i for i, s in enumerate(self.stages) if s["key"] == key), self._stage_idx)
        if self.state:
            self.state["stage"] = key
            self.state["stage_index"] = self._stage_idx
        self._event("stage", stage=key, index=self._stage_idx)
        self._set_progress(0.0)

    def _set_progress(self, fraction: float) -> None:
        fraction = max(0.0, min(1.0, float(fraction)))
        overall = int(((self._stage_idx + fraction) / len(self.stages)) * 100)
        overall = max(0, min(99, overall))
        if self.state:
            self.state["progress"] = overall
        try:
            store.update_run(self.run_id, stage=self._current_stage, progress=overall)
        except Exception:
            pass
        self._progress_event(overall)
        self._check_stop()

    def _progress_event(self, overall: int) -> None:
        if overall != self._last_progress:
            self._last_progress = overall
            self._event("progress", stage=self._current_stage, progress=overall)

    def _finish_stage(self) -> None:
        overall = int(((self._stage_idx + 1) / len(self.stages)) * 100)
        overall = min(99, overall) if self._current_stage != "report" else 100
        if self.state:
            self.state["progress"] = overall
        try:
            store.update_run(self.run_id, stage=self._current_stage, progress=overall)
        except Exception:
            pass
        self._progress_event(overall)

    # ---------- searches ----------

    def _approved(self, queries: list[str], why: str, private: str = "") -> list[str]:
        """The searches that may go out, after the owner has seen them (or all of them, when the settings say that they needn't be asked)."""
        if self.gate is None:
            return queries
        if not queries:
            return []
        if self.approver is None:
            self._log("Searches need your yes, and nobody is there to ask: none was sent.", "warn")
            return []
        self._log(f"Waiting for your yes to {len(queries)} search(es)...")
        yes = ask_owner(self.gate, self.approver, queries, why, private)
        self._check_stop()
        self._log(f"You approved {len(yes)} of {len(queries)} search(es)." if yes else "No search was approved: going on without the web.")
        return yes

    # ---------- memory ----------

    def _remember(self, subject: str, limit: int = 14) -> str:
        """Earlier ideas near this subject and what became of them, for the prompts: don't pitch them again, and learn from the owner's ratings."""
        try:
            past = [p for p in store.past_ideas(400) if p.get("run_id") != self.run_id]
        except Exception:
            return "(none)"
        self.past = past
        want = stemmed_tokens(subject)

        def near(p: dict[str, Any]) -> float:
            return len(want & stemmed_tokens(f"{p['title']} {p.get('problem') or ''} {p.get('industry') or ''}")) + (2 if p.get("rating") else 0)
        lines = []
        for p in sorted(past, key=near, reverse=True)[:limit]:
            if near(p) <= 0:
                break
            note = f"the owner rated it {p['rating']}/5" if p.get("rating") else ""
            if p.get("passed_because"):
                note = (note + "; " if note else "") + "the council passed on it: " + clean_text(p["passed_because"], 140)
            lines.append(f"- {clean_text(p['title'], 120)}" + (f" ({note})" if note else ""))
        return "\n".join(lines) or "(none)"

    def _known_already(self, title: str) -> bool:
        return any(text_similarity(title, p["title"]) >= 0.8 for p in getattr(self, "past", []))

    # ---------- formatting ----------

    def _format_signals(self, signals: list[dict[str, Any]] | None = None) -> str:
        lines = []
        for sig in (signals if signals is not None else self.signals):
            lines.append(
                f"[{sig['id']}] ({sig.get('kind', 'leading')}/{sig.get('category', 'other')}) "
                f"{sig.get('title', '')} — {sig.get('summary', '')}"
            )
        return "\n".join(lines) or "(none)"

    def _format_predictions(self, predictions: list[dict[str, Any]] | None = None) -> str:
        lines = []
        for pred in (predictions if predictions is not None else self.predictions):
            lines.append(
                f"[{pred['id']}] {pred.get('what_breaks', '')} — who: {pred.get('who_it_hits', '')} "
                f"— horizon: {pred.get('horizon', '')} (confidence {pred.get('confidence', 0.5)})"
            )
        return "\n".join(lines) or "(none)"

    @staticmethod
    def _format_sources(batch: list[dict[str, Any]]) -> str:
        parts = []
        for src in batch:
            text = clean_text(src.get("text", ""), 1300).replace("<<<", "< <<").replace(">>>", "> >>")
            parts.append(
                f'<<<SOURCE id="{src["id"]}" url="{src["url"]}">>>\n'
                f"Title: {src.get('title', '')}\n{text}\n"
                f'<<<END SOURCE {src["id"]}>>>'
            )
        return "\n\n".join(parts)

    @staticmethod
    def _format_evidence_brief(evidence: list[dict[str, Any]]) -> str:
        if not evidence:
            return "(no linked sources)"
        return "; ".join(f"{ev.get('id', '')} {ev.get('title', '')}" for ev in evidence[:5])

    def _format_ideas_for_judge(self, ideas: list[dict[str, Any]]) -> str:
        blocks = []
        for idea in ideas:
            critic = idea.get("critic") or {}
            comps = ", ".join(
                f"{c.get('name', 'competitor')} ({c.get('url', '')})" for c in (critic.get("competitors") or [])
            ) or "none found"
            reasons = "; ".join(str(r) for r in (critic.get("failure_reasons") or [])) or "none"
            blocks.append(
                f"[{idea['id']}] {idea.get('title', '')}\n"
                f"Persona: {idea.get('persona', '')}\n"
                f"Problem: {idea.get('problem', '')}\n"
                f"Who has it: {idea.get('who_has_it', '')}\n"
                f"Solution: {idea.get('solution', '')}\n"
                f"Software angle: {idea.get('software_angle', '')}\n"
                f"Why now: {idea.get('why_now', '')}\n"
                f"Critic verdict: {critic.get('verdict', 'keep')} | competition: {critic.get('competition_level', 'unknown')}\n"
                f"Competitors: {comps}\n"
                f"Risks: {reasons}\n"
                f"Critic notes: {critic.get('notes', '')}\n"
                f"Evidence: {', '.join(idea.get('evidence_sids') or [])}"
            )
        return "\n\n".join(blocks)

    # ---------- normalisation ----------

    def _resolve_signal_ids(self, raw_ids: Any) -> list[str]:
        valid_g = {s["id"] for s in self.signals}
        by_source: dict[str, list[str]] = {}
        for sig in self.signals:
            for sid in sig.get("source_ids") or []:
                by_source.setdefault(sid, []).append(sig["id"])
        found = extract_ids(raw_ids, "G")
        # Accept S1-style ids as a hint mapped to signals grounded in that source.
        for sid in extract_ids(raw_ids, "S"):
            found.extend(by_source.get(sid, []))
        out: list[str] = []
        for gid in found:
            if gid in valid_g and gid not in out:
                out.append(gid)
        return out

    def _evidence_for_sids(self, sids: list[str], limit: int = 6) -> list[dict[str, str]]:
        by_id = {s["id"]: s for s in self.signals}
        out: list[dict[str, str]] = []
        seen_urls: set[str] = set()
        for gid in sids:
            sig = by_id.get(gid)
            if not sig:
                continue
            for sid in sig.get("source_ids") or []:
                src = self.source_by_id.get(sid)
                if not src or not src.get("url"):
                    continue
                url = src["url"]
                if url in seen_urls:
                    continue
                seen_urls.add(url)
                out.append({"id": sid, "title": src.get("title") or url, "url": url, "signal_id": gid})
                if len(out) >= limit:
                    return out
        return out

    def _normalize_signal(self, raw: Any) -> dict[str, Any] | None:
        if not isinstance(raw, dict):
            return None
        title = clean_text(raw.get("title"), 200)
        summary = clean_text(raw.get("summary") or raw.get("description"), 500)
        source_ids = [sid for sid in extract_ids(raw.get("source_ids") or raw.get("source_id") or raw.get("sources"), "S")
                      if sid in self.source_by_id]
        if not title or not summary or not source_ids:
            return None
        kind_raw = str(raw.get("kind") or "").lower()
        category_raw = str(raw.get("category") or "").lower()
        if any(word in category_raw for word in ("complaint", "review")):
            category = "complaints"
        elif any(word in category_raw for word in ("research", "paper", "study", "academic")):
            category = "research"
        elif "patent" in category_raw:
            category = "patents"
        elif any(word in category_raw for word in ("job", "hiring", "career")):
            category = "jobs"
        elif any(word in category_raw for word in ("regulat", "policy", "law", "compliance")):
            category = "regulation"
        elif any(word in category_raw for word in ("pric", "supply", "cost", "tariff")):
            category = "pricing"
        elif any(word in category_raw for word in ("github", "open source", "opensource", "code")):
            category = "github"
        elif any(word in category_raw for word in ("fund", "invest", "startup", "vc", "venture")):
            category = "funding"
        else:
            category = "other"
        if "lag" in kind_raw or "confirm" in kind_raw:
            kind = "lagging"
        elif "lead" in kind_raw or "early" in kind_raw or "weak" in kind_raw:
            kind = "leading"
        else:
            kind = "lagging" if category == "complaints" else "leading"
        date = parse_date(raw.get("date")) or "unknown"
        primary = self.source_by_id[source_ids[0]]
        return {
            "title": title,
            "summary": summary,
            "kind": kind,
            "category": category,
            "quote": clean_text(raw.get("quote") or raw.get("excerpt"), 300),
            "date": date,
            "source_ids": source_ids,
            "source_url": primary.get("url", ""),
            "source_title": primary.get("title", ""),
        }

    def _dedupe_signals(self, signals: list[dict[str, Any]]) -> list[dict[str, Any]]:
        kept: list[dict[str, Any]] = []
        for sig in signals:
            duplicate = None
            for existing in kept:
                if (text_similarity(sig["title"], existing["title"]) >= 0.85
                        or jaccard(sig["summary"], existing["summary"]) >= 0.68):
                    duplicate = existing
                    break
            if duplicate:
                for sid in sig.get("source_ids", []):
                    if sid not in duplicate["source_ids"]:
                        duplicate["source_ids"].append(sid)
                continue
            kept.append(sig)
        return kept

    def _normalize_idea(self, raw: Any, persona: str) -> tuple[dict[str, Any] | None, str]:
        if not isinstance(raw, dict):
            return None, "invalid"
        title = clean_text(raw.get("title") or raw.get("idea"), 160)
        problem = clean_text(raw.get("problem"), 500)
        who = clean_text(raw.get("who_has_it") or raw.get("who"), 300)
        if not title or not problem or not who:
            return None, "incomplete"
        sids = self._resolve_signal_ids(raw.get("evidence_sids") or raw.get("evidence") or raw.get("signals"))
        if not sids:
            return None, "no valid evidence"
        return {
            "title": title,
            "problem": problem,
            "who_has_it": who,
            "solution": clean_text(raw.get("solution"), 500),
            "software_angle": clean_text(raw.get("software_angle") or raw.get("software"), 400),
            "why_now": clean_text(raw.get("why_now"), 400),
            "persona": persona,
            "evidence_sids": sids,
            "evidence": self._evidence_for_sids(sids),
            "critic": {},
            "verdict": "",
            "competition_level": "",
            "scores": {},
            "total_score": None,
            "rationale": "",
            "rank": None,
            "status": "pending",
        }, ""

    def _is_duplicate_idea(self, idea: dict[str, Any], existing: list[dict[str, Any]]) -> bool:
        for ex in existing:
            if text_similarity(idea["title"], ex["title"]) >= 0.68:
                return True
            if is_duplicate(idea["title"], ex["title"], 0.75, 0.62):
                return True
            body_new = idea["problem"] + " " + idea["who_has_it"] + " " + idea["solution"]
            body_old = ex["problem"] + " " + ex["who_has_it"] + " " + ex["solution"]
            if jaccard(body_new, body_old) >= 0.66:
                return True
        return False

    def _normalize_critic(self, data: dict[str, Any], candidates: list[dict[str, Any]]) -> dict[str, Any]:
        verdict_raw = str(data.get("verdict") or "").strip().lower()
        if any(word in verdict_raw for word in ("drop", "reject", "cut", "kill")):
            verdict = "drop"
        else:
            verdict = "keep"
        level_raw = str(data.get("competition_level") or data.get("competition") or "").lower()
        if "low" in level_raw:
            level = "low"
        elif "high" in level_raw:
            level = "high"
        elif "medium" in level_raw or "moderate" in level_raw:
            level = "medium"
        else:
            level = "unknown"
        reasons_raw = data.get("failure_reasons")
        if isinstance(reasons_raw, str):
            reasons_raw = [reasons_raw]
        reasons = []
        if isinstance(reasons_raw, list):
            reasons = [clean_text(r, 300) for r in reasons_raw if clean_text(r, 300)][:5]
        by_key = {c["id"]: c for c in candidates}
        competitors: list[dict[str, str]] = []
        seen: set[str] = set()
        raw_comps = data.get("competitors")
        if isinstance(raw_comps, dict):
            raw_comps = list(raw_comps.values())
        if isinstance(raw_comps, list):
            for comp in raw_comps:
                if not isinstance(comp, dict):
                    continue
                keys = extract_ids(
                    " ".join(str(comp.get(k) or "") for k in ("candidate_id", "id", "candidate")), "C"
                )
                # Also allow an exact candidate URL match without a candidate_id.
                joined = " ".join(str(comp.get(k) or "") for k in ("url", "name"))
                for cand in candidates:
                    if cand["id"] not in keys and cand["url"] and cand["url"] in joined:
                        keys.append(cand["id"])
                for cid in keys:
                    cand = by_key.get(cid)
                    if not cand or cid in seen:
                        continue
                    seen.add(cid)
                    competitors.append({
                        "candidate_id": cid,
                        "name": clean_text(comp.get("name") or cand["title"], 180),
                        "url": cand["url"],
                        "note": clean_text(comp.get("note") or comp.get("why") or comp.get("reason"), 260),
                    })
        return {
            "verdict": verdict,
            "failure_reasons": reasons,
            "competition_level": level,
            "competitors": competitors,
            "notes": clean_text(data.get("notes") or data.get("critique") or data.get("summary"), 600),
            "search_candidates": len(candidates),
        }

    # ---------- stages ----------

    def _stage_research(self) -> None:
        self._begin_stage("research")
        search_cfg = self.config["search"]
        max_queries = int(search_cfg.get("max_queries") or 8)
        results_per_query = int(search_cfg.get("results_per_query") or 4)
        max_pages = int(search_cfg.get("max_pages") or 8)
        max_signals = int(search_cfg.get("max_signals") or 16)
        self._log("Generating research queries...")
        queries: list[str] = []
        try:
            prompt = fill_prompt(prompt_text("scout_queries"), INDUSTRY=self.industry, COUNT=max_queries,
                                 YEARS=f"{self.year - 1}-{self.year}")
            data, _ = self.client.chat_json(
                [{"role": "user", "content": prompt}], role="scout", validator=validate_queries,
                temperature=0.4, purpose="research queries",
            )
            queries = data["queries"]
        except BudgetExceeded:
            raise
        except Exception as exc:
            self._log(f"Query generation failed ({clean_text(exc, 180)}); using fallback queries.", "warn")
        fallback = [
            f"{self.industry} trends {self.year}",
            f"{self.industry} problems complaints {self.year}",
            f"{self.industry} new research paper {self.year}",
            f"{self.industry} startups funding {self.year}",
            f"{self.industry} regulation policy draft {self.year}",
            f"{self.industry} job postings skills {self.year}",
            f"{self.industry} github open source tools",
            f"{self.industry} pricing supply chain changes {self.year}",
        ]
        cleaned: list[str] = []
        for q in queries + fallback:
            q = clean_text(q, 160)
            if q and q.lower() not in {x.lower() for x in cleaned}:
                cleaned.append(q)
        self.queries = self._approved(cleaned[:max_queries], f"Research on {self.industry}")
        if not self.queries:
            self.notes.append("No research: no web search was approved.")
            self._finish_stage()
            return
        self._set_progress(0.08)

        # Search
        self._log(f"Searching {len(self.queries)} queries via {self.config['search'].get('provider', 'auto')} search...")
        raw_results: list[dict[str, Any]] = []
        for idx, query in enumerate(self.queries):
            try:
                results = self.search.search(query, max_results=results_per_query)
            except BudgetExceeded:
                raise
            except Exception as exc:
                results = []
                self._log(f"Search failed for '{query}': {clean_text(exc, 140)}", "warn")
            if not results:
                self._log(f"No results for: {query}", "warn")
            for rank, item in enumerate(results):
                entry = dict(item)
                entry["query"] = query
                entry["rank"] = rank
                raw_results.append(entry)
            self._set_progress(0.08 + 0.27 * (idx + 1) / max(1, len(self.queries)))

        seen: set[str] = set()
        candidates: list[dict[str, Any]] = []
        for item in raw_results:
            url = safe_http_url(item.get("url", ""))
            cu = canonical_url(url)
            if not cu or cu in seen:
                continue
            seen.add(cu)
            item["url"] = url
            item["canonical"] = cu
            candidates.append(item)
        if not candidates:
            self._log("No search results were found; skipping page fetch and extraction.", "warn")
            self.notes.append("Research failed: no web search results were returned.")
            self._finish_stage()
            return

        # Score candidates against the industry and their query; drop unrelated results.
        industry_terms = stemmed_tokens(self.industry)
        scored_candidates: list[dict[str, Any]] = []
        for cand in candidates:
            query_terms = stemmed_tokens(cand.get("query", ""))
            text = " ".join([
                cand.get("title", ""), cand.get("snippet", ""),
                urllib.parse.unquote(cand.get("url", "")),
            ])
            cand_terms = stemmed_tokens(text)
            overlap_industry = len(cand_terms & industry_terms)
            overlap_query = len(cand_terms & query_terms)
            required_query = 1 if len(query_terms) <= 2 else min(2, len(query_terms))
            if overlap_industry == 0 and overlap_query < required_query:
                continue
            path = urllib.parse.urlsplit(cand.get("url", "")).path or "/"
            article_bonus = 0.6 if path not in ("", "/") else -0.4
            cand["_score"] = round(2.0 * overlap_industry + overlap_query + article_bonus, 2)
            scored_candidates.append(cand)
        dropped_candidates = len(candidates) - len(scored_candidates)
        self.candidates = scored_candidates
        if dropped_candidates:
            self._log(f"Ignored {dropped_candidates} off-topic search result(s).")
        if not scored_candidates:
            self._log("No relevant search results were found; skipping page fetch.", "warn")
            self.notes.append("Research failed: search results were not relevant to the industry.")
            self._finish_stage()
            return
        ranked_candidates = sorted(scored_candidates, key=lambda c: -(c.get("_score") or 0.0))

        # Select pages with domain diversity, best matches first.
        fetchable = [c for c in ranked_candidates if self.search.is_fetchable(c["url"])]
        targets: list[dict[str, Any]] = []
        used_domains: set[str] = set()
        for allow_repeat in (False, True):
            for cand in fetchable:
                if len(targets) >= max_pages:
                    break
                if cand in targets:
                    continue
                dom = domain_of(cand["url"])
                if not allow_repeat and dom in used_domains:
                    continue
                targets.append(cand)
                used_domains.add(dom)
            if len(targets) >= max_pages:
                break
        # If few pages are fetchable, keep snippet-only sources so extraction still has material.
        if len(targets) < min(3, max_pages):
            for cand in ranked_candidates:
                if len(targets) >= min(3, max_pages):
                    break
                if cand not in targets:
                    targets.append(cand)

        self._log(f"Fetching {len(targets)} pages for evidence...")
        fetch_results: dict[int, dict[str, Any]] = {}
        try:
            with ThreadPoolExecutor(max_workers=4) as pool:
                future_map = {pool.submit(self.search.fetch, t["url"]): idx for idx, t in enumerate(targets)}
                done_count = 0
                for future in as_completed(future_map):
                    idx = future_map[future]
                    try:
                        fetch_results[idx] = future.result()
                    except Exception as exc:
                        fetch_results[idx] = {"ok": False, "url": targets[idx]["url"], "title": "",
                                              "text": "", "error": f"{type(exc).__name__}: {clean_text(exc, 120)}"}
                    done_count += 1
                    self._set_progress(0.35 + 0.15 * done_count / max(1, len(targets)))
        except Exception as exc:
            self._log(f"Page fetch pool error: {clean_text(exc, 160)}", "warn")
        fetched_ok = 0
        for idx, target in enumerate(targets, start=1):
            res = fetch_results.get(idx - 1, {})
            ok = bool(res.get("ok"))
            text = (res.get("text") or "") if ok else ""
            if not text:
                text = target.get("snippet") or target.get("title") or ""
            url = safe_http_url(res.get("url") or target["url"])
            title = res.get("title") if ok and res.get("title") else target.get("title", url)
            source = {
                "id": f"S{idx}",
                "title": clean_text(title, 200),
                "url": url,
                "domain": domain_of(url),
                "snippet": clean_text(target.get("snippet"), 320),
                "fetched": ok,
                "text": text,
                "text_chars": len(text),
                "error": "" if ok else clean_text(res.get("error") or "not fetched", 200),
                "query": target.get("query", ""),
            }
            if ok:
                fetched_ok += 1
            else:
                self._log(f"Could not fetch {url}: {source['error']}", "warn")
            self.sources.append(source)
            self.source_by_id[source["id"]] = source
        try:
            store.add_sources(self.run_id, [
                {k: s.get(k) for k in ("id", "title", "url", "domain", "snippet", "fetched", "text_chars", "error")}
                for s in self.sources
            ])
        except Exception as exc:
            self._log(f"Could not save sources: {clean_text(exc, 120)}", "warn")
        self._log(f"Collected {len(self.sources)} sources ({fetched_ok} fetched successfully).")
        self._set_progress(0.55)

        # Batch sources for extraction
        batches: list[list[dict[str, Any]]] = []
        current: list[dict[str, Any]] = []
        chars = 0
        for src in self.sources:
            size = min(len(src.get("text", "")), 1300) + len(src.get("title", "")) + 90
            if current and (len(current) >= 3 or chars + size > 4300):
                batches.append(current)
                current = []
                chars = 0
            current.append(src)
            chars += size
        if current:
            batches.append(current)
        if not batches:
            self._finish_stage()
            return

        per_batch = max(2, min(6, math.ceil(max_signals / len(batches)) + 1))
        collected: list[dict[str, Any]] = []
        for b_idx, batch in enumerate(batches):
            prompt = fill_prompt(
                prompt_text("scout_extract"),
                INDUSTRY=self.industry,
                MAX_SIGNALS=per_batch,
                SOURCES=self._format_sources(batch),
            )
            try:
                data, _ = self.client.chat_json(
                    [{"role": "user", "content": prompt}], role="scout",
                    validator=validate_list("signals"), temperature=0.1,
                    purpose=f"extract signals {b_idx + 1}/{len(batches)}",
                )
            except BudgetExceeded:
                raise
            except Exception as exc:
                self._log(f"Signal extraction failed on batch {b_idx + 1}: {clean_text(exc, 180)}", "warn")
                self._set_progress(0.55 + 0.42 * (b_idx + 1) / len(batches))
                continue
            for raw in data.get("signals", []):
                sig = self._normalize_signal(raw)
                if sig:
                    collected.append(sig)
            self._set_progress(0.55 + 0.42 * (b_idx + 1) / len(batches))

        # Fallback retry on the first sources if every batch failed to yield a signal.
        if not collected and self.sources:
            self._log("No signals yet; retrying extraction on the top sources.", "warn")
            retry_batch = self.sources[: min(2, len(self.sources))]
            prompt = fill_prompt(
                prompt_text("scout_extract"), INDUSTRY=self.industry, MAX_SIGNALS=4,
                SOURCES=self._format_sources(retry_batch),
            )
            try:
                data, _ = self.client.chat_json(
                    [{"role": "user", "content": prompt}], role="scout",
                    validator=validate_list("signals"), temperature=0.0,
                    purpose="extract signals retry",
                )
                for raw in data.get("signals", []):
                    sig = self._normalize_signal(raw)
                    if sig:
                        collected.append(sig)
            except BudgetExceeded:
                raise
            except Exception as exc:
                self._log(f"Retry extraction failed: {clean_text(exc, 160)}", "warn")

        self.signals = self._dedupe_signals(collected)[:max_signals]
        for i, sig in enumerate(self.signals, start=1):
            sig["id"] = f"G{i}"
            try:
                sig["_db_id"] = store.add_signal(self.run_id, sig)
            except Exception:
                sig["_db_id"] = None
        if self.signals:
            leading = sum(1 for s in self.signals if s["kind"] == "leading")
            lagging = len(self.signals) - leading
            self._log(f"Extracted {len(self.signals)} signals ({leading} leading, {lagging} lagging).")
        else:
            self._log("No signals were extracted from the sources.", "warn")
            self.notes.append("No signals were extracted from the fetched sources.")
        self._finish_stage()

    def _stage_forecast(self) -> None:
        self._begin_stage("forecast")
        if not self.signals:
            self._log("No signals available; skipping forecast.", "warn")
            self.notes.append("Forecast skipped: no signals were extracted.")
            self._finish_stage()
            return
        count = int(self.config["run"].get("predictions") or 4)
        self._log("Connecting weak signals into predictions...")
        prompt = fill_prompt(
            prompt_text("forecaster"), INDUSTRY=self.industry, COUNT=count,
            SIGNALS=self._format_signals(),
        )
        try:
            data, _ = self.client.chat_json(
                [{"role": "user", "content": prompt}], role="forecaster",
                validator=validate_list("predictions"), temperature=0.2, purpose="forecast",
            )
        except BudgetExceeded:
            raise
        except Exception as exc:
            self._log(f"Forecaster failed: {clean_text(exc, 200)}", "warn")
            self.notes.append("Forecaster failed or returned unusable output; predictions skipped.")
            self._finish_stage()
            return

        predictions: list[dict[str, Any]] = []
        dropped = 0
        for raw in data.get("predictions", []):
            if not isinstance(raw, dict):
                continue
            what = clean_text(raw.get("what_breaks") or raw.get("prediction"), 400)
            who = clean_text(raw.get("who_it_hits") or raw.get("who"), 300)
            if not what or not who:
                dropped += 1
                continue
            sids = self._resolve_signal_ids(raw.get("evidence_sids") or raw.get("evidence") or raw.get("signals"))
            if not sids:
                dropped += 1
                continue
            if any(text_similarity(what, p["what_breaks"]) >= 0.8 for p in predictions):
                dropped += 1
                continue
            horizon = clean_text(raw.get("horizon"), 80) or "unknown"
            check_back = parse_date(raw.get("check_back_date"))
            if not check_back or check_back <= today_iso():
                # Models often echo old dates; always check back in the future.
                check_back = default_check_back(horizon)
            if check_back <= today_iso():
                check_back = default_check_back(None)
            pred = {
                "what_breaks": what,
                "who_it_hits": who,
                "horizon": horizon,
                "check_back_date": check_back,
                "confidence": parse_confidence(raw.get("confidence")),
                "evidence_sids": sids,
                "evidence": self._evidence_for_sids(sids, limit=4),
                "reasoning": clean_text(raw.get("reasoning"), 500),
                "outcome": "pending",
            }
            predictions.append(pred)
            if len(predictions) >= count:
                break
        for i, pred in enumerate(predictions, start=1):
            pred["id"] = f"P{i}"
            try:
                pred["_db_id"] = store.add_prediction(self.run_id, pred)
            except Exception:
                pred["_db_id"] = None
        self.predictions = predictions
        if dropped:
            self._log(f"Ignored {dropped} unsupported or duplicate predictions.", "warn")
        if not self.predictions:
            self._log("Forecaster produced no usable predictions.", "warn")
            self.notes.append("No predictions were logged (model output lacked valid evidence or fields).")
        else:
            self._log(f"Logged {len(self.predictions)} predictions.")
        self._finish_stage()

    def _stage_invent(self) -> None:
        self._begin_stage("invent")
        if not self.signals:
            self._log("No signals available; skipping inventors.", "warn")
            self.notes.append("Inventors skipped: no signals were extracted.")
            self._finish_stage()
            return
        per_inventor = int(self.config["run"].get("ideas_per_inventor") or 2)
        max_ideas = int(self.config["run"].get("max_ideas") or 8)
        if self.config["run"].get("include_wildcard", True):
            max_ideas = max(1, max_ideas - 1)            # keep a place for the wildcard's
        signals_block = self._format_signals()
        predictions_block = self._format_predictions()
        memory_block = self._remember(self.industry)
        obvious: list[str] = []
        collected: list[dict[str, Any]] = []
        dropped_unsupported = 0
        dropped_dupes = 0
        dropped_truncated = 0
        for p_idx, persona in enumerate(PERSONAS):
            self._log(f"Inventor ({persona['label']}) pitching ideas...")
            prompt = fill_prompt(
                prompt_text("inventor"), INDUSTRY=self.industry, PERSONA=persona["label"],
                PERSONA_DESC=persona["desc"], COUNT=per_inventor,
                SIGNALS=signals_block, PREDICTIONS=predictions_block, PAST=memory_block,
                TAKEN="\n".join(f"- {t}" for t in obvious + [i["title"] for i in collected]) or "(none yet)",
            )
            try:
                data, _ = self.client.chat_json(
                    [{"role": "user", "content": prompt}], role="inventor",
                    validator=_validate_pitches, temperature=0.85,
                    purpose=f"invent {persona['key']}",
                )
            except BudgetExceeded:
                raise
            except Exception as exc:
                self._log(f"Inventor ({persona['label']}) failed: {clean_text(exc, 180)}", "warn")
                self._set_progress((p_idx + 1) / len(PERSONAS))
                continue
            got = 0
            obvious += [o for o in data.get("obvious", []) if o not in obvious][:4]
            for raw in data.get("ideas", []):
                idea, reason = self._normalize_idea(raw, persona["key"])
                if idea is None:
                    if reason == "no valid evidence":
                        dropped_unsupported += 1
                    else:
                        dropped_unsupported += 1
                    continue
                if self._is_duplicate_idea(idea, collected) or self._known_already(idea["title"]):
                    dropped_dupes += 1
                    continue
                if len(collected) >= max_ideas:
                    dropped_truncated += 1
                    continue
                collected.append(idea)
                got += 1
                if got >= per_inventor:
                    break
            self._log(f"  {persona['label']} pitched {got} idea(s).")
            self._set_progress((p_idx + 1) / len(PERSONAS))
        self.ideas = collected
        bits = []
        if dropped_unsupported:
            bits.append(f"{dropped_unsupported} incomplete/unsupported")
        if dropped_dupes:
            bits.append(f"{dropped_dupes} duplicates")
        if dropped_truncated:
            bits.append(f"{dropped_truncated} over the max-ideas cap")
        suffix = f" (dropped {', '.join(bits)})" if bits else ""
        self._log(f"Inventors produced {len(self.ideas)} unique ideas{suffix}.")
        if not self.ideas:
            self.notes.append("No ideas survived inventor validation (ideas need a problem, who has it, and valid evidence ids).")
        self._finish_stage()

    def _stage_wildcard(self) -> None:
        self._begin_stage("wildcard")
        if not self.config["run"].get("include_wildcard", True):
            self._log("Wildcard disabled in settings; skipping.")
            self._finish_stage()
            return
        if not self.signals:
            self._log("No signals available; skipping wildcard.", "warn")
            self._finish_stage()
            return
        self._log("Pulling in one outside-industry trend...")
        max_ideas = int(self.config["run"].get("max_ideas") or 8)
        prompt = fill_prompt(
            prompt_text("wildcard"), INDUSTRY=self.industry, COUNT=1,
            SIGNALS=self._format_signals(), PREDICTIONS=self._format_predictions(),
        )
        try:
            data, _ = self.client.chat_json(
                [{"role": "user", "content": prompt}], role="inventor",
                validator=_validate_wildcard, temperature=0.8, purpose="wildcard",
            )
        except BudgetExceeded:
            raise
        except Exception as exc:
            self._log(f"Wildcard failed: {clean_text(exc, 180)}", "warn")
            self.notes.append("Wildcard step failed; skipped.")
            self._finish_stage()
            return
        self.wildcard_trend = clean_text(data.get("outside_trend"), 500)
        added = 0
        for raw in data.get("ideas", []):
            if len(self.ideas) >= max_ideas:
                break
            idea, reason = self._normalize_idea(raw, "wildcard")
            if idea is None or self._is_duplicate_idea(idea, self.ideas):
                continue
            self.ideas.append(idea)
            added += 1
            if added >= 2:
                break
        if added:
            self._log(f"Wildcard added {added} cross-field idea(s).")
        else:
            self._log("Wildcard did not produce a usable new idea.")
        self._finish_stage()

    def _persist_new_ideas(self) -> None:
        for idea in self.ideas:
            if not idea.get("_db_id"):
                try:
                    idea["_db_id"] = store.add_idea(self.run_id, idea)
                except Exception as exc:
                    self._log(f"Could not save idea: {clean_text(exc, 120)}", "warn")
                    idea["_db_id"] = None

    def _stage_critic(self) -> None:
        self._begin_stage("critic")
        if not self.ideas:
            self._log("No ideas to critique.", "warn")
            self.notes.append("Critic skipped: no ideas were produced.")
            self._finish_stage()
            return
        total = len(self.ideas)
        kept = 0
        # One request for all of them, so the owner is asked once and sees every word (an idea's name says what it is about).
        queries = [clean_text(f"{i['title']} {self.industry}", 160) for i in self.ideas]
        approved = set(self._approved(queries, "Does something like this exist already?")) if self.gate is not None else set(queries)
        extra = [q for q in approved if q not in queries]          # they changed the words: every idea is checked against those
        for idx, idea in enumerate(self.ideas):
            idea["id"] = f"I{idx + 1}"
            self._log(f"Critic reviewing {idea['id']}: {idea['title'][:70]}...")
            def run_search(search_query: str) -> list[dict[str, Any]]:
                try:
                    return self.search.search(search_query, max_results=4)
                except BudgetExceeded:
                    raise
                except Exception as exc:
                    self._log(f"Competitor search failed for {idea['id']}: {clean_text(exc, 140)}", "warn")
                    return []

            query = queries[idx]
            results = run_search(query) if query in approved else []
            for other in extra[:2]:
                results += run_search(other)
            if len(results) < 2 and self.gate is None:
                # Invented product names often return nothing; search the underlying problem too.
                fallback_query = clean_text(
                    f"{idea.get('problem', '')} {idea.get('who_has_it', '')} {self.industry}", 220
                )
                if fallback_query and fallback_query.lower() != query.lower():
                    seen = {canonical_url(r.get("url", "")) for r in results}
                    for extra in run_search(fallback_query):
                        if len(results) >= 4:
                            break
                        cu = canonical_url(extra.get("url", ""))
                        if cu and cu not in seen:
                            seen.add(cu)
                            results.append(extra)
            candidates: list[dict[str, str]] = []
            seen_urls: set[str] = set()
            for res in results:
                if len(candidates) >= 4:
                    break
                url = safe_http_url(res.get("url", ""))
                cu = canonical_url(url)
                if not cu or cu in seen_urls:
                    continue
                seen_urls.add(cu)
                candidates.append({
                    "id": f"C{len(candidates) + 1}",
                    "title": clean_text(res.get("title"), 180),
                    "url": url,
                    "snippet": clean_text(res.get("snippet"), 200),
                })
            cand_block = "\n".join(
                f"[{c['id']}] {c['title']} | {c['url']} | {c['snippet']}" for c in candidates
            ) or "(no search results)"
            prompt = fill_prompt(
                prompt_text("critic"), INDUSTRY=self.industry, IDEA_ID=idea["id"],
                TITLE=idea["title"], PROBLEM=idea["problem"], WHO=idea["who_has_it"],
                SOLUTION=idea.get("solution", ""), SOFTWARE_ANGLE=idea.get("software_angle", ""),
                WHY_NOW=idea.get("why_now", ""), EVIDENCE=self._format_evidence_brief(idea.get("evidence", [])),
                CANDIDATES=cand_block,
            )
            try:
                data, _ = self.client.chat_json(
                    [{"role": "user", "content": prompt}], role="critic",
                    validator=validate_critic, temperature=0.0,
                    purpose=f"critic {idea['id']}", retries=1,
                )
                critic = self._normalize_critic(data, candidates)
            except BudgetExceeded:
                raise
            except Exception as exc:
                self._log(f"Critic failed for {idea['id']}: {clean_text(exc, 180)}", "warn")
                self.notes.append(f"Critic check failed for {idea['id']}; passed to judges without full review.")
                critic = {
                    "verdict": "keep", "failure_reasons": [], "competition_level": "unknown",
                    "competitors": [], "search_candidates": len(candidates),
                    "notes": "Critic check failed; passed through. " + clean_text(exc, 140),
                    "critic_failed": True,
                }
            if query not in approved and not extra:
                critic["competition_level"] = "unknown"          # nothing was looked up, so nothing is known about it
            idea["critic"] = critic
            idea["verdict"] = critic["verdict"]
            idea["competition_level"] = critic["competition_level"]
            idea["status"] = "survivor" if critic["verdict"] == "keep" else "cut"
            if critic["verdict"] == "keep":
                kept += 1
            self._log(
                f"  {idea['id']} -> {critic['verdict']} "
                f"(competition: {critic['competition_level']}, competitors found: {len(critic['competitors'])})"
            )
            self._set_progress((idx + 1) / total)
        self._improve([i for i in self.ideas if i["verdict"] == "keep"])
        self._persist_new_ideas()
        self._log(f"Critic kept {kept} of {total} ideas and cut {total - kept}.")
        self._finish_stage()

    def _improve(self, ideas: list[dict[str, Any]]) -> None:
        """The survivors answer their critic before they are judged."""
        todo = [i for i in ideas if (i.get("critic") or {}).get("failure_reasons") or (i.get("critic") or {}).get("notes")]
        for start in range(0, len(todo), 3):
            batch = todo[start:start + 3]
            block = "\n\n".join(
                f"[{i['id']}] {i['title']}\nProblem: {i['problem']}\nWho has it: {i['who_has_it']}\nSolution: {i['solution']}\n"
                f"Software angle: {i['software_angle']}\nThe critic: " + "; ".join([*(i["critic"].get("failure_reasons") or []), i["critic"].get("notes") or ""])
                for i in batch)
            try:
                data, _ = self.client.chat_json([{"role": "user", "content": fill_prompt(prompt_text("improve"), INDUSTRY=self.industry, IDEAS=block)}],
                                                role="inventor", validator=validate_list("ideas"), temperature=0.5, purpose="improve", retries=1)
            except BudgetExceeded:
                raise
            except Exception as exc:
                self._log(f"The ideas weren't improved: {clean_text(exc, 160)}", "warn")
                return
            by_id = {i["id"]: i for i in batch}
            for raw in data.get("ideas", []):
                idea = by_id.pop(str(raw.get("idea_id") or raw.get("id") or "").strip().upper(), None)
                if idea is None:
                    continue
                for key, cap in (("solution", 500), ("software_angle", 400)):
                    if value := clean_text(raw.get(key), cap):
                        idea[key] = value
                idea["details"] = {"changed": clean_text(raw.get("changed"), 240), "first_step": clean_text(raw.get("first_step"), 240)}

    def _stage_judge(self) -> None:
        self._begin_stage("judge")
        self._persist_new_ideas()
        if not self.ideas:
            self._log("No ideas to judge.", "warn")
            self._finish_stage()
            return
        survivors = [i for i in self.ideas if i.get("verdict") == "keep"]
        if not survivors:
            self._log("All ideas were cut by the critic; no judging.", "warn")
            self.notes.append("No ideas survived the critic; judges were skipped.")
            self._finish_stage()
            return
        self._log(f"Judging {len(survivors)} surviving ideas...")
        weights = self.config["run"]["scoring_weights"]
        total_weight = sum(float(v) for v in weights.values()) or 1.0

        def call_judge(batch: list[dict[str, Any]], label: str) -> list[dict[str, Any]]:
            prompt = fill_prompt(prompt_text("judge"), IDEAS=self._format_ideas_for_judge(batch))
            try:
                data, _ = self.client.chat_json(
                    [{"role": "user", "content": prompt}], role="judge",
                    validator=validate_list("scores", require_nonempty=True), temperature=0.0,
                    purpose=f"judge {label}", retries=1,
                )
                return data.get("scores", [])
            except BudgetExceeded:
                raise
            except Exception as exc:
                self._log(f"Judge call failed ({label}): {clean_text(exc, 180)}", "warn")
                return []

        survivor_ids = {i["id"] for i in survivors}
        score_map: dict[str, dict[str, Any]] = {}
        shuffled = random.Random(self.run_id).sample(survivors, len(survivors))      # a judge favours what it reads first
        raw_scores = call_judge(shuffled, "all")
        for item in raw_scores:
            if not isinstance(item, dict):
                continue
            iid = str(item.get("idea_id") or item.get("id") or "").strip().upper()
            if iid not in survivor_ids or iid in score_map:
                continue
            scores = {key: round(clamp_number(item.get(key), 0.0, 10.0, 0.0), 1) for key in SCORE_KEYS}
            score_map[iid] = {
                "scores": scores,
                "rationale": clean_text(item.get("rationale") or item.get("reason"), 400),
            }
        missing = [i for i in survivors if i["id"] not in score_map]
        if missing:
            self._log(f"Judge missed {len(missing)} idea(s); asking once more.", "warn")
            for item in call_judge(missing, "missing"):
                if not isinstance(item, dict):
                    continue
                iid = str(item.get("idea_id") or item.get("id") or "").strip().upper()
                if iid not in survivor_ids or iid in score_map:
                    continue
                scores = {key: round(clamp_number(item.get(key), 0.0, 10.0, 0.0), 1) for key in SCORE_KEYS}
                score_map[iid] = {
                    "scores": scores,
                    "rationale": clean_text(item.get("rationale") or item.get("reason"), 400),
                }

        # The same judge again with the order turned round; the score is the middle of both.
        if len(survivors) > 1 and score_map:
            for item in call_judge(shuffled[::-1], "second look"):
                iid = str(item.get("idea_id") or item.get("id") or "").strip().upper() if isinstance(item, dict) else ""
                if iid in score_map and not score_map[iid].get("twice"):
                    score_map[iid]["twice"] = True
                    for key in SCORE_KEYS:
                        if key in item:
                            score_map[iid]["scores"][key] = round((score_map[iid]["scores"][key] + clamp_number(item[key], 0.0, 10.0, 0.0)) / 2, 1)

        for idea in survivors:
            entry = score_map.get(idea["id"])
            if not entry:
                entry = {
                    "scores": {key: 0.0 for key in SCORE_KEYS},
                    "rationale": "Judge did not return a score for this idea.",
                }
                self.notes.append(f"Judge did not return a score for {idea['id']}; ranked last.")
            idea["scores"] = entry["scores"]
            idea["rationale"] = entry["rationale"]
            weighted = sum(idea["scores"][key] * float(weights.get(key, 0.0)) for key in SCORE_KEYS)
            idea["total_score"] = round(weighted / total_weight, 2)

        def sort_key(idea: dict[str, Any]) -> tuple:
            return (
                -(idea.get("total_score") or 0.0),
                -(idea.get("scores", {}).get("helps_people") or 0.0),
                -(idea.get("scores", {}).get("newness") or 0.0),
                str(idea.get("title", "")).lower(),
            )

        ranked = sorted(survivors, key=sort_key)
        top_n = int(self.config["run"].get("ideas_per_report") or 5)
        for rank, idea in enumerate(ranked, start=1):
            idea["rank"] = rank
            idea["status"] = "top" if rank <= top_n else "survivor"
            if idea.get("_db_id"):
                try:
                    store.update_idea(
                        idea["_db_id"], rank=rank, status=idea["status"], scores=idea["scores"],
                        total_score=idea["total_score"], rationale=idea["rationale"], details=idea.get("details") or {},
                    )
                except Exception as exc:
                    self._log(f"Could not update idea {idea['id']}: {clean_text(exc, 120)}", "warn")
            self._log(f"  #{rank} {idea['title'][:64]} — {idea['total_score']:.1f}/10")
        self._log(f"Ranked {len(ranked)} ideas; top {min(top_n, len(ranked))} selected for the report.")
        self._finish_stage()

    def _summary(self) -> dict[str, Any]:
        survivors = [i for i in self.ideas if i.get("verdict") == "keep"]
        top_ideas = sorted(
            [i for i in self.ideas if i.get("status") == "top"], key=lambda x: x.get("rank") or 999
        )
        return {
            "signals": len(self.signals),
            "leading_signals": sum(1 for s in self.signals if s.get("kind") == "leading"),
            "lagging_signals": sum(1 for s in self.signals if s.get("kind") == "lagging"),
            "predictions": len(self.predictions),
            "ideas": len(self.ideas),
            "survivors": len(survivors),
            "cut": len(self.ideas) - len(survivors),
            "top_ideas": [
                {"rank": i.get("rank"), "title": i.get("title", ""), "score": i.get("total_score")}
                for i in top_ideas
            ],
            "wildcard_trend": self.wildcard_trend,
            "budget_stopped": self.budget_stopped,
        }

    def _stage_report(self) -> None:
        self._begin_stage("report")
        self._persist_new_ideas()
        self.finished_at = now_iso()
        usage = self.client.usage_summary()
        models = all_role_routes(self.config)
        ctx = {
            "run_id": self.run_id,
            "industry": self.industry,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "status": self.status,
            "notes": self.notes,
            "wildcard_trend": self.wildcard_trend,
            "sources": public_copy(self.sources),
            "signals": public_copy(self.signals),
            "predictions": public_copy(self.predictions),
            "ideas": public_copy(self.ideas),
            "models": models,
            "usage": usage,
            "weights": self.config["run"].get("scoring_weights", {}),
            "ideas_per_report": int(self.config["run"].get("ideas_per_report") or 5),
        }
        markdown, html = self._render(ctx)
        date_part = (self.started_at or today_iso())[:10]
        base = f"{date_part}-{slugify(self.industry)}-{self.run_id[-4:]}"
        md_name = base + ".md"
        html_name = base + ".html"
        ensure_dirs()
        # Looked up now, not at import: tests (and THINKTANK_REPORTS_DIR) move these folders.
        md_path = _config.REPORTS_DIR / md_name
        html_path = _config.REPORTS_DIR / html_name
        md_path.write_text(markdown, encoding="utf-8")
        html_path.write_text(html, encoding="utf-8")
        for path in (md_path, html_path):
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
        self.report_md = md_name
        self.report_html = html_name

        raw_name = f"{self.run_id}.json"
        raw_path = _config.RUNS_DIR / raw_name
        raw_blob = {
            "run_id": self.run_id,
            "industry": self.industry,
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "notes": self.notes,
            "queries": self.queries,
            "candidates": public_copy(self.candidates),
            "sources": public_copy(self.sources),
            "signals": public_copy(self.signals),
            "predictions": public_copy(self.predictions),
            "ideas": public_copy(self.ideas),
            "wildcard_trend": self.wildcard_trend,
            "models": models,
            "usage": usage,
            "calls": self.client.calls_log,
            "report_md": md_name,
            "report_html": html_name,
        }
        raw_path.write_text(json.dumps(raw_blob, indent=2, ensure_ascii=False), encoding="utf-8")
        try:
            os.chmod(raw_path, 0o600)
        except OSError:
            pass

        summary = self._summary()
        update = {
            "status": self.status,
            "stage": "done",
            "progress": 100,
            "finished_at": self.finished_at,
            "report_html": html_name,
            "report_md": md_name,
            "raw_json": f"data/runs/{raw_name}",
            "tokens": usage.get("tokens", 0),
            "prompt_tokens": usage.get("prompt_tokens", 0),
            "completion_tokens": usage.get("completion_tokens", 0),
            "calls": usage.get("calls", 0),
            "cost_estimate": usage.get("cost_estimate", 0.0),
            "error": self.fatal_error or None,
            "notes": self.notes,
            "log": self.state.get("log", []) if self.state else [],
            "summary": summary,
        }
        try:
            store.update_run(self.run_id, **update)
        except Exception as exc:
            self._log(f"Could not save run record: {clean_text(exc, 160)}", "error")
            raise
        if self.state:
            self.state.update({
                "status": self.status,
                "stage": "done",
                "stage_index": len(self.stages),
                "progress": 100,
                "finished_at": self.finished_at,
                "report_html": html_name,
                "report_md": md_name,
                "summary": summary,
                "notes": self.notes,
                "log": self.state.get("log", []),
            })
        self._log(f"Report saved: reports/{html_name} (status: {self.status})")
        self._finish_stage()

    def _render(self, ctx: dict[str, Any]) -> tuple[str, str]:
        return render_markdown(ctx), render_html(ctx)

    # ---------- entry point ----------

    def _work(self) -> None:
        self._stage_research()
        self._stage_forecast()
        self._stage_invent()
        self._stage_wildcard()
        self._stage_critic()
        self._stage_judge()

    def run(self) -> dict[str, Any]:
        self._init_live()
        try:
            try:
                self._work()
                if self.status == "running":
                    self.status = "completed"
            except Stopped:
                self.status = "partial"
                self.notes.append("Stopped by you before the end: this report has what was found so far.")
                self._log("Stopped by you: writing a report from what was found so far.", "warn")
            except BudgetExceeded as exc:
                self.budget_stopped = True
                self.status = "partial"
                self.notes.append(f"Stopped early at budget cap: {exc}")
                self._log(f"Stopped early at budget cap: {exc}", "warn")
            except Exception as exc:
                self.fatal_error = _config.redact(f"{type(exc).__name__}: {exc}", getattr(self.client, "secrets", None))
                self.status = "partial"
                self.notes.append(f"Unexpected error: {clean_text(self.fatal_error, 300)}")
                self._log(f"Unexpected error: {clean_text(self.fatal_error, 300)}", "error")
            try:
                self._stage_report()
            except Exception as exc:
                self.status = "failed"
                self.fatal_error = _config.redact(f"Report step failed: {type(exc).__name__}: {exc}", getattr(self.client, "secrets", None))
                self.finished_at = now_iso()
                usage = self.client.usage_summary()
                try:
                    store.update_run(
                        self.run_id, status="failed", stage="done", progress=100,
                        finished_at=self.finished_at, error=self.fatal_error,
                        notes=self.notes + [self.fatal_error], log=self.state.get("log", []) if self.state else [],
                        tokens=usage.get("tokens", 0), prompt_tokens=usage.get("prompt_tokens", 0),
                        completion_tokens=usage.get("completion_tokens", 0), calls=usage.get("calls", 0),
                        cost_estimate=usage.get("cost_estimate", 0.0),
                    )
                except Exception:
                    pass
                if self.state:
                    self.state["status"] = "failed"
                    self.state["stage"] = "done"
                self._log(self.fatal_error, "error")
        finally:
            self.client.close()
            self.search.close()
        self._event("done", run_id=self.run_id, status=self.status, report_html=self.report_html,
                    report_md=self.report_md, summary=self._summary(), notes=self.notes)
        return {
            "run_id": self.run_id,
            "industry": self.industry,
            "status": self.status,
            "report_html": self.report_html,
            "report_md": self.report_md,
            "summary": self._summary(),
            "notes": self.notes,
            "usage": self.client.usage_summary(),
        }


def _validate_pitches(data: Any) -> dict[str, Any]:
    out = validate_list("ideas")(data)
    obvious = data.get("obvious") if isinstance(data, dict) else None
    out["obvious"] = [t for t in (clean_text(o, 120) for o in obvious) if t][:6] if isinstance(obvious, list) else []
    return out


def _validate_wildcard(data: Any) -> dict[str, Any]:
    """Kept for tests / future use: preserve outside_trend along with ideas."""
    if not isinstance(data, dict):
        raise ValueError("expected a JSON object")
    ideas = data.get("ideas")
    if not isinstance(ideas, list):
        raise ValueError("missing list 'ideas'")
    return {"outside_trend": clean_text(data.get("outside_trend") or data.get("trend"), 500),
            "ideas": [i for i in ideas if isinstance(i, dict)]}
