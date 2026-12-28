"""Privacy tests: owner-only permissions, the exclusion list, what the tool log keeps, retention
(conversations, tool log, timings, backups) and that deleted text is really gone from the DB files.

Runs in-process against throwaway folders (never the real DB or workspace, nothing on the network):
    .venv/bin/python scripts/test_privacy.py
"""
import asyncio
import json
import os
import shutil
import stat
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="assistant-privacy-"))
os.environ["ASSISTANT_DATA_DIR"] = str(TMP / "data")
os.environ["ASSISTANT_WORKSPACE"] = str(TMP / "workspace")
os.environ["XDG_STATE_HOME"] = str(TMP / "state")          # never Cerys Desktop's real state: its key, Planner or mailbox
os.environ["CERYS_CONFIG_DIR"] = str(TMP / "cerys")  # never the owner's slots, API models or their keys
os.environ["CERYS_APP_PEER_DIR"] = str(TMP / "peers")
os.umask(0o022)  # a normal shell umask: permissions must come from the code, not the unit's UMask=0077
(TMP / "data").mkdir(mode=0o755)  # a folder made earlier with loose permissions must be fixed

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# Her brain: peers are off in config/settings.toml (one brain needs no mailbox), but the mailbox and
# background-reply code stay for the transition bridge, so these suites switch them on for themselves.
from server import config as _config  # noqa: E402
_config.settings.setdefault("peers", {}).update({"enabled": True, "auto_reply": True})

from server import db, mailbox, retention  # noqa: E402
from server.config import DATA_DIR, FILES_DIR, HISTORY_DIR, NOTES_DIR, PRIVACY, WORKSPACE  # noqa: E402
from server.tools import ToolError, files, notes  # noqa: E402
from server import tools  # noqa: E402

results: list[bool] = []
DAY = 86400


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


def mode(p: Path) -> int:
    return stat.S_IMODE(os.lstat(p).st_mode)


def refused(fn, *a) -> bool:
    try:
        fn(*a)
        return False
    except ToolError as e:
        return "exclusion list" in str(e)


def raw_db_bytes() -> bytes:
    return b"".join(Path(f"{db.DB_PATH}{s}").read_bytes()
                    for s in ("", "-wal") if Path(f"{db.DB_PATH}{s}").exists())


def main() -> None:
    # ---------- permissions ----------
    check(str(DATA_DIR).startswith(str(TMP)) and str(WORKSPACE).startswith(str(TMP)),
          "tests run on throwaway folders, not the real data")
    for d in (DATA_DIR, WORKSPACE, NOTES_DIR, FILES_DIR, HISTORY_DIR):
        check(mode(d) == 0o700, f"folder {d.relative_to(TMP)} is 0700", oct(mode(d)))
    db.add_timing("test", {"x": 1})
    check(mode(db.DB_PATH) == 0o600, "database file is 0600", oct(mode(db.DB_PATH)))
    check(db._conn.execute("PRAGMA secure_delete").fetchone()[0] == 1, "secure_delete is on")

    files.write_file("todo.md", "one")
    files.write_file("todo.md", "two")  # overwrite → backup
    notes.save_note("groceries", "milk")
    backups = [p for p in HISTORY_DIR.rglob("*") if p.is_file()]
    check(mode(FILES_DIR / "todo.md") == 0o600, "written file is 0600", oct(mode(FILES_DIR / "todo.md")))
    check(mode(NOTES_DIR / "groceries.md") == 0o600, "saved note is 0600")
    check(len(backups) == 1 and mode(backups[0]) == 0o600, "backup of overwritten file is 0600")
    check(all(mode(p) == 0o700 for p in HISTORY_DIR.rglob("*") if p.is_dir()), "backup folders are 0700")

    # ---------- exclusion list ----------
    check(refused(files.write_file, ".env", "API_KEY=x"), "write .env refused")
    check(refused(files.write_file, "config/.env.local", "x"), "write nested .env.local refused")
    check(refused(files.write_file, "Server.KEY", "x"), "write *.key refused (any case)")
    check(refused(files.write_file, "my_secrets/list.txt", "x"), "folder named *secret* refused")
    check(refused(notes.save_note, "Bank passwords", "x"), "note titled 'passwords' refused")
    (FILES_DIR / "id_rsa").write_text("PRIVATE")
    check(refused(files.read_file, "id_rsa"), "read id_rsa refused (file placed by hand)")
    (NOTES_DIR / "api-secret.md").write_text("PRIVATE")
    check(refused(notes.read_note, "api secret"), "read note api-secret refused")
    os.symlink(FILES_DIR / "id_rsa", FILES_DIR / "harmless.txt")
    check(refused(files.read_file, "harmless.txt"), "symlink that leads to an excluded name refused")
    check(not (FILES_DIR / ".env").exists() and not (FILES_DIR / "my_secrets").exists(),
          "nothing was written for refused names")
    files.write_file("keyboard-shortcuts.md", "ok")
    check(files.read_file("keyboard-shortcuts.md") == "ok", "ordinary names still work (keyboard ≠ *.key)")

    # Excluded names must not leak to the model in a listing or an error message either.
    (FILES_DIR / ".env").write_text("PRIVATE")
    listing = files.list_files()
    check(".env" not in listing and "id_rsa" not in listing,
          "list_files hides excluded names", listing.replace("\n", " | ")[:200])
    notes_listing = notes.list_notes()
    check("api-secret" not in notes_listing, "list_notes hides excluded names", notes_listing[:200])
    try:
        notes.read_note("a title that does not exist")
        missing_error = ""
    except ToolError as e:
        missing_error = str(e)
    check("api-secret" not in missing_error, "a note-not-found error doesn't list excluded names", missing_error[:200])

    # ---------- what the tool log keeps ----------
    cid = db.new_conversation()
    marker = "TOPSECRETCONTENT-41af"
    asyncio.run(tools.run("write_file", {"path": "plan.md", "content": f"step one {marker}"}, cid))
    asyncio.run(tools.run("save_note", {"title": "ideas", "content": marker}, cid))
    rows = db.get_tool_log(2)
    check(all(marker not in r["args"] and marker not in r["summary"] for r in rows),
          "tool log never stores note/file contents")
    args = json.loads(rows[1]["args"])
    check(args.get("path") == "plan.md" and args.get("content", "").startswith("<"),
          "tool log keeps the path and only the content length", rows[1]["args"])
    asyncio.run(tools.run("read_file", {"path": "x" * 5000}, cid))
    check(len(db.get_tool_log(1)[0]["args"]) <= 1000, "tool log arguments are capped")
    asyncio.run(tools.run("set_reminder", {"text": marker, "when": "in 10 minutes"}, cid))
    row = db.get_tool_log(1)[0]
    check(marker not in row["args"] and marker not in row["summary"],
          "tool log never stores reminder text", row["args"])
    asyncio.run(tools.run("message_cerys", {"body": marker}, cid))
    row = db.get_tool_log(1)[0]
    check(marker not in row["args"] and marker not in row["summary"],
          "tool log never stores message bodies", row["args"])
    check(json.loads(row["args"]).get("body", "").startswith("<"),
          "tool log keeps only the message length", row["args"])
    asyncio.run(tools.run("start_new_project", {
        "name": "logtest", "path": str(TMP / "logtest"), "description": marker,
        "files": [f"{marker}.py"], "agent": "claude", "prompt": marker}, cid))
    row = db.get_tool_log(1)[0]
    check(marker not in row["args"] and marker not in row["summary"],
          "tool log never stores new-project details", row["args"])
    ok, _, _, _ = asyncio.run(tools.run("read_file", '["not", "an", "object"]', cid))
    check(not ok and "invalid_arguments" in db.get_tool_log(1)[0]["args"],
          "arguments that aren't a JSON object are refused and logged without crashing")

    # ---------- peer mailbox ----------
    root = mailbox.peer_root()
    msg = mailbox.send("phone message marker")
    check(mode(root) == 0o700 and mode(root / "inbox") == 0o700 and mode(root / "read") == 0o700,
          "peer mailbox folders are 0700")
    paths = sorted((root / "inbox").glob("*.json"))
    check(paths and all(mode(p) == 0o600 for p in paths), "peer messages are 0600")
    check(msg["from"] == mailbox.peer_name() and msg["to"] == mailbox.desktop_name(),
          "peer message uses the phone peer name and desktop recipient")
    old = mailbox.PeerMailbox().send(mailbox.desktop_name(), to=mailbox.peer_name(),
                                     topic="note", body="old peer reply")
    old_path = root / "inbox" / f"{old['id']}.json"
    data = json.loads(old_path.read_text())
    data["ts"] = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    old_path.write_text(json.dumps(data))
    retention.cleanup(time.time())
    check(not old_path.exists(), "peer messages older than max_age_days are pruned")
    scratch = DATA_DIR / "peer_reply" / "old"
    scratch.mkdir(parents=True)
    (scratch / "x").write_text("scratch")
    old_time = time.time() - 2 * 3600
    os.utime(scratch, (old_time, old_time))
    retention.cleanup(time.time())
    check(not scratch.exists(), "old peer-reply scratch dirs are swept")

    # ---------- retention: conversations ----------
    now = time.time()
    secret = "OLDCONVERSATIONTEXT-9c3e"  # check_private: ok (test fixture)
    old = db.new_conversation()
    db.add_message(old, "user", f"remember {secret} " + "padding " * 600)  # long: overflow pages too
    db.add_message(old, "assistant", f"ok {secret}")
    recent = db.new_conversation()
    db.add_message(recent, "user", "hello")
    db._conn.execute("UPDATE conversations SET updated=? WHERE id=?", (now - 100 * DAY, old))
    db._conn.commit()
    db._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")  # make sure the text reached the main file
    check(secret.encode() in raw_db_bytes(), "control: old text is in the DB file before cleanup")

    counts = retention.cleanup(now)
    check(not db.conversation_exists(old) and not db.get_messages(old),
          "conversation untouched for 100 days deleted with its messages", str(counts))
    check(db.conversation_exists(recent) and bool(db.get_messages(recent)), "recent conversation kept")
    check(secret.encode() not in raw_db_bytes(), "deleted text is gone from the DB and WAL files")

    db._conn.execute("INSERT INTO messages(conversation_id, role, content, created) VALUES (999999,'user','x',0)")
    db._conn.execute("INSERT INTO tool_log(ts, conversation_id, tool, args, ok, summary, ms)"
                     " VALUES (?,?,?,?,?,?,?)", (now, 999999, "read_file", "{}", 1, "", 1))
    db._conn.commit()
    retention.cleanup(now)
    check(not db.get_messages(999999), "messages without a conversation are removed")
    check(999999 not in {r["conversation_id"] for r in db.get_tool_log(100)},
          "tool log rows of missing conversations are removed")

    PRIVACY["max_conversations"] = 2
    for i in range(3):
        c = db.new_conversation()
        db._conn.execute("UPDATE conversations SET updated=? WHERE id=?", (now - i, c))
    db._conn.commit()
    retention.cleanup(now)
    n = db._conn.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
    check(n == 2, "conversation cap keeps only the newest", f"{n} left")
    PRIVACY["max_conversations"] = 300

    PRIVACY["conversation_days"] = 0
    keep = db.new_conversation()
    db._conn.execute("UPDATE conversations SET updated=? WHERE id=?", (now - 5000 * DAY, keep))
    db._conn.commit()
    retention.cleanup(now)
    check(db.conversation_exists(keep), "conversation_days = 0 keeps old conversations")
    PRIVACY["conversation_days"] = 90

    # ---------- retention: tool log and timings ----------
    db._conn.execute("DELETE FROM tool_log"); db._conn.execute("DELETE FROM timings")
    for age in (40, 1):
        db._conn.execute("INSERT INTO tool_log(ts, tool, args, ok, summary, ms) VALUES (?,?,?,?,?,?)",
                         (now - age * DAY, "web_search", "{}", 1, "", 1))
        db._conn.execute("INSERT INTO timings(ts, kind, data) VALUES (?,?,?)", (now - age * DAY, "chat", "{}"))
    db._conn.commit()
    retention.cleanup(now)
    check(len(db.get_tool_log(10)) == 1, "tool log entries older than 30 days deleted")
    check(len(db.get_timings(10)) == 1, "timings older than 30 days deleted")
    PRIVACY["max_timing_rows"] = 5
    for _ in range(9):
        db.add_timing("chat", {})
    retention.cleanup(now)
    check(len(db.get_timings(50)) == 5, "timings capped at max_timing_rows")
    PRIVACY["max_timing_rows"] = 2000

    # ---------- retention: backups ----------
    shutil.rmtree(HISTORY_DIR); HISTORY_DIR.mkdir(mode=0o700)
    hist = HISTORY_DIR / "files"; hist.mkdir(mode=0o700)
    stamp = lambda age_s: time.strftime("%Y%m%d-%H%M%S", time.localtime(now - age_s))  # noqa: E731
    for i in range(12):
        (hist / f"todo.md.{stamp(i * 60)}").write_text(str(i))       # 12 recent versions
    (hist / f"old.md.{stamp(40 * DAY)}").write_text("old")            # past backup_days
    (hist / f".env.{stamp(60)}").write_text("API_KEY=x")              # excluded name
    (hist / "README").write_text("not a backup")                      # unknown file: left alone
    empty = HISTORY_DIR / "notes" / "sub"; empty.mkdir(parents=True)
    retention.cleanup(now)
    left = sorted(p.name for p in hist.iterdir())
    todo = [n for n in left if n.startswith("todo.md.")]
    check(len(todo) == 10 and f"todo.md.{stamp(0)}" in todo, "keeps the newest 10 versions per file", f"{len(todo)}")
    check(not any(n.startswith("old.md.") for n in left), "backups older than 30 days deleted")
    check(not any(n.startswith(".env.") for n in left), "backups of excluded names deleted")
    check("README" in left, "files that aren't backups are left alone")
    check(not (HISTORY_DIR / "notes").exists() and HISTORY_DIR.exists(), "empty backup folders removed")

    # ---------- vacuum at startup ----------
    retention.cleanup(now, vacuum=True)
    check(db._conn.execute("PRAGMA freelist_count").fetchone()[0] == 0, "startup cleanup leaves no free pages")

    # ---------- deleting from the app (HTTP routes) ----------
    from fastapi.testclient import TestClient
    from server.app import app
    from server.config import settings
    from server.security import TOKEN
    client = TestClient(app)  # not a context manager: no model preload, no cleanup task
    H = {"Tailscale-User-Login": settings["server"]["allowed_logins"][0], "Authorization": f"Bearer {TOKEN}"}
    gone = "DELETEMEPLEASE-7d1"
    c1, c2 = db.new_conversation(), db.new_conversation()
    db.add_message(c1, "user", f"{gone} " + "padding " * 600)
    db.add_message(c2, "user", "keep me")
    asyncio.run(tools.run("save_note", {"title": "c1 note", "content": "x"}, c1))
    asyncio.run(tools.run("save_note", {"title": "c2 note", "content": "x"}, c2))
    db._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    r = client.delete(f"/api/conversations/{c1}", headers={"Tailscale-User-Login": H["Tailscale-User-Login"]})
    check(r.status_code == 401 and db.conversation_exists(c1), "delete without the token is refused", str(r.status_code))
    r = client.delete(f"/api/conversations/{c1}", headers=H)
    log_cids = {row["conversation_id"] for row in db.get_tool_log(100)}
    check(r.status_code == 200 and not db.conversation_exists(c1) and not db.get_messages(c1),
          "DELETE /api/conversations/{id} removes it and its messages", str(r.status_code))
    check(c1 not in log_cids and c2 in log_cids, "its tool log entries go too; other conversations' stay")
    check(db.conversation_exists(c2) and bool(db.get_messages(c2)), "other conversations are untouched")
    check(gone.encode() not in raw_db_bytes(), "deleted conversation's text is gone from the DB files")
    check(isinstance(r.json().get("current"), int), "response names the conversation to show next")
    check(client.delete(f"/api/conversations/{c1}", headers=H).status_code == 404, "deleting it again: 404")
    check(r.headers.get("cache-control") == "no-store", "API responses are never cached by the phone",
          r.headers.get("cache-control", ""))

    # A reply or tool call still in flight when the conversation is deleted must not write it back.
    late_message = db.add_message(c1, "assistant", "late reply")
    db.log_tool(c1, "read_file", {}, True, "late tool", 1)
    check(late_message == 0 and not db.get_messages(c1), "a reply finishing after a delete is not stored")
    check(c1 not in {row["conversation_id"] for row in db.get_tool_log(100)},
          "a tool call finishing after a delete is not logged")

    r = client.get("/api/privacy", headers=H)
    check(r.status_code == 200 and r.json()["conversation_days"] == PRIVACY["conversation_days"],
          "GET /api/privacy reports the retention settings")

    # ---------- forget everything ----------
    files.write_file("keep.md", "v1"); files.write_file("keep.md", "v2")  # makes a backup
    db.add_timing("chat", {"x": 1})
    db.add_message(c2, "user", f"{gone} again " + "padding " * 600)
    db.add_reminder(f"{gone} reminder", time.time() + 3600)
    db.add_push_subscription("https://push.example/forget", "a" * 40, "b" * 20)
    db.add_pending("start_job", {"prompt": gone}, c2)
    jid = db.add_job("demo", "claude", gone, c2)
    db.update_job(jid, status="done", ended=time.time())
    keep_project = TMP / "keep-project"
    keep_project.mkdir()
    (keep_project / "keep.txt").write_text("keep")
    jid2 = db.add_job("keep", "claude", gone, c2, direct=True)
    db.update_job(jid2, status="done", ended=time.time(), worktree=str(keep_project))
    mailbox.send("phone before forget")
    box = mailbox.PeerMailbox()
    box.send(mailbox.desktop_name(), to=mailbox.peer_name(), topic="note",
             body="reply before forget")
    box.send("tester", to="owner", topic="note", body="unrelated before forget")
    scratch = DATA_DIR / "peer_reply" / "forget"
    scratch.mkdir(parents=True)
    (scratch / "x").write_text("scratch")
    db._conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    for body in ({}, {"confirm": False}, {"confirm": "yes"}):
        r = client.post("/api/forget", headers=H, json=body)
        check(r.status_code == 422 and db.conversation_exists(c2), f"forget without confirm: true is rejected {body}")
    r = client.post("/api/forget", headers={"Tailscale-User-Login": H["Tailscale-User-Login"]}, json={"confirm": True})
    check(r.status_code == 401 and db.conversation_exists(c2), "forget without the token is refused")
    from server import scheduled
    task = scheduled.create("private task", "command", {"repeat": "daily", "time": "08:00"}, command="echo task-output-to-forget")
    scheduled._record(task["id"], "ok", "task-output-to-forget-ran")
    r = client.post("/api/forget", headers=H, json={"confirm": True})
    count = lambda t: db._conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]  # noqa: E731
    check(r.status_code == 200, "POST /api/forget succeeds", str(r.status_code))
    check(count("messages") == 0 and count("tool_log") == 0 and count("timings") == 0,
          "forget: messages, tool log and timings are empty")
    check(count("reminders") == 0 and count("push_subscriptions") == 0
          and count("pending_actions") == 0 and count("jobs") == 0,
          "forget: reminders, push subscriptions, pending actions and jobs are gone")
    check(count("conversations") == 1 and db.conversation_exists(r.json()["current"]),
          "forget: only a fresh empty conversation remains")
    check(not any(HISTORY_DIR.iterdir()), "forget: old versions of notes/files are gone")
    check((FILES_DIR / "keep.md").read_text() == "v2" and (NOTES_DIR / "groceries.md").exists(),
          "forget: the notes and files themselves stay")
    check(gone.encode() not in raw_db_bytes(), "forget: the text is gone from the DB files")
    left = [json.loads(p.read_text()) for p in (root / "inbox").glob("*.json")]
    check(not any(m.get("from") == mailbox.peer_name() or m.get("to") == mailbox.peer_name()
                  for m in left), "forget: phone ↔ desktop Cerys messages are gone")
    check(any(m.get("body") == "unrelated before forget" for m in left),
          "forget: other peers' messages stay")
    check(not (root / "read" / f"{mailbox.peer_name()}.json").exists(),
          "forget: the phone's read cursor is gone")
    check(not (DATA_DIR / "peer_reply").exists(), "forget: peer-reply scratch dirs are gone")
    check("to-forget-ran" not in scheduled.store_path().read_text() and scheduled.get(task["id"])["name"] == "private task",
          "forget: what scheduled tasks printed is gone, the tasks stay")
    check(keep_project.exists() and (keep_project / "keep.txt").read_text() == "keep",
          "forget: a new project folder stays")
    check(db.add_message(c2, "assistant", "late after forget") == 0 and not db.get_messages(c2),
          "forget: a reply finishing afterwards is not stored again")


def photos() -> None:
    import base64
    import io
    from PIL import Image
    from fastapi.testclient import TestClient
    from server import app as app_module, images
    from server.config import settings
    from server.security import TOKEN
    client = TestClient(app_module.app)
    H = {"Tailscale-User-Login": settings["server"]["allowed_logins"][0], "Authorization": f"Bearer {TOKEN}"}
    MARK = b"SECRET-PLACE-7731"

    # A camera-style JPEG: GPS position, a description, and "rotate 90°" in its EXIF.
    im = Image.new("RGB", (3000, 2000), "green")
    exif = Image.Exif()
    exif[0x010E] = MARK.decode()                  # ImageDescription
    exif[0x0112] = 6                              # Orientation: rotate 90° clockwise
    exif.get_ifd(0x8825).update({1: "N", 2: (61.0, 13.0, 1.5), 3: "W", 4: (149.0, 54.0, 0.0)})  # GPS
    buf = io.BytesIO(); im.save(buf, "JPEG", exif=exif.tobytes())
    raw = buf.getvalue()
    check(MARK in raw and b"Exif" in raw, "control: the test photo carries EXIF with GPS and a marker")
    out = images.clean(raw)
    o = Image.open(io.BytesIO(out))
    check(MARK not in out and b"Exif" not in out and not o.getexif() and "exif" not in o.info,
          "stored photo has no EXIF, GPS or description")
    side = images.C["max_side"]
    check(o.size[1] == side and abs(o.size[0] - side * 2000 / 3000) <= 1,
          "rotation applied (3000x2000 landscape + 'rotate 90°' → portrait), long side capped", str(o.size))
    png = io.BytesIO()
    from PIL import PngImagePlugin
    meta = PngImagePlugin.PngInfo(); meta.add_text("Location", MARK.decode())
    Image.new("RGBA", (50, 50), (255, 0, 0, 128)).save(png, "PNG", pnginfo=meta)
    check(MARK not in images.clean(png.getvalue()), "PNG text chunks are dropped too")

    for desc, data in (("not base64", "data:image/jpeg;base64,@@@"), ("random bytes", base64.b64encode(os.urandom(500)).decode())):
        try:
            images.clean(images.decode(data)); ok = False
        except images.BadImage:
            ok = True
        check(ok, f"refused: {desc}")
    gif = io.BytesIO(); Image.new("RGB", (10, 10)).save(gif, "GIF")
    try:
        images.clean(gif.getvalue()); ok = False
    except images.BadImage as e:
        ok = "JPEG" in str(e)
    check(ok, "refused: formats other than JPEG/PNG/WebP")
    bomb = io.BytesIO(); Image.new("1", (11000, 10000)).save(bomb, "PNG")
    try:
        images.clean(bomb.getvalue()); ok = False
    except images.BadImage as e:
        ok = "pixels" in str(e)
    check(ok, "refused: decompression bomb (110 megapixels)")

    # Through the chat route (the model is replaced: this is about storage, not answers).
    async def fake_chat(cid, text, image=None, location=None, src="app", voice=False):
        db.add_message(cid, "user", text, image=image)
        yield {"type": "done", "timings": {}}
    real_chat, app_module.llm.chat = app_module.llm.chat, fake_chat
    try:
        cid = db.new_conversation()
        r = client.post("/api/chat", headers=H, json={"conversation_id": cid, "text": "what is this",
                                                       "image": "data:image/jpeg;base64," + base64.b64encode(raw).decode()})
        name = db.get_messages(cid)[0]["image"]
        stored = images.IMAGES_DIR / name
        check(r.status_code == 200 and stored.is_file(), "POST /api/chat with a photo stores it", str(r.status_code))
        check(mode(images.IMAGES_DIR) == 0o700 and mode(stored) == 0o600, "photos folder 0700, photo 0600")
        check(MARK not in stored.read_bytes() and b"Exif" not in stored.read_bytes(), "the stored file is the cleaned one")
        before = set(os.listdir(images.IMAGES_DIR))
        r = client.post("/api/chat", headers=H, json={"conversation_id": cid, "text": "x", "image": "data:image/png;base64,AAAA"})
        check(r.status_code == 400 and set(os.listdir(images.IMAGES_DIR)) == before, "a bad photo is refused, nothing stored")
        r = client.get(f"/api/images/{name}", headers=H)
        check(r.status_code == 200 and r.headers["content-type"] == "image/jpeg" and r.headers.get("cache-control") == "no-store",
              "GET /api/images/{name}: the photo, never cached")
        r = client.get(f"/api/images/{name}", headers={"Tailscale-User-Login": H["Tailscale-User-Login"]})
        check(r.status_code == 401, "photos need the token")
        bad = [client.get(f"/api/images/{n}", headers=H).status_code for n in ("..%2Fassistant.db", "x.jpg", name[:-4] + ".png", "%2e%2e")]
        check(all(c == 404 for c in bad), "anything but our own photo names is a 404", str(bad))
        msgs = client.get(f"/api/conversations/{cid}/messages", headers=H).json()["messages"]
        check(msgs[0].get("image") == name, "the conversation view lists the photo")
        link = images.IMAGES_DIR / ("f" * 32 + ".jpg")
        target = TMP / "outside.jpg"
        target.write_bytes(b"not a stored photo")
        os.symlink(target, link)
        check(images.path(link.name) is None, "a symlink in the photos folder is never served")
        link.unlink()

        # Deleting
        client.delete(f"/api/conversations/{cid}", headers=H)
        check(not stored.exists(), "deleting the conversation deletes its photo")
        old = db.new_conversation()
        n_old = images.save(images.clean(raw)); db.add_message(old, "user", "old photo", image=n_old)
        db._conn.execute("UPDATE conversations SET updated=? WHERE id=?", (time.time() - 100 * DAY, old)); db._conn.commit()
        keep_c = db.new_conversation(); n_keep = images.save(images.clean(raw)); db.add_message(keep_c, "user", "keep", image=n_keep)
        stray_old, stray_new = images.save(b"x"), images.save(b"y")
        os.utime(images.IMAGES_DIR / stray_old, (time.time() - 7200, time.time() - 7200))
        retention.cleanup()
        left = set(os.listdir(images.IMAGES_DIR))
        check(n_old not in left, "retention deletes the photos of expired conversations")
        check(n_keep in left, "photos of kept conversations stay")
        check(stray_old not in left and stray_new in left, "unreferenced photos are swept after an hour, not before")
        client.post("/api/forget", headers=H, json={"confirm": True})
        check(not [n for n in os.listdir(images.IMAGES_DIR) if images.NAME_RE.match(n)], "forget everything deletes every photo")
    finally:
        app_module.llm.chat = real_chat


def git_guard():
    """The git hooks (scripts/check_private.py) keep secrets and personal data out of commits and pushes.

    End to end in a throwaway repo with a throwaway HOME and fake secrets; never reads the real ones.
    """
    import subprocess
    root = Path(__file__).resolve().parent.parent
    G = TMP / "guard"
    home, repo, bare = G / "home", G / "repo", G / "remote.git"
    cerys_data, desk_cfg, moved_cfg = (home / ".local/share/cerys/data", home / ".config/cerys/desk",
                                       home / "old-assistant/config")
    for d in (desk_cfg, moved_cfg, cerys_data, repo / "config", repo / "data",
              repo / "scripts"):
        d.mkdir(parents=True)
    env = {"HOME": str(home), "PATH": os.environ.get("PATH", "/usr/bin:/bin"), "GIT_CONFIG_NOSYSTEM": "1",
           "LANG": "C.UTF-8"}
    TOKEN_V = "fake-token-abcde-12345-xyz"
    ROUTER_V = "rk-fake-router-key-0123456789"
    DESK_KEY_V = "rk-fake-desk-key-9876543210"
    MOVED_KEY_V = "rk-fake-moved-old-key-5555555"
    VAPID_PUB_V = "BFakeVapidPublicKey-abcdefghijklmnopqrstuvwxyz0123456789"
    PRIVATE_V = "Private Lane 42"
    LOGIN_V = "someone@github"
    GLOBAL_EMAIL = "person@mail.test"
    NOREPLY = "1+someone@users.noreply.github.com"
    values = (TOKEN_V, ROUTER_V, DESK_KEY_V, MOVED_KEY_V, VAPID_PUB_V, PRIVATE_V, LOGIN_V, GLOBAL_EMAIL)

    def run(*args, cwd=repo, inp=None):
        return subprocess.run(args, cwd=cwd, env=env, capture_output=True, text=True, input=inp)

    (home / ".gitconfig").write_text(f"[user]\n\tname = Someone\n\temail = {GLOBAL_EMAIL}\n"
                                     "[init]\n\tdefaultBranch = main\n")
    (desk_cfg / "voice.json").write_text(json.dumps({"router_key": ROUTER_V}))
    # Cerys: the desk's config, an older setup's config, and the Web Push
    # key in the brain's data folder (where cerys.service keeps it; a git hook has no ASSISTANT_DATA_DIR)
    (desk_cfg / "config.json").write_text(json.dumps({"model": "m", "router_key": DESK_KEY_V}))
    (moved_cfg / "config.json").write_text(json.dumps({"model": "m", "router_key": MOVED_KEY_V}))
    (cerys_data / "push_vapid.json").write_text(json.dumps({"public_key": VAPID_PUB_V, "private_pem": ""}))
    run("git", "init", "-q")
    run("git", "config", "user.email", NOREPLY)
    shutil.copytree(root / ".githooks", repo / ".githooks")
    shutil.copy(root / "scripts/check_private.py", repo / "scripts/check_private.py")
    shutil.copy(root / ".gitignore", repo / ".gitignore")
    run("git", "config", "core.hooksPath", ".githooks")
    (repo / "config/secrets.toml").write_text(f'token = "{TOKEN_V}"\nallowed_logins = ["{LOGIN_V}"]\n')
    (repo / "config/private_strings.txt").write_text(f"# mine\n{PRIVATE_V}\nre:\\b12\\.34\\d*,\\s*-56\\.7\n")
    os.chmod(repo / "config/private_strings.txt", 0o644)

    def attempt(name, files, msg="test", force=False, expect_ok=False):
        before = {rel: (repo / rel).read_bytes() for rel in files if (repo / rel).exists()}
        for rel, content in files.items():
            p = repo / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(content) if isinstance(content, bytes) else p.write_text(content)
            run("git", "add", *(["-f"] if force else []), rel)
        r = run("git", "commit", "-q", "-m", msg)
        out = r.stdout + r.stderr
        leaked = [v for v in values if v in out]
        if expect_ok:
            check(r.returncode == 0, f"guard allows: {name}", out.strip()[-200:])
        else:
            check(r.returncode != 0 and "blocked" in out, f"guard blocks: {name}", out.strip()[-200:])
            run("git", "reset", "-q")
            for rel in files:
                if rel in before:
                    (repo / rel).write_bytes(before[rel])
                else:
                    (repo / rel).unlink(missing_ok=True)
        check(not leaked, f"guard output shows no private value ({name})")

    attempt("a clean first commit", {"README.md": "hello\n", ".gitignore": (root / ".gitignore").read_text()},
            expect_ok=True)
    check(stat.S_IMODE((repo / "config/private_strings.txt").stat().st_mode) == 0o600,
          "private_strings.txt is made owner-only (0600)")
    attempt("the user data folder", {"data/assistant.db": "x"}, force=True)
    attempt("the notes folder", {"workspace/notes/n.md": "x"}, force=True)
    attempt("config/secrets.toml", {"config/secrets.toml": f'token = "{TOKEN_V}"\n'}, force=True)
    attempt("the private strings list", {"config/private_strings.txt": "x\n"}, force=True)
    attempt("LOCAL.md", {"LOCAL.md": "x\n"}, force=True)
    attempt("a photo", {"pic.jpg": b"\xff\xd8\xff"}, force=True)
    attempt("a key file", {"server.pem": "x\n"}, force=True)
    attempt("the real token in code", {"a.py": f'X = "{TOKEN_V}"\n'})
    attempt("desktop Cerys's router_key", {"b.md": f"key {ROUTER_V}\n"})
    attempt("the desk's router_key (~/.config/cerys/desk)", {"b2.md": f"key {DESK_KEY_V}\n"})
    attempt("the Web Push key in the brain's data folder", {"b4.md": f"vapid {VAPID_PUB_V}\n"})
    attempt("a private string (any case)", {"c.md": f"I live on {PRIVATE_V.upper()}\n"})
    attempt("a private regex (coordinates)", {"d.py": "loc = (12.3456, -56.789)\n"})
    attempt("the allowed login", {"e.toml": f'allowed_logins = ["{LOGIN_V}"]\n'})
    attempt("the global git email", {"f.md": f"mail {GLOBAL_EMAIL}\n"})
    attempt("a GitHub token pattern", {"g.sh": "export T=ghp_" + "a1B2" * 9 + "\n"})
    attempt("a private key block", {"h.txt": "-----BEGIN OPENSSH PRIVATE KEY-----\n"})  # check_private: ok
    attempt("a secret in a binary file", {"web/icons/x.png": b"\x89PNG\0\0" + TOKEN_V.encode()})
    attempt("a private string in the commit message", {"i.md": "fine\n"}, msg=f"note {PRIVATE_V}")
    fake = "export T=ghp_" + "a1B2" * 9 + "\n"
    attempt("a token in a file with an é in its name", {"café.md": fake})
    attempt("a token in a file with a quote in its name", {'say "hi".md': fake})
    attempt("a token after a line that looks like a diff header", {"plus.md": "++ heading\n" + fake})
    attempt("a token after a form feed", {"ff.txt": "page one\x0c" + fake})
    attempt("a token after a removed line that looks like a header", {"README.md": "-- x\n" + fake})
    attempt("the user data folder, with an é", {"data/é.txt": "x"}, force=True)
    attempt("a photo with an é", {"é.jpg": b"\xff\xd8\xff"}, force=True)
    attempt("a secret in a binary file with an é", {"web/icons/é.png": b"\x89PNG\0\0" + TOKEN_V.encode()})
    attempt("ordinary files with an é and with plus signs", {"über.md": "++ heading\nfine\n"}, expect_ok=True)
    attempt("an icon under web/icons", {"web/icons/y.png": b"\x89PNG\0\0icon"}, expect_ok=True)
    attempt("a marked test fixture", {"j.py": f'v = "{PRIVATE_V}"  # check_private: ok\n'}, expect_ok=True)
    run("git", "config", "--unset", "user.email")
    attempt("committing as the private global email", {"k.md": "fine\n"})
    run("git", "config", "user.email", NOREPLY)

    # pre-push: a commit that skipped the hooks never reaches the remote
    run("git", "init", "-q", "--bare", str(bare), cwd=G)
    run("git", "remote", "add", "origin", str(bare))
    r = run("git", "push", "-q", "origin", "main")
    check(r.returncode == 0, "guard allows pushing clean commits", (r.stdout + r.stderr).strip()[-200:])
    (repo / "leak.md").write_text(f"{PRIVATE_V}\n")
    run("git", "add", "leak.md")
    run("git", "commit", "-q", "--no-verify", "-m", "bypass")
    r = run("git", "push", "-q", "origin", "main")
    out = r.stdout + r.stderr
    remote_head = run("git", "rev-parse", "main", cwd=bare).stdout.strip()
    local_head = run("git", "rev-parse", "main").stdout.strip()
    check(r.returncode != 0 and remote_head != local_head, "guard blocks pushing a commit made with --no-verify")
    check(not [v for v in values if v in out], "push guard output shows no private value")
    r = run("python3", "-I", "scripts/check_private.py", "--history")
    check(r.returncode != 0 and "leak.md" in r.stderr, "--history finds the bypassed commit")

    # this repo: ignored paths, and the tracked tree holds nothing private
    for rel in ("data/x", "workspace/x", "config/secrets.toml", "config/private_strings.txt", "LOCAL.md",
                "x.db", ".env", "a.key", "rec.wav", "p.heic"):
        ok = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", rel]).returncode == 0
        check(ok, f".gitignore covers {rel}")
    # Her brain: the persona is the brain's own file now, tracked so every change is a reviewable diff.
    # The --tree guard below still checks it holds nothing private.
    ok = subprocess.run(["git", "-C", str(root), "check-ignore", "-q", "config/cerys_persona.md"]).returncode != 0
    check(ok, "config/cerys_persona.md is tracked (the brain's own persona), not ignored")
    r = subprocess.run(["python3", "-I", str(root / "scripts/check_private.py"), "--tree"], cwd=root,
                       capture_output=True, text=True)
    check(r.returncode == 0, "this repo's tracked files hold no secrets or private strings",
          "; ".join(r.stderr.splitlines()[1:4]))
    hooks = subprocess.run(["git", "-C", str(root), "config", "core.hooksPath"], capture_output=True, text=True)
    check(hooks.stdout.strip() in ("", "assistant/.githooks"), "the guard hooks are this repository's, when they are on")


def phone_fallback() -> None:
    """Fallback mode stores nothing on the phone unless the user turns it on, and the service worker caches no API data."""
    web = Path(__file__).resolve().parent.parent / "web"
    app_js, sw, html = (web / "app.js").read_text(), (web / "sw.js").read_text(), (web / "index.html").read_text()
    check("store.get('queuePersist', false)" in app_js and 'id="queuePersist" type="checkbox">' in html
          and 'id="queuePersist" type="checkbox" checked' not in html,
          "held messages are kept on the phone only by opt-in (default off)")
    check("const QUEUE_MAX = 20;" in app_js and "24 * 3600 * 1000" in app_js and app_js.count("store.del('queue')") >= 2,
          "the held-message store is capped (20, 24 h) and cleared by Forget everything")
    check("Photos and locations are" in app_js and "never held" in app_js, "photos and locations are never held")
    check("!url.pathname.startsWith('/api/')" in sw
          and not any("/api" in f for f in sw.split("SHELL_FILES = [", 1)[1].split("]", 1)[0].split(",")),
          "the service worker never caches /api/*")


def desk_cache() -> None:
    """The desk (desktop side of the brain): its cache is pruned and forgotten with everything else, and its code
    never points at an older setup's config or cache."""
    cache = TMP / "desk-cache"
    cache.mkdir(mode=0o700)
    old, new = time.time() - 400 * 86400, time.time()
    for name, mtime in (("conversation_20250101_000000.json", old), ("conversation_new.json", new),
                        ("taskstate_aaa.json", old), ("taskstate_bbb.json", new)):
        (cache / name).write_text("{}")
        os.utime(cache / name, (mtime, mtime))
    entries = [f"\n# 2026-12-16 10:{i % 60:02d}:00.000000\n+entry {i} " + "x" * 80 + "\n" for i in range(20000)]
    (cache / "prompt_history").write_text("".join(entries))
    (cache / "models").mkdir()
    (cache / "models" / "kokoro.onnx").write_text("model")
    removed = retention.prune_desk(cache=cache)
    names = sorted(p.name for p in cache.iterdir())
    check("conversation_20250101_000000.json" not in names and "conversation_new.json" in names,
          "old saved desk conversations are pruned, recent ones kept", str(names))
    check("taskstate_aaa.json" not in names and "taskstate_bbb.json" in names, "old desk task state is pruned")
    hist = (cache / "prompt_history").read_text()
    check(len(hist.encode()) <= retention.DESK_HISTORY_MAX and hist.startswith("# 2026") and "entry 19999" in hist,
          "desk prompt history is capped to its newest whole entries", f"{removed} trimmed")
    check(retention.forget_desk(cache=cache) == 3 and sorted(p.name for p in cache.iterdir()) == ["models"],
          "Forget everything clears the desk's conversations, task state and history (not the models)")
    check(retention.prune_desk() == 0 and retention.forget_desk() == 0, "without the service's env, nothing real is touched")
    desk = Path(__file__).resolve().parent.parent / "desk"

    # everything else the Repls keep: undo copies, command output, searches, pictures...
    def fill(age_days: float) -> None:
        for rel in ("checkpoints/p1/index.json", "checkpoints/p1/blobs/abc", "shell/sh1.log", "web/search_cache/q.json", "web/cache/u.json", "web/spills/s.txt",
                    "images/img_1.jpg", "outbox/f.bin", "delivery/audit.jsonl", "desktop/audit.jsonl", "desktop/shots/s.png", "chromadb/x/data.bin"):
            p = cache / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("private")
            os.utime(p, (time.time() - age_days * DAY,) * 2)
    stores = lambda: sorted(str(p.relative_to(cache)) for p in cache.rglob("*") if p.is_file() and "models" not in p.parts)  # noqa: E731
    fill(1)
    n = len(stores())
    retention.prune_desk(cache=cache)
    check(len(stores()) == n, "what the Repls kept yesterday stays")
    fill(400)
    retention.prune_desk(cache=cache)
    check(stores() == [], "what they kept a year ago goes", str(stores()))
    fill(400)
    (cache / "conversation_old.json").write_text("{}")
    (cache / "taskstate_old.json").write_text("{}")
    for old_file in ("conversation_old.json", "taskstate_old.json"):
        os.utime(cache / old_file, (old, old))
    shots = DATA_DIR / "screenshots"
    shots.mkdir(exist_ok=True)
    (shots / "shot-old.png").write_bytes(b"x")
    os.utime(shots / "shot-old.png", (old, old))
    from server import hands
    hands.audit("desktop", "t", "x", "ok")
    hands.AUDIT_PATH.write_text(json.dumps({"t": old, "tool": "t"}) + "\n")
    keep = {k: PRIVACY[k] for k in PRIVACY if k.endswith("_days")}
    PRIVACY.update(dict.fromkeys(keep, 0))
    try:
        retention.prune_desk(cache=cache), retention.prune_screenshots(), hands.prune_audit()
        check(len(stores()) == n + 2 and (shots / "shot-old.png").exists() and hands.AUDIT_PATH.read_text().strip(), "0 days keeps everything for ever, in the Repls' cache too",
              f"{len(stores())} of {n + 2}")
    finally:
        PRIVACY.update(keep)
    (cache / "myproject").write_text(json.dumps({"conversation": [{"role": "user", "content": "private"}]}, indent=2))      # /save myproject, in an older format
    (cache / "tool.json").write_text('{"version": 1}')
    retention.forget_desk(cache=cache)
    check(stores() == ["tool.json"], "Forget everything clears every store of the Repls, and a chat saved under any name", str(stores()))
    (cache / "tool.json").unlink()

    # the build caches of her commands' sandbox (scripts/sandbox.py)
    def caches() -> list[str]:
        for tool in ("cache/pip", "cache/go-mod", "pnpm-store"):
            (cache / "sandbox" / tool / "pkg").mkdir(parents=True, exist_ok=True)
            (cache / "sandbox" / tool / "pkg" / "f").write_bytes(b"x" * 9000)
        (cache / "sandbox/cache/go-mod/pkg").chmod(0o500)          # as Go leaves it
        return sorted(p.name for top in ("cache", "") for p in (cache / "sandbox" / top).iterdir() if p.is_dir() and p.name != "cache")
    left = lambda: sorted(p.name for top in ("cache", "") for p in (cache / "sandbox" / top).iterdir() if p.is_dir() and p.name != "cache")  # noqa: E731
    made = caches()
    retention.prune_desk(cache=cache)
    check(left() == made, "build caches of the sandbox that are in use stay", str(left()))
    retention.prune_desk(now=time.time() + 400 * DAY, cache=cache)
    check(left() == [], "unused ones go, also what a program made read-only", str(left()))
    caches()
    most, retention.BUILD_CACHES_MAX = retention.BUILD_CACHES_MAX, 20000
    retention.prune_desk(cache=cache)
    check(0 < len(left()) < len(made), "over the cap the longest unused go first", str(left()))
    retention.BUILD_CACHES_MAX = most
    caches()
    retention.forget_desk(cache=cache)
    check(not (cache / "sandbox").exists(), "Forget everything clears them too")
    sys.path.insert(0, str(desk.parent / "scripts"))
    import sandbox
    if not sandbox.why_not():
        project = TMP / "sandboxed"
        project.mkdir()
        (project / "very-private-name.key").write_text("x")
        os.environ["CERYS_CACHE_DIR"] = str(cache)
        box = sandbox.Box([project])
        box.start(["true"], project).wait(20)
        kept = [p for p in (cache / "sandbox").rglob("*")]
        check(str(project / "very-private-name.key") in box.hidden and not any("private-name" in str(p) or (p.is_file() and p.stat().st_mode & 0o777 and b"private-name" in p.read_bytes()) for p in kept),
              "the list of their secret files is never written down", str(kept))
        check(mode(cache / "sandbox") == 0o700 and mode(cache / "sandbox/denied") == 0, "the sandbox's folder is owner-only")
        del os.environ["CERYS_CACHE_DIR"]
    import re
    named = {m for f in desk.glob("*.py") for m in re.findall(r"cache_root\(\) / \"([a-z_]+)\"", f.read_text())}
    check({"checkpoints", "shell", "web", "outbox"} <= named and named <= set(retention.DESK_STORES) | {"worktrees"},
          "every folder the desk keeps in its cache is on the list that is cleaned", str(sorted(named - set(retention.DESK_STORES))))
    bad = [str(f.relative_to(desk)) for f in desk.rglob("*.py")
           for line in f.read_text(errors="replace").splitlines()
           if ('".cache" / "cerys"' in line or '".config" / "cerys" / "desk"' in line or '.config/cerys/' in line
               or '.cache/cerys/' in line) and "cerys" not in line and not line.lstrip().startswith("#")]
    check(not bad, "the desk never defaults to an older setup's config or cache", ", ".join(sorted(set(bad))[:5]))
    # keys and passwords are blanked out by one rule on both sides
    from server import memory
    check(Path(memory._redact.__code__.co_filename).resolve() == desk / "redact_rule.py", "the brain blanks out keys with the Repls' own rule")
    fakes = {"private_key": "-----BEGIN " + "PRIVATE KEY-----\nabc\n-----END " + "PRIVATE KEY-----", "aws_key": "AKIA" + "A1" * 8, "github_token": "ghp_" + "a1" * 18,
             "openai_style_key": "sk-" + "a1" * 12, "slack_token": "xoxb-" + "1a" * 8, "google_key": "AIza" + "a1" * 17 + "b", "tailscale_key": "tskey-" + "auth-" + "a1" * 8, "huggingface_token": "hf_" + "a1" * 17,
             "telegram_token": "123456789:" + "AA" + "b2" * 16 + "c", "cerys_key": "cerys-mk-" + "a1" * 12, "jwt": ".".join(("eyJ" + "a1" * 6, "b2" * 6, "c3" * 6)), "secret": "PASSWORD=" + "hunter2" * 2}
    left = [kind for kind, fake in fakes.items() if f"[REDACTED:{kind}]" not in (out := memory._redact(f"it is {fake} ok")) or fake in out or not out.endswith(" ok")]
    check(not left, "each kind of key is blanked out before it is stored", ", ".join(left))
    newer = "github_" + "pat_" + "a1" * 11 + "_" + "b2" * 20
    check(memory._redact(f"it is {newer} ok") == "it is [REDACTED:github_token] ok", "GitHub's newer tokens too")
    plain = "call 0123456789:AA later, hf_model and tskey- and AIzaShort, github_pat_ is a prefix"
    check(memory._redact(plain) == plain, "and words that only look a little like one stay")
    copies = [str(f.relative_to(desk.parent)) for d in (desk, desk.parent / "server") for f in d.rglob("*.py") if "tests" not in f.parts and "[pousr]_" in f.read_text(errors="replace")]
    check(copies == ["desk/redact_rule.py"], "and there is no second copy of the rule", ", ".join(copies))
    launcher = (desk / "cerys").read_text()
    check("umask 077" in launcher and ".config/cerys/desk" in launcher and "CERYS_APP_PEER_NAME:-cerys" in launcher,
          "the desk launcher is owner-only and uses its own config and peer name")


def what_is_logged() -> None:
    """Search words, places and file names don't reach the log (the system journal, which Forget everything can't clear)."""
    import io
    import logging

    import httpx
    from server import app  # noqa: F401 - sets up the logging
    out = io.StringIO()
    handler = logging.StreamHandler(out)
    logging.getLogger().addHandler(handler)
    try:
        with httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200))) as c:
            c.get("http://127.0.0.1:8888/search", params={"q": "PRIVATEWORDS"})
    finally:
        logging.getLogger().removeHandler(handler)
    check("PRIVATEWORDS" not in out.getvalue(), "the addresses she looks up aren't logged", out.getvalue()[:120])
    record = logging.LogRecord("uvicorn.access", logging.INFO, "", 0, '%s - "%s %s HTTP/%s" %d', ("1.2.3.4:5", "GET", "/api/files/content?path=PRIVATE.md", "1.1", 200), None)
    for f in logging.getLogger("uvicorn.access").filters:
        f.filter(record)
    check(record.getMessage() == '1.2.3.4:5 - "GET /api/files/content HTTP/1.1" 200', "the access log leaves out what is after the ?", record.getMessage())


def engine_log() -> None:
    """Her engine's log (Strata never trims it): cut to its newest whole lines over the cap, emptied by Forget."""
    log = TMP / "engine.log"
    lines = [f"strata serve: prompt {i} tokens read in 12 ms\n".encode() for i in range(60000)]
    log.write_bytes(b"".join(lines))
    size = log.stat().st_size
    removed = retention.trim_engine_log(max_mb=1, path=log)
    data = log.read_bytes()
    check(removed > 0 and len(data) <= 2**20 and size - removed == len(data), "engine log over the cap is trimmed",
          f"{size} -> {len(data)}")
    check(data.endswith(lines[-1]) and data.startswith(b"strata serve:"), "the trim keeps the newest whole lines")
    check(retention.trim_engine_log(max_mb=1, path=log) == 0, "a log under the cap is left alone")
    retention.trim_engine_log(max_mb=0, path=log)
    check(log.stat().st_size == 0, "Forget everything empties the engine log")
    check(retention.trim_engine_log(path=TMP / "no-such.log") == 0, "a missing engine log is fine")
    home = TMP / "engines"
    logs = [home / f"strata-{v}" / "state" / "engine.log" for v in ("0.1.84", "0.1.96")]
    for p in logs:
        p.parent.mkdir(parents=True)
        p.write_bytes(lines[0] * 40000)
    (home / "current").symlink_to("strata-0.1.96")
    was = os.environ.get("CERYS_ENGINE_LOG")
    os.environ["CERYS_ENGINE_LOG"] = str(home / "current" / "state" / "engine.log")
    try:
        check(len(retention.engine_logs()) == 2, "each of her engine's copies has a log, and the link isn't a third", retention.engine_logs())
        retention.trim_engine_log(max_mb=1)
        check(all(0 < p.stat().st_size <= 2**20 for p in logs), "the log of a copy she doesn't use now is trimmed too")
        retention.trim_engine_log(max_mb=0)
        check(all(p.stat().st_size == 0 for p in logs), "and Forget everything empties them all")
    finally:
        os.environ.pop("CERYS_ENGINE_LOG") if was is None else os.environ.update(CERYS_ENGINE_LOG=was)


if __name__ == "__main__":
    try:
        main()
        photos()
        phone_fallback()
        desk_cache()
        engine_log()
        what_is_logged()
        git_guard()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    sys.exit(1 if failed else 0)
