"""Automatic local migration when the state key is created or unlocked.

Encrypts existing Planner files, peer mailbox messages and legacy egress rows, converts any old
``*.plaintext.bak`` copies to sealed rollback copies, and asks a running kerysd (best effort) to
migrate kernel stores. Safe to run repeatedly.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

from . import state_crypto


def _seal_rollback_copy(path: Path, key: bytes) -> bool:
    """Turn one legacy plaintext backup into a sealed rollback copy (then remove the plaintext)."""
    raw = path.read_bytes()
    target = path.with_name(path.name[:-len(".plaintext.bak")] + ".rollback.sealed")
    if not target.exists():
        # Kernel backups use the same `SEAL1:<hex>` row wrapper as sealed.nim; Python stores use SEAL1||raw.
        if any(part in ("audit", "blobs", "artifacts") for part in path.parts):
            sealed = "SEAL1:" + state_crypto._secretbox_encrypt(key, raw).hex()
            state_crypto._write_private(target, sealed.encode("ascii"))
            check = state_crypto._secretbox_decrypt(key, bytes.fromhex(sealed[6:]))
        else:
            state_crypto._write_private(target, state_crypto.encrypt_blob(key, raw))
            check = state_crypto.decrypt_blob(key, target.read_bytes())
        if check != raw:
            raise OSError(f"rollback copy verification failed for {path.name}")
    path.unlink()
    return True


def _scan_legacy_backups(key: bytes, roots: list[Path]) -> int:
    done = 0
    seen: set[Path] = set()
    for root in roots:
        try:
            root = root.expanduser()
            if not root.is_dir() or root.is_symlink():
                continue
        except OSError:
            continue
        for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
            dirnames[:] = [d for d in dirnames if d not in (".git", "node_modules", "__pycache__")]
            for name in filenames:
                if not name.endswith(".plaintext.bak"):
                    continue
                path = Path(dirpath, name)
                try:
                    if path.is_symlink() or path.resolve() in seen:
                        continue
                    seen.add(path.resolve())
                    if _seal_rollback_copy(path, key):
                        done += 1
                except (OSError, ValueError, state_crypto.StateCryptoError):
                    continue
    return done


def _kernel_best_effort() -> dict:
    result = {}
    try:
        repo = Path(__file__).resolve().parent.parent
        scripts = repo / "scripts"
        if str(scripts) not in sys.path:
            sys.path.insert(0, str(scripts))
        import cerys_app_client as client
        sock = client.default_socket()
        if not Path(sock).exists():
            return result
        result["kernel"] = bool(client.call(sock, "state.migrateKernel", {
            "stores": ["bus", "audit", "approvals", "graph"],
            "apply": True, "rollback": False}))
        result["artifacts"] = bool(client.call(sock, "artifact.migrate", {"apply": True}))
    except Exception:
        return result
    return result


def migrate_local(*, key: bytes | None = None) -> dict:
    """Encrypt existing local data if not yet sealed. Returns counts by store (0 = nothing to do)."""
    if key is None:
        key = state_crypto.load_runtime_key()
    if not key:
        return {}
    counts = {"planner": 0, "mailbox": 0, "egress": 0, "legacy_backups": 0}
    # Planner
    try:
        from . import planner
        store = planner.PlannerStore(key=lambda: key)
        if store.root.is_dir():
            res = store.migrate(apply=True)
            counts["planner"] = int(res.get("files", 0))
    except Exception:
        pass
    # Peer mailbox
    try:
        from . import peers
        root = peers.peer_root()
        if root.is_dir() and (root / "inbox").is_dir():
            box = peers.PeerMailbox(key=key)
            res = box.migrate(apply=True)
            counts["mailbox"] = int(res.get("migrated", 0))
    except Exception:
        pass
    # Egress legacy plaintext rows
    try:
        from . import egress
        root = egress.ledger_dir()
        if root.is_dir():
            counts["egress"] = int(egress.seal_legacy(key, root=root))
    except Exception:
        pass
    # Old plaintext rollback copies anywhere in the app's state and eye data
    roots = [state_crypto.state_root()]
    try:
        from . import egress as _e
        roots.append(_e.ledger_dir())
    except Exception:
        pass
    try:
        from . import peers as _p
        roots.append(_p.peer_root())
    except Exception:
        pass
    try:
        from . import planner as _pl
        roots.append(_pl.planner_root())
    except Exception:
        pass
    counts["legacy_backups"] = _scan_legacy_backups(key, roots)
    counts.update(_kernel_best_effort())
    return counts
