"""The studio voice: Chatterbox-Turbo in a worker process, so Cerys can laugh, sigh and change tone.

Off unless [tts] engine = "studio". server/tts.py asks speak() for each sentence and uses Kokoro (cues turned into
pauses and pace) whenever it returns None, i.e. when:
- the studio venv or the model is missing;
- the GPU hasn't [tts] studio_need_mib free (her engine must leave room);
- the worker is still loading after [tts] studio_wait_s;
- or it crashed or hung (then Kokoro for RETRY_AFTER_S before the next try).

Privacy:
- The worker (server/studio_worker.py) runs under the studio venv's Python. Where the kernel allows it, it runs with
  no network at all (a private network namespace via `unshare -rn`, like her engine), and Hugging Face offline either
  way. It gets a minimal environment.
- It exits after [tts] studio_idle_s without a sentence, which also hands the GPU memory back.
- Text goes over a pipe and is never logged; the log says only what happened.
"""
import json
import logging
import os
import select
import shutil
import struct
import subprocess
import threading
import time
from pathlib import Path

import numpy as np

from .config import settings

log = logging.getLogger("assistant.studio")
C = settings["tts"]
WORKER = Path(__file__).with_name("studio_worker.py")
RETRY_AFTER_S = 60          # after a failure: Kokoro for this long before the studio is tried again
READY_TIMEOUT_S = 180       # a cold start: torch import + ~4 GB of weights + a warm-up sentence
SYNTH_TIMEOUT_S = 30        # one sentence; on the GPU it takes well under a second


def enabled() -> bool:
    return str(C.get("engine", "kokoro")).strip().lower() == "studio"


def _expand(p) -> Path:
    return Path(os.path.expanduser(str(p)))


def snapshot_dir() -> Path | None:
    """The model's local Hugging Face snapshot ([tts] studio_model_dir overrides)."""
    if C.get("studio_model_dir"):
        return _expand(C["studio_model_dir"])
    hub = Path(os.environ.get("HF_HOME") or Path.home() / ".cache/huggingface") / "hub"
    snaps = sorted(hub.glob("models--ResembleAI--chatterbox-turbo/snapshots/*"))
    return snaps[-1] if snaps else None


def free_vram_mib(runner=subprocess.run) -> int | None:
    """Free MiB on the first GPU, or None when nvidia-smi can't say."""
    try:
        out = runner(["nvidia-smi", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                     capture_output=True, text=True, timeout=5)
        return int(out.stdout.strip().splitlines()[0])
    except Exception:
        return None


def _worker_env() -> dict:
    keep = ("HOME", "PATH", "LANG", "LC_ALL", "XDG_CACHE_HOME", "HF_HOME", "CUDA_VISIBLE_DEVICES")
    return {k: os.environ[k] for k in keep if k in os.environ}


def _no_network_prefix() -> list[str]:
    """`unshare -rn` when it works here (a network namespace with nothing in it), else [] (still offline)."""
    if not C.get("studio_no_network", True) or not shutil.which("unshare"):
        return []
    try:
        ok = subprocess.run(["unshare", "-rn", "true"], capture_output=True, timeout=5).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    if not ok:
        log.warning("studio: no private network namespace here; the worker runs offline only")
    return ["unshare", "-rn"] if ok else []


class Studio:
    def __init__(self, popen=subprocess.Popen, vram=free_vram_mib):
        self._popen, self._vram = popen, vram
        self.proc: subprocess.Popen | None = None
        self.sr = 0
        self.state = "off"                    # off / starting / ready / failed
        self.reason = ""
        self.failed_at = 0.0
        self.last_used = 0.0
        self._io = threading.Lock()           # one sentence at a time
        self._life = threading.Lock()         # start/stop
        self._ready = threading.Event()
        self._reaper: threading.Thread | None = None

    def status(self) -> dict:
        return {"enabled": enabled(), "state": self.state, "reason": self.reason}

    # ---------- lifecycle ----------
    def warm(self) -> None:
        """Start the worker in the background, if the studio is on and allowed to try now."""
        with self._life:
            if not enabled() or self.state in ("starting", "ready"):
                return
            if self.state == "failed" and time.monotonic() - self.failed_at < RETRY_AFTER_S:
                return
            self.state, self.reason = "starting", ""
            self._ready.clear()
        threading.Thread(target=self._start, name="studio-start", daemon=True).start()

    def _fail(self, reason: str) -> None:
        log.warning("studio voice unavailable, using Kokoro: %s", reason)
        self._kill()
        self.state, self.reason, self.failed_at = "failed", reason, time.monotonic()
        self._ready.set()                     # wake anyone waiting: the answer is "use Kokoro"

    def _start(self) -> None:
        py, ref, snap = _expand(C.get("studio_python", "")), _expand(C.get("studio_ref", "")), snapshot_dir()
        device = str(C.get("studio_device", "cuda"))
        if not py.is_file():
            return self._fail("no studio venv ([tts] studio_python)")
        if not ref.is_file():
            return self._fail("no reference clip ([tts] studio_ref)")
        if not snap or not (snap / "t3_turbo_v1.safetensors").exists():
            return self._fail("model not on disk")
        if device == "cuda":
            free, need = self._vram(), int(C.get("studio_need_mib", 4096))
            if free is not None and free < need:
                return self._fail(f"only {free} MiB free on the GPU, needs {need}")
        cmd = [*_no_network_prefix(), str(py), "-I", str(WORKER), "--snapshot", str(snap), "--ref", str(ref),
               "--device", device]
        t0 = time.monotonic()
        try:
            self.proc = self._popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    env=_worker_env(), cwd=str(Path.home()))
            line = self._read_line(READY_TIMEOUT_S)
        except (OSError, TimeoutError) as e:
            return self._fail(f"start: {type(e).__name__}")
        if not line.startswith(b"READY "):
            return self._fail(line.decode(errors="replace").strip()[:120] or "the worker exited")
        self.sr, self.state, self.last_used = int(line.split()[1]), "ready", time.monotonic()
        log.info("studio voice ready in %.1fs", time.monotonic() - t0)
        self._ready.set()
        if self._reaper is None or not self._reaper.is_alive():
            self._reaper = threading.Thread(target=self._reap, name="studio-idle", daemon=True)
            self._reaper.start()

    def _reap(self) -> None:
        idle = float(C.get("studio_idle_s", 1800))
        while self.state == "ready":
            time.sleep(min(30.0, idle))
            if self.state == "ready" and time.monotonic() - self.last_used > idle and self._io.acquire(blocking=False):
                try:
                    log.info("studio voice idle for %ds: stopping it (frees the GPU)", int(idle))
                    self.stop()
                finally:
                    self._io.release()

    def stop(self) -> None:
        with self._life:
            p = self.proc
            if p and p.poll() is None:
                try:
                    p.stdin.write(b'{"op": "quit"}\n')
                    p.stdin.flush()
                    p.wait(timeout=5)
                except Exception:
                    pass
            self._kill()
            self.state, self.reason = "off", ""
            self._ready.clear()

    def _kill(self) -> None:
        p, self.proc = self.proc, None
        if p and p.poll() is None:
            p.kill()
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                pass

    # ---------- talking to the worker ----------
    def _read(self, n: int, deadline: float) -> bytes:
        fd, buf = self.proc.stdout.fileno(), bytearray()
        while len(buf) < n:
            left = deadline - time.monotonic()
            if left <= 0 or not select.select([fd], [], [], left)[0]:
                raise TimeoutError("the studio worker took too long")
            chunk = os.read(fd, n - len(buf))
            if not chunk:
                raise EOFError("the studio worker exited")
            buf += chunk
        return bytes(buf)

    def _read_line(self, timeout: float) -> bytes:
        deadline, buf = time.monotonic() + timeout, bytearray()
        while not buf.endswith(b"\n"):
            try:
                buf += self._read(1, deadline)
            except EOFError:
                break
        return bytes(buf)

    def speak(self, text: str, wait_s: float | None = None) -> tuple[np.ndarray, int] | None:
        """(samples, sample rate) in her studio voice, or None: then the caller uses Kokoro."""
        if not enabled() or not text.strip():
            return None
        self.warm()
        if self.state != "ready":
            self._ready.wait(float(C.get("studio_wait_s", 8)) if wait_s is None else wait_s)
            if self.state != "ready":
                return None
        with self._io:
            if self.state != "ready" or not self.proc:
                return None
            self.last_used = time.monotonic()
            try:
                self.proc.stdin.write((json.dumps({"op": "synth", "text": text}) + "\n").encode())
                self.proc.stdin.flush()
                deadline = time.monotonic() + SYNTH_TIMEOUT_S
                n, status = struct.unpack("<Ii", self._read(8, deadline))
                body = self._read(n * 4 if status == 0 else n, deadline)
            except (OSError, ValueError, TimeoutError, EOFError, struct.error) as e:
                self._fail(f"{type(e).__name__} mid-sentence")
                return None
            self.last_used = time.monotonic()
            if status != 0:
                log.warning("studio voice: %s (this sentence in Kokoro)", body.decode(errors="replace")[:80])
                return None
            return np.frombuffer(body, dtype="<f4").copy(), self.sr


STUDIO = Studio()
