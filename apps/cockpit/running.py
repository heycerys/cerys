"""What this cockpit's add-ons are running, for the phone's Overview.

They live in this process or its child, so nothing outside can see them. (A Think Tank run is visible by its own lock.) While
the cockpit is open, ``running.json`` in Cerys Desktop's runtime folder (0600, in memory, gone after a reboot) says for each one its
state and when it started. It never holds a target, a name or a finding. A reader treats a file that stopped changing as
"unknown"; the file is removed when the cockpit closes.
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

from shared import state_crypto

EVERY_S = 20.0


def path() -> Path:
    return state_crypto.runtime_root() / "running.json"


class RunningFile:
    def __init__(self, host: Any):
        self.host = host
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._since: dict[str, str] = {}

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, name="cockpit-running", daemon=True)
        self._thread.start()

    def _loop(self) -> None:
        while True:
            self.write()
            if self._stop.wait(EVERY_S):
                return

    def write(self) -> None:
        rows = []
        for kind, addon in self.host.addons.items():
            try:
                row = addon.running()
                row = row and {"kind": kind, **row}
            except Exception:                      # noqa: BLE001 - one of them must not hide the other
                row = {"kind": kind, "state": "unknown"}
            if not row:
                self._since.pop(kind, None)
                continue
            now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            row["started_at"] = row.get("started_at") or self._since.setdefault(kind, now)
            rows.append(row)
        try:
            state_crypto._write_private(path(), json.dumps({"at": time.time(), "running": rows}).encode())
        except (OSError, state_crypto.StateCryptoError):
            pass

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            try:
                path().unlink(missing_ok=True)
            except OSError:
                pass
