"""Files: read/write/list inside workspace/files/ only. There is no delete."""
from ..config import FILES_DIR, is_excluded
from . import Tool, ToolError, register
from .sandbox import resolve_inside, safe_read, safe_write


def write_file(path: str, content: str) -> str:
    target = resolve_inside(FILES_DIR, path)
    if target.is_dir():
        raise ToolError("that path is a folder")
    existed = target.exists()
    safe_write(target, content)
    rel = target.relative_to(FILES_DIR.resolve())
    return f"{'Overwrote' if existed else 'Created'} {rel} ({len(content)} characters)."


def read_file(path: str) -> str:
    target = resolve_inside(FILES_DIR, path)
    if target.is_dir():
        raise ToolError("that path is a folder; use list_files")
    return safe_read(target)


def list_files(path: str = "") -> str:
    target = resolve_inside(FILES_DIR, path or ".", allow_root=True)
    if not target.is_dir():
        raise ToolError("folder not found")
    root = FILES_DIR.resolve()
    # Excluded names are refused by resolve_inside for reads/writes; don't leak the names either.
    entries = sorted((p for p in target.iterdir() if not is_excluded(p.name)),
                     key=lambda p: (not p.is_dir(), p.name.lower()))
    if not entries:
        return "The folder is empty."
    lines = []
    for p in entries[:200]:
        rel = p.relative_to(root)
        lines.append(f"{rel}/" if p.is_dir() else f"{rel} ({p.stat().st_size} bytes)")
    return "\n".join(lines)


register(Tool(
    name="write_file",
    description="Create or overwrite a text file in the user's files folder. Paths are relative, e.g. 'todo.md' or 'projects/plan.txt'. Files outside this folder cannot be written. Overwritten files are backed up.",
    parameters={"type": "object", "properties": {
        "path": {"type": "string"},
        "content": {"type": "string"},
    }, "required": ["path", "content"]},
    handler=write_file,
    status="Writing file",
    summarize=lambda a, r: f"Wrote file: {a.get('path', '')}" if not r.startswith("Error") else "",
))

register(Tool(
    name="read_file",
    description="Read a text file from the user's files folder.",
    parameters={"type": "object", "properties": {
        "path": {"type": "string"},
    }, "required": ["path"]},
    handler=read_file,
    status="Reading file",
    summarize=lambda a, r: f"Read file: {a.get('path', '')}",
))

register(Tool(
    name="list_files",
    description="List files in the user's files folder (or a subfolder of it).",
    parameters={"type": "object", "properties": {
        "path": {"type": "string", "description": "Subfolder, or empty for the top level"},
    }},
    handler=list_files,
    status="Listing files",
))
