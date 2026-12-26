"""Keep the entry gate fresh while the workspace is in use (ADR-0017/0019).

The launcher touches the gate once and then hands the terminal to tmux, so
without a guardian an attended workspace would outlive its 30-minute idle
session.  This loop is deliberately small: it reads tmux's client activity,
touches the gate only when a human actually typed, and detaches every client
when the session expires.  It never stores, prints or transmits the session
token; the gate file stays the only state (ADR-0017).
"""

from __future__ import annotations

import sys
import time

from shared.workspace.tmux import WorkspaceError


class Guardian:
    def __init__(self, workspace, gate, *, interval: float = 15.0,
                 on_lock=None):
        self.workspace = workspace
        self.gate = gate
        self.interval = interval
        self.on_lock = on_lock

    def _expired(self) -> None:
        """Detach every client and run the optional lock hook once."""
        try:
            self.workspace.detach_clients()
        except WorkspaceError:
            pass
        if self.on_lock is not None:
            try:
                self.on_lock()
            except Exception:  # noqa: BLE001 - the gate lock is the priority
                pass

    def step(self, last_activity: int | None) -> tuple[int | None, bool]:
        """One poll.  Returns (last activity, keep running)."""
        try:
            session = self.gate.check_session(touch=False)
        except Exception as exc:                     # malformed state, etc.
            print(f"workspace guardian: {exc}", file=sys.stderr)
            self._expired()
            return last_activity, False
        if session is None:
            self._expired()
            return last_activity, False

        try:
            activity = self.workspace.client_activity()
        except WorkspaceError:
            activity = None
        if activity is not None and activity != last_activity:
            # A new keystroke: refresh the idle clock.  An unchanged timestamp
            # means the human is away, so the gate is allowed to expire.
            if time.time() - activity <= max(self.interval * 3, 45):
                self.gate.check_session(touch=True)
            last_activity = activity
        return last_activity, True

    def run(self) -> int:
        session = self.gate.check_session(touch=False)
        if session is None:
            return 1
        last_activity = None
        while True:
            last_activity, running = self.step(last_activity)
            if not running:
                return 0
            time.sleep(self.interval)
