"""The desktop's link to the one brain (cerys.service): her live activity, and the phone's voice chat.

Everything here talks to the brain on 127.0.0.1:8190 the way the phone does: the token and the allowed login come from
config/secrets.toml, read in memory and never logged, shown or sent anywhere else.

- ActivityReporter: every desk process (the REPL, Cerys Desktop's Cockpit, the editor's panel, coding jobs) tells the brain what
  kind of thing she is doing (a turn, thinking, words, a tool's name) through POST /api/activity, so Cerys Desktop's Brain
  visualizer lights up for all of them. Never words or arguments. cerys.py hooks it into the rail
  (cerys_ui.ACTIVITY_TAP). CERYS_ACTIVITY=0 turns it off (the tests do).
- ActivityFeed: Cerys Desktop's Brain module watches GET /api/activity (the phone, desktop voice, every desk process) while the
  Brain tab is open or voice mode is on.
- VoiceChat: the phone's hands-free voice chat, on the desktop, through the same pipeline:
  - listening: the brain's /api/voice (Silero end-of-turn detection, faster-whisper), the same "pause before she
    answers" (end_silence_ms);
  - the reply: /api/chat into her latest conversation, the same chat as the phone (the owner's choice);
  - her voice: /api/tts with the one shared voice (picked on the phone or in Cerys Desktop), cues included;
  - the "one sec, checking" fillers, the chimes, the tap to answer now or to interrupt, mute, confirmation cards.
  The mic is the desk's measured-clean route (voice.json input_device, direct ALSA; PipeWire gives this USB mic a
  rumble). The wake listener hands the mic over while voice mode is on (MicClaim; wake_daemon.py).
  - barge-in (talk over her to interrupt): only with EchoCanceller, PipeWire's WebRTC echo canceller with
    noise suppression and a high-pass filter (for that rumble), up only while voice mode runs. Her voice plays through
    it and the mic is read from it, so she doesn't hear herself, as on the phone. Speech while she talks pauses her;
    the transcript decides: noise, a filler or her own words and she carries on from where she stopped, real words and
    she stops and answers them.

Privacy: mic audio stays in memory, goes to the brain only while she is listening (or, with barge-in, while voice mode
runs), and is dropped after each turn; nothing is written to disk. The UI gets states, sound levels and, for a
confirmation card, what the action will do; never the transcript or her reply. The host process (Cerys Desktop) can be handed
each sentence of hers as she starts saying it and your transcript (on_say / on_heard, in memory) to show her keywords
and to catch "stop showing the words" / "we're done"; it keeps neither.
"""

from __future__ import annotations

import collections
import io
import json
import os
import random
import re
import shutil
import signal
import subprocess
import threading
import time
import tomllib
import wave
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
SECRETS = ROOT / "config" / "secrets.toml"
DEFAULT_URL = "http://127.0.0.1:8190"


# ---------------------------------------------------------------------------
# The brain's address and keys
# ---------------------------------------------------------------------------
_secrets_cache: dict = {"key": None, "token": "", "login": ""}
_secrets_lock = threading.Lock()


def _secrets(path: Path) -> tuple[str, str]:
    """(token, allowed login) from secrets.toml, re-read when the file changes. Empty strings when missing."""
    with _secrets_lock:
        try:
            st = path.stat()
            key = (str(path), st.st_mtime_ns)
            if _secrets_cache["key"] != key:
                data = tomllib.loads(path.read_text(encoding="utf-8"))
                logins = data.get("allowed_logins") or []
                _secrets_cache.update(key=key, token=str(data.get("token") or ""),
                                      login=str(logins[0]) if logins else "")
        except (OSError, ValueError):
            _secrets_cache.update(key=None, token="", login="")
        return _secrets_cache["token"], _secrets_cache["login"]


_link_logged: dict[str, float] = {}


def _log_link(base: str) -> None:
    """Her brain on another of the owner's computers (this is the laptop): that they talk is one row an hour in the network log, as for her
    engine (config.py). Which words went is never in it. On the same computer there is nothing to log."""
    if time.monotonic() - _link_logged.get(base, float("-inf")) > 3600:
        import net_ledger
        _link_logged[base] = time.monotonic()
        net_ledger.record_url(base, "cerys.brain", "private", outcome="unknown")       # written before the answer is known


class BrainError(RuntimeError):
    """The brain said no or isn't there. The message is safe to show: never the token."""


class BrainClient:
    """The brain's HTTP API, as the phone uses it. `client` goes out as X-Cerys-Client (the activity feed's source)."""

    def __init__(self, base: str | None = None, *, client: str = "cerys-desktop-voice", secrets: Path | None = None,
                 transport=None):
        self.base = (base or os.environ.get("CERYS_BRAIN_URL") or DEFAULT_URL).rstrip("/")
        self.client = client
        self.secrets = Path(secrets) if secrets else SECRETS
        self.transport = transport          # tests: httpx.MockTransport

    def headers(self) -> dict:
        token, login = _secrets(self.secrets)
        if not token or not login:
            raise BrainError("the brain's token isn't set up on this computer")
        _log_link(self.base)
        return {"Authorization": f"Bearer {token}", "Tailscale-User-Login": login, "X-Cerys-Client": self.client}

    def _http(self, timeout):
        import httpx
        # trust_env=False: this is localhost; an environment proxy must never see her traffic.
        return httpx.Client(base_url=self.base, timeout=timeout, trust_env=False, transport=self.transport)

    @staticmethod
    def _raise_for(status: int, body: bytes) -> None:
        if status < 400:
            return
        if status == 401:
            raise BrainError("the brain refused the token")
        if status == 403:
            raise BrainError("the brain refused this login")
        detail = None
        try:
            j = json.loads(body or b"{}")
            detail = j.get("detail") or j.get("error")
        except (ValueError, AttributeError):
            pass
        raise BrainError(str(detail or f"the brain answered {status}")[:200])

    def request(self, method: str, path: str, body: dict | None = None, timeout: float = 10.0) -> dict:
        import httpx
        try:
            with self._http(timeout) as c:
                r = c.request(method, path, json=body, headers=self.headers())
        except httpx.HTTPError as e:
            raise BrainError(f"can't reach the brain ({type(e).__name__})") from None
        self._raise_for(r.status_code, r.content)
        try:
            return r.json()
        except ValueError:
            return {}

    def voices(self) -> dict:
        return self.request("GET", "/api/voices")

    def set_voice(self, name: str) -> str:
        return str(self.request("PUT", "/api/voices/current", {"voice": name}).get("current") or name)

    # One memory everywhere: the user's long-term memory lives in the brain. The desk
    # Repls read and change it here instead of a local file, so the laptop shares it too.
    def get_memory(self) -> str:
        return str(self.request("GET", "/api/memory", timeout=5).get("text") or "")

    def remember(self, text: str) -> str:
        return str(self.request("POST", "/api/memory/remember", {"text": text}, timeout=10).get("result") or "")

    def forget(self, text: str) -> str:
        return str(self.request("POST", "/api/memory/forget", {"text": text}, timeout=10).get("result") or "")

    def current_conversation(self) -> int | None:
        cid = self.request("GET", "/api/conversations").get("current")
        return cid if isinstance(cid, int) else None

    def warm(self, cid: int | None) -> None:
        if cid:
            self.request("POST", "/api/warm", {"conversation_id": cid}, timeout=5)

    def confirm(self, pid: int) -> dict:
        return self.request("POST", f"/api/pending/{int(pid)}/confirm", timeout=180)

    def cancel(self, pid: int) -> dict:
        return self.request("POST", f"/api/pending/{int(pid)}/cancel")

    def report(self, events: list[dict], origin: dict | None = None) -> None:
        self.request("POST", "/api/activity", {"events": events, **({"origin": origin} if origin else {})}, timeout=2)

    def tts(self, text: str) -> bytes:
        """One sentence of her voice as WAV (no voice named: the brain's shared choice)."""
        import httpx
        try:
            with self._http(httpx.Timeout(60, connect=5)) as c:
                r = c.post("/api/tts", json={"text": text, "format": "wav"}, headers=self.headers())
        except httpx.HTTPError as e:
            raise BrainError(f"can't reach the brain ({type(e).__name__})") from None
        self._raise_for(r.status_code, r.content)
        return r.content

    def stream(self, method: str, path: str, body: dict | None = None, *, holder: dict | None = None,
               read_timeout: float = 300.0):
        """Server-sent events as dicts. `holder["response"]` is set while streaming, so another thread can close it
        (an interrupt: the brain then stops and keeps what she had said)."""
        import httpx
        try:
            with self._http(httpx.Timeout(read_timeout, connect=5)) as c:
                with c.stream(method, path, json=body, headers=self.headers()) as r:
                    if r.status_code >= 400:
                        self._raise_for(r.status_code, r.read())
                    if holder is not None:
                        holder["response"] = r
                    for line in r.iter_lines():
                        if line.startswith("data:"):
                            try:
                                yield json.loads(line[5:])
                            except ValueError:
                                continue
        except httpx.HTTPError as e:
            if holder is not None and holder.get("closed"):
                return                          # we closed it on purpose
            raise BrainError(f"lost the brain ({type(e).__name__})") from None
        finally:
            if holder is not None:
                holder.pop("response", None)

    def chat(self, text: str | None = None, *, continue_after: int | None = None,
             conversation_id: int | None = None, holder: dict | None = None, image: str | None = None,
             voice: bool = False):
        """One reply, like the phone's: no conversation named = her latest one (the same chat as the phone).
        `image` is a base64 data: URL (the phone's photo field; Cerys Desktop's sketchboard sends its drawing this way).
        `voice` marks a speech transcript so the brain lets her infer obvious mishearings from context."""
        if continue_after:
            body: dict = {"conversation_id": conversation_id, "continue_after": int(continue_after)}
        else:
            body = {"text": text or ""}
            if conversation_id:
                body["conversation_id"] = conversation_id
            if image:
                body["image"] = image
            if voice:
                body["voice"] = True
        yield from self.stream("POST", "/api/chat", body, holder=holder)

    def activity(self, holder: dict | None = None):
        yield from self.stream("GET", "/api/activity", holder=holder, read_timeout=30)

    def ws_url(self) -> str:
        return re.sub(r"^http", "ws", self.base) + "/api/voice"

    def ws_headers(self) -> dict:
        h = self.headers()
        return {"Tailscale-User-Login": h["Tailscale-User-Login"], "X-Cerys-Client": self.client}

    def ws_token(self) -> str:
        return self.headers()["Authorization"][7:]


def close_stream(holder: dict) -> None:
    """Close a stream another thread is reading (see BrainClient.stream)."""
    holder["closed"] = True
    r = holder.get("response")
    if r is not None:
        try:
            r.close()
        except Exception:                       # noqa: BLE001 - it is going away either way
            pass


# ---------------------------------------------------------------------------
# Activity: desk processes report kinds; Cerys Desktop watches the feed
# ---------------------------------------------------------------------------
def _reporting_enabled() -> bool:
    return os.environ.get("CERYS_ACTIVITY", "1").strip().lower() not in ("0", "off", "false", "no")


# Her shapes in Cerys Desktop's Brain (the same list as the brain's server/activity.py FORMS and Cerys Desktop's lib/brain/forms.js).
FORMS = ("brain", "core", "globe", "helix", "atom", "portal", "lattice", "heart", "galaxy", "starfield", "wormhole",
         "ocean", "terrain", "waveform", "rings", "constellation", "word", "sketch")
_WORD = re.compile(r"^[^\W_]?[\w !?.,'&+-]{0,15}$")


def clean_word(value) -> str:
    """A word she may spell: at most 16 letters, digits, spaces and light punctuation; else ""."""
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    return text if 0 < len(text) <= 16 and _WORD.match(text) and "_" not in text else ""


def report_form(form: str, word: str = "", client: "BrainClient | None" = None, asked=False) -> str:
    """The desk's `shape` tool: ask Cerys Desktop's Brain to show her as `form`, through the brain's activity feed (a form name,
    and for "word" the word; never stored). Returns a short line for her."""
    form = (form or "").strip().lower()
    if form not in FORMS:
        return f"Unknown form. Use one of: {', '.join(FORMS)}"
    event = {"kind": "form", "form": form, "asked": asked is True or str(asked).strip().lower() in ("true", "1", "yes")}
    if form == "word":
        clean = clean_word(word)
        if not clean:
            return "A word is required: at most 16 letters, digits, spaces and light punctuation."
        event["word"] = clean
    if not _reporting_enabled():
        return "Shape changes are switched off here (CERYS_ACTIVITY=0)."
    try:
        (client or BrainClient(client="desk")).report([event])
    except Exception as e:                      # noqa: BLE001 - her brain may be away; say so
        return f"Couldn't reach her brain to change shape ({type(e).__name__})."
    shown = f'"{event["word"]}"' if form == "word" else form
    return f"Done: Cerys Desktop's Brain (when it's open) now shows you as {shown}; it returns to your brain after a while."


def _origin() -> dict:
    """Which of her desk processes this is, for Agent View (server/agents.py): this computer's name, the process, the project
    folder's own name, and which frontend. No path."""
    import socket
    import sys
    main = next((m for m in (sys.modules.get("cerys"), sys.modules.get("__main__")) if hasattr(m, "WORK_DIR")), None)
    cockpit = any(name in sys.modules for name in ("apps.cockpit.gateway", "gateway"))
    title = "Cerys in Cerys Desktop" if cockpit else "Cerys on a job" if getattr(main, "NONINTERACTIVE", False) else "Cerys's Repl"
    return {"device": re.sub(r"[^\w.-]", "-", socket.gethostname().split(".")[0])[:40], "pid": os.getpid(), "title": title,
            "project": Path(str(getattr(main, "WORK_DIR", "") or os.getcwd())).name[:60]}


class ActivityReporter:
    """Turns the rail's events into activity kinds and sends them to the brain in small batches, off the agent's
    thread. Best effort: a missing brain costs nothing (it tries again after a pause) and never slows a turn."""

    FLUSH_S = 0.12
    RETRY_S = 5.0
    MAX_QUEUE = 256

    def __init__(self, client: BrainClient | None = None, enabled: bool | None = None):
        self.enabled = _reporting_enabled() if enabled is None else enabled
        self._client = client
        self._lock = threading.Lock()
        self._events: collections.deque = collections.deque(maxlen=self.MAX_QUEUE)
        self._tokens = 0
        self._tool = ""
        self._wake = threading.Event()
        self._thread: threading.Thread | None = None
        self._down_until = 0.0

    def tap(self, event: dict) -> None:
        """Called by the rail for every event (cerys_ui.ACTIVITY_TAP). Fast, and never raises."""
        if not self.enabled:
            return
        try:
            kind = event.get("type")
            with self._lock:
                if kind == "assistant_delta":
                    self._tokens += 1
                else:
                    mapped = self._map(kind, event)
                    if mapped is None:
                        return
                    self._take_tokens()
                    self._events.append(mapped)
                self._ensure_thread()
            self._wake.set()
        except Exception:                       # noqa: BLE001 - never break the agent loop
            pass

    def _map(self, kind, event) -> dict | None:
        if kind == "turn_start":
            return {"kind": "turn", "phase": "start"}
        if kind == "turn_end":
            return {"kind": "turn", "phase": "end"}
        if kind == "thinking":
            return {"kind": "think"}
        if kind == "tool_call":
            self._tool = str(event.get("name") or "")[:48]
            return {"kind": "tool", "phase": "start", "name": self._tool}
        if kind == "tool_result":
            return {"kind": "tool", "phase": "done", "name": self._tool, "ok": not bool(event.get("failed"))}
        if kind == "approval":
            return {"kind": "pending", "name": self._tool}
        return None

    def _take_tokens(self) -> None:
        if self._tokens:
            self._events.append({"kind": "tokens", "n": self._tokens})
            self._tokens = 0

    def _ensure_thread(self) -> None:
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._run, name="cerys-activity", daemon=True)
            self._thread.start()

    def drain(self) -> list[dict]:
        with self._lock:
            self._take_tokens()
            batch = list(self._events)
            self._events.clear()
        return batch

    def _run(self) -> None:
        while True:
            self._wake.wait()                   # asleep until the rail has something
            time.sleep(self.FLUSH_S)            # gather a few events (and words) into one post
            self._wake.clear()
            batch = self.drain()
            if not batch:
                continue
            if time.monotonic() < self._down_until:
                continue                        # the brain is away: drop, don't pile up
            try:
                if self._client is None:
                    self._client = BrainClient(client="desk")
                for i in range(0, len(batch), 64):
                    self._client.report(batch[i:i + 64], _origin())
            except Exception:                   # noqa: BLE001 - best effort
                self._down_until = time.monotonic() + self.RETRY_S


REPORTER = ActivityReporter()


class ActivityFeed:
    """The brain's live activity for Cerys Desktop's Brain module. Runs while someone watches; reconnects by itself.
    Her own voice mode's hearing and speaking are drawn from the exact sound levels instead (skip_own)."""

    OWN_KINDS = frozenset({"hear", "stt", "speak"})

    def __init__(self, emit, brain: BrainClient | None = None, own_src: str = "cerys-desktop-voice"):
        self.emit = emit
        self.brain = brain or BrainClient(client="cerys-desktop")
        self.own_src = own_src
        self._stop = threading.Event()
        self._holder: dict = {}
        self._thread: threading.Thread | None = None
        self.connected = False

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive() and not self._stop.is_set()

    def start(self) -> None:
        if self.running:
            return
        self._stop = threading.Event()
        self._holder = {}
        self._thread = threading.Thread(target=self._run, args=(self._stop, self._holder),
                                        name="cerys-brain-feed", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        close_stream(self._holder)

    def _run(self, stop: threading.Event, holder: dict) -> None:
        delay = 1.0
        while not stop.is_set():
            try:
                for ev in self.brain.activity(holder=holder):
                    if stop.is_set():
                        break
                    if not self.connected:
                        self.connected = True
                        delay = 1.0
                    if ev.get("kind") in self.OWN_KINDS and ev.get("src") == self.own_src:
                        continue
                    self.emit({**ev, "type": "brain_activity"})
            except Exception:                   # noqa: BLE001 - the brain may restart; try again
                pass
            if stop.is_set():
                break
            if self.connected or delay == 1.0:
                self.emit({"type": "brain_activity", "kind": "status", "engine": "unknown", "brain": "away"})
            self.connected = False
            stop.wait(delay)
            delay = min(delay * 2, 15.0)
            holder.pop("closed", None)


# ---------------------------------------------------------------------------
# Sound: playback, levels, chimes
# ---------------------------------------------------------------------------
STEP_MS = 40          # her voice's level envelope: one value per 40 ms


def wav_pcm(data: bytes) -> tuple[np.ndarray, int]:
    """16-bit mono samples and the rate from a WAV (the brain's /api/tts with format wav)."""
    with wave.open(io.BytesIO(data)) as w:
        if w.getsampwidth() != 2:
            raise ValueError("expected 16-bit audio")
        sr, ch = w.getframerate(), w.getnchannels()
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2")
    if ch > 1:
        pcm = pcm.reshape(-1, ch).mean(axis=1).astype("<i2")
    return pcm, sr


def envelope(pcm: np.ndarray, sr: int, step_ms: int = STEP_MS) -> list[float]:
    """How loud she is every step_ms, 0..1, for the Brain's pulse (speech at the brain's -16 dBFS sits near 0.6)."""
    n = max(1, int(sr * step_ms / 1000))
    frames = len(pcm) // n
    if not frames:
        return []
    x = pcm[: frames * n].astype(np.float32).reshape(frames, n) / 32768.0
    rms = np.sqrt((x * x).mean(axis=1))
    return [round(float(v), 3) for v in np.clip((rms / 0.25) ** 0.7, 0.0, 1.0)]


def level(frame: np.ndarray) -> float:
    """A mic frame's level, 0..1, scaled like the phone's orb."""
    if not len(frame):
        return 0.0
    x = frame.astype(np.float32) / 32768.0
    return round(min(1.0, float(np.sqrt((x * x).mean())) * 8), 3)


def player_cmd(sr: int, device: str | None = None) -> list[str] | None:
    """The desktop's sound server (PipeWire answers PulseAudio's paplay here), raw 16-bit mono from stdin. A device is
    a PipeWire sink by name (the echo canceller's, for barge-in)."""
    if shutil.which("paplay"):
        return ["paplay", "--raw", "--format=s16le", "--rate", str(sr), "--channels", "1",
                "--client-name=Cerys", "--stream-name=Cerys"] + ([f"--device={device}"] if device else [])
    if shutil.which("pw-play"):
        return ["pw-play", "--format", "s16", "--rate", str(sr), "--channels", "1"] + \
            (["--target", device] if device else []) + ["-"]
    if shutil.which("aplay") and not device:
        return ["aplay", "-q", "-f", "S16_LE", "-r", str(sr), "-c", "1", "-t", "raw"]
    return None


class Player:
    """Plays one clip at a time and blocks until it ends; stop() cuts it off at once (an interrupt)."""

    def __init__(self, cmd=player_cmd, popen=subprocess.Popen):
        self._cmd = cmd
        self._popen = popen
        self._proc = None
        self._lock = threading.Lock()
        self._stopped = 0
        self.device: str | None = None          # a named sink (the echo canceller's), else the default

    def play(self, pcm: np.ndarray, sr: int) -> bool:
        cmd = self._cmd(sr, self.device) if self.device else self._cmd(sr)
        if cmd is None:
            return False
        with self._lock:
            stopped = self._stopped
            proc = self._popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            self._proc = proc
        try:
            proc.stdin.write(np.ascontiguousarray(pcm, dtype="<i2").tobytes())
            proc.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass
        try:
            rc = proc.wait(timeout=max(5.0, len(pcm) / max(sr, 1) + 10))
        except subprocess.TimeoutExpired:
            proc.kill()
            rc = -1
        with self._lock:
            if self._proc is proc:
                self._proc = None
            return rc == 0 and stopped == self._stopped

    def stop(self) -> None:
        with self._lock:
            self._stopped += 1
            proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=1)
            except subprocess.TimeoutExpired:
                proc.kill()


EARCONS = {"on": ([(523, 0.0), (784, 0.1)], 0.12), "off": ([(784, 0.0), (523, 0.1)], 0.12),
           "heard": ([(988, 0.0)], 0.05)}


def earcon(kind: str, sr: int = 24000) -> np.ndarray:
    """The phone's chimes: on, off, and "heard you"."""
    notes, peak = EARCONS[kind]
    out = np.zeros(int((max(at for _, at in notes) + 0.22) * sr), dtype=np.float32)
    t = np.arange(int(0.2 * sr)) / sr
    env = np.where(t < 0.02, t / 0.02, np.exp(-(t - 0.02) * 38))
    for freq, at in notes:
        start = int(at * sr)
        out[start:start + len(t)] += (peak * np.sin(2 * np.pi * freq * t) * env).astype(np.float32)
    return (np.clip(out, -1, 1) * 32767).astype("<i2")


# ---------------------------------------------------------------------------
# Her speech, sentence by sentence (the phone's Chunker and Speaker)
# ---------------------------------------------------------------------------
class Chunker:
    """Streamed text into speakable chunks, as the phone does: the first sentence alone (fast first audio), later
    sentences grouped to ~120 characters (fewer TTS calls)."""

    _SENTENCE = re.compile(r"([\s\S]*?[.!?…:;][\"')\]]*)(\s+)|([\s\S]*?)\n+")
    _BOUNDARY = re.compile(r"[.!?…][\"')\]]*\s|\n")
    _FIRST_CLAUSE = re.compile(r"^([^\n.!?…:;]*?,)(\s+)(\w+)")
    _CLAUSE_STARTERS = frozenset({"and", "but", "so", "then", "or", "yet", "because", "while", "which",
                                  "that", "with", "plus", "also", "though", "although", "however",
                                  "after", "before", "when", "if"})

    def __init__(self):
        self.buf = ""
        self.first = True

    def push(self, text: str) -> list[str]:
        self.buf += text
        out: list[str] = []
        while True:
            if self.first:
                # Start speaking a long first clause at a comma before a real clause starter.
                c = self._FIRST_CLAUSE.match(self.buf)
                if (c and len(c.group(1).strip()) >= 12
                        and c.group(3).lower() in self._CLAUSE_STARTERS):
                    out.append(c.group(1).strip())
                    self.buf = self.buf[len(c.group(1)) + len(c.group(2)):]
                    self.first = False
                    continue
            m = self._SENTENCE.match(self.buf)
            if not m:
                break
            sentence = (m.group(1) or m.group(3) or "").strip()
            min_len = 12 if self.first else 120
            if len(sentence) < min_len and m.group(3) is None:
                nb = self._BOUNDARY.search(self.buf, m.end())
                if nb is None:
                    break
                joined = self.buf[: nb.start() + 1]
                out.append(joined.strip())
                self.buf = self.buf[len(joined):]
            else:
                if sentence:
                    out.append(sentence)
                self.buf = self.buf[m.end():]
            self.first = False
        return out

    def flush(self) -> list[str]:
        rest, self.buf = self.buf.strip(), ""
        return [rest] if rest else []


WEB_TOOLS = frozenset({"web_search", "fetch_url", "show_image"})
FILLERS = ("One sec, checking.", "Let me look that up.", "On it, checking now.")
TOOL_FILLERS = ("One sec.", "On it.", "Doing that now.")


def _ready(value):
    """A future that is already done (a clip we have, put back in the queue)."""
    fut: Future = Future()
    fut.set_result(value)
    return fut


def resume_at(pcm: np.ndarray, sr: int, played_s: float, back_s: float = 0.35, look_s: float = 0.4) -> int:
    """Where to pick a cut-off sentence back up: a little before where she stopped, at the quietest 20 ms just before
    that (a gap between words), so she never restarts mid-syllable."""
    i = int(max(0.0, played_s - back_s) * sr)
    win, lo = max(1, int(0.02 * sr)), max(0, i - int(look_s * sr))
    if i - lo >= win:
        seg = pcm[lo:i].astype(np.float32)
        k = len(seg) // win
        energy = (seg[: k * win].reshape(k, win) ** 2).mean(axis=1)
        i = lo + int(np.argmin(energy)) * win
    return max(0, min(i, len(pcm)))


class Speaker:
    """Each sentence is fetched from the brain's /api/tts as soon as it is known (the next one is ready while this one
    plays) and played in order. stop() cuts her off and drops what was queued. hold() pauses her (barge-in: someone
    may be talking) and resume() carries on from just before where she stopped."""

    OUT_LATENCY_S = 0.12                        # roughly what the sound server buffers before we hear it

    def __init__(self, brain: BrainClient, player: Player, on_clip=None, on_idle=None, on_text=None):
        self.brain, self.player = brain, player
        self.on_clip = on_clip                  # (envelope, step_ms, filler) as a clip starts
        self.on_idle = on_idle                  # nothing left to say
        self.on_text = on_text                  # (text, seconds) as a sentence of hers starts (not fillers/local lines)
        self.on_first_audio = None              # one-shot, per turn (not for a filler)
        self._q: collections.deque = collections.deque()
        self._lock = threading.Lock()
        self._gen = 0
        self._playing = False
        self._held = False
        self._go = threading.Event()
        self._go.set()
        self._now: tuple | None = None          # (pcm, sr, started, text) while a clip plays
        self._cut: tuple | None = None          # what a hold cut off, and when
        self._held_at = 0.0
        self._said: collections.deque = collections.deque(maxlen=12)   # (when, text): the echo check
        self._pool = ThreadPoolExecutor(max_workers=2, thread_name_prefix="cerys-tts")

    def _fetch(self, text: str):
        return wav_pcm(self.brain.tts(text))

    def enqueue(self, text: str, *, filler: bool = False, pcm: tuple | None = None, say: bool | None = None) -> None:
        text = (text or "").strip()
        if not text and pcm is None:
            return
        say = (not filler) if say is None else bool(say)
        with self._lock:
            if pcm is not None:
                fut = self._pool.submit(lambda: pcm)
            else:
                fut = self._pool.submit(self._fetch, text)
            self._q.append((fut, filler, text, say))
            self._start()

    def _start(self) -> None:
        """With the lock held: a player thread, unless one is running (or waiting out a hold)."""
        if not self._playing:
            self._playing = True
            threading.Thread(target=self._run, args=(self._gen,), name="cerys-speaker", daemon=True).start()

    def _run(self, gen: int) -> None:
        while True:
            self._go.wait()
            with self._lock:
                if gen != self._gen:
                    return
                if not self._q:
                    self._playing = False
                    break
                fut, filler, text, say = self._q.popleft()
            try:
                pcm, sr = fut.result(timeout=60)
            except Exception:                   # noqa: BLE001 - a sentence that couldn't be made is skipped
                continue
            with self._lock:
                if gen != self._gen:
                    return
                if self._held:                  # held while this one was being made: keep it for resume()
                    self._q.appendleft((_ready((pcm, sr)), filler, text, say))
                    continue
                self._now = (pcm, sr, time.monotonic(), text)
            if self.on_clip is not None:
                self.on_clip(envelope(pcm, sr), STEP_MS, filler)
            if say and text and self.on_text is not None:
                try:
                    self.on_text(text, len(pcm) / max(sr, 1))
                except Exception:               # noqa: BLE001 - the host's display never stops her voice
                    pass
            if not filler and self.on_first_audio is not None:
                cb, self.on_first_audio = self.on_first_audio, None
                cb()
            if text:
                self._said.append((time.monotonic(), text))
            ok = self.player.play(pcm, sr)
            with self._lock:
                now, self._now = self._now, None
                if self._held and not ok and now is not None and gen == self._gen:
                    self._cut = now
        if self.on_idle is not None:
            self.on_idle()

    def hold(self) -> None:
        """Pause her now (someone may be talking over her). Nothing is dropped; the reply keeps arriving."""
        with self._lock:
            if self._held:
                return
            self._held = True
            self._held_at = time.monotonic()
            self._go.clear()
        self.player.stop()

    def resume(self) -> None:
        """It was nothing (noise, a cough, her own echo): carry on from just before where she stopped."""
        with self._lock:
            if not self._held:
                return
            self._held = False
            cut, self._cut = self._cut, None
            if cut is not None:
                pcm, sr, started, text = cut
                played = max(0.0, self._held_at - started - self.OUT_LATENCY_S)
                rest = pcm[resume_at(pcm, sr, played):]
                if len(rest) > 0.15 * sr:
                    self._q.appendleft((_ready((rest, sr)), False, text, False))
            if self._q:
                self._start()
            self._go.set()

    @property
    def held(self) -> bool:
        return self._held

    def recent(self, seconds: float = 15.0) -> str:
        """What she said lately (and what a hold cut off): to tell her own echo from someone talking."""
        cutoff = time.monotonic() - seconds
        with self._lock:
            parts = [text for at, text in self._said if at >= cutoff]
            for item in (self._now, self._cut):
                if item is not None:
                    parts.append(item[3])
        return " ".join(parts)

    def stop(self) -> None:
        with self._lock:
            self._gen += 1
            self._q.clear()
            self._playing = False
            self._held = False
            self._cut = None
            self._go.set()
        self.player.stop()

    @property
    def busy(self) -> bool:
        with self._lock:
            return self._playing or bool(self._q)


# ---------------------------------------------------------------------------
# The mic: hand-over with the wake listener
# ---------------------------------------------------------------------------
def runtime_dir() -> Path:
    """$XDG_RUNTIME_DIR/cerys (never .../cerys/: that is Cerys Desktop's kernel)."""
    base = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return Path(base) / "cerys"


class MicBusy(RuntimeError):
    """Another voice session already has the mic (see MicClaim)."""


class MicClaim:
    """One voice session at a time. While voice mode is on, a small owner-only file holds this process's id and kind,
    and the wake listener gives the mic up (wake_daemon.py checks it every second). A claim whose process is gone
    counts for nothing.

    kind "cerys-desktop": Cerys Desktop's Brain voice mode (the owner turned it on, so it wins): a headless wake session that holds the
    claim is asked to stop (SIGTERM, only if that process really is cerys_voice.py). kind "wake": the headless session
    started by the wake word: it doesn't start while another session holds the claim (MicBusy). Two sessions at once
    both heard every sentence and sent it twice, and two answers then raced each other on the desktop."""

    STOP_WAIT_S = 3.0

    def __init__(self, path: Path | None = None, kind: str = "cerys-desktop"):
        self.path = path or runtime_dir() / "mic.claim"
        self.kind = kind

    def take(self) -> None:
        holder = claim_holder(self.path)
        if holder is not None and holder[0] != os.getpid():
            pid, kind = holder
            if self.kind == "wake":
                raise MicBusy("another voice session is already listening")
            if kind == "wake" and _is_wake_session(pid):
                _stop_process(pid, self.STOP_WAIT_S)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        tmp = self.path.with_suffix(f".{os.getpid()}.tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(f"{os.getpid()} {self.kind}")
        os.replace(tmp, self.path)

    def release(self) -> None:
        try:
            if self.path.read_text().split()[0] == str(os.getpid()):
                self.path.unlink()
        except (OSError, ValueError, IndexError):
            pass


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def claim_holder(path: Path | None = None) -> tuple[int, str] | None:
    """(pid, kind) of the live process holding the voice-mode claim, or None. An old claim without a kind is Cerys Desktop's."""
    path = path or runtime_dir() / "mic.claim"
    try:
        parts = path.read_text().split()
        pid = int(parts[0])
    except (OSError, ValueError, IndexError):
        return None
    if pid <= 0 or not _pid_alive(pid):
        return None
    return pid, (parts[1] if len(parts) > 1 else "cerys-desktop")


def mic_claimed(path: Path | None = None) -> bool:
    """True while a live process holds the voice-mode claim (the wake listener then leaves the mic alone)."""
    return claim_holder(path) is not None


def _is_wake_session(pid: int) -> bool:
    """Is `pid` the headless wake voice session (cerys_voice.py), and ours? Nothing else is ever stopped."""
    try:
        if os.stat(f"/proc/{pid}").st_uid != os.getuid():
            return False
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes().split(b"\0")
    except OSError:
        return False
    return any(part.endswith(b"cerys_voice.py") for part in cmdline)


def _stop_process(pid: int, wait_s: float) -> None:
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        return
    deadline = time.monotonic() + wait_s
    while time.monotonic() < deadline and _pid_alive(pid) and _is_wake_session(pid):
        time.sleep(0.05)


def input_device() -> str | None:
    """The desk's capture device (voice.json input_device), e.g. plughw:CARD=Talk."""
    try:
        import voice as voice_mod
        return voice_mod.load_config().get("input_device") or None
    except Exception:                           # noqa: BLE001
        return None


def default_source(device: str | None, fallback: str | None):
    import listen
    return listen.ArecordSource(device=device, fallback=fallback)


# ---------------------------------------------------------------------------
# Barge-in's ears: PipeWire's echo canceller, only while voice mode runs
# ---------------------------------------------------------------------------
LIB_DIRS = ("/usr/lib", "/usr/lib64", "/usr/lib/x86_64-linux-gnu", "/usr/lib/aarch64-linux-gnu")


def _pdeathsig() -> None:
    """In the child: die with the parent (a crashed Cerys Desktop never leaves the canceller's nodes behind)."""
    try:
        import ctypes
        import signal
        ctypes.CDLL("libc.so.6", use_errno=True).prctl(1, signal.SIGTERM)   # PR_SET_PDEATHSIG
    except Exception:                           # noqa: BLE001 - best effort; stop() still ends it
        pass


class EchoCanceller:
    """PipeWire's WebRTC echo canceller (with noise suppression and a high-pass filter) as one `pipewire -c` child
    process: a virtual sink her voice plays into, and a virtual source that is the mic minus her voice and steady
    noise. Up only while voice mode runs with barge-in; stop() (or Cerys Desktop dying) removes both nodes. The real mic and
    speaker are the voice.json card (else the default source) and the default sink. Nothing is recorded or stored;
    the config is an owner-only file in the runtime folder, deleted on stop."""

    WAIT_S = 3.0

    def __init__(self, *, popen=subprocess.Popen, run=subprocess.run, runtime: Path | None = None):
        self._popen, self._run = popen, run
        self._runtime = runtime
        self._proc = None
        self._conf: Path | None = None
        tag = f"cerys.ec.{os.getpid()}"
        self.source, self.sink = f"{tag}.source", f"{tag}.sink"
        self.error = ""

    @staticmethod
    def available() -> str:
        """Why it can't run here ("" when it can)."""
        if os.environ.get("CERYS_NO_ECHO_CANCEL") == "1":
            return "the echo canceller is switched off (CERYS_NO_ECHO_CANCEL=1)"
        for tool in ("pipewire", "pactl", "parecord", "paplay"):
            if not shutil.which(tool):
                return f"{tool} isn't installed"
        for rel in ("pipewire-0.3/libpipewire-module-echo-cancel.so", "spa-0.2/aec/libspa-aec-webrtc.so"):
            if not any(Path(d, rel).is_file() for d in LIB_DIRS):
                return f"PipeWire's WebRTC echo canceller isn't installed ({Path(rel).name})"
        return ""

    def _pactl(self, *args: str) -> str:
        try:
            r = self._run(["pactl", *args], capture_output=True, text=True, timeout=4)
        except Exception:                       # noqa: BLE001
            return ""
        return r.stdout if r.returncode == 0 else ""

    def _mic_node(self, device: str | None) -> str:
        """The PipeWire source for the desk's ALSA card (plughw:CARD=Talk → the one whose card is "Talk")."""
        m = re.search(r"CARD=([^,]+)", device or "")
        if m:
            try:
                for src in json.loads(self._pactl("-f", "json", "list", "sources") or "[]"):
                    props = src.get("properties") or {}
                    if src.get("monitor_source") or str(src.get("name", "")).endswith(".monitor"):
                        continue
                    if m.group(1) in (props.get("alsa.id"), props.get("alsa.card_name"), props.get("api.alsa.card.name")):
                        return str(src.get("name") or "")
            except (ValueError, TypeError, AttributeError):
                pass
        return self._pactl("get-default-source").strip()

    def config(self, mic: str, speaker: str) -> str:
        q = lambda v: json.dumps(str(v))                                       # noqa: E731
        return f"""context.properties = {{ log.level = 0 }}
context.spa-libs = {{
    audio.convert.* = audioconvert/libspa-audioconvert
    support.*       = support/libspa-support
}}
context.modules = [
    {{ name = libpipewire-module-rt args = {{ }} flags = [ ifexists nofail ] }}
    {{ name = libpipewire-module-protocol-native }}
    {{ name = libpipewire-module-client-node }}
    {{ name = libpipewire-module-adapter }}
    {{ name = libpipewire-module-echo-cancel
      args = {{
        library.name = aec/libspa-aec-webrtc
        monitor.mode = false
        aec.args = {{ webrtc.noise_suppression = true webrtc.high_pass_filter = true webrtc.gain_control = false
                     webrtc.extended_filter = true webrtc.delay_agnostic = true }}
        capture.props  = {{ node.name = {q(self.source + ".capture")} target.object = {q(mic)}
                           node.dont-fallback = true node.passive = true }}
        source.props   = {{ node.name = {q(self.source)} node.description = "Cerys voice mode (echo cancelled mic)"
                           priority.session = 1 priority.driver = 1 }}
        sink.props     = {{ node.name = {q(self.sink)} node.description = "Cerys voice mode (her voice)"
                           priority.session = 1 priority.driver = 1 }}
        playback.props = {{ node.name = {q(self.sink + ".playback")} target.object = {q(speaker)}
                           node.dont-fallback = true node.passive = true }}
      }}
    }}
]
"""

    def _up(self) -> bool:
        return self.source in self._pactl("list", "short", "sources") and \
            self.sink in self._pactl("list", "short", "sinks")

    def start(self, device: str | None = None) -> bool:
        self.stop()
        why = self.available()
        if why:
            self.error = why
            return False
        mic, speaker = self._mic_node(device), self._pactl("get-default-sink").strip()
        if not mic or not speaker:
            self.error = "PipeWire didn't name a mic and a speaker"
            return False
        folder = self._runtime or runtime_dir()
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(folder, 0o700)
        conf = folder / f"echo-cancel-{os.getpid()}.conf"
        fd = os.open(conf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(self.config(mic, speaker))
        self._conf = conf
        try:
            self._proc = self._popen(["pipewire", "-c", str(conf)], stdin=subprocess.DEVNULL,
                                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, preexec_fn=_pdeathsig)
        except OSError as e:
            self.error = f"the echo canceller didn't start ({e.strerror or e})"
            self.stop()
            return False
        deadline = time.monotonic() + self.WAIT_S
        while time.monotonic() < deadline:
            if self._proc.poll() is not None:
                break
            if self._up():
                self.error = ""
                return True
            time.sleep(0.15)
        self.error = "the echo canceller didn't come up"
        self.stop()
        return False

    def alive(self) -> bool:
        return self._proc is not None and self._proc.poll() is None and self._up()

    def stop(self) -> None:
        proc, self._proc = self._proc, None
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
        conf, self._conf = self._conf, None
        if conf is not None:
            try:
                conf.unlink()
            except OSError:
                pass


class PulseSource:
    """The mic through a named PipeWire source (the echo canceller's): raw 16 kHz mono, like listen.ArecordSource."""

    WAIT_S = 2.5

    def __init__(self, name: str, popen=subprocess.Popen):
        self.name = name
        self._popen = popen

    def frames(self):
        import listen
        cmd = ["parecord", "--raw", f"--device={self.name}", f"--rate={listen.SAMPLE_RATE}", "--channels=1",
               "--format=s16le", "--latency-msec=30", "--client-name=Cerys", "--stream-name=Cerys voice mode"]
        proc = self._popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        try:
            import select
            if not select.select([proc.stdout], [], [], self.WAIT_S)[0]:
                raise listen.MicError("the echo-cancelled mic sent no sound")
            chunk = proc.stdout.read(listen.FRAME * 2)
            while chunk and len(chunk) == listen.FRAME * 2:
                yield np.frombuffer(chunk, dtype="<i2")
                chunk = proc.stdout.read(listen.FRAME * 2)
            raise listen.MicError("the echo-cancelled mic stopped")
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
            try:
                proc.stdout.close()
            except Exception:                   # noqa: BLE001
                pass


def default_ws_connect(url: str, headers: dict):
    from websockets.sync.client import connect
    # proxy=None: never an environment proxy; compression off: it's audio.
    return connect(url, additional_headers=headers, open_timeout=5, proxy=None, compression=None,
                   max_size=2 ** 20, ping_interval=20, ping_timeout=20, close_timeout=2)


# ---------------------------------------------------------------------------
# Voice chat (the phone's, on the desktop)
# ---------------------------------------------------------------------------
TOOL_LABEL = {
    "web_search": "Searched the web", "fetch_url": "Read a web page", "show_image": "Finding a picture", "save_note": "Saved a note",
    "write_file": "Wrote a file", "start_job": "Started a coding job", "stop_job": "Stopped a coding job",
    "start_new_project": "New project", "run_command": "Ran a command",
    "planner_change": "A change in the Planner", "planner_delete": "Deleting from the Planner",
    "schedule_task": "Setting up a scheduled task", "list_scheduled_tasks": "Checking scheduled tasks",
}


def confirmation_card(ev: dict) -> dict:
    """What a waiting action will do, the way the phone's card says it (the owner must see it to decide)."""
    tool = str(ev.get("tool") or "action")
    a = ev.get("args") if isinstance(ev.get("args"), dict) else {}
    shown = a.get("_shown") if isinstance(a.get("_shown"), dict) else {}
    if shown.get("question"):          # built by the brain from what is really stored, or what would be sent
        lines = [str(shown["question"])]
    elif tool == "run_command":
        lines = [f"On {a.get('host') or 'desktop'}: {a.get('command') or '?'}", f"Folder: {a.get('cwd') or '~ (home)'}",
                 "Runs as you, stopped after 2 minutes."]
    elif tool == "fetch_url":
        lines = [f"Open this web page: {a.get('url') or '?'}",
                 "She read your files earlier in this answer, so check the address carries nothing private."]
    elif tool == "start_new_project":
        files = a.get("files")
        planned = ", ".join(map(str, files)) if isinstance(files, list) else (files or "as needed")
        lines = [f"New folder: {a.get('path') or '?'}", f"Planned files: {planned}", f"Agent: {a.get('agent') or '?'}",
                 f"What: {a.get('description') or ''}", "A new git repository will be created there."]
    else:
        lines = [str(ev.get("summary") or (f"Project {a.get('project')}, agent {a.get('agent') or '?'}"
                                             if a.get("project") else "Waiting for approval."))]
    title = f"{TOOL_LABEL.get(tool, tool.replace('_', ' ').capitalize())} needs your confirmation"
    return {"id": int(ev.get("id") or 0), "tool": tool, "title": title, "detail": "\n".join(lines)[:8000 if shown else 800]}


_WORDS = re.compile(r"[a-z0-9']+")
# What a speech model makes of a cough, a chair or silence, plus the sounds people make while listening: not words
# to stop her for.
NOT_WORDS = frozenset({"uh", "um", "umm", "mm", "mmm", "hmm", "hm", "mhm", "ah", "oh", "er", "eh", "uh-huh", "huh",
                       "you", "thank you", "thanks", "thanks for watching", "bye", "okay", "ok", "yeah", "yes", "right",
                       "so", "the", "a", "i"})


def real_words(text: str) -> bool:
    """Whether a barge-in transcript is someone talking to her (not a cough, a filler or a listening noise)."""
    clean = " ".join(_WORDS.findall((text or "").lower()))
    if not clean or clean in NOT_WORDS:
        return False
    return any(len(w) >= 2 and w not in NOT_WORDS for w in clean.split())


def is_echo(text: str, said: str) -> bool:
    """Whether a transcript is mostly her own words coming back through the mic."""
    words = [w for w in _WORDS.findall((text or "").lower()) if len(w) >= 2]
    if not words:
        return True
    hers = set(_WORDS.findall((said or "").lower()))
    return bool(hers) and sum(w in hers for w in words) / len(words) >= 0.6


class VoiceChat:
    """Hands-free voice chat with the brain, half duplex like the phone (she never hears herself): listen, she thinks,
    she speaks, listen again. emit() gets {"type": "brain_voice", ...} events for the UI."""

    STATES = ("off", "connecting", "listening", "hearing", "transcribing", "thinking", "speaking", "muted", "lost",
              "reconnecting")
    MIC_WAIT_S = 3.0          # how long to wait for the wake listener to hand the raw mic over
    BATCH_FRAMES = 3          # 3 x 32 ms per WebSocket message (~100 ms, like the phone)
    LEVEL_EVERY = 2           # a level for the UI every 64 ms
    PING_S = 10.0

    HOLD_MAX_S = 10.0         # a barge-in pause that never became words resumes her after this
    FALSE_LIMIT = 3           # this many false alarms within FALSE_WINDOW_S and barge-in rests until the next turn
    FALSE_WINDOW_S = 30.0

    def __init__(self, emit, *, brain: BrainClient | None = None, source=default_source, player: Player | None = None,
                 chimes: Player | None = None, ws_connect=default_ws_connect, claim: MicClaim | None = None,
                 device=input_device, end_silence_ms: int = 700, before_mic=None, barge: bool = False,
                 echo_cancel=EchoCanceller, pulse_source=PulseSource, on_say=None, on_heard=None):
        self.emit = emit
        self.brain = brain or BrainClient(client="cerys-desktop-voice")
        self._source = source
        self.player = player or Player()
        self.chimes = chimes or Player()        # its own: stopping her voice never cuts a chime
        self._ws_connect = ws_connect
        self.claim = claim or MicClaim()
        self._device = device
        self.end_silence_ms = int(end_silence_ms)
        self.before_mic = before_mic            # e.g. stop the desk's own ears in this process
        self.barge = bool(barge)                # wanted: talk over her to interrupt (needs the echo canceller)
        self._ec_factory = echo_cancel          # None: barge-in never runs (no way to keep her out of the mic)
        self._pulse_source = pulse_source
        self.ec = None
        self.barge_live = False                 # barge-in this session (the echo canceller is up)
        self.barge_why = ""
        self._holding = False
        self._hold_timer: threading.Timer | None = None
        self._false: collections.deque = collections.deque(maxlen=8)
        self._barge_rest = False                # too many false alarms: no barge-in until the next turn
        self.on_say = on_say                    # (text, seconds) as she starts a sentence of her reply
        self.on_heard = on_heard                # (text) -> None | str | {"say", "then"}: the host handled it
        self._stop_after = False
        self._lock = threading.RLock()
        self.on = False
        self.state = "off"
        self.muted = False
        self.error = ""
        self.phase = "idle"                     # her reply: idle / thinking / speaking (the phone's S.phase)
        self._session = 0
        self._ws = None
        self._ws_lock = threading.Lock()
        self._sending = False
        self._mic_ok = False
        self._last_frame = 0.0
        self._cid: int | None = None
        self._chat_gen = 0
        self._chat_holder: dict = {}
        self._chat_done = True
        self._resume_timer: threading.Timer | None = None
        self._last_warm = 0.0
        self.pending: dict[int, dict] = {}
        self.speaker = Speaker(self.brain, self.player, on_clip=self._on_clip, on_idle=self._on_speaker_idle,
                               on_text=self._on_text)

    # -- the UI's view -------------------------------------------------
    def status(self) -> dict:
        with self._lock:
            return {"on": self.on, "state": self.state, "muted": self.muted, "error": self.error,
                    "pending": list(self.pending.values()), "barge": self.barge_live, "barge_why": self.barge_why}

    def _on_text(self, text: str, seconds: float) -> None:
        if self.on_say is not None and self.on:
            self.on_say(text, seconds)

    def _set_state(self, state: str, error: str | None = None) -> None:
        with self._lock:
            self.state = state
            if error is not None:
                self.error = error
            ev = {"type": "brain_voice", "event": "state", "state": state, "on": self.on, "muted": self.muted,
                  "error": self.error}
        self.emit(ev)

    def _on_clip(self, env: list[float], step_ms: int, filler: bool) -> None:
        self.emit({"type": "brain_voice", "event": "clip", "env": env, "step_ms": step_ms, "filler": filler})

    def _chime(self, kind: str) -> None:
        self.emit({"type": "brain_voice", "event": "earcon", "kind": kind})
        threading.Thread(target=self.chimes.play, args=(earcon(kind), 24000), daemon=True).start()

    # -- start / stop --------------------------------------------------
    def start(self) -> dict:
        with self._lock:
            if self.on:
                return self.status()
            self.on, self.muted, self.error = True, False, ""
            self._session += 1
            session = self._session
        self._set_state("connecting")
        threading.Thread(target=self._main, args=(session,), name="cerys-voice", daemon=True).start()
        return self.status()

    def stop(self, reason: str = "") -> dict:
        with self._lock:
            if not self.on:
                return self.status()
            self.on = False
            self._session += 1
            self._sending = False
            ws, self._ws = self._ws, None
            if self._resume_timer:
                self._resume_timer.cancel()
        self._abort_chat()
        self._end_hold()
        self.speaker.stop()
        if ws is not None:
            try:
                ws.close()
            except Exception:                   # noqa: BLE001
                pass
        self._stop_ec()
        self.claim.release()
        self._chime("off")
        self.phase = "idle"
        self._set_state("off", error=reason)
        self.emit({"type": "brain_voice", "event": "level", "v": 0})
        return self.status()

    def set_muted(self, muted: bool) -> dict:
        with self._lock:
            if not self.on:
                return self.status()
            self.muted = bool(muted)
        if self.muted:
            self._pause_listening()
            if self.state in ("listening", "hearing"):
                self._set_state("muted")
            else:
                self._set_state(self.state)
        elif self.phase == "idle":
            self._listen()
        else:
            if self._barging():
                self._barge_listen()
            self._set_state(self.state)
        return self.status()

    def tap(self) -> dict:
        """The orb: start; answer now (you're done talking); interrupt her; unmute; get the mic back."""
        if not self.on:
            return self.start()
        state = self.state
        if state in ("listening", "hearing"):
            self._ws_send({"type": "flush"})
        elif state in ("thinking", "speaking"):
            self.interrupt()
        elif state == "muted":
            self.set_muted(False)
        elif state == "lost":
            threading.Thread(target=self._reopen_mic, args=(self._session,), daemon=True).start()
        return self.status()

    def interrupt(self) -> None:
        self._end_hold()
        self.speaker.stop()
        self._abort_chat()
        self._set_phase("idle")

    # -- barge-in: speech while she talks pauses her; the transcript decides --
    def _barging(self) -> bool:
        return self.barge_live and not self._barge_rest

    def _end_hold(self) -> None:
        with self._lock:
            self._holding = False
            timer, self._hold_timer = self._hold_timer, None
        if timer is not None:
            timer.cancel()

    def _barge_hold(self) -> None:
        """Someone may be talking over her: pause her (nothing is dropped) while the brain hears it out."""
        with self._lock:
            if self._holding:
                return
            self._holding = True
            session = self._session
            self._hold_timer = threading.Timer(self.HOLD_MAX_S, lambda: self._alive(session) and
                                               self._barge_release("no words came"))
            self._hold_timer.daemon = True
            self._hold_timer.start()
        self.speaker.hold()
        self._set_state("hearing")

    def _barge_release(self, why: str = "") -> None:
        """It was nothing (noise, a cough, her own echo): she carries on from just before where she stopped."""
        with self._lock:
            if not self._holding:
                return
        self._end_hold()
        now = time.monotonic()
        self._false.append(now)
        if sum(1 for t in self._false if now - t <= self.FALSE_WINDOW_S) >= self.FALSE_LIMIT:
            self._barge_rest = True             # a noisy room: let her finish this reply; a tap still interrupts
            self.emit({"type": "brain_voice", "event": "barge", "on": False, "why": "noisy",
                       "text": "Too much noise to tell you from the room; tap to interrupt for now."})
        self.speaker.resume()
        if not self.on:
            return
        if self._chat_done and not self.speaker.busy:
            self._set_phase("idle")
            return
        self._set_state("speaking" if self.phase == "speaking" else "thinking")
        if self._barging():
            self._barge_listen()
        else:
            self._pause_listening()

    def _barge_decide(self, text: str) -> None:
        if not real_words(text) or is_echo(text, self.speaker.recent()):
            self._barge_release("not words" if not real_words(text) else "her own voice")
            return
        self._end_hold()                        # real words: she stops and answers them
        self.speaker.stop()
        self._abort_chat()
        self.phase = "idle"
        self.error = ""
        self._chime("heard")
        self._heard(text)

    def _heard(self, text: str) -> None:
        """Your words: the host may handle them (a display command); else they are her next turn."""
        handled = None
        if self.on_heard is not None:
            try:
                handled = self.on_heard(text)
            except Exception:                   # noqa: BLE001 - the host's commands never eat your words
                handled = None
        if handled:
            say = handled if isinstance(handled, str) else str(handled.get("say") or "") \
                if isinstance(handled, dict) else ""
            then = handled.get("then") if isinstance(handled, dict) else None
            self._say_local(say, stop_after=then == "stop")
            return
        threading.Thread(target=self._turn, kwargs={"text": text}, name="cerys-voice-turn", daemon=True).start()

    def _say_local(self, text: str, *, stop_after: bool = False) -> None:
        """A short line of hers that isn't from her brain (e.g. "Okay, no more words"), then listen again (or stop)."""
        self._stop_after = stop_after
        if not text:
            if stop_after:
                self.stop()
            else:
                self._listen()
            return
        self.speaker.stop()
        self._chat_done = True
        self._set_phase("speaking")
        self.speaker.enqueue(text, say=False)

    def preview(self, text: str = "Cerys here. This is how I sound now.") -> None:
        """Say a line in her current voice (the voice dropdown). In voice mode she stops listening while she says it."""
        if self.on and self.phase != "idle":
            return
        self.speaker.stop()
        if self.on:
            self._chat_done = True
            self._set_phase("speaking")
        self.speaker.enqueue(text)

    # -- confirmation cards --------------------------------------------
    def decide(self, pid: int, allow: bool) -> dict:
        card = self.pending.pop(int(pid), None)
        if not allow:
            try:
                self.brain.cancel(pid)
                result = {"id": pid, "ok": True, "text": "Cancelled"}
            except BrainError as e:
                result = {"id": pid, "ok": False, "text": str(e)}
            self.emit({"type": "brain_voice", "event": "pending_done", **result})
            return result
        try:
            r = self.brain.confirm(pid)
        except BrainError as e:
            result = {"id": pid, "ok": False, "text": f"Confirmation failed: {e}"}
            self.emit({"type": "brain_voice", "event": "pending_done", **result})
            return result
        result = {"id": pid, "ok": bool(r.get("ok")), "text": "Confirmed" if r.get("ok") else "Confirmation failed"}
        self.emit({"type": "brain_voice", "event": "pending_done", **result})
        cid = r.get("conversation_id")
        if r.get("can_continue") and cid and (self._cid is None or cid == self._cid) and card is not None:
            self._cid = cid
            threading.Thread(target=self._turn, kwargs={"continue_after": int(pid)}, daemon=True).start()
        return result

    # -- the session ---------------------------------------------------
    def _alive(self, session: int) -> bool:
        return self.on and session == self._session

    def _main(self, session: int) -> None:
        try:
            if self.before_mic is not None:
                try:
                    self.before_mic()
                except Exception:               # noqa: BLE001
                    pass
            try:
                self.claim.take()
            except MicBusy as e:
                if self._alive(session):
                    self.stop(str(e).capitalize())
                return
            if not self._open_mic(session):
                return
            ok, err, _fatal = self._connect(session)
            if not ok:
                if self._alive(session):
                    self.stop(err)
                return
            self._chime("on")
            threading.Thread(target=self._warm, daemon=True).start()
            self._ws_loop(session)
        except Exception as e:                  # noqa: BLE001 - say so instead of dying quietly
            if self._alive(session):
                self.stop(f"Voice mode stopped: {type(e).__name__}")

    def _warm(self) -> None:
        try:
            cid = self.brain.current_conversation()
            if isinstance(cid, int):
                self._cid = cid
            self._last_warm = time.monotonic()
            self.brain.warm(cid if isinstance(cid, int) else self._cid)
        except Exception:                       # noqa: BLE001 - a head start, nothing more
            pass

    # mic
    def _open_mic(self, session: int) -> bool:
        device = self._device() if callable(self._device) else self._device
        deadline = time.monotonic() + self.MIC_WAIT_S
        last = "no capture device"
        while self._alive(session):
            late = time.monotonic() >= deadline
            frames = None
            try:
                src = self._source(device, "pipewire" if late or not device else None)
                frames = src.frames()
                first = next(frames)
            except StopIteration:
                first = None
            except Exception as e:              # noqa: BLE001 - listen.MicError: busy, gone
                first, last = None, str(e)[:160]
            if first is not None:
                if self.barge:
                    frames, first = self._with_echo_cancel(device, frames, first)
                    if first is None:
                        time.sleep(0.3)
                        continue
                self._mic_ok = True
                self._last_frame = time.monotonic()
                threading.Thread(target=self._mic_loop, args=(session, frames, first),
                                 name="cerys-voice-mic", daemon=True).start()
                return True
            if late:
                self.stop(f"Can't open the mic: {last}")
                return False
            time.sleep(0.3)                     # the wake listener lets go within about a second
        return False

    def _mic_loop(self, session: int, frames, first) -> None:
        batch: list[np.ndarray] = []
        n = 0
        err = ""
        quiet = False
        try:
            for frame in _chain(first, frames):
                if not self._alive(session):
                    break
                self._last_frame = time.monotonic()
                live = self._sending and not self.muted
                n += 1
                if n % self.LEVEL_EVERY == 0 and (live or not quiet):
                    self.emit({"type": "brain_voice", "event": "level", "v": level(frame) if live else 0})
                    quiet = not live
                if not live:
                    batch.clear()
                    continue
                batch.append(frame)
                if len(batch) >= self.BATCH_FRAMES:
                    data = np.concatenate(batch).astype("<i2").tobytes()
                    batch.clear()
                    self._ws_send(data)
        except Exception as e:                  # noqa: BLE001 - arecord died / device gone
            err = str(e)[:160]
        finally:
            close = getattr(frames, "close", None)
            if close is not None:
                try:
                    close()
                except Exception:               # noqa: BLE001
                    pass
        if self._alive(session):
            self._mic_ok = False
            self._sending = False
            self._ws_send({"type": "pause"})
            if self.state in ("listening", "hearing", "transcribing"):
                self._set_state("lost", error=err or "The mic stopped")

    def _with_echo_cancel(self, device, frames, first):
        """The raw mic is free (the wake listener let go): put the echo canceller between it and her voice and read the
        mic from it. If it can't run, barge-in is off for this session and the raw mic stays."""
        self._stop_ec()
        why = "no echo canceller" if self._ec_factory is None else ""
        ec = None
        if not why:
            ec = self._ec_factory()
            why = ec.available()
        if not why:
            close = getattr(frames, "close", None)
            if close is not None:
                close()                         # let go of the raw device: PipeWire takes it
            if ec.start(device):
                try:
                    ec_frames = self._pulse_source(ec.source).frames()
                    ec_first = next(ec_frames)
                    self.ec, self.barge_live, self.barge_why = ec, True, ""
                    self.player.device = self.chimes.device = ec.sink
                    self.emit({"type": "brain_voice", "event": "barge", "on": True})
                    return ec_frames, ec_first
                except Exception as e:          # noqa: BLE001 - listen.MicError: no sound through it
                    why = str(e)[:160] or "the echo-cancelled mic sent no sound"
                    ec.stop()
            else:
                why = ec.error or "the echo canceller didn't start"
            try:                                # back to the raw mic, without barge-in
                frames = self._source(device, None).frames()
                first = next(frames)
            except Exception:                   # noqa: BLE001 - _open_mic tries again
                frames, first = None, None
        self.barge_live, self.barge_why = False, why
        self.emit({"type": "brain_voice", "event": "barge", "on": False, "why": why,
                   "text": f"Voice interrupt is off this time: {why}. Tap to interrupt."})
        return frames, first

    def _stop_ec(self) -> None:
        ec, self.ec = self.ec, None
        self.barge_live = False
        self.player.device = self.chimes.device = None
        if ec is not None:
            ec.stop()

    def _reopen_mic(self, session: int) -> None:
        if self._open_mic(session) and self.phase == "idle":
            self.error = ""
            self._listen()

    # websocket
    def _ws_send(self, msg) -> None:
        ws = self._ws
        if ws is None:
            return
        try:
            with self._ws_lock:
                ws.send(msg if isinstance(msg, (bytes, bytearray)) else json.dumps(msg))
        except Exception:                       # noqa: BLE001 - the reader notices the close
            pass

    REFUSED = {4401: "The brain refused the token", 4403: "The brain refused this computer",
               4429: "Voice chat is already open on two devices"}

    def _connect(self, session: int) -> tuple[bool, str, bool]:
        """Open the brain's voice socket. (ok, error, fatal): a refusal is fatal, a missing brain is worth a retry."""
        try:
            ws = self._ws_connect(self.brain.ws_url(), self.brain.ws_headers())
        except BrainError as e:
            return False, str(e), True
        except Exception as e:                  # noqa: BLE001 - refused handshake (403) or nobody there
            status = getattr(getattr(e, "response", None), "status_code", None)
            if status == 403:
                return False, self.REFUSED[4403], True
            return False, "Can't reach the brain", False
        try:
            ws.send(json.dumps({"type": "auth", "token": self.brain.ws_token()}))
            ws.send(json.dumps(self._config_msg()))
            first = json.loads(ws.recv(timeout=8))
        except Exception as e:                  # noqa: BLE001
            try:
                ws.close()
            except Exception:                   # noqa: BLE001
                pass
            code = getattr(getattr(e, "rcvd", None), "code", None)
            if code in self.REFUSED:
                return False, self.REFUSED[code], True
            return False, "The brain didn't start voice chat", False
        if first.get("type") != "ready" or not self._alive(session):
            try:
                ws.close()
            except Exception:                   # noqa: BLE001
                pass
            return False, "The brain didn't start voice chat", False
        self._ws = ws
        if self.phase == "idle":
            self._listen()
        else:
            self._set_state("speaking" if self.phase == "speaking" else "thinking")
        return True, "", False

    def _config_msg(self) -> dict:
        msg = {"type": "config", "end_silence_ms": self.end_silence_ms}
        if isinstance(self._cid, int):
            msg["conversation_id"] = self._cid
        return msg

    def _ws_loop(self, session: int) -> None:
        last_ping = time.monotonic()
        retries = 0
        while self._alive(session):
            ws = self._ws
            try:
                raw = ws.recv(timeout=1.0)
            except TimeoutError:
                raw = None
            except Exception as e:              # noqa: BLE001 - closed
                if not self._alive(session):
                    return
                code = getattr(getattr(e, "rcvd", None), "code", None)
                if code == 4408:
                    self.stop("Voice mode turned off after a quiet spell.")
                    return
                if code in self.REFUSED:
                    self.stop(self.REFUSED[code])
                    return
                with self._lock:
                    self._ws = None
                self._sending = False
                ok, err, fatal = False, "", False
                while self._alive(session) and retries < 6 and not ok and not fatal:
                    self._set_state("reconnecting")
                    time.sleep(min(8.0, 0.5 * 2 ** retries))
                    retries += 1
                    if self._alive(session):
                        ok, err, fatal = self._connect(session)
                if not ok:
                    if self._alive(session):
                        self.stop(err if fatal else "Voice mode lost the connection to the brain.")
                    return
                retries = 0
                continue
            now = time.monotonic()
            if now - last_ping >= self.PING_S:
                last_ping = now
                self._ws_send({"type": "ping"})
                if self._sending and self._mic_ok and now - self._last_frame > 4:
                    self._mic_ok = False
                    self._set_state("lost", error="The mic stopped sending sound")
            if raw is None:
                continue
            try:
                m = json.loads(raw)
            except (TypeError, ValueError):
                continue
            self._on_ws(m)

    def _on_ws(self, m: dict) -> None:
        t = m.get("type")
        if t == "speech_start":
            if self._holding:
                pass
            elif self.state in ("listening", "hearing"):
                self._set_state("hearing")
            elif self._barging() and self.phase in ("thinking", "speaking"):
                self._barge_hold()
            # Warm the model and the prompt prefix while the user is still talking. The brain dedupes
            # repeat calls for the same conversation state, so this is safe on every turn.
            threading.Thread(target=self._warm, daemon=True).start()
        elif t == "noise":
            if self._holding:
                self._barge_release("noise")
            elif self.state == "hearing":
                self._set_state("listening")
        elif t == "transcribing":
            self._sending = False
            self._set_state("transcribing")
            if not self._holding:               # a pause may still turn out to be nothing: no chime yet
                self._chime("heard")
        elif t == "ignored":
            if self._holding:
                self._barge_release("ignored")
            else:
                self._listen()
        elif t == "transcript":
            text = str(m.get("text") or "")
            if self._holding:
                self._barge_decide(text)
            else:
                self._heard(text)
        elif t == "timeout":
            self.stop("Voice mode turned off after a quiet spell.")

    # listening
    def _listen(self) -> None:
        with self._lock:
            if self._resume_timer:
                self._resume_timer.cancel()
                self._resume_timer = None
            if not self.on:
                return
            if self.muted:
                self._sending = False
                state = "muted"
            elif not self._mic_ok:
                self._sending = False
                state = "lost"
            elif self._ws is None:
                return
            else:
                state = "listening"
        if state == "listening":
            self._ws_send({"type": "resume"})
            self._sending = True
        self._set_state(state)

    def _pause_listening(self) -> None:
        self._sending = False
        self._ws_send({"type": "pause"})

    def _barge_listen(self) -> None:
        """Keep the mic streaming to the brain's VAD while she thinks/speaks (barge-in), without changing the label."""
        if not self.on or self.muted or not self._mic_ok or self._ws is None:
            self._sending = False
            return
        self._ws_send({"type": "resume"})
        self._sending = True

    def _set_phase(self, phase: str) -> None:
        self.phase = phase
        if not self.on:
            return
        if phase in ("thinking", "speaking"):
            if not self._holding:
                self._set_state(phase)
            if self._barging():
                self._barge_listen()
            else:
                self._pause_listening()
        else:
            with self._lock:
                if self._resume_timer:
                    self._resume_timer.cancel()
                self._resume_timer = threading.Timer(0.06, self._listen)
                self._resume_timer.daemon = True
                self._resume_timer.start()

    # a reply
    def _abort_chat(self) -> None:
        with self._lock:
            self._chat_gen += 1
            holder, self._chat_holder = self._chat_holder, {}
            self._chat_done = True
        close_stream(holder)

    def _on_speaker_idle(self) -> None:
        if self._holding or self.speaker.held:
            return
        if self._stop_after and self._chat_done and not self.speaker.busy:
            self._stop_after = False
            self.stop()
            return
        if self._chat_done and not self.speaker.busy and self.phase != "idle":
            self._set_phase("idle")

    def _turn(self, text: str | None = None, continue_after: int | None = None) -> None:
        self._end_hold()
        self._barge_rest = False                # a new turn: barge-in may listen again
        self._stop_after = False
        self.speaker.stop()
        with self._lock:
            self._chat_gen += 1
            gen = self._chat_gen
            holder = self._chat_holder = {}
            self._chat_done = False
        self._set_phase("thinking")
        chunker = Chunker()
        filler_said = said_any = False
        filler_timer: threading.Timer | None = None
        filler_lock = threading.Lock()

        def cancel_filler() -> None:
            nonlocal filler_timer
            with filler_lock:
                if filler_timer is not None:
                    filler_timer.cancel()
                    filler_timer = None

        def say_filler(tool_name: str | None = None) -> None:
            nonlocal filler_said
            with self._lock:
                alive = gen == self._chat_gen and self.on
            if not alive or filler_said or said_any:
                return
            filler_said = True
            pool = FILLERS if tool_name in WEB_TOOLS else TOOL_FILLERS
            self.speaker.enqueue(random.choice(pool), filler=True)

        def schedule_filler(tool_name: str) -> None:
            nonlocal filler_timer
            if filler_said or said_any:
                return
            with filler_lock:
                if filler_timer is not None:
                    return

                def fire():
                    nonlocal filler_timer
                    with filler_lock:
                        filler_timer = None
                    say_filler(tool_name)

                timer = threading.Timer(0.4, fire)
                timer.daemon = True
                filler_timer = timer
                timer.start()

        def first_audio():
            if gen == self._chat_gen:
                self._set_phase("speaking")
        self.speaker.on_first_audio = first_audio
        failed = ""
        try:
            for ev in self.brain.chat(text, continue_after=continue_after,
                                      conversation_id=self._cid if continue_after else None, holder=holder,
                                      voice=bool(text)):
                if gen != self._chat_gen:
                    break
                t = ev.get("type")
                if t == "start":
                    if isinstance(ev.get("conversation_id"), int):
                        changed = self._cid != ev["conversation_id"]
                        self._cid = ev["conversation_id"]
                        if changed:
                            self._ws_send(self._config_msg())
                elif t == "token":
                    cancel_filler()
                    piece = str(ev.get("text") or "")
                    said_any = said_any or bool(piece.strip())
                    for s in chunker.push(piece):
                        self.speaker.enqueue(s)
                elif t == "tool":
                    if ev.get("phase") == "start" and not filler_said and not said_any:
                        name = ev.get("name")
                        if name in WEB_TOOLS:
                            say_filler(name)
                        else:
                            schedule_filler(name)
                elif t == "pending":
                    card = confirmation_card(ev)
                    if card["id"]:
                        self.pending[card["id"]] = card
                        self.emit({"type": "brain_voice", "event": "pending", "card": card})
                elif t == "error":
                    failed = "Something went wrong on her side"
        except BrainError as e:
            failed = str(e)
        except Exception as e:                  # noqa: BLE001
            failed = f"Something went wrong ({type(e).__name__})"
        cancel_filler()
        if gen != self._chat_gen:
            return
        for s in chunker.flush():
            self.speaker.enqueue(s)
        self._chat_done = True
        if failed:
            self.error = failed
            self.emit({"type": "brain_voice", "event": "error", "text": failed})
        if not self.speaker.busy and not self._holding:
            self._set_phase("idle")


def _chain(first, rest):
    yield first
    yield from rest
