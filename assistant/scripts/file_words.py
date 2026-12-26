"""Reads "make me a csv file with my books" (server/llm.py, and both Repls). Plain code, no model: her model sometimes only says that it made a file.
When the owner plainly asks for one, the app makes it from what she writes, so there is always a file when she says so.

read(text) -> None, or {"name", "hint"}: what the file is called, and what kind of text belongs in it. Only the owner's own message is read, only when it
begins with the request, and only for a new file to take along: one that should go somewhere on a computer ("in ~/projects", "in my notes folder") is
ordinary work for her tools. Standard library only.
"""
from __future__ import annotations

import re

_POLITE = (r"^\s*(?:(?:hey|hi|hello|ok|okay|yo|alright)[,!.\s]+)?(?:cerys[,!.:\s]+)?"
           r"(?:(?:please|now|then|can you|could you|would you|will you|i want you to|i need you to|i'd like you to|i would like you to|go ahead and|just|"
           r"also)[,\s]+)*")
_KIND = {"csv": "csv", "spreadsheet": "csv", "json": "json", "yaml": "yaml", "yml": "yaml", "toml": "toml", "html": "html", "svg": "svg", "xml": "xml", "sql": "sql", "markdown": "md", "md": "md",
         "text": "txt", "txt": "txt", "plain text": "txt", "python": "py", "py": "py", "shell": "sh", "bash": "sh", "javascript": "js", "js": "js", "css": "css", "ics": "ics", "calendar": "ics",
         "vcf": "vcf", "contact": "vcf", "tsv": "tsv", "config": "conf", "latex": "tex"}
_WORDS = "|".join(sorted(map(re.escape, _KIND), key=len, reverse=True))
_FILE = rf"(?:(?P<kind>{_WORDS})(?:\s+(?:text\s+)?(?:file|attachment))?|file|attachment|download)"
_ALONE = r"csv|spreadsheet|tsv|ics|vcf"                     # these are files even without the word
ASK = re.compile(_POLITE + r"(?:make|create|write|generate|prepare|build|give|send|export|put|turn|save|convert)\b(?P<rest>.*)", re.I | re.S)
NEW = re.compile(rf"^\s*(?:me|us)?\s*(?:up\s+)?(?:a|an|one|another)\s+(?:(?:new|short|small|little|quick|simple|downloadable|nice|plain|single|long|complete)\s+)*(?:(?P<named>[\w-]+\.[a-z0-9]{{1,8}})\s+)?{_FILE}(?!\w|\s+(?:name|names|size|system|manager|server|format|path|type|cabinet)\b)", re.I)
AS = re.compile(rf"\b(?:as|into|in|to)\s+(?:a|an|one)?\s*(?:(?:new|single|downloadable)\s+)?{_FILE}(?=\s*(?:$|[.,;:!?\n]|please|for me|so|that|i can|called|named|with))", re.I)
_QUOTED = r"\"([^\"\n]+)\"|“([^”\n]+)”|'([^'\n]+)'|`([^`\n]+)`"
NAME = re.compile(rf"\b(?:called|named|titled|call it|name it|with the name)\s+(?:{_QUOTED}|([^\s,;:!?]+(?:\s+(?!with|that|which|and|for|where|containing|of|about|in|on|to|so|please)[^\s,;:!?.]+){{0,3}}))", re.I)
PLAIN_NAME = re.compile(r"(?<![\w/~.@])([\w-]+(?:\.[\w-]+)*\.(?:md|txt|csv|tsv|json|ya?ml|toml|html|svg|xml|sql|py|sh|js|ts|css|ics|vcf|conf|ini|tex|c|cpp|rs|go|java|rb|lua|nim|nix))\b", re.I)
# Somewhere on a computer: that is write_file, a job or her hands, not something to take along.
PLACE = re.compile(r"(?:\b(?:in|into|to|on|at|under|inside)\s+(?:~|/\w|\./|(?:my|the|our|your|this|that)\s+(?:[\w.-]+\s+){0,3}(?:folder|directory|repo|repository|project|projects|desktop|laptop|workstation|computer|pc|notes|vault|planner|calendar|documents|downloads|home)\b))|~/|\bhost\b", re.I)
ABOUT = re.compile(r"\b(?:with|of|about|containing|listing|for|from|on)\s+(.+)", re.I | re.S)
_SKIP = frozenset("a an the my me i we our your you of for with and or to in on at that this it is are be as so please all some every each list lists file files containing about from can take what which name them "
                  "into download attachment sentence word line saying says write want need short quick small little simple nice new good".split())
HINT = {"csv": "CSV: one header line, then one line per row, commas between the values, quotes around a value that has a comma in it", "tsv": "tab-separated values with one header line", "md": "Markdown",
        "txt": "plain text without Markdown symbols", "json": "valid JSON", "ics": "an iCalendar file (BEGIN:VCALENDAR ... END:VCALENDAR)", "vcf": "a vCard (BEGIN:VCARD ... END:VCARD)", "svg": "one complete SVG"}


# In her Repls a file normally goes into the project at hand, so there they have to say that they want to take it along.
ALONG = re.compile(r"\battachment\b|\bdownload(?:able)?\b|\btake\b.{0,12}\b(?:with me|along)\b|\bi can (?:take|save|send|share|download)\b", re.I)


def read(text: str, along: bool = False) -> dict | None:
    text = text or ""
    if along and not ALONG.search(text):
        return None
    m = ASK.match(text)
    if not m or len(text) > 6000:
        return None
    rest = m["rest"]
    first = re.split(r"\n", rest, maxsplit=1)[0][:400]
    hit = NEW.match(rest) or AS.search(first)
    if not hit or PLACE.search(first):
        return None
    said = re.sub(r"\s+", " ", (hit["kind"] or "").lower())
    if said and not re.search(r"file|attachment|download", hit[0], re.I) and not re.fullmatch(_ALONE, said):
        return None                                           # "write me a python function", "make a json object": an answer, not a file
    end = _KIND.get(said, "")
    name = ""
    if n := NAME.search(rest):
        name = next(g for g in n.groups() if g).strip().rstrip(".,;:!?")
    elif p := (hit.groupdict().get("named") or (PLAIN_NAME.search(first) or [None, ""])[1]):
        name = p
    if not name:
        if hit.re is NEW:                                     # "a file with ten dinner ideas": what it is about
            about = ABOUT.search(rest[hit.end():])
            about, skip = about[1] if about else "", _SKIP
        else:                                                 # "a packing list for the mountains, as a file": what it is
            about, skip = first[:hit.start()], _SKIP - {"list", "lists"}
        words = [w for w in re.findall(r"[a-z0-9]+", re.split(r"[.!?\n](?:\s|$)", about)[0].lower().replace("'", "")) if w not in skip]
        name = "-".join(words[:4])[:40].strip("-") or "from-cerys"
    if not re.search(r"\.[a-z0-9]{1,8}$", name, re.I):
        name = f"{name}.{end or 'txt'}"
    end = name.rsplit(".", 1)[1].lower()
    return {"name": name, "hint": HINT.get(end, f"the complete .{end} file, ready to use")}


_BLOCK = re.compile(r"^[ \t]*(`{3,}|~{3,})([^\n`]*)\n(.*?)^[ \t]*\1[ \t]*$\n?", re.S | re.M)


def split(answer: str, name: str) -> tuple[str, str]:
    """(what goes into the file, what she said around it). She was asked for the file alone, but models like to add a code fence and a sentence."""
    answer = (answer or "").strip("\n")
    end = name.rsplit(".", 1)[-1].lower()
    found = list(_BLOCK.finditer(answer + "\n"))
    if found:
        block = max(found, key=lambda b: len(b[3]))
        outside = (answer[:block.start()] + "\n" + answer[block.end():]).strip()
        prose = end in ("md", "txt", "markdown")
        if (not prose and block[3].strip()) or (prose and len(found) == 1 and block[2].strip().lower() in ("", "md", "markdown", "text", "txt") and len(outside) < 400):
            return block[3].rstrip("\n") + "\n", re.sub(r"\s*\n\s*", " ", outside) if len(outside) < 400 else ""
    return answer.rstrip() + "\n" if answer.strip() else "", ""


def blocks(answer: str) -> list[str]:
    """The code blocks of an answer, without their fences."""
    return [b[3].rstrip("\n") for b in _BLOCK.finditer((answer or "") + "\n") if b[3].strip()]


_CLAIM = re.compile(r"\b(?:i(?:'ve| have)?\s+(?:just\s+|now\s+)?(?:made|created|attached|generated|prepared|put together|written|saved)\b[^.!?\n]{0,60}\b(?:file|attachment|csv|spreadsheet)\b"
                    r"|(?:here(?:'s| is)|there(?:'s| is))\s+(?:your|the|a)\s+(?:\w+\s+){0,3}(?:file|attachment|csv)\b(?![^.!?\n]{0,30}\?)|\b(?:file|attachment|csv)\s+is\s+(?:attached|ready))", re.I)
_WANTED = re.compile(r"\b(?:file|attach(?:ment|ed)?|download|csv|spreadsheet|export)\b", re.I)


def claimed(asked: str, answer: str) -> bool:
    """She says there is a file, to somebody who was asking about one."""
    return bool(_WANTED.search(asked or "") and _CLAIM.search(re.sub(r"[*_`]", "", answer or "")))
