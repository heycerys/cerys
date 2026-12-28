"""Cerys's expressive cues: sounds such as [chuckle] or [sigh], and tones such as [happy] or [sarcastic].

She writes them inline in phone replies (config/system_prompt.md, "Your voice"). What happens to them:
- The studio voice (Chatterbox-Turbo, server/studio.py) speaks them: they are tokens in its own vocabulary, so a
  [chuckle] is a real chuckle in her voice and [sarcastic] colours the words after it.
- Kokoro can't laugh or change tone, so for Kokoro a cue never gets read out. A sound becomes a short pause, a tone
  changes the pace (and [whispering] the loudness) of the words after it.
- The phone and Cerys Desktop show sounds as small italic cues and hide tones (web/words.js has every word of this list).

Only letters and spaces count as a cue ("[1]" or "[link](...)" stay text). Common variants are mapped to the model's
tags ([laughs] -> [laugh], [whispers] -> [whispering]); a cue the model doesn't know is dropped from speech.
"""
import re
from dataclasses import dataclass

# The model's own tags (Chatterbox-Turbo's added tokens) that Cerys may use.
# Sound -> (silence before, silence after) in seconds when Kokoro stands in for it.
SOUNDS = {
    "laugh": (0.15, 0.30), "chuckle": (0.10, 0.25), "sigh": (0.30, 0.25), "gasp": (0.10, 0.20),
    "groan": (0.20, 0.25), "sniff": (0.10, 0.15), "clear throat": (0.15, 0.20), "cough": (0.10, 0.20),
}
# Tone -> (Kokoro pace multiplier, Kokoro loudness factor) for the words after it.
TONES = {
    "happy": (1.06, 1.0), "surprised": (1.05, 1.0), "sarcastic": (0.96, 1.0), "whispering": (0.92, 0.6),
    "dramatic": (0.94, 1.0), "angry": (1.04, 1.0), "fear": (1.06, 1.0), "crying": (0.90, 0.9),
}
PAUSE = "pause"          # not a model tag: a beat of silence ("..." for the studio voice)
PAUSE_S = 0.4
ALIASES = {
    "laughs": "laugh", "laughing": "laugh", "laughter": "laugh", "haha": "laugh",
    "chuckles": "chuckle", "chuckling": "chuckle", "giggle": "chuckle", "giggles": "chuckle",
    "sighs": "sigh", "sighing": "sigh", "gasps": "gasp", "gasping": "gasp", "groans": "groan", "groaning": "groan",
    "sniffs": "sniff", "sniffles": "sniff", "clears throat": "clear throat", "coughs": "cough",
    "whisper": "whispering", "whispers": "whispering", "softly": "whispering",
    "excited": "happy", "cheerful": "happy", "delighted": "happy", "sarcastically": "sarcastic", "dry": "sarcastic",
    "surprise": "surprised", "shocked": "surprised", "scared": "fear", "afraid": "fear", "sad": "crying",
    "pauses": PAUSE, "beat": PAUSE,
}
CUE = re.compile(r"\[([A-Za-z][A-Za-z ]{0,22})\]")


def canonical(word: str) -> str | None:
    """The model's tag for a cue's text, PAUSE, or None if it isn't one we know."""
    w = " ".join(word.lower().split())
    w = ALIASES.get(w, w)
    return w if w in SOUNDS or w in TONES or w == PAUSE else None


def has_cues(text: str) -> bool:
    return bool(CUE.search(text))


def strip(text: str) -> str:
    """The text without any cue (for push notifications, logs, the browser's own voice)."""
    return " ".join(CUE.sub(" ", text).split())


def for_studio(text: str) -> str:
    """Text for Chatterbox-Turbo: known cues as its tags, a pause as an ellipsis, unknown cues dropped."""
    def sub(m: re.Match) -> str:
        tag = canonical(m.group(1))
        if tag is None:
            return " "
        return " ... " if tag == PAUSE else f" [{tag}] "
    return " ".join(CUE.sub(sub, text).split())


@dataclass
class Segment:
    text: str = ""          # words to say ("" for a pure pause)
    pause_before: float = 0.0
    pause_after: float = 0.0
    pace: float = 1.0
    gain: float = 1.0


def for_kokoro(text: str) -> list[Segment]:
    """Split text at its cues into what Kokoro can do: words with a pace and loudness, and silences.

    A tone applies to the words after it until the next tone. A sound or a pause adds silence where it stood.
    Returns at least one segment; a segment with no text is silence only.
    """
    segs: list[Segment] = []
    pace, gain, pending_pause, pos = 1.0, 1.0, 0.0, 0
    for m in CUE.finditer(text):
        before = text[pos:m.start()]
        if before.strip():
            segs.append(Segment(" ".join(before.split()), pending_pause, 0.0, pace, gain))
            pending_pause = 0.0
        pos = m.end()
        tag = canonical(m.group(1))
        if tag in TONES:
            pace, gain = TONES[tag]
        elif tag in SOUNDS:                      # a gap where the sound would be; none before the first words
            pre, post = SOUNDS[tag]
            if segs:
                segs[-1].pause_after = max(segs[-1].pause_after, pre)
            pending_pause = max(pending_pause, post)
        elif tag == PAUSE and segs:
            segs[-1].pause_after = max(segs[-1].pause_after, PAUSE_S)
    rest = text[pos:]
    if rest.strip():
        segs.append(Segment(" ".join(rest.split()), pending_pause, 0.0, pace, gain))
    elif pending_pause:
        if segs:
            segs[-1].pause_after = max(segs[-1].pause_after, pending_pause)
        else:
            segs.append(Segment("", pending_pause, 0.0))
    return segs or [Segment("")]
