"""Automatic cleanup of what the assistant keeps (settings.toml [privacy]).

Runs when the service starts and then every hour:
- conversations, tool log and timings past their retention period or over their caps (db.prune)
- old versions of overwritten notes/files in workspace/.history: past backup_days, beyond the
  newest backup_versions per file, or of a file whose name is on the exclusion list
- photos and files she made that no message refers to any more (data/images/, data/attachments/)
- phone ↔ desktop Cerys messages in the local peer mailbox (expired/over-cap; Forget everything
  removes the phone's own messages)
- her engine's log (token counts and timings, never text): trimmed to its newest part once over engine_log_max_mb
- the desk's cache (desk/, the desktop side of the brain): saved conversations and files she made past conversation_days, task state
  past job_days, prompt history trimmed to its newest part, and every other store of the Repls (DESK_STORES: undo copies, command output,
  web searches and pages, pictures...) past its own age; Forget everything removes all of them
A *_days value of 0 keeps things for ever, here too.
Photos and files of deleted conversations go with them (db.prune / delete_conversation / forget_everything).
"""
import logging
import os
import re
import shutil
import time
from collections import defaultdict
from pathlib import Path

from . import attachments, db, hands, images, jobs, mailbox, peer_reply, scheduled
from .config import DATA_DIR, HISTORY_DIR, PRIVACY, is_excluded

log = logging.getLogger("assistant.retention")
_STAMP = re.compile(r"^(?P<name>.+)\.(?P<stamp>\d{8}-\d{6})$")   # e.g. groceries.md.20261210-153200


def prune_backups(now: float | None = None) -> int:
    now = time.time() if now is None else now
    max_age = PRIVACY["backup_days"] * 86400
    keep = max(1, PRIVACY["backup_versions"])
    removed = 0
    groups: dict[tuple[str, str], list[tuple[float, Path]]] = defaultdict(list)
    for dirpath, _dirs, filenames in os.walk(HISTORY_DIR, followlinks=False):
        for fn in filenames:
            m = _STAMP.match(fn)
            if not m:
                continue  # not a backup this code made: leave it alone
            try:
                ts = time.mktime(time.strptime(m["stamp"], "%Y%m%d-%H%M%S"))
            except ValueError:
                continue
            groups[(dirpath, m["name"])].append((ts, Path(dirpath, fn)))
    for (_dir, name), versions in groups.items():
        versions.sort(reverse=True)  # newest first
        for i, (ts, path) in enumerate(versions):
            if is_excluded(name) or i >= keep or (max_age > 0 and now - ts > max_age):
                path.unlink(missing_ok=True)
                removed += 1
    # Drop folders left empty (never HISTORY_DIR itself).
    for dirpath, _dirs, _files in os.walk(HISTORY_DIR, topdown=False, followlinks=False):
        if Path(dirpath) != HISTORY_DIR:
            try:
                os.rmdir(dirpath)
            except OSError:
                pass  # not empty
    return removed


def forget_backups() -> int:
    """Delete every old version in workspace/.history (the notes and files themselves stay)."""
    removed = sum(len(files) for _d, _s, files in os.walk(HISTORY_DIR, followlinks=False))
    for entry in HISTORY_DIR.iterdir():
        if entry.is_dir() and not entry.is_symlink():
            shutil.rmtree(entry)
        else:
            entry.unlink()
    return removed


def engine_log_path() -> Path | None:
    """Set by cerys.service (CERYS_ENGINE_LOG). Only the service has it, so test runs never touch the real log."""
    p = os.environ.get("CERYS_ENGINE_LOG", "").strip()
    return Path(p) if p else None


def engine_logs() -> list[Path]:
    """The log of the engine she runs, and those of her other copies beside it (engines/<copy>/state/engine.log): she may not have used
    one of them for months, and its log is kept no longer for that."""
    now = engine_log_path()
    if now is None:
        return []
    beside = now.parent.parent.parent.glob(f"*/{now.parent.name}/{now.name}") if now.parent.name == "state" else []
    return sorted({p.resolve() for p in [now, *beside]})


def trim_engine_log(max_mb: float | None = None, path: Path | None = None) -> int:
    """Keep her engine's log small. Strata never trims it; the engine writes with O_APPEND, so shortening the file in
    place is safe while it runs (its next line lands at the new end). Returns the bytes removed. Without `path`: every copy's log."""
    if path is None:
        return sum(trim_engine_log(max_mb, p) for p in engine_logs())
    limit = int((PRIVACY.get("engine_log_max_mb", 5) if max_mb is None else max_mb) * 2**20)
    try:
        size = path.stat().st_size
    except OSError:
        return 0
    if size <= limit:
        return 0
    keep = limit // 4
    with open(path, "r+b") as f:
        f.seek(size - keep)
        tail = f.read()
        nl = tail.find(b"\n")
        tail = tail[nl + 1:] if nl >= 0 else tail          # start at a whole line
        f.seek(0)
        f.write(tail)
        f.truncate(len(tail))
    return size - len(tail)


def desk_cache_dir() -> Path | None:
    """Set by cerys.service (CERYS_DESK_CACHE = ~/.cache/cerys). Only the service has it, so test
    runs never touch the real cache."""
    p = os.environ.get("CERYS_DESK_CACHE", "").strip()
    return Path(p) if p else None


DESK_HISTORY_MAX = 512 * 1024


def _trim_history(path: Path, limit: int = DESK_HISTORY_MAX) -> int:
    """prompt_toolkit's FileHistory: entries start with a "# <time>" line. Keep the newest whole entries."""
    size = path.stat().st_size
    if size <= limit:
        return 0
    data = path.read_bytes()[-limit:]
    i = data.find(b"\n# ")
    keep = data[i + 1:] if i >= 0 else b""
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(keep)
    os.replace(tmp, path)
    return size - len(keep)


def _desk_files(cache: Path) -> attachments.rules.Store:
    return attachments.rules.Store(cache / "attachments", named=True)


# Everything else the Repls keep in their cache, by folder: which [privacy] setting says how long. A new store of the desk belongs in this list;
# scripts/test_privacy.py looks for ones that are missing. Not here, because they aren't records of what they did: the voice models, reference clips,
# and worktrees/ (their own work in progress).
DESK_STORES = {"checkpoints": "backup_days", "shell": "tool_log_days", "web": "tool_log_days", "images": "tool_log_days", "desktop": "tool_log_days",
               "delivery": "tool_log_days", "outbox": "conversation_days", "chromadb": "conversation_days", "sandbox": "tool_log_days"}
BUILD_CACHES_MAX = 10 * 1024 ** 3            # sandbox/: the build caches of her commands (scripts/sandbox.py), all of them together
WHOLE = ("checkpoints", "chromadb")          # an index and what it points at: a folder goes when nothing in it is recent
_SAVED_CHAT = re.compile(rb'^\s*(?:\{\s*"conversation"\s*:|\[\s*\{\s*"role"\s*:)')


def _saved_chats(cache: Path) -> list[Path]:
    """Conversations saved with /save, also under a name of the owner's own."""
    found = []
    for f in cache.iterdir():
        try:
            if f.is_symlink() or not f.is_file():
                continue
            if f.match("conversation_*.json"):
                found.append(f)
            elif not f.name.startswith(("taskstate_", "prompt_history")):
                with open(f, "rb") as fh:
                    if _SAVED_CHAT.match(fh.read(4096)):
                        found.append(f)
        except OSError:
            continue
    return found


def _files_in(folder: Path) -> list[Path]:
    return [Path(at, f) for at, _dirs, files in os.walk(folder, followlinks=False) for f in files]


def _rmtree(folder: Path) -> None:
    """Also what a program made read-only (Go does that with its module cache)."""
    for at, dirs, _files in os.walk(folder, followlinks=False):
        for d in (at, *(os.path.join(at, d) for d in dirs)):
            if not os.path.islink(d):
                try:
                    os.chmod(d, 0o700)
                except OSError:
                    pass
    shutil.rmtree(folder, ignore_errors=True)


def _prune_build_caches(folder: Path, cutoff: float) -> int:
    """Each tool's cache as a whole: gone when nothing was added since the cutoff, and the longest unused first while all are over the cap."""
    rows = []
    for part in [p for top in (folder / "cache", folder) if top.is_dir() and not top.is_symlink() for p in top.iterdir() if p.is_dir() and not p.is_symlink() and p.name != "cache"]:
        size = count = newest = 0
        for f in _files_in(part):
            try:
                st = f.lstat()
            except OSError:
                continue
            size, count, newest = size + st.st_blocks * 512, count + 1, max(newest, st.st_ctime)
        rows.append((newest, size, count, part))
    total, removed = sum(r[1] for r in rows), 0
    for newest, size, count, part in sorted(rows, key=lambda r: r[0]):
        if count and (newest < cutoff or total > BUILD_CACHES_MAX):
            _rmtree(part)
            total, removed = total - size, removed + count
    return removed


def _prune_store(folder: Path, name: str, cutoff: float) -> int:
    if folder.is_symlink() or not folder.is_dir():
        return 0
    if name == "sandbox":
        return _prune_build_caches(folder, cutoff)
    removed = 0
    if name in WHOLE:
        for part in [p for p in folder.iterdir() if p.is_dir() and not p.is_symlink()] if name == "checkpoints" else [folder]:
            files = _files_in(part)
            try:
                old = all(f.lstat().st_mtime < cutoff for f in files)
            except OSError:
                continue                     # it is being written right now
            if old:
                shutil.rmtree(part, ignore_errors=True)
                removed += len(files)
        return removed
    for f in _files_in(folder):
        try:
            if f.lstat().st_mtime < cutoff:
                f.unlink()
                removed += 1
        except OSError:
            pass
    return removed


def prune_desk(now: float | None = None, cache: Path | None = None) -> int:
    """What the Repls keep, past its retention (0 days: for ever); prompt history over its cap. Returns files removed or trimmed."""
    cache = cache or desk_cache_dir()
    if not cache or not cache.is_dir():
        return 0
    now = now or time.time()
    removed = 0
    for files, days in ((_saved_chats(cache), PRIVACY["conversation_days"]), (cache.glob("taskstate_*.json"), PRIVACY["job_days"])):
        for f in files if days > 0 else ():
            try:
                if now - f.stat().st_mtime > days * 86400:
                    f.unlink()
                    removed += 1
            except OSError:
                pass
    for name, setting in DESK_STORES.items():
        if PRIVACY[setting] > 0:
            removed += _prune_store(cache / name, name, now - PRIVACY[setting] * 86400)
    if PRIVACY["conversation_days"] > 0:             # files she made in a Repl for the owner to take along
        removed += _desk_files(cache).sweep(older_than_s=PRIVACY["conversation_days"] * 86400)
    for f in cache.glob("prompt_history*"):
        try:
            removed += 1 if _trim_history(f) else 0
        except OSError:
            pass
    return removed


def forget_desk(cache: Path | None = None) -> int:
    """Forget everything, desk side: saved conversations, task state, prompt history and all of DESK_STORES (not the models)."""
    cache = cache or desk_cache_dir()
    if not cache or not cache.is_dir():
        return 0
    removed = _desk_files(cache).delete(_desk_files(cache).everything())
    for f in [*_saved_chats(cache), *cache.glob("taskstate_*"), *cache.glob("prompt_history*")]:
        try:
            f.unlink()
            removed += 1
        except OSError:
            pass
    for name in DESK_STORES:
        folder = cache / name
        if folder.is_dir() and not folder.is_symlink():
            removed += len(_files_in(folder))
            _rmtree(folder)
    return removed


def prune_screenshots(now: float | None = None) -> int:
    """Drop local screenshots and remote-hands screenshot copies older than the tool-log retention."""
    if PRIVACY["tool_log_days"] <= 0:
        return 0                             # for ever; hands.py and hands_remote.py keep the newest 20
    now = time.time() if now is None else now
    cutoff = now - PRIVACY["tool_log_days"] * 86400
    removed = 0
    for sub, patterns in (("screenshots", ("shot-*.png",)), ("remote_shots", ("*-shot-*",))):
        d = DATA_DIR / sub
        if not d.is_dir() or d.is_symlink():
            continue
        for f in d.iterdir():
            try:
                if f.is_symlink() or not f.is_file() or not any(f.match(p) for p in patterns):
                    continue
                if f.stat().st_mtime < cutoff:
                    f.unlink()
                    removed += 1
            except OSError:
                continue
    return removed


def egress_dir() -> Path:
    override = os.environ.get("CERYS_APP_EGRESS_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    base = os.environ.get("XDG_STATE_HOME")
    root = Path(base).expanduser() if base else Path.home() / ".local" / "state"
    return root / "cerys-desktop" / "egress"


def prune_egress(now: float | None = None) -> int:
    """Drop network-log day files older than 30 days or beyond 60 files (same rule as shared/egress.py)."""
    directory = egress_dir()
    if not directory.is_dir() or directory.is_symlink():
        return 0
    now = time.time() if now is None else now
    cutoff = now - 30 * 86400
    rows: dict[str, list[tuple[float, Path]]] = {"jsonl": [], "missed": []}
    for path in directory.iterdir():
        try:
            if path.is_symlink() or not path.is_file():
                continue
            name = path.name
            if name.endswith(".jsonl") and len(name) == len("2026-01-01.jsonl"):
                kind, stamp = "jsonl", name[:10]
            elif name.endswith(".missed") and len(name) == len("2026-01-01.missed"):
                kind, stamp = "missed", name[:10]
            else:
                continue
            at = time.mktime(time.strptime(stamp, "%Y-%m-%d"))
        except (OSError, ValueError):
            continue
        rows[kind].append((at, path))
    removed = 0
    for items in rows.values():
        items.sort(key=lambda r: r[0], reverse=True)
        for index, (at, path) in enumerate(items):
            if index >= 60 or at < cutoff:
                try:
                    path.unlink()
                    removed += 1
                except OSError:
                    pass
    return removed


def forget_egress() -> int:
    directory = egress_dir()
    if not directory.is_dir() or directory.is_symlink():
        return 0
    removed = 0
    for path in directory.iterdir():
        try:
            if path.is_file() and not path.is_symlink() and (path.name.endswith(".jsonl") or path.name.endswith(".missed")):
                path.unlink()
                removed += 1
        except OSError:
            continue
    return removed


def forget_screenshots() -> int:
    removed = 0
    for sub in ("screenshots", "remote_shots"):
        d = DATA_DIR / sub
        if not d.is_dir() or d.is_symlink():
            continue
        for f in d.iterdir():
            try:
                if f.is_file() and not f.is_symlink():
                    f.unlink()
                    removed += 1
            except OSError:
                continue
    return removed


def forget_everything() -> dict:
    """The app's "Forget everything": conversations, tool log, timings, jobs, backups and screenshots."""
    removed_jobs = jobs.forget_all()
    counts = db.forget_everything()
    counts["jobs"] = counts.get("jobs", 0) + removed_jobs
    counts["backups"] = forget_backups()
    try:
        counts["peer_messages"] = mailbox.forget() if mailbox.enabled() else 0
    except mailbox.MailboxLocked:          # the rest still goes, and the app says these are left
        counts["peer_messages"] = 0
        counts["peer_messages_locked"] = 1
    counts["peer_reply_scratch"] = peer_reply.forget()
    counts["hands_audit"] = hands.forget_audit()
    counts["task_runs"] = scheduled.forget_runs()    # what scheduled tasks printed or answered; the tasks stay
    counts["screenshots"] = forget_screenshots()
    from . import telegram                          # it imports the tools, and they import this
    counts["telegram_paired"] = telegram.forget()    # who they are there; what Telegram itself keeps, only they can delete
    counts["egress"] = forget_egress()               # the desktop network log (hosts/purposes/timestamps)
    counts["engine_log_bytes"] = trim_engine_log(max_mb=0)
    counts["desk_cache"] = forget_desk()
    log.info("forget everything: removed %s", counts)
    return counts


def cleanup(now: float | None = None, vacuum: bool = False) -> dict:
    removed_jobs = jobs.cleanup_old(now)
    counts = db.prune(now, vacuum=vacuum)
    counts["jobs"] = counts.get("jobs", 0) + removed_jobs + jobs.sweep_orphans()
    counts["backups"] = prune_backups(now)
    counts["peer_messages"] = mailbox.prune() if mailbox.enabled() else 0
    counts["peer_reply_scratch"] = peer_reply.sweep(now)
    counts["unreferenced_images"] = images.sweep(db.referenced_images())
    counts["unreferenced_attachments"] = attachments.STORE.sweep(db.referenced_attachments())
    counts["hands_audit"] = hands.prune_audit(now)
    counts["egress"] = prune_egress(now)
    if PRIVACY["tool_log_days"] > 0:
        counts["task_runs"] = scheduled.forget_runs((time.time() if now is None else now) - PRIVACY["tool_log_days"] * 86400)
    counts["screenshots"] = prune_screenshots(now)
    counts["engine_log_bytes"] = trim_engine_log()
    counts["desk_cache"] = prune_desk(now)
    if any(counts.values()):
        log.info("cleanup removed %s", {k: v for k, v in counts.items() if v})
    return counts
