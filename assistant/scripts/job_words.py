"""Reads "start a coding job called weather-app in my projects folder: a page that shows the forecast" (server/job_ask.py, and both
Repls). Plain code, no model: her model, with earlier replies that only claimed to have done things, tends to say "Started!" and start
nothing. Only the owner's own message is read, and only when it begins with the request; "how do I start a coding job" isn't one.

read(text) -> None, or {"name", "place", "place_kind", "agent", "task", "sure"}; missing parts are "". `sure`: the words can only mean a
coding job, so asking for a missing part is right. Without it ("start a project ..."), name and place both have to be there.
Standard library only.
"""
from __future__ import annotations

import re

_POLITE = (r"^\s*(?:(?:hey|hi|hello|ok|okay|yo|alright)[,!.\s]+)?(?:cerys[,!.:\s]+)?"
           r"(?:(?:please|now|then|can you|could you|would you|will you|i want you to|i need you to|i'd like you to|i would like you to|go ahead and|let's|"
           r"also)[,\s]+)*")
_AGENT = r"claude code|claude|open ?code|cerys"
START = re.compile(_POLITE + r"(?:start|create|kick off|launch|run|begin|make|set up|spin up|fire up|open)\s+(?:me\s+|up\s+)?(?:(?:a|an|another|the|one)\s+)?"
                   rf"(?:(?:new|quick|small)\s+)*(?:(?P<agent>{_AGENT})\s+)?(?P<what>cod(?:ing|e)\s+(?:job|task|project|session)|job|project)\b(?!\s+(?:logs?|status|list)\b)", re.I)
_QUOTED = r"\"([^\"\n]+)\"|“([^”\n]+)”|‘([^’\n]+)’|'([^'\n]+)'|`([^`\n]+)`"
# Where a name or a place stops.
_JOIN = r"using|with|that|which|to|for|where|and|so|then|it|please"
_STOP = r"[,;:!?\n]|\.(?=\s|$)|\s[-–—]\s"
NAME = re.compile(rf"\b(?:and\s+)?(?:called|named|titled|by the name of|with the name(?:\s+of)?|call it|name it|name(?:\s+is|\s*[:=]))\s*(?:{_QUOTED}|(.+?)(?=\s+(?:in|on|at|under|inside|into|located|{_JOIN})\b|{_STOP}|$))", re.I)
PLACE = re.compile(rf"\b(?:and\s+)?(?:(?:put|save|place|keep)\s+it\s+)?(?:located\s+)?(?:in|on|at|under|inside|into|location(?:\s+is|\s*[:=])|folder\s*[:=]|path\s*[:=])\s+(?:{_QUOTED}|(.+?)(?=\s+(?:{_JOIN})\b|{_STOP}|$))", re.I)
AGENT = re.compile(rf"\b(?:and\s+)?(?:with|using|use|by|via)\s+(?P<agent>{_AGENT}|yourself|you)\b(?:\s+(?:for it|on it|as the agent))?", re.I)
_FOLDER = re.compile(r"\s+(?:folder|directory|dir|repo|repository)$", re.I)
_LEAD = re.compile(r"^(?:my|the|a|an|our|your|this)\s+", re.I)
CANCEL = re.compile(r"^\s*(?:no|nope|cancel|stop|never ?mind|forget it|leave it|don'?t)\b", re.I)
_AGENTS = {"claude code": "claude", "claude": "claude", "opencode": "opencode", "open code": "opencode", "cerys": "cerys", "you": "cerys", "yourself": "cerys"}


def _first(m: re.Match) -> tuple[str, bool]:
    """(the text, whether it was in quotes)"""
    groups = [g for g in m.groups()]
    for g in groups[:5]:
        if g:
            return g.strip(), True
    return (groups[5] or "").strip(), False


def slug(name: str) -> str:
    """"Weather App!" -> "weather-app": a project's name, and the name of its new folder."""
    s = re.sub(r"[^a-z0-9]+", "-", name.lower().replace("'", "")).strip("-")
    return s[:40].strip("-")


def clean_place(text: str) -> tuple[str, str]:
    """(place, kind): "path" when it is written as one, "folder" when it is called a folder or repo, else "words"."""
    text = text.strip().rstrip(".,;:!?")
    if re.match(r"^(?:~|/|\./)", text) or "/" in text:
        return _FOLDER.sub("", _LEAD.sub("", text)), "path"
    words = _LEAD.sub("", text)
    short = _FOLDER.sub("", words)
    return short, "folder" if short != words else "words"


def _place(rest: str, known) -> tuple[str, str, tuple[int, int]] | None:
    """The first "in ..." that is a place: a path, something in quotes, or words `known` recognises. If none is, one that is called a
    folder or repo ("in the shed folder"), so that it can be asked about."""
    maybe = None
    for m in PLACE.finditer(rest):
        text, quoted = _first(m)
        if not text:
            continue
        place, kind = clean_place(text)
        if not place:
            continue
        if quoted or kind == "path" or known(place):
            return place, "path" if quoted and "/" in place else kind, m.span()
        if kind == "folder" and maybe is None:
            maybe = (place, kind, m.span())
    return maybe


def _task(text: str) -> str:
    """What is left once the name, the place and the agent are taken out."""
    text = re.sub(r"\s+", " ", text).strip()
    while True:
        short = re.sub(r"^(?:[.,;:!?–—-]+|(?:and|to|that|which|for|where|so|then|please|it(?: should| needs to| has to| must)?|have it|i want it to|make it so)\b)\s*", "", text, flags=re.I)
        if short == text:
            break
        text = short
    return text if len(re.findall(r"\w+", text)) >= 2 else ""


def read(text: str, known=lambda _place: False) -> dict | None:
    m = START.match(text or "")
    if not m:
        return None
    rest, sure = text[m.end():], not re.fullmatch(r"job|project", m["what"], re.I)
    out = {"name": "", "place": "", "place_kind": "", "agent": _AGENTS.get(re.sub(r"\s+", " ", (m["agent"] or "").lower()), ""), "task": "", "sure": sure}
    spans = []
    if n := NAME.search(rest):
        out["name"] = _first(n)[0].rstrip(".,;:!?")[:60]
        spans.append(n.span())
        rest = rest[:n.start()] + " " * (n.end() - n.start()) + rest[n.end():]
    if a := AGENT.search(rest):
        out["agent"] = out["agent"] or _AGENTS[re.sub(r"\s+", " ", a["agent"].lower())]
        rest = rest[:a.start()] + " " * (a.end() - a.start()) + rest[a.end():]
    if found := _place(rest, known):
        out["place"], out["place_kind"], (i, j) = found
        rest = rest[:i] + " " * (j - i) + rest[j:]
    if not slug(out["name"]):
        out["name"] = ""
    out["task"] = _task(rest)
    if not sure and not (out["name"] and out["place"]):
        return None
    return out


def answer(text: str, draft: dict, missing: list[str], known=lambda _place: False) -> dict | None:
    """The owner's reply to "what should it be called, and where?", filled into the draft. None: it wasn't an answer to that."""
    text, new = (text or "").strip(), dict(draft)
    if len(text) > 2000:
        return None
    if missing == ["task"]:
        return {**new, "task": text} if text else None
    rest = " " + text
    if "name" in missing and (n := NAME.search(rest)):
        new["name"] = _first(n)[0].rstrip(".,;:!?")[:60]
        rest = rest[:n.start()] + " " + rest[n.end():]
    if "place" in missing and (found := _place(rest, known)):
        new["place"], new["place_kind"], (i, j) = found
        rest = rest[:i] + " " + rest[j:]
    rest = re.sub(r"\s+", " ", rest).strip(" .,;:!?")
    left = [k for k in missing if not new.get(k)]
    if left and rest:
        words = len(rest.split())
        if left == ["name"] and words <= 6:
            new["name"] = rest
        elif left == ["place"] and words <= 6:
            place, kind = clean_place(rest)
            if kind != "words" or known(place):
                new["place"], new["place_kind"] = place, kind
        elif left == ["name", "place"] and "," in rest:
            name, _, where = rest.partition(",")
            place, kind = clean_place(where)
            if len(name.split()) <= 6 and (kind != "words" or known(place)):
                new["name"], new["place"], new["place_kind"] = name.strip(), place, kind
    return new if new != draft and slug(new["name"] or "x") else None
