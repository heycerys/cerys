"""Streaming voice activity detection and end-of-turn detection for hands-free voice chat.

Uses the Silero VAD v6 ONNX model that ships with faster-whisper. It is fed one 32 ms window at a
time with its LSTM state carried over, which gives the same probabilities as faster-whisper's own
batched run over the whole recording (scripts/test_voice.py checks this).
"""
import os
import threading
from collections import deque

import numpy as np

SR = 16000
WIN = 512                   # samples per window: 32 ms at 16 kHz
CTX = 64                    # the v6 model expects the previous window's last 64 samples in front
WIN_MS = WIN * 1000 // SR   # 32

_session = None
_lock = threading.Lock()


def _get_session():
    global _session
    with _lock:
        if _session is None:
            import onnxruntime as ort
            from faster_whisper.utils import get_assets_path
            opts = ort.SessionOptions()
            opts.inter_op_num_threads = 1
            opts.intra_op_num_threads = 1
            opts.log_severity_level = 4
            _session = ort.InferenceSession(os.path.join(get_assets_path(), "silero_vad_v6.onnx"),
                                            sess_options=opts, providers=["CPUExecutionProvider"])
        return _session


def preload() -> None:
    threading.Thread(target=_get_session, daemon=True).start()


class StreamingVAD:
    """Speech probability for consecutive 512-sample windows of one continuous stream."""

    def __init__(self):
        self.sess = _get_session()
        self.reset()

    def reset(self) -> None:
        self.h = np.zeros((1, 1, 128), np.float32)
        self.c = np.zeros((1, 1, 128), np.float32)
        self.ctx = np.zeros(CTX, np.float32)

    def prob(self, window: np.ndarray) -> float:
        x = np.concatenate([self.ctx, window]).astype(np.float32)[None, :]
        out, self.h, self.c = self.sess.run(None, {"input": x, "h": self.h, "c": self.c})
        self.ctx = window[-CTX:].astype(np.float32)
        return float(np.asarray(out).reshape(-1)[0])


class Endpointer:
    """Cuts a continuous 16 kHz stream into spoken turns.

    Waiting -> talking after `start_ms` of windows at or above `threshold`.
    Talking -> turn over after `end_silence_ms` of windows below `threshold - 0.15`, or at
    `max_utterance_s`. Audio from just before the start (`preroll_ms`) is kept so the first
    syllable isn't clipped. Turns with less than `min_speech_ms` of speech are dropped as noise.

    feed() returns events: ("start", None), ("end", float32 audio) or ("noise", None).
    After an "end" it stops reading the rest of that chunk: the caller stops listening while
    the turn is transcribed and answered, then calls reset() before listening again.
    """

    def __init__(self, end_silence_ms: int = 1000, threshold: float = 0.5, start_ms: int = 96,
                 min_speech_ms: int = 250, preroll_ms: int = 320, tail_ms: int = 192,
                 max_utterance_s: float = 90, auto_end: bool = True):
        self.vad = StreamingVAD()
        self.threshold = threshold
        self.neg_threshold = max(0.05, threshold - 0.15)
        self.start_windows = max(1, start_ms // WIN_MS)
        self.min_speech_ms = min_speech_ms
        self.tail_windows = max(0, tail_ms // WIN_MS)
        self.max_windows = int(max_utterance_s * 1000 // WIN_MS)
        self.auto_end = bool(auto_end)       # False: the caller decides the end (semantic/speculative)
        self.pre: deque = deque(maxlen=max(1, preroll_ms // WIN_MS))
        self.set_end_silence(end_silence_ms)
        self.reset()

    def set_end_silence(self, ms: int) -> None:
        self.end_silence_ms = int(ms)
        self.end_windows = max(1, int(ms) // WIN_MS)

    @property
    def silence_ms(self) -> int:
        return self.silence * WIN_MS

    def reset(self) -> None:
        self.vad.reset()
        self.pending = np.zeros(0, np.float32)
        self.pre.clear()
        self.buf: list[np.ndarray] = []
        self.talking = False
        self.run = 0
        self.silence = 0
        self.speech_windows = 0

    def feed(self, samples: np.ndarray) -> list[tuple[str, np.ndarray | None]]:
        self.pending = np.concatenate([self.pending, samples.astype(np.float32)])
        events: list[tuple[str, np.ndarray | None]] = []
        n = len(self.pending) // WIN
        for i in range(n):
            w = self.pending[i * WIN:(i + 1) * WIN]
            p = self.vad.prob(w)
            if not self.talking:
                self.pre.append(w)
                self.run = self.run + 1 if p >= self.threshold else 0
                if self.run >= self.start_windows:
                    self.talking = True
                    self.buf = list(self.pre)
                    self.pre.clear()
                    self.speech_windows = self.run
                    self.silence = 0
                    events.append(("start", None))
                continue
            self.buf.append(w)
            if p >= self.threshold:
                self.speech_windows += 1
                self.silence = 0
            elif p < self.neg_threshold:
                self.silence += 1
            # in between the two thresholds: neither speech nor silence (hysteresis)
            if len(self.buf) >= self.max_windows or (
                    self.auto_end and self.silence >= self.end_windows):
                ev = self._finish()
                events.append(ev)
                if ev[0] == "end":
                    self.pending = np.zeros(0, np.float32)
                    return events
        self.pending = self.pending[n * WIN:]
        return events

    def snapshot(self) -> np.ndarray | None:
        """Current utterance audio (trimmed the same way as a finished turn), without consuming it."""
        if not self.talking or not self.buf:
            return None
        trailing = max(0, self.silence - self.tail_windows)
        cutoff = max(0, len(self.buf) - trailing) if trailing else len(self.buf)
        keep = self.buf[:cutoff]
        return np.concatenate(keep) if keep else None

    def flush(self) -> tuple[str, np.ndarray | None] | None:
        """End the current turn now (the user tapped "send"). None if nobody is talking."""
        if not self.talking:
            return None
        return self._finish()

    def _finish(self) -> tuple[str, np.ndarray | None]:
        trailing = max(0, self.silence - self.tail_windows)
        keep = self.buf[: len(self.buf) - trailing] if trailing else self.buf
        enough = self.speech_windows * WIN_MS >= self.min_speech_ms
        audio = np.concatenate(keep) if (enough and keep) else None
        self.talking = False
        self.buf = []
        self.run = 0
        self.silence = 0
        self.speech_windows = 0
        return ("end", audio) if audio is not None else ("noise", None)
