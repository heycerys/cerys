#!/usr/bin/env python3
"""A backup of everything that would be gone with this computer, in one encrypted file, and the way back.

    .venv/bin/python scripts/backup.py make ~/somewhere           one file, cerys-<date>.backup; asks for a password
    .venv/bin/python scripts/backup.py check FILE                 opens it, reads all of it, says what is in it; writes nothing
    .venv/bin/python scripts/backup.py restore FILE --to FOLDER   unpacks it in a new folder, to look at or to take things from
    .venv/bin/python scripts/backup.py restore FILE --put-back    puts it back in its places; what is there now is moved aside, not deleted

What is in it: her conversations, memory, notes, files and reminders, your settings and keys, what the app keeps (the Planner, approvals,
the audit trail) and the Think Tank's results. Not in it: programs, models and voices (they can be downloaded again), logs, screenshots, the
network log, and files in her folder whose names say that they hold secrets ([privacy] excluded_names); it lists those.

It only runs when you start it, sends nothing anywhere, and never writes anything unencrypted on the way. The password is asked for, or read
from a file that only you can open (--password-file), never taken from the command line. THERE IS NO WAY IN WITHOUT IT. What the app had
encrypted already (`cerys-desktop state init`) stays encrypted inside with that password: you need both.

The file: a line with the numbers for scrypt, then a tar in pieces of 1 MiB, each sealed with ChaCha20-Poly1305. A piece that is changed,
missing, moved or cut off at the end is noticed, and then nothing is put back.
"""
from __future__ import annotations

import argparse
import fnmatch
import getpass
import io
import json
import os
import re
import secrets
import shutil
import socket
import sqlite3
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

ROOT = Path(__file__).resolve().parent.parent
HOME = Path.home()
MAGIC = b"CERYS-BACKUP-1\n"
PIECE = 1 << 20
SCRYPT = {"n": 1 << 17, "r": 8, "p": 1}                # 128 MB of memory for each try at the password
SHORTEST = 10
SQLITE = b"SQLite format 3\0"
NAME = re.compile(r"cerys-\d{4}-\d\d-\d\d-\d{6}\.backup")


class BackupError(Exception):
    """Said to the owner as it is."""


@dataclass(frozen=True)
class Part:
    name: str
    title: str
    root: Path
    leave: tuple[str, ...] = ()          # not worth keeping, or can be made again: names from the part's folder on
    only: tuple[str, ...] = ()           # nothing but these
    names_count: bool = False            # her folder: files that sound like secrets stay out


def _env(name: str, default: Path) -> Path:
    return Path(os.environ.get(name) or default).expanduser()


def _first(*places: Path) -> Path:
    return next((p for p in places if p.is_dir()), places[-1])


def parts() -> list[Part]:
    """Where everything is. The same variables as the services use, then the places they have when nothing is set."""
    share, state = HOME / ".local/share/cerys", _env("XDG_STATE_HOME", HOME / ".local/state")
    data = _env("ASSISTANT_DATA_DIR", _first(share / "data", ROOT / "data"))
    tank = _env("CERYS_APP_THINKTANK_ROOT", ROOT.parent / "think-tank")
    logs = ("*.log", "*.pid", "*.lock", "*.sock", "*.part", "*.missed")
    return [
        Part("brain", "conversations, reminders, photos and files in chats", data, ("models/", "screenshots/", "remote_shots/", "jobs/", "hands_audit.jsonl", *logs)),
        Part("workspace", "her memory, notes and files", _env("ASSISTANT_WORKSPACE", _first(share / "workspace", ROOT / "workspace")), (".history/", *logs), names_count=True),
        Part("settings", "the access token and the settings", ROOT / "config", only=("secrets.toml", "settings.toml", "system_prompt.md", "cerys_persona.md")),
        Part("keys", "her own settings, skills and keys", _env("CERYS_CONFIG_DIR", HOME / ".config/cerys"), logs),
        Part("app", "the app: Planner, approvals, audit trail, login", state / "cerys-desktop", ("egress/", "*.plaintext.bak", "*.rollback.sealed", *logs)),
        Part("app-keys", "the app's key", HOME / ".config/cerys-desktop", logs),
        Part("think-tank", "the Think Tank's questions, runs and reports", tank, logs, only=("data/", "reports/")),
    ]


def excluded_names() -> list[str]:
    path = Path(os.environ.get("ASSISTANT_SETTINGS") or ROOT / "config/settings.toml")
    try:
        found = tomllib.loads(path.read_text(encoding="utf-8")).get("privacy", {}).get("excluded_names")
    except (OSError, tomllib.TOMLDecodeError):
        found = None
    return found or [".env", ".env.*", "*.key", "*.pem", "*.p12", "*.pfx", "*.kdbx", "*secret*", "*password*", "*credential*", "id_rsa*", "id_ed25519*", "id_ecdsa*", ".netrc",
                     ".npmrc", ".pypirc"]


def _hit(rel: PurePosixPath, rules: tuple[str, ...]) -> bool:
    text = rel.as_posix()
    return any(text.startswith(r) if r.endswith("/") else fnmatch.fnmatchcase(rel.name, r) for r in rules)


def files_of(part: Part) -> tuple[list[tuple[str, Path]], list[str]]:
    """(name in the backup, file) for a part, and what was left out for its name. Links are never followed."""
    found, left = [], []
    secret = [p.lower() for p in excluded_names()] if part.names_count else []
    if part.root.is_symlink() or not part.root.is_dir():
        return found, left
    for folder, dirs, names in os.walk(part.root):              # follows no links to folders
        here = Path(folder)
        base = PurePosixPath(here.relative_to(part.root).as_posix())
        top = tuple(r for r in part.only if r.endswith("/"))
        dirs[:] = sorted(d for d in dirs if not (here / d).is_symlink() and (base / d).as_posix() + "/" not in part.leave
                         and (not top or here != part.root or d + "/" in top))
        for name in sorted(names):
            rel, path = base / name, here / name
            if part.only and not _hit(rel, part.only) or _hit(rel, part.leave) or name.endswith(("-wal", "-shm", "-journal")):
                continue
            try:
                mode = path.lstat().st_mode
            except OSError:
                continue
            if not stat.S_ISREG(mode):
                continue
            if any(fnmatch.fnmatchcase(bit.lower(), p) for bit in rel.parts for p in secret):
                left.append(f"{part.name}/{rel}")
                continue
            found.append((f"{part.name}/{rel}", path))
    return found, left


def read(path: Path) -> bytes:
    """A file as it is. A database comes out whole even while it is being written to, and never touches the disk on the way."""
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        if f.read(len(SQLITE)) != SQLITE:
            f.seek(0)
            return f.read()
    with sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=20) as src, sqlite3.connect(":memory:") as copy:
        src.backup(copy)
        data = bytearray(copy.serialize())
    src.close()
    copy.close()
    data[18:20] = b"\x01\x01"                                    # "no journal beside it": true for this copy; whoever opens it next switches back
    return bytes(data)


# -- the sealed file -----------------------------------------------------------------------------------
def _key(password: str, salt: bytes, n: int, r: int, p: int) -> ChaCha20Poly1305:
    return ChaCha20Poly1305(Scrypt(salt=salt, length=32, n=n, r=r, p=p).derive(password.encode("utf-8")))


class Sealer(io.RawIOBase):
    """What is written here goes into the file in sealed pieces."""

    def __init__(self, out, password: str):
        self.out, self.count, self.rest = out, 0, bytearray()
        salt, self.prefix = secrets.token_bytes(16), secrets.token_bytes(7)
        self.head = MAGIC + json.dumps({**SCRYPT, "salt": salt.hex(), "prefix": self.prefix.hex()}, sort_keys=True).encode() + b"\n"
        self.key = _key(password, salt, **SCRYPT)
        out.write(self.head)

    def writable(self) -> bool:
        return True

    def _seal(self, piece: bytes, last: bool) -> None:
        nonce = self.prefix + self.count.to_bytes(4, "big") + bytes([last])
        self.out.write(self.key.encrypt(nonce, piece, self.head))
        self.count += 1

    def write(self, data) -> int:
        self.rest += data
        while len(self.rest) > PIECE:                            # the last piece is kept back: it is sealed as the last
            self._seal(bytes(self.rest[:PIECE]), False)
            del self.rest[:PIECE]
        return len(data)

    def finish(self) -> None:
        self._seal(bytes(self.rest), True)
        self.rest.clear()


class Opener(io.RawIOBase):
    """The other way round. Nothing comes out of a piece before it is checked."""

    def __init__(self, src, password: str):
        self.src, self.count, self.have, self.ended = src, 0, b"", False
        if src.read(len(MAGIC)) != MAGIC:
            raise BackupError("this isn't a backup made by Cerys, or it is from a newer version")
        line = src.readline(1000)
        try:
            head = json.loads(line)
            n, r, p = (int(head[k]) for k in ("n", "r", "p"))
            salt, self.prefix = bytes.fromhex(head["salt"]), bytes.fromhex(head["prefix"])
            if not (1 << 14 <= n <= 1 << 20 and n & (n - 1) == 0 and 1 <= r <= 16 and 1 <= p <= 4 and len(salt) == 16 and len(self.prefix) == 7):
                raise ValueError
        except (ValueError, KeyError, TypeError):
            raise BackupError("the start of the file is damaged") from None
        self.head, self.key = MAGIC + line, _key(password, salt, n, r, p)
        self.next = src.read(PIECE + 16)

    def readable(self) -> bool:
        return True

    def _open(self) -> None:
        piece, self.next = self.next, self.src.read(PIECE + 16)
        last = not self.next
        try:
            self.have = self.key.decrypt(self.prefix + self.count.to_bytes(4, "big") + bytes([last]), piece, self.head)
        except InvalidTag:
            raise BackupError("wrong password, or the file is damaged" if self.count == 0 else "the file is damaged or cut off") from None
        self.count, self.ended = self.count + 1, last

    def read(self, size: int = -1) -> bytes:
        out = bytearray()
        while size < 0 or len(out) < size:
            if not self.have:
                if self.ended:
                    break
                self._open()
                continue
            take = len(self.have) if size < 0 else min(size - len(out), len(self.have))
            out += self.have[:take]
            self.have = self.have[take:]
        return bytes(out)

    def readinto(self, buffer) -> int:
        data = self.read(len(buffer))
        buffer[:len(data)] = data
        return len(data)


# -- making one ----------------------------------------------------------------------------------------
def make(target: Path, password: str, without: tuple[str, ...] = ()) -> dict:
    target = target.expanduser().absolute()
    folder, name = (target, f"cerys-{time.strftime('%Y-%m-%d-%H%M%S')}.backup") if target.is_dir() or not target.suffix else (target.parent, target.name)
    chosen = [p for p in parts() if p.name not in without]
    for p in chosen:
        if p.root.resolve() in (folder.resolve(), *folder.resolve().parents):
            raise BackupError(f"{folder} is inside what is backed up; choose another place")
    if (folder / name).exists():
        raise BackupError(f"{folder / name} is there already")
    listed, left, counts = [], [], {}
    for p in chosen:
        found, out = files_of(p)
        listed += found
        left += out
        if found:
            counts[p.name] = len(found)
    if not listed:
        raise BackupError("there is nothing to back up yet")
    new = not folder.exists()
    _folder(folder)
    fd, temp = tempfile.mkstemp(prefix=".cerys-", suffix=".part", dir=folder)          # 0600
    try:
        with os.fdopen(fd, "wb") as f:
            sealer = Sealer(f, password)
            missing = []
            with tarfile.open(fileobj=sealer, mode="w|", format=tarfile.PAX_FORMAT) as tar:
                def add(inside: str, data: bytes, when: float) -> None:
                    info = tarfile.TarInfo(inside)
                    info.size, info.mode, info.mtime = len(data), 0o600, int(when)
                    tar.addfile(info, io.BytesIO(data))
                add("manifest.json", json.dumps({"format": 1, "made": int(time.time()), "parts": counts}).encode(), time.time())
                for inside, path in listed:
                    try:
                        add(inside, read(path), path.stat().st_mtime)
                    except FileNotFoundError:
                        continue                                                  # gone since it was listed: a finished job, an old photo
                    except (OSError, sqlite3.Error) as exc:
                        missing.append(f"{inside} ({exc})")
            sealer.finish()
            f.flush()
            os.fsync(f.fileno())
        if missing:
            raise BackupError("these could not be read, so no backup was made:\n  " + "\n  ".join(missing[:20]))
        out = folder / name
        try:
            os.link(temp, out)                                                # never over something that is there
        except FileExistsError:
            raise BackupError(f"{out} is there already") from None
        except OSError:                                                       # a USB stick knows no such links
            if out.exists():
                raise BackupError(f"{out} is there already") from None
            shutil.copyfile(temp, out)
            os.chmod(out, 0o600)
    finally:
        os.unlink(temp)
        if new and not any(folder.iterdir()):
            folder.rmdir()
    return {"file": out, "parts": counts, "left": left, "size": out.stat().st_size}


def prune(folder: Path, keep: int) -> list[str]:
    """Only files with exactly the name this program gives them."""
    old = sorted((p for p in folder.iterdir() if NAME.fullmatch(p.name) and p.is_file() and not p.is_symlink()), key=lambda p: p.name)[:-keep]
    for p in old:
        p.unlink()
    return [p.name for p in old]


# -- opening one ---------------------------------------------------------------------------------------
def _safe(name: str, known: set[str]) -> PurePosixPath:
    rel = PurePosixPath(name)
    if rel.is_absolute() or ".." in rel.parts or "\\" in name or "\0" in name or len(rel.parts) < 2 or rel.parts[0] not in known:
        raise BackupError(f"there is a file in it that doesn't belong there: {name!r}")
    return rel


def _bytes(tar: tarfile.TarFile, info: tarfile.TarInfo) -> bytes:
    f = tar.extractfile(info)
    return f.read() if f else b""


def entries(path: Path, password: str):
    """(name, bytes, time) of every file in it, after the manifest. The caller sees the end only when all of it was checked."""
    known = {p.name for p in parts()}
    with open(path, "rb") as f:
        opener = Opener(f, password)
        try:
            with tarfile.open(fileobj=opener, mode="r|") as tar:
                first = tar.next()
                if first is None or first.name != "manifest.json" or not first.isreg():
                    raise BackupError("it has no list of what is in it")
                manifest = json.loads(_bytes(tar, first))
                if manifest.get("format") != 1:
                    raise BackupError("it is from a newer version of Cerys")
                while (info := tar.next()) is not None:
                    if not info.isreg():
                        raise BackupError(f"there is something in it that isn't a file: {info.name!r}")
                    yield _safe(info.name, known), _bytes(tar, info), info.mtime
        except tarfile.TarError:
            raise BackupError("the file is damaged") from None
        while opener.read(PIECE):                                             # to the very end: the last piece says that it is the last
            pass


def _sound(data: bytes) -> bool:
    """Is a database in it still one?"""
    if not data.startswith(SQLITE):
        return True
    db = sqlite3.connect(":memory:")
    try:
        db.deserialize(data)
        return db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    except sqlite3.Error:
        return False
    finally:
        db.close()


def check(path: Path, password: str) -> dict[str, tuple[int, int]]:
    counts: dict[str, tuple[int, int]] = {}
    for rel, data, _ in entries(path, password):
        if not _sound(data):
            raise BackupError(f"the database {rel} in it is broken")
        files, size = counts.get(rel.parts[0], (0, 0))
        counts[rel.parts[0]] = (files + 1, size + len(data))
    return counts


def _folder(path: Path) -> None:
    """A folder and the ones above it, each for the owner only (mkdir(parents=True) gives the mode to the last one alone)."""
    for step in reversed((path, *path.parents)):
        if not step.exists():
            step.mkdir(mode=0o700)


def _write(path: Path, data: bytes, when: float) -> None:
    _folder(path.parent)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    os.utime(path, (when, when))


def unpack(path: Path, password: str, folder: Path) -> dict[str, tuple[int, int]]:
    """All of it in a new folder. When something is wrong with the file, the folder is gone again."""
    folder = folder.expanduser().absolute()
    if folder.exists() and any(folder.iterdir()):
        raise BackupError(f"{folder} isn't empty; nothing in it was touched")
    new = not folder.exists()
    _folder(folder)
    os.chmod(folder, 0o700)
    counts: dict[str, tuple[int, int]] = {}
    try:
        for rel, data, when in entries(path, password):
            _write(folder / rel, data, when)
            files, size = counts.get(rel.parts[0], (0, 0))
            counts[rel.parts[0]] = (files + 1, size + len(data))
    except BaseException:
        for child in folder.iterdir():
            shutil.rmtree(child) if child.is_dir() else child.unlink()
        if new:
            folder.rmdir()
        raise
    return counts


def running() -> list[str]:
    """What must be closed first: a database that is swapped under a program that has it open is lost."""
    busy = []
    with socket.socket() as s:
        s.settimeout(1)
        if s.connect_ex(("127.0.0.1", int(os.environ.get("CERYS_BRAIN_PORT") or 8190))) == 0:
            busy.append("her brain (systemctl --user stop cerys)")
    for name, how in (("cerysd", "the kernel (pkill -x cerysd)"), ("cerys-cockpit", "the app (cerys-desktop cockpit --stop)")):
        if subprocess.run(["pgrep", "-u", str(os.getuid()), "-x", name[:15]], capture_output=True).returncode == 0:
            busy.append(how)
    return busy


BESIDE = {"settings.toml", "system_prompt.md", "cerys_persona.md"}       # they belong to the version of the program: put beside, not over


def put_back(path: Path, password: str, only: tuple[str, ...] = ()) -> dict:
    """Everything is unpacked and checked first. Then each file goes to its place, and what was there goes to <folder>.before-<time>."""
    if busy := running():
        raise BackupError("close these first: " + ", ".join(busy))
    places = {p.name: p.root for p in parts()}
    stamp, moved, count, beside = time.strftime("%Y%m%d-%H%M%S"), [], 0, []
    _folder(HOME / ".cache")
    with tempfile.TemporaryDirectory(prefix="cerys-restore-", dir=HOME / ".cache") as temp:      # 0700, and gone afterwards
        there = Path(temp) / "all"
        unpack(path, password, there)
        for f in (p for p in there.rglob("*") if p.is_file()):
            if not _sound(f.read_bytes()):
                raise BackupError(f"the database {f.relative_to(there)} in it is broken; nothing was put back")
        for f in sorted(p for p in there.rglob("*") if p.is_file()):
            rel = f.relative_to(there)
            part, inner = rel.parts[0], Path(*rel.parts[1:])
            if only and part not in only:
                continue
            root = places[part]
            goal = root / inner
            if part == "settings" and inner.name in BESIDE:
                goal = goal.with_name(goal.name + ".from-backup")
                beside.append(str(goal))
                goal.unlink(missing_ok=True)
            for step in (goal, *goal.parents):
                if step == root.parent:
                    break
                if step.is_symlink():
                    raise BackupError(f"{step} is a link now; {count} files were put back before it, the old ones are in {', '.join(moved) or 'their places'}")
            aside = root.with_name(f"{root.name}.before-{stamp}")
            for old in (goal, *(goal.with_name(goal.name + end) for end in ("-wal", "-shm", "-journal"))):     # an old journal would spoil the database
                if old.exists():
                    to = aside / old.relative_to(root)
                    _folder(to.parent)
                    os.rename(old, to)
                    if str(aside) not in moved:
                        moved.append(str(aside))
            _folder(goal.parent)
            shutil.move(f, goal)
            count += 1
    return {"count": count, "moved": moved, "beside": beside}


# -- the command ---------------------------------------------------------------------------------------
def password_from(args, twice: bool) -> str:
    if args.password_file:
        path = Path(args.password_file).expanduser()
        try:
            info = path.stat()
            text = path.read_text(encoding="utf-8").rstrip("\r\n")
        except OSError as exc:
            raise BackupError(f"the password file can't be read: {exc.strerror}") from None
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise BackupError(f"others can read {path}: chmod 600 it first")
    else:
        text = getpass.getpass("Password for the backup: ")
        if twice and text != getpass.getpass("Once more: "):
            raise BackupError("the two weren't the same")
    if twice and len(text) < SHORTEST:
        raise BackupError(f"at least {SHORTEST} characters, please: somebody who has the file can try as long as they like")
    if not text:
        raise BackupError("no password")
    return text


def big(size: float) -> str:
    for unit in ("bytes", "KB", "MB", "GB"):
        if size < 1000 or unit == "GB":
            return f"{size:.0f} {unit}" if unit == "bytes" else f"{size:.1f} {unit}"
        size /= 1000
    return ""


def tell(counts: dict[str, tuple[int, int]]) -> None:
    titles = {p.name: p.title for p in parts()}
    for name, (files, size) in counts.items():
        print(f"  {name:11} {files:6} files {big(size):>10}   {titles[name]}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="what", required=True)
    names = [p.name for p in parts()]
    m = sub.add_parser("make", help="make a backup")
    m.add_argument("place", type=Path, help="a folder, or the new file")
    m.add_argument("--without", action="append", default=[], choices=names, help="leave a part out")
    m.add_argument("--keep", type=int, default=0, metavar="N", help="then delete all but the newest N backups in that folder")
    c = sub.add_parser("check", help="read all of a backup, write nothing")
    r = sub.add_parser("restore", help="get things back")
    how = r.add_mutually_exclusive_group(required=True)
    how.add_argument("--to", type=Path, metavar="FOLDER", help="unpack in a new folder")
    how.add_argument("--put-back", action="store_true", help="put everything in its place")
    r.add_argument("--only", action="append", default=[], choices=names, help="with --put-back: just this part")
    for p in (c, r):
        p.add_argument("file", type=Path)
    for p in (m, c, r):
        p.add_argument("--password-file", metavar="FILE", help="read the password from a file that only you can open")
    args = ap.parse_args(argv)
    os.umask(0o077)
    try:
        if args.what == "make":
            if args.keep < 0:
                raise BackupError("--keep needs a number above 0")
            done = make(args.place, password_from(args, True), tuple(args.without))
            print(f"made {done['file']} ({big(done['size'])})")
            for name, files in done["parts"].items():
                print(f"  {name:11} {files:6} files")
            if done["left"]:
                print(f"left out, because the name says that it holds a secret ({len(done['left'])}): " + ", ".join(done["left"][:10]) + (" ..." if len(done["left"]) > 10 else ""))
            if done["file"].stat().st_dev == HOME.stat().st_dev:
                print("It is on the same disk as the originals. Copy it to another one: a backup that dies with the computer is none.")
            print("Without the password nobody can open it, you neither. Try it now: scripts/backup.py check " + str(done["file"]))
            if args.keep and (gone := prune(done["file"].parent, args.keep)):
                print("deleted older ones: " + ", ".join(gone))
        elif args.what == "check":
            counts = check(args.file.expanduser(), password_from(args, False))
            print("it opens, and all of it is as it was made:")
            tell(counts)
        elif args.to:
            counts = unpack(args.file.expanduser(), password_from(args, False), args.to)
            print(f"unpacked in {args.to}, NOT encrypted there; delete the folder when you are done:")
            tell(counts)
        else:
            done = put_back(args.file.expanduser(), password_from(args, False), tuple(args.only))
            print(f"{done['count']} files are back in their places.")
            if done["moved"]:
                print("What was there before is in: " + ", ".join(done["moved"]))
            for path in done["beside"]:
                print(f"compare by hand, it belongs to the version of the program: {path}")
            print("Now start her again: systemctl --user start cerys")
    except BackupError as exc:
        print(f"backup: {exc}", file=sys.stderr)
        return 1
    except FileNotFoundError as exc:
        print(f"backup: {exc.filename} isn't there", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
