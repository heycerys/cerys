"""SQLite persistence: conversations, messages, tool audit log, latency timings."""
import contextvars
import json
import os
import sqlite3
import threading
import time

from . import attachments, images
from .config import DATA_DIR, PRIVACY

DB_PATH = DATA_DIR / "assistant.db"
_conn = sqlite3.connect(DB_PATH, check_same_thread=False)
_conn.row_factory = sqlite3.Row
_lock = threading.Lock()

with _lock:
    _conn.executescript(
        """
        PRAGMA journal_mode=WAL;
        PRAGMA secure_delete=ON;
        CREATE TABLE IF NOT EXISTS conversations (
            id INTEGER PRIMARY KEY, title TEXT, created REAL, updated REAL);
        CREATE TABLE IF NOT EXISTS messages (
            id INTEGER PRIMARY KEY, conversation_id INTEGER NOT NULL, role TEXT NOT NULL,
            content TEXT, tool_calls TEXT, tool_call_id TEXT, name TEXT, created REAL);
        CREATE INDEX IF NOT EXISTS messages_conv ON messages(conversation_id, id);
        CREATE TABLE IF NOT EXISTS tool_log (
            id INTEGER PRIMARY KEY, ts REAL, conversation_id INTEGER, tool TEXT,
            args TEXT, ok INTEGER, summary TEXT, ms INTEGER);
        CREATE TABLE IF NOT EXISTS timings (
            id INTEGER PRIMARY KEY, ts REAL, kind TEXT, data TEXT);
        CREATE TABLE IF NOT EXISTS reminders (
            id INTEGER PRIMARY KEY, created REAL, due REAL, text TEXT NOT NULL,
            kind TEXT DEFAULT 'reminder', notified_at REAL, conversation_id INTEGER);
        CREATE INDEX IF NOT EXISTS reminders_due ON reminders(due, notified_at);
        CREATE TABLE IF NOT EXISTS push_subscriptions (
            id INTEGER PRIMARY KEY, endpoint TEXT UNIQUE NOT NULL, p256dh TEXT NOT NULL,
            auth TEXT NOT NULL, created REAL);
        CREATE TABLE IF NOT EXISTS pending_actions (
            id INTEGER PRIMARY KEY, created REAL, tool TEXT, args TEXT,
            conversation_id INTEGER, status TEXT DEFAULT 'pending');
        CREATE TABLE IF NOT EXISTS jobs (
            id INTEGER PRIMARY KEY, created REAL, started REAL, ended REAL,
            project TEXT, agent TEXT, prompt TEXT, status TEXT, pid INTEGER,
            unit TEXT, log_path TEXT, branch TEXT, worktree TEXT, exit_code INTEGER,
            conversation_id INTEGER, direct INTEGER NOT NULL DEFAULT 0);
        """
    )

    # Columns added after the first release. ALTER TABLE cannot add several at once.
    _message_cols = {r[1] for r in _conn.execute("PRAGMA table_info(messages)")}
    for _name, _ddl in (("image", "TEXT"),
                        ("partial", "INTEGER NOT NULL DEFAULT 0"),
                        ("location", "TEXT"),
                        ("voice", "INTEGER NOT NULL DEFAULT 0"),
                        ("attachment", "TEXT"),             # a file she made: {"id", "name", "kind", "size"}
                        # "telegram": what went through Telegram. Only these are shown to her again when they write from there.
                        ("via", "TEXT NOT NULL DEFAULT ''")):
        if _name not in _message_cols:
            _conn.execute(f"ALTER TABLE messages ADD COLUMN {_name} {_ddl}")
    # Which model outside this computer a conversation was started for ("" = a model on this computer; llm.py checks it).
    if "api" not in {r[1] for r in _conn.execute("PRAGMA table_info(conversations)")}:
        _conn.execute("ALTER TABLE conversations ADD COLUMN api TEXT NOT NULL DEFAULT ''")
    # "telegram": their chat with her there (server/telegram.py). Never the conversation the app or the Brain opens by itself.
    if "channel" not in {r[1] for r in _conn.execute("PRAGMA table_info(conversations)")}:
        _conn.execute("ALTER TABLE conversations ADD COLUMN channel TEXT NOT NULL DEFAULT ''")
    _job_cols = {r[1] for r in _conn.execute("PRAGMA table_info(jobs)")}
    if "direct" not in _job_cols:
        _conn.execute("ALTER TABLE jobs ADD COLUMN direct INTEGER NOT NULL DEFAULT 0")
    _conn.commit()

# Owner-only, even when started outside the service (whose UMask=0077 already does this).
for _suffix in ("", "-wal", "-shm"):
    if os.path.exists(f"{DB_PATH}{_suffix}"):
        os.chmod(f"{DB_PATH}{_suffix}", 0o600)


class _Rows:
    """What a query gave, read completely while the lock was held. Handing out the cursor itself let two threads share one statement: under
    load a row then came back empty or as somebody else's (scripts/test_attachments.py asks from several threads at once)."""
    __slots__ = ("rows", "lastrowid", "rowcount")

    def __init__(self, cur):
        self.rows, self.lastrowid, self.rowcount = cur.fetchall(), cur.lastrowid, cur.rowcount

    def fetchone(self):
        return self.rows[0] if self.rows else None

    def fetchall(self):
        return self.rows

    def __iter__(self):
        return iter(self.rows)


def _q(sql, args=()):
    with _lock:
        out = _Rows(_conn.execute(sql, args))
        _conn.commit()
        return out


# The ids of the messages one answer adds, for the caller that has to know which they were (llm.py, Telegram).
added: contextvars.ContextVar[list | None] = contextvars.ContextVar("added", default=None)


def new_conversation(title: str = "New conversation", channel: str = "") -> int:
    now = time.time()
    return _q("INSERT INTO conversations(title, created, updated, channel) VALUES (?,?,?,?)", (title, now, now, channel)).lastrowid


def conversation_channel(cid: int) -> str:
    row = _q("SELECT channel FROM conversations WHERE id=?", (cid,)).fetchone()
    return row["channel"] if row else ""


def mark_via(mids: list[int], via: str) -> None:
    for mid in mids:
        _q("UPDATE messages SET via=? WHERE id=?", (via, mid))


def conversation_exists(cid: int) -> bool:
    return _q("SELECT 1 FROM conversations WHERE id=?", (cid,)).fetchone() is not None


def conversation_api(cid: int) -> str:
    row = _q("SELECT api FROM conversations WHERE id=?", (cid,)).fetchone()
    return row["api"] if row else ""


def set_conversation_api(cid: int, api: str) -> None:
    _q("UPDATE conversations SET api=? WHERE id=?", (api, cid))


def has_messages(cid: int) -> bool:
    return _q("SELECT 1 FROM messages WHERE conversation_id=? LIMIT 1", (cid,)).fetchone() is not None


def latest_conversation() -> int:
    row = _q("SELECT id FROM conversations WHERE channel='' ORDER BY updated DESC LIMIT 1").fetchone()
    return row["id"] if row else new_conversation()


def list_conversations(limit: int = 50):
    rows = _q("SELECT id, title, updated, channel FROM conversations ORDER BY updated DESC LIMIT ?", (limit,))
    return [dict(r) for r in rows]


def set_title_if_new(cid: int, text: str) -> None:
    title = " ".join(text.split())[:60] or "Conversation"
    _q("UPDATE conversations SET title=? WHERE id=? AND title='New conversation'", (title, cid))


def add_message(cid: int, role: str, content: str | None = None, tool_calls=None,
                tool_call_id: str | None = None, name: str | None = None, image: str | None = None,
                partial: bool = False, location: str | None = None, voice: bool = False,
                attachment: dict | None = None, via: str = "") -> int:
    now = time.time()
    with _lock:
        # A reply or tool result that finishes after its conversation was deleted (or after
        # "Forget everything") must not quietly write the text back into the database.
        if not _conn.execute("SELECT 1 FROM conversations WHERE id=?", (cid,)).fetchone():
            return 0
        mid = _conn.execute(
            "INSERT INTO messages(conversation_id, role, content, tool_calls, tool_call_id, name, created,"
            " image, partial, location, voice, attachment, via) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (cid, role, content, json.dumps(tool_calls) if tool_calls else None, tool_call_id, name, now, image,
             int(partial), location, int(bool(voice)), json.dumps(attachment) if attachment else None, via),
        ).lastrowid
        _conn.execute("UPDATE conversations SET updated=? WHERE id=?", (now, cid))
        _conn.commit()
        if (mine := added.get()) is not None:
            mine.append(mid)
        return mid


# What she thought before each reply, by message id. Her engine puts a reply's thinking back into the conversation, and finds it
# by the reply's words and the end of the message before it: with two that look the same ("Done." twice, the same page opened
# twice) the older one got the newer one's thinking, and then she read the whole conversation again (11 s with Glimmer, 2026-12-30).
# So it is sent along with its own reply. In memory only, never in the database, and gone with its message.
MAX_THOUGHTS, MAX_THOUGHT_CHARS = 400, 8000
_thoughts: dict[int, tuple[int, str]] = {}


def keep_thought(cid: int, mid: int, text: str) -> None:
    with _lock:
        _thoughts.pop(mid, None)
        if mid and text and len(text) <= MAX_THOUGHT_CHARS:
            _thoughts[mid] = (cid, text)
            while len(_thoughts) > MAX_THOUGHTS:
                del _thoughts[next(iter(_thoughts))]


def thoughts(cid: int) -> dict[int, str]:
    with _lock:
        return {mid: text for mid, (c, text) in _thoughts.items() if c == cid}


def _drop_thoughts(gone) -> None:
    """Called with the lock held. `gone(cid, mid)`: is that message deleted?"""
    for mid in [m for m, (c, _text) in _thoughts.items() if gone(c, m)]:
        del _thoughts[mid]


def take_back(cid: int) -> dict | None:
    """Removes her last answer (everything after their last message, with its pictures and files), so that it can be given again. Their message."""
    with _lock:
        last = _conn.execute("SELECT * FROM messages WHERE conversation_id=? AND role='user' ORDER BY id DESC LIMIT 1", (cid,)).fetchone()
        if last is None:
            return None
        args = (cid, last["id"])
        photos, files = _images_of("conversation_id=? AND id>?", args), _files_of("conversation_id=? AND id>?", args)
        _conn.execute("DELETE FROM messages WHERE conversation_id=? AND id>?", args)
        _drop_thoughts(lambda c, mid: c == cid and mid > last["id"])
        _conn.execute("UPDATE pending_actions SET status='cancelled' WHERE conversation_id=? AND status='pending'", (cid,))     # it waited for a yes to that answer
        _conn.commit()
    images.delete(photos)
    attachments.STORE.delete(files)
    return dict(last)


def search(words: str, limit: int = 20) -> list[dict]:
    """Conversations with a message that has all these words, the newest first, each with the place where they are. Only looks; keeps nothing."""
    parts = [w for w in words.split() if w][:8]
    if not parts:
        return []
    like = " AND ".join("m.content LIKE ? ESCAPE '\\'" for _ in parts)
    args = ["%" + w.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for w in parts]
    rows = _q("SELECT m.conversation_id AS id, c.title, c.updated, m.role, m.content FROM messages m JOIN conversations c ON c.id=m.conversation_id "
              f"WHERE m.role IN ('user','assistant') AND {like} ORDER BY m.id DESC LIMIT 400", args)
    out: dict[int, dict] = {}
    for r in rows:
        if r["id"] in out or len(out) >= limit:
            continue
        text = " ".join(r["content"].split())
        at = max(0, text.lower().find(parts[0].lower()) - 30)
        out[r["id"]] = {"id": r["id"], "title": r["title"], "updated": r["updated"], "who": "you" if r["role"] == "user" else "cerys",
                        "text": ("…" if at else "") + text[at:at + 110] + ("…" if len(text) > at + 110 else "")}
    return list(out.values())


def last_message_id(cid: int) -> int | None:
    row = _q("SELECT MAX(id) FROM messages WHERE conversation_id=?", (cid,)).fetchone()
    return row[0] if row else None


def referenced_images() -> set[str]:
    return {r[0] for r in _q("SELECT image FROM messages WHERE image IS NOT NULL")}


def _images_of(where: str, args=()) -> list[str]:
    """Photo names of the messages matching `where` (call with _lock held)."""
    return [r[0] for r in _conn.execute(f"SELECT image FROM messages WHERE image IS NOT NULL AND ({where})", args)]


def _files_of(where: str, args=()) -> list[str]:
    """Ids of the files made in the messages matching `where` (call with _lock held)."""
    return [r[0] for r in _conn.execute(f"SELECT json_extract(attachment, '$.id') FROM messages WHERE attachment IS NOT NULL AND ({where})", args)]


def referenced_attachments() -> set[str]:
    with _lock:
        return set(_files_of("1"))


def get_attachment(ident: str) -> dict | None:
    row = _q("SELECT attachment FROM messages WHERE attachment IS NOT NULL AND json_extract(attachment, '$.id')=?", (ident,)).fetchone()
    return json.loads(row["attachment"]) if row else None


def get_messages(cid: int):
    rows = _q("SELECT * FROM messages WHERE conversation_id=? ORDER BY id", (cid,)).fetchall()
    out = []
    for r in rows:
        m = dict(r)
        m["tool_calls"] = json.loads(m["tool_calls"]) if m["tool_calls"] else None
        out.append(m)
    return out


# Arguments that carry note/file text. The audit log records which tool touched what (paths,
# titles, URLs, queries), never the contents, which stay only in the note/file and the conversation.
_CONTENT_ARGS = {"content", "text", "prompt", "latitude", "longitude", "body", "message",
                 "description", "files", "keys"}   # keys: press_keys can carry words to type


def _log_args(args) -> str:
    if not isinstance(args, dict):  # the model sent something other than a JSON object
        return json.dumps({"invalid_arguments": type(args).__name__})
    out = {}
    for k, v in args.items():
        if k in _CONTENT_ARGS:
            out[k] = f"<{len(str(v))} characters>"
        else:
            out[k] = v if isinstance(v, (int, float, bool)) else str(v)[:200]
    return json.dumps(out)[:1000]


def log_tool(cid, tool, args, ok, summary, ms):
    with _lock:
        # Same race as add_message: don't recreate an audit row for a deleted conversation.
        if cid is not None and not _conn.execute("SELECT 1 FROM conversations WHERE id=?", (cid,)).fetchone():
            return
        _conn.execute("INSERT INTO tool_log(ts, conversation_id, tool, args, ok, summary, ms) VALUES (?,?,?,?,?,?,?)",
                      (time.time(), cid, tool, _log_args(args), int(ok), summary[:300], ms))
        _conn.commit()


def get_tool_log(limit: int = 100):
    return [dict(r) for r in _q("SELECT * FROM tool_log ORDER BY id DESC LIMIT ?", (limit,))]


def add_timing(kind: str, data: dict) -> None:
    _q("INSERT INTO timings(ts, kind, data) VALUES (?,?,?)", (time.time(), kind, json.dumps(data)))


def get_timings(limit: int = 50):
    rows = _q("SELECT * FROM timings ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [{"ts": r["ts"], "kind": r["kind"], **json.loads(r["data"])} for r in rows]


# ---------- reminders / timers / alarms ----------

def add_reminder(text: str, due: float, kind: str = "reminder", conversation_id: int | None = None) -> int:
    return _q("INSERT INTO reminders(created, due, text, kind, conversation_id) VALUES (?,?,?,?,?)",
              (time.time(), due, text, kind, conversation_id)).lastrowid


def get_reminder(rid: int) -> dict | None:
    row = _q("SELECT * FROM reminders WHERE id=?", (rid,)).fetchone()
    return dict(row) if row else None


def list_reminders(limit: int = 200) -> list[dict]:
    rows = _q("SELECT * FROM reminders WHERE notified_at IS NULL ORDER BY due, id LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def due_reminders(now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    rows = _q("SELECT * FROM reminders WHERE notified_at IS NULL AND due <= ? ORDER BY due, id",
              (now,)).fetchall()
    return [dict(r) for r in rows]


def mark_reminder_notified(rid: int, ts: float | None = None) -> None:
    _q("UPDATE reminders SET notified_at=? WHERE id=?", (time.time() if ts is None else ts, rid))


def delete_reminder(rid: int) -> bool:
    return _q("DELETE FROM reminders WHERE id=?", (rid,)).rowcount > 0


def count_reminders() -> int:
    return _q("SELECT COUNT(*) FROM reminders").fetchone()[0]


# ---------- Web Push subscriptions ----------

def add_push_subscription(endpoint: str, p256dh: str, auth: str) -> int:
    _q("INSERT INTO push_subscriptions(endpoint, p256dh, auth, created) VALUES (?,?,?,?)"
       " ON CONFLICT(endpoint) DO UPDATE SET p256dh=excluded.p256dh, auth=excluded.auth",
       (endpoint, p256dh, auth, time.time()))
    return _q("SELECT id FROM push_subscriptions WHERE endpoint=?", (endpoint,)).fetchone()["id"]


def list_push_subscriptions() -> list[dict]:
    return [dict(r) for r in _q("SELECT * FROM push_subscriptions ORDER BY id").fetchall()]


def delete_push_subscription(endpoint: str) -> int:
    return _q("DELETE FROM push_subscriptions WHERE endpoint=?", (endpoint,)).rowcount


def delete_all_push_subscriptions() -> int:
    return _q("DELETE FROM push_subscriptions").rowcount


# ---------- pending actions (a phone tap is required before they run) ----------

MAX_PENDING = 20_000        # characters of a waiting action. Never cut: a tap has to run exactly what the card showed


def add_pending(tool: str, args: dict, conversation_id: int | None) -> int:
    """ValueError when it is too long to wait for a tap."""
    text = json.dumps(args)
    if len(text) > MAX_PENDING:
        raise ValueError("that is too long to wait for a confirmation tap; do it in smaller steps")
    return _q("INSERT INTO pending_actions(created, tool, args, conversation_id) VALUES (?,?,?,?)",
              (time.time(), tool, text, conversation_id)).lastrowid


def get_pending(pid: int) -> dict | None:
    row = _q("SELECT * FROM pending_actions WHERE id=?", (pid,)).fetchone()
    return dict(row) if row else None


def list_pending(status: str = "pending", limit: int = 50) -> list[dict]:
    rows = _q("SELECT * FROM pending_actions WHERE status=? ORDER BY id DESC LIMIT ?", (status, limit)).fetchall()
    return [dict(r) for r in rows]


def resolve_pending(pid: int, status: str) -> bool:
    return _q("UPDATE pending_actions SET status=? WHERE id=? AND status='pending'", (status, pid)).rowcount > 0


def expire_pending(cutoff: float) -> int:
    """Mark waiting actions older than `cutoff` as expired so they disappear from every list."""
    return _q("UPDATE pending_actions SET status='expired' WHERE status='pending' AND created < ?", (cutoff,)).rowcount


def claim_pending(pid: int) -> bool:
    """The first tap gets it (True), and only that one runs it. Then finish_pending."""
    return resolve_pending(pid, "running")


def finish_pending(pid: int, status: str) -> None:
    _q("UPDATE pending_actions SET status=? WHERE id=? AND status='running'", (status, pid))


# ---------- Coding jobs ----------

_JOB_FIELDS = {"started", "ended", "status", "pid", "unit", "log_path", "branch", "worktree",
               "exit_code", "direct"}


def add_job(project: str, agent: str, prompt: str, conversation_id: int | None,
            direct: bool = False) -> int:
    return _q("INSERT INTO jobs(created, project, agent, prompt, status, conversation_id, direct)"
              " VALUES (?,?,?,?,?,?,?)",
              (time.time(), project, agent, prompt, "starting", conversation_id, int(direct))).lastrowid


def update_job(jid: int, **fields) -> None:
    fields = {k: v for k, v in fields.items() if k in _JOB_FIELDS}
    if not fields:
        return
    sets = ", ".join(f"{k}=?" for k in fields)
    _q(f"UPDATE jobs SET {sets} WHERE id=?", (*fields.values(), jid))


def get_job(jid: int) -> dict | None:
    row = _q("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    return dict(row) if row else None


def list_jobs(limit: int = 50) -> list[dict]:
    return [dict(r) for r in _q("SELECT * FROM jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]


def running_jobs() -> list[dict]:
    return [dict(r) for r in _q("SELECT * FROM jobs WHERE status IN ('starting','running') ORDER BY id").fetchall()]


def delete_job(jid: int) -> bool:
    return _q("DELETE FROM jobs WHERE id=?", (jid,)).rowcount > 0


def count_jobs() -> int:
    return _q("SELECT COUNT(*) FROM jobs").fetchone()[0]


# ---------- deleting (from the app) ----------

def delete_conversation(cid: int) -> bool:
    """Delete one conversation, its messages, photos and tool log entries. False if it didn't exist."""
    with _lock:
        photos, files = _images_of("conversation_id=?", (cid,)), _files_of("conversation_id=?", (cid,))
        existed = _conn.execute("DELETE FROM conversations WHERE id=?", (cid,)).rowcount > 0
        _conn.execute("DELETE FROM messages WHERE conversation_id=?", (cid,))
        _drop_thoughts(lambda c, _mid: c == cid)
        _conn.execute("DELETE FROM tool_log WHERE conversation_id=?", (cid,))
        _conn.execute("DELETE FROM reminders WHERE conversation_id=?", (cid,))
        _conn.execute("DELETE FROM pending_actions WHERE conversation_id=?", (cid,))
        _conn.commit()
        _conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")   # secure_delete zeroed it; now empty the WAL too
    images.delete(photos)
    attachments.STORE.delete(files)
    return existed


def forget_everything() -> dict:
    """Delete every conversation, message, photo, tool log entry and timing, then rebuild the file."""
    with _lock:
        counts = {t: _conn.execute(f"DELETE FROM {t}").rowcount
                  for t in ("conversations", "messages", "tool_log", "timings", "reminders",
                            "pending_actions", "jobs", "push_subscriptions")}
        _thoughts.clear()
        _conn.commit()
        _conn.execute("VACUUM")
        _conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    counts["images"] = images.delete_all()
    counts["attachments"] = attachments.STORE.delete(attachments.STORE.everything())
    return counts


# ---------- retention (settings.toml [privacy]) ----------

def prune(now: float | None = None, vacuum: bool = False) -> dict:
    """Delete conversations, tool log rows and timings past their retention period or over their cap.

    secure_delete overwrites deleted text inside the database file, and the WAL checkpoint empties the
    write-ahead log, so deleted conversations don't linger in either file. vacuum=True also rebuilds
    the file once, wiping free pages left over from before secure_delete was on.
    """
    P = PRIVACY
    now = time.time() if now is None else now
    day = 86400
    counts = {}
    with _lock:
        c = _conn
        stale = set()
        if P["conversation_days"] > 0:
            stale |= {r[0] for r in c.execute(
                "SELECT id FROM conversations WHERE updated < ?", (now - P["conversation_days"] * day,))}
        stale |= {r[0] for r in c.execute(
            "SELECT id FROM conversations ORDER BY updated DESC, id DESC LIMIT -1 OFFSET ?",
            (P["max_conversations"],))}
        photos, files = [], []
        for cid in stale:
            photos += _images_of("conversation_id=?", (cid,))
            files += _files_of("conversation_id=?", (cid,))
            c.execute("DELETE FROM messages WHERE conversation_id=?", (cid,))
            c.execute("DELETE FROM conversations WHERE id=?", (cid,))
        _drop_thoughts(lambda c, _mid: c in stale)
        counts["conversations"] = len(stale)
        photos += _images_of("conversation_id NOT IN (SELECT id FROM conversations)")
        files += _files_of("conversation_id NOT IN (SELECT id FROM conversations)")
        counts["orphan_messages"] = c.execute(
            "DELETE FROM messages WHERE conversation_id NOT IN (SELECT id FROM conversations)").rowcount
        counts["orphan_tool_log"] = c.execute(
            "DELETE FROM tool_log WHERE conversation_id IS NOT NULL"
            " AND conversation_id NOT IN (SELECT id FROM conversations)").rowcount
        counts["orphan_reminders"] = c.execute(
            "DELETE FROM reminders WHERE conversation_id IS NOT NULL"
            " AND conversation_id NOT IN (SELECT id FROM conversations)").rowcount
        counts["orphan_pending"] = c.execute(
            "DELETE FROM pending_actions WHERE conversation_id IS NOT NULL"
            " AND conversation_id NOT IN (SELECT id FROM conversations)").rowcount
        for table, days_key, cap_key in (("tool_log", "tool_log_days", "max_tool_log_rows"),
                                         ("timings", "timings_days", "max_timing_rows")):
            n = 0
            if P[days_key] > 0:
                n += c.execute(f"DELETE FROM {table} WHERE ts < ?", (now - P[days_key] * day,)).rowcount
            n += c.execute(f"DELETE FROM {table} WHERE id NOT IN "
                           f"(SELECT id FROM {table} ORDER BY id DESC LIMIT ?)", (P[cap_key],)).rowcount
            counts[table] = n
        n = 0
        if P["reminder_days"] > 0:
            n += c.execute("DELETE FROM reminders WHERE due < ?",
                           (now - P["reminder_days"] * day,)).rowcount
        n += c.execute("DELETE FROM reminders WHERE id NOT IN "
                       "(SELECT id FROM reminders ORDER BY created DESC LIMIT ?)",
                       (P["max_reminders"],)).rowcount
        counts["reminders"] = n
        counts["pending_actions"] = c.execute(
            "DELETE FROM pending_actions WHERE created < ?",
            (now - P["pending_hours"] * 3600,)).rowcount
        n = 0
        if P["job_days"] > 0:
            n += c.execute("DELETE FROM jobs WHERE ended IS NOT NULL AND ended < ?",
                           (now - P["job_days"] * day,)).rowcount
        n += c.execute("DELETE FROM jobs WHERE status NOT IN ('starting','running') AND id NOT IN "
                       "(SELECT id FROM jobs WHERE status NOT IN ('starting','running')"
                       " ORDER BY id DESC LIMIT ?)", (P["max_jobs"],)).rowcount
        counts["jobs"] = n
        c.commit()
        if vacuum and c.execute("PRAGMA freelist_count").fetchone()[0] > 0:
            c.execute("VACUUM")
            counts["vacuumed"] = 1
        if any(counts.values()):
            c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    counts["images"] = images.delete(photos)
    counts["attachments"] = attachments.STORE.delete(files)
    return counts
