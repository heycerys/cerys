"""The Council's seats and records, without any model code (standard library only).

Shared by the council engine (council.py) and by Cerys Desktop's Think Tank tab, which reads the think-tank in place and runs
councils as `run.py council --events`. Nothing here calls a model or touches the network.
"""

from __future__ import annotations

from typing import Any

from .config import seat_route

SEATS: dict[str, dict[str, str]] = {
    "champion": {"label": "Champion", "form": "core", "role": "inventor", "duty": "makes the best case"},
    "advocate": {"label": "Devil's Advocate", "form": "portal", "role": "critic", "duty": "attacks it"},
    "pragmatist": {"label": "Pragmatist", "form": "lattice", "role": "forecaster", "duty": "costs it out"},
    "scribe": {"label": "Scribe", "form": "rings", "role": "judge", "duty": "chairs and delivers the verdict"},
}
CHAIR = "scribe"
VERDICTS = ("adopt", "amend", "kill")
VERDICT_LABELS = {"adopt": "Adopt", "amend": "Adopt with changes", "kill": "Kill"}
STATUSES = ("running", "completed", "adjourned", "stopped", "partial", "failed")
COMMANDS = ("gavel", "address", "resume", "adjourn", "stop")


def seat_keys(pragmatist: bool) -> list[str]:
    """Three seats to start, four at most."""
    return ["champion", "advocate"] + (["pragmatist"] if pragmatist else []) + [CHAIR]


def seats_info(config: dict[str, Any], seats: list[str]) -> list[dict[str, Any]]:
    return [{"key": s, "label": SEATS[s]["label"], "form": SEATS[s]["form"], "duty": SEATS[s]["duty"],
             "role": SEATS[s]["role"], **seat_route(config, s)} for s in seats]


def seat_warning(routes: list[dict[str, Any]]) -> str:
    """A nudge when every seat is the same model (Cerys's brain is one model): they differ only by brief and heat."""
    if len({(r["provider"], r["model"]) for r in routes}) > 1:
        return ""
    return ("Every seat runs on the same model, so only their briefs and temperatures keep them apart. For a sharper "
            "argument, give the Devil's Advocate (or the Scribe) a different model in the council settings.")


def transcript_markdown(detail: dict[str, Any]) -> str:
    """A saved council as Markdown: the motion, every line in order, and the verdict (for keeping or sharing)."""
    def label(speaker: str) -> str:
        return "You" if speaker == "owner" else SEATS.get(speaker, {}).get("label", speaker)

    out = [f"# Council: {detail.get('motion') or 'Untitled motion'}", ""]
    meta = [f"Convened {detail.get('started_at') or ''}", f"status: {detail.get('status') or ''}",
            f"{detail.get('rounds') or 0} round(s)", f"{detail.get('calls') or 0} model calls",
            f"{detail.get('tokens') or 0} tokens"]
    out += ["_" + " · ".join(meta) + "_", ""]
    seats = detail.get("seats") or []
    if seats:
        out.append("Seats: " + "; ".join(f"{s.get('label')} ({s.get('provider')}/{s.get('model')}, "
                                         f"temperature {s.get('temperature')})" for s in seats))
        out.append("")
    if detail.get("brief"):
        out += ["## The motion", "", *[f"> {ln}" if ln else ">" for ln in str(detail["brief"]).splitlines()], ""]
    out += ["## The argument", ""]
    phase = None
    for line in detail.get("lines") or []:
        key = (line.get("phase"), line.get("round"))
        if key != phase and line.get("phase") not in ("convene", "floor"):
            phase = key
            title = {"opening": "Opening statements", "closing": "Closing statements", "verdict": "Verdict"}.get(
                line.get("phase"), f"Rebuttal, round {line.get('round')}" if line.get("phase") == "rebuttal" else "")
            if title:
                out += [f"### {title}", ""]
        tags = []
        if line.get("kind") == "chair":
            tags.append("chairing")
        if line.get("cut_in"):
            tags.append("cuts in")
        if line.get("answering_owner"):
            tags.append("answers you")
        if line.get("speaker") == "owner":
            tags.append("to everyone" if line.get("addressed") in ("", "all")
                        else f"to the {label(line.get('addressed') or '')}")
        tail = " _(cut off by the gavel)_" if line.get("interrupted") else ""
        out.append(f"**{label(line.get('speaker') or '')}**{' (' + ', '.join(tags) + ')' if tags else ''}: "
                   f"{line.get('text') or ''}{tail}")
        out.append("")
    verdict = detail.get("verdict_detail")
    if isinstance(verdict, dict) and verdict.get("verdict"):
        out += ["## Verdict", "", f"**{VERDICT_LABELS.get(verdict['verdict'], verdict['verdict'])}**: "
                                  f"{verdict.get('headline') or ''}", ""]
        if verdict.get("reasoning"):
            out += [verdict["reasoning"], ""]
        for change in verdict.get("changes") or []:
            out.append(f"- {change}")
        if verdict.get("changes"):
            out.append("")
        for key, title in (("strongest_for", "Strongest point for"), ("strongest_against", "Strongest point against")):
            item = verdict.get(key) or {}
            if item.get("point"):
                out += [f"- {title} ({label(item.get('seat') or '')}): {item['point']}"]
        if verdict.get("pragmatist"):
            out.append(f"- The Pragmatist's bottom line: {verdict['pragmatist']}")
        if verdict.get("passed_because"):
            out.append(f"- Why we passed: {verdict['passed_because']}")
        out.append("")
    for note in detail.get("notes") or []:
        out.append(f"_Note: {note}_")
    return "\n".join(out).rstrip() + "\n"
