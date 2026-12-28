"""Cerys's doorbell — the 24/7 wake listener.

Pipeline position: runs OUTSIDE the REPL (systemd user service). mic →
Silero VAD → Parakeet → wake gate ("Cerys"); on a hit it launches the full
REPL in a terminal window with the spoken command as her first turn
(CERYS_WAKE_COMMAND env), then stands down while the REPL owns the mic and
resumes listening when it exits.

Design points:
- Local-only and quiet by default: VAD + Parakeet on CPU, nothing written to
  disk, journal logs carry metadata only (transcript detail needs
  CERYS_VOICE_DEBUG, like the rest of the ears).
- The mic is never held twice: the daemon listens only while no interactive
  cerys.py is running. The REPL itself (activation "wake" in voice.json)
  hears "Cerys …" while it lives; when it exits, the doorbell takes back over.
- Terminal: kitty (Hyprland default here) → alacritty → loud failure log.
  Unit: ~/.config/systemd/user/cerys-wake.service, Restart=always.

Usage: venv/bin/python wake_daemon.py   (or systemctl --user start cerys-wake)
"""

import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import listen
import voice

HERE = Path(__file__).resolve().parent
CYCLE_S = 60
POLL_S = 1.0       # how fast the doorbell hands the mic to a starting REPL


def terminal_launch_cmd() -> list[str] | None:
    """Best available terminal prefix for launching a REPL window."""
    if shutil.which("kitty"):
        return ["kitty"]
    if shutil.which("alacritty"):
        return ["alacritty", "-e"]
    return None


def voice_mode_on() -> bool:
    """Cerys Desktop's Brain module is in voice mode (brain_link.MicClaim): it needs
    the same exclusive ALSA device, so the doorbell stands down."""
    try:
        import brain_link
        return brain_link.mic_claimed()
    except Exception:
        return False


def mic_wanted() -> bool:
    return repl_running() or voice_session_running() or voice_mode_on()


def repl_running() -> bool:
    """Is an interactive cerys.py alive? Headless --task runs don't count:
    they never hold the mic."""
    try:
        out = subprocess.run(["pgrep", "-af", r"cerys\.py"],
                              capture_output=True, text=True)
    except FileNotFoundError:
        return False
    # Python running cerys.py: not an editor that has the file open, or a search for it.
    for line in out.stdout.splitlines():
        words = line.split()[1:]                  # without the process number
        if words and "python" in os.path.basename(words[0]) and "--task" not in words \
                and any(os.path.basename(w) == "cerys.py" for w in words[1:4]):
            return True
    return False


def voice_session_running() -> bool:
    """Is the headless wake voice session (cerys_voice.py) alive?"""
    try:
        out = subprocess.run(["pgrep", "-af", r"cerys_voice\.py"],
                              capture_output=True, text=True)
    except FileNotFoundError:
        return False
    return any(line.strip() for line in out.stdout.splitlines())


def launch_mode() -> str:
    """'voice' (default): talk to the brain directly, no window; 'repl': open a terminal REPL."""
    value = (os.environ.get("CERYS_WAKE_LAUNCH") or "voice").strip().lower()
    return "repl" if value == "repl" else "voice"


def launch_voice(text: str) -> bool:
    """Start the headless desktop voice session; `text` (already wake-gated) is its first turn."""
    script = HERE / "cerys_voice.py"
    if not script.exists():
        return False
    env = dict(os.environ)
    env["CERYS_WAKE_COMMAND"] = text
    try:
        subprocess.Popen([sys.executable, str(script)], cwd=str(HERE), env=env,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL, start_new_session=True)
    except OSError:
        return False
    return True


def launch_repl(text: str) -> bool:
    """Open a terminal window running the full REPL; `text` (already
    wake-gated) becomes her first turn via CERYS_WAKE_COMMAND."""
    prefix = terminal_launch_cmd()
    if prefix is None:
        print("[wake] no terminal found (need kitty or alacritty) — "
              "cannot open the REPL", flush=True)
        return False
    env = dict(os.environ)
    env["CERYS_WAKE_COMMAND"] = text   # empty → REPL greets + arms one follow-up
    subprocess.Popen(prefix + [sys.executable, str(HERE / "cerys.py")],
                     cwd=str(HERE), env=env, start_new_session=True)
    return True


def launch_wake(text: str) -> bool:
    if voice_mode_on() or voice_session_running():
        # Cerys Desktop's voice mode (or a session) started while we listened: it heard them too, and answers.
        return False
    if launch_mode() == "repl":
        return launch_repl(text)
    if launch_voice(text):
        return True
    # Fall back to the terminal REPL if the voice session can't be started.
    return launch_repl(text)


def wait_or_yield(fired: threading.Event, cycle_s: float, poll_s: float = POLL_S,
                  repl_check=None) -> bool:
    """Wait for the wake word, but give the mic up within ~poll_s when a REPL
    starts: its ears need the (exclusive) ALSA device, and holding it for a
    whole cycle left F9 and the REPL's wake mode deaf. True = wake word heard."""
    repl_check = repl_check or mic_wanted
    deadline = time.monotonic() + cycle_s
    while time.monotonic() < deadline:
        if fired.wait(timeout=poll_s):
            return True
        if repl_check():
            return False
    return False


def main() -> int:
    cfg = voice.load_config()
    device = cfg.get("input_device")
    wake_words = cfg.get("wake_words") or ["cerys"]
    fired = threading.Event()
    spoken: dict[str, str] = {}
    empty_streak = {"n": 0}

    def on_command(text: str) -> None:
        spoken["text"] = text
        fired.set()

    def on_reject(text: str) -> None:
        """Garbage-mode tell: the flaky mic closes utterances that transcribe
        to nothing at all. Warn once per streak — metadata only, no content."""
        if not text.strip():
            empty_streak["n"] += 1
            if empty_streak["n"] >= 5:
                print("[wake] five empty transcripts in a row — the mic is "
                      "probably delivering garbage again (replug it)", flush=True)
                empty_streak["n"] = 0
        else:
            empty_streak["n"] = 0

    mic_state = {"err": None}

    def on_mic(err: str | None) -> None:
        """Log mic outages on change only — every cycle rebuilds the ears."""
        if err == mic_state["err"]:
            return
        mic_state["err"] = err
        print(f"[wake] mic unavailable: {err}" if err else "[wake] mic back — listening",
              flush=True)

    # One Parakeet for the daemon's lifetime: a fresh Ears per cycle used to
    # load a fresh 600 MB model each time it heard anything (11 GB RSS seen).
    transcriber = listen.Transcriber()

    print(f"[wake] doorbell up — listening for {'/'.join(wake_words)} on "
          f"{device or 'the system default mic'}", flush=True)
    while True:
        if mic_wanted():
            time.sleep(1 if voice_mode_on() else 5)   # the REPL's ears or Cerys Desktop's voice mode own the mic
            continue
        fired.clear()
        ears = listen.Ears(transcriber=transcriber, glossary=[], mode="wake",
                           wake_words=wake_words, on_command=on_command,
                           is_busy=lambda: False, on_reject=on_reject, on_mic=on_mic,
                           source_factory=lambda: listen.ArecordSource(device=device))
        if not ears.start():
            print(f"[wake] mic unavailable: {ears._error or 'no device'} — "
                  "retrying in 10 s", flush=True)
            time.sleep(10)
            continue
        hit = wait_or_yield(fired, CYCLE_S)
        try:
            ears.stop(timeout=10)
        except RuntimeError as e:
            print(f"[wake] {e} — rebuilding the ears", flush=True)
            time.sleep(10)
            continue
        if not hit:
            continue               # straight back to listening: no deaf gap
        if launch_wake(spoken.get("text", "")):
            print("[wake] voice session launched — standing down while it runs", flush=True)
        time.sleep(5)              # boot grace: next loop sees the session and idles
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
