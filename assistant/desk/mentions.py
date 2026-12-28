"""What they can type besides words, the same in the line REPL and in Cerys Desktop's Repl tab:

    /command or /skill    a menu of both, with what each does
    @path                 a file or folder of the project goes with the message (a picture as a picture)
    !command              they run it themselves, here; she sees what came out with their next message

`complete()` is the menu, `expand()` reads the @paths of a message. Files with names that look like secrets are never offered and never sent along.
"""
from __future__ import annotations

import os
import re
import subprocess
import time
from pathlib import Path

MAX_ITEMS = 40
MAX_FILES = 20_000
MAX_CHARS = 24_000                 # of one file, in the message
MAX_MENTIONS = 8
PICTURES = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp")
SKIP = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache", "target", "dist", "build", ".next", ".cache"}
_AT = re.compile(r"(?:^|(?<=[\s(\[]))@(\"[^\"\n]+\"|[^\s@\"'`<>|]+)")
_TYPING = re.compile(r"(?:^|(?<=[\s(\[]))@(\"[^\"\n]*|[^\s@\"'`<>|]*)$")
_HELP_LINE = re.compile(r"^\s{2,}(/[a-z]+)((?:\s(?!\s)\S*)*)\s{2,}(\S.*)$")

_files: dict = {"root": "", "at": 0.0, "list": []}


def _sensitive(path: Path) -> bool:
    from safety import Safety
    return Safety.is_sensitive(path)


def commands() -> dict[str, str]:
    """Every /command with a few words on it, read out of /help, so the menu can't fall behind."""
    import cerys
    out: dict[str, str] = {}
    for line in re.sub(r"(?<!\\)\[/?[a-z ]+\]", "", cerys.HELP_TEXT).replace("\\[", "[").splitlines():
        for part in ([line] if not re.search(r"\s·\s/", line) else [line]):
            if m := _HELP_LINE.match(part):
                out.setdefault(m[1], m[3].split("  ")[0].strip())
    for extra, words in (("/mode", "chat, plan, build, research or auto"), ("/plan", "read-only until you approve, or show the plan"), ("/build", "build mode"), ("/auto", "work to the end without asking"),
                         ("/chat", "chat mode"), ("/approve", "yes to the plan"), ("/help", "everything you can type"), ("/mic", "check the microphone"),
                         ("/clear", "start over"), ("/save", "keep this conversation"), ("/load", "open a saved one"), ("/diff", "what she changed in a file"), ("/revert", "undo her changes to a file")):
        out.setdefault(extra, words)
    return out


def project_files(root: str) -> list[str]:
    """The project's files, git's own list where there is one (so what .gitignore hides stays out). Kept for a few seconds."""
    if _files["root"] == root and time.monotonic() - _files["at"] < 8:
        return _files["list"]
    names: list[str] = []
    try:
        import confined
        r = confined.quiet(["git", "-C", root, "ls-files", "-z", "--cached", "--others", "--exclude-standard"], root, 3, text=False)
        if r.returncode == 0:
            names = [n for n in r.stdout.decode("utf-8", "replace").split("\0") if n]
    except (OSError, subprocess.TimeoutExpired):
        pass
    if not names:
        for folder, dirs, files in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in SKIP and not d.startswith("."))
            names += [os.path.relpath(os.path.join(folder, f), root) for f in files if not f.startswith(".")]
            if len(names) > MAX_FILES:
                break
    names = [n for n in names[:MAX_FILES] if not _sensitive(Path(root, n))]
    folders = {"/".join(n.split("/")[:i]) + "/" for n in names for i in range(1, n.count("/") + 1)}
    _files.update(root=root, at=time.monotonic(), list=sorted(folders) + names)
    return _files["list"]


def _score(name: str, want: str) -> int | None:
    """Lower is better; None: doesn't fit. The file's own name counts more than its folder, and letters may be left out."""
    low, want = name.lower(), want.lower()
    base = low.rstrip("/").rsplit("/", 1)[-1]
    if not want:
        return low.count("/") * 10 + len(low) // 10
    if base.startswith(want):
        return len(base)
    if low.startswith(want):
        return 50 + len(low)
    if want in base:
        return 100 + len(base)
    if want in low:
        return 200 + len(low)
    at = 0
    for ch in want:
        at = low.find(ch, at) + 1
        if not at:
            return None
    return 400 + len(low)


def _outside(want: str) -> list[str]:
    """For ~/... and /...: what is in that folder."""
    folder, _, start = want.rpartition("/")
    try:
        with os.scandir(Path(folder + "/").expanduser()) as it:
            rows = [(e.name, e.is_dir()) for e in it if e.name.lower().startswith(start.lower()) and (start.startswith(".") or not e.name.startswith(".")) and not _sensitive(Path(e.path))]
    except OSError:
        return []
    return [f"{folder}/{n}{'/' if d else ''}" for n, d in sorted(rows, key=lambda r: (not r[1], r[0].lower()))[:MAX_ITEMS]]


def complete(before: str, root: str | None = None) -> list[dict]:
    """The menu for what is typed before the cursor: [{"insert", "back" (letters it replaces), "label", "hint"}]."""
    import cerys
    root = root or cerys.WORK_DIR
    if m := re.fullmatch(r"/(settings|config|mcp|permissions) [^\n]*", before):
        if m[1] == "mcp":
            import mcp_menu
            return mcp_menu.complete(before)
        if m[1] == "permissions":
            import freedom_menu
            return freedom_menu.complete(before)
        import settings_menu
        return settings_menu.complete(before, cerys._cfg)
    if m := re.fullmatch(r"/([\w-]*)", before):
        import skills
        want = m[1].lower()
        rows = [(name[1:], words) for name, words in commands().items()] + [(s.name, f"skill: {s.description}") for s in skills.usable(root).values()]
        seen: dict[str, str] = {}
        for name, words in rows:
            seen.setdefault(name, words)
        hits = sorted((s, name) for name in seen if (s := _score(name, want)) is not None and (s < 400 or len(want) > 2))
        return [{"insert": f"/{name}", "back": len(before), "label": f"/{name}", "hint": seen[name][:90]} for _, name in hits[:MAX_ITEMS]]
    if m := _TYPING.search(before):
        want = m[1].lstrip('"')
        if want.startswith(("~", "/")):
            names = _outside(want)
        else:
            hits = sorted((s, n) for n in project_files(root) if (s := _score(n, want)) is not None)
            names = [n for _, n in hits[:MAX_ITEMS]]
        return [{"insert": f'@"{n}"' if " " in n else f"@{n}", "back": len(m[1]) + 1, "label": n, "hint": "folder" if n.endswith("/") else ""} for n in names]
    return []


def expand(text: str, root: str | None = None) -> tuple[str, list[dict], list[str]]:
    """(what goes in front of the message, pictures for her eyes, what to tell them). Their words themselves stay as they are."""
    import cerys
    import media
    import tools
    root = root or cerys.WORK_DIR
    blocks, pictures, said, seen = [], [], [], set()
    for m in _AT.finditer(text):
        raw = m[1].strip('"') if m[1].startswith('"') else m[1].rstrip(".,;:!?)]")
        raw, _, lines = raw.partition("#")
        path = Path(raw).expanduser()
        path = path if path.is_absolute() else Path(root) / path
        if raw in ("", ".") or not path.exists() or path in seen or len(seen) >= MAX_MENTIONS:
            continue                                     # "@someone" is just a word
        seen.add(path)
        if _sensitive(path) or _sensitive(path.resolve()):
            said.append(f"{raw} stays here: that name looks like it holds secrets.")
            continue
        try:
            if path.is_dir():
                blocks.append(f"Folder {raw}:\n{tools.list_directory(str(path))[:6000]}")
                continue
            cerys._safety.allow_read_file(path)
            if path.suffix.lower() in PICTURES:
                meta = media.read_image(path)
                pictures.append({"path": meta["path"], "mime": "image/jpeg", "name": path.name})
                blocks.append(f"The picture {raw} is attached.")
                continue
            span = re.fullmatch(r"L?(\d+)(?:-L?(\d+))?", lines or "")
            body = tools.read_file(str(path), int(span[1]), int(span[2] or span[1])) if span else tools.read_file(str(path))
            if len(body) > MAX_CHARS:
                body = body[:MAX_CHARS] + "\n[... the rest: read_file with start_line]"
            blocks.append(f"File {raw}:\n{body}")
        except (OSError, ValueError) as e:
            said.append(f"{raw} can't be attached: {e}")
    return "\n\n".join(blocks), pictures, said
