#!/usr/bin/env python3
"""Headless desktop voice session with the one brain (started by the wake listener).

Runs the same VoiceChat as Cerys Desktop's Brain tab and the phone pipeline: the mic streams to the brain's
/api/voice (VAD + STT), replies come from /api/chat, and her voice plays from /api/tts. No window, no
transcript printed or stored. Optional first turn in CERYS_WAKE_COMMAND / argv[1].

Say "stop", "stop listening", "go to sleep", "we're done" or "goodbye" to end the session; a quiet
spell also ends it (the brain's idle timeout). The MicClaim (kind "wake") tells the wake listener to leave the mic
alone while this runs. One voice session at a time: this doesn't start while Cerys Desktop's voice mode (or another session)
is listening, and Cerys Desktop's voice mode stops it when the owner turns that on.
"""
from __future__ import annotations

import os
import re
import signal
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import brain_link as bl  # noqa: E402

_STOP_RE = re.compile(r"^\s*(?:cerys[, ]+)?(?:stop(?: listening| talking)?|go to sleep|sleep now|"
                      r"we(?:'re| are) done|that(?:'s| is) all|goodbye|bye(?: cerys)?|shut up|"
                      r"never ?mind|cancel)\b[.!]*\s*$", re.IGNORECASE)


def is_stop(text: str) -> bool:
    return bool(_STOP_RE.match(text or ""))


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv if argv is None else argv
    if bl.claim_holder() is not None:
        return 0            # another voice session is already listening: it hears them too
    initial = (os.environ.get("CERYS_WAKE_COMMAND") or (argv[1] if len(argv) > 1 else "")).strip()
    barge = (os.environ.get("CERYS_WAKE_BARGE") or "1").strip().lower() not in ("0", "false", "off", "no")
    state = {"vc": None, "sent": not bool(initial), "stop": threading.Event()}
    lock = threading.Lock()

    def emit(ev: dict) -> None:
        if not isinstance(ev, dict) or ev.get("type") != "brain_voice":
            return
        event = ev.get("event")
        if event == "state":
            st = ev.get("state")
            if st in ("off", "lost"):
                state["stop"].set()
            elif st == "listening" and not state["sent"]:
                with lock:
                    if state["sent"]:
                        return
                    state["sent"] = True
                vc = state["vc"]
                if vc is not None and initial:
                    vc._heard(initial)
        elif event == "error":
            state["stop"].set()

    def on_heard(text: str):
        if is_stop(text):
            return {"say": "Okay. Talk soon.", "then": "stop"}
        return None

    vc = bl.VoiceChat(emit, barge=barge, on_heard=on_heard, claim=bl.MicClaim(kind="wake"))
    state["vc"] = vc

    def _stop(*_a):
        state["stop"].set()
        try:
            vc.stop()
        except Exception:  # noqa: BLE001
            pass

    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        try:
            signal.signal(sig, _stop)
        except (ValueError, OSError):
            pass

    vc.start()
    deadline = time.monotonic() + 2 * 3600
    try:
        while not state["stop"].is_set() and time.monotonic() < deadline:
            state["stop"].wait(0.5)
    finally:
        try:
            vc.stop()
        except Exception:  # noqa: BLE001
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
