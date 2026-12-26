"""The studio voice worker: Chatterbox-Turbo, run by server/studio.py under the studio venv's Python.

    <studio venv>/bin/python -I server/studio_worker.py --snapshot DIR --ref WAV [--device cuda]

Standalone on purpose (another venv, another Python): it imports nothing from the brain. It loads the model from the
local Hugging Face snapshot (offline: no hub call, no telemetry), prepares the reference clip once, says READY, then
answers one request per line on stdin:
    {"op": "synth", "text": "Oh, again? [chuckle] Bold move."}   -> <n:u32><status:i32> + n float32 samples
                                                                     (status != 0: n bytes of a short reason)
    {"op": "quit"}
The protocol has stdout to itself: anything a library prints goes to stderr. It never logs or prints the text.
"""
import argparse
import json
import os
import struct
import sys
from typing import NoReturn

for k, v in {"HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1", "HF_HUB_DISABLE_TELEMETRY": "1",
             "DO_NOT_TRACK": "1", "TQDM_DISABLE": "1"}.items():
    os.environ[k] = v

_proto = os.fdopen(os.dup(1), "wb", buffering=0)    # the protocol's own copy of stdout
os.dup2(2, 1)                                       # library prints (e.g. "S3 Token -> Mel") go to stderr
sys.stdout = sys.stderr


def _send(status: int, payload: bytes, n: int) -> None:
    _proto.write(struct.pack("<Ii", n, status) + payload)


def _fail(reason: str) -> NoReturn:
    _proto.write(f"FAIL {reason}\n".encode())
    sys.exit(1)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--snapshot", required=True)
    ap.add_argument("--ref", required=True)
    ap.add_argument("--device", default="cuda")
    a = ap.parse_args()
    try:
        import numpy as np
        import torch
        from chatterbox.tts_turbo import ChatterboxTurboTTS
    except Exception as e:                                  # noqa: BLE001 (the reason goes back to the brain)
        _fail(f"import: {type(e).__name__}")
    if a.device == "cuda" and not torch.cuda.is_available():
        _fail("no CUDA device")

    # chatterbox-tts 0.1.7 + torch 2.15: norm_loudness promotes the reference to float64 (numpy NEP 50) and the
    # float32 model then fails; cast back at that one point (same shim as desk/voice.py shim_chatterbox).
    orig = ChatterboxTurboTTS.norm_loudness
    ChatterboxTurboTTS.norm_loudness = lambda self, wav, sr, target_lufs=-27: np.asarray(
        orig(self, wav, sr, target_lufs), dtype=np.float32)
    try:
        tts = ChatterboxTurboTTS.from_local(a.snapshot, a.device)
        tts.prepare_conditionals(a.ref)                     # once: every sentence reuses her voice
        with torch.inference_mode():
            tts.generate("Hi.")                             # first-call costs, before READY
    except Exception as e:                                  # noqa: BLE001
        _fail(f"load: {type(e).__name__}")
    _proto.write(f"READY {tts.sr}\n".encode())

    for line in sys.stdin:
        try:
            req = json.loads(line)
        except ValueError:
            continue
        if req.get("op") == "quit":
            break
        if req.get("op") != "synth":
            continue
        try:
            with torch.inference_mode():
                wav = tts.generate(str(req.get("text", ""))[:1000])
            x = np.ascontiguousarray(wav.squeeze(0).numpy(), dtype="<f4")
            _send(0, x.tobytes(), x.size)
        except Exception as e:                              # noqa: BLE001
            msg = f"synth: {type(e).__name__}".encode()
            _send(1, msg, len(msg))


if __name__ == "__main__":
    main()
