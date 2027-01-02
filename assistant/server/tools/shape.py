"""Her shape in Cerys Desktop's Brain: the live picture of her brain can become another form.

She calls `shape` when the owner asks her to become or show something ("turn into a galaxy", "spell hi"), or now and
then on her own when it really fits. It only tells whoever has Cerys Desktop's Brain open (the activity feed: a form name, and
for "word" the word itself, never stored or logged). Nothing runs, nothing is sent anywhere else.

A plain ask in their own words ("turn into a galaxy", "spell hi", "go back to your brain") doesn't wait for her to call
the tool: `asked_for` reads it and the chat loop does it before she answers (server/llm.py says why).
"""
import re

from .. import activity
from . import Tool, ToolError, register

DESCRIPTIONS = {
    "brain": "your own brain (home)", "core": "a glowing core", "globe": "a globe", "helix": "a DNA helix",
    "atom": "an atom", "portal": "a portal (torus)", "lattice": "a lattice cube", "heart": "a beating heart",
    "galaxy": "a spiral galaxy", "starfield": "a star field to fly through", "wormhole": "a wormhole tunnel",
    "ocean": "an ocean of waves", "terrain": "rolling terrain", "waveform": "a waveform that moves with voices",
    "rings": "spectrum rings", "constellation": "a constellation of what you're doing",
    "word": "a short word spelled in light", "sketch": "the drawing on the sketchboard",
}


def shape(form: str, word: str = "", asked=False) -> str:
    form = (form or "").strip().lower()
    if form not in activity.FORMS:
        raise ToolError(f"unknown form; use one of: {', '.join(activity.FORMS)}")
    event = {"kind": "form", "form": form, "asked": asked is True or str(asked).strip().lower() in ("true", "1", "yes")}
    if form == "word":
        clean = activity.clean_word(word)
        if not clean:
            raise ToolError("a word is required: at most 16 letters, digits, spaces and light punctuation")
        event["word"] = clean
    activity.publish(event)
    what = DESCRIPTIONS[form] + (f' ("{event["word"]}")' if form == "word" else "")
    if not activity.watching():
        return (f"Set to {what}, but nobody has Cerys Desktop's Brain open right now, so nobody saw it. "
                "Say so briefly if it matters.")
    return f"Done: Cerys Desktop's Brain now shows you as {what}. It returns to your brain by itself after a while."


register(Tool(
    name="shape",
    description=("Change how you look in the owner's Cerys Desktop Brain tab (the live picture of your brain). Call it whenever "
                 "the owner asks you to become, show or turn into something (asked=true); saying you changed isn't "
                 "enough. You may also call it on your own, now and then, when the topic fits a form (asked=false). "
                 "'brain' brings you home. 'word' spells a short word (<= 16 characters). 'sketch' takes the shape of "
                 "the owner's sketchboard drawing. Forms: " + ", ".join(activity.FORMS) + "."),
    parameters={
        "type": "object",
        "properties": {
            "form": {"type": "string", "enum": list(activity.FORMS), "description": "The form to take."},
            "word": {"type": "string", "description": "For form 'word' only: the word to spell (<= 16 characters)."},
            "asked": {"type": "boolean", "description": "true when the owner asked for this shape; false when it's "
                                                        "your own idea."},
        },
        "required": ["form"],
    },
    handler=shape,
    status="Changing shape",
))


# ---------------------------------------------------------------------------
# A plain ask, done before she answers
# ---------------------------------------------------------------------------
# Only whole sentences that are nothing but the ask: "(hey cerys,) (can you) turn into a galaxy (for me)". Anything
# else ("why did you turn into a galaxy", "don't become a heart", "show me what the ocean looks like") is left to her.
ALIASES = {
    "brain": ("brain", "brain form", "self", "yourself", "normal self", "old self", "usual self", "normal"),
    "core": ("core", "glowing core", "energy core", "orb"),
    "globe": ("globe", "planet", "earth", "world"),
    "helix": ("helix", "dna", "dna helix", "double helix", "dna strand", "strand of dna"),
    "atom": ("atom",),
    "portal": ("portal", "torus", "donut", "doughnut"),
    "lattice": ("lattice", "lattice cube", "cube", "grid", "crystal"),
    "heart": ("heart",),
    "galaxy": ("galaxy", "spiral galaxy", "milky way", "nebula"),
    "starfield": ("starfield", "star field", "stars", "field of stars", "night sky"),
    "wormhole": ("wormhole", "worm hole", "tunnel", "black hole"),
    "ocean": ("ocean", "sea", "waves"),
    "terrain": ("terrain", "landscape", "mountains", "mountain", "hills"),
    "waveform": ("waveform", "wave form", "sound wave", "sound waves", "soundwave", "audio wave", "oscilloscope"),
    "rings": ("rings", "spectrum rings", "spectrum ring", "spectrum", "equalizer"),
    "constellation": ("constellation",),
    "sketch": ("sketch", "drawing", "doodle", "sketchboard", "sketchboard drawing", "what i drew"),
}
_BY_ALIAS = {alias: form for form, names in ALIASES.items() for alias in names}
_LEAD = (r"(?:(?:hey|hi|ok|okay|alright|all right|right|so|and|now|then|also|just|please|cerys|seris|serris|ceris|cerris|actually|"
         r"no|wait|um|uh|oh|well|yeah|yes|hmm|instead|never ?mind|forget it|go ahead and|can you|could you|would you|"
         r"will you|can u|i want you to|i'd like you to|id like you to|i would like you to|i need you to|"
         r"let's see you|lets see you|try to|try and|why don't you|why dont you|how about you|maybe|quickly|quick)\s+)*")
_VERB = (r"(?:(?:turn|change|transform|morph|shift|shapeshift|shape shift|switch|flip|go)(?:\s+yourself)?(?:\s+back)?"
         r"\s+(?:into|to)|(?:change|switch|set)\s+(?:your\s+)?(?:shape|form|look)\s+(?:back\s+)?(?:to|into)|become|be|"
         r"show\s+me|show\s+us|show\s+yourself\s+as|let's\s+see|lets\s+see|let\s+me\s+see|"
         r"take\s+(?:the\s+)?(?:shape|form)\s+of|make\s+yourself(?:\s+into)?)")
_DET = r"(?:(?:a|an|the|your|my|some|one)\s+)?"
_ADJ = (r"(?:(?:big|giant|huge|massive|little|small|tiny|spinning|glowing|beating|beautiful|pretty|cool|sparkly|"
        r"swirling|rotating|floating|shiny|bright|living|real|whole|cosmic|new|full)\s+){0,2}")
_TAIL = (r"(?:\s+(?:form|shape|mode|again|instead|now|please|then|for me|for us|for a bit|for a while|for a sec|"
         r"for a second|for a minute|real quick|real fast|quickly|right now|cerys|seris|serris|ceris|cerris|thanks|thank you|one|ok|okay|"
         r"thing|for the kids))*")
_FORM_NAMES = "|".join(sorted((re.escape(a) for a in _BY_ALIAS), key=len, reverse=True))
_FORM_RE = re.compile(rf"^{_LEAD}{_VERB}\s+{_DET}{_ADJ}(?P<form>{_FORM_NAMES}){_TAIL}$", re.I)
_HOME_RE = re.compile(rf"^{_LEAD}(?:(?:change|turn|switch|morph|shift)\s+back|(?:go|come)\s+(?:back\s+)?home|"
                      rf"back\s+to\s+(?:your\s+)?(?:brain|normal|yourself)){_TAIL}$", re.I)
_WORD_RE = re.compile(rf"^{_LEAD}(?:spell(?:\s+out)?|write\s+(?:out\s+)?the\s+word|show\s+(?:me\s+|us\s+)?the\s+word|"
                      rf"(?:turn\s+into|become|be|make\s+yourself)\s+the\s+word)\s+(?:the\s+word\s+)?(?P<word>.+?)"
                      rf"(?:\s+(?:in lights|in light|on screen|on the screen|for me|for us|please|now|cerys))*$", re.I)
_VAGUE = {"it", "that", "this", "them", "something", "anything", "a word", "words"}
_MAX_SENTENCE = 160


def asked_for(text) -> dict | None:
    """The `shape` arguments when `text` plainly asks for a form (the last such sentence), else None."""
    if not isinstance(text, str):
        return None
    found = None
    for sentence in re.split(r"[.!?;\n]+", text[:4000]):
        s = " ".join(re.sub(r"[^\w\s'&+-]", " ", sentence.replace("\u2019", "'")).split())
        if not s or len(s) > _MAX_SENTENCE:
            continue
        hit = _ask(s)
        if hit:
            found = hit
    return found


def _ask(s: str) -> dict | None:
    m = _WORD_RE.match(s)
    if m:
        word = activity.clean_word(m.group("word").strip("'\"-& "))
        return {"form": "word", "word": word, "asked": True} if word and word.lower() not in _VAGUE else None
    m = _FORM_RE.match(s)
    if m:
        return {"form": _BY_ALIAS[" ".join(m.group("form").lower().split())], "asked": True}
    if _HOME_RE.match(s):
        return {"form": "brain", "asked": True}
    return None
