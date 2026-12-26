"""Files for the owner to take along: they show as a card in the chat (server/attachments.py)."""
from .. import attachments
from . import Tool, ToolError, register


def make_attachment(name: str, content: str) -> str:
    try:
        return attachments.line(attachments.make(name, content)) + " Say so in a few words; don't repeat what is in it."
    except attachments.Refused as e:
        raise ToolError(str(e))


register(Tool(
    name="make_attachment",
    description="Make a text file for them to take along: it shows in the chat as a card they can open, save to their phone or share. For a list, a table (CSV), notes, a script or a document they ask "
                "for as a file. Put the whole text in `content`, ready to use. Not for files that belong in a project or folder on their computers, and never for a picture or a link to one (show_image).",
    parameters={"type": "object", "properties": {
        "name": {"type": "string", "description": "File name with its ending, like packing-list.md or books.csv. No folders."},
        "content": {"type": "string", "description": "Everything that goes into the file."},
    }, "required": ["name", "content"]},
    handler=make_attachment,
    status="Making a file",
    summarize=lambda a, r: f"Made a file: {a.get('name', '')}"[:120],
))


def attach_file(path: str) -> str:
    """A file that is already on the desktop, through the same rules as read_host_file."""
    from .. import hands
    try:
        real = hands.check_read(path)
        if not real.exists():
            raise hands._missing(path)
        if not real.is_file():
            raise ToolError("that is a folder; name one file in it")
        limit = int(attachments.C["max_host_mb"] * 1e6)
        if real.stat().st_size > limit:
            raise ToolError(f"that file is too big to send ({attachments.rules.size_words(real.stat().st_size)}; {attachments.rules.size_words(limit)} at most)")
        return attachments.line(attachments.make(real.name, real.read_bytes(), written=False, max_bytes=limit))
    except hands.HandsError as e:
        raise ToolError(str(e))
    except attachments.Refused as e:
        raise ToolError(str(e))
    except OSError as e:
        raise ToolError(f"can't read it ({e.strerror})")


from ..config import settings  # noqa: E402
if settings.get("hands", {}).get("enabled", True):
    register(Tool(
        name="attach_file",
        description="Send them a file that is already on their desktop computer, as a card in the chat they can save or share. Any kind of file, up to 10 MB. Look the path up first if you aren't sure of it.",
        parameters={"type": "object", "properties": {"path": {"type": "string", "description": "Absolute, ~/..., or relative to their home folder."}}, "required": ["path"]},
        handler=attach_file,
        status="Fetching a file",
        summarize=lambda a, r: f"Sent a file: {str(a.get('path', '')).rsplit('/', 1)[-1]}"[:120],
    ))
