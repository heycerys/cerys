"""Path confinement for file/note tools.

Rejects absolute paths, '..' components, NUL bytes, and anything whose resolved location
(following symlinks) is outside the allowed root. Final writes use O_NOFOLLOW so a symlink
swapped in at the last moment is not followed.

Names on the privacy exclusion list (.env, *.key, *secret*, ...: settings.toml [privacy]) are
refused outright, so their contents never reach the model, the chat history, backups or logs.
"""
import os
import shutil
import time
from pathlib import Path, PurePosixPath

from ..config import HISTORY_DIR, WORKSPACE, is_excluded
from . import ToolError

MAX_WRITE_CHARS = 1_000_000


def resolve_inside(root: Path, rel: str, allow_root: bool = False) -> Path:
    rel = (rel or "").strip()
    if "\x00" in rel:
        raise ToolError("invalid path")
    p = PurePosixPath(rel)
    if p.is_absolute() or rel.startswith("~"):
        raise ToolError("absolute paths are not allowed; paths are relative to the workspace")
    if ".." in p.parts:
        raise ToolError("'..' is not allowed; files must stay inside the workspace")
    root_real = root.resolve()
    target = (root_real / p).resolve()  # follows any symlinks
    if target != root_real and not target.is_relative_to(root_real):
        raise ToolError("that path is outside the workspace")
    if target == root_real and not allow_root:
        raise ToolError("a file name is required")
    # Check what was asked for and, if a symlink inside the workspace was followed, where it leads.
    for name in (*p.parts, *target.relative_to(root_real).parts):
        if is_excluded(name):
            raise ToolError(f"'{name}' is on the privacy exclusion list (names that usually hold secrets, "
                            "like .env, keys or passwords), so it can't be read or written. "
                            "The user can change the list in settings.toml.")
    return target


def backup(path: Path) -> None:
    """Keep the previous version of a file before it is overwritten (there is no delete tool)."""
    if path.is_file():
        rel = path.relative_to(WORKSPACE)
        dest = HISTORY_DIR / rel.parent / f"{rel.name}.{time.strftime('%Y%m%d-%H%M%S')}"
        dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        shutil.copy2(path, dest)
        os.chmod(dest, 0o600)


def safe_write(path: Path, text: str, append: bool = False) -> None:
    if len(text) > MAX_WRITE_CHARS:
        raise ToolError(f"content too large (max {MAX_WRITE_CHARS} characters)")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Re-check after mkdir in case a parent was a symlink created meanwhile.
    if not path.parent.resolve().is_relative_to(WORKSPACE):
        raise ToolError("that path is outside the workspace")
    if not append:
        backup(path)
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | (os.O_APPEND if append else os.O_TRUNC)
    try:
        fd = os.open(path, flags, 0o600)   # owner-only
    except OSError as e:
        raise ToolError(f"could not write file ({e.strerror})")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)


def safe_read(path: Path, max_chars: int = 20000) -> str:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    except FileNotFoundError:
        raise ToolError("file not found")
    except OSError as e:
        raise ToolError(f"could not read file ({e.strerror})")
    with os.fdopen(fd, "rb") as f:
        data = f.read(max_chars * 4 + 1)
    text = data.decode("utf-8", "replace")
    if len(text) > max_chars:
        return text[:max_chars] + f"\n[truncated at {max_chars} characters]"
    return text
