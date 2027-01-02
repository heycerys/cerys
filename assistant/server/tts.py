"""Text-to-speech: Kokoro (ONNX, CPU), or the studio voice (Chatterbox-Turbo) when [tts] engine = "studio".

Cerys's expressive cues ([chuckle], [sigh], [happy]... see server/expressive.py) are spoken by the studio voice. Kokoro
can't laugh or change tone, so for Kokoro a cue is never read out: sounds become short pauses, tones change the pace
(and [whispering] the loudness) of the words after them. Whenever the studio voice can't answer (off, loading, no room
on the GPU, crashed), the sentence is spoken by Kokoro.

The default output is AAC in a fragmented MP4 (`audio/mp4`), about 8-10x less cellular data than
WAV. The API falls back to WAV if ffmpeg is unavailable or encoding fails; `synthesize()` keeps
returning WAV for the tests and the voice-chat test helpers.

Her voice is one shared choice (data/voice.json, 0600): the phone's Settings and Cerys Desktop's Brain module both set it, and a
request that names no voice gets it. Unset, it is [tts] voice.
"""
import io
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import wave

import numpy as np

from . import activity, expressive
from .config import DATA_DIR, MODELS_DIR, settings
from .studio import STUDIO

log = logging.getLogger("assistant.tts")
C = settings["tts"]
MODEL_DIR = MODELS_DIR
MODEL_PATH = MODEL_DIR / "kokoro-v1.0.onnx"
VOICES_PATH = MODEL_DIR / "voices-v1.0.bin"
_kokoro = None
_lock = threading.Lock()


def _get():
    global _kokoro
    with _lock:
        if _kokoro is None:
            import onnxruntime as ort
            from kokoro_onnx import Kokoro
            t = time.monotonic()
            opts = ort.SessionOptions()
            opts.intra_op_num_threads = C["cpu_threads"]
            sess = ort.InferenceSession(str(MODEL_PATH), opts, providers=["CPUExecutionProvider"])
            _kokoro = Kokoro.from_session(sess, str(VOICES_PATH))
            log.info("kokoro loaded in %.1fs", time.monotonic() - t)
        return _kokoro


def preload() -> None:
    if MODEL_PATH.exists():
        threading.Thread(target=_get, daemon=True).start()


def warm() -> None:
    """The app is about to talk: start the studio voice if it's on (no-op otherwise)."""
    STUDIO.warm()


def engine_status() -> dict:
    return {"engine": "studio" if STUDIO.status()["enabled"] else "kokoro", "studio": STUDIO.status()}


def available() -> bool:
    return MODEL_PATH.exists() and VOICES_PATH.exists()


def voices() -> list[str]:
    # English voices only: a* = American, b* = British
    return sorted(v for v in _get().get_voices() if v[:1] in ("a", "b"))


# ---------- her voice: one shared choice ----------
VOICE_PREFS = DATA_DIR / "voice.json"
_prefs = {"mtime": None, "voice": None}
_prefs_lock = threading.Lock()


def _chosen() -> str | None:
    """The voice picked on the phone or in Cerys Desktop, if any (re-read when the file changes)."""
    with _prefs_lock:
        try:
            mtime = VOICE_PREFS.stat().st_mtime_ns
            if _prefs["mtime"] != mtime:
                data = json.loads(VOICE_PREFS.read_text(encoding="utf-8"))
                v = data.get("voice") if isinstance(data, dict) else None
                ok = isinstance(v, str) and activity.VOICE_NAME.match(v)
                _prefs.update(mtime=mtime, voice=v if ok else None)
        except (OSError, ValueError):
            _prefs.update(mtime=None, voice=None)
        return _prefs["voice"]


def current_voice() -> str:
    """Her voice now: the shared choice, else [tts] voice."""
    return _chosen() or C["voice"]


def voice_chosen() -> bool:
    return _chosen() is not None


def set_voice(name: str) -> str:
    """Make `name` her voice everywhere (the phone, desktop voice mode). Owner-only file, written atomically."""
    if not isinstance(name, str) or name not in voices():
        raise ValueError("unknown voice")
    tmp = VOICE_PREFS.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({"voice": name}, f)
    os.chmod(tmp, 0o600)
    os.replace(tmp, VOICE_PREFS)
    activity.publish({"kind": "voice", "voice": name})
    return name


# What is only good to look at is never read out. The phone leaves it out already (web/words.js, Speech); this is for everything else that asks.
_FENCED = re.compile(r"^[ \t]*(`{3,}|~{3,})[^\n]*(?:\n.*?)?(?:^[ \t]*\1[`~]*[ \t]*$|\Z)", re.S | re.M)
_TABLE_ROW = re.compile(r"^[ \t]*\|.*$", re.M)
_LINK = re.compile(r"!?\[([^\]\n]+)\]\(<?https?://[^)\s]+>?(?:\s+\"[^\"]*\")?\)")


# Her name is pronounced SEH-riss. The voices misread "Cerys" as "SUR-eez" (her own ears then write "sorry"), whereas "Serris" is spoken SEH-riss.
_NAME = re.compile(r"\bCerys(?=\b|['’]s)", re.I)


def clean_for_speech(text: str) -> str:
    text = _TABLE_ROW.sub("", _FENCED.sub("", text))
    text = _LINK.sub(r"\1", text)
    text = re.sub(r"https?://\S+", "link", text)
    text = _NAME.sub("Serris", re.sub(r"[*_#`>|~]+", " ", text))
    return " ".join(text.split())


# Kokoro's speech comes out at about -20 dBFS and varies by ~2 dB from sentence to sentence. Every
# sentence is brought to the same speech level ([tts] loudness_db), then scaled by the volume the
# phone asks for (Settings → Cerys's volume; iOS ignores volume set by web pages, so it's done here).
# Peaks above LIMIT are rounded off smoothly instead of clipping.
LOUDNESS_DB = float(C.get("loudness_db", -16.0))
LIMIT = 0.89   # -1 dBFS


def level(samples: np.ndarray, volume: float = 1.0) -> np.ndarray:
    x = np.asarray(samples, dtype=np.float32)
    voiced = x[np.abs(x) > 0.01]
    if voiced.size:
        rms = float(np.sqrt(np.mean(voiced ** 2)))
        x = x * min(10 ** (LOUDNESS_DB / 20) / rms, 8.0)   # never boost near-silence by more than 18 dB
    x = x * max(0.0, min(1.0, volume))
    over = np.abs(x) > LIMIT
    if over.any():   # soft limiter: approaches but never reaches full scale
        a = np.abs(x[over])
        x[over] = np.sign(x[over]) * (LIMIT + (1 - LIMIT) * np.tanh((a - LIMIT) / (1 - LIMIT)))
    return x


def _wav(samples: np.ndarray, sr: int) -> bytes:
    pcm = (np.clip(samples, -1, 1) * 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes(pcm)
    return buf.getvalue()


def _aac(wav_bytes: bytes) -> bytes | None:
    """AAC in a fragmented MP4, playable by iOS Safari and most browsers; None on failure."""
    if not shutil.which("ffmpeg"):
        return None
    try:
        r = subprocess.run(
            ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", "pipe:0",
             "-map_metadata", "-1", "-ac", "1", "-c:a", "aac", "-b:a", str(C.get("aac_bitrate", "48k")),
             "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", "pipe:1"],
            input=wav_bytes, capture_output=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout if r.returncode == 0 and r.stdout else None


def synthesize(text: str, voice: str | None = None, speed: float | None = None,
               volume: float | None = None) -> tuple[bytes, int]:
    samples, sr, ms = _wav_parts(text, voice, speed, volume)
    return _wav(samples, sr), ms


KOKORO_SR = 24000


def _silence(seconds: float, sr: int = KOKORO_SR) -> np.ndarray:
    return np.zeros(int(sr * max(0.0, seconds)), dtype=np.float32)


def _wav_parts(text: str, voice: str | None, speed: float | None, volume: float | None):
    text = clean_for_speech(text)[:1000]
    if not text:
        raise ValueError("nothing to say")
    vol = 1.0 if volume is None else volume
    voice = voice or current_voice()
    # The studio voice is her default voice with expression; a voice picked by hand in Settings stays Kokoro.
    if voice == C["voice"] and STUDIO.status()["enabled"]:
        t0 = time.monotonic()
        got = STUDIO.speak(expressive.for_studio(text))
        if got is not None:
            samples, sr = got
            return level(samples, vol), sr, int((time.monotonic() - t0) * 1000)
    return _kokoro_parts(text, voice, speed, vol)


def _kokoro_parts(text: str, voice: str, speed: float | None, vol: float):
    """Kokoro, split at the cues: each stretch of words at its own pace and loudness, silences where sounds were."""
    speed = max(0.5, min(2.0, float(speed or C["speed"])))
    k = _get()
    if voice not in k.get_voices():
        voice = C["voice"]
    lang = "en-gb" if voice.startswith("b") else "en-us"
    t0, sr, parts = time.monotonic(), KOKORO_SR, []
    for seg in expressive.for_kokoro(text):
        parts.append(_silence(seg.pause_before, sr))
        if seg.text:
            with _lock:
                samples, sr = k.create(seg.text, voice=voice, speed=max(0.5, min(2.0, speed * seg.pace)), lang=lang)
            parts.append(level(samples, vol * seg.gain))
        parts.append(_silence(seg.pause_after, sr))
    ms = int((time.monotonic() - t0) * 1000)
    samples = np.concatenate(parts)
    if not samples.size:                      # only cues and nothing to say: a breath of silence, not an error
        samples = _silence(0.25, sr)
    return samples, sr, ms


def synthesize_media(text: str, voice: str | None = None, speed: float | None = None,
                     volume: float | None = None, fmt: str | None = None) -> tuple[bytes, str, int]:
    """(body, media_type, synthesis_ms). AAC by default, WAV if asked or if encoding fails."""
    samples, sr, ms = _wav_parts(text, voice, speed, volume)
    wav_bytes = _wav(samples, sr)
    fmt = (fmt or C.get("format", "aac")).lower()
    if fmt == "aac":
        aac = _aac(wav_bytes)
        if aac:
            return aac, "audio/mp4", ms
    return wav_bytes, "audio/wav", ms
