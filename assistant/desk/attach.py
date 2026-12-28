"""Files she makes in a Repl for the owner to take along (make_attachment, /files), the same in the line REPL and in Cerys Desktop's Repl tab.

The rules are the brain's (../scripts/attachment_store.py). They wait in $CERYS_CACHE_DIR/attachments, owner-only, each under its own name in a folder
with a random one, until the brain's cleanup takes them (90 days, "Forget everything"). A file that belongs in a project is ordinary work for
write_file; this is for one they asked to have. Loaded when it is first needed.
"""
from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path

import llm

store_rules = llm._load_script("attachment_store")
words = llm._load_script("file_words")              # "make me a csv I can take with me"
Refused = store_rules.Refused

MADE: list[dict] = []                               # this session's, newest last: {"id", "name", "kind", "size", "path"}
MAX_LISTED = 50


def store():
    root = os.environ.get("CERYS_CACHE_DIR")
    return store_rules.Store((Path(root).expanduser() if root else Path.home() / ".cache" / "cerys") / "attachments", named=True)


def _secret(name: str) -> bool:
    import safety
    return safety.Safety.is_sensitive(Path(name))


def make(name: str, content: str) -> dict:
    s = store()
    meta = s.save(store_rules.clean_name(name, _secret), content)
    meta["path"] = str(s.path(meta["id"]))
    MADE.append(meta)
    del MADE[:-MAX_LISTED]
    return meta


def find(ident: str) -> Path:
    path = store().path(ident)
    if path is None:
        raise Refused("that file isn't kept any more")
    return path


def downloads() -> Path:
    """Their downloads folder, as the desktop knows it (user-dirs.dirs), else their home folder."""
    home = Path.home()
    try:
        conf = Path(os.environ.get("XDG_CONFIG_HOME") or home / ".config") / "user-dirs.dirs"
        m = re.search(r'^XDG_DOWNLOAD_DIR="(.+)"$', conf.read_text(encoding="utf-8"), re.M)
        if m and (folder := Path(m[1].replace("$HOME", str(home)))).is_dir():
            return folder
    except OSError:
        pass
    return home / "Downloads" if (home / "Downloads").is_dir() else home


def save(ident: str, folder: str = "") -> Path:
    """A copy in their downloads folder, or in one they name. Never over another file."""
    source = find(ident)
    target = Path(folder).expanduser() if folder else downloads()
    if not target.is_dir():
        raise Refused(f"there is no folder {target}")
    return store_rules.copy_to(source, target, source.name)


def open_folder(ident: str) -> None:
    subprocess.Popen(["xdg-open", str(find(ident).parent)], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
