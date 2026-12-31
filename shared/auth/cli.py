"""Command-line helpers for the local entry gate.

Used by ``cerys-desktop auth`` and by tests. It never echoes or prints a password.
"""

from __future__ import annotations

import argparse
import getpass
import json
import sys
import time

from .. import state_crypto
from .entry_gate import AuthError, EntryGate, prompt_login
from .password import DataPasswordNeeded, change_password


def _fmt_time(ts: float | None) -> str:
    if not ts:
        return "-"
    return time.strftime("%Y-%m-%d %H:%M", time.localtime(ts))


def status(gate: EntryGate, *, as_json: bool = False) -> int:
    session = gate.check_session(touch=False)
    enrolled = gate.has_credential()
    if as_json:
        print(json.dumps({
            "enrolled": enrolled,
            "username": gate.username() if enrolled else None,
            "unlocked": session is not None,
            "expires_at": session.expires_at if session else None,
            "idle_expires_at": session.idle_expires_at if session else None,
        }, sort_keys=True))
        return 0
    print(f"local login: {'set for ' + gate.username() if enrolled else 'not set'}")
    if session is None:
        print("session: locked")
    else:
        print(f"session: unlocked until {_fmt_time(session.expires_at)} "
              f"(idle {_fmt_time(session.idle_expires_at)})")
    return 0


def set_password(gate: EntryGate, *, with_state: bool = True) -> int:
    if gate.has_credential():
        old = getpass.getpass("Current password: ")
        new = getpass.getpass("New password: ")
        again = getpass.getpass("Repeat new password: ")
        if new != again:
            print("Passwords do not match.", file=sys.stderr)
            return 1
        if with_state:
            try:
                change_password(gate, old, new)
            except DataPasswordNeeded as exc:
                print(exc, file=sys.stderr)
                change_password(gate, old, new, data_password=getpass.getpass("Password of your encrypted data: "))
        else:
            gate.change_password(old, new)
        gate.verify(new)
        print("Password changed.")
        return 0
    username = input("Name [owner]: ").strip() or "owner"
    new = getpass.getpass("Password: ")
    again = getpass.getpass("Repeat password: ")
    if new != again:
        print("Passwords do not match.", file=sys.stderr)
        return 1
    gate.enrol(username, new)
    gate.verify(new)
    print("Local login created and session unlocked.")
    return 0


def reset(gate: EntryGate, *, yes: bool = False, with_state: bool = False) -> int:
    if not yes:
        print("This deletes the local login and any unlock session. "
              "There is no password recovery.", file=sys.stderr)
        answer = input("Type reset to continue: ").strip()
        if answer != "reset":
            print("Cancelled.", file=sys.stderr)
            return 1
    gate.reset(confirm=True)
    if with_state:
        try:
            state_crypto.lock_state()          # never leave the data key unlocked after removing the login
        except Exception:
            pass
    print("Local login removed. Set a new one with: cerys-desktop auth set-password")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="cerys-desktop auth",
                                 description="Local entry gate")
    ap.add_argument("--state-root", help="override the auth state directory")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("status", help="show whether a login is set and unlocked")
    sub.add_parser("login", help="unlock this local session")
    sub.add_parser("set-password", help="create or change the local login")
    lock_p = sub.add_parser("lock", help="forget the current unlock")
    reset_p = sub.add_parser("reset", help="delete the login (no recovery)")
    reset_p.add_argument("--yes", action="store_true", help="skip confirmation")

    args = ap.parse_args(argv)
    gate = EntryGate(args.state_root, args.state_root)

    try:
        if args.cmd == "status":
            return status(gate)
        if args.cmd == "login":
            prompt_login(gate)
            print("Unlocked.")
            return 0
        if args.cmd == "set-password":
            # A gate in another folder (--state-root) is not the one that belongs to this account's state key.
            return set_password(gate, with_state=args.state_root is None)
        if args.cmd == "lock":
            closed = gate.lock()
            # The key to the encrypted data goes with it, like `cerys-desktop lock`. A gate in another folder has none.
            if args.state_root is None:
                try:
                    closed = state_crypto.lock_state() or closed
                except state_crypto.StateCryptoError:
                    pass
            print("Locked." if closed else "Already locked.")
            return 0
        if args.cmd == "reset":
            return reset(gate, yes=args.yes, with_state=args.state_root is None)
    except AuthError as exc:
        wait = f" (wait {exc.retry_after:.0f}s)" if exc.retry_after else ""
        print(f"{exc}{wait}", file=sys.stderr)
        return 1
    return 2


if __name__ == "__main__":                       # pragma: no cover
    raise SystemExit(main())
