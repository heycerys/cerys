"""Dictation: put file names and proper names right in what the speech model heard, and leave every other word as it was said.
One file for both sides: the brain's voice turns (server/stt.py) and the Repls' microphone (desk/listen.py). Standard library only; it stores and
logs nothing.
"""
from __future__ import annotations

import difflib
import re

FIXED = ("Cerys", "Cerys Desktop", "Hyprland", "Waybar", "Firefox", "Chromium", "Kokoro",
         "Parakeet", "Strata", "SearXNG", "Tailscale", "GitHub", "OpenCode", "Claude", "ChatGPT",
         "Python", "JSON")

# Spoken punctuation is joined only where it can't be an ordinary sentence: never next to one of these words ("a dash of salt"), and a dot only
# before a file ending or a web one, or when the result is a name we know. "The time period was" and "report. Then" stay as they are.
_PLAIN = frozenset("a an the of to in on at by or and but if so is are was were be it its this that these those my your his her our their i you he she we they "
                   "me them them for from with as not no do does did can will would should then than when what which who how all any some".split())
_AFTER_DOT = frozenset({"py", "md", "json", "toml", "ts", "tsx", "js", "jsx", "sh", "css", "html", "yaml", "yml", "c", "h", "cpp", "rs", "go", "txt", "csv", "pdf",
                        "log", "conf", "ini", "com", "org", "net", "io", "dev", "ai", "gov", "edu", "uk", "app", "local"})
_SPOKEN = [
    # "voice point pie", "agent dot py" -> ".py" (the most common spoken extension)
    (re.compile(r"\b(\w+)\s+(?:dot|period|point)\s+(py|pi|pie)\b", re.I), ".", "py"),
    # Spoken punctuation between words: "server slash voice", "brain underscore link"
    (re.compile(r"\b(\w+)\s+(?:slash|forward\s+slash)\s+(\w+)\b", re.I), "/", ""),
    (re.compile(r"\b(\w+)\s+underscore\s+(\w+)\b", re.I), "_", ""),
    (re.compile(r"\b(\w+)\s+hyphen\s+(\w+)\b", re.I), "-", ""),
    (re.compile(r"\b(\w+)\s+dash\s+(\w+)\b", re.I), "-", "known"),
    (re.compile(r"\b(\w+)\s+colou?n\s+(\w+)\b", re.I), ":", "known"),
    (re.compile(r"\b(\w+)\s+(?:dot|period)\s+(\w+)\b", re.I), ".", "known"),
    # Whisper sometimes keeps the punctuation as its own word: "agent . py", "server / voice"
    (re.compile(r"\b(\w+)\s+\.\s*(\w+)\b"), ".", "known"),
    (re.compile(r"\b(\w+)\s*([/_])\s*(\w+)\b"), "", ""),
]
_TOKEN = re.compile(r"[A-Za-z0-9_/'-]+(?:\.[A-Za-z0-9_/'-]+)*")
# Real words that look like one of our names; they are what they said.
_REAL_WORDS = frozenset("arden arena arlen karen ada armada avoid avoids devoid voiced voided voids ceres ceras seres series keras karas harris paris parapet partake strait stratagem searing shearing smearing "
                        "swearing encode encoded encoder encodes opcode clad clause clue laud jason jon son".split())


# What is written down when they say her name (SEH-riss; see desk/listen.py). Only where she is spoken to, at the start of a sentence or
# before a comma: ordinary words like "series" or "Ceres" in the middle of a sentence stay as they were said.
_HEARD = r"(?:seris|serris|saris|sarris|serys|sarys|serrys|sarrys|seres|serres|seras|ceras|ceres|ceris|cerris)"
_CALLED = [(re.compile(rf"(^|[.!?]\s+)((?:(?:hey|hi|hello|ok|okay|yo|so|and|thanks|thank you|good morning|good night)[,\s]+)?){_HEARD}(?=\s*[,.!?]|\s*$)", re.I), r"\1\2Cerys"),
           # without the comma, which is often missing: when a question to her or something to do comes right after
           (re.compile(rf"(^|[.!?]\s+){_HEARD}(?=\s+(?:what|when|where|who|how|why|which|(?:can|could|would|will|do|did|are|have) you|is (?:it|there|my)|please|let's|i |my |open|close|show|tell|play|pause|stop|start|set|remind|"
                       r"search|find|turn|read|write|make|add|send|call|check|look|run|give|put|take|switch|wake|cancel|save|delete|create|go|good)\b)", re.I), r"\1Cerys"),
           (re.compile(rf"(,\s*){_HEARD}(?=\s*[.!?]?\s*$)", re.I), r"\1Cerys"),
           (re.compile(rf"^((?:hey|hi|hello|ok|okay)[,\s]+){_HEARD}\b", re.I), r"\1Cerys")]


def her_name(text: str) -> str:
    for rx, to in _CALLED:
        text = rx.sub(to, text)
    return text


def _join_spoken(text: str, known: str) -> str:
    """`known`: every term we know, in small letters, one per line."""
    def join(m: re.Match, mark: str, how: str) -> str:
        left, right = m[1], m[m.lastindex]
        mark = mark or m[2]
        if how == "py":
            right = "py"
        if left.lower() in _PLAIN or (how != "py" and right.lower() in _PLAIN):
            return m[0]
        out = f"{left}{mark}{right}"
        if how == "known" and out.lower() not in known and not (
                mark == "." and (right.lower() in _AFTER_DOT or left.isdigit() and right.isdigit()) or mark == ":" and right.isdigit()):
            return m[0]
        return out
    for _ in range(4):
        before = text
        for pattern, mark, how in _SPOKEN:
            text = pattern.sub(lambda m, k=mark, h=how: join(m, k, h), text)
        if text == before:
            break
    return text


def _same_name(a: str, b: str) -> bool:
    """Whether file name `a` can be a misheard `b`: part by part ("disk/brane_link.py" is desk/brain_link.py), so that gpu.py isn't gui.py,
    brain_link.py isn't cerys_app_link.py and planner.js isn't planner.py. Or the same letters with other marks between them ("brainlink.py")."""
    x, y = re.split(r"[./_-]+", a), re.split(r"[./_-]+", b)
    if "".join(x) == "".join(y):
        return True
    return len(x) == len(y) and x[-1] == y[-1] and all(
        p == q or abs(len(p) - len(q)) <= 2 and difflib.SequenceMatcher(None, p, q).ratio() >= 0.75 for p, q in zip(x, y))


def fix_transcript(text: str, glossary_terms: list[str], threshold: float = 0.8) -> str:
    """Correct a transcript against a glossary of identifiers, file names and jargon.
    'agent dot pie' -> agent.py; 'server slash voice point pi' -> server/voice.py.
    Spoken punctuation is joined and names get their glossary spelling. An ordinary word is only ever changed into one of the fixed names
    (Hyprland, Waybar...), never into a file that happens to be called almost the same: "word" is not words.js. The rest is kept as they said it."""
    text = her_name(text)
    if not text.strip() or not glossary_terms:
        return text
    entries = sorted({*glossary_terms, *(e.rsplit("/", 1)[-1] for e in glossary_terms)} - {""}, key=lambda e: (-len(e), e))     # a path's file too
    lookup = {e.lower(): e for e in entries}
    work = _join_spoken(text, "\n".join(lookup))
    fixed = {n.lower() for n in FIXED}
    names = [e for e in entries if e.lower() in fixed]
    shaped = [e for e in entries if re.search(r"[./_\d-]", e)]          # file names and identifiers

    def exact_or_fuzzy(tok: str) -> str:
        low = tok.lower()
        hit = lookup.get(low)
        if hit is not None:                                 # "Voice" at the start of a sentence isn't the file "voice"
            return tok if hit.isalpha() and hit.islower() else hit
        if len(low) < 3 or not any(ch.isalpha() for ch in low) or low in _REAL_WORDS:
            return tok
        best_e, best_r = None, 0.0
        for e in [e for e in shaped if _same_name(low, e.lower())] if re.search(r"[./_\d-]", low) else names:
            r = difflib.SequenceMatcher(None, low, e.lower()).ratio()
            if r > best_r:
                best_e, best_r = e, r
        return best_e if best_e is not None and best_r >= threshold else tok

    # Preserve punctuation/whitespace: fix only the word/path tokens in place.
    return _TOKEN.sub(lambda m: exact_or_fuzzy(m.group(0)), work)
