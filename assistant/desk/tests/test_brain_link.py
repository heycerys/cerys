"""Tests for brain_link.py: the desktop's link to the one brain.

Hermetic: a fake brain (httpx.MockTransport or a stand-in client), a fake mic, a fake WebSocket and a fake player.
Nothing reaches the running brain, the sound card or the mic.
"""

import io
import json
import os
import queue
import stat
import tempfile
import threading
import types
import time
import unittest
import wave
from pathlib import Path
from unittest import mock

import httpx
import numpy as np

import cerys_ui
import brain_link as bl
import wake_daemon


def wav_bytes(seconds=0.3, sr=24000, freq=220.0, amp=0.3) -> bytes:
    t = np.arange(int(seconds * sr)) / sr
    pcm = (np.sin(2 * np.pi * freq * t) * amp * 32767).astype("<i2")
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm.tobytes())
    return buf.getvalue()


def wait_for(cond, timeout=5.0, step=0.01):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return True
        time.sleep(step)
    return cond()


# ---------------------------------------------------------------------------
class ChunkerParity(unittest.TestCase):
    """The phone's Chunker (web/app.js), ported: same chunks for the same stream."""

    def chunks(self, pieces):
        c = bl.Chunker()
        out = []
        for p in pieces:
            out += c.push(p)
        return out + c.flush()

    def test_first_sentence_goes_alone(self):
        out = self.chunks(["Sure thing, friend. ", "Here is a longer bit of the answer that keeps going. "])
        self.assertEqual(out[0], "Sure thing, friend.")

    def test_short_first_sentence_waits_for_the_next(self):
        out = self.chunks(["Hi. ", "I checked the weather for you. ", "More."])
        self.assertEqual(out[0], "Hi. I checked the weather for you.")

    def test_later_sentences_are_joined_like_the_phone(self):
        # Expected values are the phone's own output (web/app.js Chunker run in node on the same input).
        x = "x" * 130
        out = self.chunks([f"First one is long enough. Short. Short. Short. {x}. End."])
        self.assertEqual(out, ["First one is long enough.", "Short. Short.", f"Short. {x}.", "End."])
        out = self.chunks(["Okay! So: here's the plan; first we test. Then we ship it, \"carefully.\" Right? Yes… "
                           "fine.\n\nDone"])
        self.assertEqual(out, ["Okay! So: here's the plan; first we test.", "Then we ship it, \"carefully.\" Right?",
                               "Yes… fine.", "Done"])

    def test_newline_splits(self):
        out = self.chunks(["One line here\nAnother line\n"])
        self.assertEqual(out, ["One line here", "Another line"])

    def test_first_clause_at_a_comma(self):
        out = self.chunks(["I'll open Firefox for you, and then check the weather. "])
        self.assertEqual(out[0], "I'll open Firefox for you,")
        # A vocative comma ("today, friend.") is not a clause boundary: keep the sentence whole.
        self.assertEqual(self.chunks(["It's sunny and warm in town today, friend."])[0],
                         "It's sunny and warm in town today, friend.")

    def test_cues_stay_in_the_text(self):
        out = self.chunks(["[chuckle] Oh, that's a good one. ", "Anyway."])
        self.assertTrue(out[0].startswith("[chuckle]"))


class Sound(unittest.TestCase):
    def test_wav_and_envelope(self):
        pcm, sr = bl.wav_pcm(wav_bytes(0.4))
        self.assertEqual(sr, 24000)
        env = bl.envelope(pcm, sr)
        self.assertEqual(len(env), 10)                      # 400 ms / 40 ms
        self.assertTrue(all(0 < v <= 1 for v in env))
        self.assertEqual(bl.envelope(np.zeros(0, "<i2"), sr), [])

    def test_level_scale(self):
        self.assertEqual(bl.level(np.zeros(512, "<i2")), 0.0)
        loud = (np.ones(512) * 30000).astype("<i2")
        self.assertEqual(bl.level(loud), 1.0)

    def test_earcons(self):
        for kind in ("on", "off", "heard"):
            tone = bl.earcon(kind)
            self.assertGreater(len(tone), 2000)
            self.assertLess(np.abs(tone).max(), 32767 * 0.2)

    def test_player_stop_cuts_it_off(self):
        started = threading.Event()

        class Proc:
            def __init__(self, *a, **k):
                self.stdin = io.BytesIO()
                self.dead = threading.Event()
                started.set()

            def wait(self, timeout=None):
                if not self.dead.wait(timeout):
                    raise bl.subprocess.TimeoutExpired("x", timeout)
                return -15

            def poll(self):
                return -15 if self.dead.is_set() else None

            def terminate(self):
                self.dead.set()

            kill = terminate

        p = bl.Player(cmd=lambda sr: ["fake"], popen=Proc)
        result = {}
        t = threading.Thread(target=lambda: result.setdefault("ok", p.play(np.zeros(240000, "<i2"), 24000)))
        t.start()
        started.wait(2)
        time.sleep(0.05)
        p.stop()
        t.join(3)
        self.assertFalse(t.is_alive())
        self.assertFalse(result["ok"])


# ---------------------------------------------------------------------------
class Reporter(unittest.TestCase):
    class Client:
        def __init__(self):
            self.batches = []

        def report(self, events, origin=None):
            self.batches.append(events)

    def test_kinds_only_and_words_coalesced(self):
        c = self.Client()
        r = bl.ActivityReporter(client=c, enabled=True)
        r.tap({"type": "turn_start"})
        r.tap({"type": "thinking"})
        for _ in range(7):
            r.tap({"type": "assistant_delta", "text": "secret words"})
        r.tap({"type": "tool_call", "name": "read_file", "args": {"path": "/home/x/diary.txt"}})
        r.tap({"type": "tool_result", "text": "dear diary", "failed": False})
        r.tap({"type": "approval", "question": "rm -rf ~/stuff?"})
        r.tap({"type": "notice", "markup": "hello"})
        r.tap({"type": "turn_end", "seconds": 3, "tools": 1, "tokens": 9})
        self.assertTrue(wait_for(lambda: sum(len(b) for b in c.batches) >= 7))
        events = [e for b in c.batches for e in b]
        self.assertEqual(events, [
            {"kind": "turn", "phase": "start"}, {"kind": "think"}, {"kind": "tokens", "n": 7},
            {"kind": "tool", "phase": "start", "name": "read_file"},
            {"kind": "tool", "phase": "done", "name": "read_file", "ok": True},
            {"kind": "pending", "name": "read_file"}, {"kind": "turn", "phase": "end"},
        ])
        blob = json.dumps(events)
        for word in ("secret", "diary", "rm -rf", "hello", "/home"):
            self.assertNotIn(word, blob)

    def test_off_means_no_thread_and_nothing_sent(self):
        c = self.Client()
        r = bl.ActivityReporter(client=c, enabled=False)
        r.tap({"type": "turn_start"})
        time.sleep(0.3)
        self.assertIsNone(r._thread)
        self.assertEqual(c.batches, [])

    def test_off_by_default_in_tests(self):
        self.assertEqual(os.environ.get("CERYS_ACTIVITY"), "0")
        self.assertFalse(bl.REPORTER.enabled)

    def test_where_it_comes_from_holds_no_path(self):
        origin = bl._origin()
        self.assertEqual(set(origin), {"device", "pid", "title", "project"})
        self.assertNotIn("/", origin["device"] + origin["title"] + origin["project"])

    def test_brain_away_drops_and_never_raises(self):
        class Down:
            calls = 0

            def report(self, events, origin=None):
                Down.calls += 1
                raise bl.BrainError("can't reach the brain")
        r = bl.ActivityReporter(client=Down(), enabled=True)
        r.tap({"type": "turn_start"})
        self.assertTrue(wait_for(lambda: Down.calls == 1))
        r.tap({"type": "turn_end"})
        time.sleep(0.4)
        self.assertEqual(Down.calls, 1)                     # backing off: dropped, not queued
        self.assertEqual(r.drain(), [])

    def test_the_rail_reports_without_a_frontend(self):
        seen = []
        old = cerys_ui.ACTIVITY_TAP
        cerys_ui.ACTIVITY_TAP = seen.append
        try:
            rail = cerys_ui.Rail(out=io.StringIO())
            rail.begin()
            rail.token("hi")
            rail.tool("run_shell", {"command": "ls"})
            rail.result("x")
            rail.end()
        finally:
            cerys_ui.ACTIVITY_TAP = old
        self.assertEqual([e["type"] for e in seen],
                         ["turn_start", "assistant_delta", "tool_call", "tool_result", "turn_end"])

    def test_a_broken_tap_never_breaks_the_rail(self):
        old = cerys_ui.ACTIVITY_TAP
        cerys_ui.ACTIVITY_TAP = lambda ev: 1 / 0
        try:
            rail = cerys_ui.Rail(out=io.StringIO())
            rail.begin()
            rail.end()
        finally:
            cerys_ui.ACTIVITY_TAP = old


# ---------------------------------------------------------------------------
class Claim(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.path = self.tmp / "cerys" / "mic.claim"

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_take_and_release(self):
        c = bl.MicClaim(self.path)
        self.assertFalse(bl.mic_claimed(self.path))
        c.take()
        self.assertTrue(bl.mic_claimed(self.path))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.path.parent.stat().st_mode), 0o700)
        c.release()
        self.assertFalse(self.path.exists())
        self.assertFalse(bl.mic_claimed(self.path))

    def test_stale_or_garbage_claims_count_for_nothing(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("999999999")
        self.assertFalse(bl.mic_claimed(self.path))
        self.path.write_text("not a pid")
        self.assertFalse(bl.mic_claimed(self.path))
        self.path.write_text("0")
        self.assertFalse(bl.mic_claimed(self.path))

    def test_someone_elses_claim_is_left_alone(self):
        self.path.parent.mkdir(parents=True)
        self.path.write_text("1")
        bl.MicClaim(self.path).release()
        self.assertTrue(self.path.exists())

    # One voice session at a time: two listeners both heard every sentence and sent it twice.
    def _sleeper(self, *extra):
        import subprocess
        import sys
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", *extra])
        self.addCleanup(lambda: (proc.poll() is None and proc.kill(), proc.wait()))
        until = time.monotonic() + 5                    # for an instant after the start /proc still shows this process's own name, or none
        while b"time.sleep(30)" not in Path(f"/proc/{proc.pid}/cmdline").read_bytes() and time.monotonic() < until:
            time.sleep(0.01)
        return proc

    def test_claim_records_its_kind(self):
        bl.MicClaim(self.path, kind="wake").take()
        self.assertEqual(bl.claim_holder(self.path), (os.getpid(), "wake"))
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_old_claim_without_a_kind_is_the_apps(self):
        proc = self._sleeper()
        self.path.parent.mkdir(parents=True)
        self.path.write_text(str(proc.pid))
        self.assertEqual(bl.claim_holder(self.path), (proc.pid, "cerys-desktop"))

    def test_wake_session_backs_off_while_voice_mode_listens(self):
        proc = self._sleeper()
        self.path.parent.mkdir(parents=True)
        self.path.write_text(f"{proc.pid} cerys-desktop")
        with self.assertRaises(bl.MicBusy):
            bl.MicClaim(self.path, kind="wake").take()
        self.assertEqual(self.path.read_text(), f"{proc.pid} cerys-desktop")
        self.assertIsNone(proc.poll())

    def test_voice_mode_stops_a_headless_wake_session(self):
        proc = self._sleeper("cerys_voice.py")
        self.path.parent.mkdir(parents=True)
        self.path.write_text(f"{proc.pid} wake")
        bl.MicClaim(self.path, kind="cerys-desktop").take()
        self.assertEqual(proc.wait(timeout=5), -15)
        self.assertEqual(bl.claim_holder(self.path), (os.getpid(), "cerys-desktop"))

    def test_voice_mode_never_stops_anything_else(self):
        proc = self._sleeper()                       # claims to be a wake session, but isn't cerys_voice.py
        self.path.parent.mkdir(parents=True)
        self.path.write_text(f"{proc.pid} wake")
        bl.MicClaim(self.path, kind="cerys-desktop").take()
        self.assertIsNone(proc.poll())
        self.assertEqual(bl.claim_holder(self.path), (os.getpid(), "cerys-desktop"))

    def test_a_busy_mic_stops_voice_mode_with_a_reason(self):
        class Busy(bl.MicClaim):
            def take(self):
                raise bl.MicBusy("another voice session is already listening")
        events = []
        vc = bl.VoiceChat(events.append, brain=types.SimpleNamespace(), player=FakePlayer(), chimes=FakePlayer(),
                          claim=Busy(self.path), source=lambda *a, **k: None)
        vc.on, vc._session = True, 1
        vc._main(1)
        self.assertFalse(vc.on)
        self.assertIn("Another voice session", vc.error)

    def test_headless_session_doesnt_start_while_another_listens(self):
        import cerys_voice
        with mock.patch.object(bl, "claim_holder", return_value=(12345, "cerys-desktop")), \
                mock.patch.object(bl, "VoiceChat") as made:
            self.assertEqual(cerys_voice.main(["cerys_voice.py", "open firefox"]), 0)
        made.assert_not_called()

    def test_the_doorbell_doesnt_launch_over_voice_mode(self):
        with mock.patch.object(wake_daemon, "voice_mode_on", return_value=True), \
                mock.patch.object(wake_daemon.subprocess, "Popen") as popen:
            self.assertFalse(wake_daemon.launch_wake("open firefox"))
        popen.assert_not_called()

    def test_runtime_dir_is_not_the_apps(self):
        with mock.patch.dict(os.environ, {"XDG_RUNTIME_DIR": "/run/user/1000"}):
            self.assertEqual(bl.runtime_dir(), Path("/run/user/1000/cerys"))

    def test_the_doorbell_yields_to_voice_mode(self):
        with mock.patch.object(wake_daemon, "repl_running", return_value=False), \
                mock.patch.object(bl, "mic_claimed", return_value=True):
            self.assertTrue(wake_daemon.voice_mode_on())
            self.assertTrue(wake_daemon.mic_wanted())
            fired = threading.Event()
            t0 = time.monotonic()
            self.assertFalse(wake_daemon.wait_or_yield(fired, cycle_s=5, poll_s=0.05))
            self.assertLess(time.monotonic() - t0, 1)
        with mock.patch.object(wake_daemon, "repl_running", return_value=False), \
                mock.patch.object(bl, "mic_claimed", return_value=False):
            self.assertFalse(wake_daemon.mic_wanted())


# ---------------------------------------------------------------------------
class Client(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.secrets = self.tmp / "secrets.toml"
        self.secrets.write_text('token = "tok-123"\nallowed_logins = ["owner@example"]\n')
        self.seen = []

    def tearDown(self):
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def client(self, handler):
        def h(request):
            self.seen.append(request)
            return handler(request)
        return bl.BrainClient("http://brain.test", client="cerys-desktop-voice", secrets=self.secrets,
                              transport=httpx.MockTransport(h))

    def test_headers_like_the_phone(self):
        c = self.client(lambda r: httpx.Response(200, json={"voices": ["af_heart"], "current": "af_heart"}))
        self.assertEqual(c.voices()["current"], "af_heart")
        r = self.seen[0]
        self.assertEqual(r.headers["authorization"], "Bearer tok-123")
        self.assertEqual(r.headers["tailscale-user-login"], "owner@example")
        self.assertEqual(r.headers["x-cerys-client"], "cerys-desktop-voice")

    def test_set_voice(self):
        c = self.client(lambda r: httpx.Response(200, json={"ok": True, "current": json.loads(r.content)["voice"]}))
        self.assertEqual(c.set_voice("bf_emma"), "bf_emma")
        self.assertEqual(self.seen[0].method, "PUT")
        self.assertEqual(self.seen[0].url.path, "/api/voices/current")

    def test_errors_never_carry_the_token(self):
        c = self.client(lambda r: httpx.Response(401, json={"error": "bad token"}))
        with self.assertRaises(bl.BrainError) as e:
            c.voices()
        self.assertNotIn("tok-123", str(e.exception))
        c = self.client(lambda r: httpx.Response(400, json={"detail": "unknown voice"}))
        with self.assertRaisesRegex(bl.BrainError, "unknown voice"):
            c.set_voice("zz_nope")

    def test_missing_secrets(self):
        c = bl.BrainClient("http://brain.test", secrets=self.tmp / "nope.toml",
                           transport=httpx.MockTransport(lambda r: httpx.Response(200)))
        with self.assertRaisesRegex(bl.BrainError, "token"):
            c.voices()

    def test_chat_stream_and_body(self):
        sse = "".join(f"data: {json.dumps(e)}\n\n" for e in [
            {"type": "start", "conversation_id": 4}, {"type": "token", "text": "Hi"}, {"type": "done"}])
        c = self.client(lambda r: httpx.Response(200, content=sse.encode(),
                                                 headers={"content-type": "text/event-stream"}))
        events = list(c.chat("hello"))
        self.assertEqual([e["type"] for e in events], ["start", "token", "done"])
        self.assertEqual(json.loads(self.seen[0].content), {"text": "hello"})      # her latest conversation
        list(c.chat("hello by voice", voice=True))
        self.assertEqual(json.loads(self.seen[1].content), {"text": "hello by voice", "voice": True})
        list(c.chat(continue_after=9, conversation_id=4))
        self.assertEqual(json.loads(self.seen[2].content), {"conversation_id": 4, "continue_after": 9})

    def test_chat_can_carry_a_sketch(self):
        sse = 'data: {"type": "done"}\n\n'
        c = self.client(lambda r: httpx.Response(200, content=sse.encode(),
                                                 headers={"content-type": "text/event-stream"}))
        list(c.chat("look", image="data:image/png;base64,AAAA"))
        self.assertEqual(json.loads(self.seen[0].content), {"text": "look", "image": "data:image/png;base64,AAAA"})
        list(c.chat(continue_after=3, conversation_id=1, image="data:image/png;base64,AAAA"))
        self.assertNotIn("image", json.loads(self.seen[1].content), "a continuation never re-sends a picture")

    def test_tts_and_ws_url(self):
        wav = wav_bytes()
        c = self.client(lambda r: httpx.Response(200, content=wav, headers={"content-type": "audio/wav"}))
        self.assertEqual(c.tts("Hello."), wav)
        self.assertEqual(json.loads(self.seen[0].content), {"text": "Hello.", "format": "wav"})
        self.assertEqual(c.ws_url(), "ws://brain.test/api/voice")
        self.assertNotIn("Authorization", c.ws_headers())    # the token goes in the first message, like the phone


# ---------------------------------------------------------------------------
class FakeWS:
    """The brain's /api/voice, scripted by the test."""

    def __init__(self):
        self.sent = []
        self.inbox: queue.Queue = queue.Queue()
        self.closed = False

    def send(self, msg):
        if isinstance(msg, (bytes, bytearray)):
            self.sent.append(("bytes", len(msg)))
            return
        m = json.loads(msg)
        self.sent.append(m)
        if m.get("type") == "config":
            self.inbox.put({"type": "ready"})

    def recv(self, timeout=None):
        try:
            m = self.inbox.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError
        if isinstance(m, Exception):
            raise m
        return json.dumps(m)

    def close(self):
        self.closed = True

    def types(self):
        return [m.get("type") if isinstance(m, dict) else "bytes" for m in self.sent]


class FakeBrain(bl.BrainClient):
    def __init__(self, script=None):
        super().__init__("http://brain.test")
        self.script = script or []
        self.chats = []
        self.said = []
        self.confirmed = []
        self.cancelled = []
        self.warms = []

    def headers(self):
        return {"Authorization": "Bearer t", "Tailscale-User-Login": "owner@example", "X-Cerys-Client": "cerys-desktop-voice"}

    def current_conversation(self):
        return 4

    def warm(self, cid):
        self.warms.append(cid)

    def tts(self, text):
        self.said.append(text)
        return wav_bytes(0.12)

    def chat(self, text=None, *, continue_after=None, conversation_id=None, holder=None, voice=False):
        self.chats.append({"text": text, "continue_after": continue_after, "conversation_id": conversation_id,
                           "voice": voice})
        script = self.script.pop(0) if self.script else [{"type": "start", "conversation_id": 4},
                                                         {"type": "token", "text": "Done."}, {"type": "done"}]
        for ev in script:
            if holder is not None and holder.get("closed"):
                return
            if ev == "pause":
                time.sleep(0.3)
                continue
            yield ev

    def confirm(self, pid):
        self.confirmed.append(pid)
        return {"ok": True, "conversation_id": 4, "can_continue": True}

    def cancel(self, pid):
        self.cancelled.append(pid)
        return {"ok": True}


class FakeSource:
    """A mic: steady 32 ms frames of a quiet hum. busy_times: refuse to open this many times first."""
    opened = 0

    def __init__(self, busy_times=0):
        self.busy_times = busy_times
        self.closed = 0

    def __call__(self, device, fallback):
        return self

    def frames(self):
        FakeSource.opened += 1
        if self.busy_times > 0:
            self.busy_times -= 1
            raise RuntimeError("Device or resource busy")
        return self._gen()

    def _gen(self):
        t = np.arange(512) / 16000
        frame = (np.sin(2 * np.pi * 200 * t) * 3000).astype("<i2")
        try:
            while True:
                time.sleep(0.004)
                yield frame
        finally:
            self.closed += 1


class FakePlayer:
    def __init__(self):
        self.played = []
        self.stops = 0

    def play(self, pcm, sr):
        self.played.append(len(pcm))
        time.sleep(0.02)
        return True

    def stop(self):
        self.stops += 1


class FakeEC:
    """The echo canceller, without PipeWire: up or not, and how often it was stopped."""
    made = []

    def __init__(self, ok=True, why=""):
        self.ok, self.why = ok, why
        self.source, self.sink = "cerys.ec.test.source", "cerys.ec.test.sink"
        self.error = "" if ok else "it didn't come up"
        self.started, self.stopped = [], 0
        FakeEC.made.append(self)

    def available(self):
        return self.why

    def start(self, device=None):
        self.started.append(device)
        return self.ok

    def stop(self):
        self.stopped += 1


class FakePulse:
    def __init__(self, name):
        self.name = name

    def frames(self):
        return FakeSource()._gen()


class Voice(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.events = []
        self.lock = threading.Lock()
        self.ws = FakeWS()

    def tearDown(self):
        import shutil
        if getattr(self, "vc", None) and self.vc.on:
            self.vc.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def emit(self, ev):
        with self.lock:
            self.events.append(ev)

    def states(self):
        with self.lock:
            return [e["state"] for e in self.events if e.get("event") == "state"]

    def make(self, script=None, source=None, ws_connect=None, barge=False, ec=None, **kw):
        self.brain = FakeBrain(script)
        self.player = FakePlayer()
        self.source = source or FakeSource()
        FakeEC.made = []
        self.vc = bl.VoiceChat(self.emit, brain=self.brain, source=self.source, player=self.player,
                               chimes=FakePlayer(), ws_connect=ws_connect or (lambda url, h: self.ws),
                               claim=bl.MicClaim(self.tmp / "rt" / "mic.claim"), device="plughw:CARD=Test",
                               barge=barge, echo_cancel=ec or FakeEC, pulse_source=FakePulse, **kw)
        self.vc.MIC_WAIT_S = 1.0
        return self.vc

    def start_listening(self, **kw):
        vc = self.make(**kw)
        vc.start()
        self.assertTrue(wait_for(lambda: vc.state == "listening"), self.states())
        return vc

    def test_a_full_turn_like_the_phone(self):
        script = [[{"type": "start", "conversation_id": 4},
                   {"type": "tool", "phase": "start", "name": "web_search"},
                   "pause",
                   {"type": "tool", "phase": "done", "name": "web_search", "ok": True},
                   {"type": "token", "text": "It's sunny and warm in town today, friend. "},
                   {"type": "token", "text": "Grab sunglasses."}, {"type": "done"}]]
        vc = self.start_listening(script=script)
        self.assertTrue(self.vc.claim.path.exists(), "voice mode claims the mic from the wake listener")
        self.assertEqual(self.ws.sent[0]["type"], "auth")
        self.assertEqual(self.ws.sent[1], {"type": "config", "end_silence_ms": 700})
        self.assertIn("resume", self.ws.types())
        self.assertTrue(wait_for(lambda: "bytes" in self.ws.types()), "audio streams while listening")
        self.assertTrue(wait_for(lambda: any(e.get("event") == "level" and e["v"] > 0 for e in self.events)))

        self.ws.inbox.put({"type": "speech_start"})
        self.assertTrue(wait_for(lambda: vc.state == "hearing"))
        self.ws.inbox.put({"type": "transcribing"})
        self.assertTrue(wait_for(lambda: vc.state == "transcribing"))
        n_sent = len(self.ws.sent)
        self.ws.inbox.put({"type": "transcript", "text": "what's the weather in town"})
        self.assertTrue(wait_for(lambda: "thinking" in self.states()))
        self.assertIn("pause", self.ws.types()[n_sent:])
        self.assertTrue(wait_for(lambda: "speaking" in self.states()))
        self.assertTrue(wait_for(lambda: self.states()[-1] == "listening" and len(self.brain.said) >= 3), self.states())
        self.assertEqual(self.brain.chats[0], {"text": "what's the weather in town", "continue_after": None,
                                               "conversation_id": None, "voice": True})
        spoken = [text for _, text in vc.speaker._said]      # as they were played; two at a time are asked for, in any order
        self.assertIn(spoken[0], bl.FILLERS)
        self.assertEqual(spoken[1:], ["It's sunny and warm in town today, friend.", "Grab sunglasses."])
        clips = [e for e in self.events if e.get("event") == "clip"]
        self.assertTrue(clips[0]["filler"] and not clips[1]["filler"])
        self.assertTrue(all(c["env"] and c["step_ms"] == 40 for c in clips))
        blob = json.dumps(self.events)
        for words in ("weather", "sunny", "sunglasses"):
            self.assertNotIn(words, blob)       # never the transcript or her reply
        self.assertTrue(wait_for(lambda: [t for t in self.ws.types()[n_sent:] if t != "bytes"][-1] == "resume"), "she listens again, and sound may follow at once")
        kinds = [e.get("kind") for e in self.events if e.get("event") == "earcon"]
        self.assertEqual(kinds[:2], ["on", "heard"])

    def test_tap_answers_now_or_interrupts(self):
        script = [[{"type": "start", "conversation_id": 4}, {"type": "token", "text": "Let me think about it. "},
                   "pause", "pause", "pause", {"type": "token", "text": "Never said."}, {"type": "done"}]]
        vc = self.start_listening(script=script)
        vc.tap()
        self.assertTrue(wait_for(lambda: "flush" in self.ws.types()))
        self.ws.inbox.put({"type": "transcribing"})
        self.ws.inbox.put({"type": "transcript", "text": "go"})
        self.assertTrue(wait_for(lambda: vc.state in ("thinking", "speaking")))
        stops = self.player.stops
        vc.tap()
        self.assertGreater(self.player.stops, stops)
        self.assertTrue(wait_for(lambda: vc.state == "listening"))
        time.sleep(1.2)
        self.assertNotIn("Never said.", self.brain.said)

    LONG = [[{"type": "start", "conversation_id": 4}, {"type": "token", "text": "Let me think about it. "},
             "pause", "pause", "pause", {"type": "token", "text": "Then I carry on talking."}, {"type": "done"}],
            [{"type": "start", "conversation_id": 4}, {"type": "token", "text": "Picked right back up."},
             {"type": "done"}]]

    def barge_ready(self, script=None, **kw):
        vc = self.make(script=script or self.LONG, barge=True, **kw)
        vc.start()
        self.assertTrue(wait_for(lambda: vc.state == "listening"), self.states())
        self.assertTrue(vc.barge_live, "barge-in runs on the echo canceller")
        self.assertEqual((self.player.device, vc.chimes.device), ("cerys.ec.test.sink", "cerys.ec.test.sink"),
                         "her voice and the chimes play through it, so it can take her out of the mic")
        self.ws.inbox.put({"type": "transcript", "text": "first question"})
        self.assertTrue(wait_for(lambda: vc.state in ("thinking", "speaking"), timeout=4), self.states())
        self.assertIn("resume", self.ws.types())       # the mic stays open while she thinks/speaks
        return vc

    def test_voice_barge_in_pauses_her_then_real_words_interrupt(self):
        vc = self.barge_ready()
        stops = self.player.stops
        self.ws.inbox.put({"type": "speech_start"})
        self.assertTrue(wait_for(lambda: vc.state == "hearing"), self.states())
        self.assertGreater(self.player.stops, stops, "she pauses at once")
        self.assertTrue(vc.speaker.held)
        self.ws.inbox.put({"type": "transcribing"})
        self.ws.inbox.put({"type": "transcript", "text": "actually do this instead"})
        self.assertTrue(wait_for(lambda: len(self.brain.chats) == 2, timeout=5), self.brain.chats)
        self.assertEqual(self.brain.chats[1]["text"], "actually do this instead")
        self.assertTrue(wait_for(lambda: "Picked right back up." in self.brain.said))
        time.sleep(1.2)
        self.assertNotIn("Then I carry on talking.", self.brain.said)
        vc.stop()
        self.assertEqual(FakeEC.made[0].stopped >= 1, True, "the echo canceller goes with voice mode")
        self.assertIsNone(self.player.device)

    def test_noise_or_her_own_echo_and_she_carries_on(self):
        vc = self.barge_ready()
        for heard in ({"type": "noise"}, {"type": "transcript", "text": "let me think about it"},
                      {"type": "transcript", "text": "uh"}):
            self.ws.inbox.put({"type": "speech_start"})
            self.assertTrue(wait_for(lambda: vc.speaker.held), self.states())
            self.ws.inbox.put(heard)
            self.assertTrue(wait_for(lambda: not vc.speaker.held), heard)
        self.assertTrue(wait_for(lambda: "Then I carry on talking." in self.brain.said, timeout=5),
                        "a false alarm only pauses her")
        self.assertEqual(len(self.brain.chats), 1, "nothing was sent to her as a new turn")
        self.assertTrue(any(e.get("event") == "barge" and e.get("why") == "noisy" for e in self.events),
                        "three false alarms: barge-in rests until the next turn")
        n = self.player.stops
        self.ws.inbox.put({"type": "speech_start"})
        time.sleep(0.3)
        self.assertFalse(vc.speaker.held, "resting: speech no longer pauses her")

    def test_without_the_echo_canceller_barge_in_stays_off(self):
        vc = self.make(script=self.LONG, barge=True, ec=lambda: FakeEC(ok=False))
        vc.start()
        self.assertTrue(wait_for(lambda: vc.state == "listening"), self.states())
        self.assertFalse(vc.barge_live)
        off = [e for e in self.events if e.get("event") == "barge"]
        self.assertTrue(off and off[-1]["on"] is False and "didn't come up" in off[-1]["why"])
        self.assertIsNone(self.player.device)
        self.ws.inbox.put({"type": "transcript", "text": "first question"})
        self.assertTrue(wait_for(lambda: vc.state in ("thinking", "speaking"), timeout=4), self.states())
        self.assertEqual(self.ws.types()[-1], "pause", "half duplex like before: her voice would trip the mic")
        self.ws.inbox.put({"type": "speech_start"})
        time.sleep(0.3)
        self.assertFalse(vc.speaker.held)

    def test_the_host_sees_her_sentences_and_can_take_your_commands(self):
        said, heard = [], []

        def on_heard(text):
            heard.append(text)
            return "Okay, no more words." if "words" in text else None
        vc = self.make(script=[[{"type": "start", "conversation_id": 4},
                                {"type": "token", "text": "The galaxy is huge, friend. "},
                                {"type": "token", "text": "Truly."}, {"type": "done"}]],
                       on_say=lambda text, s: said.append((text, s)), on_heard=on_heard)
        vc.start()
        self.assertTrue(wait_for(lambda: vc.state == "listening"))
        self.ws.inbox.put({"type": "transcript", "text": "stop showing the words"})
        self.assertTrue(wait_for(lambda: "Okay, no more words." in self.brain.said))
        self.assertEqual(self.brain.chats, [], "a command the host took never reaches her as a turn")
        self.assertTrue(wait_for(lambda: vc.state == "listening"))
        self.assertEqual(said, [], "her local line isn't a sentence of her reply")
        self.ws.inbox.put({"type": "transcript", "text": "tell me about space"})
        self.assertTrue(wait_for(lambda: len(said) == 2, timeout=5), said)
        self.assertEqual([t for t, _ in said], ["The galaxy is huge, friend.", "Truly."])
        self.assertTrue(all(sec > 0 for _, sec in said))
        self.assertEqual(heard, ["stop showing the words", "tell me about space"])

    def test_a_host_command_can_end_voice_mode_after_her_line(self):
        vc = self.make(on_heard=lambda text: {"say": "Okay. Talk soon.", "then": "stop"})
        vc.start()
        self.assertTrue(wait_for(lambda: vc.state == "listening"))
        self.ws.inbox.put({"type": "transcript", "text": "we're done"})
        self.assertTrue(wait_for(lambda: not vc.on, timeout=5), self.states())
        self.assertIn("Okay. Talk soon.", self.brain.said)

    def test_mute(self):
        vc = self.start_listening()
        vc.set_muted(True)
        self.assertEqual(vc.state, "muted")
        self.assertEqual(self.ws.types()[-1], "pause")
        vc.tap()                                 # the orb unmutes, like the phone
        self.assertTrue(wait_for(lambda: vc.state == "listening"))
        self.assertFalse(vc.muted)

    def test_stop_lets_everything_go(self):
        vc = self.start_listening()
        vc.stop()
        self.assertEqual(vc.state, "off")
        self.assertTrue(self.ws.closed)
        self.assertFalse(vc.claim.path.exists())
        self.assertTrue(wait_for(lambda: self.source.closed == 1), "arecord is closed")
        self.assertEqual(self.events[-1], {"type": "brain_voice", "event": "level", "v": 0})

    def test_confirmation_card_and_continue(self):
        script = [[{"type": "start", "conversation_id": 4},
                   {"type": "pending", "id": 12, "tool": "run_command", "conversation_id": 4,
                    "args": {"command": "rm old.log", "cwd": "~/tmp"}},
                   {"type": "token", "text": "That needs your tap, friend."}, {"type": "done"}],
                  [{"type": "start", "conversation_id": 4}, {"type": "token", "text": "Gone."}, {"type": "done"}]]
        vc = self.start_listening(script=script)
        self.ws.inbox.put({"type": "transcript", "text": "delete the old log"})
        self.assertTrue(wait_for(lambda: any(e.get("event") == "pending" for e in self.events)))
        card = next(e["card"] for e in self.events if e.get("event") == "pending")
        self.assertEqual(card["id"], 12)
        self.assertIn("rm old.log", card["detail"])
        self.assertIn("needs your confirmation", card["title"])
        self.assertEqual(vc.status()["pending"][0]["id"], 12)
        self.assertTrue(wait_for(lambda: vc.state == "listening"))
        vc.decide(12, True)
        self.assertEqual(self.brain.confirmed, [12])
        self.assertTrue(wait_for(lambda: len(self.brain.chats) == 2))
        self.assertEqual(self.brain.chats[1], {"text": None, "continue_after": 12, "conversation_id": 4,
                                               "voice": False})
        self.assertTrue(wait_for(lambda: "Gone." in self.brain.said))
        self.assertEqual(vc.status()["pending"], [])

    def test_cancel_card(self):
        vc = self.start_listening()
        vc.pending[5] = {"id": 5}
        r = vc.decide(5, False)
        self.assertEqual(self.brain.cancelled, [5])
        self.assertEqual(r["text"], "Cancelled")

    def test_waits_for_the_wake_listener_to_let_go(self):
        src = FakeSource(busy_times=2)
        vc = self.make(source=src)
        vc.start()
        self.assertTrue(wait_for(lambda: vc.state == "listening", timeout=4), self.states())

    def test_mic_never_free(self):
        src = FakeSource(busy_times=100)
        vc = self.make(source=src)
        vc.start()
        self.assertTrue(wait_for(lambda: vc.state == "off", timeout=4))
        self.assertIn("Can't open the mic", vc.error)
        self.assertFalse(vc.claim.path.exists())

    def test_refused_token(self):
        class Closed(Exception):
            def __init__(self, code):
                self.rcvd = type("R", (), {"code": code})()

        def refuse(url, headers):
            ws = FakeWS()
            ws.send = lambda m: None
            ws.inbox.put(Closed(4401))
            return ws
        vc = self.make(ws_connect=refuse)
        vc.start()
        self.assertTrue(wait_for(lambda: vc.state == "off"))
        self.assertIn("refused the token", vc.error)

    def test_quiet_spell_turns_it_off(self):
        vc = self.start_listening()
        self.ws.inbox.put({"type": "timeout"})
        self.assertTrue(wait_for(lambda: vc.state == "off"))
        self.assertIn("quiet spell", vc.error)

    def test_preview_in_voice_mode_pauses_listening(self):
        vc = self.start_listening()
        vc.preview()
        self.assertTrue(wait_for(lambda: "Cerys here. This is how I sound now." in self.brain.said))
        self.assertTrue(wait_for(lambda: vc.state == "listening" and "speaking" in self.states()))

    def test_warms_on_every_speech_start_and_keeps_the_conversation_id(self):
        vc = self.start_listening()
        self.assertTrue(wait_for(lambda: len(self.brain.warms) >= 1), self.brain.warms)
        n = len(self.brain.warms)
        for i in range(2):
            self.ws.inbox.put({"type": "speech_start"})
            self.assertTrue(wait_for(lambda: len(self.brain.warms) >= n + i + 1), self.brain.warms)
        self.assertTrue(all(cid == 4 for cid in self.brain.warms),
                        "the brain dedupes, the client warms every turn")
        # The server's voice config is updated when a turn reveals the conversation id.
        self.assertEqual(self.ws.sent[1], {"type": "config", "end_silence_ms": 700})

    def test_delayed_filler_for_other_tools(self):
        script = [[{"type": "start", "conversation_id": 4},
                   {"type": "tool", "phase": "start", "name": "list_notes"},
                   "pause", "pause", "pause",
                   {"type": "tool", "phase": "done", "name": "list_notes", "ok": True},
                   {"type": "token", "text": "No notes yet."}, {"type": "done"}]]
        self.start_listening(script=script)
        self.ws.inbox.put({"type": "speech_start"})
        self.ws.inbox.put({"type": "transcript", "text": "do I have notes"})
        self.assertTrue(wait_for(lambda: "No notes yet." in self.brain.said, timeout=5), self.brain.said)
        self.assertIn(self.brain.said[0], bl.TOOL_FILLERS)

    def test_confirmation_cards_read_like_the_phone(self):
        c = bl.confirmation_card({"id": 3, "tool": "fetch_url", "args": {"url": "https://example.org/x"}})
        self.assertIn("Open this web page: https://example.org/x", c["detail"])
        long = "Change the event “Dentist”\n" + "x" * 2000 + "\nlocation: none becomes Main St"
        c = bl.confirmation_card({"id": 5, "tool": "planner_change", "args": {"item": "event:1", "_shown": {"question": long}}})
        self.assertEqual(c["detail"], long)             # the whole question: the last line matters too
        self.assertIn("A change in the Planner", c["title"])
        c = bl.confirmation_card({"id": 4, "tool": "start_job", "summary": "Coding job in proj with cerys"})
        self.assertEqual(c["detail"], "Coding job in proj with cerys")


class NetworkLogTest(unittest.TestCase):
    """Her brain on another computer is one row an hour; on this one there is none."""

    def rows(self, base):
        with tempfile.TemporaryDirectory() as tmp:
            secrets = Path(tmp) / "secrets.toml"
            secrets.write_text('token = "t"\nallowed_logins = ["me@example.com"]\n')
            client = bl.BrainClient(base, secrets=secrets, transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
            with mock.patch.dict(bl._link_logged, clear=True), mock.patch.dict(os.environ, {"CERYS_APP_EGRESS_DIR": tmp + "/egress"}):
                import net_ledger
                if net_ledger._egress is None:
                    self.skipTest("Cerys Desktop isn't installed here")
                client.request("GET", "/api/voices")
                client.request("POST", "/api/memory/remember", {"text": "a private thing"})
                found = net_ledger._egress.read_events()
                raw = "".join(p.read_text() for p in Path(tmp).glob("egress/*.jsonl"))
        self.assertNotIn("private thing", raw)
        return [(r["destination"], r["purpose"], r["outcome"]) for r in found]

    def test_a_brain_elsewhere_is_one_row_an_hour(self):
        self.assertEqual(self.rows("https://brain.example:8443"), [("brain.example:8443", "cerys.brain", "unknown")])

    def test_a_brain_here_is_none(self):
        self.assertEqual(self.rows("http://127.0.0.1:8190"), [])


if __name__ == "__main__":
    unittest.main()


# ---------------------------------------------------------------------------
# Her shape in Cerys Desktop's Brain: the desk's `shape` tool
# ---------------------------------------------------------------------------
class Shape(unittest.TestCase):
    class Recorder:
        def __init__(self, fail=False):
            self.sent, self.fail = [], fail

        def report(self, events, origin=None):
            if self.fail:
                raise bl.BrainError("away")
            self.sent.extend(events)

    def test_reports_one_whitelisted_event(self):
        rec = self.Recorder()
        with mock.patch.dict(os.environ, {"CERYS_ACTIVITY": "1"}):
            out = bl.report_form(" Galaxy ", client=rec)
            self.assertEqual(rec.sent, [{"kind": "form", "form": "galaxy", "asked": False}])
            self.assertIn("galaxy", out)
            bl.report_form("word", "  hi   there ", client=rec, asked=True)
            self.assertEqual(rec.sent[-1], {"kind": "form", "form": "word", "asked": True, "word": "hi there"})
            bl.report_form("heart", client=rec, asked="true")
            self.assertTrue(rec.sent[-1]["asked"], "a model's 'true' string counts as asked")

    def test_refuses_unknown_forms_and_bad_words(self):
        rec = self.Recorder()
        with mock.patch.dict(os.environ, {"CERYS_ACTIVITY": "1"}):
            self.assertIn("Unknown form", bl.report_form("tesseract", client=rec))
            self.assertIn("word is required", bl.report_form("word", "x" * 17, client=rec))
            self.assertIn("word is required", bl.report_form("word", "<b>", client=rec))
        self.assertEqual(rec.sent, [], "nothing reaches the brain for a refused shape")

    def test_off_and_away_are_honest(self):
        rec = self.Recorder()
        with mock.patch.dict(os.environ, {"CERYS_ACTIVITY": "0"}):
            self.assertIn("switched off", bl.report_form("core", client=rec))
        self.assertEqual(rec.sent, [])
        with mock.patch.dict(os.environ, {"CERYS_ACTIVITY": "1"}):
            self.assertIn("Couldn't reach", bl.report_form("core", client=self.Recorder(fail=True)))

    def test_same_forms_as_the_brain_and_a_neutral_tool(self):
        import re
        import safety
        import tools
        server = (Path(__file__).resolve().parents[2] / "server" / "activity.py").read_text()
        block = re.search(r"FORMS = \(([^)]*)\)", server).group(1)
        self.assertEqual(tuple(re.findall(r'"([a-z]+)"', block)), bl.FORMS)
        self.assertIn("shape", tools.TOOLS)
        schema = {t["function"]["name"]: t for t in tools.build_ollama_tools()}["shape"]["function"]["parameters"]
        self.assertEqual(schema["properties"]["asked"]["type"], "boolean")
        self.assertEqual(schema["required"], ["form"])
        self.assertIn("shape", safety.NEUTRAL_TOOLS, "changing her picture needs no confirmation")
        self.assertEqual(bl.clean_word("Cerys!"), "Cerys!")
        self.assertEqual(bl.clean_word(7), "")


class BargeHelpers(unittest.TestCase):
    def test_real_words_and_echo(self):
        for text in ("", "uh", "Thank you.", "mm hmm", "you"):
            self.assertFalse(bl.real_words(text), text)
        for text in ("stop", "wait a second", "Cerys, hold on"):
            self.assertTrue(bl.real_words(text), text)
        said = "The galaxy is about a hundred thousand light years across."
        self.assertTrue(bl.is_echo("a hundred thousand light years", said))
        self.assertFalse(bl.is_echo("wait what about the moon", said))
        self.assertFalse(bl.is_echo("hold on", ""))

    def test_resume_point_is_a_gap_just_before_the_cut(self):
        sr = 16000
        pcm = np.full(sr * 2, 8000, dtype="<i2")
        pcm[int(0.9 * sr):int(0.95 * sr)] = 0          # a gap between two words
        i = bl.resume_at(pcm, sr, played_s=1.4)
        self.assertTrue(int(0.88 * sr) <= i <= int(0.96 * sr), i / sr)
        self.assertEqual(bl.resume_at(pcm, sr, played_s=0.1), 0)

    def test_speaker_hold_and_resume_carries_on_from_the_cut(self):
        class SlowPlayer(FakePlayer):
            def __init__(self):
                super().__init__()
                self.cut = threading.Event()

            def play(self, pcm, sr):
                self.played.append(len(pcm))
                if self.cut.wait(timeout=2.0):
                    self.cut.clear()
                    return False
                return True

            def stop(self):
                self.stops += 1
                self.cut.set()

        sr = 16000
        player = SlowPlayer()
        sp = bl.Speaker(None, player)
        sp.enqueue("one long sentence", pcm=(np.full(sr * 3, 5000, dtype="<i2"), sr))
        sp.enqueue("the next", pcm=(np.full(sr, 5000, dtype="<i2"), sr))
        self.assertTrue(wait_for(lambda: len(player.played) == 1))
        time.sleep(1.0)
        sp.hold()
        time.sleep(0.2)
        self.assertEqual(len(player.played), 1, "held: nothing plays")
        sp.resume()
        self.assertTrue(wait_for(lambda: len(player.played) == 3, timeout=8), player.played)
        self.assertLess(player.played[1], sr * 3, "the cut sentence picks up part way through")
        self.assertGreater(player.played[1], sr * 2)
        self.assertEqual(player.played[2], sr)
        self.assertIn("one long sentence", sp.recent())


class EchoCancellerSetup(unittest.TestCase):
    def test_switched_off_in_tests(self):
        self.assertIn("switched off", bl.EchoCanceller.available())

    def test_config_and_start_with_a_fake_pipewire(self):
        runs, spawned = [], []
        sources = json.dumps([{"name": "alsa_input.usb-talk", "monitor_source": "",
                               "properties": {"alsa.id": "Talk"}},
                              {"name": "alsa_input.other", "monitor_source": "", "properties": {"alsa.id": "PCH"}}])

        class Proc:
            def poll(self):
                return None

            def terminate(self):
                spawned.append("terminated")

            def wait(self, timeout=None):
                return 0

        def run(cmd, **kw):
            runs.append(cmd)
            out = {("pactl", "-f"): sources, ("pactl", "get-default-sink"): "alsa_output.speakers\n",
                   ("pactl", "get-default-source"): "alsa_input.other\n"}.get(tuple(cmd[:2]), "")
            if cmd[1:3] == ["list", "short"]:
                out = f"1\t{ec.source}\n" if cmd[3] == "sources" else f"2\t{ec.sink}\n"
            return types.SimpleNamespace(returncode=0, stdout=out)

        def popen(cmd, **kw):
            spawned.append(cmd)
            return Proc()

        tmp = Path(tempfile.mkdtemp())
        ec = bl.EchoCanceller(popen=popen, run=run, runtime=tmp)
        with mock.patch.object(bl.EchoCanceller, "available", staticmethod(lambda: "")):
            self.assertTrue(ec.start("plughw:CARD=Talk"))
        conf = Path(spawned[0][2])
        text = conf.read_text()
        self.assertEqual(conf.stat().st_mode & 0o777, 0o600)
        self.assertIn('target.object = "alsa_input.usb-talk"', text, "the desk's card, not the default source")
        self.assertIn('target.object = "alsa_output.speakers"', text)
        self.assertIn("webrtc.noise_suppression = true", text)
        self.assertIn("webrtc.high_pass_filter = true", text)
        self.assertIn("priority.session = 1", text, "never the default device")
        ec.stop()
        self.assertIn("terminated", spawned)
        self.assertFalse(conf.exists(), "the config goes with it")
