"""Notes: markdown files in workspace/notes/, addressed by title."""
import difflib
import re
import time

from ..config import NOTES_DIR, is_excluded
from . import Tool, ToolError, register
from .sandbox import resolve_inside, safe_read, safe_write


def _slug(title: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:80]
    if not s:
        raise ToolError("note title must contain letters or numbers")
    return s


def _visible(p) -> bool:
    """A note the tools may mention. Excluded names are invisible here as well as unreadable:
    a filename such as api-secret.md must never reach the model, even in a listing."""
    return p.is_file() and p.stem != "memory" and not is_excluded(p.stem)


def _existing() -> dict[str, str]:
    return {p.stem: p.name for p in NOTES_DIR.glob("*.md") if _visible(p)}


def _find(title: str):
    slug = _slug(title)
    notes = _existing()
    if slug in notes:
        return slug
    close = difflib.get_close_matches(slug, notes.keys(), n=1, cutoff=0.6)
    if close:
        return close[0]
    contains = [s for s in notes if slug in s or s in slug]
    return contains[0] if len(contains) == 1 else None


def save_note(title: str, content: str, mode: str = "replace") -> str:
    slug = _slug(title)
    path = resolve_inside(NOTES_DIR, f"{slug}.md")
    if mode == "append" and path.exists():
        safe_write(path, "\n" + content.rstrip() + "\n", append=True)
        return f"Appended to note '{title}' ({slug}.md)."
    safe_write(path, f"# {title.strip()}\n\n{content.rstrip()}\n")
    return f"Saved note '{title}' as {slug}.md."


def read_note(title: str) -> str:
    # Refuse an excluded title explicitly (the note is hidden from _existing, so it wouldn't match).
    if is_excluded(_slug(title)):
        raise ToolError(f"'{title}' is on the privacy exclusion list (names that usually hold secrets, "
                        "like .env, keys or passwords), so it can't be read. "
                        "The user can change the list in settings.toml.")
    slug = _find(title)
    if not slug:
        names = ", ".join(sorted(_existing())) or "none"
        raise ToolError(f"no note matching '{title}'. Existing notes: {names}")
    return safe_read(resolve_inside(NOTES_DIR, f"{slug}.md"))


def list_notes() -> str:
    paths = sorted((p for p in NOTES_DIR.glob("*.md") if _visible(p)),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    if not paths:
        return "No notes yet."
    return "\n".join(f"- {p.stem} (updated {time.strftime('%Y-%m-%d %H:%M', time.localtime(p.stat().st_mtime))})"
                     for p in paths[:100])


register(Tool(
    name="save_note",
    description="Save a note. mode 'replace' writes the note fresh (the old version is kept as a backup); 'append' adds to the end of an existing note.",
    parameters={"type": "object", "properties": {
        "title": {"type": "string", "description": "Short note title, e.g. 'groceries'"},
        "content": {"type": "string", "description": "Note text"},
        "mode": {"type": "string", "enum": ["replace", "append"]},
    }, "required": ["title", "content"]},
    handler=save_note,
    status="Saving note",
    summarize=lambda a, r: f"Saved note: {a.get('title', '')}" if not r.startswith("Error") else "",
))

register(Tool(
    name="read_note",
    description="Read a saved note by title (close matches are accepted).",
    parameters={"type": "object", "properties": {
        "title": {"type": "string"},
    }, "required": ["title"]},
    handler=read_note,
    status="Reading note",
    summarize=lambda a, r: f"Read note: {a.get('title', '')}",
))

register(Tool(
    name="list_notes",
    description="List saved notes, newest first.",
    parameters={"type": "object", "properties": {}},
    handler=list_notes,
    status="Listing notes",
))
