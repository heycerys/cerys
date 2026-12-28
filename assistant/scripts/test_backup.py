"""Backups (scripts/backup.py): what is in one, that nobody opens it without the password, and that everything comes back. Throwaway folders only.

    .venv/bin/python scripts/test_backup.py
"""
import io
import json
import os
import shutil
import socket
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="cerys-backup-"))
H = TMP / "home"
S = H / ".local/share/cerys"
os.environ.update(HOME=str(H), ASSISTANT_DATA_DIR=str(S / "data"), ASSISTANT_WORKSPACE=str(S / "workspace"), XDG_STATE_HOME=str(H / ".local/state"), CERYS_CONFIG_DIR=str(H / ".config/cerys"),
                  CERYS_APP_THINKTANK_ROOT=str(H / "think-tank"), CERYS_BRAIN_PORT="9")
sys.path.insert(0, str(Path(__file__).resolve().parent))
import backup as b  # noqa: E402

b.ROOT = H / "program"                       # its config folder too is a made-up one
b.SCRYPT = {"n": 1 << 14, "r": 8, "p": 1}      # as weak as it goes, for speed; the real numbers are checked below
REAL_BUSY, b.running = b.running, lambda: []
PASSWORD = "correct horse battery"
results = []


def check(ok, name, detail=""):
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail and not ok else ""))


def refused(what, *args, **kw) -> str:
    try:
        what(*args, **kw)
    except b.BackupError as exc:
        return str(exc)
    return ""


def put(path: Path, data: str | bytes = "x") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data if isinstance(data, bytes) else data.encode())
    return path


APP = next(p.root for p in b.parts() if p.name == "app")
db = S / "data/assistant.db"
put(db, b"")
live = sqlite3.connect(db, check_same_thread=False)
live.executescript("PRAGMA journal_mode=WAL; CREATE TABLE messages (id INTEGER PRIMARY KEY, content TEXT);")
live.executemany("INSERT INTO messages (content) VALUES (?)", [(f"chat {i}",) for i in range(500)])
live.commit()
check(Path(f"{db}-wal").stat().st_size > 0, "(the newest chats are only in the journal beside the database)")
big = os.urandom(3 * b.PIECE + 17)
KEPT = {
    "brain/attachments/a1/plan.pdf": put(S / "data/attachments/a1/plan.pdf", big),
    "brain/push_vapid.json": put(S / "data/push_vapid.json"),
    "workspace/notes/memory.md": put(S / "workspace/notes/memory.md", "## Facts\n- [2026-12-27] likes espresso\n"),
    "workspace/files/ümläut 日本.txt": put(S / "workspace/files/ümläut 日本.txt", "ok"),
    "workspace/files/empty.txt": put(S / "workspace/files/empty.txt", ""),
    "settings/secrets.toml": put(H / "program/config/secrets.toml", 'token = "abc"'),
    "settings/settings.toml": put(H / "program/config/settings.toml", '[privacy]\nexcluded_names = ["*secret*", "*.key"]\n'),
    "keys/keys/thinktank.key": put(H / ".config/cerys/keys/thinktank.key"),
    "keys/skills/tea/SKILL.md": put(H / ".config/cerys/skills/tea/SKILL.md"),
    "app/planner/calendar/1.json": put(APP / "planner/calendar/1.json"),
    "app/auth/credentials.json": put(APP / "auth/credentials.json"),
    "think-tank/reports/one.md": put(H / "think-tank/reports/one.md"),
    "think-tank/data/config.json": put(H / "think-tank/data/config.json"),
}
for path in (S / "data/models/voice.onnx", S / "data/screenshots/s.png", S / "data/jobs/j.log", S / "data/hands_audit.jsonl", S / "workspace/.history/old.md", APP / "daemon.log",
             APP / "egress/2026-12-27.jsonl", APP / "x.plaintext.bak", H / "think-tank/run.py", H / "think-tank/.venv/lib/x.py", H / "program/config/other.toml"):
    put(path, "NOT IN IT")
put(S / "workspace/files/my secrets.txt", "NOT IN IT")
put(S / "workspace/files/Secret plans/a.txt", "NOT IN IT")
put(H / "elsewhere.txt", "NOT IN IT")
(S / "workspace/files/link.txt").symlink_to(H / "elsewhere.txt")
(S / "workspace/files/folder").symlink_to(H / ".config", target_is_directory=True)

# -- making one
place = TMP / "backups"
place.mkdir()
made = b.make(place, PASSWORD)
f = made["file"]
raw = f.read_bytes()
check(b.NAME.fullmatch(f.name) and f.stat().st_mode & 0o777 == 0o600, "one file, for its owner only", f.name)
check([p.name for p in place.iterdir()] == [f.name], "and nothing beside it")
check(not any(word in raw for word in (b"espresso", b"chat 1", b"thinktank", b"manifest", b"calendar", b"SQLite", str(H).encode())), "no word and no file name can be read in it")
check(sorted(made["left"]) == ["workspace/files/Secret plans/a.txt", "workspace/files/my secrets.txt"], "files of hers that sound like secrets stay out, and it says so", str(made["left"]))
got = {str(rel): data for rel, data, _ in b.entries(f, PASSWORD)}
check(set(got) == set(KEPT) | {"brain/assistant.db"}, "in it is what can't be made again, and nothing else", str(set(got) ^ (set(KEPT) | {"brain/assistant.db"})))
check(all(got[n] == p.read_bytes() for n, p in KEPT.items()), "every file as it was, large, empty and with any name")
check(b.check(f, PASSWORD)["brain"][0] == 3, "check() reads all of it")
sizes = json.loads(raw[len(b.MAGIC):].split(b"\n", 1)[0])
check(sizes["n"] == b.SCRYPT["n"] and "'n': 131072" in str({"n": 1 << 17}) and "1 << 17" in Path(b.__file__).read_text(), "the password is stretched with scrypt")
check(refused(b.make, f, PASSWORD).endswith("is there already") and f.read_bytes() == raw, "a backup is never written over another")
check("inside what is backed up" in refused(b.make, S / "workspace/files/b", PASSWORD) and not (S / "workspace/files/b").exists(), "nor into what it backs up")
check("keys" not in b.make(TMP / "less.backup", PASSWORD, ("keys", "app-keys"))["parts"], "a part can be left out")

# while she writes
stop = threading.Event()


def chatter():
    with sqlite3.connect(db, timeout=10) as own:
        n = 0
        while not stop.is_set():
            own.execute("INSERT INTO messages (content) VALUES (?)", (f"later {n}",))
            own.commit()
            n += 1


talk = threading.Thread(target=chatter)
talk.start()
try:
    sound = [b._sound(data) for i in range(5) for rel, data, _ in b.entries(b.make(TMP / f"busy{i}.backup", PASSWORD)["file"], PASSWORD) if rel.name == "assistant.db"]
finally:
    stop.set()
    talk.join()
check(sound == [True] * 5, "a database that is being written to comes out whole, five times")

# -- opening one
check("wrong password" in refused(b.check, f, PASSWORD + " "), "a wrong password opens nothing")
head = len(b.MAGIC) + raw[len(b.MAGIC):].index(b"\n") + 1
step = b.PIECE + 16


def spoiled(data: bytes) -> str:
    out = TMP / "gone"
    why = refused(b.unpack, put(TMP / "bad.backup", data), PASSWORD, out)
    return why if not out.exists() else ""


flipped = lambda at: raw[:at] + bytes([raw[at] ^ 1]) + raw[at + 1:]  # noqa: E731
for name, data in {
    "one bit changed at the start": flipped(head + 5), "one bit changed in the middle": flipped(head + 2 * step + 9), "one bit changed at the end": flipped(len(raw) - 1),
    "cut off within a piece": raw[:-100], "cut off between two pieces": raw[:head + 2 * step], "two pieces swapped": raw[:head] + raw[head + step:head + 2 * step] + raw[head:head + step] + raw[head + 2 * step:],
    "one piece missing": raw[:head + step] + raw[head + 2 * step:], "something added": raw + b"x" * 40, "the salt changed": flipped(raw.index(b'"salt"') + 12), "another kind of file": b"PK\x03\x04" + raw,
    "a start that asks for all the memory there is": b.MAGIC + b'{"n": 1099511627776, "p": 1, "prefix": "00000000000000", "r": 8, "salt": "' + b"00" * 16 + b'"}\n' + raw[head:], "nothing": b"",
}.items():
    check(spoiled(data), f"refused, and nothing is left behind: {name}")


def forged(name: str, kind=tarfile.REGTYPE, link: str = "") -> str:
    """A file made by somebody who knows the password."""
    target = TMP / "forged.backup"
    with open(target, "wb") as out:
        sealer = b.Sealer(out, PASSWORD)
        with tarfile.open(fileobj=sealer, mode="w|") as tar:
            for n, data, k in (("manifest.json", b'{"format": 1}', tarfile.REGTYPE), (name, b"evil", kind)):
                info = tarfile.TarInfo(n)
                info.size, info.type, info.linkname = len(data) if k == tarfile.REGTYPE else 0, k, link
                tar.addfile(info, io.BytesIO(data) if k == tarfile.REGTYPE else None)
        sealer.finish()
    return refused(b.unpack, target, PASSWORD, TMP / "gone") if not (TMP / "gone").exists() else ""


for name in ("../evil", "/etc/evil", "brain/../../evil", "elsewhere/evil", "evil", "brain\\..\\evil"):
    check("doesn't belong" in forged(name), f"a path that leads out is refused: {name}")
check("isn't a file" in forged("brain/l", tarfile.SYMTYPE, "/etc/passwd") and "isn't a file" in forged("brain/l", tarfile.LNKTYPE, "/etc/passwd"), "so are links")

# -- getting it back
out = TMP / "unpacked"
b.unpack(f, PASSWORD, out)
check(all((out / n).read_bytes() == p.read_bytes() for n, p in KEPT.items()), "unpacked in a new folder")
check(all(p.stat().st_mode & 0o077 == 0 for p in (out, *out.rglob("*"))), "that only the owner can open")
check("isn't empty" in refused(b.unpack, f, PASSWORD, out), "never into a folder with something in it")

live.close()
for p in KEPT.values():
    p.unlink()
put(S / "workspace/notes/memory.md", "a newer memory")
put(S / "data/models/voice.onnx", "a model")
put(H / "program/config/settings.toml", "of a newer version")
with sqlite3.connect(db) as other:                                        # a different database now, with a journal beside it
    other.execute("DELETE FROM messages")
put(Path(f"{db}-wal"), b"an old journal")
done = b.put_back(f, PASSWORD)
check(all(p.exists() for n, p in KEPT.items()) and KEPT["workspace/notes/memory.md"].read_text().startswith("## Facts"), "everything is back in its place")
with sqlite3.connect(db) as back:
    check(back.execute("SELECT count(*), max(content) FROM messages").fetchone() == (500, "chat 99") and back.execute("PRAGMA integrity_check").fetchone()[0] == "ok", "with all the chats, also those from the journal")
aside = [Path(p) for p in done["moved"]]
check(any((p / "notes/memory.md").exists() and (p / "notes/memory.md").read_text() == "a newer memory" for p in aside) and any((p / "assistant.db-wal").exists() for p in aside), "what was there is moved aside, the old journal too")
check((S / "data/models/voice.onnx").read_text() == "a model", "what isn't in the backup stays")
check((H / "program/config/settings.toml").read_text() == "of a newer version" and done["beside"] == [str(H / "program/config/settings.toml.from-backup")], "the settings of the program are put beside the ones it has")
check(all(p.stat().st_mode & 0o077 == 0 for p in KEPT.values() if p.name != "settings.toml"), "for the owner only")
KEPT["workspace/notes/memory.md"].write_text("newer again")
put(APP / "planner/calendar/1.json", "newer again")
b.put_back(f, PASSWORD, ("workspace",))
check(KEPT["workspace/notes/memory.md"].read_text() != "newer again" and (APP / "planner/calendar/1.json").read_text() == "newer again", "or just one part of it")
shutil.rmtree(S / "workspace/notes")
(S / "workspace/notes").symlink_to(TMP / "backups", target_is_directory=True)
check("is a link now" in refused(b.put_back, f, PASSWORD, ("workspace",)) and [p.name for p in place.iterdir()] == [f.name], "it doesn't write through a link")
check(not list((H / ".cache").iterdir()), "nothing unencrypted is left lying around")

with socket.socket() as s:
    s.bind(("127.0.0.1", 0))
    s.listen()
    os.environ["CERYS_BRAIN_PORT"] = str(s.getsockname()[1])
    b.running = REAL_BUSY
    check("her brain" in refused(b.put_back, f, PASSWORD), "it doesn't swap a database while she has it open")

# -- the command
word = put(TMP / "word", PASSWORD + "\n")
word.chmod(0o600)
run = lambda *a: subprocess.run([sys.executable, b.__file__, *map(str, a)], capture_output=True, text=True, stdin=subprocess.DEVNULL)  # noqa: E731
r = run("make", TMP / "cli", "--password-file", word)
check(r.returncode == 0 and "Without the password" in r.stdout and "my secrets.txt" in r.stdout, "make", r.stderr[-300:])
first = next((TMP / "cli").iterdir())
check('"n": 131072' in first.read_bytes()[:200].decode("latin-1"), "with the full strength")
r = run("check", first, "--password-file", word)
check(r.returncode == 0 and "conversations" in r.stdout and "espresso" not in r.stdout, "check", r.stderr[-300:])
word.chmod(0o644)
check("others can read" in run("check", first, "--password-file", word).stderr, "a password file that others can read isn't used")
word.write_text("short")
word.chmod(0o600)
check("at least 10" in run("make", TMP / "cli", "--password-file", word).stderr, "a short password isn't taken")
old = [put(TMP / "cli" / f"cerys-2020-01-0{i}-000000.backup") for i in (1, 2, 3)]
other = put(TMP / "cli/cerys-holiday.backup")
check(b.prune(TMP / "cli", 2) == [old[0].name, old[1].name] and other.exists() and first.exists() and old[2].exists(), "--keep deletes the oldest of its own files and no others")

shutil.rmtree(TMP)
print(f"\n{results.count(True)}/{len(results)} passed")
sys.exit(1 if False in results else 0)
