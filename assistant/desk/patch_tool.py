"""Codex-style multi-file patch parser for the desk.

Pure stdlib and imported lazily only when apply_patch is used (or its safety
check / diff snapshot runs). Supported operations:

    *** Begin Patch
    *** Add File: path
    +content line
    *** Update File: path
    *** Move to: new/path        (optional)
    @@ optional context label
     context line
    -old line
    +new line
    *** Delete File: path
    *** End Patch

All operations are parsed first; tools.apply_patch applies / validates every
file in memory before touching disk, then commits atomically with rollback.
"""

from __future__ import annotations


class PatchError(ValueError):
    """A safe-to-show patch syntax/structure error."""


class Op:
    def __init__(self, kind: str, path: str, dest: str | None = None):
        self.kind = kind              # add | update | delete
        self.path = path
        self.dest: str | None = dest  # Update File's "*** Move to:" target
        self.content: str = ""        # Add File content
        self.hunks: list[tuple[str, str]] = []   # (old_text, new_text)
        self._content_lines: list[str] = []


def _finish_hunk(op: Op, raw_lines: list[str], hunk_no: int) -> None:
    if not raw_lines:
        return
    old_lines: list[str] = []
    new_lines: list[str] = []
    changed = False
    for line in raw_lines:
        if line == "":
            prefix, text = " ", ""
        else:
            prefix, text = line[0], line[1:]
        if prefix == " ":
            old_lines.append(text)
            new_lines.append(text)
        elif prefix == "-":
            old_lines.append(text)
            changed = True
        elif prefix == "+":
            new_lines.append(text)
            changed = True
        else:
            # Be forgiving of lines without a diff prefix inside an update:
            # treat them as context.
            old_lines.append(line)
            new_lines.append(line)
    if not changed:
        raise PatchError(f"Update File {op.path}: hunk {hunk_no} has no - or + lines")
    op.hunks.append(("\n".join(old_lines), "\n".join(new_lines)))


def parse_patch(text: str) -> list[Op]:
    if not isinstance(text, str) or not text.strip():
        raise PatchError("patch is empty")
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if lines and lines[-1] == "":
        lines.pop()

    start = None
    for i, line in enumerate(lines):
        if line.strip() == "*** Begin Patch":
            start = i
            break
    i = start + 1 if start is not None else 0

    ops: list[Op] = []
    cur: Op | None = None
    hunk_lines: list[str] = []
    hunk_no = 0
    saw_end = False

    def flush_hunk() -> None:
        nonlocal hunk_lines, hunk_no
        if cur is None:
            hunk_lines = []
            return
        if hunk_lines:
            hunk_no += 1
            _finish_hunk(cur, hunk_lines, hunk_no)
            hunk_lines = []

    def flush_op() -> None:
        nonlocal cur, hunk_no
        if cur is None:
            return
        flush_hunk()
        if cur.kind == "add":
            content = "\n".join(cur._content_lines)
            if cur._content_lines:
                content += "\n"
            cur.content = content
        elif cur.kind == "update":
            if not cur.hunks and not cur.dest:
                raise PatchError(f"Update File {cur.path}: no hunks or Move to")
        ops.append(cur)
        cur = None
        hunk_no = 0

    while i < len(lines):
        line = lines[i]
        i += 1
        stripped = line.strip()
        if stripped == "*** End Patch":
            flush_hunk()
            flush_op()
            saw_end = True
            break
        if stripped == "*** Begin Patch":
            if ops or cur is not None:
                raise PatchError("unexpected second *** Begin Patch")
            continue
        if line.startswith("*** Add File:"):
            flush_hunk()
            flush_op()
            path = line.split(":", 1)[1].strip()
            if not path:
                raise PatchError("Add File needs a path")
            cur = Op("add", path)
            continue
        if line.startswith("*** Update File:"):
            flush_hunk()
            flush_op()
            path = line.split(":", 1)[1].strip()
            if not path:
                raise PatchError("Update File needs a path")
            cur = Op("update", path)
            continue
        if line.startswith("*** Delete File:"):
            flush_hunk()
            flush_op()
            path = line.split(":", 1)[1].strip()
            if not path:
                raise PatchError("Delete File needs a path")
            cur = Op("delete", path)
            continue
        if line.startswith("*** Move to:"):
            if cur is None or cur.kind != "update":
                raise PatchError("*** Move to: must follow *** Update File:")
            if cur.dest is not None:
                raise PatchError(f"Update File {cur.path}: more than one *** Move to:")
            flush_hunk()
            dest = line.split(":", 1)[1].strip()
            if not dest:
                raise PatchError("Move to needs a path")
            cur.dest = dest
            continue
        if line.strip() == "*** End of File":
            continue
        if line.startswith("*** "):
            raise PatchError(f"unknown patch marker: {line[:80]}")

        if cur is None:
            if stripped:
                raise PatchError(f"unexpected text outside a file section: {line[:80]}")
            continue

        if cur.kind == "add":
            if line.startswith("+"):
                cur._content_lines.append(line[1:])
            elif line == "":
                # tolerate a blank separator line in loose patches
                continue
            else:
                raise PatchError(f"Add File {cur.path}: lines must start with '+'")
        elif cur.kind == "delete":
            if line == "":
                continue
            raise PatchError(f"Delete File {cur.path}: unexpected content line")
        else:  # update
            if line.startswith("@@"):
                flush_hunk()
            elif line == "":
                hunk_lines.append(" ")
            else:
                hunk_lines.append(line)

    if not saw_end:
        flush_hunk()
        flush_op()
    if not ops:
        raise PatchError("patch has no file operations")
    return ops


def patch_raw_paths(text: str) -> list[str]:
    """Target paths in raw form (source and move destination); [] on parse error."""
    try:
        ops = parse_patch(text)
    except Exception:
        return []
    out: list[str] = []
    seen: set[str] = set()
    for op in ops:
        for raw in (op.path, op.dest):
            if raw and raw not in seen:
                seen.add(raw)
                out.append(raw)
    return out
