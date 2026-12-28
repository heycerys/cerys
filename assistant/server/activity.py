"""Her activity, live, for the Brain visualizer (Cerys Desktop's Cockpit): what kind of thing she is doing right now, never what.

One brain: the phone's chats, desktop voice mode and every desk process (the REPL, Cerys Desktop, the editor's panel, coding jobs)
report here, and whoever watches (GET /api/activity: the Cockpit's Brain module) gets one stream.

Privacy:
- An event is a kind and, for a tool, the tool's name. Never words, arguments, results, paths or addresses: `clean()`
  is a whitelist, and anything it doesn't know is dropped.
- Nothing is stored or logged. With nobody watching, an event is dropped at once.
- Subscribers are capped (MAX_WATCHERS) and each queue is bounded; a slow watcher loses old events, never the brain.

Event (as sent): {"type": "activity", "kind": K, "src": "app"|"desk"|"cerys-desktop-voice"|"door", ...}
  src "door" (server/door.py: a local tool using her model) adds "via", the tool's key name.
  turn    phase start|end        a reply starts or ends
  think                          reasoning (desk)
  tokens  n                      words being written (coalesced, at most every TOKEN_EVERY_S)
  tool    phase start|done, name, ok (done)
  pending name                   an action waits for a tap
  error                          a turn failed
  hear                           a voice chat heard speech start
  stt     phase start|done       speech being turned into text
  speak                          a sentence of her voice was made
  engine  state waking|awake|asleep|off
  voice   voice                  her shared voice changed (phone Settings or Cerys Desktop's Brain module)
  form    form, word, asked      she changed her shape in Cerys Desktop's Brain (the `shape` tool): a known form name, `asked`
                                 (bool: the owner asked for it), and for
                                 "word" the short word she spells (16 characters at most, letters, digits, spaces and
                                 light punctuation). It is something she chose to show on the owner's screen, not a
                                 conversation; like every event it is never stored or logged.
"""
import asyncio
import re
import threading
import time

KINDS = frozenset({"turn", "think", "tokens", "tool", "pending", "error", "hear", "stt", "speak", "engine", "voice",
                   "form"})
# Her shapes in Cerys Desktop's Brain (the same list as Cerys Desktop's ui/src/lib/brain/forms.js and desk/brain_link.py FORMS).
FORMS = ("brain", "core", "globe", "helix", "atom", "portal", "lattice", "heart", "galaxy", "starfield", "wormhole",
         "ocean", "terrain", "waveform", "rings", "constellation", "word", "sketch")
WORD = re.compile(r"^[^\W_]?[\w !?.,'&+-]{0,15}$")
PHASES = frozenset({"start", "end", "done"})
SOURCES = frozenset({"app", "desk", "cerys-desktop-voice", "door"})
ENGINE_STATES = frozenset({"waking", "awake", "asleep", "off"})
_TOOL_NAME = re.compile(r"^[a-z][a-z0-9_.-]{0,47}$")
VOICE_NAME = re.compile(r"^[a-z]{2}_[a-z0-9]{1,24}$")       # Kokoro's names: af_heart, bm_george
_VIA = re.compile(r"^[a-z][a-z0-9-]{0,23}$")                  # a model-door key's name (server/door.py KEY_NAME)

MAX_WATCHERS = 4
PHONE_WATCHERS = 2              # the phone's home-screen brain: a newer one replaces the oldest (a phone that slept
                                # without closing its stream never holds a slot, and never blocks Cerys Desktop's Brain)
QUEUE_MAX = 256
CLOSED = object()               # put in a replaced watcher's queue: its stream ends
TOKEN_EVERY_S = 0.1


class TooManyWatchers(Exception):
    pass


sinks: list = []                # called with every valid event and where it came from (server/agents.py); must be quick, never raise

_lock = threading.Lock()
_watchers: list[tuple[asyncio.AbstractEventLoop, asyncio.Queue, str]] = []   # (loop, queue, owner)


def source(value) -> str:
    """The X-Cerys-Client header (or a desk post) as a known source; anything else is the phone app."""
    value = (value or "").strip().lower()
    return value if value in SOURCES else "app"


def clean(ev) -> dict | None:
    """The whitelist. Only known kinds, fields and value shapes get through."""
    if not isinstance(ev, dict):
        return None
    kind = ev.get("kind")
    if kind not in KINDS:
        return None
    out = {"type": "activity", "kind": kind, "src": source(ev.get("src"))}
    if out["src"] == "door" and isinstance(ev.get("via"), str) and _VIA.match(ev["via"]):
        out["via"] = ev["via"]
    phase = ev.get("phase")
    if phase in PHASES:
        out["phase"] = phase
    if kind in ("tool", "pending"):
        name = ev.get("name")
        if isinstance(name, str) and _TOOL_NAME.match(name):
            out["name"] = name
        if kind == "tool" and isinstance(ev.get("ok"), bool):
            out["ok"] = ev["ok"]
    elif kind == "tokens":
        n = ev.get("n")
        out["n"] = max(1, min(n, 10_000)) if isinstance(n, int) and not isinstance(n, bool) else 1
    elif kind == "engine":
        if ev.get("state") not in ENGINE_STATES:
            return None
        out["state"] = ev["state"]
    elif kind == "voice":
        v = ev.get("voice")
        if not isinstance(v, str) or not VOICE_NAME.match(v):
            return None
        out["voice"] = v
    elif kind == "form":
        form = ev.get("form")
        if form not in FORMS:
            return None
        out["form"] = form
        if isinstance(ev.get("asked"), bool):
            out["asked"] = ev["asked"]                 # the owner asked for it (it stays like their own pick)
        if form == "word":
            word = clean_word(ev.get("word"))
            if not word:
                return None
            out["word"] = word
    return out


def clean_word(value) -> str:
    """A word she may spell in her Brain: at most 16 letters, digits, spaces and light punctuation; else ""."""
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    return text if 0 < len(text) <= 16 and WORD.match(text) and "_" not in text else ""


def watching() -> int:
    with _lock:
        return len(_watchers)


def publish(ev, origin: dict | None = None) -> bool:
    """Send one event to every watcher. Thread-safe (tools and TTS run in worker threads). True if it was valid. `origin`: which
    desk process it came from (device, session, project), for Agent View; it is not part of the event."""
    ev = clean(ev)
    if ev is None:
        return False
    for sink in sinks:
        try:
            sink(ev, origin)
        except Exception:  # noqa: BLE001 - a light must never stop her
            pass
    with _lock:
        targets = list(_watchers)
    for loop, q, _owner in targets:
        try:
            loop.call_soon_threadsafe(_put, q, ev)
        except RuntimeError:          # that watcher's loop is closed: it is on its way out
            pass
    return True


def _put(q: asyncio.Queue, ev: dict) -> None:
    if q.full():
        try:
            q.get_nowait()            # drop the oldest: a slow watcher never holds anything up
        except asyncio.QueueEmpty:
            pass
    try:
        q.put_nowait(ev)
    except asyncio.QueueFull:
        pass


def subscribe(owner: str = "") -> asyncio.Queue:
    """A queue for one watcher (call from the event loop that will read it). owner "phone": the phone's home-screen
    brain, at most PHONE_WATCHERS at a time; a new one replaces the oldest (whose queue gets CLOSED)."""
    loop = asyncio.get_running_loop()
    q: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_MAX)
    owner = "phone" if owner == "phone" else ""
    with _lock:
        if owner:
            mine = [w for w in _watchers if w[2] == owner]
            for old in mine[:max(0, len(mine) - PHONE_WATCHERS + 1)]:
                _watchers.remove(old)
                try:
                    old[0].call_soon_threadsafe(_close, old[1])
                except RuntimeError:
                    pass
        if len(_watchers) >= MAX_WATCHERS:
            raise TooManyWatchers
        _watchers.append((loop, q, owner))
    return q


def _close(q: asyncio.Queue) -> None:
    while True:
        try:
            q.put_nowait(CLOSED)
            return
        except asyncio.QueueFull:
            try:
                q.get_nowait()
            except asyncio.QueueEmpty:
                pass


def unsubscribe(q: asyncio.Queue) -> None:
    with _lock:
        _watchers[:] = [w for w in _watchers if w[1] is not q]


class Tokens:
    """Counts words as they stream and reports them at most every TOKEN_EVERY_S (her engine writes ~200/s)."""

    def __init__(self, src: str = "app", via: str | None = None):
        self.src, self.via, self.n, self.at = src, via, 0, 0.0

    def add(self, n: int = 1) -> None:
        self.n += n
        now = time.monotonic()
        if now - self.at >= TOKEN_EVERY_S:
            self.flush(now)

    def flush(self, now: float | None = None) -> None:
        if self.n:
            publish({"kind": "tokens", "n": self.n, "src": self.src, "via": self.via})
            self.n = 0
        self.at = time.monotonic() if now is None else now


def chat_event(ev: dict, src: str, tokens: Tokens) -> None:
    """Report one of the chat loop's UI events (llm.chat) as activity: its kind and tool name only."""
    t = ev.get("type")
    if t == "token":
        tokens.add()
    elif t == "tool":
        tokens.flush()
        publish({"kind": "tool", "phase": "start" if ev.get("phase") == "start" else "done",
                 "name": ev.get("name"), "ok": ev.get("ok"), "src": src})
    elif t == "pending":
        publish({"kind": "pending", "name": ev.get("tool"), "src": src})
    elif t == "error":
        publish({"kind": "error", "src": src})
