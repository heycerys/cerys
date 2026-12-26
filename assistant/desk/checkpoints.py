"""Persistent edit checkpoints for the desk: /undo and /rewind.

Before a mutating file tool (write_file, edit_file, apply_patch, notebook_edit, delete_file,
move_file) changes disk, the affected files' pre-edit bytes/mode/existence are recorded in an
owner-only, capped, content-addressed store under the desk cache:

    $CERYS_CACHE_DIR/checkpoints/<project-hash>/
        index.json   (0600; stack of checkpoints: id, ts, tool, paths[])
        blobs/<sha256> (0600; pre-edit file bytes, deduplicated)

A file whose name looks like it holds secrets (.env, *.key, *secret*...) is never copied: its step says so at /undo. Steps older
than MAX_AGE_S are dropped with the next edit, and the brain's cleanup and "Forget everything" cover the store (server/retention.py).
The project's own git repository is never touched. /undo restores the last step; /rewind <n>
restores n steps (newest to oldest). Files larger than MAX_SNAPSHOT_BYTES or non-regular files
are skipped (no checkpoint recorded for that edit, never a partial/corrupt restore). Stack cap
MAX_CHECKPOINTS; unreferenced blobs are pruned on every save. Stdlib only, lazy import, owner-only.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

MAX_CHECKPOINTS = 50
MAX_SNAPSHOT_BYTES = 5 * 1024 * 1024
MAX_AGE_S = 30 * 86400
# The privacy exclusion list ([privacy] excluded_names in ../config/settings.toml), by file name.
_PRIVATE = re.compile(r"secret|password|credential|^\.env(\..*)?$|\.(key|pem|p12|pfx|kdbx)$|^id_(rsa|ed25519|ecdsa)|^\.(netrc|npmrc|pypirc)$", re.I)


class CheckpointError(ValueError):
    """A safe-to-show checkpoint error."""


def is_private(path: Path | str) -> bool:
    import safety
    return bool(_PRIVATE.search(Path(path).name)) or safety.Safety.is_sensitive(Path(path))


def _cache_root() -> Path:
    override = os.environ.get("CERYS_CACHE_DIR")
    return Path(override).expanduser() if override else Path.home() / ".cache" / "cerys"


def _owner_dir(path: Path) -> Path:
    if path.is_symlink():
        raise CheckpointError(f"refusing symlinked checkpoint directory: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


def project_dir(project_root: Path | str) -> Path:
    root = Path(project_root).expanduser().resolve()
    digest = hashlib.sha1(str(root).encode("utf-8")).hexdigest()[:16]
    return _owner_dir(_owner_dir(_cache_root() / "checkpoints") / digest)


def _blobs_dir(project_root: Path | str) -> Path:
    return _owner_dir(project_dir(project_root) / "blobs")


def _index_path(project_root: Path | str) -> Path:
    return project_dir(project_root) / "index.json"


def _read_json_index(project_root: Path | str) -> dict:
    path = _index_path(project_root)
    data = {"next_id": 1, "checkpoints": []}
    try:
        if path.is_symlink():
            raise CheckpointError(f"refusing symlinked checkpoint index: {path}")
        raw = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            if isinstance(raw.get("next_id"), int) and raw["next_id"] >= 1:
                data["next_id"] = raw["next_id"]
            rows = raw.get("checkpoints")
            if isinstance(rows, list):
                clean = []
                for ck in rows:
                    if not isinstance(ck, dict) or not isinstance(ck.get("paths"), list):
                        continue
                    try:
                        cid = int(ck.get("id"))
                    except (TypeError, ValueError):
                        continue
                    recs = []
                    for rec in ck["paths"]:
                        if not isinstance(rec, dict) or not isinstance(rec.get("path"), str):
                            continue
                        private = bool(rec.get("existed")) and is_private(rec["path"])      # also copies an older version made
                        recs.append({
                            "path": rec["path"],
                            "existed": bool(rec.get("existed")),
                            "blob": rec.get("blob") if isinstance(rec.get("blob"), str) and not private else None,
                            "mode": rec.get("mode") if isinstance(rec.get("mode"), int) else None,
                            **({"private": True} if private else {}),
                        })
                    clean.append({"id": cid, "ts": float(ck.get("ts") or 0),
                                  "tool": str(ck.get("tool") or "edit"), "paths": recs})
                data["checkpoints"] = clean
                if clean:
                    data["next_id"] = max(data["next_id"], max(c["id"] for c in clean) + 1)
    except (OSError, ValueError, TypeError):
        pass
    return data


def _atomic_write(path: Path, data: bytes, mode: int = 0o600,
                  owner_parent: bool = True) -> None:
    if owner_parent:
        parent = _owner_dir(path.parent)
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        parent = path.parent
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except Exception:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def _prune_blobs(project_root: Path | str, index: dict) -> None:
    referenced = set()
    for ck in index.get("checkpoints") or []:
        for rec in ck.get("paths") or []:
            if rec.get("blob"):
                referenced.add(rec["blob"])
    try:
        d = _blobs_dir(project_root)
        for p in list(d.iterdir()):
            if p.is_file() and not p.is_symlink() and p.name not in referenced:
                try:
                    p.unlink()
                except OSError:
                    pass
    except (OSError, CheckpointError):
        pass


def _save_index(project_root: Path | str, index: dict) -> None:
    _atomic_write(_index_path(project_root),
                  (json.dumps(index, indent=1) + "\n").encode("utf-8"), 0o600)
    _prune_blobs(project_root, index)


def _store_blob(project_root: Path | str, data: bytes) -> str:
    digest = hashlib.sha256(data).hexdigest()
    path = _blobs_dir(project_root) / digest
    if path.is_file() and not path.is_symlink():
        return digest
    _atomic_write(path, data, 0o600)
    return digest


def snapshot(project_root: Path | str, tool: str, paths) -> dict | None:
    """Record pre-edit state for paths. Returns the checkpoint dict, or None if skipped."""
    root = Path(project_root).expanduser().resolve()
    records = []
    seen = set()
    for raw in paths:
        if raw is None or str(raw).strip() == "":
            continue
        try:
            p = Path(str(raw)).expanduser().resolve()
        except OSError:
            return None
        if str(p) in seen:
            continue
        seen.add(str(p))
        try:
            if p.exists():
                if not p.is_file() or p.is_symlink():
                    return None
                st = p.stat()
                if is_private(p):
                    records.append({"path": str(p), "existed": True, "blob": None, "mode": st.st_mode & 0o777, "private": True})
                    continue
                if st.st_size > MAX_SNAPSHOT_BYTES:
                    return None
                data = p.read_bytes()
                blob = _store_blob(root, data)
                records.append({"path": str(p), "existed": True, "blob": blob,
                                "mode": st.st_mode & 0o777})
            else:
                records.append({"path": str(p), "existed": False, "blob": None, "mode": None})
        except OSError:
            return None
    if not records:
        return None
    index = _read_json_index(root)
    cid = int(index.get("next_id") or 1)
    index["next_id"] = cid + 1
    ck = {"id": cid, "ts": time.time(), "tool": str(tool or "edit"), "paths": records}
    index["checkpoints"] = [c for c in index["checkpoints"] if ck["ts"] - c["ts"] <= MAX_AGE_S] + [ck]
    while len(index["checkpoints"]) > MAX_CHECKPOINTS:
        index["checkpoints"].pop(0)
    try:
        _save_index(root, index)
    except (OSError, CheckpointError):
        return None
    return ck


def discard(project_root: Path | str, checkpoint_id) -> None:
    """Drop one checkpoint (e.g. the tool call failed and changed nothing)."""
    try:
        root = Path(project_root).expanduser().resolve()
        cid = int(checkpoint_id)
    except (TypeError, ValueError, OSError):
        return
    try:
        index = _read_json_index(root)
        before = len(index["checkpoints"])
        index["checkpoints"] = [ck for ck in index["checkpoints"] if ck.get("id") != cid]
        if len(index["checkpoints"]) != before:
            _save_index(root, index)
    except (OSError, CheckpointError):
        pass


def list_for(project_root: Path | str) -> list[dict]:
    return _read_json_index(project_root).get("checkpoints") or []


def _display(path: Path, root: Path) -> str:
    try:
        return str(path.relative_to(root))
    except ValueError:
        return str(path)


def rewind(project_root: Path | str, steps: int = 1) -> str:
    """Restore the last `steps` checkpoints (newest to oldest) and drop them from the stack."""
    root = Path(project_root).expanduser().resolve()
    try:
        n = int(steps)
    except (TypeError, ValueError):
        raise CheckpointError("steps must be a positive number")
    if n < 1:
        raise CheckpointError("steps must be at least 1")
    index = _read_json_index(root)
    cks = index.get("checkpoints") or []
    if not cks:
        return "Nothing to undo (no edit checkpoints for this folder)."
    actual = min(n, len(cks))
    chosen = cks[-actual:]
    restored: list[str] = []
    errors: list[str] = []
    tool_names = []
    for ck in reversed(chosen):
        if ck.get("tool") not in tool_names:
            tool_names.append(ck.get("tool"))
        for rec in reversed(ck.get("paths") or []):
            p = Path(rec["path"])
            try:
                if rec.get("private"):
                    errors.append(f"{p}: not undone. No copy of it was kept, because its name looks like it holds secrets")
                    continue
                if rec.get("existed"):
                    blob_name = rec.get("blob")
                    if not blob_name or "/" in blob_name or ".." in blob_name:
                        errors.append(f"{p}: invalid blob reference")
                        continue
                    blob = _blobs_dir(root) / blob_name
                    if blob.is_symlink() or not blob.is_file():
                        errors.append(f"{p}: snapshot blob missing")
                        continue
                    data = blob.read_bytes()
                    if p.exists() and p.is_dir():
                        errors.append(f"{p}: is a directory now, skipped")
                        continue
                    if p.is_symlink():
                        p.unlink()
                    _atomic_write(p, data, int(rec.get("mode") if rec.get("mode") is not None
                                               else 0o644), owner_parent=False)
                    if str(p) not in restored:
                        restored.append(str(p))
                else:
                    if p.exists() and p.is_dir():
                        errors.append(f"{p}: is a directory now, skipped")
                        continue
                    if p.is_symlink() or p.is_file():
                        p.unlink()
                        if str(p) not in restored:
                            restored.append(str(p))
            except OSError as e:
                errors.append(f"{p}: {e}")
    index["checkpoints"] = cks[:-actual]
    try:
        _save_index(root, index)
    except (OSError, CheckpointError) as e:
        raise CheckpointError(f"could not save checkpoint index: {e}")
    names = ", ".join(_display(Path(p), root) for p in restored[:8])
    if len(restored) > 8:
        names += f" (+{len(restored) - 8} more)"
    msg = (f"Rewound {actual} step{'s' if actual != 1 else ''} "
           f"({', '.join(str(t) for t in tool_names)}): restored {len(restored)} path(s)"
           + (f": {names}" if names else "") + ".")
    if errors:
        msg += "\nWarnings:\n" + "\n".join(f"- {e}" for e in errors[:10])
    return msg
