"""The Settings page's gateway side: typed ``settings_*`` commands over things that live elsewhere.

  settings_get                       everything the page shows; never a key or a password
  settings_set {theme?, start_tab?, fullscreen?, autolock_min?}    the cockpit's own file (shared/settings.py)
  settings_think {level}             Cerys's thinking level, saved in her desk's own config
  settings_password {old, new, data_password?}    the login, and the encrypted data's key with it
  settings_egress_clear {confirm}    delete the network log
  settings_health                    `cerys-desktop doctor`, as rows
  settings_keys                      which programs have a key to her model
  settings_key_add {name, replace?}  make one; the answer says which file it is in, never what it is
  settings_key_revoke {name, confirm}

Her voice, the reminders and unlocking keep their own commands; the page calls those.
"""

from __future__ import annotations

import importlib.util
import math
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from shared import egress, planner_remind, settings, state_crypto
from shared.auth.entry_gate import MIN_PASSWORD, AuthError
from shared.auth.password import DataPasswordNeeded, change_password
from shared.planner import planner_root
from shared.version import VERSION

ROOT = Path(__file__).resolve().parents[2]
THINK_LEVELS = ("off", "low", "medium", "high")
_DOCTOR = re.compile(r"^\s+(ok|miss)\s+(.+?)(?:\s+·\s+(.*))?$")


def cerys_home() -> Path:
    """Cerys's repository (the folder above her desk), as the gateway finds her."""
    desk = os.environ.get("CERYS_APP_DESK_DIR")
    return Path(desk).expanduser().parent if desk else ROOT / "assistant"


def _tilde(path: Path) -> str:
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return str(path)


class SettingsController:
    def __init__(self, host: Any, *, demo: bool = False):
        self.host = host
        self.demo = demo

    # -- the page ----------------------------------------------------------
    def get(self) -> dict:
        return {
            "prefs": settings.load(),
            "choices": {"themes": list(settings.THEMES), "autolock": list(settings.AUTOLOCK_MINUTES),
                        "think": list(THINK_LEVELS)},
            "cerys": {**self._think(), "brain": self.host.brain.prefs()},
            "reminders": planner_remind.status(),
            "security": {**self.host.state_status(), "min_password": MIN_PASSWORD},
            "about": {"version": VERSION, "places": self._places()},
        }

    def set(self, data: dict) -> dict:
        changes = {name: data[name] for name in settings.FIELDS if name in data}
        if not changes:
            raise ValueError("nothing to change")
        return {"prefs": settings.save(changes)}

    @staticmethod
    def _places() -> list[dict]:
        state = state_crypto.state_root()
        return [{"what": what, "path": _tilde(path)} for what, path in (
            ("Everything Cerys Desktop keeps", state),
            ("Calendar and notes", planner_root()),
            ("Network log", egress.ledger_dir()),
            ("These settings", settings.path()),
            ("Cerys's chats and memory", Path.home() / ".local" / "share" / "cerys"),
            ("Cerys's settings and keys", Path.home() / ".config" / "cerys"),
        )]

    # -- Cerys -------------------------------------------------------------
    def _think(self) -> dict:
        level = str((self.host.session.snapshot() or {}).get("think") or "")
        return {"think": level, "think_available": callable(getattr(self.host.session, "set_think", None))}

    def think(self, level: Any) -> dict:
        if level not in THINK_LEVELS:
            raise ValueError("the thinking level is one of: " + ", ".join(THINK_LEVELS))
        change = getattr(self.host.session, "set_think", None)
        if not callable(change):
            raise ValueError("this Cerys can't change her thinking level from here; use /think in the Repl")
        change(level)
        return self._think()

    # -- password ----------------------------------------------------------
    def password(self, data: dict) -> dict:
        """Never repeats what was typed, in an answer or an error."""
        old, new, own = data.get("old"), data.get("new"), data.get("data_password")
        if not isinstance(old, str) or not old or not isinstance(new, str) or not new:
            raise ValueError("enter the current password and the new one")
        if own is not None and not isinstance(own, str):
            raise ValueError("the data password is text")
        if self.host.gate is None:
            raise ValueError("there is no login here")
        try:
            change_password(self.host.gate, old, new, data_password=own or None)
        except DataPasswordNeeded as exc:
            return {"changed": False, "need_data_password": True, "message": str(exc)}
        except AuthError as exc:
            wait = math.ceil(exc.retry_after)
            text = "the current password is wrong" if str(exc) == "login failed" else str(exc)
            raise ValueError(f"{text}; try again in {wait} s" if wait else text) from None
        return {"changed": True, **self.host.state_status()}

    # -- network log, health -----------------------------------------------
    def egress_clear(self, confirm: Any) -> dict:
        if confirm is not True:
            raise ValueError("deleting the network log needs a confirmation")
        try:
            return {"removed": egress.clear()}
        except OSError as exc:
            raise ValueError(f"the network log can't be deleted: {exc.strerror}") from None

    @staticmethod
    def health() -> dict:
        try:
            done = subprocess.run([sys.executable, str(ROOT / "bin" / "cerys-desktop"), "doctor"], capture_output=True,
                                  text=True, timeout=30, stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            raise ValueError("cerys-desktop doctor didn't answer") from None
        rows = [{"ok": m[1] == "ok", "name": m[2], "detail": m[3] or ""}
                for m in map(_DOCTOR.match, done.stdout.splitlines()) if m]
        if not rows:
            raise ValueError("cerys-desktop doctor gave no report; run it in a terminal")
        return {"rows": rows}

    # -- program keys (her model door) --------------------------------------
    def _model_keys(self):
        script = cerys_home() / "scripts" / "model_keys.py"
        if not script.is_file() or (self.demo and not os.environ.get("CERYS_DOOR_KEYS")):
            return None
        spec = importlib.util.spec_from_file_location("cerys_model_keys", script)
        module = importlib.util.module_from_spec(spec)
        try:
            spec.loader.exec_module(module)
        except Exception:                      # noqa: BLE001 - another repository's file
            return None
        return module

    def keys(self) -> dict:
        module = self._model_keys()
        if module is None:
            return {"available": False, "keys": []}
        return {"available": True, "folder": _tilde(module.keys_dir()),
                "keys": [{"name": name, "made": made} for name, made in module.listing()]}

    def _named(self, name: Any):
        module = self._model_keys()
        if module is None:
            raise ValueError("Cerys's program keys aren't available here")
        if not isinstance(name, str) or not module.NAME.fullmatch(name):
            raise ValueError("a program's name is lowercase letters, digits and dashes (up to 24), starting with a letter")
        return module

    def key_add(self, name: Any, replace: Any = False) -> dict:
        module = self._named(name)
        if replace is not True and any(row == name for row, _made in module.listing()):
            raise ValueError(f"{name} already has a key")
        try:
            path = module.add(name, replace is True)
        except (OSError, SystemExit):
            raise ValueError("the key could not be made") from None
        return {**self.keys(), "file": _tilde(path)}

    def key_revoke(self, name: Any, confirm: Any) -> dict:
        module = self._named(name)
        if confirm is not True:
            raise ValueError("removing a key needs a confirmation")
        try:
            module.revoke(name)
        except OSError:
            raise ValueError("the key could not be removed") from None
        return self.keys()


def dispatch_settings(control: SettingsController, kind: str, data: dict) -> dict:
    if kind == "settings_get":
        return control.get()
    if kind == "settings_set":
        return control.set(data)
    if kind == "settings_think":
        return control.think(data.get("level"))
    if kind == "settings_password":
        return control.password(data)
    if kind == "settings_egress_clear":
        return control.egress_clear(data.get("confirm"))
    if kind == "settings_health":
        return control.health()
    if kind == "settings_keys":
        return control.keys()
    if kind == "settings_key_add":
        return control.key_add(data.get("name"), data.get("replace"))
    if kind == "settings_key_revoke":
        return control.key_revoke(data.get("name"), data.get("confirm"))
    raise KeyError(kind)
