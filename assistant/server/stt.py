"""Speech-to-text with faster-whisper on CPU. iOS uploads audio/mp4 (AAC); ffmpeg decodes it.

Tap-to-talk audio has to be decoded from a seekable file (iOS puts the MP4 index at the end). On
Linux it lives in an anonymous memfd (memory only), passed to ffmpeg as /proc/self/fd/N; the upload
body is parsed in memory too, so the recording is never written to disk. (Only on a non-Linux host
without memfd does it fall back to a temp file, unlinked immediately.)

Hands-free voice chat also gets context and a small local fixer (the same ideas as Claude Code's
coding-tuned dictation): the previous exchange and common names are passed as Whisper's initial
prompt, and spoken punctuation / near-miss file and app names are corrected against a local
glossary. Nothing is written to disk or logged; the prompt and transcript stay in memory.
"""
import importlib.util
import logging
import os
import re
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

from . import net_log
from .config import ROOT, allow_model_downloads, settings, voice_enabled

log = logging.getLogger("assistant.stt")
C = settings["stt"]
_model = None
_lock = threading.Lock()
_transcribe_lock = threading.Lock()     # one transcription at a time (speculative and final share the model)


def _pins():
    spec = importlib.util.spec_from_file_location("server_model_pins", ROOT / "scripts" / "model_pins.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _model_path():
    """Verified pinned model path; downloads only when the owner explicitly allowed it."""
    pins = _pins()
    pin = pins.WHISPER
    if C.get("model") != "small.en":
        # Other sizes/configs are still allowed from a local verified cache path, never as an unpinned download.
        raise ValueError(f"speech model {C.get('model')!r} has no pinned manifest; use small.en or a local model folder")
    path = pins.cached(pin)
    if path is not None:
        return path
    if not allow_model_downloads():
        raise ValueError("the speech model isn't installed. Run assistant/scripts/setup_server.sh with voice, "
                         "or set [stt] allow_model_download = true explicitly.")
    ok = False
    try:
        path = pins.fetch(pin)
        ok = True
        return path
    finally:
        net_log.request("https://huggingface.co", "cerys.model_download", 0, ok, data_class="internal")


def _get_model():
    global _model
    with _lock:
        if _model is None:
            from faster_whisper import WhisperModel
            t = time.monotonic()
            opts = dict(device="cpu", compute_type=C["compute_type"], cpu_threads=C["cpu_threads"])
            path = _model_path()
            _model = WhisperModel(str(path), local_files_only=True, **opts)
            log.info("whisper %s loaded in %.1fs", C["model"], time.monotonic() - t)
        return _model


def preload() -> None:
    if not voice_enabled():
        return
    def load():
        try:
            _get_model()
        except Exception as exc:  # noqa: BLE001 - a missing/opted-out model must not crash startup
            log.info("speech model not preloaded: %s", exc)
    threading.Thread(target=load, daemon=True).start()


def _decode(data: bytes) -> np.ndarray:
    # MP4 from iOS keeps its index at the end, so ffmpeg needs a seekable file, not a pipe.
    # On Linux: an anonymous memfd holds the bytes in memory only; ffmpeg reads it through
    # /proc/self/fd/N. Never a path on disk (and no unlinked temp blocks left behind).
    path = None
    if hasattr(os, "memfd_create"):
        fd = os.memfd_create("cerys-audio", 0)
        try:
            view = memoryview(data)
            while view:
                written = os.write(fd, view)
                view = view[written:]
            os.lseek(fd, 0, os.SEEK_SET)
            src, pass_fds = f"/proc/self/fd/{fd}", (fd,)
            if not os.path.exists(src):
                raise OSError("no /proc/self/fd")
            proc = subprocess.run(
                ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", src,
                 "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                capture_output=True, timeout=60, pass_fds=pass_fds)
        finally:
            os.close(fd)
    else:
        # Non-Linux fallback only (the app's supported host is Linux).
        fd, path = tempfile.mkstemp(prefix="assistant-", suffix=".audio")
        try:
            with os.fdopen(fd, "wb", closefd=False) as f:
                f.write(data)
                f.flush()
            os.unlink(path)
            proc = subprocess.run(
                ["ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error", "-i", path,
                 "-ac", "1", "-ar", "16000", "-f", "f32le", "-"],
                capture_output=True, timeout=60)
        finally:
            os.close(fd)
            try:
                os.unlink(path)
            except FileNotFoundError:
                pass
    if proc.returncode != 0:
        raise ValueError("could not decode audio: " + proc.stderr.decode()[-200:])
    return np.frombuffer(proc.stdout, dtype=np.float32)


def _run(audio: np.ndarray, prompt: str | None = None, vad_filter: bool = True) -> str:
    with _transcribe_lock:
        segments, _info = _get_model().transcribe(audio, language=C.get("language") or None,
                                                  beam_size=C["beam_size"], vad_filter=vad_filter,
                                                  initial_prompt=prompt or None)
        return " ".join(s.text.strip() for s in segments).strip()


def transcribe(data: bytes, prompt: str | None = None) -> dict:
    t0 = time.monotonic()
    audio = _decode(data)
    t1 = time.monotonic()
    text = _run(audio, prompt=prompt)
    if text:
        try:
            text = fix_transcript(text, glossary())
        except Exception:  # noqa: BLE001 - a fixer bug must never drop the user's words
            pass
    t2 = time.monotonic()
    timing = {"audio_s": round(len(audio) / 16000, 2), "decode_ms": int((t1 - t0) * 1000),
              "stt_ms": int((t2 - t1) * 1000)}
    log.info("stt %s", timing)
    return {"text": text, "timings": timing}


# What Whisper tends to "hear" in background noise. In hands-free mode a stray sound must not
# start a conversation, so a turn that is only one of these is dropped.
_NOISE_ALWAYS = {"thanks for watching", "thank you for watching", "thank you so much for watching",
                 "please subscribe", "subtitles by the amaraorg community", "music", "applause"}
_NOISE_IF_SHORT = {"thank you", "thanks", "you", "bye", "bye bye", "okay", "ok", "hmm", "mm", "uh", "um"}


def _normalize(text: str) -> str:
    text = re.sub(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*", " ", text)   # [Music], (coughs), *laughs*
    return " ".join(re.sub(r"[^a-z0-9' ]+", " ", text.lower()).split())


# ---------- context for voice turns (Whisper initial_prompt + transcript fixer) ----------
VOICE_TERMS = ("Cerys, Cerys Desktop, Hyprland, Waybar, Firefox, Chromium, Kokoro, Parakeet, Strata, "
               "SearXNG, Tailscale, GitHub, OpenCode, Claude, ChatGPT")


def _load_dictation():
    spec = importlib.util.spec_from_file_location("server_dictation", ROOT / "scripts" / "dictation.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


dictation = _load_dictation()         # the Repls' microphone (desk/listen.py) uses the same file
fix_transcript = dictation.fix_transcript


def context_prompt(cid: int | None = None) -> str:
    """A short Whisper initial_prompt: common names and the last exchange of this conversation.
    Only reads the local conversation; nothing is written or logged."""
    base = f"Voice requests to Cerys on the user's workstation. Names and terms: {VOICE_TERMS}."
    recent: list[tuple[str, str]] = []
    try:
        if cid:
            from . import db
            if db.conversation_exists(cid):
                for m in db.get_messages(cid):
                    if m.get("role") not in ("user", "assistant") or m.get("tool_calls"):
                        continue
                    text = m.get("content") or ""
                    if not isinstance(text, str) or not text.strip():
                        continue
                    text = re.sub(r"\[[A-Za-z][A-Za-z ]{0,22}\]", " ", text)
                    text = " ".join(text.split())[:220]
                    if text:
                        recent.append((m["role"], text))
                recent = recent[-2:]
    except Exception:  # noqa: BLE001 - context is a bonus; transcription still works without it
        recent = []
    if recent:
        bits = [f"{'Assistant' if role == 'assistant' else 'User'}: {text}" for role, text in recent]
        base += " Previous exchange — " + " | ".join(bits) + "."
    return base[:900]


_GLOSSARY = {"at": 0.0, "terms": []}
_FILE_SUFFIXES = (".py", ".md", ".json", ".toml", ".ts", ".tsx", ".js", ".jsx", ".sh", ".css", ".html",
                  ".yaml", ".yml", ".c", ".h", ".cpp", ".rs", ".go")


MAX_TERMS = 3000        # all of this repository and room: a file that isn't known gets "corrected" into one that is


def _scan_files(terms: set[str], root: Path, cap: int = MAX_TERMS) -> None:
    try:
        root = root.resolve()
        base_depth = len(root.parts)
        for dirpath, dirnames, filenames in os.walk(root):
            p = Path(dirpath)
            depth = len(p.parts) - base_depth
            dirnames[:] = [] if depth >= 2 else [
                d for d in dirnames if not d.startswith(".")
                and d not in ("venv", "node_modules", "__pycache__", "data", "workspace")]
            for f in filenames:
                if len(terms) >= cap:
                    return
                if f.startswith(".") or Path(f).suffix not in _FILE_SUFFIXES:
                    continue
                terms.add(f)
                terms.add(Path(f).stem)
                if p != root:
                    terms.add(f"{p.relative_to(root)}/{f}")
    except Exception:  # noqa: BLE001
        pass


def glossary() -> list[str]:
    """Local terms for the transcript fixer: common names, home project folders, repo and
    workspace file names. Cached for a minute in memory only."""
    if _GLOSSARY["terms"] and time.monotonic() - _GLOSSARY["at"] < 60:
        return _GLOSSARY["terms"]
    terms = set(dictation.FIXED)
    try:
        for p in Path.home().iterdir():
            if p.is_dir() and not p.name.startswith("."):
                terms.add(p.name)
    except Exception:  # noqa: BLE001
        pass
    _scan_files(terms, Path.cwd())
    try:
        from .config import FILES_DIR, NOTES_DIR
        for folder in (NOTES_DIR, FILES_DIR):
            for p in folder.iterdir():
                if p.is_file() and not p.name.startswith("."):
                    terms.add(p.name)
                    terms.add(p.stem)
    except Exception:  # noqa: BLE001
        pass
    out = sorted((t for t in terms if t), key=len, reverse=True)[:MAX_TERMS]
    _GLOSSARY.update(at=time.monotonic(), terms=out)
    return out


# Words that usually mean the sentence is still going when a pause follows them. Used with the
# speculative transcript to extend the silence wait instead of cutting a thought in half.
_CONTINUATION = frozenset({
    # Words that almost never finish a spoken request; pronouns ("open it", "remind me") and
    # demonstratives ("do that") are deliberately absent: they often end a complete command.
    "and", "or", "but", "so", "because", "cause", "then", "if", "when", "while", "with", "without", "to",
    "for", "from", "of", "in", "on", "at", "by", "about", "the", "a", "an", "my", "your", "our",
    "his", "her", "its", "their", "is", "are", "was", "were", "be", "been", "being", "have", "has",
    "had", "does", "did", "can", "could", "will", "would", "should", "may", "might", "must",
    "let's", "lets", "wanna", "gonna", "um", "uh", "uhm", "erm", "hmm", "plus", "also",
})
_WH_QUESTION = frozenset({"what", "when", "where", "why", "how", "who", "which"})


def looks_complete(text: str) -> bool:
    """Whether a partial transcript reads like a finished thought (semantic end-of-turn hint)."""
    s = " ".join((text or "").strip().split()).lower()
    if not s:
        return False
    if re.search(r"[,;:\-–—]\s*$", s):
        return False
    words = re.findall(r"[a-z0-9']+", s)
    if not words:
        return False
    if words[-1] in _CONTINUATION:
        return False
    if len(words) == 1 and words[-1] in _WH_QUESTION:
        return False
    return True


def transcribe_pcm(audio: np.ndarray, prompt: str | None = None) -> dict:
    """Transcribe 16 kHz mono float32 audio already in memory (hands-free voice chat).

    Never touches the disk. Returns {"text": "", ...} when the turn was only noise. The prompt is
    the optional contextual initial_prompt (stt.context_prompt); the transcript is corrected
    against the local glossary before it goes to the model."""
    t0 = time.monotonic()
    text = _run(audio, prompt=prompt)
    audio_s = round(len(audio) / 16000, 2)
    norm = _normalize(text)
    if not norm or norm in _NOISE_ALWAYS or (norm in _NOISE_IF_SHORT and audio_s < 3):
        text = ""
    elif text:
        try:
            text = fix_transcript(text, glossary())
        except Exception:  # noqa: BLE001 - a fixer bug must never drop the user's words
            pass
    timing = {"audio_s": audio_s, "stt_ms": int((time.monotonic() - t0) * 1000)}
    return {"text": text, "timings": timing}
