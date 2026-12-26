"""Files she makes in the chat, to save or share from the phone (rules and folder: scripts/attachment_store.py).

Kept like photos: data/attachments/, random names, owner-only. The message that made a file holds {"id", "name", "kind", "size"}, so the card is
there again when the conversation is opened, and the file goes with its conversation (delete, 90 days, Forget everything; db.py, retention.py).
Her model sees one line about it, and what it wrote itself. Nothing is sent anywhere: the phone fetches a file with the app's token.
"""
import contextvars
import importlib.util
import json
import urllib.parse

from .config import DATA_DIR, FILES_DIR, ROOT, is_excluded, settings


def _script(name: str):
    spec = importlib.util.spec_from_file_location(f"server_{name}", ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


rules = _script("attachment_store")
words = _script("file_words")                    # "make me a file with ..."
Refused = rules.Refused
C = {"max_kb": 1000, "max_total_mb": 64, "max_host_mb": 10} | settings.get("attachments", {})
STORE = rules.Store(DATA_DIR / "attachments", max_bytes=int(C["max_kb"] * 1000), max_total=int(C["max_total_mb"] * 1e6))

# What this answer has made so far. A tool runs in a copy of the context, but the list in it is the same one.
_made: contextvars.ContextVar[list | None] = contextvars.ContextVar("attachments_made", default=None)


def begin() -> list[dict]:
    made: list[dict] = []
    _made.set(made)
    return made


def make(name: str, data: str | bytes, *, written: bool = True, max_bytes: int | None = None) -> dict:
    meta = STORE.save(rules.clean_name(name, is_excluded, written), data, max_bytes)
    made = _made.get()
    if made is None:                              # nobody would ever show it
        STORE.delete([meta["id"]])
        raise Refused("a file can only be made in a conversation")
    made.append(meta)
    return meta


def line(meta: dict) -> str:
    """What her model reads about it."""
    return f"Made {meta['name']} ({rules.size_words(meta['size'])}). They see it as a card in the chat, with Save."


def public(meta: str | dict | None) -> dict | None:
    """A message's file as the app gets it."""
    try:
        m = json.loads(meta) if isinstance(meta, str) else dict(meta or {})
        return {"id": m["id"], "name": m["name"], "kind": m["kind"], "size": m["size"]} if STORE.path(m["id"]) else {"id": "", "name": m["name"], "kind": "Not kept any more", "size": m["size"]}
    except (ValueError, KeyError, TypeError):
        return None


def headers(name: str) -> dict:
    """Always a download, never a page: inside the app a page could read its token."""
    plain = "".join(ch if ch.isascii() and ch.isprintable() and ch not in '"\\%' else "_" for ch in name)
    return {"Content-Disposition": f"attachment; filename=\"{plain}\"; filename*=UTF-8''{urllib.parse.quote(name, safe='')}",
            "X-Content-Type-Options": "nosniff", "Content-Security-Policy": "default-src 'none'; sandbox"}


def keep(meta: dict) -> str:
    """"Keep in Files": a copy in her files folder, under a free name there. The new name."""
    source = STORE.path(meta["id"])
    if source is None:
        raise Refused("that file isn't kept any more")
    return rules.copy_to(source, FILES_DIR.resolve(), rules.clean_name(meta["name"], is_excluded, written=False)).name
