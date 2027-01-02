"""Tests for hands-free voice chat: streaming VAD, end-of-turn detection, the /api/voice WebSocket
(auth, protocol, limits) and its privacy promises (no audio on disk, no words in logs).

Runs in-process against the app (no running service needed, nothing sent to the network):
    .venv/bin/python scripts/test_voice.py
Speech is synthesized with the local Kokoro voice, so no recordings are needed.
"""
import io
import logging
import os
import shutil
import sys
import tempfile
import time
import wave
from pathlib import Path

# Throwaway data and workspace even when the script is run on its own (as README suggests).
TMP = Path(tempfile.mkdtemp(prefix="assistant-voice-"))
os.environ["ASSISTANT_DATA_DIR"] = str(TMP / "data")
os.environ["ASSISTANT_WORKSPACE"] = str(TMP / "workspace")
os.environ["XDG_STATE_HOME"] = str(TMP / "state")          # never Cerys Desktop's real state: its key, Planner or mailbox
os.environ["CERYS_CONFIG_DIR"] = str(TMP / "cerys")  # never the owner's slots, API models or their keys

import numpy as np  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from server import db, stt, tts, vad, voice  # noqa: E402
from server.config import DATA_DIR, WORKSPACE, settings  # noqa: E402
from server.security import TOKEN  # noqa: E402

results: list[tuple[bool, str]] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((ok, name))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


def speech(text: str) -> np.ndarray:
    wav, _ = tts.synthesize(text, "af_heart", 1.0)
    with wave.open(io.BytesIO(wav)) as w:
        sr = w.getframerate()
        pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768
    t_out = np.arange(int(len(pcm) * 16000 / sr)) / 16000
    return np.interp(t_out, np.arange(len(pcm)) / sr, pcm).astype(np.float32)


def silence(s: float) -> np.ndarray:
    return np.zeros(int(16000 * s), np.float32)


def frames(audio: np.ndarray, ms: int = 100):
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    step = 16 * ms
    for i in range(0, len(pcm), step):
        yield pcm[i:i + step].tobytes()


def run_endpointer(audio: np.ndarray, end_silence_ms: int = 1000):
    ep = vad.Endpointer(end_silence_ms=end_silence_ms)
    events = []
    for f in frames(audio):
        for kind, a in ep.feed(np.frombuffer(f, "<i2").astype(np.float32) / 32768):
            events.append((kind, a))
            if kind == "end":
                ep.reset()   # the server resets before listening again
    return events


def main() -> None:
    print("synthesizing test speech with Kokoro...")
    q1 = speech("What's the weather like in Paris tomorrow?")
    q2 = speech("Also, remind me to buy oat milk.")
    rng = np.random.default_rng(7)

    # ---- streaming VAD matches faster-whisper's batched VAD ----
    from faster_whisper.vad import get_vad_model
    a = np.concatenate([silence(0.5), q1, silence(0.5)])
    a = a[: len(a) // vad.WIN * vad.WIN]
    batched = np.asarray(get_vad_model()(a.copy())).reshape(-1)
    sv = vad.StreamingVAD()
    streamed = np.array([sv.prob(a[i:i + vad.WIN]) for i in range(0, len(a), vad.WIN)])
    diff = float(np.max(np.abs(batched - streamed)))
    check(diff < 1e-4, "streaming VAD equals faster-whisper's batched VAD", f"max diff {diff:.2e}")
    check(streamed.max() > 0.9 and streamed[:10].max() < 0.2, "VAD: speech high, leading silence low",
          f"max {streamed.max():.2f}, lead {streamed[:10].max():.2f}")

    # ---- context, transcript fixer, semantic completeness hints ----
    check(all(stt.looks_complete(t) for t in ("Open Firefox.", "What's the weather in Paris?",
                                              "Remind me at three thirty.", "open it", "what time is it",
                                              "close the window")),
          "semantic hint: finished thoughts read as complete")
    check(not any(stt.looks_complete(t) for t in ("open firefox and", "turn on the", "uh", "what", "wait,", "")),
          "semantic hint: trailing conjunctions, commas and fillers keep the turn open")
    fx_glossary = ["server/voice.py", "desk/brain_link.py", "Hyprland", "Waybar", "Firefox", "SearXNG"]
    fixed = stt.fix_transcript("Read the last 20 lines of server slash voice point pi.", fx_glossary)
    check(fixed == "Read the last 20 lines of server/voice.py.",
          "transcript fixer joins spoken paths and keeps punctuation", repr(fixed))
    fixed = stt.fix_transcript("Please edit desk slash brain underscore link point pi, then focus the waybar window.",
                               fx_glossary)
    check("desk/brain_link.py" in fixed and "Waybar" in fixed and fixed.endswith(".") ,
          "transcript fixer fixes names and project paths without flattening the sentence", repr(fixed))
    crowd = [*fx_glossary, "words.js", "words", "notes", "models.js", "models", "agents", "files", "Claude", "JSON", "Cerys", "think-tank"]
    same = ("I finished the report. Then open the browser.", "Add the word milk to my note.", "What model are you?", "The time period was short.",
            "It costs 3 . Now stop.", "A dash of salt, and slash the budget.", "I agree with this clause, Jason.", "Avoid the arena.", "It's 3.5 km.")
    changed = [f"{t!r} -> {f!r}" for t in same if (f := stt.fix_transcript(t, crowd)) != t]
    check(not changed, "ordinary sentences stay as they said them", "; ".join(changed))
    for said, want in (("Open brain underscore link dot py.", "Open brain_link.py."), ("agent . py is broken", "agent.py is broken"), ("example dot com", "example.com"),
                       ("look at think dash tank", "look at think-tank"), ("serris, open hyperland", "Cerys, open Hyprland"), ("localhost colon 8190", "localhost:8190"),
                       ("open disk slash brane underscore link dot pie", "open desk/brain_link.py"), ("read brainlink.py", "read brain_link.py")):
        check(stt.fix_transcript(said, crowd) == want, f"spoken names are still joined: {want}", stt.fix_transcript(said, crowd))
    others = ["gui.py", "cerys_app_link.py", "planner.py", "agents.py", "server/gui.py"]
    changed = [f"{n} -> {f}" for n in ("gpu.py", "brain_link.py", "planner.js", "subagents.py") if (f := stt.fix_transcript(n, others)) != n]
    check(not changed, "a file she doesn't know keeps its name and doesn't become another file", "; ".join(changed))
    terms = stt.glossary()
    files = [p.name for d in ("server", "desk", "web", "scripts") for p in (Path(__file__).resolve().parent.parent / d).iterdir() if p.suffix in (".py", ".js")]
    changed = [f"{n} -> {f}" for n in files if (f := stt.fix_transcript(n, terms)) != n]
    check(len(files) > 100 and not changed, "every file of her own source is known and keeps its name", "; ".join(changed[:5]))
    cid_ctx = db.new_conversation()
    db.add_message(cid_ctx, "user", "Open Firefox and look at the Waybar config.")
    db.add_message(cid_ctx, "assistant", "Firefox is open and Waybar is focused.")
    prompt = stt.context_prompt(cid_ctx)
    check("Cerys" in prompt and "Hyprland" in prompt and "Firefox" in prompt and "Waybar" in prompt,
          "voice context prompt carries common names and the last exchange")

    # ---- end-of-turn detection ----
    ev = run_endpointer(np.concatenate([silence(1), q1, silence(1.5)]))
    kinds = [k for k, _ in ev]
    check(kinds == ["start", "end"], "one sentence -> one turn", str(kinds))
    if kinds == ["start", "end"]:
        dur = len(ev[1][1]) / 16000
        check(len(q1) / 16000 - 0.3 < dur < len(q1) / 16000 + 0.8, "turn audio covers the sentence, trims silence",
              f"{dur:.2f}s for {len(q1) / 16000:.2f}s of speech")

    ev = run_endpointer(np.concatenate([silence(0.5), q1, silence(0.4), q2, silence(1.5)]), 1000)
    check([k for k, _ in ev] == ["start", "end"], "short pause (0.4 s) does not split the turn",
          str([k for k, _ in ev]))
    ev = run_endpointer(np.concatenate([silence(0.5), q1, silence(1.6), q2, silence(1.5)]), 1000)
    check([k for k, _ in ev] == ["start", "end", "start", "end"], "long pause (1.6 s) ends the turn",
          str([k for k, _ in ev]))
    ev = run_endpointer(np.concatenate([silence(0.5), q1, silence(0.8), q2, silence(1.5)]), 600)
    check([k for k, _ in ev].count("end") == 2, "shorter end_silence setting ends turns sooner")

    noise = (rng.standard_normal(16000 * 4) * 0.03).astype(np.float32)
    # auto_end=False keeps the turn open; the caller reaches the same audio with snapshot()/flush().
    ep = vad.Endpointer(end_silence_ms=400, auto_end=False)
    kinds = []
    for f in frames(np.concatenate([silence(0.5), q1, silence(1.0)])):
        kinds += [k for k, _ in ep.feed(np.frombuffer(f, "<i2").astype(np.float32) / 32768)]
    check(kinds == ["start"] and ep.talking and ep.silence_ms >= 400,
          "auto_end=False lets the caller choose the end of turn", str(kinds))
    snap = ep.snapshot()
    ev = ep.flush()
    check(snap is not None and ev is not None and ev[0] == "end" and len(snap) == len(ev[1]),
          "snapshot predicts the exact audio a finish returns")

    ev = run_endpointer(noise)
    check(not any(k == "end" for k, _ in ev), "steady background noise is not a turn", str([k for k, _ in ev]))
    clicks = silence(3)
    for s in (0.5, 1.5, 2.5):
        i = int(s * 16000)
        clicks[i:i + 800] = rng.standard_normal(800) * 0.5
    ev = run_endpointer(clicks)
    check(not any(k == "end" for k, _ in ev), "short clicks are not a turn", str([k for k, _ in ev]))

    # ---- noise transcripts are dropped ----
    check(stt._normalize(" Thanks for watching! ") == "thanks for watching", "normalize hallucination text")
    check(stt.transcribe_pcm(noise)["text"] == "", "transcribing pure noise returns nothing")
    r = stt.transcribe_pcm(np.concatenate([silence(0.3), q1, silence(0.3)]))
    check("paris" in r["text"].lower(), "transcribe_pcm hears the sentence", repr(r["text"]))

    # ---- WebSocket protocol, auth and limits ----
    from server.app import app
    db.add_timing = lambda *a, **k: None       # keep test runs out of the real latency table
    voice.AUTH_TIMEOUT_S = 0.5
    ok_headers = {"tailscale-user-login": settings["server"]["allowed_logins"][0]}
    host = "workstation.example:8443"

    # privacy: watch the disk and the logs during the sessions
    def snapshot():
        # Only files this user owns, in our own throwaway tree and at the top of the shared temp folder
        # (never other programs' subfolders such as /tmp/.dotnet or another test's temporary directory).
        out, uid = set(), os.getuid()
        roots = [(DATA_DIR, True), (WORKSPACE, True), (Path(tempfile.gettempdir()), False)]
        for root, deep in roots:
            if not root.is_dir():
                continue
            if deep:
                walks = os.walk(root)
            else:
                try:
                    walks = [(str(root), [], [n for n in os.listdir(root) if os.path.isfile(os.path.join(root, n))])]
                except OSError:
                    walks = []
            for dirpath, dirnames, filenames in walks:
                dirnames[:] = [d for d in dirnames if os.access(os.path.join(dirpath, d), os.R_OK | os.X_OK)] if deep else []
                for f in filenames:
                    path = os.path.join(dirpath, f)
                    try:
                        if os.lstat(path).st_uid == uid:
                            out.add(path)
                    except OSError:
                        pass
        return out
    records: list[str] = []
    h = logging.Handler()
    h.emit = lambda rec: records.append(rec.getMessage())
    logging.getLogger().addHandler(h)
    logging.getLogger().setLevel(logging.DEBUG)
    before = snapshot()

    with TestClient(app, base_url=f"https://{host}") as client:
        def connect(headers=ok_headers):
            return client.websocket_connect("/api/voice", headers=headers)

        voice._connects.clear()
        try:
            with connect({}) as ws:
                ws.receive_json()
            check(False, "no Tailscale login -> refused")
        except WebSocketDisconnect as e:
            check(e.code == voice.FORBIDDEN, "no Tailscale login -> refused", f"code {e.code}")

        try:
            with connect({"tailscale-user-login": "someone@else"}) as ws:
                ws.receive_json()
            check(False, "other Tailscale login -> refused")
        except WebSocketDisconnect as e:
            check(e.code == voice.FORBIDDEN, "other Tailscale login -> refused", f"code {e.code}")

        try:
            with connect({**ok_headers, "origin": "https://evil.example"}) as ws:
                ws.receive_json()
            check(False, "cross-site Origin -> refused")
        except WebSocketDisconnect as e:
            check(e.code == voice.FORBIDDEN, "cross-site Origin -> refused", f"code {e.code}")

        try:
            with connect() as ws:
                ws.send_json({"type": "auth", "token": "wrong"})
                ws.receive_json()
            check(False, "wrong token -> closed")
        except WebSocketDisconnect as e:
            check(e.code == voice.BAD_TOKEN, "wrong token -> closed", f"code {e.code}")

        try:
            with connect() as ws:
                ws.send_bytes(b"\0" * 3200)          # audio before auth
                ws.receive_json()
            check(False, "audio before auth -> closed")
        except WebSocketDisconnect as e:
            check(e.code == voice.BAD_TOKEN, "audio before auth -> closed", f"code {e.code}")

        try:
            with connect() as ws:
                ws.receive_json()                     # never authenticates
            check(False, "no auth message -> closed after timeout")
        except WebSocketDisconnect as e:
            check(e.code == voice.BAD_TOKEN, "no auth message -> closed after timeout", f"code {e.code}")

        # full turn, same-site Origin like the real app
        voice._connects.clear()
        with connect({**ok_headers, "host": host, "origin": f"https://{host}"}) as ws:
            ws.send_json({"type": "auth", "token": TOKEN})
            check(ws.receive_json() == {"type": "ready"}, "good token -> ready")
            for f in frames(np.concatenate([silence(0.5), q1])):
                ws.send_bytes(f)                      # not listening yet: must be ignored
            ws.send_json({"type": "ping"})
            check(ws.receive_json()["type"] == "pong", "audio is ignored until resume")

            ws.send_json({"type": "config", "end_silence_ms": 800})
            ws.send_json({"type": "resume"})
            t0 = time.monotonic()
            for f in frames(np.concatenate([silence(1), q1, silence(1.2)])):
                ws.send_bytes(f)
            got = [ws.receive_json() for _ in range(3)]
            types = [m["type"] for m in got]
            check(types == ["speech_start", "transcribing", "transcript"], "spoken turn -> transcript", str(types))
            if types[-1] == "transcript":
                check("paris" in got[2]["text"].lower(), "transcript text is right", repr(got[2]["text"]))
                check(got[2]["timings"]["end_silence_ms"] == 800, "config end_silence_ms applied")
                print(f"     server time from end-of-turn to text: {got[2]['timings']['endpoint_to_text_ms']} ms "
                      f"(whole exchange {time.monotonic() - t0:.1f}s incl. synthesis-speed streaming)")

            for f in frames(np.concatenate([q2, silence(1.2)])):
                ws.send_bytes(f)                      # Cerys is answering: paused
            ws.send_json({"type": "ping"})
            check(ws.receive_json()["type"] == "pong", "after a transcript the server stops listening")

            ws.send_json({"type": "resume"})
            for f in frames(np.concatenate([silence(0.3), q2])):
                ws.send_bytes(f)
            ws.send_json({"type": "flush"})
            got = [ws.receive_json() for _ in range(3)]
            check([m["type"] for m in got] == ["speech_start", "transcribing", "transcript"]
                  and "milk" in got[2]["text"].lower(), "tap-to-send (flush) ends the turn early",
                  f"{[m['type'] for m in got]} {got[-1].get('text')!r}")

            ws.send_json({"type": "resume"})
            ws.send_json({"type": "flush"})
            check(ws.receive_json()["type"] == "noise", "flush with nothing said -> noise")

            for f in frames(noise[:16000 * 2]):
                ws.send_bytes(f)
            ws.send_json({"type": "ping"})
            check(ws.receive_json()["type"] == "pong", "background noise while listening -> no turn")

            ws.send_bytes(b"\0" * (voice.MAX_FRAME_BYTES + 2))
            m = ws.receive_json()
            check(m["type"] == "error", "oversized audio frame rejected", m.get("message", ""))

        # conversation_id config + context prompt + speculative path
        voice._connects.clear()
        real_transcribe = stt.transcribe_pcm
        seen_prompts: list[str | None] = []

        def fake_transcribe(audio, prompt=None):
            seen_prompts.append(prompt)
            return {"text": "turn on the lamp", "timings": {"audio_s": round(len(audio) / 16000, 2), "stt_ms": 1}}

        ctx_cid = db.new_conversation()
        db.add_message(ctx_cid, "user", "Please dim the desk lamp.")
        db.add_message(ctx_cid, "assistant", "The desk lamp is dim now.")
        stt.transcribe_pcm = fake_transcribe
        try:
            with connect() as ws:
                ws.send_json({"type": "auth", "token": TOKEN})
                ws.receive_json()
                ws.send_json({"type": "config", "end_silence_ms": 700, "conversation_id": ctx_cid})
                ws.send_json({"type": "resume"})
                for f in frames(np.concatenate([silence(0.4), q1, silence(1.0)])):
                    ws.send_bytes(f)
                got = [ws.receive_json() for _ in range(3)]
                check([m["type"] for m in got] == ["speech_start", "transcribing", "transcript"]
                      and got[2]["text"] == "turn on the lamp", "voice turn with a fake fast STT",
                      str([m.get("type") for m in got]))
                check(bool(seen_prompts) and seen_prompts[0] and "desk lamp" in seen_prompts[0]
                      and "Firefox" in seen_prompts[0],
                      "voice STT receives the conversation context prompt", repr(seen_prompts[:1])[:120])
                check(got[2]["timings"].get("speculative") is True,
                      "the pause was transcribed speculatively and reused", str(got[2].get("timings")))
        finally:
            stt.transcribe_pcm = real_transcribe

        # session limit
        voice._connects.clear()
        with connect() as w1, connect() as w2:
            for w in (w1, w2):
                w.send_json({"type": "auth", "token": TOKEN})
                w.receive_json()
            try:
                with connect() as w3:
                    w3.receive_json()
                check(False, "third simultaneous session refused")
            except WebSocketDisconnect as e:
                check(e.code == voice.TOO_MANY, "third simultaneous session refused", f"code {e.code}")

        # idle timeout
        voice._connects.clear()
        old = dict(voice.V)
        voice.V["idle_timeout_min"] = 0.5 / 60
        try:
            with connect() as ws:
                ws.send_json({"type": "auth", "token": TOKEN})
                ws.receive_json()
                ws.send_json({"type": "resume"})
                time.sleep(0.7)
                ws.send_bytes(b"\0" * 3200)
                m = ws.receive_json()
                check(m["type"] == "timeout", "idle voice chat turns itself off", m["type"])
        finally:
            voice.V.update(old)

    new_files = snapshot() - before
    new_files = {f for f in new_files if not f.endswith(("-wal", "-shm", "-journal"))}
    check(not new_files, "no files written during voice sessions", ", ".join(sorted(new_files))[:300])
    leaked = [r for r in records if "paris" in r.lower() or "milk" in r.lower()]
    check(not leaked, "transcripts never appear in logs", leaked[0][:120] if leaked else "")

    failed = [n for ok, n in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
