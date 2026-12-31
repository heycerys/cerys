"""The Brain module's gateway side (the Cockpit tab after Home): Cerys's live activity and her voice mode.

It owns no agent loop, audio code or network logic. All of that is Cerys's own `brain_link.py`, imported from the same
Cerys the session runs (her desk, on sys.path via CERYS_APP_DESK_DIR). The webview gets typed commands only:

  brain_state                    what the Brain view needs when it opens (voice mode state, waiting cards)
  brain_watch     {on}           watch her activity while the tab is open
  brain_voice     {action}       start | stop | tap | mute | unmute
  brain_voices                   the phone's voice list and her current voice
  brain_voice_set {voice}        change her voice (one shared choice with the phone), then a short preview
  brain_confirm   {id, allow}    a confirmation card from voice mode (or from a sketchboard send)
  brain_board                    the sketchboard: text, drawing, the thread with her, and the Brain's preferences
  brain_board_save {text?, strokes?}   save the board (owner-only file, capped)
  brain_board_clear {what}       all | text | sketch | thread ("all" deletes the file)
  brain_board_send {text, image?}      show her the board (its text, and the drawing as a picture) in her chat;
                                 her answer is written back on the board
  brain_prefs_set {nudges?, return_min?, keywords?, barge?}   the Brain's own settings (activity nudges her shape;
                                 when she comes home; her keywords while you talk; talking over her interrupts her)

Events on the normal stream: `brain_activity` (kinds only, never words) and `brain_voice` (states, sound levels, her
voice's loudness envelope, confirmation cards). Locking the session ends voice mode and the watch: the mic closes.
`brain_board` carries a sketchboard send's progress and her written answer (the owner chose to see her words there).
`brain_words`: in voice mode, a keyword or two from each sentence she starts saying (or the
shape a word names), so the Brain forms them while you talk; and "off" / "on" / "end" when you tell her to stop showing
words, to show them again, or that the conversation is over. Picked in memory from the sentence; never stored. The
`keywords` preference (on by default) turns it off entirely.

The sketchboard is saved in one owner-only file, `$XDG_STATE_HOME/cerys-desktop/brain-board.json`
(0600 in a 0700 folder, symlinks refused, capped at BOARD_MAX_BYTES), sealed as `.enc` when Cerys Desktop's data is encrypted;
Clear deletes it. Nothing leaves it unless the
owner presses Send, which puts the text (and the drawing, as a picture) in her chat like a phone message.

`--demo` and the tests use DemoLink: made-up activity and a voice mode that walks through its states, no mic or brain.
"""

from __future__ import annotations

import base64
import collections
import json
import os
import random
import re
import stat
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from shared import sealed_json

VOICE_ACTIONS = ("start", "stop", "tap", "mute", "unmute")
# Voice barge-in (talking over her to interrupt). Session 8 turned it off: without echo cancellation the desk mic heard
# her (and every small noise) and she kept cutting herself off. Session 9 brings it back on PipeWire's echo canceller
# (brain_link.EchoCanceller), with a pause-then-decide on what was said; it is a Brain preference ("barge", on by
# default). CERYS_APP_BRAIN_BARGE=0 forces it off, =1 forces it on.
BARGE_ENV = os.environ.get("CERYS_APP_BRAIN_BARGE", "")
VOICE_NAME = re.compile(r"^[a-z]{2}_[a-z0-9]{1,24}$")


# -- the sketchboard ------------------------------------------------------------------------------------------------
BOARD_W, BOARD_H = 1000, 640           # the drawing's own coordinates; the window scales them
BOARD_MAX_TEXT = 20_000
BOARD_MAX_STROKES = 600
BOARD_MAX_POINTS = 60_000
BOARD_MAX_THREAD = 40
BOARD_MAX_REPLY = 4_000
BOARD_MAX_BYTES = 1_500_000
BOARD_MAX_IMAGE = 4_000_000            # a PNG data URL, in characters
COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")
PNG_URL = re.compile(r"^data:image/png;base64,[A-Za-z0-9+/=]+$")
CUES = re.compile(r"\[(?:laugh|chuckle|sigh|gasp|groan|sniff|clear throat|cough|shush|crying|happy|surprised|"
                  r"sarcastic|whispering|angry|fear|dramatic|narration|advertisement)\]\s*", re.I)
BOARD_CLEAR = ("all", "text", "sketch", "thread")


def state_root() -> Path:
    base = os.environ.get("XDG_STATE_HOME")
    return (Path(base).expanduser() if base else Path.home() / ".local" / "state") / "cerys-desktop"


def board_path() -> Path:
    return state_root() / "brain-board.json"


def prefs_path() -> Path:
    return state_root() / "brain-prefs.json"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _private_dir(path: Path) -> Path:
    if path.is_symlink():
        raise ValueError("the Cerys Desktop state folder is a symlink")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    st = path.stat()
    if not stat.S_ISDIR(st.st_mode) or (hasattr(os, "getuid") and st.st_uid != os.getuid()):
        raise ValueError("the Cerys Desktop state folder isn't this user's")
    if stat.S_IMODE(st.st_mode) != 0o700:
        os.chmod(path, 0o700)
    return path


def _read_private(path: Path) -> dict:
    try:
        if path.is_symlink() or not path.is_file():
            return {}
        if path.stat().st_size > BOARD_MAX_BYTES:
            return {}
        if stat.S_IMODE(path.stat().st_mode) & 0o077:
            os.chmod(path, 0o600)
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_private(path: Path, data: dict) -> None:
    _private_dir(path.parent)
    if path.is_symlink():
        raise ValueError("refusing to write through a symlink")
    raw = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(raw) > BOARD_MAX_BYTES:
        raise ValueError("the board is too big to save; clear some of it")
    fd, tmp = tempfile.mkstemp(prefix=".brain-", dir=str(path.parent))
    owned = True
    try:
        os.fchmod(fd, 0o600)
        owned = False
        with os.fdopen(fd, "wb") as fh:
            fh.write(raw)
        os.replace(tmp, path)
    except BaseException:
        if owned:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    os.chmod(path, 0o600)


def _read_board() -> dict:
    """The saved board. Encrypted while the owner's data is; a locked or damaged one raises, so it is never taken for an
    empty one and saved over."""
    return sealed_json.load(board_path(), "the sketchboard", max_bytes=BOARD_MAX_BYTES) or {}


def _write_board(board: dict) -> None:
    sealed_json.save(board_path(), board, "the sketchboard", max_bytes=BOARD_MAX_BYTES)


def _num(value: Any, lo: float, hi: float, default: float) -> float:
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if v != v:                              # NaN
        return default
    return round(max(lo, min(hi, v)), 1)


def clean_strokes(strokes: Any) -> list[dict]:
    """The drawing as the board keeps it: capped strokes of [x, y] points inside the board, a colour and a width."""
    out: list[dict] = []
    budget = BOARD_MAX_POINTS
    for raw in (strokes if isinstance(strokes, list) else [])[:BOARD_MAX_STROKES]:
        if not isinstance(raw, dict) or budget <= 0:
            continue
        pts = []
        for pt in (raw.get("p") if isinstance(raw.get("p"), list) else [])[:budget]:
            if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                pts.append([_num(pt[0], 0, BOARD_W, 0), _num(pt[1], 0, BOARD_H, 0)])
        if not pts:
            continue
        budget -= len(pts)
        color = raw.get("c") if isinstance(raw.get("c"), str) and COLOR.match(raw["c"]) else "#e3d6ff"
        out.append({"c": color.lower(), "w": _num(raw.get("w"), 1, 24, 3), "e": raw.get("e") is True, "p": pts})
    return out


def clean_thread(thread: Any) -> list[dict]:
    out = []
    for item in (thread if isinstance(thread, list) else [])[-BOARD_MAX_THREAD:]:
        if isinstance(item, dict) and item.get("who") in ("you", "cerys") and isinstance(item.get("text"), str):
            out.append({"who": item["who"], "text": item["text"][:BOARD_MAX_REPLY],
                        "at": str(item.get("at") or "")[:40], "sketch": item.get("sketch") is True})
    return out


def clean_board(data: Any) -> dict:
    data = data if isinstance(data, dict) else {}
    text = data.get("text") if isinstance(data.get("text"), str) else ""
    return {"version": 1, "text": text[:BOARD_MAX_TEXT], "strokes": clean_strokes(data.get("strokes")),
            "thread": clean_thread(data.get("thread")), "updated_at": str(data.get("updated_at") or "")[:40]}


def clean_prefs(data: Any) -> dict:
    data = data if isinstance(data, dict) else {}
    try:
        minutes = int(data.get("return_min", 10))
    except (TypeError, ValueError):
        minutes = 10
    return {"nudges": data.get("nudges") is True, "return_min": max(0, min(120, minutes)),
            "keywords": data.get("keywords") is not False, "barge": data.get("barge") is not False}


# -- her keywords while you talk ---------------------------------------------------------------
# From each sentence she starts saying, the one or two words that carry it, for the Brain to form (a word that names one
# of her shapes becomes that shape). Plain heuristics, in memory, nothing stored.
KW_STOP = frozenset("""
a about above actually after again against all almost already also although always am an and another any anybody
anyone anything anyway anywhere are around as at away back basically be because been before being below best better
between big both boss but by came can cannot can't come could couldn't did didn't do does doesn't doing done don't down
during each easy either else enough even ever every everybody everyone everything exactly fine first for from get gets
getting give given go goes going gone gonna good got gotta great had hadn't has hasn't have haven't having he he'd he'll
her here here's hers herself he's hey him himself his honestly how however i i'd if i'll i'm in instead into is isn't it
it'd it'll its it's itself i've just keep kind kinda know last least let let's like likely little look looking looks lot
lots made make makes making many may maybe me mean might mine more most much must my myself need needs never new next nice
no nobody none nor not nothing now of off oh okay ok on once one only onto or other others otherwise our ours ourselves
out over own part perhaps pretty probably quite rather really right said same say saying says see seem seems she she'd
she'll she's should shouldn't since so some somebody someone something sometimes somewhat soon sort still such sure take
taken takes tell than thank thanks that that's the their theirs them themselves then there there's these they they'd
they'll they're they've thing things think this those though thought through to today together tomorrow tonight too
took totally toward towards try trying two under until up upon us use used using very via want wanted wants was wasn't
way we we'd well we'll went were we're weren't we've what whatever what's when where where's whether which while who
whoever whole who's whom whose why will with within without won't would wouldn't yeah yes yet you you'd you'll your
you're yours yourself yourselves you've cerys anyway alright everything's somewhere around stuff
zero three four five six seven eight nine ten eleven twelve twenty thirty forty fifty sixty seventy eighty ninety
hundred hundreds thousand thousands million millions billion billions half dozen couple few several across
""".split())
KW_FORMS = {
    "galaxy": "galaxy", "galaxies": "galaxy", "milky": "galaxy", "cosmos": "galaxy", "universe": "galaxy",
    "star": "starfield", "stars": "starfield", "starlight": "starfield", "sky": "starfield", "night": "starfield",
    "wormhole": "wormhole", "wormholes": "wormhole", "spacetime": "wormhole", "blackhole": "wormhole",
    "ocean": "ocean", "oceans": "ocean", "sea": "ocean", "seas": "ocean", "waves": "ocean", "beach": "ocean",
    "tide": "ocean",
    "mountain": "terrain", "mountains": "terrain", "terrain": "terrain", "landscape": "terrain", "hills": "terrain",
    "valley": "terrain", "canyon": "terrain",
    "earth": "globe", "world": "globe", "planet": "globe", "globe": "globe", "global": "globe", "worldwide": "globe",
    "dna": "helix", "gene": "helix", "genes": "helix", "genetic": "helix", "genome": "helix", "helix": "helix",
    "biology": "helix",
    "atom": "atom", "atoms": "atom", "atomic": "atom", "quantum": "atom", "physics": "atom", "electron": "atom",
    "nuclear": "atom",
    "portal": "portal", "doorway": "portal", "gateway": "portal",
    "lattice": "lattice", "crystal": "lattice", "crystals": "lattice", "grid": "lattice", "network": "lattice",
    "heart": "heart", "hearts": "heart", "love": "heart",
    "reactor": "core", "energy": "core", "power": "core", "core": "core",
    "music": "waveform", "song": "waveform", "songs": "waveform", "audio": "waveform", "voice": "waveform",
    "frequency": "rings", "spectrum": "rings", "radio": "rings", "signal": "rings",
    "constellation": "constellation", "constellations": "constellation",
}
_KW_TOKEN = re.compile(r"[A-Za-z][A-Za-z'’-]*[A-Za-z]|[A-Za-z]{2,}|\d{2,4}")
_KW_ASIDE = re.compile(r"\*[^*]{0,80}\*|\([^)]{0,80}\)")
_KW_SENTENCE = re.compile(r"[.!?…:;]\s*$")


def keywords(text: object, recent: Any = (), limit: int | None = None) -> list[dict]:
    """The word or two that carry a sentence of hers: [{"word", "form"}], in the order she says them. A word that
    names one of her shapes brings that shape ("form"), anything else is spelled ("word")."""
    clean = _KW_ASIDE.sub(" ", CUES.sub(" ", str(text or "")))[:600]
    recent = {str(w).lower() for w in recent or ()}
    scored: list[tuple[float, int, str, str]] = []
    start = True
    for order, m in enumerate(_KW_TOKEN.finditer(clean)):
        raw = m.group(0).replace("’", "'")
        before = clean[:m.start()].rstrip()
        start = not before or bool(_KW_SENTENCE.search(before))
        if raw.lower().endswith("'s"):
            raw = raw[:-2]
        low = raw.lower().strip("'-")
        if not low or low in KW_STOP or len(low) > 16 or low in recent:
            continue
        form = KW_FORMS.get(low, "word")
        if form == "word" and (len(low) < 4 and not low.isdigit()):
            continue
        score = min(len(low), 10) / 4
        if raw[0].isupper() and not start:
            score += 2.5                        # a name: Lisbon, Python, Saturn
        if form != "word":
            score += 4
        if low.isdigit():
            score += 0.5 if len(low) == 4 else -1
        scored.append((score, order, raw if raw[0].isupper() and not start else low, form))
    if not scored:
        return []
    n = limit or (2 if len(scored) >= 6 else 1)
    best = sorted(scored, key=lambda t: (-t[0], t[1]))[:n]
    out, seen = [], set()
    for _score, _order, word, form in sorted(best, key=lambda t: t[1]):
        if word.lower() in seen or _score <= 0:
            continue
        seen.add(word.lower())
        out.append({"word": word, "form": form})
    return out


# What you can say to her about the words (matched on the whole thing you said, so "we're done with the deck, what's
# next?" is still a question for her). "end": the conversation is over (she says so, then voice mode ends).
_CMD_LEAD = re.compile(r"^(?:(?:hey|ok|okay|alright|all right|so|um|uh|please)[ ,]+)*(?:cerys[ ,]*)?")
_CMD_TAIL = re.compile(r"(?:[ ,]+(?:please|thanks|thank you|cerys))+$")
_W = r"(?:key ?words?|words?|word thing|spelling|letters)"
VOICE_COMMANDS = {
    "off": [rf"(?:stop|quit|cut|enough) (?:showing|spelling|doing|forming|making|with) (?:the |those |your |all the |all )?{_W}(?: on (?:the )?screen)?(?: for now)?",
            rf"(?:no more|hide(?: the)?|turn off(?: the)?|lose the|drop the|kill the) {_W}(?: on (?:the )?screen)?(?: for now)?",
            rf"(?:don't|do not) (?:show|spell|form|do) (?:the |any |those |your )?{_W}(?: on (?:the )?screen)?(?: for now| anymore| any more)?",
            rf"{_W} off"],
    "on": [rf"(?:start|keep|go back to|resume) (?:showing|spelling|forming|doing) (?:the |your )?{_W}(?: again)?",
           rf"(?:show|bring back) (?:me )?(?:the |your )?{_W}(?: again| back)?(?: on (?:the )?screen)?",
           rf"(?:turn on|put back)(?: the)? {_W}(?: again)?",
           rf"{_W} (?:back )?on"],
    "end": [r"(?:we're|we are|i'm|i am) (?:done|finished|all done)(?: (?:for now|here|talking|for today|for tonight))?",
            r"(?:that's|that is) all(?: for now| for today| for tonight)",
            r"(?:the |this |our )?conversation(?:'s| is) over",
            r"(?:end|finish|stop|close) (?:the |this |our )?(?:conversation|chat)",
            r"(?:goodbye|bye|bye bye|good night|goodnight|talk (?:to you )?later|see you later|catch you later)"],
}
_VOICE_RE = {k: [re.compile(rf"(?:{p})(?: (?:right )?now)?") for p in v] for k, v in VOICE_COMMANDS.items()}
VOICE_REPLIES = {"off": "Okay, no more words on the screen.", "on": "Okay, the words are back.",
                 "end": "Okay. Talk soon."}


def voice_command(text: object) -> str | None:
    """"off", "on" or "end" when what you said is one of the Brain's word commands, else None."""
    t = re.sub(r"[^a-z' ]+", " ", str(text or "").lower().replace("’", "'"))
    t = _CMD_TAIL.sub("", _CMD_LEAD.sub("", " ".join(t.split()))).strip()
    if not t or len(t) > 80:
        return None
    for kind, patterns in _VOICE_RE.items():
        if any(p.fullmatch(t) for p in patterns):
            return kind
    return None


def voice_label(voice: str) -> str:
    """The phone's label: heart (American female)."""
    accent = "British" if voice[:1] == "b" else "American"
    gender = "female" if voice[1:2] == "f" else "male"
    name = voice[3:] or voice
    return f"{name[:1].upper()}{name[1:]} ({accent} {gender})"


class BrainController:
    def __init__(self, hub: Any, link: Any = None, *, demo: bool = False):
        self.hub = hub
        self._link = link
        self._demo = demo
        self._lock = threading.RLock()
        self._feed = None
        self._voice = None
        self._watching = False
        self.error = ""
        self._board_lock = threading.Lock()
        self._sending = False
        self._send_holder: dict = {}
        self._board_pending: dict[int, dict] = {}
        self._board_cid: int | None = None
        self._prefs: dict | None = None
        self._kw_recent: collections.deque = collections.deque(maxlen=8)

    # -- Cerys's link ---------------------------------------------------
    def _module(self):
        if self._link is None:
            if self._demo:
                self._link = DemoLink()
            else:
                try:
                    import brain_link          # Cerys's desk (CerysSessionAdapter put it on sys.path)
                    self._link = brain_link
                except Exception as exc:       # noqa: BLE001 - an older Cerys, or none
                    self.error = f"Cerys's brain link isn't available here ({type(exc).__name__})"
                    return None
        return self._link

    def _emit(self, event: dict) -> None:
        self.hub.publish(event)

    def _feed_obj(self):
        if self._feed is None:
            self._feed = self._module().ActivityFeed(self._emit)
        return self._feed

    def _voice_obj(self):
        with self._lock:
            if self._voice is None:
                mod = self._module()
                try:
                    self._voice = mod.VoiceChat(self._emit, before_mic=_quiet_desk_ears, barge=self._barge_wanted(),
                                                on_say=self._on_say, on_heard=self._on_heard)
                except TypeError:                   # an older Cerys without the hooks: voice mode as before
                    self._voice = mod.VoiceChat(self._emit, before_mic=_quiet_desk_ears, barge=False)
            return self._voice

    def _client(self):
        return self._module().BrainClient(client="cerys-desktop")

    # -- commands ---------------------------------------------------------
    def state(self) -> dict:
        if self._module() is None:
            return {"available": False, "error": self.error, "watching": False,
                    "voice": {"on": False, "state": "off", "muted": False, "error": "", "pending": []}}
        voice = self._voice.status() if self._voice is not None else \
            {"on": False, "state": "off", "muted": False, "error": "", "pending": []}
        return {"available": True, "demo": self._demo, "watching": self._watching, "voice": voice,
                "barge": self._barge_wanted(), "barge_live": bool(voice.get("barge")),
                "barge_why": voice.get("barge_why") or ""}

    def _barge_wanted(self) -> bool:
        if BARGE_ENV in ("0", "1"):
            return BARGE_ENV == "1"
        return self.prefs().get("barge", True)

    # -- her keywords while you talk (voice mode) ---------------------------
    def _on_say(self, text: str, seconds: float) -> None:
        """A sentence of hers is starting: hand the Brain its keyword(s). Nothing is kept but the last few words (so
        one doesn't repeat), in memory."""
        if not self.prefs().get("keywords", True):
            return
        with self._lock:
            recent = tuple(self._kw_recent)
        words = keywords(text, recent)
        if not words:
            return
        with self._lock:
            self._kw_recent.extend(w["word"].lower() for w in words)
        self._emit({"type": "brain_words", "event": "say", "words": words,
                    "seconds": round(max(0.0, min(float(seconds or 0), 60.0)), 2)})

    def _on_heard(self, text: str):
        """What you said in voice mode: the Brain's word commands are answered here (she says a short line, it never
        becomes a turn); anything else goes to her as usual."""
        cmd = voice_command(text)
        if cmd is None:
            self._emit({"type": "brain_words", "event": "turn"})
            return None
        if cmd == "on" and not self.prefs().get("keywords", True):
            self.prefs_set({"keywords": True})
        with self._lock:
            self._kw_recent.clear()
        self._emit({"type": "brain_words", "event": cmd})
        return {"say": VOICE_REPLIES[cmd], "then": "stop" if cmd == "end" else None}

    def watch(self, on: bool) -> dict:
        if self._module() is None:
            return self.state()
        with self._lock:
            self._watching = bool(on)
            if self._watching:
                self._feed_obj().start()
            elif self._feed is not None and not (self._voice is not None and self._voice.on):
                self._feed.stop()
        return self.state()

    def voice(self, action: str) -> dict:
        action = str(action or "")
        if action not in VOICE_ACTIONS:
            raise ValueError("unknown voice action")
        if self._module() is None:
            raise ValueError(self.error or "voice mode is unavailable")
        with self._lock:
            v = self._voice_obj()
            if action in ("start", "tap") and not v.on:
                self._feed_obj().start()        # the brain pulses while you talk, whatever tab you're on
            if action == "start":
                v.start()
            elif action == "stop":
                v.stop()
                if not self._watching and self._feed is not None:
                    self._feed.stop()
            elif action == "tap":
                v.tap()
            else:
                v.set_muted(action == "mute")
        return self.state()

    def voices(self) -> dict:
        if self._module() is None:
            return {"available": False, "voices": [], "current": "", "error": self.error}
        try:
            j = self._client().voices()
        except Exception as exc:               # noqa: BLE001 - BrainError: say why, keep the view usable
            return {"available": False, "voices": [], "current": "", "error": str(exc)[:200]}
        names = [v for v in j.get("voices") or [] if isinstance(v, str) and VOICE_NAME.match(v)]
        return {"available": bool(j.get("available", True)) and bool(names),
                "voices": [{"id": v, "label": voice_label(v)} for v in names],
                "current": j.get("current") or j.get("default") or "", "default": j.get("default") or ""}

    def set_voice(self, name: object) -> dict:
        if not isinstance(name, str) or not VOICE_NAME.match(name):
            raise ValueError("unknown voice")
        if self._module() is None:
            raise ValueError(self.error or "voice is unavailable")
        try:
            current = self._client().set_voice(name)
        except Exception as exc:               # noqa: BLE001
            raise ValueError(str(exc)[:200]) from exc
        threading.Thread(target=self._preview, name="cerys-voice-preview", daemon=True).start()
        return {"current": current}

    def _preview(self) -> None:
        try:
            self._voice_obj().preview()
        except Exception:                      # noqa: BLE001 - a preview is a nicety
            pass

    def confirm(self, pid: object, allow: bool) -> dict:
        try:
            pid = int(pid)
        except (TypeError, ValueError):
            raise ValueError("card id must be an integer")
        if pid in self._board_pending:
            return self._board_decide(pid, bool(allow))
        if self._voice is None or pid not in getattr(self._voice, "pending", {}):
            raise KeyError("no such card")
        return self._voice.decide(pid, bool(allow))

    # -- the sketchboard ------------------------------------------------
    def board(self) -> dict:
        error = ""
        with self._board_lock:
            try:
                board = clean_board(_read_board())
            except ValueError as exc:           # locked, damaged or a symlink: saving is refused for the same reason
                board, error = clean_board({}), str(exc)
        return {"available": True, "error": error, "board": board, "prefs": self.prefs(), "sending": self._sending,
                "size": {"w": BOARD_W, "h": BOARD_H},
                "limits": {"text": BOARD_MAX_TEXT, "strokes": BOARD_MAX_STROKES, "points": BOARD_MAX_POINTS}}

    def board_save(self, data: dict) -> dict:
        with self._board_lock:
            board = clean_board(_read_board())
            if "text" in data:
                if not isinstance(data.get("text"), str):
                    raise ValueError("text must be a string")
                if len(data["text"]) > BOARD_MAX_TEXT:
                    raise ValueError(f"the board holds {BOARD_MAX_TEXT:,} characters at most")
                board["text"] = data["text"]
            if "strokes" in data:
                board["strokes"] = clean_strokes(data.get("strokes"))
            board["updated_at"] = _now()
            _write_board(board)
        return {"saved": True, "updated_at": board["updated_at"], "strokes": len(board["strokes"]),
                "chars": len(board["text"])}

    def board_clear(self, what: object) -> dict:
        what = str(what or "all")
        if what not in BOARD_CLEAR:
            raise ValueError("clear all, text, sketch or thread")
        with self._board_lock:
            if what == "all":
                sealed_json.remove(board_path())
                board = clean_board({})
            else:
                board = clean_board(_read_board())
                board[{"text": "text", "sketch": "strokes", "thread": "thread"}[what]] = \
                    "" if what == "text" else []
                board["updated_at"] = _now()
                _write_board(board)
        return {"cleared": what, "board": board}

    def board_forget(self, index: object, at: object = "") -> dict:
        """Delete one entry of the board's conversation. The entry's time must still match (the thread can move
        while a menu is open), so a stale click never deletes a neighbour."""
        try:
            i = int(index)
        except (TypeError, ValueError):
            raise ValueError("entry index required") from None
        with self._board_lock:
            board = clean_board(_read_board())
            thread = board["thread"]
            if not 0 <= i < len(thread) or str(at or "") != thread[i]["at"]:
                raise ValueError("that entry isn't there any more")
            del thread[i]
            board["updated_at"] = _now()
            _write_board(board)
        return {"deleted": True, "board": board}

    def prefs(self) -> dict:
        with self._lock:
            if self._prefs is None:                 # read once (her keywords ask on every sentence), then kept current
                self._prefs = clean_prefs(_read_private(prefs_path()))
            return dict(self._prefs)

    def prefs_set(self, data: dict) -> dict:
        with self._lock:
            prefs = self.prefs()
            for key in ("nudges", "keywords", "barge"):
                if key in data:
                    prefs[key] = data.get(key) is True
            if "return_min" in data:
                prefs = clean_prefs({**prefs, "return_min": data.get("return_min")})
            _write_private(prefs_path(), prefs)
            self._prefs = dict(prefs)
            if "barge" in data and self._voice is not None and hasattr(self._voice, "barge"):
                self._voice.barge = self._barge_wanted()     # from the next time voice mode starts
            return prefs

    def board_send(self, text: object, image: object = None) -> dict:
        """Show her the board: its text and (optionally) the drawing as a PNG, in her chat. Her answer comes back as a
        `brain_board` event and is written on the board."""
        text = text if isinstance(text, str) else ""
        text = text.strip()[:BOARD_MAX_TEXT]
        if image is not None and image != "":
            if not isinstance(image, str) or len(image) > BOARD_MAX_IMAGE or not PNG_URL.match(image):
                raise ValueError("the drawing must be a PNG picture")
            try:
                base64.b64decode(image.split(",", 1)[1], validate=True)
            except (ValueError, IndexError):
                raise ValueError("the drawing isn't valid") from None
        else:
            image = None
        if not text and not image:
            raise ValueError("the board is empty: write or draw something first")
        if self._module() is None:
            raise ValueError(self.error or "her brain link isn't available here")
        holder: dict = {}
        with self._board_lock:
            if self._sending:
                raise ValueError("she's still reading the board")
            board = clean_board(_read_board())
            board["thread"] = clean_thread(board["thread"] + [{"who": "you", "text": text or "(my sketch)",
                                                               "at": _now(), "sketch": bool(image)}])
            board["updated_at"] = _now()
            _write_board(board)
            self._sending = True
            self._send_holder = holder
        prompt = ("[From the sketchboard in Cerys Desktop's Brain"
                  + (", with my drawing attached" if image else "")
                  + ". Your answer is written back on the board: a few plain sentences, no Markdown.]\n" + (text or "What do you make of my sketch?"))
        self._emit({"type": "brain_board", "event": "sending", "thread": board["thread"]})      # before she starts: a quick answer must not come first
        try:
            threading.Thread(target=self._send_turn, args=(prompt, image, holder), name="cerys-board-send",
                             daemon=True).start()
        except Exception:
            with self._board_lock:
                if self._send_holder is holder:
                    self._sending = False
            raise
        return {"sending": True, "thread": board["thread"]}

    def _send_turn(self, prompt: str, image: str | None, holder: dict, continue_after: int | None = None) -> None:
        reply = []
        error = ""
        try:
            client = self._client()
            kwargs = {"holder": holder}
            if continue_after:
                kwargs.update(continue_after=continue_after, conversation_id=self._board_cid)
                stream = client.chat(None, **kwargs)
            else:
                stream = client.chat(prompt, image=image, **kwargs)
            for ev in stream:
                kind = ev.get("type")
                if kind == "start" and isinstance(ev.get("conversation_id"), int):
                    self._board_cid = ev["conversation_id"]
                elif kind == "token":
                    reply.append(str(ev.get("text") or ""))
                elif kind == "pending":
                    card = self._card(ev)
                    if card["id"]:
                        self._board_pending[card["id"]] = card
                        self._emit({"type": "brain_voice", "event": "pending", "card": card})
                elif kind == "error":
                    error = "Something went wrong on her side"
        except Exception as exc:               # noqa: BLE001 - BrainError and friends: say so on the board
            error = str(exc)[:200] or type(exc).__name__
        text = CUES.sub("", "".join(reply)).strip()
        thread: list[dict] = []
        with self._board_lock:
            if self._send_holder is holder:
                self._sending = False
            if holder.get("cancelled"):
                return
            try:
                board = clean_board(_read_board())
            except Exception as exc:               # noqa: BLE001 - locked or unreadable board
                error = error or f"couldn't read the board ({exc})"
                board = None
            if board is not None:
                if text:
                    board["thread"] = clean_thread(board["thread"] + [{"who": "cerys", "text": text[:BOARD_MAX_REPLY],
                                                                       "at": _now()}])
                    board["updated_at"] = _now()
                    try:
                        _write_board(board)
                    except Exception as exc:       # noqa: BLE001
                        error = error or f"couldn't save her answer ({exc})"
                thread = board["thread"]
        if error and not text:
            self._emit({"type": "brain_board", "event": "error", "text": error})
        else:
            self._emit({"type": "brain_board", "event": "reply", "text": text, "thread": thread,
                        "error": error})

    def _card(self, ev: dict) -> dict:
        make = getattr(self._module(), "confirmation_card", None)
        if callable(make):
            try:
                card = make(ev)
                if isinstance(card, dict):
                    return card
            except Exception:                  # noqa: BLE001
                pass
        pid = ev.get("id")
        return {"id": pid if isinstance(pid, int) else 0, "title": "Confirm", "detail": str(ev.get("tool") or "")}

    def _board_decide(self, pid: int, allow: bool) -> dict:
        self._board_pending.pop(pid, None)
        client = self._client()
        try:
            r = client.confirm(pid) if allow else client.cancel(pid)
            ok = bool(r.get("ok", True)) if isinstance(r, dict) else True
        except Exception as exc:               # noqa: BLE001
            result = {"id": pid, "ok": False, "text": f"{'Confirmation' if allow else 'Cancel'} failed: {str(exc)[:120]}"}
            self._emit({"type": "brain_voice", "event": "pending_done", **result})
            return result
        result = {"id": pid, "ok": ok, "text": ("Confirmed" if ok else "Confirmation failed") if allow else "Cancelled"}
        self._emit({"type": "brain_voice", "event": "pending_done", **result})
        if allow and isinstance(r, dict) and r.get("can_continue"):
            holder: dict | None = None
            with self._board_lock:
                if not self._sending:
                    self._sending = True
                    holder = {}
                    self._send_holder = holder
            if holder is not None:
                try:
                    threading.Thread(target=self._send_turn, args=("", None, holder, pid),
                                     name="cerys-board-continue", daemon=True).start()
                except Exception:
                    with self._board_lock:
                        if self._send_holder is holder:
                            self._sending = False
                    raise
        return result

    def _stop_send(self) -> None:
        with self._board_lock:
            if not self._sending:
                return
            holder = self._send_holder
            holder["cancelled"] = True
        closer = getattr(self._module(), "close_stream", None) if self._link is not None else None
        if callable(closer):
            try:
                closer(holder)
            except Exception:              # noqa: BLE001
                pass

    def close(self) -> None:
        """Lock / quit: voice mode off (the mic closes), stop watching, and stop a sketchboard send mid-answer."""
        self._stop_send()
        self._board_pending.clear()
        with self._lock:
            self._watching = False
            if self._voice is not None and self._voice.on:
                try:
                    self._voice.stop()
                except Exception:              # noqa: BLE001
                    pass
            if self._feed is not None:
                try:
                    self._feed.stop()
                except Exception:              # noqa: BLE001
                    pass


def _quiet_desk_ears() -> None:
    """Voice mode needs the mic: if this process's own desk ears are listening (/listen in the Repl tab), stop them."""
    cerys = sys.modules.get("cerys")
    ears = getattr(cerys, "EARS", None)
    if ears is not None and getattr(ears, "listening", False):
        try:
            ears.stop(timeout=5)
        except Exception:                      # noqa: BLE001
            pass


# ---------------------------------------------------------------------------
# Demo: the same interface, no brain, no mic, no sound
# ---------------------------------------------------------------------------
class DemoLink:
    """Stands in for brain_link in --demo and the tests."""

    class BrainError(RuntimeError):
        pass

    VOICES = ["af_bella", "af_heart", "af_nicole", "am_michael", "bf_emma", "bm_george"]

    def __init__(self):
        self.current = "af_heart"
        self.sent: list[dict] = []
        link = self

        class BrainClient:
            def __init__(self, client: str = "cerys-desktop", **_kw):
                self.client = client

            def voices(self):
                return {"available": True, "voices": list(link.VOICES), "default": "af_heart",
                        "current": link.current}

            def set_voice(self, name):
                if name not in link.VOICES:
                    raise link.BrainError("unknown voice")
                link.current = name
                return name

            def chat(self, text=None, *, image=None, holder=None, **_kw):
                link.sent.append({"text": text, "image": bool(image)})
                yield {"type": "start", "conversation_id": 1}
                for word in ("Nice", " sketch.", " [chuckle]", " I", " see", " it."):
                    time.sleep(0.02)
                    yield {"type": "token", "text": word}
                yield {"type": "done"}

        self.BrainClient = BrainClient
        self.ActivityFeed = DemoFeed
        self.VoiceChat = DemoVoice


class DemoFeed:
    TOOLS = ["web_search", "read_file", "remember", "run_command", "list_dir", "fetch_url", "save_note"]

    def __init__(self, emit: Callable[[dict], None], **_kw):
        self.emit = emit
        self._stop = threading.Event()
        self._thread = None

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def start(self) -> None:
        if self.running:
            return
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, args=(self._stop,), daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _ev(self, **kw) -> None:
        self.emit({"type": "brain_activity", "src": "app", **kw})

    def _run(self, stop: threading.Event) -> None:
        rnd = random.Random(7)
        self._ev(kind="status", engine="awake", busy=False, voice="af_heart")
        while not stop.wait(rnd.uniform(2.5, 5.0)):
            self._ev(kind="turn", phase="start")
            for _ in range(rnd.randint(0, 2)):
                if stop.wait(0.4):
                    return
                name = rnd.choice(self.TOOLS)
                self._ev(kind="tool", phase="start", name=name)
                if stop.wait(rnd.uniform(0.4, 1.2)):
                    return
                self._ev(kind="tool", phase="done", name=name, ok=True)
            for _ in range(rnd.randint(4, 12)):
                if stop.wait(0.1):
                    return
                self._ev(kind="tokens", n=rnd.randint(8, 24))
            self._ev(kind="turn", phase="end")


class DemoVoice:
    """Walks through voice mode's states with made-up levels, like a short conversation."""

    LINES = ("The galaxy is about a hundred thousand light years across, give or take.",
             "Lisbon is lovely in spring, and the trams are worth the ride.")

    def __init__(self, emit: Callable[[dict], None], **kw):
        self.emit = emit
        self.on_say = kw.get("on_say")
        self._line = 0
        self.on = False
        self.state = "off"
        self.muted = False
        self.error = ""
        self.pending: dict[int, dict] = {}
        self._session = 0

    def status(self) -> dict:
        return {"on": self.on, "state": self.state, "muted": self.muted, "error": self.error,
                "pending": list(self.pending.values())}

    def _set(self, state: str) -> None:
        self.state = state
        self.emit({"type": "brain_voice", "event": "state", "state": state, "on": self.on, "muted": self.muted,
                   "error": self.error})

    def start(self) -> dict:
        if not self.on:
            self.on, self.error = True, ""
            self._session += 1
            self._set("connecting")
            threading.Thread(target=self._run, args=(self._session,), daemon=True).start()
        return self.status()

    def stop(self, reason: str = "") -> dict:
        if self.on:
            self.on = False
            self._session += 1
            self.error = reason
            self._set("off")
            self.emit({"type": "brain_voice", "event": "level", "v": 0})
        return self.status()

    def tap(self) -> dict:
        if not self.on:
            return self.start()
        if self.state == "muted":
            return self.set_muted(False)
        return self.status()

    def set_muted(self, muted: bool) -> dict:
        if self.on:
            self.muted = bool(muted)
            self._set("muted" if muted else "listening")
        return self.status()

    def preview(self, text: str = "") -> None:
        self.emit({"type": "brain_voice", "event": "clip", "env": [0.3, 0.7, 0.5, 0.8, 0.4, 0.6, 0.2] * 6,
                   "step_ms": 40, "filler": False})

    def decide(self, pid: int, allow: bool) -> dict:
        self.pending.pop(pid, None)
        result = {"id": pid, "ok": True, "text": "Confirmed" if allow else "Cancelled"}
        self.emit({"type": "brain_voice", "event": "pending_done", **result})
        return result

    def _run(self, session: int) -> None:
        rnd = random.Random(3)
        alive = lambda: self.on and session == self._session  # noqa: E731
        time.sleep(0.6)
        while alive():
            if self.muted:
                time.sleep(0.2)
                continue
            self._set("listening")
            for i in range(60):
                if not alive() or self.muted:
                    break
                talking = 20 <= i < 45
                if i == 20:
                    self._set("hearing")
                self.emit({"type": "brain_voice", "event": "level",
                           "v": round(rnd.uniform(0.25, 0.9) if talking else rnd.uniform(0.0, 0.05), 3)})
                time.sleep(0.064)
            if not alive() or self.muted:
                continue
            self._set("transcribing")
            time.sleep(0.5)
            self._set("thinking")
            time.sleep(1.2)
            if not alive():
                break
            self._set("speaking")
            env = [round(abs(rnd.gauss(0.45, 0.25)), 3) for _ in range(90)]
            self.emit({"type": "brain_voice", "event": "clip", "env": env, "step_ms": 40, "filler": False})
            if self.on_say is not None:
                self.on_say(self.LINES[self._line % len(self.LINES)], len(env) * 0.04)
                self._line += 1
            time.sleep(len(env) * 0.04)
