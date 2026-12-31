"""Event reminders for the Planner: ``cerys-desktop planner remind`` and the switch that runs it each minute.

Off until the owner turns it on. Turning it on installs a systemd **user** timer; turning it off removes the timer and
its unit files. Nothing stays resident and nothing uses the network: each run reads the calendar, shows what came due
through ``notify-send`` and exits.

``.reminders.json`` in the Planner's folder (0600) holds three things: whether titles may be shown, when the last
reminder was due, and whether "paused while locked" was already said. It never holds an event. That one time is enough
to show each reminder once: whatever was due before it has had its turn.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from itertools import groupby
from pathlib import Path
from typing import Any, Callable, Iterator

from . import state_crypto
from .planner import PlannerLocked, PlannerStore, planner_root

try:
    import fcntl
except ImportError:  # pragma: no cover - platform
    fcntl = None

LATE = timedelta(hours=1)               # after a sleep, older ones stay quiet
UNIT = "cerys-desktop-planner-remind"
CERYS_APP = Path(__file__).resolve().parent.parent / "bin" / "cerys-desktop"
PAUSED = "Reminders are paused while Cerys Desktop is locked"
HIDDEN = "You have an event"


# -- settings ---------------------------------------------------------------
@contextmanager
def _settings() -> Iterator[dict]:
    """Read, change and save under a lock, so a run can't undo "hide titles"."""
    root = planner_root()
    path = root / ".reminders.json"
    try:
        state_crypto._ensure_dir(root)
        fd = os.open(root / ".reminders.lock", os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except (OSError, state_crypto.StateCryptoError) as exc:
        raise ValueError(f"the Planner folder is not usable: {exc}") from exc
    try:
        if fcntl is not None:
            fcntl.flock(fd, fcntl.LOCK_EX)
        data = _load(path)
        before = dict(data)
        yield data
        if data != before:
            state_crypto._write_private(path, (json.dumps(data, indent=2) + "\n").encode())
    except (OSError, state_crypto.StateCryptoError) as exc:
        raise ValueError(f"the reminder settings can't be saved: {exc}") from exc
    finally:
        os.close(fd)


def _load(path: Path) -> dict:
    """Damaged or missing settings show no titles: the careful side of a guess."""
    try:
        data = json.loads(state_crypto._read_private(path))
        return {"titles": data["titles"] is True, "last": str(data["last"]), "paused": data["paused"] is True}
    except (OSError, ValueError, KeyError, TypeError, state_crypto.StateCryptoError):
        return {"titles": not path.exists(), "last": "", "paused": False}


def _units() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    return (Path(base).expanduser() if base else Path.home() / ".config") / "systemd" / "user"


def status() -> dict:
    return {"on": (_units() / f"{UNIT}.timer").exists(),
            "titles": _load(planner_root() / ".reminders.json")["titles"],
            "available": bool(shutil.which("systemctl") and shutil.which("notify-send"))}


# -- on and off -------------------------------------------------------------
def _systemctl(*args: str) -> None:
    try:
        done = subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=20,
                              stdin=subprocess.DEVNULL)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ValueError(f"systemd didn't answer: {exc}") from exc
    if done.returncode:
        raise ValueError(f"systemd refused: {(done.stderr or done.stdout).strip()[:200]}")


def _quoted(text: object) -> str:
    clean = str(text).replace("\r", "").replace("\n", "")
    return '"' + clean.replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'


def turn_on() -> dict:
    if not status()["available"]:
        raise ValueError("reminders need systemd and notify-send on this computer")
    with _settings() as data:
        data.update(last=_iso(datetime.now(timezone.utc)), paused=False)     # nothing from before now
    # A different state folder has to reach the timer too.
    env = "".join(f"Environment={_quoted(f'{name}={os.environ[name]}')}\n"
                  for name in ("XDG_STATE_HOME", "CERYS_APP_PLANNER_DIR",
                               "CERYS_APP_STATE_KEY_FILE", "CERYS_APP_STATE_RUNTIME_KEY")
                  if os.environ.get(name))
    folder = _units()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{UNIT}.service").write_text(
        f"[Unit]\nDescription=Cerys Desktop Planner reminders\n\n[Service]\nType=oneshot\n{env}"
        f"ExecStart={_quoted(CERYS_APP)} planner remind\n"
        # Without this the journal gets two lines every minute.
        "LogLevelMax=notice\nNoNewPrivileges=yes\nUMask=0077\n", encoding="utf-8")
    (folder / f"{UNIT}.timer").write_text(
        "[Unit]\nDescription=Check Cerys Desktop's Planner for due reminders\n\n"
        "[Timer]\nOnCalendar=*-*-* *:*:00\nAccuracySec=1s\n\n[Install]\nWantedBy=timers.target\n", encoding="utf-8")
    try:
        _systemctl("daemon-reload")
        _systemctl("enable", "--now", f"{UNIT}.timer")
    except ValueError:
        turn_off()
        raise
    return status()


def turn_off() -> dict:
    """Remove the timer and its files. Safe to repeat; "hide titles" is kept."""
    timer = _units() / f"{UNIT}.timer"
    if timer.exists() and shutil.which("systemctl"):
        try:
            _systemctl("disable", "--now", timer.name)
        except ValueError:
            pass                                     # its files go either way
    for path in (timer, timer.with_suffix(".service")):
        path.unlink(missing_ok=True)
    if shutil.which("systemctl"):
        try:
            _systemctl("daemon-reload")
        except ValueError:
            pass
    return status()


def configure(*, on: Any = None, titles: Any = None) -> dict:
    if titles is not None:
        with _settings() as data:
            data["titles"] = titles is True
    if on is not None:
        return turn_on() if on is True else turn_off()
    return status()


# -- one run ----------------------------------------------------------------
def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _notify(title: str, body: str) -> bool:
    try:
        return subprocess.run(["notify-send", "-a", "Cerys Desktop", "-t", "60000", "--", title, body],
                              stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                              timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _when(event: dict, now: datetime) -> str:
    day = datetime.strptime(event["start"][:10], "%Y-%m-%d").date()
    today = now.astimezone().date()
    name = {0: "Today", 1: "Tomorrow", -1: "Yesterday"}.get((day - today).days, f"{day:%a %Y-%m-%d}")
    return f"{name}, all day" if event["all_day"] else f"{name} {event['start'][11:]}"


def run(now: datetime | None = None, *, store: PlannerStore | None = None,
        notify: Callable[[str, str], bool] = _notify) -> int:
    """Show what came due since the last one, at most LATE ago. How many were shown."""
    now = now or datetime.now(timezone.utc)
    with _settings() as data:
        after = now - LATE
        try:
            after = max(after, datetime.fromisoformat(data["last"]))
        except (ValueError, TypeError):
            pass
        try:
            found = (store or PlannerStore()).due(after, now)
        except PlannerLocked:
            if not data["paused"]:
                data["paused"] = notify(PAUSED, "Log in to Cerys Desktop to get them again.")
            return 0
        data["paused"] = False
        shown = 0
        for due, events in groupby(found, key=lambda event: event["due"]):
            for event in events:
                title, body = (event["title"], _when(event, now)) if data["titles"] else (HIDDEN, "")
                if not notify(title, body):
                    return shown                     # this minute's are tried again, for as long as LATE allows
                shown += 1
            data["last"] = _iso(due)
        return shown


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cerys-desktop planner")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("remind", help="show reminders that are due now (the timer runs this)")
    p = sub.add_parser("reminders", help="turn event reminders on or off")
    p.add_argument("switch", nargs="?", choices=("on", "off", "status"), default="status")
    p.add_argument("--titles", choices=("show", "hide"), help="whether a reminder names the event")
    args = parser.parse_args(argv)
    try:
        if args.command == "remind":
            run()
            return 0
        view = configure(on={"on": True, "off": False}.get(args.switch),
                         titles=None if args.titles is None else args.titles == "show")
    except ValueError as exc:
        print(f"planner: {exc}", file=sys.stderr)
        return 2
    print(f"reminders: {'on' if view['on'] else 'off'} · event titles {'shown' if view['titles'] else 'hidden'}")
    return 0
