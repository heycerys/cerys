"""Phone-friendly Markdown and HTML report rendering."""

from __future__ import annotations

import html
from typing import Any

from .utils import safe_http_url

SCORE_KEYS = ["buildability", "timing", "newness", "competition", "market_size", "helps_people"]
SCORE_LABELS = {
    "buildability": "Buildability",
    "timing": "Timing",
    "newness": "Newness",
    "competition": "Competition",
    "market_size": "Market size",
    "helps_people": "Helps people",
}
PERSONA_LABELS = {
    "engineer": "Engineer",
    "investor": "Investor",
    "contrarian": "Contrarian",
    "wildcard": "Wildcard",
}


def _e(value: Any) -> str:
    return html.escape(str(value if value is not None else ""))


def _safe(value: Any) -> str:
    return _e(str(value if value is not None else "").strip())


def _md(value: Any) -> str:
    text = str(value if value is not None else "").strip()
    text = text.replace("\r", " ").replace("\n", " ")
    return text.replace("|", "\\|")


def _md_link(title: str, url: str) -> str:
    safe = safe_http_url(url)
    label = _md(title or safe or "source").replace("[", "(").replace("]", ")")
    if not safe:
        return label
    return f"[{label}]({safe})"


def _badge_class(status: str) -> str:
    s = (status or "").lower()
    if s in ("completed", "top", "keep", "leading"):
        return "good"
    if s in ("partial", "survivor", "pending", "medium"):
        return "warn"
    if s in ("failed", "cut", "drop", "lagging", "high", "budget_stopped"):
        return "bad"
    return "neutral"


def _status_label(status: str) -> str:
    labels = {
        "completed": "Completed", "partial": "Partial", "failed": "Failed",
        "running": "Running", "budget_stopped": "Stopped at cap",
        "top": "Top pick", "survivor": "Survivor", "cut": "Cut by critic",
        "leading": "Leading", "lagging": "Lagging",
    }
    return labels.get((status or "").lower(), (status or "unknown").replace("_", " ").title())


def _confidence_pct(value: Any) -> int:
    try:
        return int(round(max(0.0, min(1.0, float(value))) * 100))
    except (TypeError, ValueError):
        return 50


def _score_value(scores: dict[str, Any], key: str) -> float:
    try:
        return max(0.0, min(10.0, float(scores.get(key, 0) or 0)))
    except (TypeError, ValueError):
        return 0.0


# ---------------- Markdown ----------------

def render_markdown(ctx: dict[str, Any]) -> str:
    lines: list[str] = []
    industry = ctx.get("industry", "")
    lines.append(f"# AI Think Tank — {industry}")
    lines.append("")
    lines.append(f"**Run:** `{ctx.get('run_id', '')}`  ")
    lines.append(f"**Status:** {_status_label(ctx.get('status', ''))}  ")
    lines.append(f"**Started:** {ctx.get('started_at', '')}  ")
    lines.append(f"**Finished:** {ctx.get('finished_at', '') or '—'}  ")
    usage = ctx.get("usage", {})
    lines.append(
        f"**Model use:** {usage.get('calls', 0)} calls · {usage.get('tokens', 0):,} tokens"
        + (f" · est. ${usage.get('cost_estimate', 0):.4f}" if usage.get("cost_estimate") else "")
    )
    lines.append("")

    signals = ctx.get("signals", [])
    predictions = ctx.get("predictions", [])
    ideas = ctx.get("ideas", [])
    top_ideas = sorted([i for i in ideas if i.get("status") == "top"], key=lambda x: x.get("rank") or 999)
    survivors = [i for i in ideas if i.get("verdict") == "keep"]
    cut = [i for i in ideas if i.get("verdict") == "drop"]
    unreviewed = [i for i in ideas if i.get("verdict") not in ("keep", "drop")]

    lines.append("## Summary")
    lines.append("")
    lines.append(f"- Signals found: **{len(signals)}**")
    lines.append(f"- Predictions logged: **{len(predictions)}**")
    lines.append(f"- Ideas reviewed: **{len(ideas)}** ({len(survivors)} passed critic, {len(cut)} cut)")
    lines.append(f"- Top picks: **{len(top_ideas)}**")
    lines.append("")

    notes = ctx.get("notes") or []
    if notes:
        lines.append("### Run notes")
        lines.append("")
        for note in notes:
            lines.append(f"- {_md(note)}")
        lines.append("")

    if ctx.get("wildcard_trend"):
        lines.append("## Wildcard lens")
        lines.append("")
        lines.append(_md(ctx["wildcard_trend"]))
        lines.append("")

    lines.append(f"## Top {len(top_ideas)} ideas")
    lines.append("")
    if not top_ideas:
        if survivors:
            lines.append("_Ideas passed the critic but were not ranked because the run stopped before judging. See run notes above._")
        else:
            lines.append("_No ideas survived this run. Check the run notes and the cut list below._")
        lines.append("")
    for idea in top_ideas:
        rank = idea.get("rank") or "?"
        lines.append(f"### {rank}. {_md(idea.get('title', 'Untitled'))}")
        lines.append("")
        persona = PERSONA_LABELS.get(str(idea.get("persona", "")).lower(), str(idea.get("persona", "")))
        lines.append(
            f"**Score:** {float(idea.get('total_score') or 0):.1f}/10 · **Persona:** {_md(persona)}"
        )
        lines.append("")
        lines.append(f"- **Problem:** {_md(idea.get('problem', ''))}")
        lines.append(f"- **Who has it:** {_md(idea.get('who_has_it', ''))}")
        lines.append(f"- **Solution:** {_md(idea.get('solution', ''))}")
        if idea.get("software_angle"):
            lines.append(f"- **Software angle:** {_md(idea.get('software_angle', ''))}")
        if idea.get("why_now"):
            lines.append(f"- **Why now:** {_md(idea.get('why_now', ''))}")
        lines.append("")
        scores = idea.get("scores") or {}
        lines.append("| Criterion | Score |")
        lines.append("| --- | --- |")
        for key in SCORE_KEYS:
            lines.append(f"| {SCORE_LABELS[key]} | {_score_value(scores, key):.1f}/10 |")
        lines.append("")
        if idea.get("rationale"):
            lines.append(f"_Judge:_ {_md(idea.get('rationale'))}")
            lines.append("")
        evidence = idea.get("evidence") or []
        if evidence:
            lines.append("**Evidence**")
            lines.append("")
            for ev in evidence:
                lines.append(f"- {_md_link(ev.get('title') or ev.get('url', ''), ev.get('url', ''))}")
            lines.append("")
        critic = idea.get("critic") or {}
        lines.append("**Critic notes**")
        lines.append("")
        lines.append(f"- Verdict: **{_status_label(critic.get('verdict', 'keep'))}** · Competition: **{_md(critic.get('competition_level', 'unknown'))}**")
        reasons = critic.get("failure_reasons") or []
        if reasons:
            lines.append("- Risks raised:")
            for reason in reasons:
                lines.append(f"  - {_md(reason)}")
        competitors = critic.get("competitors") or []
        if competitors:
            lines.append("- Competitors found:")
            for comp in competitors:
                note = f" — {_md(comp.get('note'))}" if comp.get("note") else ""
                lines.append(f"  - {_md_link(comp.get('name') or comp.get('url', 'competitor'), comp.get('url', ''))}{note}")
        else:
            lines.append("- Competitors found: none in the critic's search results")
        if critic.get("notes"):
            lines.append(f"- Critic: {_md(critic.get('notes'))}")
        lines.append("")

    lines.append("## Predictions")
    lines.append("")
    if not predictions:
        lines.append("_No predictions were logged._")
        lines.append("")
    for pred in predictions:
        lines.append(f"### {_md(pred.get('id', ''))} — {_md(pred.get('what_breaks', ''))}")
        lines.append("")
        lines.append(f"- **Who it hits:** {_md(pred.get('who_it_hits', ''))}")
        lines.append(f"- **Horizon:** {_md(pred.get('horizon', ''))} · **Check back:** {_md(pred.get('check_back_date', ''))} · **Confidence:** {_confidence_pct(pred.get('confidence'))}%")
        if pred.get("reasoning"):
            lines.append(f"- **Reasoning:** {_md(pred.get('reasoning'))}")
        evidence = pred.get("evidence") or []
        if evidence:
            lines.append("- Evidence: " + ", ".join(
                _md_link(ev.get("title") or ev.get("url", ""), ev.get("url", "")) for ev in evidence
            ))
        lines.append("")

    lines.append("## Signals")
    lines.append("")
    if not signals:
        lines.append("_No signals were extracted._")
        lines.append("")
    for signal in signals:
        source_link = _md_link(signal.get("source_title") or signal.get("source_url", "source"), signal.get("source_url", ""))
        lines.append(
            f"- **{_md(signal.get('id', ''))}** `{_md(signal.get('kind', ''))}` · {_md(signal.get('category', ''))} — "
            f"**{_md(signal.get('title', ''))}** — {_md(signal.get('summary', ''))} "
            f"({_md(signal.get('date', 'unknown'))}; {source_link})"
        )
    lines.append("")

    if cut:
        lines.append("## Ideas cut by the critic")
        lines.append("")
        for idea in cut:
            critic = idea.get("critic") or {}
            reasons = "; ".join(str(r) for r in (critic.get("failure_reasons") or [])) or critic.get("notes") or "rejected"
            competitor_names = ", ".join(str(c.get("name") or c.get("url")) for c in (critic.get("competitors") or []))
            lines.append(f"- **{_md(idea.get('title', ''))}** ({_md(idea.get('persona', ''))}): {_md(reasons)}"
                         + (f" — competitors: {_md(competitor_names)}" if competitor_names else ""))
        lines.append("")

    if unreviewed:
        lines.append("## Ideas not yet reviewed")
        lines.append("")
        for idea in unreviewed:
            lines.append(f"- **{_md(idea.get('title', ''))}** ({_md(idea.get('persona', ''))}): {_md(idea.get('problem', ''))}")
        lines.append("")

    lines.append("## Sources")
    lines.append("")
    if not sources_empty(ctx):
        for src in ctx.get("sources", []):
            status = "fetched" if src.get("fetched") else (src.get("error") or "not fetched")
            lines.append(f"- **{_md(src.get('id', ''))}** {_md_link(src.get('title') or src.get('url', ''), src.get('url', ''))} — _{_md(status)}_")
        lines.append("")

    lines.append("## Run details")
    lines.append("")
    models = ctx.get("models") or {}
    for role, route in models.items():
        lines.append(f"- **{role}:** {route.get('provider', '')} / {route.get('model', '')}")
    lines.append("")
    lines.append("_Generated by AI Think Tank (local-first). Every claim links to its source; verify before acting._")
    lines.append("")
    return "\n".join(lines)


def sources_empty(ctx: dict[str, Any]) -> bool:
    return not ctx.get("sources")


# ---------------- HTML ----------------

HTML_CSS = """
:root { --paper:#f1eee5; --paper-2:#f8f6f0; --paper-3:#ebe7da; --panel:#fbf9f4; --ink:#171b17;
  --ink-2:#2b312b; --muted:#566057; --faint:#7d867b; --line:#c9c4b4; --line-2:#9ea497;
  --rule:rgba(23,27,23,.16); --accent:#e04e26; --accent-deep:#ad3a16; --accent-soft:rgba(224,78,38,.10);
  --teal:#0e6f72; --teal-deep:#0b595c; --good:#1c7a52; --good-soft:rgba(28,122,82,.10);
  --warn:#8a5a09; --warn-soft:rgba(176,118,18,.14); --bad:#b3312a; --bad-soft:rgba(179,49,42,.09);
  --mono:"JetBrains Mono",ui-monospace,"SFMono-Regular",Menlo,Consolas,"Liberation Mono",monospace;
  --serif:"Century Schoolbook","C059","New Century Schoolbook",Georgia,"Times New Roman",serif;
  --sans:"Helvetica Neue","Nimbus Sans","Liberation Sans",Arial,sans-serif; }
* { box-sizing:border-box; }
body { margin:0; background-color:var(--paper);
  background-image:linear-gradient(rgba(23,27,23,.04) 1px,transparent 1px),linear-gradient(90deg,rgba(23,27,23,.04) 1px,transparent 1px);
  background-size:32px 32px; color:var(--ink); font-family:var(--sans); line-height:1.55; font-size:16px;
  -webkit-font-smoothing:antialiased; }
.wrap { max-width:860px; margin:0 auto; padding:22px 18px 60px; }
header.top { display:flex; align-items:flex-end; justify-content:space-between; gap:16px; padding:14px 0 15px;
  border-top:4px solid var(--ink); border-bottom:1px solid var(--ink); margin-bottom:22px; position:relative; }
header.top::after { content:""; position:absolute; left:0; right:0; bottom:-5px; height:4px;
  background-image:repeating-linear-gradient(90deg,var(--ink) 0 1px,transparent 1px 24px); opacity:.35; }
.top-copy { min-width:0; }
.kicker { font-family:var(--mono); font-size:.62rem; font-weight:600; letter-spacing:.16em; color:var(--accent-deep); margin-bottom:7px; }
.trace { width:204px; height:62px; flex-shrink:0; }
.trace path { fill:none; stroke:rgba(23,27,23,.38); stroke-width:1.3; stroke-linejoin:round; stroke-linecap:round; }
.trace circle { fill:var(--panel); stroke:var(--ink); stroke-width:1.3; }
.trace circle.hot { fill:var(--accent); stroke:var(--ink); }
h1 { font-family:var(--serif); font-size:1.7rem; line-height:1.12; margin:0 0 6px; letter-spacing:-.018em; }
h2 { font-family:var(--serif); font-size:1.3rem; letter-spacing:-.012em; margin:34px 0 12px; padding-bottom:8px;
  border-bottom:1px solid var(--ink); display:flex; align-items:center; gap:10px; }
h2::before { content:""; width:18px; height:3px; background:var(--accent); flex-shrink:0; }
h3 { font-family:var(--serif); font-size:1.12rem; line-height:1.28; margin:0 0 8px; letter-spacing:-.008em; }
.sub { color:var(--faint); font-family:var(--mono); font-size:.7rem; }
code { background:var(--paper-3); border:1px solid var(--rule); border-radius:2px; padding:1px 5px; font-family:var(--mono); font-size:.86em; }
.meta { display:flex; flex-wrap:wrap; gap:7px 13px; margin-top:11px; font-family:var(--mono); font-size:.7rem; color:var(--muted); align-items:center; }
.badge { display:inline-block; padding:2px 7px 1.5px; border-radius:2px; font-family:var(--mono); font-size:.63rem; font-weight:600;
  text-transform:uppercase; letter-spacing:.07em; border:1px solid transparent; white-space:nowrap; line-height:1.5; }
.badge.good { background:var(--good-soft); color:var(--good); border-color:rgba(28,122,82,.42); }
.badge.warn { background:var(--warn-soft); color:var(--warn); border-color:rgba(138,90,9,.4); }
.badge.bad { background:var(--bad-soft); color:var(--bad); border-color:rgba(179,49,42,.42); }
.badge.neutral { background:rgba(23,27,23,.04); color:var(--muted); border-color:var(--rule); }
.stats { display:grid; grid-template-columns:repeat(4,1fr); gap:0; margin:18px 0; background:var(--panel);
  border:1px solid var(--ink); border-radius:4px; box-shadow:3px 3px 0 rgba(23,27,23,.10); overflow:hidden; }
.stat { padding:12px 10px; text-align:center; border-left:1px solid var(--rule); }
.stat:first-child { border-left:0; }
.stat b { display:block; font-family:var(--serif); font-size:1.6rem; line-height:1.1; }
.stat span { color:var(--muted); font-family:var(--mono); font-size:.62rem; letter-spacing:.1em; text-transform:uppercase; }
.card { background:var(--panel); border:1px solid var(--ink); border-radius:4px; padding:18px 20px; margin:14px 0;
  box-shadow:3px 3px 0 rgba(23,27,23,.09); }
.idea { border-left:4px solid var(--accent); }
.idea h3 .rank { color:var(--accent-deep); font-family:var(--mono); font-size:.82rem; margin-right:7px; font-weight:600; vertical-align:1px; }
.row { display:flex; align-items:center; gap:8px; flex-wrap:wrap; }
.score-pill { margin-left:auto; font-family:var(--serif); font-weight:700; font-size:1.05rem; color:var(--ink);
  border:1px solid var(--ink); background:var(--paper-2); border-radius:3px; padding:3px 10px; white-space:nowrap; }
.field { margin:10px 0; font-size:.95rem; }
.field b { color:var(--faint); font-family:var(--mono); font-weight:600; font-size:.62rem; text-transform:uppercase; letter-spacing:.11em; display:block; margin-bottom:2px; }
.scores { display:grid; grid-template-columns:1fr 1fr; gap:7px 18px; margin:14px 0; }
.score-row { display:flex; align-items:center; gap:8px; font-size:.8rem; }
.score-row span:first-child { width:94px; color:var(--muted); flex-shrink:0; }
.bar { flex:1; height:10px; background:rgba(23,27,23,.14); overflow:hidden;
  -webkit-mask-image:repeating-linear-gradient(90deg,#000 0 calc(10% - 2px),transparent calc(10% - 2px) 10%);
  mask-image:repeating-linear-gradient(90deg,#000 0 calc(10% - 2px),transparent calc(10% - 2px) 10%); }
.bar i { display:block; height:100%; background:var(--teal); }
.score-row b { width:28px; text-align:right; font-family:var(--mono); font-size:.72rem; font-weight:600; }
.critic { background:var(--paper-2); border:1px solid var(--rule); border-left:3px solid var(--ink); border-radius:2px; padding:12px 14px; margin-top:14px; }
.critic ul { margin:6px 0 0; padding-left:18px; }
.critic li { margin:4px 0; font-size:.9rem; }
.critic li::marker { color:var(--accent); }
.small { font-size:.85rem; color:var(--muted); }
a { color:var(--teal-deep); text-decoration:underline; text-decoration-color:rgba(11,89,92,.4); text-underline-offset:2px; }
a:hover { color:var(--accent-deep); }
.signals { list-style:none; padding:0; margin:0; }
.signals li { padding:13px 0; border-bottom:1px solid var(--rule); }
.signals li:first-child { padding-top:2px; }
.signals li:last-child { border-bottom:none; padding-bottom:2px; }
.signals li strong { font-family:var(--serif); font-size:1.02rem; }
.note { background:var(--warn-soft); border:1px solid rgba(138,90,9,.3); border-left:3px solid var(--warn); border-radius:2px;
  padding:10px 14px; margin:8px 0; font-size:.86rem; color:var(--warn); }
.q { border-left:2px solid var(--accent); padding-left:11px; color:var(--muted); font-family:var(--serif); font-style:italic; margin:8px 0; }
details { margin-top:10px; } summary { cursor:pointer; color:var(--muted); font-family:var(--mono); font-size:.68rem; text-transform:uppercase; letter-spacing:.08em; }
details ul { padding-left:18px; font-size:.88rem; }
footer { margin-top:36px; padding-top:14px; border-top:1px solid var(--ink); color:var(--faint); font-family:var(--mono); font-size:.66rem; line-height:1.6; }
@media (max-width:640px) {
  body { font-size:15px; }
  .wrap { padding:14px 12px 44px; }
  header.top { flex-direction:column; align-items:flex-start; gap:8px; }
  .trace { display:none; }
  .stats { grid-template-columns:repeat(2,1fr); }
  .stat:nth-child(odd) { border-left:0; }
  .stat:nth-child(n+3) { border-top:1px solid var(--rule); }
  .scores { grid-template-columns:1fr; }
  .card { padding:14px; }
  h1 { font-size:1.4rem; }
  h2 { font-size:1.15rem; }
  .score-row span:first-child { width:88px; }
}
@media print { body { background:#fff; color:#111; } .card,.stat,.critic,.note { background:#fff; border-color:#bbb; box-shadow:none; }
  header.top { border-color:#111; } .trace { display:none; } a { color:#111; } }
"""


def _html_link(url: str, text: str, css_class: str = "") -> str:
    safe = safe_http_url(url)
    label = _e(text)
    if not safe:
        return label
    cls = f' class="{css_class}"' if css_class else ""
    return f'<a{cls} href="{_e(safe)}" target="_blank" rel="noopener noreferrer">{label}</a>'


def render_html(ctx: dict[str, Any]) -> str:
    industry = ctx.get("industry", "")
    signals = ctx.get("signals", [])
    predictions = ctx.get("predictions", [])
    ideas = ctx.get("ideas", [])
    top_ideas = sorted([i for i in ideas if i.get("status") == "top"], key=lambda x: x.get("rank") or 999)
    survivors = [i for i in ideas if i.get("verdict") == "keep"]
    cut = [i for i in ideas if i.get("verdict") == "drop"]
    unreviewed = [i for i in ideas if i.get("verdict") not in ("keep", "drop")]
    usage = ctx.get("usage", {})
    notes = ctx.get("notes") or []

    parts: list[str] = []
    parts.append("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>")
    parts.append("<meta name='viewport' content='width=device-width, initial-scale=1'>")
    parts.append(f"<title>AI Think Tank — {_safe(industry)}</title>")
    parts.append(f"<style>{HTML_CSS}</style></head><body><div class='wrap'>")

    parts.append("<header class='top'><div class='top-copy'>")
    parts.append("<div class='kicker'>AI THINK TANK / FIELD REPORT</div>")
    parts.append(f"<h1>AI Think Tank — {_safe(industry)}</h1>")
    parts.append(f"<div class='sub'>Run <code>{_e(ctx.get('run_id', ''))}</code> · {_e(str(ctx.get('started_at', '')).replace('T', ' '))}</div>")
    parts.append("<div class='meta'>")
    parts.append(f"<span class='badge {_badge_class(ctx.get('status', ''))}'>{_e(_status_label(ctx.get('status', '')))}</span>")
    parts.append(f"<span>{usage.get('calls', 0)} model calls</span>")
    parts.append(f"<span>{int(usage.get('tokens', 0) or 0):,} tokens</span>")
    if usage.get("cost_estimate"):
        parts.append(f"<span>est. ${usage.get('cost_estimate', 0):.4f}</span>")
    parts.append("</div></div>")
    parts.append(
        "<svg class='trace' viewBox='0 0 204 62' aria-hidden='true'>"
        "<path d='M4 46h38l14-14h34l12-18h46l10 10h42'/>"
        "<path d='M4 56h82l12-12h40l8-8h54'/>"
        "<circle cx='4' cy='46' r='3'/><circle cx='56' cy='32' r='3'/>"
        "<circle cx='110' cy='14' r='3' class='hot'/><circle cx='200' cy='24' r='3'/>"
        "</svg>"
    )
    parts.append("</header>")

    if notes:
        for note in notes:
            parts.append(f"<div class='note'>{_e(note)}</div>")

    parts.append("<div class='stats'>")
    for value, label in ((len(signals), "Signals"), (len(predictions), "Predictions"),
                         (len(ideas), "Ideas reviewed"), (len(top_ideas), "Top picks")):
        parts.append(f"<div class='stat'><b>{value}</b><span>{label}</span></div>")
    parts.append("</div>")

    if ctx.get("wildcard_trend"):
        parts.append("<section class='card'><h2 style='margin:0 0 10px;border:0;padding:0'>Wildcard lens</h2>")
        parts.append(f"<p style='margin:8px 0 0'>{_safe(ctx.get('wildcard_trend'))}</p></section>")

    parts.append(f"<h2>Top {len(top_ideas)} ideas</h2>")
    if not top_ideas:
        if survivors:
            parts.append("<div class='card'><p class='small'>Ideas passed the critic but were not ranked — the run stopped before judging. See the notes above.</p></div>")
        else:
            parts.append("<div class='card'><p class='small'>No ideas survived this run. Check the run notes and the cut list below.</p></div>")
    for idea in top_ideas:
        persona = PERSONA_LABELS.get(str(idea.get("persona", "")).lower(), str(idea.get("persona", "")))
        scores = idea.get("scores") or {}
        critic = idea.get("critic") or {}
        parts.append("<article class='card idea'>")
        parts.append("<div class='row'>")
        parts.append(f"<h3><span class='rank'>#{_e(idea.get('rank') or '?')}</span>{_safe(idea.get('title', 'Untitled'))}</h3>")
        parts.append(f"<span class='score-pill'>{float(idea.get('total_score') or 0):.1f}/10</span>")
        parts.append("</div>")
        parts.append(f"<div class='row small'><span class='badge neutral'>{_e(persona)}</span>")
        if idea.get("verdict"):
            parts.append(f"<span class='badge {_badge_class(idea.get('verdict', ''))}'>{_e(_status_label(idea.get('verdict', '')))}</span>")
        parts.append("</div>")

        for label, key in (("Problem", "problem"), ("Who has it", "who_has_it"),
                           ("Solution", "solution"), ("Software angle", "software_angle"),
                           ("Why now", "why_now")):
            if idea.get(key):
                parts.append(f"<div class='field'><b>{_e(label)}</b>{_safe(idea.get(key))}</div>")

        parts.append("<div class='scores'>")
        for key in SCORE_KEYS:
            val = _score_value(scores, key)
            parts.append(
                f"<div class='score-row'><span>{_e(SCORE_LABELS[key])}</span>"
                f"<div class='bar'><i style='width:{val * 10:.0f}%'></i></div><b>{val:.1f}</b></div>"
            )
        parts.append("</div>")
        if idea.get("rationale"):
            parts.append(f"<p class='small'><em>Judge:</em> {_safe(idea.get('rationale'))}</p>")

        evidence = idea.get("evidence") or []
        if evidence:
            parts.append("<details open><summary>Evidence</summary><ul>")
            for ev in evidence:
                parts.append(f"<li>{_html_link(ev.get('url', ''), ev.get('title') or ev.get('url', ''))}</li>")
            parts.append("</ul></details>")

        parts.append("<div class='critic'><div class='row'>")
        parts.append("<strong style='font-size:.9rem'>Critic notes</strong>")
        parts.append(f"<span class='badge {_badge_class(critic.get('verdict', 'keep'))}'>{_e(_status_label(critic.get('verdict', 'keep')))}</span>")
        parts.append(f"<span class='badge neutral'>competition: {_safe(critic.get('competition_level', 'unknown'))}</span>")
        parts.append("</div>")
        reasons = critic.get("failure_reasons") or []
        if reasons:
            parts.append("<div class='small' style='margin-top:8px'>Risks raised:</div><ul>")
            for reason in reasons:
                parts.append(f"<li>{_safe(reason)}</li>")
            parts.append("</ul>")
        competitors = critic.get("competitors") or []
        if competitors:
            parts.append("<div class='small' style='margin-top:8px'>Competitors found:</div><ul>")
            for comp in competitors:
                note = f" — {_safe(comp.get('note'))}" if comp.get("note") else ""
                parts.append(f"<li>{_html_link(comp.get('url', ''), comp.get('name') or comp.get('url', 'competitor'))}{note}</li>")
            parts.append("</ul>")
        else:
            parts.append("<div class='small' style='margin-top:8px'>Competitors found: none in the critic's search results.</div>")
        if critic.get("notes"):
            parts.append(f"<p class='small' style='margin:8px 0 0'>{_safe(critic.get('notes'))}</p>")
        parts.append("</div></article>")

    parts.append("<h2>Predictions</h2>")
    if not predictions:
        parts.append("<div class='card'><p class='small'>No predictions were logged.</p></div>")
    for pred in predictions:
        pct = _confidence_pct(pred.get("confidence"))
        parts.append("<article class='card'>")
        parts.append(f"<h3>{_safe(pred.get('id', ''))} — {_safe(pred.get('what_breaks', ''))}</h3>")
        parts.append(f"<div class='field'><b>Who it hits</b>{_safe(pred.get('who_it_hits', ''))}</div>")
        parts.append(
            f"<div class='row small' style='gap:14px'><span><b>Horizon:</b> {_safe(pred.get('horizon', ''))}</span>"
            f"<span><b>Check back:</b> {_safe(pred.get('check_back_date', ''))}</span>"
            f"<span><b>Confidence:</b> {pct}%</span></div>"
        )
        parts.append(f"<div class='bar' style='margin:8px 0'><i style='width:{pct}%'></i></div>")
        if pred.get("reasoning"):
            parts.append(f"<p class='small'>{_safe(pred.get('reasoning'))}</p>")
        evidence = pred.get("evidence") or []
        if evidence:
            parts.append("<div class='small'>Evidence: " + ", ".join(
                _html_link(ev.get("url", ""), ev.get("title") or ev.get("url", "")) for ev in evidence
            ) + "</div>")
        parts.append("</article>")

    parts.append("<h2>Signals</h2>")
    if not signals:
        parts.append("<div class='card'><p class='small'>No signals were extracted.</p></div>")
    else:
        parts.append("<div class='card'><ul class='signals'>")
        for signal in signals:
            parts.append("<li>")
            parts.append("<div class='row' style='gap:6px'>")
            parts.append(f"<span class='badge {_badge_class(signal.get('kind', ''))}'>{_e(_status_label(signal.get('kind', '')) or signal.get('kind', ''))}</span>")
            parts.append(f"<span class='badge neutral'>{_safe(signal.get('category', ''))}</span>")
            parts.append(f"<strong>{_safe(signal.get('title', ''))}</strong>")
            parts.append("</div>")
            parts.append(f"<div style='margin-top:4px'>{_safe(signal.get('summary', ''))}</div>")
            if signal.get("quote"):
                parts.append(f"<div class='q'>{_safe(signal.get('quote'))}</div>")
            parts.append(
                f"<div class='small'>{_safe(signal.get('id', ''))} · {_safe(signal.get('date', 'unknown'))} · "
                + _html_link(signal.get("source_url", ""), signal.get("source_title") or signal.get("source_url", "source"))
                + "</div>"
            )
            parts.append("</li>")
        parts.append("</ul></div>")

    if cut:
        parts.append("<h2>Ideas cut by the critic</h2><div class='card'><ul>")
        for idea in cut:
            critic = idea.get("critic") or {}
            reasons = "; ".join(str(r) for r in (critic.get("failure_reasons") or [])) or critic.get("notes") or "rejected"
            comps = ", ".join(
                _html_link(c.get("url", ""), c.get("name") or c.get("url", "competitor"))
                for c in (critic.get("competitors") or [])
            )
            parts.append(
                f"<li><strong>{_safe(idea.get('title', ''))}</strong> "
                f"<span class='small'>({_safe(idea.get('persona', ''))})</span> — {_safe(reasons)}"
                + (f" — competitors: {comps}" if comps else "") + "</li>"
            )
        parts.append("</ul></div>")

    if unreviewed:
        parts.append("<h2>Ideas not yet reviewed</h2><div class='card'><ul>")
        for idea in unreviewed:
            parts.append(
                f"<li><strong>{_safe(idea.get('title', ''))}</strong> "
                f"<span class='small'>({_safe(idea.get('persona', ''))})</span> — {_safe(idea.get('problem', ''))}</li>"
            )
        parts.append("</ul></div>")

    sources = ctx.get("sources", [])
    if sources:
        parts.append("<h2>Sources</h2><div class='card'><ul>")
        for src in sources:
            status = "fetched" if src.get("fetched") else (src.get("error") or "not fetched")
            parts.append(
                f"<li><strong>{_safe(src.get('id', ''))}</strong> "
                f"{_html_link(src.get('url', ''), src.get('title') or src.get('url', ''))} "
                f"<span class='small'>— {_safe(status)}</span></li>"
            )
        parts.append("</ul></div>")

    parts.append("<h2>Run details</h2><div class='card'><ul class='small'>")
    for role, route in (ctx.get("models") or {}).items():
        parts.append(f"<li><strong>{_safe(role)}:</strong> {_safe(route.get('provider', ''))} / {_safe(route.get('model', ''))}</li>")
    for note in notes:
        parts.append(f"<li>{_safe(note)}</li>")
    parts.append("</ul></div>")

    parts.append("<footer>Generated by AI Think Tank (local-first). Every claim links to its source; verify before acting.</footer>")
    parts.append("</div></body></html>")
    return "".join(parts)


def render_ask(ctx: dict[str, Any]) -> tuple[str, str]:
    """An Ask (thinktank/ask.py) as (Markdown, HTML): the answer first, then the ideas, then how it got there."""
    frame, answer = ctx.get("frame") or {}, ctx.get("answer") or {}
    names = {c["key"]: c["name"] for c in frame.get("criteria") or []}
    top = sorted((i for i in ctx.get("ideas") or [] if i.get("status") in ("top", "survivor")), key=lambda i: i.get("rank") or 999)
    cut = [i for i in ctx.get("ideas") or [] if i.get("status") == "cut"]
    blocks: list[tuple[str, Any]] = [("h1", frame.get("title") or ctx.get("industry") or "Ask"), ("quote", ctx.get("question") or "")]
    blocks += [("note", n) for n in ctx.get("notes") or []]
    if answer:
        blocks += [("h2", "What the think tank would do"), ("p", answer.get("answer"))]
        for label, key in (("First, second, third", "next"), ("The obvious things that are still right", "basics"), ("Avoid", "avoid"), ("Find out, because it would change this", "find_out")):
            if answer.get(key):
                blocks += [("h3", label), ("ol" if key == "next" else "ul", answer[key])]
        if answer.get("plan_b"):
            blocks += [("h3", "If that fails"), ("p", answer["plan_b"])]
        if answer.get("sure"):
            blocks.append(("p", f"How sure: {answer['sure']}. {answer.get('sure_why') or ''}"))
    if top:
        blocks.append(("h2", "The answers"))
    for idea in top:
        d, critic = idea.get("details") or {}, idea.get("critic") or {}
        score = f" ({idea['total_score']:.1f}/10)" if isinstance(idea.get("total_score"), (int, float)) else ""
        blocks += [("h3", f"{idea.get('rank') or ''}. {idea.get('title')}{score}"), ("p", idea.get("solution"))]
        if idea.get("problem"):
            blocks.append(("p", f"Why it works: {idea['problem']}"))
        if d.get("steps"):
            blocks.append(("ol", d["steps"]))
        rows = [f"{label}: {value}" for label, value in (("Biggest risk", d.get("risk")), ("Drop it if", d.get("stop_if")), ("The critic", critic.get("notes")),
                                                         ("Exists already, from memory", critic.get("exists")), ("Check first", "; ".join(d.get("check") or []))) if value]
        if idea.get("scores"):
            rows.append("Scores: " + ", ".join(f"{names.get(k, k)} {v:g}" for k, v in idea["scores"].items()) + (" (the two looks disagreed)" if d.get("split") else ""))
        blocks.append(("ul", rows))
    if cut:
        blocks += [("h2", "Cut by the critic"), ("ul", [f"{i.get('title')}: {(i.get('critic') or {}).get('breaks') or (i.get('critic') or {}).get('notes') or ''}" for i in cut])]
    blocks.append(("h2", "How it got there"))
    how = [f"Goal: {frame.get('goal') or '-'}", f"Winning: {frame.get('winning') or '-'}"]
    how += [f"{label}: {'; '.join(frame[key])}" for label, key in (("Limits", "limits"), ("Going for you", "strengths"), ("Taken for granted", "assumptions"), ("Set aside as obvious", "obvious"), ("Not known", "unknowns")) if frame.get(key)]
    how.append("Searches you approved: " + ("; ".join(ctx.get("searches") or []) or "none, so nothing left this computer"))
    if ctx.get("read"):
        how.append("Read on this computer: " + "; ".join(ctx["read"]))
    blocks.append(("ul", how))
    if ctx.get("facts"):
        blocks += [("h3", "Facts from the web"), ("ul", [f"{x['fact']} ({x.get('url') or ''})" for x in ctx["facts"]])]

    md: list[str] = []
    html = ["<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'>",
            f"<title>{_safe(frame.get('title') or 'Ask')}</title><style>{HTML_CSS}</style></head><body><div class='wrap'>"]
    for kind, value in blocks:
        if not value:
            continue
        if kind in ("h1", "h2", "h3"):
            md += [f"{'#' * int(kind[1])} {_md(value)}", ""]
            html.append(f"<{kind}>{_safe(value)}</{kind}>")
        elif kind in ("ul", "ol"):
            md += [f"{'-' if kind == 'ul' else str(n) + '.'} {_md(x)}" for n, x in enumerate(value, start=1)] + [""]
            html.append(f"<{kind}>" + "".join(f"<li>{_safe(x)}</li>" for x in value) + f"</{kind}>")
        elif kind == "quote":
            md += [f"> {_md(line)}" for line in str(value).splitlines()] + [""]
            html.append(f"<div class='card'>{'<br>'.join(_safe(line) for line in str(value).splitlines())}</div>")
        else:
            md += [_md(value), ""]
            html.append(f"<div class='note'>{_safe(value)}</div>" if kind == "note" else f"<p>{_safe(value)}</p>")
    html.append("</div></body></html>")
    return "\n".join(md).rstrip() + "\n", "".join(html)
