"""Safe browsing/editing for the Notes and Files screen (and only that screen).

Everything goes through the same sandbox as the tools: no absolute paths, no `..`, no symlinks out,
excluded secret-like names hidden/refused, owner-only writes, and a backup before overwrite/delete.
"""
import os
import time
from pathlib import Path

from .config import FILES_DIR, NOTES_DIR, is_excluded
from .tools import notes as note_tools
from .tools.sandbox import backup, resolve_inside, safe_read, safe_write

MAX_TEXT = 200_000


def _note_path(slug: str) -> Path:
    slug = (slug or "").strip()
    if not slug or not all(c.isalnum() or c in "-_" for c in slug) or len(slug) > 80:
        raise ValueError("invalid note name")
    return resolve_inside(NOTES_DIR, f"{slug}.md")


def list_notes() -> list[dict]:
    out = []
    for p in NOTES_DIR.glob("*.md"):
        if not p.is_file() or p.stem == "memory" or is_excluded(p.stem):
            continue
        st = p.stat()
        out.append({"name": p.stem, "updated": st.st_mtime, "size": st.st_size})
    return sorted(out, key=lambda n: n["updated"], reverse=True)


def read_note(slug: str) -> str:
    p = _note_path(slug)
    if not p.is_file():
        raise FileNotFoundError("note not found")
    return safe_read(p, max_chars=MAX_TEXT)


def write_note(slug: str, text: str) -> None:
    if len(text) > MAX_TEXT:
        raise ValueError(f"note is too long (max {MAX_TEXT} characters)")
    p = _note_path(slug)
    if p.exists() and p.is_dir():
        raise ValueError("that name is a folder")
    safe_write(p, text)


def delete_note(slug: str) -> bool:
    p = _note_path(slug)
    if not p.is_file():
        return False
    backup(p)
    p.unlink()
    return True


def _file_path(path: str, allow_root: bool = False) -> Path:
    return resolve_inside(FILES_DIR, path or ("" if allow_root else "."), allow_root=allow_root)


def list_files(path: str = "") -> dict:
    target = _file_path(path, allow_root=True)
    if not target.is_dir():
        raise FileNotFoundError("folder not found")
    root = FILES_DIR.resolve()
    items = []
    for p in target.iterdir():
        if is_excluded(p.name):
            continue
        st = p.stat()
        items.append({
            "name": p.name,
            "path": str(p.relative_to(root)),
            "dir": p.is_dir(),
            "size": 0 if p.is_dir() else st.st_size,
            "updated": st.st_mtime,
        })
    items.sort(key=lambda i: (not i["dir"], i["name"].lower()))
    return {"path": str(target.relative_to(root)) if target != root else "", "items": items}


def read_file(path: str) -> str:
    p = _file_path(path)
    if p.is_dir():
        raise IsADirectoryError("that is a folder")
    return safe_read(p, max_chars=MAX_TEXT)


def write_file(path: str, text: str) -> None:
    if len(text) > MAX_TEXT:
        raise ValueError(f"file is too long (max {MAX_TEXT} characters)")
    p = _file_path(path)
    if p.is_dir():
        raise IsADirectoryError("that is a folder")
    safe_write(p, text)


def delete_file(path: str) -> bool:
    p = _file_path(path)
    if not p.is_file():
        return False
    backup(p)
    p.unlink()
    return True


def make_folder(path: str) -> None:
    p = _file_path(path)
    if p.exists():
        if not p.is_dir():
            raise ValueError("a file with that name already exists")
        return
    p.mkdir(mode=0o700)
    os.chmod(p, 0o700)


def note_exists(slug: str) -> bool:
    try:
        return _note_path(slug).is_file()
    except ValueError:
        return False


# Used only by the UI's "New note" flow; keeps the same title→file-name rule as the note tools.
def slug_for(title: str) -> str:
    return note_tools._slug(title)
