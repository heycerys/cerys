"""Files she makes in the chat, for the owner to take along: the rules and the folder, the same for the brain (server/attachments.py, the phone) and
the desk (both Repls). Standard library only.

A folder only the owner can open (0700, files 0600), a limit per file and in total, names without paths, and nothing that looks like it holds
secrets. The brain keeps each file under a random name (its real name is in the conversation, and both go together); the desk keeps the real name
inside a folder with a random one, because there the owner gets to see the path.
"""
from __future__ import annotations

import os
import re
import secrets
import shutil
import time
from pathlib import Path
from typing import Callable

MAX_BYTES = 1_000_000                 # one file she writes
MAX_TOTAL = 64_000_000                # everything in the folder
MAX_NAME = 100
ID = re.compile(r"^[0-9a-f]{32}$")
_BAD = re.compile(r'[\x00-\x1f\x7f\u200b-\u200f\u2028-\u202e\u2066-\u2069:*?"<>|]')      # also what makes a name look like another one
# What she can't write as text. A file with such an ending wouldn't open.
_NOT_TEXT = frozenset("pdf doc docx odt xls xlsx ods ppt pptx odp pages numbers key epub zip gz tgz bz2 xz zst 7z rar tar iso png jpg jpeg gif webp heic bmp ico tif tiff "
                      "psd mp3 m4a wav ogg flac aac mp4 mov avi mkv webm exe dll so dylib bin apk ipa dmg deb rpm jar class pyc o a wasm db sqlite sqlite3 ttf otf woff woff2".split())
_PICTURES = frozenset("png jpg jpeg gif webp heic bmp tif tiff".split())
_KINDS = {"txt": "Text", "md": "Markdown", "markdown": "Markdown", "csv": "Table (CSV)", "tsv": "Table (TSV)", "json": "JSON", "yaml": "YAML", "yml": "YAML", "toml": "TOML", "ini": "Settings",
          "conf": "Settings", "cfg": "Settings", "py": "Python", "js": "JavaScript", "ts": "TypeScript", "sh": "Shell script", "bash": "Shell script", "fish": "fish script", "html": "HTML", "css": "CSS",
          "svg": "SVG drawing", "xml": "XML", "sql": "SQL", "ics": "Calendar", "vcf": "Contact", "tex": "LaTeX", "log": "Log", "diff": "Patch", "patch": "Patch", "pdf": "PDF", "zip": "Archive",
          "png": "Picture", "jpg": "Picture", "jpeg": "Picture", "gif": "Picture", "webp": "Picture", "c": "C", "h": "C", "cpp": "C++", "rs": "Rust", "go": "Go", "java": "Java", "kt": "Kotlin",
          "swift": "Swift", "rb": "Ruby", "php": "PHP", "lua": "Lua", "nix": "Nix", "nim": "Nim"}


class Refused(ValueError):
    """Why it can't be kept. Safe to show."""


def ending(name: str) -> str:
    return name.rsplit(".", 1)[1].lower() if "." in name.lstrip(".") else ""


def kind(name: str) -> str:
    return _KINDS.get(ending(name)) or (f"{ending(name).upper()} file" if ending(name) else "File")


def size_words(n: int) -> str:
    return f"{n} B" if n < 1000 else f"{n / 1000:.{1 if n < 10_000 else 0}f} kB" if n < 1_000_000 else f"{n / 1e6:.1f} MB"


def clean_name(name: str, excluded: Callable[[str], bool], written: bool = True) -> str:
    """A plain file name, or Refused. `written`: she writes it herself, so it has to be a kind of text."""
    parts = [p for p in re.split(r"[\\/]+", str(name or "").strip()) if p not in ("", ".", "..")]
    for part in parts:
        if excluded(part):
            raise Refused(f"'{part}' is a name that usually holds secrets, so there is no file with it")
    name = re.sub(r"\s+", " ", _BAD.sub("", parts[-1] if parts else "")).strip().rstrip(".")
    if not name:
        raise Refused("the file needs a name, like notes.md")
    if excluded(name):
        raise Refused(f"'{name}' is a name that usually holds secrets, so there is no file with it")
    if written and ending(name) in _PICTURES:
        raise Refused(f".{ending(name)} files aren't text, so they can't be written here; to show them a picture from the web use show_image")
    if written and ending(name) in _NOT_TEXT:
        raise Refused(f".{ending(name)} files aren't text, so they can't be written here; use .md, .txt, .csv or a code file")
    if written and not ending(name) and not name.startswith(".") and name.lower() not in ("dockerfile", "makefile", "readme", "license", "justfile", "containerfile"):
        name += ".txt"
    if len(name) > MAX_NAME:
        end = f".{ending(name)}" if ending(name) else ""
        name = name[:MAX_NAME - len(end)].rstrip(" .") + end
    return name


class Store:
    def __init__(self, folder: Path, *, named: bool = False, max_bytes: int = MAX_BYTES, max_total: int = MAX_TOTAL):
        self.folder, self.named, self.max_bytes, self.max_total = Path(folder), named, max_bytes, max_total

    def _ready(self) -> None:
        if self.folder.is_symlink():
            raise Refused("the folder for these files is a link, so nothing is kept there")
        self.folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.folder, 0o700)

    def total(self) -> int:
        return sum(f.stat().st_size for f in self.folder.rglob("*") if f.is_file() and not f.is_symlink()) if self.folder.is_dir() else 0

    def save(self, name: str, data: str | bytes, max_bytes: int | None = None) -> dict:
        """Keeps it. {"id", "name", "kind", "size"}; `name` has to be clean already."""
        raw = data.encode("utf-8", "replace") if isinstance(data, str) else bytes(data)
        limit = max_bytes or self.max_bytes
        if not raw.strip():
            raise Refused("the file would be empty")
        if len(raw) > limit:
            raise Refused(f"the file is too big ({size_words(len(raw))}; {size_words(limit)} at most)")
        self._ready()
        if self.total() + len(raw) > self.max_total:
            raise Refused(f"there is no room for more files from the chat ({size_words(self.max_total)} in all). Deleting old conversations makes room")
        ident = secrets.token_hex(16)
        target = self.folder / ident
        if self.named:
            target.mkdir(mode=0o700)
            target = target / name
        fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(raw)
        return {"id": ident, "name": name, "kind": kind(name), "size": len(raw)}

    def path(self, ident: str | None) -> Path | None:
        """The file, or None for anything that isn't one of ours."""
        if not isinstance(ident, str) or not ID.match(ident):
            return None
        p = self.folder / ident
        if self.named and p.is_dir() and not p.is_symlink():
            p = next(iter(p.iterdir()), p)
        return p if p.is_file() and not p.is_symlink() else None

    def delete(self, idents) -> int:
        n = 0
        for ident in idents:
            if isinstance(ident, str) and ID.match(ident):
                p = self.folder / ident
                try:
                    shutil.rmtree(p) if p.is_dir() and not p.is_symlink() else p.unlink()
                    n += 1
                except FileNotFoundError:
                    pass
        return n

    def everything(self) -> list[str]:
        return [p.name for p in self.folder.iterdir() if ID.match(p.name)] if self.folder.is_dir() and not self.folder.is_symlink() else []

    def sweep(self, keep=frozenset(), older_than_s: float = 3600) -> int:
        """Deletes what nothing refers to (`keep`), unless it is so new that its message may still be on its way."""
        now = time.time()
        return self.delete([i for i in self.everything() if i not in keep and now - (self.folder / i).lstat().st_mtime > older_than_s])


def copy_to(source: Path, folder: Path, name: str) -> Path:
    """A copy under its own name, never over another file: "notes.md", then "notes (2).md"."""
    data, stem, end = source.read_bytes(), name, ""
    if ending(name):
        stem, end = name[:-len(ending(name)) - 1], name[-len(ending(name)) - 1:]
    for n in range(1, 1000):
        target = folder / (name if n == 1 else f"{stem} ({n}){end}")
        try:
            fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        except FileExistsError:
            continue
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return target
    raise Refused(f"there are too many files called {name} there")
