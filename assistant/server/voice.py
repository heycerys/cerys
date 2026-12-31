"""Hands-free voice chat over a WebSocket.

The app streams the microphone here while voice chat is on. The server finds where each spoken
turn ends (Silero VAD), transcribes it, and sends the text back. The app then runs the normal chat
and TTS path, and tells the server to listen again once Cerys has finished talking (half duplex,
so she never hears herself).

Turn-taking (the same ideas as Claude/ChatGPT voice): as soon as you pause, a speculative
transcription of the utterance starts in the background while the endpointer is still waiting.
When it finishes, the server checks whether it sounds like a finished thought: if so the turn ends
at `end_silence_ms` (or as soon as the transcript is ready); if it trails off ("and...", "the...",
a comma) the pause is extended to `extend_silence_ms` so a natural mid-thought pause isn't cut in
half. A contextual initial_prompt (the previous exchange + common names) and a small local
transcript fixer improve names, paths and technical words. An utterance may be reused from the
speculative pass, so speech-to-text overlaps the pause instead of waiting after it.

Privacy: audio is held in memory only until the turn is transcribed, then dropped. It is never
written to disk or logged. The transcript goes back to the app, which sends it as a normal chat
message (stored like a typed one). Logs get timings only, never text.

Protocol (JSON text frames, plus binary audio):
  client -> {"type":"auth","token":"..."}     first message, within AUTH_TIMEOUT_S
  client -> {"type":"config","end_silence_ms":700,"conversation_id":123}
  client -> {"type":"resume"}                 start (or go back to) listening
  client -> binary: 16 kHz mono signed 16-bit little-endian PCM (ignored unless listening)
  client -> {"type":"pause"}                  stop listening (Cerys is thinking or talking)
  client -> {"type":"flush"}                  user tapped "send now": end the turn immediately
  client -> {"type":"ping"}
  server -> ready | speech_start | noise | transcribing | transcript{text,timings}
            | ignored{reason} | timeout | pong | error{message}
After "transcribing" the server stops listening until the next "resume".

Auth: the HTTP middleware never sees WebSocket requests (Starlette's BaseHTTPMiddleware passes
them straight through), so the Tailscale login, Origin and token are all checked here.
"""
import asyncio
import hmac
import json
import logging
import time
from collections import deque
from urllib.parse import urlsplit

import numpy as np
from fastapi import WebSocket, WebSocketDisconnect
from fastapi.concurrency import run_in_threadpool

from . import activity, db, stt
from .config import settings, voice_enabled
from .security import ALLOWED, TOKEN
from .vad import Endpointer

log = logging.getLogger("assistant.voice")

_DEFAULTS = {
    "end_silence_ms": 700,        # longest normal pause before a finished thought ends the turn
    "partial_start_ms": 64,       # start the speculative transcript this early in a pause
    "extend_silence_ms": 1600,    # ...but wait this long when the transcript trails off
    "vad_threshold": 0.5, "min_speech_ms": 250, "max_utterance_s": 90,
    "idle_timeout_min": 10, "max_session_min": 120, "max_sessions": 2,
}
V = {**_DEFAULTS, **settings.get("voice", {})}
AUTH_TIMEOUT_S = 5
MAX_FRAME_BYTES = 64 * 1024          # ~2 s of audio; the app sends ~100 ms frames
END_SILENCE_RANGE = (500, 3000)
CONNECTS_PER_MIN = 12

_active = 0
_connects: deque = deque()

# Close codes the app understands
BAD_TOKEN, FORBIDDEN, TOO_MANY, TIMED_OUT = 4401, 4403, 4429, 4408


def _origin_ok(ws: WebSocket) -> bool:
    """A browser always sends Origin. It must be this site (no cross-site pages driving the mic)."""
    origin = ws.headers.get("origin")
    if origin is None:
        return True   # not a browser (test scripts); the token is still required
    hosts = {h.lower() for h in (ws.headers.get("host"), ws.headers.get("x-forwarded-host")) if h}
    return urlsplit(origin).netloc.lower() in hosts


def _clamp_silence(v) -> int:
    try:
        return int(min(max(int(v), END_SILENCE_RANGE[0]), END_SILENCE_RANGE[1]))
    except (TypeError, ValueError):
        return int(V["end_silence_ms"])


def _extend_ms() -> int:
    try:
        base = int(V.get("extend_silence_ms", 1600))
    except (TypeError, ValueError):
        base = 1600
    return min(3000, max(base, 500))


def _context_for(cid: int | None) -> str:
    try:
        if cid is None:
            recent = db.list_conversations(1)
            cid = recent[0]["id"] if recent else None
        return stt.context_prompt(cid)
    except Exception:  # noqa: BLE001 - context is a bonus; voice still works without it
        return stt.context_prompt(None)


async def voice_ws(ws: WebSocket):
    global _active
    if not voice_enabled():
        await ws.close(code=1013)
        return
    login = (ws.headers.get("tailscale-user-login") or "").lower()
    if login not in ALLOWED or not _origin_ok(ws):
        if login in ALLOWED:
            log.warning("voice: rejected origin %r (host %r)", ws.headers.get("origin"), ws.headers.get("host"))
        await ws.close(code=FORBIDDEN)   # before accept: the handshake gets HTTP 403
        return
    now = time.monotonic()
    while _connects and now - _connects[0] > 60:
        _connects.popleft()
    if len(_connects) >= CONNECTS_PER_MIN or _active >= V["max_sessions"]:
        await ws.accept()
        await ws.close(code=TOO_MANY, reason="too many voice sessions")
        return
    _connects.append(now)
    await ws.accept()
    try:
        try:
            first = await asyncio.wait_for(ws.receive(), AUTH_TIMEOUT_S)
            msg = json.loads(first.get("text") or "{}")
            given = str(msg.get("token", "")) if msg.get("type") == "auth" else ""
        except (asyncio.TimeoutError, ValueError, AttributeError):
            given = ""
        if not TOKEN or not hmac.compare_digest(given.encode(), TOKEN.encode()):
            await ws.close(code=BAD_TOKEN, reason="bad token")
            return
        _active += 1
        try:
            await _session(ws, activity.source(ws.headers.get("x-cerys-client")))
        finally:
            _active -= 1
    except (WebSocketDisconnect, RuntimeError, OSError):
        pass   # the phone went away (network switch, app closed): nothing to clean up but memory
    except Exception:
        log.exception("voice session failed")


async def _session(ws: WebSocket, src: str = "app"):
    ep = Endpointer(end_silence_ms=V["end_silence_ms"], threshold=V["vad_threshold"],
                    min_speech_ms=V["min_speech_ms"], max_utterance_s=V["max_utterance_s"],
                    auto_end=False)
    listening = False
    started = quiet_since = time.monotonic()
    turns = 0
    cid: int | None = None
    turn = {"id": 0, "spec": None, "inflight": None, "prompt": ""}
    await ws.send_json({"type": "ready"})

    def _valid(spec: dict | None) -> bool:
        return bool(spec and spec.get("turn") == turn["id"]
                    and ep.speech_windows == spec.get("speech_windows"))

    async def finish(audio: np.ndarray, t_end: float, spec: dict | None = None):
        nonlocal listening, turns, quiet_since
        listening = False
        await ws.send_json({"type": "transcribing"})
        activity.publish({"kind": "stt", "phase": "start", "src": src})
        used_spec = False
        try:
            r = None
            if spec is not None:
                task = spec.get("task")
                if task is not None and not task.done():
                    try:
                        await asyncio.wait_for(asyncio.shield(task), timeout=10)
                    except Exception:  # noqa: BLE001 - fall back to a fresh final transcription
                        task = None
                if task is not None and task.done() and not task.cancelled():
                    try:
                        got = task.result()
                        if isinstance(got, dict):
                            r, used_spec = got, True
                    except Exception:  # noqa: BLE001
                        r = None
            if r is None:
                r = await run_in_threadpool(stt.transcribe_pcm, audio, turn.get("prompt") or None)
        finally:
            activity.publish({"kind": "stt", "phase": "done", "src": src})
        del audio
        timing = {**r["timings"], "end_silence_ms": ep.end_silence_ms,
                  "endpoint_to_text_ms": int((time.monotonic() - t_end) * 1000)}
        if used_spec:
            timing["speculative"] = True
        turn["spec"] = None
        if turn.get("inflight") is not None:
            task = turn["inflight"].get("task")
            if task is None or task.done():
                turn["inflight"] = None
        if r["text"]:
            turns += 1
            log.info("voice turn %s", timing)          # timings only, never the words
            db.add_timing("voice", timing)
            await ws.send_json({"type": "transcript", "text": r["text"], "timings": timing})
        else:
            await ws.send_json({"type": "ignored", "reason": "no words heard"})
        quiet_since = time.monotonic()

    def _spawn_spec(now: float) -> None:
        snap = ep.snapshot()
        if snap is None or len(snap) < 3200:          # under 0.2 s: not worth a transcription
            return
        prompt = turn.get("prompt") or None
        task = asyncio.create_task(run_in_threadpool(stt.transcribe_pcm, snap, prompt))
        state = {"task": task, "turn": turn["id"], "speech_windows": ep.speech_windows,
                 "started": now, "result": None, "error": None}

        def _done(done_task, st=state):
            if st.get("result") is not None or st.get("error") is not None:
                return
            if done_task.cancelled():
                st["error"] = "cancelled"
                return
            exc = done_task.exception()
            if exc is not None:
                st["error"] = type(exc).__name__
            else:
                st["result"] = done_task.result()

        task.add_done_callback(_done)
        turn["spec"] = state
        turn["inflight"] = state

    async def tick():
        """Housekeeping during a pause: speculatively transcribe, then choose the end of turn."""
        nonlocal quiet_since
        if not (listening and ep.talking):
            return
        now = time.monotonic()
        try:
            start_at = max(0, int(V.get("partial_start_ms", 64)))
        except (TypeError, ValueError):
            start_at = 64
        if ep.silence > 0 and ep.silence_ms >= start_at:
            st = turn.get("spec")
            if not _valid(st):
                inflight = turn.get("inflight")
                if inflight is None or inflight.get("task") is None or inflight["task"].done():
                    _spawn_spec(now)
        st = turn.get("spec")
        valid = _valid(st)
        ready = valid and st.get("result") is not None
        failed = valid and st.get("error") is not None and st["task"].done()
        end_ms = ep.end_silence_ms
        extend_ms = min(3000, max(_extend_ms(), end_ms + 600))
        silence_ms = ep.silence_ms
        should_end = False
        if ready:
            text = (st["result"] or {}).get("text") or ""
            if silence_ms >= end_ms and (not text.strip() or stt.looks_complete(text)):
                should_end = True
            elif silence_ms >= extend_ms:
                should_end = True
        elif failed:
            should_end = silence_ms >= end_ms
        elif silence_ms >= extend_ms:
            should_end = True
        if turn.get("inflight") is None and silence_ms >= end_ms:
            should_end = True
        if not should_end:
            return
        ev = ep.flush()
        if ev is None:
            return
        kind, audio = ev
        if kind == "end" and audio is not None:
            spec = st if valid else None
            await finish(audio, now, spec=spec)
        else:
            await ws.send_json({"type": "noise"})
            quiet_since = now
            turn["spec"] = None

    async def start_turn():
        turn["id"] += 1
        turn["spec"] = None
        old = turn.get("inflight")
        if old is None or old.get("task") is None or old["task"].done():
            turn["inflight"] = None
        turn["prompt"] = _context_for(cid)
        await ws.send_json({"type": "speech_start"})
        activity.publish({"kind": "hear", "src": src})

    while True:
        timeout = 15
        if listening and ep.talking and ep.silence > 0:
            timeout = 0.04        # wake up to check the speculative transcript / end of pause
        try:
            msg = await asyncio.wait_for(ws.receive(), timeout=timeout)
        except asyncio.TimeoutError:
            msg = None
        now = time.monotonic()
        if now - started > V["max_session_min"] * 60 or (
                listening and not ep.talking and now - quiet_since > V["idle_timeout_min"] * 60):
            await ws.send_json({"type": "timeout"})
            await ws.close(code=TIMED_OUT)
            break
        if msg is None:
            await tick()
            continue
        if msg["type"] == "websocket.disconnect":
            break

        data = msg.get("bytes")
        if data is not None:
            if not listening:
                continue
            if len(data) > MAX_FRAME_BYTES:
                await ws.send_json({"type": "error", "message": "audio frame too large"})
                continue
            samples = np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0
            for kind, audio in ep.feed(samples):
                if kind == "start":
                    await start_turn()
                elif kind == "noise":
                    quiet_since = now
                    await ws.send_json({"type": "noise"})
                elif kind == "end":
                    st = turn.get("spec")
                    await finish(audio, now, spec=st if _valid(st) else None)
            if listening:
                await tick()
            continue

        try:
            cmd = json.loads(msg.get("text") or "{}")
        except ValueError:
            continue
        t = cmd.get("type")
        if t == "resume":
            if not listening:
                ep.reset()
                listening = True
                quiet_since = now
                turn["spec"] = None
                if turn.get("inflight") and (turn["inflight"].get("task") is None
                                             or turn["inflight"]["task"].done()):
                    turn["inflight"] = None
        elif t == "pause":
            listening = False
            ep.reset()
            turn["spec"] = None
        elif t == "flush":
            ev = ep.flush() if listening else None
            if ev and ev[0] == "end" and ev[1] is not None:
                st = turn.get("spec")
                await finish(ev[1], now, spec=st if _valid(st) else None)
            else:
                await ws.send_json({"type": "noise"})
        elif t == "config":
            if "end_silence_ms" in cmd:
                ep.set_end_silence(_clamp_silence(cmd.get("end_silence_ms")))
            if isinstance(cmd.get("conversation_id"), int) and cmd["conversation_id"] > 0:
                if db.conversation_exists(cmd["conversation_id"]):
                    cid = cmd["conversation_id"]
        elif t == "ping":
            await ws.send_json({"type": "pong"})
    log.info("voice session ended after %ds, %d turns", int(time.monotonic() - started), turns)
