"""``cerys-desktop state`` — key lifecycle.

Password prompts only; the password is never accepted as an argv flag, written
to disk or put in the environment. ``init`` creates the wrapped key once;
``unlock`` writes the session runtime key; ``lock`` removes it. ``encrypt`` and
``decrypt`` are explicit file operations that never delete the input.
"""

from __future__ import annotations

import argparse
import getpass
import json
import os
import signal
import subprocess
import sys
from pathlib import Path

from . import addons, state_crypto


def _prompt(password: str = "State password: ") -> str:
    try:
        return getpass.getpass(password)
    except (EOFError, KeyboardInterrupt):
        raise state_crypto.StateCryptoError("state password prompt cancelled")


def _require_unlocked(root: Path | None) -> bytes:
    key = state_crypto.load_runtime_key(root)
    if key is None:
        raise state_crypto.StateCryptoError("state is locked; run `cerys-desktop state unlock`")
    return key


def _cmd_init(args: argparse.Namespace) -> int:
    root = Path(args.root).expanduser() if args.root else None
    print("Use your Cerys Desktop login password and logging in to the cockpit unlocks both.")
    password = _prompt("New state password: ")
    confirm = _prompt("Confirm state password: ")
    if password != confirm:
        raise state_crypto.StateCryptoError("state passwords do not match")
    path = state_crypto.init_state_key(password, root=root)
    if root is None:
        try:
            key = state_crypto.unwrap_key(password, state_crypto._read_private(path))
            from . import state_migrate
            migrated = state_migrate.migrate_local(key=key)
            if any(migrated.values()):
                print(f"existing data encrypted: {json.dumps(migrated, sort_keys=True)}")
        except Exception as exc:
            print(f"warning: existing data could not all be encrypted yet ({exc}); it will be retried at unlock", file=sys.stderr)
    print(f"state key created: {path}")
    print("Back it up. There is no recovery without this file and its password.")
    print("The runtime key is not created until `cerys-desktop state unlock`.")
    return 0


def _cmd_unlock(args: argparse.Namespace) -> int:
    root = Path(args.root).expanduser() if args.root else None
    password = _prompt()
    key = state_crypto.unlock_state_key(password, root=root)
    if root is None:
        try:
            from . import state_migrate
            migrated = state_migrate.migrate_local(key=key)
            if any(migrated.values()):
                print(f"existing data encrypted: {json.dumps(migrated, sort_keys=True)}")
        except Exception as exc:
            print(f"warning: existing data could not all be encrypted yet ({exc})", file=sys.stderr)
    print(f"state unlocked: {state_crypto.runtime_key_path(root)}")
    print("The raw key lives only for this session; `cerys-desktop lock` removes it.")
    return 0


def _cmd_lock(args: argparse.Namespace) -> int:
    root = Path(args.root).expanduser() if args.root else None
    removed = state_crypto.lock_state(root)
    print("state locked." if removed else "state was already locked.")
    return 0


def _cmd_status(args: argparse.Namespace) -> int:
    root = Path(args.root).expanduser() if args.root else None
    data = state_crypto.status(root)
    if args.json:
        print(json.dumps(data, indent=2, sort_keys=True))
        return 0
    print(f"keyfile:  {data['keyfile']} "
          f"({'present' if data['keyfile_present'] else 'missing'})")
    print(f"runtime:  {data['runtime_key']} "
          f"({'unlocked' if data['unlocked'] else 'locked'})")
    if not data["keyfile_present"]:
        print("next:     cerys-desktop state init")
    elif not data["unlocked"]:
        print("next:     cerys-desktop state unlock")
    return 0


def _cmd_encrypt(args: argparse.Namespace) -> int:
    root = Path(args.root).expanduser() if args.root else None
    key = _require_unlocked(root)
    target = state_crypto.encrypt_file(args.path, key, output=args.out)
    print(f"encrypted: {target}")
    print("The input was not deleted.")
    return 0


def _cmd_decrypt(args: argparse.Namespace) -> int:
    root = Path(args.root).expanduser() if args.root else None
    key = _require_unlocked(root)
    target = state_crypto.decrypt_file(args.path, key, output=args.out)
    print(f"decrypted: {target}")
    print("The input was not deleted.")
    return 0


def _cmd_migrate_mailbox(args: argparse.Namespace) -> int:
    from .peers import PeerMailbox

    root = Path(args.root).expanduser() if args.root else None
    mailbox_root = (None if os.environ.get("CERYS_APP_PEER_DIR")
                    else (root / "peers") if root is not None else None)
    if args.rollback:
        key = _require_unlocked(root)
        result = PeerMailbox(root=mailbox_root, key=key).rollback()
        print(json.dumps(result, indent=2, sort_keys=True))
        return 0 if not result["skipped"] else 2
    key = _require_unlocked(root)
    box = PeerMailbox(root=mailbox_root, key=key)
    result = box.migrate(apply=args.apply)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if not result["errors"] else 2


def _cmd_migrate_planner(args: argparse.Namespace) -> int:
    from .planner import PlannerStore

    root = Path(args.root).expanduser() if args.root else None
    planner_dir = (None if os.environ.get("CERYS_APP_PLANNER_DIR")
                   else (root / "planner") if root is not None else None)
    key_fn = (lambda: _require_unlocked(root)) if root is not None else None
    try:
        result = PlannerStore(root=planner_dir, key=key_fn).migrate(apply=args.apply, rollback=args.rollback)
    except ValueError as exc:
        raise state_crypto.StateCryptoError(str(exc)) from exc
    print(json.dumps(result, indent=2, sort_keys=True))
    if not args.apply:
        print("dry run; add --apply to write", file=sys.stderr)
    return 0 if not result["skipped"] else 2


def _cmd_migrate_kernel(args: argparse.Namespace) -> int:
    root = Path(args.root).expanduser() if args.root else None
    if args.apply and args.rollback:
        raise state_crypto.StateCryptoError(
            "--apply and --rollback are separate actions")
    _require_unlocked(root)
    repo = Path(__file__).resolve().parent.parent
    scripts = repo / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import cerys_app_client as client  # noqa: PLC0415 - operator client

    both = not (args.bus or args.audit or args.approvals or args.graph)
    stores = []
    if args.bus or both:
        stores.append("bus")
    if args.audit or both:
        stores.append("audit")
    if args.approvals or both:
        stores.append("approvals")
    if args.graph or both:
        stores.append("graph")
    socket_path = client.default_socket()
    try:
        result = client.call(socket_path, "state.migrateKernel", {
            "stores": stores,
            "apply": bool(args.apply),
            "rollback": bool(args.rollback),
        })
    except Exception as exc:
        raise state_crypto.StateCryptoError(
            f"kernel migration needs a running cerysd: {exc}") from exc
    print(json.dumps(result, indent=2, sort_keys=True))
    errors = 0
    for section in result.values():
        if isinstance(section, dict):
            errors += len(section.get("errors") or [])
    return 2 if errors else 0


def _cmd_store(args: argparse.Namespace) -> int:
    from . import sealed_store  # noqa: PLC0415 - optional app-store helper

    root = Path(args.root).expanduser() if args.root else None
    path = Path(args.path).expanduser()
    if args.status:
        print(json.dumps(sealed_store.status(path), indent=2, sort_keys=True))
        return 0
    key = _require_unlocked(root)
    if args.seal:
        result = sealed_store.seal(path, root=root, key=key)
    else:
        result = sealed_store.unseal(path, root=root, key=key, force=args.force)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0


def _cmd_store_run(args: argparse.Namespace) -> int:
    from . import sealed_store  # noqa: PLC0415 - optional app-store helper

    root = Path(args.root).expanduser() if args.root else None
    path = Path(args.path).expanduser()
    command = list(args.command or [])
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        raise state_crypto.StateCryptoError("store-run needs a command after --")
    key = _require_unlocked(root)
    state = sealed_store.status(path)
    if not state["plaintext"] and not state["sealed"]:
        raise state_crypto.StateCryptoError(f"no store at {path}")
    if state["sealed"] and not state["plaintext"]:
        sealed_store.unseal(path, root=root, key=key)

    child: subprocess.Popen | None = None
    stopped_by_signal = 0

    def _stop(signum, _frame):
        nonlocal stopped_by_signal
        stopped_by_signal = 128 + signum
        if child is not None and child.poll() is None:
            try:
                child.terminate()
            except OSError:
                pass

    previous = {}
    for signum in (signal.SIGTERM, signal.SIGHUP):
        previous[signum] = signal.getsignal(signum)
        signal.signal(signum, _stop)
    result = 0
    seal_error = None
    try:
        child = subprocess.Popen(command, cwd=args.cwd or None)
        while True:
            try:
                result = child.wait()
                break
            except KeyboardInterrupt:
                stopped_by_signal = 130
                if child.poll() is None:
                    try:
                        child.terminate()
                    except OSError:
                        pass
                try:
                    result = child.wait(timeout=5.0)
                except subprocess.TimeoutExpired:
                    child.kill()
                    result = child.wait()
                break
        if stopped_by_signal:
            result = stopped_by_signal
    finally:
        if child is not None and child.poll() is None:
            try:
                child.terminate()
                child.wait(timeout=5.0)
            except Exception:
                try:
                    child.kill()
                    child.wait(timeout=2.0)
                except Exception:
                    pass
        for signum, handler in previous.items():
            signal.signal(signum, handler)
        try:
            if path.exists():
                sealed_store.seal(path, root=root, key=key)
        except (OSError, state_crypto.StateCryptoError) as exc:
            seal_error = exc
    if seal_error is not None:
        print(f"state: store was not resealed: {seal_error}", file=sys.stderr)
        return 2 if result == 0 else result
    return result


def _cmd_migrate_artifacts(args: argparse.Namespace) -> int:
    root = Path(args.root).expanduser() if args.root else None
    _require_unlocked(root)
    repo = Path(__file__).resolve().parent.parent
    scripts = repo / "scripts"
    if str(scripts) not in sys.path:
        sys.path.insert(0, str(scripts))
    import cerys_app_client as client  # noqa: PLC0415 - operator client

    socket_path = client.default_socket()
    try:
        if args.rollback:
            result = client.call(socket_path, "artifact.rollback", {})
        else:
            result = client.call(socket_path, "artifact.migrate",
                                 {"apply": bool(args.apply)})
    except Exception as exc:
        raise state_crypto.StateCryptoError(
            f"artifact migration needs a running cerysd: {exc}") from exc
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if not result.get("errors") else 2


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="cerys-desktop state")
    parser.add_argument("--root", help="state root override (tests/embedded)")
    sub = parser.add_subparsers(dest="command")

    p = sub.add_parser("init", help="create the wrapped state key (once)")
    p.set_defaults(func=_cmd_init)

    p = sub.add_parser("unlock", help="derive the session key from the password")
    p.set_defaults(func=_cmd_unlock)

    p = sub.add_parser("lock", help="remove the session key")
    p.set_defaults(func=_cmd_lock)

    p = sub.add_parser("status", help="show keyfile/unlocked state")
    p.add_argument("--json", action="store_true")
    p.set_defaults(func=_cmd_status)

    p = sub.add_parser("encrypt", help="encrypt one file (input is kept)")
    p.add_argument("path")
    p.add_argument("--out")
    p.set_defaults(func=_cmd_encrypt)

    p = sub.add_parser("decrypt", help="decrypt one file (input is kept)")
    p.add_argument("path")
    p.add_argument("--out")
    p.set_defaults(func=_cmd_decrypt)

    p = sub.add_parser("migrate-mailbox",
                       help="encrypt legacy peer-mailbox messages (dry-run default)")
    p.add_argument("--apply", action="store_true",
                   help="write the encrypted files (rollback copy stays sealed)")
    p.add_argument("--rollback", action="store_true",
                   help="restore the sealed rollback copy and remove the matching .enc")
    p.set_defaults(func=_cmd_migrate_mailbox)

    p = sub.add_parser("migrate-planner",
                       help="seal the Planner's calendar and notes (dry run)")
    p.add_argument("--apply", action="store_true", help="write the changes")
    p.add_argument("--rollback", action="store_true",
                   help="decrypt back to plain files (with --apply)")
    p.set_defaults(func=_cmd_migrate_planner)

    for _row, module in addons.each("state_cli"):
        module.add_commands(sub)

    p = sub.add_parser("store",
                       help="seal/unseal one stopped app SQLite database")
    p.add_argument("path", help="path to the SQLite database")
    action = p.add_mutually_exclusive_group(required=True)
    action.add_argument("--seal", action="store_true",
                        help="snapshot and seal the stopped database")
    action.add_argument("--unseal", action="store_true",
                        help="restore the database for a stopped app")
    action.add_argument("--status", action="store_true",
                        help="show plaintext/sealed state without a key")
    p.add_argument("--force", action="store_true",
                   help="unseal over an existing plaintext file")
    p.set_defaults(func=_cmd_store)

    p = sub.add_parser("store-run",
                       help="unseal a SQLite store, run one command, reseal it")
    p.add_argument("path", help="path to the SQLite database")
    p.add_argument("--cwd", help="working directory for the command")
    p.add_argument("command", nargs=argparse.REMAINDER,
                   help="command after -- (argv, not a shell string)")
    p.set_defaults(func=_cmd_store_run)

    p = sub.add_parser("migrate-kernel",
                       help="seal kernel bus/audit trail rows (dry-run default)")
    p.add_argument("--bus", action="store_true",
                   help="seal bus payloads (default: both stores)")
    p.add_argument("--audit", action="store_true",
                   help="seal audit trail segments and rebuild the index")
    p.add_argument("--approvals", action="store_true",
                   help="seal approval resources, notes, details and receipts")
    p.add_argument("--graph", action="store_true",
                   help="seal graph entity labels")
    p.add_argument("--apply", action="store_true",
                   help="write sealed rows/lines; audit keeps .plaintext.bak")
    p.add_argument("--rollback", action="store_true",
                   help="decrypt/restore the pre-migration form")
    p.set_defaults(func=_cmd_migrate_kernel)

    p = sub.add_parser("migrate-artifacts",
                       help="seal plaintext kernel artifacts (dry-run default)")
    p.add_argument("--apply", action="store_true",
                   help="seal and keep .plaintext.bak")
    p.add_argument("--rollback", action="store_true",
                   help="restore .plaintext.bak and clear the sealed flag")
    p.set_defaults(func=_cmd_migrate_artifacts)

    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 0
    try:
        return args.func(args)
    except state_crypto.StateCryptoError as exc:
        print(f"state: {exc}", file=sys.stderr)
        return 2
    except OSError as exc:
        print(f"state: {exc}", file=sys.stderr)
        return 2
