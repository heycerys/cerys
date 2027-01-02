"""TTS level tests: every sentence comes out at the same loudness ([tts] loudness_db), the volume the
phone asks for scales it, and nothing clips. Uses the local Kokoro model; no network:
    .venv/bin/python scripts/test_tts.py
"""
import io
import os
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import numpy as np

TMP = Path(tempfile.mkdtemp(prefix="assistant-tts-"))
os.environ["ASSISTANT_DATA_DIR"] = str(TMP / "data")
os.environ["ASSISTANT_WORKSPACE"] = str(TMP / "workspace")
os.environ["XDG_STATE_HOME"] = str(TMP / "state")          # never Cerys Desktop's real state: its key, Planner or mailbox
os.environ["CERYS_CONFIG_DIR"] = str(TMP / "cerys")  # never the owner's slots, API models or their keys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import tts  # noqa: E402
from server.config import settings as _settings  # noqa: E402

_settings["tts"]["engine"] = "kokoro"     # tests never start the real studio voice, whatever settings.toml says

results: list[bool] = []
SENTENCES = ["One sec, checking.",
             "Tomorrow in London, it'll be partly cloudy with a high around 47 and a low near 38.",
             "Saved your groceries note.",
             "Honestly? I'd skip it. The reviews are rough and the ending falls flat."]


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


def db(x: float) -> float:
    return 20 * np.log10(max(x, 1e-9))


def raw(text: str) -> np.ndarray:
    samples, _ = tts._get().create(text, voice="af_heart", speed=1.0, lang="en-us")
    return np.asarray(samples, dtype=np.float32)


def speech_rms(x: np.ndarray, mask: np.ndarray) -> float:
    return db(float(np.sqrt(np.mean(x[mask] ** 2))))


def wav_samples(wav: bytes) -> np.ndarray:
    with wave.open(io.BytesIO(wav)) as w:
        return np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768


def main():
    before, after, half = [], [], []
    peaks = []
    for text in SENTENCES:
        x = raw(text)
        mask = np.abs(x) > 0.01
        y = tts.level(x, 1.0)
        before.append(speech_rms(x, mask))
        after.append(speech_rms(y, mask))
        half.append(speech_rms(tts.level(x, 0.5), mask))
        peaks.append(float(np.abs(y).max()))
    target = tts.LOUDNESS_DB
    check(all(abs(a - target) < 1.0 for a in after), f"every sentence lands at {target:.0f} dBFS speech level",
          ", ".join(f"{a:.1f}" for a in after))
    spread_before, spread_after = max(before) - min(before), max(after) - min(after)
    check(spread_after < spread_before and spread_after < 1.0, "sentences are more even than Kokoro's raw output",
          f"spread {spread_before:.1f} dB → {spread_after:.1f} dB")
    gain = np.mean(after) - np.mean(before)
    check(gain > 2.5, "louder than before", f"+{gain:.1f} dB on average (raw was {np.mean(before):.1f} dBFS)")
    check(max(peaks) < 1.0, "the limiter keeps peaks below full scale", f"highest peak {db(max(peaks)):.2f} dBFS")
    check(all(abs((a - h) - 6.02) < 0.5 for a, h in zip(after, half)), "volume 0.5 is 6 dB quieter",
          ", ".join(f"{a - h:.1f}" for a, h in zip(after, half)))

    wav, _ = tts.synthesize(SENTENCES[1], "af_heart", 1.0)
    pcm = wav_samples(wav)
    check(bool(np.abs(pcm).max() < 32767 / 32768), "WAV output never hits the int16 limit")
    quiet, _ = tts.synthesize(SENTENCES[1], "af_heart", 1.0, 0.25)
    check(db(np.abs(wav_samples(quiet)).max()) < db(np.abs(pcm).max()) - 9, "synthesize() applies the volume")

    from fastapi.testclient import TestClient
    from server.app import app
    from server.config import settings
    from server.security import TOKEN
    client = TestClient(app)
    H = {"Tailscale-User-Login": settings["server"]["allowed_logins"][0], "Authorization": f"Bearer {TOKEN}"}
    r = client.post("/api/tts", headers=H, json={"text": "Hello there.", "volume": 1.5})
    check(r.status_code == 422, "/api/tts refuses a volume above 1", str(r.status_code))
    loud = client.post("/api/tts", headers=H, json={"text": "Hello there.", "volume": 1.0, "format": "wav"})
    soft = client.post("/api/tts", headers=H, json={"text": "Hello there.", "volume": 0.3, "format": "wav"})
    rl, rs = (db(float(np.sqrt(np.mean(wav_samples(r.content) ** 2)))) for r in (loud, soft))
    check(loud.status_code == soft.status_code == 200 and rl - rs > 9, "/api/tts honours the volume", f"{rl - rs:.1f} dB apart")
    aac, mime, _ = tts.synthesize_media(SENTENCES[1], "af_heart", 1.0, 1.0, "aac")
    wav2, _, _ = tts.synthesize_media(SENTENCES[1], "af_heart", 1.0, 1.0, "wav")
    check(mime == "audio/mp4" and aac[4:8] == b"ftyp" and len(aac) < len(wav2) * 0.5,
          "AAC output is small and a real MP4", f"{len(aac)} vs {len(wav2)} bytes")
    r = client.post("/api/tts", headers=H, json={"text": "Hello there."})
    check(r.status_code == 200 and r.headers.get("content-type", "").startswith("audio/mp4"),
          "/api/tts defaults to AAC", r.headers.get("content-type", ""))


# ---------- her expressive cues (server/expressive.py, server/studio.py, web/app.js) ----------

CUE_LINES = ["Oh, you renamed it again? [chuckle] Bold move.", "[sigh] Hmm... the backup didn't finish.",
             "[happy] Ha! It works.", "[whispering] Don't tell anyone. [laughs]", "[smiles] Sure thing."]


def cues() -> None:
    from server import expressive as ex
    said = []
    real = tts._get()

    class Recorder:                       # stands in for Kokoro: records what it is asked to say
        def get_voices(self):
            return real.get_voices()

        def create(self, text, voice, speed, lang):
            said.append((text, speed))
            return np.zeros(2400, dtype=np.float32), 24000

    old, tts._kokoro = tts._kokoro, Recorder()
    try:
        for line in CUE_LINES:
            tts._wav_parts(line, None, None, None)
        only_cue, sr, _ = tts._wav_parts("[chuckle]", None, None, None)
    finally:
        tts._kokoro = old
    check(bool(said) and not any("[" in t for t, _ in said), "Kokoro never reads a cue out", f"{len(said)} stretches")
    check(("Ha! It works.", 1.06) in [(t, round(s, 2)) for t, s in said], "[happy] speeds up the words after it")
    check(any(t == "Don't tell anyone." and s < 1.0 for t, s in said), "[whispering] slows the words after it")
    check(only_cue.size > 0 and not only_cue.any(), "a sentence that is only a cue is a short silence, not an error",
          f"{only_cue.size / sr:.2f}s")
    segs = ex.for_kokoro("Oh, again? [chuckle] Bold move.")
    check(len(segs) == 2 and segs[0].pause_after > 0 and segs[1].pause_before > 0, "a sound becomes a pause in place")
    st_text = ex.for_studio("[laughs] Fine. [whispers] ok [smiles] [1] done")
    check(st_text == "[laugh] Fine. [whispering] ok [1] done",
          "studio text: variants become the model's tags, unknown cues go, [1] stays", st_text)
    check(ex.strip("Oh, again? [chuckle] Bold move.") == "Oh, again? Bold move.", "strip() removes cues")
    wav, _ = tts.synthesize("[whispering] Don't tell anyone. [laughs]")
    check(len(wav_samples(wav)) > 2400, "real Kokoro speaks a cue line (pace below 1.0 included)")


FAKE_WORKER = r'''
import json, math, os, struct, sys, time
mode, heard = sys.argv[1], sys.argv[2]
out = os.fdopen(1, "wb", buffering=0)
if mode == "fail":
    out.write(b"FAIL load: OSError\n"); sys.exit(1)
out.write(b"READY 24000\n")
for line in sys.stdin:
    req = json.loads(line)
    if req["op"] == "quit":
        break
    with open(heard, "a") as f:
        f.write(req["text"] + "\n")
    if mode == "crash":
        sys.exit(3)
    if mode == "hang":
        time.sleep(60)
    n = 4800
    out.write(struct.pack("<Ii", n, 0) + struct.pack(f"<{n}f", *[0.3 * math.sin(i / 10) for i in range(n)]))
'''


def studio_manager() -> None:
    """The studio voice's manager, with a fake worker that speaks the same protocol (never the real model)."""
    from server import expressive as ex
    from server import studio as st
    C, saved = st.C, dict(st.C)
    fake, heard = TMP / "fake_worker.py", TMP / "studio_heard.txt"
    fake.write_text(FAKE_WORKER)
    ref, snap = TMP / "ref.wav", TMP / "snap"
    ref.write_bytes(b"RIFF")
    snap.mkdir(exist_ok=True)
    (snap / "t3_turbo_v1.safetensors").write_bytes(b"x")
    spawned = []

    def popen_for(mode):
        def popen(cmd, **kw):
            spawned.append(cmd)
            return subprocess.Popen([sys.executable, str(fake), mode, str(heard)], stdin=kw["stdin"],
                                    stdout=kw["stdout"], stderr=subprocess.DEVNULL)
        return popen

    C.update(engine="kokoro", studio_python=sys.executable, studio_ref=str(ref), studio_model_dir=str(snap),
             studio_wait_s=10, studio_idle_s=1800, studio_need_mib=4096)
    old_studio, old_timeout = tts.STUDIO, st.SYNTH_TIMEOUT_S
    try:
        s = st.Studio(popen=popen_for("ok"), vram=lambda: 16000)
        check(s.speak("Hi.") is None and not spawned, "studio off: no worker is started")
        C["engine"] = "studio"
        s = st.Studio(popen=popen_for("ok"), vram=lambda: 900)
        check(s.speak("Hi.") is None and not spawned and "900 MiB" in s.reason,
              "not enough free VRAM: Kokoro, and no worker is started", s.reason)
        s = st.Studio(popen=popen_for("ok"), vram=lambda: 16000)
        got = s.speak(ex.for_studio("[laughs] Fine."))
        check(got is not None and got[1] == 24000 and got[0].size == 4800, "the studio voice answers a sentence")
        check(heard.read_text().splitlines()[-1] == "[laugh] Fine.", "the worker gets the model's own tags")
        tts.STUDIO = s
        studio_len = tts._wav_parts("[chuckle] Bold move.", None, None, None)[0].size
        kokoro_len = tts._wav_parts("[chuckle] Bold move.", "bf_lily", None, None)[0].size
        check(studio_len == 4800 and kokoro_len != 4800,
              "her default voice uses the studio; a voice picked in Settings stays Kokoro")
        tts.STUDIO = old_studio
        s.stop()
        check(s.state == "off" and s.proc is None, "stop() ends the worker")

        s = st.Studio(popen=popen_for("fail"), vram=lambda: 16000)
        check(s.speak("Hi.") is None and s.state == "failed" and "load" in s.reason,
              "a worker that can't load: Kokoro, with the reason", s.reason)
        n = len(spawned)
        check(s.speak("Again.") is None and len(spawned) == n, "after a failure it waits before trying again")
        s = st.Studio(popen=popen_for("crash"), vram=lambda: 16000)
        check(s.speak("Hi.") is None and s.state == "failed", "a crash mid-sentence: Kokoro for that sentence",
              s.reason)
        st.SYNTH_TIMEOUT_S = 1
        s = st.Studio(popen=popen_for("hang"), vram=lambda: 16000)
        t0 = time.monotonic()
        check(s.speak("Hi.") is None and time.monotonic() - t0 < 6 and s.proc is None,
              "a hung worker is killed after the timeout", f"{time.monotonic() - t0:.1f}s")
        st.SYNTH_TIMEOUT_S = old_timeout
        C["studio_idle_s"] = 0.3
        s = st.Studio(popen=popen_for("ok"), vram=lambda: 16000)
        s.speak("Hi.")
        p = s.proc
        time.sleep(1.5)
        check(s.state == "off" and p is not None and p.poll() is not None,
              "after studio_idle_s the worker exits (hands the GPU back)")
    finally:
        tts.STUDIO, st.SYNTH_TIMEOUT_S = old_studio, old_timeout
        C.clear()
        C.update(saved)

    os.environ["CERYS_TEST_PLANTED"] = "secret-ish"
    env = st._worker_env()
    check("CERYS_TEST_PLANTED" not in env and set(env) <= {"HOME", "PATH", "LANG", "LC_ALL", "XDG_CACHE_HOME",
                                                             "HF_HOME", "CUDA_VISIBLE_DEVICES"},
          "the worker gets a minimal environment", ",".join(sorted(env)))
    del os.environ["CERYS_TEST_PLANTED"]
    prefix = st._no_network_prefix()
    if prefix:
        r = subprocess.run([*prefix, "cat", "/proc/net/dev"], capture_output=True, text=True)
        ifaces = [ln.split(":")[0].strip() for ln in r.stdout.splitlines()[2:]]
        check(ifaces == ["lo"], "the worker's private namespace has no network (loopback only)", str(ifaces))
    else:
        print("skip: no private network namespace on this machine (the worker still runs offline)")


def phone_cues() -> None:
    """web/words.js knows every cue of server/expressive.py (how they look there: scripts/test_words.mjs), and what isn't speech isn't read out."""
    import json
    from server import expressive
    known = set(expressive.SOUNDS) | set(expressive.TONES) | set(expressive.ALIASES) | {expressive.PAUSE}
    if shutil.which("node"):
        words = Path(__file__).resolve().parent.parent / "web/words.js"
        r = subprocess.run(["node", "-e", "require(process.argv[1]); console.log(JSON.stringify([...CerysWords.CUES.keys()]))", str(words)], capture_output=True, text=True)
        missing = known - set(json.loads(r.stdout or "[]"))
        check(not missing, "the phone knows every cue her voice knows", missing)
    else:
        print("skip: node not installed (phone cues)")
    code = "Here:\n```python\nprint(1)\n```\n| a | b |\n|---|---|\nSee [the docs](https://e.example/a?b=1) and https://e.example, `ls`."
    check(tts.clean_for_speech(code) == "Here: See the docs and link ls .", "code, tables and addresses aren't read out", tts.clean_for_speech(code))
    check(tts.clean_for_speech("Cerys is here; Cerys's notes.") == "Serris is here; Serris's notes.", "Cerys is spoken SEH-riss", tts.clean_for_speech("Cerys is here; Cerys's notes."))
    check(tts.clean_for_speech("```\nx = 1") == "" and tts.clean_for_speech("a ``` b [sigh]") == "a b [sigh]", "nor a block that is cut off", tts.clean_for_speech("a ``` b [sigh]"))


if __name__ == "__main__":
    try:
        main()
        cues()
        studio_manager()
        phone_cues()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    sys.exit(1 if failed else 0)
