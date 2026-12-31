"""Hands v1: Cerys acting on the owner's computers.

The brain runs on the workstation ("desktop"). Hands give her the machine itself, as the owner's own user,
instead of a sandbox folder (the old background replies ran her in a throwaway HOME/root, which is why
"read that folder" failed):

- list / read / search files anywhere under the configured roots (default: the home folder and a few
  system folders), except private places (`private_reason`): hidden entries directly in the home folder
  not in `hidden_allow`, key/credential folders anywhere (.ssh, .gnupg, browser profiles, shell
  history, ...), and names on the privacy exclusion list;
- run commands: in trust mode ([permissions] mode = "trust"): commands run
  straight away, with shell support when needed, in a transient systemd user unit with a time limit.
  Only the hard floor waits for the owner's confirmation tap: disk wipes/formatting, deleting root/home/
  system paths, shutdown/reboot/suspend, network teardown, destructive git, and key/secret files.
  sudo/su/doas/pkexec are refused (they run those themselves). The presets careful and moderate run only what is on
  the read-only allowlist and ask for the rest; the owner's own list allows, asks or blocks (scripts/freedom.py);
- desktop GUI control (server/tools/gui.py): open apps/URLs, list/focus/close windows, type, press
  keys, move/click, clipboard, screenshots (Hyprland/Wayland; wtype/ydotool for typing and clicks);
- every action is appended to an owner-only audit log (time, host, tool, target, outcome), pruned by the
  privacy retention and removed by Forget everything.

Other computers (the laptop) will get hands over SSH with a dedicated key in a later step. Nothing here
talks to the network.
"""
from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path

from . import net_log, permissions
from .config import DATA_DIR, PRIVACY, is_excluded, settings

eyes = permissions._load_rule("screen")       # waiting until the screen shows what she did; the Repls use the same file


class HandsError(Exception):
    """A refusal or failure whose message is safe to show to the model and the owner."""


DEFAULTS = {
    "enabled": True,
    # Where Cerys may read. Widen on purpose in settings.toml, never by switching the checks off.
    "roots": ["~", "/etc", "/var/log", "/opt", "/srv", "/usr/share", "/mnt", "/media", "/tmp"],
    # Hidden entries directly in the home folder are private, except these (relative to home).
    # Trust mode: normal app/config/state folders are open; key folders and secret names below stay off limits.
    "hidden_allow": [".config", ".local", ".cache", ".bashrc", ".profile", ".zshrc", ".zprofile",
                     ".gitconfig", ".gitignore", ".xinitrc", ".Xresources", ".xsession", ".inputrc",
                     ".vimrc", ".tmux.conf", ".editorconfig", ".cargo", ".rustup", ".nvm", ".bun", ".deno",
                     ".icons", ".themes", ".fonts"],
    # Folders that hold keys, wherever they are.
    "secret_dirs": [".ssh", ".gnupg", ".aws", ".azure", ".kube", ".docker", ".password-store", ".pki",
                    ".mozilla", ".thunderbird", ".git-credentials", ".bash_history", ".zsh_history",
                    ".python_history", ".node_repl_history", "google-chrome", "chromium", "BraveSoftware",
                    "keyrings"],
    # File/folder name patterns that usually hold secrets, on top of [privacy] excluded_names.
    "excluded_extra": ["*creds*", "*apikey*", "*api_key*", "*api-key*", "*api.txt", "*passw*", "*pwd*",
                       "*sshkey*", "*ssh_key*", "*ssh-key*", "*token.txt", "*tokens.txt", "*.token",
                       "*.gpg", "*.asc", "*.age", "*.ovpn", "*.jks", "*.keystore", "*wallet*", "*mnemonic*",
                       "*private*", "*.db", "*.db-wal", "*.db-shm", "*.db-journal", "*.sqlite", "*.sqlite3"],
    # Folders whose own name only sounds like a secret, by their exact path. What is in them is checked as everywhere.
    "not_private": [],
    "deny_paths": [],            # more private folders, absolute or ~/...
    "read_max_lines": 400,
    "read_max_chars": 60000,
    "list_max_entries": 300,
    "search_max_results": 200,
    "search_time_s": 8,
    "search_max_files": 20000,
    "search_max_file_mb": 2,
    "command_timeout_s": 30,
    "confirmed_timeout_s": 120,
    "output_max_chars": 12000,
    "audit_max_lines": 5000,
    "unit_prefix": "cerys-hand",
    # Other computers with hands over SSH (see server/hands_remote.py, scripts/hands_agent.py). Empty = desktop only.
    "hosts": {},
}
H = DEFAULTS | settings.get("hands", {})
HOME = Path.home()
AUDIT_PATH = DATA_DIR / "hands_audit.jsonl"
SYSTEMD_RUN = shutil.which("systemd-run")       # tests set this to None (plain subprocess)
LOCAL_NAMES = {"desktop", "workstation", "pc", "computer", "home", "local", "localhost", "this", "here",
               "tower", "main"}
NOISE_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", ".mypy_cache", ".pytest_cache",
              "target", "dist", "build", ".cache", ".tox", ".next", "nimcache"}
_audit_lock = threading.Lock()


# --- hosts ------------------------------------------------------------------------------------------

def resolve_host(host: str | None) -> str:
    h = (host or "desktop").strip().lower()
    if h in LOCAL_NAMES or h == socket.gethostname().lower():
        return "desktop"
    hosts = H.get("hosts") or {}
    if isinstance(hosts, dict):
        for name, cfg in hosts.items():
            key = str(name).strip().lower()
            cfg = cfg if isinstance(cfg, dict) else {}
            aliases = [str(a).strip().lower() for a in (cfg.get("aliases") or [])]
            ssh_dest = str(cfg.get("ssh") or "").strip().lower()
            if h == key or h in aliases or (ssh_dest and h == ssh_dest):
                return key
    connected = ["desktop"] + (list(hosts) if isinstance(hosts, dict) else [])
    raise HandsError(f"I can't reach '{host}' yet: only the desktop is connected to me right now "
                     f"(connected: {', '.join(str(x) for x in connected)}).")


# --- paths --------------------------------------------------------------------------------------------

def _norm(p: str | Path) -> Path:
    return Path(os.path.normpath(os.path.expanduser(str(p))))


def _under(p: Path, root: Path) -> bool:
    return p == root or p.is_relative_to(root)


def _excluded(name: str) -> bool:
    low = name.lower()
    return is_excluded(name) or any(fnmatch.fnmatchcase(low, pat.lower()) for pat in H["excluded_extra"])


def _roots() -> list[Path]:
    out: list[Path] = []
    for r in H["roots"]:
        for p in (_norm(r), Path(os.path.realpath(_norm(r)))):
            if p not in out:
                out.append(p)
    return out


def expand(path: str, base: Path | None = None) -> Path:
    """An absolute, normalised path: ~ expanded, relative paths taken from `base` (default: home)."""
    if not isinstance(path, str) or not path.strip():
        raise HandsError("a path is required")
    if "\x00" in path:
        raise HandsError("invalid path")
    p = Path(os.path.expanduser(path.strip()))
    if not p.is_absolute():
        p = (base or HOME) / p
    return Path(os.path.normpath(p))


BLOCKED = "it is in a folder that the user's own list blocks"


def private_reason(p: Path) -> str | None:
    """Why this absolute, normalised path is private, or None if Cerys may read it."""
    if permissions.freedom.blocks_folder(p):
        return BLOCKED
    for d in H["deny_paths"]:
        if _under(p, _norm(d)):
            return "it is in a private folder"
    if why := permissions.sensitive.reason(p, allowed=[_norm(d) for d in H["not_private"]]):
        return why
    if _under(p, HOME) and p != HOME:
        rel = p.relative_to(HOME)
        if rel.parts[0].startswith(".") and not any(_under(rel, Path(a)) for a in H["hidden_allow"]):
            return "hidden folders in the home folder hold keys, tokens and history"
    for i, part in enumerate(p.parts[1:], 2):
        if part in H["secret_dirs"]:
            return f"'{part}' holds keys"
        if _excluded(part) and Path(*p.parts[:i]) not in [_norm(d) for d in H["not_private"]]:
            return f"'{part}' looks like it holds secrets (privacy exclusion list)"
    return None


def path_status(path: str, base: Path | None = None) -> tuple[str, str, Path]:
    """("ok" | "outside" | "private", reason, real path) for reading `path`."""
    asked = expand(path, base)
    real = Path(os.path.realpath(asked))
    roots = _roots()
    for p in (asked, real):
        why = private_reason(p)
        if why:
            return "private", f"I don't read {asked}: {why}", real
    for p in (asked, real):
        if not any(_under(p, r) for r in roots):
            return "outside", f"{p} is outside the folders I read on my own ({', '.join(H['roots'])})", real
    return "ok", "", real


def check_read(path: str, base: Path | None = None) -> Path:
    status, reason, real = path_status(path, base)
    if status == "private" and reason.endswith(BLOCKED):
        raise HandsError(reason + ". Don't look for another way; tell them that their list stops it (Settings > How free she is).")
    if status == "private":
        raise HandsError(reason + ". If you really need it, ask me to run a command for it and confirm on the phone.")
    if status == "outside":
        raise HandsError(reason + ". I can run a command for it after you confirm, or the list can be widened.")
    return real


def suggest(path: str, limit: int = 5, base: Path | None = None) -> list[str]:
    """Same-named folders/files near home, for a path that doesn't exist ("the cerys-desktop folder on the desktop"
    means ~/cerys-desktop, not ~/Desktop/cerys-desktop). Looks two levels deep, skipping private and noise folders."""
    name = Path(path.rstrip("/")).name.lower()
    if not name:
        return []
    start = base or HOME
    found: list[str] = []
    level = [start]
    for _depth in range(3):
        nxt = []
        for d in level:
            try:
                with os.scandir(d) as it:
                    entries = list(it)
            except OSError:
                continue
            for e in entries:
                p = Path(e.path)
                if e.name in NOISE_DIRS or e.name.startswith(".") or private_reason(p):
                    continue
                if e.name.lower() == name:
                    found.append("~/" + str(p.relative_to(HOME)) if _under(p, HOME) else str(p))
                    if len(found) >= limit:
                        return found
                if e.is_dir(follow_symlinks=False):
                    nxt.append(p)
        level = nxt[:400]
    return found


def _missing(path: str) -> HandsError:
    hits = suggest(path)
    if hits:
        return HandsError(f"{path} doesn't exist. Same name nearby: {', '.join(hits)}")
    return HandsError(f"{path} doesn't exist")


# --- reading ------------------------------------------------------------------------------------------

def _human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def list_dir(path: str) -> str:
    folder = check_read(path)
    if not folder.exists():
        raise _missing(path)
    if not folder.is_dir():
        raise HandsError(f"{path} is a file, not a folder (read it with read_host_file)")
    try:
        with os.scandir(folder) as it:
            entries = sorted(it, key=lambda e: (not e.is_dir(), e.name.lower()))
    except PermissionError:
        raise HandsError(f"permission denied for {folder}")
    rows: list[str] = []
    private = more = n_dirs = n_files = n_links = 0
    for e in entries:
        child = folder / e.name
        target = Path(os.path.realpath(child)) if e.is_symlink() else child
        if private_reason(child) or private_reason(target):
            private += 1
            continue
        try:     # counted before the cap, so the totals are exact even when the listing is cut short
            if e.is_symlink():
                n_links += 1
            elif e.is_dir(follow_symlinks=False):
                n_dirs += 1
            else:
                n_files += 1
        except OSError:
            n_files += 1
        if len(rows) >= H["list_max_entries"]:
            more += 1
            continue
        try:
            st = e.stat(follow_symlinks=False)
            when = time.strftime("%Y-%m-%d", time.localtime(st.st_mtime))
            if e.is_symlink():
                rows.append(f"{e.name} -> {os.readlink(child)}")
            elif e.is_dir(follow_symlinks=False):
                rows.append(f"{e.name}/  {when}")
            else:
                rows.append(f"{e.name}  {_human(st.st_size)}  {when}")
        except OSError:
            rows.append(f"{e.name}  (unreadable)")
    # Exact counts up front: she says "how many" from these, never by counting the listing (she once said 16 for 19).
    parts = [f"{n_dirs} folder{'s' if n_dirs != 1 else ''}", f"{n_files} file{'s' if n_files != 1 else ''}"]
    if n_links:
        parts.append(f"{n_links} link{'s' if n_links != 1 else ''}")
    head = (f"{folder}: {len(rows) + more} entries ({', '.join(parts)})"
            + (f", {private} private not shown" if private else ""))
    if not rows:
        return head + "\n(empty)" if not private else head
    return "\n".join([head, *rows] + ([f"... and {more} more"] if more else []))


def read_text(path: str, start_line: int = 1, max_lines: int = 200) -> str:
    f = check_read(path)
    if not f.exists():
        raise _missing(path)
    if f.is_dir():
        raise HandsError(f"{path} is a folder (list it with list_dir)")
    if not f.is_file():
        raise HandsError(f"{path} is not a regular file")
    size = f.stat().st_size
    try:
        with open(f, "rb") as fh:
            head = fh.read(8192)
    except PermissionError:
        raise HandsError(f"permission denied for {f}")
    if b"\x00" in head:
        return f"{f}: a binary file ({_human(size)}), not shown as text."
    start = max(1, int(start_line or 1))
    count = max(1, min(int(max_lines or 200), H["read_max_lines"]))
    out: list[str] = []
    chars = 0
    total: int | None = 0
    more = False
    with open(f, encoding="utf-8", errors="replace") as fh:
        for n, line in enumerate(fh, 1):
            total = n
            if n < start:
                continue
            if len(out) < count and chars + len(line) <= H["read_max_chars"]:
                out.append(line.rstrip("\n"))
                chars += len(line)
                continue
            more = True
            if size > 20_000_000:          # don't count every line of a huge file
                total = None
                break
    if total is not None and start > total:
        return f"{f}: the file has only {total} lines."
    end = start + len(out) - 1
    of = f"of {total}" if total is not None else "of a large file"
    header = f"{f} (lines {start}-{end} {of}, {_human(size)})"
    if more:
        header += f"; more after line {end}: call again with start_line={end + 1}"
    return header + "\n" + "\n".join(out)


def search(path: str, pattern: str, file_glob: str = "", regex: bool = False, max_results: int = 50) -> str:
    root = check_read(path)
    if not root.exists():
        raise _missing(path)
    if not pattern:
        raise HandsError("a search pattern is required")
    if regex:
        try:                             # it can be told to stop, so a pattern like (a+)+$ can't freeze the brain
            import regex as engine
            give_up = {"timeout": 1.0}
        except ImportError:              # the laptop's helper has only the standard library, and is a process of its own
            if re.search(r"\([^()]*[+*?{][^()]*\)[+*?{]|\\[1-9]|\(\?[=!<]", pattern):
                raise HandsError("that regular expression needs the regex module; use a simpler pattern")
            engine, give_up = re, {}
        try:
            rx = engine.compile(pattern, engine.IGNORECASE)
        except engine.error as e:
            raise HandsError(f"bad regular expression: {e}")

        def match(s: str) -> bool:
            try:
                return rx.search(s, **give_up) is not None
            except TimeoutError:
                raise HandsError("that regular expression takes too long; use a simpler one") from None
    else:
        needle = pattern.lower()
        match = lambda s: needle in s.lower()               # noqa: E731
    limit = max(1, min(int(max_results or 50), H["search_max_results"]))
    deadline = time.monotonic() + H["search_time_s"]
    max_bytes = int(H["search_max_file_mb"] * 1024 * 1024)
    hits: list[str] = []
    scanned = private = 0
    stopped = ""

    def scan(fp: Path, shown: str) -> None:
        nonlocal scanned
        scanned += 1
        try:
            if fp.stat().st_size > max_bytes:
                return
            data = fp.read_bytes()
        except OSError:
            return
        if b"\x00" in data[:8192]:
            return
        for i, line in enumerate(data.decode("utf-8", errors="replace").splitlines(), 1):
            if match(line[:2000]):
                hits.append(f"{shown}:{i}: {line.strip()[:200]}")
                if len(hits) >= limit:
                    return

    if root.is_file():
        scan(root, root.name)
    else:
        for dirpath, dirnames, filenames in os.walk(root):
            dp = Path(dirpath)
            keep = []
            for d in dirnames:
                sub = dp / d
                if d in NOISE_DIRS or sub.is_symlink():
                    continue
                if private_reason(sub):
                    private += 1
                    continue
                keep.append(d)
            dirnames[:] = sorted(keep)
            for name in sorted(filenames):
                fp = dp / name
                if file_glob and not fnmatch.fnmatch(name, file_glob):
                    continue
                if fp.is_symlink():
                    continue
                if private_reason(fp):
                    private += 1
                    continue
                if scanned >= H["search_max_files"]:
                    stopped = "file limit"
                elif time.monotonic() > deadline:
                    stopped = "time limit"
                elif len(hits) >= limit:
                    stopped = "result limit"
                if stopped:
                    break
                scan(fp, str(fp.relative_to(root)))
            if stopped:
                break
    if len(hits) >= limit and not stopped:
        stopped = "result limit"
    notes = [f"{scanned} files searched"]
    if private:
        notes.append(f"{private} private items skipped")
    if stopped:
        notes.append(f"stopped at the {stopped}")
    head = f"{len(hits)} matches for {pattern!r} in {root} ({', '.join(notes)})"
    return head + ("\n" + "\n".join(hits) if hits else "")


# --- commands -----------------------------------------------------------------------------------------

REFUSE = {"sudo", "su", "doas", "pkexec", "run0", "sudoedit", "visudo", "passwd", "chpasswd"}
# Characters that only mean something to a shell. Auto commands run as argv without a shell, so wildcards
# like `find . -name "*.md"` are passed literally (which is what find wants) and need no confirmation.
SHELL_CHARS = set("|;&<>$`(){}!#\\\n")


class _NeedsConfirm(Exception):
    pass


class _Options:
    """What a program may be given in ask mode without a tap: these options, spelled out. Every other one means a tap, because an option can name a file
    to read (`date -f`), one to write (`ss -D`) or a whole tree (`grep -rs`), and a list of the bad ones is never complete."""

    def __init__(self, flags: str = "", long: str = "", values: str = ""):
        self.flags, self.long, self.values = frozenset(flags), frozenset(long.split()), frozenset(values.split())      # values: the next word belongs to it

    def read(self, args: list[str]) -> tuple[list[str], set[str]]:
        """(the words that aren't options, the options)."""
        words, seen, i = [], set(), 0
        while i < len(args):
            arg = args[i]
            i += 1
            if arg == "--":
                return words + args[i:], seen
            if arg == "-" or not arg.startswith("-"):
                words.append(arg)
            elif arg.startswith("--"):
                name, has_value, _ = arg.partition("=")
                if name in self.values:
                    i += not has_value
                elif name not in self.long:                          # also a shortened one: --recurs is --recursive
                    raise _NeedsConfirm(f"an option I don't know as harmless ({name})")
                seen.add(name)
            else:
                for at, letter in enumerate(arg[1:], 1):             # -la is -l and -a; -n5 is -n with 5
                    seen.add(f"-{letter}")
                    if f"-{letter}" in self.values:
                        i += at == len(arg) - 1
                        break
                    if letter not in self.flags:
                        raise _NeedsConfirm(f"an option I don't know as harmless (-{letter})")
        return words, seen


def _files(flags: str = "", long: str = "", values: str = ""):
    """For a program whose words are the files it reads: they are looked at, each one."""
    options = _Options(flags, long, values)
    return lambda args: options.read(args)[0]


def _info(flags: str = "", long: str = "", values: str = "", words: str = ""):
    """For a program that tells something about the computer. `words`: what may stand beside the options, as a pattern; nothing if it is empty."""
    options, pattern = _Options(flags, long, values), re.compile(words)

    def check(args: list[str]) -> list[str]:
        if odd := next((w for w in options.read(args)[0] if not pattern.fullmatch(w)), None):
            raise _NeedsConfirm(f"more than looking something up ({odd})")
        return []
    return check


def _verb(allowed: str, flags: str = "", long: str = "", values: str = ""):
    """For a program with commands of its own (`docker ps`): only the ones that look."""
    options, verbs = _Options(flags, long, values), frozenset(allowed.split())

    def check(args: list[str]) -> list[str]:
        words, _ = options.read(args)
        if not words or words[0] not in verbs:
            raise _NeedsConfirm(f"not one of the commands that only look ({words[0] if words else 'none given'})")
        return []
    return check


_GREP = _Options("EFGPivwxycLlqosbHhnTUa0123456789",
                 "--extended-regexp --fixed-strings --basic-regexp --perl-regexp --ignore-case --no-ignore-case --invert-match --word-regexp --line-regexp --count --color "
                 "--colour --files-with-matches --files-without-match --only-matching --quiet --silent --no-messages --with-filename --no-filename --line-number --text",
                 "-e --regexp -m --max-count -A -B -C --after-context --before-context --context --label")


def _grep(args: list[str]) -> list[str]:
    words, seen = _GREP.read(args)                                   # no -r: search_files does that, past the private places
    return words if seen & {"-e", "--regexp"} else words[1:]         # else the first word is what it looks for


_FIND_TESTS = frozenset("-name -iname -path -ipath -regex -iregex -type -xtype -size -mtime -mmin -atime -amin -ctime -cmin -newer -user -group -perm -links -maxdepth -mindepth".split())
_FIND_WORDS = frozenset("-print -print0 -ls -empty -not -o -or -a -and -prune -xdev -mount -depth -readable -writable -executable -true -false".split())


def _find(args: list[str]) -> list[str]:
    i = 0
    while i < len(args) and args[i] in ("-H", "-L", "-P"):
        i += 1
    start = i
    while i < len(args) and not args[i].startswith("-"):
        i += 1
    paths = args[start:i]
    while i < len(args):
        if args[i] in _FIND_TESTS:
            i += 2
        elif args[i] in _FIND_WORDS:
            i += 1
        else:
            raise _NeedsConfirm(f"find with something I don't know as harmless ({args[i]})")
    return paths


_GIT_SHOW = ("--stat --shortstat --numstat --summary --name-only --name-status --oneline --graph --decorate --no-decorate --all --branches --tags --remotes --patch --no-patch "
             "--color --no-color --word-diff --color-words --minimal --histogram --patience --abbrev-commit --abbrev --no-merges --merges --first-parent --reverse --follow --date "
             "--pretty --format --diff-filter --unified --ignore-all-space --ignore-space-change --ignore-blank-lines --check --full-index --raw --relative --no-ext-diff "
             "--no-textconv --no-renames --find-renames --topo-order --date-order --left-right --cherry-pick --text --exit-code --quiet --compact-summary --dirstat --cached "
             "--staged --merge-base")
_GIT_WHICH = "-n --max-count --skip --since --until --after --before --author --committer --grep -S -G"
_GIT = {
    "status": _Options("sbuvznoalrm", "--short --branch --porcelain --long --show-stash --untracked-files --ignored --ahead-behind --verbose"),
    "log": _Options("pusvwbaMCRzciEFPmt0123456789", _GIT_SHOW, _GIT_WHICH),
    "show": _Options("pusvwbaMCRzciEFPmt0123456789", _GIT_SHOW, _GIT_WHICH),
    "diff": _Options("puswbaMCRz0123456789", _GIT_SHOW, "-U -S -G"),
    "rev-parse": _Options("q", "--show-toplevel --abbrev-ref --short --verify --git-dir --git-common-dir --is-inside-work-tree --is-bare-repository --show-prefix --show-cdup "
                               "--symbolic-full-name --all --branches --tags --quiet"),
    "ls-files": _Options("cdmosuktvz", "--cached --deleted --modified --others --stage --unmerged --exclude-standard --full-name --error-unmatch --directory"),
    "blame": _Options("lwsefnMCtp0123456789", "--porcelain --line-porcelain --show-name --show-number --show-email --date --root --color-lines --color-by-age", "-L"),
    "describe": _Options("", "--tags --always --dirty --long --all --abbrev --exact-match --contains --first-parent", "--match"),
    "shortlog": _Options("snec0123456789", "--summary --numbered --email --committer --no-merges --all", "--since --until"),
    "branch": _Options("arvl", "--all --remotes --list --show-current --merged --no-merged --contains"),
    "tag": _Options("ln0123456789", "--list"),
}


def _git(args: list[str]) -> list[str]:
    paths, i = [], 0
    while i < len(args) and args[i].startswith("-"):
        if args[i] == "-C" and i + 1 < len(args):
            paths.append(args[i + 1])
            i += 2
        elif args[i] in ("--no-pager", "-P"):
            i += 1
        else:
            raise _NeedsConfirm("git with global options")
    sub, rest = (args[i], args[i + 1:]) if i < len(args) else ("", [])
    if sub == "stash" and rest == ["list"]:
        return paths
    if sub not in _GIT:
        raise _NeedsConfirm(f"git {sub or '(no command)'} isn't read-only")
    words, _ = _GIT[sub].read(rest)
    if words and sub in ("branch", "tag"):
        raise _NeedsConfirm(f"git {sub} that may change one")
    # `git diff a b` also compares two files outside any repository, and `git show HEAD:.env` prints one: so each word counts as a path too.
    base = os.path.join(*paths) if paths else ""
    return paths + [os.path.join(base, os.path.expanduser(part)) for word in words for part in {word, word.partition(":")[2] or word}]


def _git_folder(args: list[str]) -> str:
    """Where git works: each -C counts from the one before."""
    folder = "."
    while args[:1] and args[0].startswith("-"):
        folder, args = (os.path.join(folder, os.path.expanduser(args[1])), args[2:]) if args[0] == "-C" else (folder, args[1:])
    return folder


def _git_starts_programs(folder: Path) -> str:
    """The setting of this repository that makes git start a program, or empty. A folder that came from somewhere else can bring its own .git/config, and
    then `git status` runs what stands in it. The settings in their own ~/.gitconfig are theirs and don't count. This question itself starts nothing."""
    if not folder.is_dir():
        return ""                                                    # git says so itself
    try:
        asked = subprocess.run(["git", "config", "--list", "--show-scope", "--name-only", "-z"], cwd=folder, env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": str(HOME)},
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return "settings that can't be read"
    parts = asked.stdout.decode("utf-8", errors="replace").split("\0")
    return next((name for scope, name in zip(parts[::2], parts[1::2]) if scope in ("local", "worktree") and _GIT_RUNS.match(name)), "")


_GIT_RUNS = re.compile(r"(?i)(?:core\.(?:fsmonitor|hookspath|pager|editor|sshcommand|askpass|gitproxy|worktree|attributesfile|alternaterefscommand)|pager\..*|interactive\.difffilter|"
                       r"diff\.external|diff\..*\.(?:command|textconv)|filter\..*\.(?:clean|smudge|process)|gpg\..*|include\.path|includeif\..*)$")


def _ps(args: list[str]) -> list[str]:
    for n, arg in enumerate(args):                                   # `ps auxe` prints every program's variables, and keys are in there
        before = args[n - 1] if n else ""
        if not arg.startswith("-") and "e" in arg and not re.match(r"-\w*[oOpCuUgGt]$|--\w+$", before) or "environ" in arg:
            raise _NeedsConfirm("ps that shows the variables programs were started with")
    _Options("eAadfFjlyLTMHwcNauxrvsmhkSnXZ", "--forest --no-headers --headers --deselect", "-o -O -p -C -u -U -g -G -t --sort --pid --ppid --format --user --cols --columns --width").read(args)
    return []


_COUNT = "-n -c --lines --bytes"
_IP_LOOKS = re.compile(r"(?:a|addr|address|l|link|r|route|n|neigh|neighbour|neighbor|rule|maddr)(?: (?:show|list|ls|get)(?: .*)?)?")


def _ip(args: list[str]) -> list[str]:
    words = [a for a in args if a not in ("-4", "-6", "-br", "-brief", "-c", "-color", "-color=never", "-o", "-oneline", "-s", "-stats", "-j", "-json", "-p", "-pretty", "-d", "-details")]
    if any(w.startswith("-") for w in words) or words and not _IP_LOOKS.fullmatch(" ".join(words)):
        raise _NeedsConfirm("ip that does more than show")
    return []


def _pacman(args: list[str]) -> list[str]:
    if not re.fullmatch(r"-(?:Q[ilsemokdtu]*|S[sil])q?", args[0] if args else "") or any(a.startswith("-") for a in args[1:]):
        raise _NeedsConfirm("pacman that installs or removes, or with an option I don't know")
    return []


# What runs without a tap in ask mode: a program, and what it may be given. Not named here means a tap.
SAFE = {
    "ls": _files("aAbBcCdfFgGhHiklLmnNopqrsStuUvxXZ1", "--all --almost-all --human-readable --size --reverse --color --classify --directory --group-directories-first --time-style --sort "
                                                         "--time --full-time --inode --si --file-type", "-I -w -T --ignore --hide --width"),
    "cat": _files("AbeEnstTuv", "--number --number-nonblank --show-all --show-ends --show-tabs --squeeze-blank --show-nonprinting"),
    "head": _files("qvz0123456789", "--quiet --silent --verbose", _COUNT),
    "tail": _files("qvz0123456789", "--quiet --silent --verbose", _COUNT),
    "wc": _files("clmwL", "--bytes --chars --lines --words --max-line-length --total"),
    "stat": _files("Lft", "--dereference --file-system --terse", "-c --format --printf"),
    "file": _files("bhikLNz", "--brief --mime --mime-type --mime-encoding --dereference --no-dereference --keep-going"),
    "du": _files("abcDhHklLmPsSx0", "--all --apparent-size --bytes --total --human-readable --summarize --one-file-system --si --time", "-d --max-depth -t --threshold -B --block-size --exclude"),
    "df": _files("ahHiklPT", "--all --human-readable --si --inodes --local --portability --print-type --total --output", "-t --type -x --exclude-type -B --block-size"),
    "tree": _files("adfilspughDFqNQrtcUvCnASJXx", "--dirsfirst --filesfirst --noreport --du --si --prune --sort", "-L -P -I --filelimit"),
    "realpath": _files("emLPqsz", "--canonicalize-existing --canonicalize-missing --logical --physical --quiet --strip --no-symlinks"),
    "readlink": _files("femnqsvz", "--canonicalize --canonicalize-existing --canonicalize-missing --no-newline --quiet --silent --verbose --zero"),
    "grep": _grep, "find": _find, "git": _git, "ps": _ps, "ip": _ip, "pacman": _pacman,
    "echo": lambda args: [],
    "pwd": _info("LP"), "whoami": _info(), "uptime": _info("ps", "--pretty --since"), "nproc": _info("", "--all --ignore"), "hostname": _info("fsIiAdy"),
    "id": _info("ugGnrz", "--user --group --groups --name --real", words=r"[\w.-]+"),
    "uname": _info("asnrvmpio", "--all --kernel-name --nodename --kernel-release --kernel-version --machine --processor --operating-system"),
    "free": _info("bkmghwltv", "--bytes --kibi --mebi --gibi --human --mega --giga --total --wide --si"),
    "lscpu": _info("aebcJxyp", "--extended --parse --json --all --online --offline --bytes"),
    "lsblk": _info("aAbdDfilmMnpPrsStTzJO", "--all --bytes --fs --json --paths --output-all --list --nodeps --noheadings --scsi --perms --topology --tree", "-o --output -e -I -x", words=r"/dev/[\w/-]+"),
    "lspci": _info("vktnmDxb", "", "-s -d"), "lsusb": _info("vt", "", "-s -d"), "sensors": _info("uAfj", words=r"[\w*-]+"),
    "ss": _info("tulnpaxwe460iomsHbOTZMS", "--tcp --udp --listening --numeric --processes --all --unix --summary --ipv4 --ipv6 --no-header --extended", "-f --family -A --query", words=r"[^/]*"),
    "which": _info("a", "--all", words=r"[\w.+-]+"),
    "date": _info("uRI", "--utc --universal --rfc-3339 --iso-8601 --rfc-email", "-d --date", words=r"\+.*"),
    "nvidia-smi": _info("Lq", "--query-gpu --query-compute-apps --format"),
    "systemctl": _verb("status is-active is-enabled is-failed list-units list-unit-files list-timers list-sockets show cat list-dependencies",
                       "alqrT", "--user --system --no-pager --all --full --failed --plain --no-legend --quiet --reverse --value", "-n --lines -o --output -t --type -p --property -P --state"),
    "journalctl": _info("abekmqrxl0123456789", "--user --system --no-pager --boot --list-boots --dmesg --reverse --catalog --no-hostname --utc --all --quiet --disk-usage --merge --full --no-full --no-tail",
                        "-n --lines -u --unit --user-unit -p --priority -S --since -U --until -o --output -g --grep -t --identifier", words=r"[A-Z_]+=.*|/usr/.*"),
    "ollama": _verb("list ps show", "v", "--license --modelfile --parameters --system --template --verbose"),
    "docker": _verb("ps images logs version info", "aqlnst", "--all --no-trunc --quiet --size --latest --timestamps --details --digests", "--tail --last --since --until --filter --format"),
    "tailscale": _verb("status ip version", "146", "--json --peers --self --active"),
}


WRAPPERS = {"xargs", "env", "nohup", "exec", "time", "nice", "ionice", "timeout", "stdbuf", "setsid",
            "command", "builtin", "flock", "chrt", "taskset", "watch"}


def _runs_as_admin(words: list[str], cmd: str) -> bool:
    """sudo & co. as the program being run: first, after a wrapper, or after a shell separator.
    (A word like 'su' used as an argument, as in `grep su notes.txt`, doesn't count.)"""
    names = [os.path.basename(w) for w in words]
    if names and names[0] in REFUSE:
        return True
    if any(n in REFUSE and i > 0 and names[i - 1] in WRAPPERS for i, n in enumerate(names)):
        return True
    return re.search(r"(^|[;&|(`\n]|\$\()\s*(sudo|su|doas|pkexec|run0|sudoedit)(\s|$)", cmd) is not None


_CMD_SECRET_RE = re.compile(
    r"(?i)(?:^|[\s'\"=:;(<>&|])(?:\.ssh|\.gnupg|\.aws|\.azure|\.kube|\.docker|\.password-store|\.pki|"
    r"\.git-credentials|\.bash_history|\.zsh_history|\.env(?:\.[a-z0-9_.-]+)?|"
    r"id_(?:rsa|ed25519|ecdsa|dsa)(?:\.pub)?|[^\s'\"]*\.(?:pem|key|p12|pfx|kdbx))(?=$|[\s'\"`;|&)<])")


def _command_touches_private(command: str, cwd: str = "") -> bool:
    """True when a command names a sensitive/key location or secret-looking file (trust mode still asks)."""
    if _CMD_SECRET_RE.search(command):
        return True
    try:
        base = expand(cwd) if cwd else HOME
    except HandsError:
        base = HOME
    if private_reason(base) is not None:
        return True
    if permissions.sensitive.command_touches_private(command, str(base)):
        return True
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    candidates = [w.strip("'\"(){}[],;<>") for w in words]
    # Paths embedded inside quoted command strings (e.g. python -c ".../etc/...").
    candidates += re.findall(r"(?:~|/)[^\s'\"`;|&)]+", command)
    for tok in candidates:
        if not tok or tok in (".", ".."):
            continue
        low = tok.lower()
        pathish = ("/" in tok or tok.startswith(("~", ".")) or bool(Path(tok).suffix)
                   or low.startswith(("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")))
        try:
            p = expand(tok, base)
        except HandsError:
            continue
        if not pathish and not p.exists():
            continue
        if private_reason(p) is not None:
            return True
        if p.exists() and private_reason(Path(os.path.realpath(p))) is not None:
            return True
    return False


def classify(command: str, cwd: str = "") -> tuple[str, str]:
    """("auto" | "confirm" | "refuse", reason).

    Free: anything runs at once except the hard floor (disk wipes, root/home deletion, shutdown/reboot/suspend,
    network teardown, force-push/reset, and key/secret files), which still needs a confirmation tap; sudo is refused.
    Careful and moderate: only what is in SAFE runs at once, and everything else asks. The owner's own list goes before:
    it can refuse a command, ask about it, or let it through up to the hard floor.
    """
    cmd = (command or "").strip()
    if not cmd:
        return "refuse", "no command given"
    if len(cmd) > 4000:
        return "refuse", "that command is too long"
    try:
        words = shlex.split(cmd)
    except ValueError:
        words = cmd.split()
    if not words:
        return "refuse", "no command given"
    if _runs_as_admin(words, cmd):
        return "refuse", "it needs administrator rights, so you'll have to run that one yourself"
    listed = permissions.listed("run_command", {"command": cmd}, cwd)
    if listed == "block":
        return "refuse", "your own list blocks it (Settings > How free she is)"
    if permissions.freedom.guards_itself(cmd):
        return "confirm", "it touches the list of what I may do"
    if listed or permissions.is_trust():
        if permissions.is_hard_floor(cmd, cwd):
            return "confirm", "it's a catastrophic, hard-to-undo system action"
        if _command_touches_private(cmd, cwd):
            return "confirm", "it touches a key/secret file or private folder"
        if listed == "ask":
            return "confirm", "your own list says to ask"
        return "auto", "it's on your list" if listed else "trust mode"
    if any(c in SHELL_CHARS for c in cmd):
        return "confirm", "it uses the shell (pipes, redirection, variables or wildcards)"
    prog = words[0]
    check = SAFE.get(prog)
    if check is None:
        return "confirm", "it isn't on my read-only list"
    try:
        paths = check(words[1:])
    except _NeedsConfirm as e:
        return "confirm", f"it's {e}"
    try:
        base = check_read(cwd) if cwd else HOME
    except HandsError:
        return "confirm", "it runs in a folder I don't read on my own"
    for p in paths:
        status, _reason, _real = path_status(p, base)
        if status != "ok":
            return "confirm", f"it reads {'a private place' if status == 'private' else 'outside my folders'} ({p})"
    if prog == "git" and (setting := _git_starts_programs(expand(_git_folder(words[1:]), base))):
        return "confirm", f"this repository has a setting that makes git start a program ({setting})"
    return "auto", "read-only"


# --- the desktop session --------------------------------------------------------------------------------
# The brain is a user service that starts at boot (the owner's user lingers), before they log in, so its own
# environment never has WAYLAND_DISPLAY / HYPRLAND_INSTANCE_SIGNATURE / DISPLAY; and logging out and in again gives
# Hyprland a new signature. So the session is looked up when something needs it, checked against the live sockets on
# every use, and looked up again once it's gone stale: first in the systemd user manager's environment (Hyprland
# imports it there at login), then in Hyprland's own list of running instances (`hyprctl instances`, which works
# without the session variables). Only these display variables are read; nothing is written anywhere.
DISCOVER_DESKTOP = True            # tests set this to False (they fake the desktop)
_SESSION_KEYS = ("WAYLAND_DISPLAY", "HYPRLAND_INSTANCE_SIGNATURE", "DISPLAY", "XAUTHORITY", "XDG_SESSION_TYPE",
                 "XDG_CURRENT_DESKTOP")
_SESSION_RETRY_S = 3.0
_session: dict[str, str] = {}
_session_tried = 0.0
_session_lock = threading.Lock()


def _runtime_dir() -> Path:
    return Path(os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}")


def _hypr_socket_ok(sig: str) -> bool:
    if not sig or "/" in sig or ".." in sig:
        return False
    try:
        return (_runtime_dir() / "hypr" / sig / ".socket.sock").exists()
    except OSError:
        return False


def _session_live(env: dict[str, str]) -> bool:
    """The Wayland socket and that Hyprland's control socket both exist (the values aren't stale)."""
    wl = env.get("WAYLAND_DISPLAY", "")
    if not wl or not _hypr_socket_ok(env.get("HYPRLAND_INSTANCE_SIGNATURE", "")):
        return False
    try:
        return (Path(wl) if wl.startswith("/") else _runtime_dir() / wl).exists()
    except OSError:
        return False


def _discover_session(run=subprocess.run) -> dict[str, str]:
    base = {"PATH": "/usr/local/bin:/usr/bin:/bin", "XDG_RUNTIME_DIR": str(_runtime_dir()), "LANG": "C.UTF-8"}
    if os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        base["DBUS_SESSION_BUS_ADDRESS"] = os.environ["DBUS_SESSION_BUS_ADDRESS"]
    found: dict[str, str] = {}
    try:
        r = run(["systemctl", "--user", "show-environment"], env=base, capture_output=True, text=True, timeout=3)
        for line in (r.stdout or "").splitlines():
            k, sep, v = line.partition("=")
            if sep and k in _SESSION_KEYS and v:
                found[k] = v
    except (OSError, subprocess.SubprocessError):
        pass
    if _session_live(found):
        return {"XDG_SESSION_TYPE": "wayland", **found}        # Hyprland is Wayland; apps pick their backend by it
    # The user manager's copy is missing or from an earlier login: ask Hyprland which instance runs (newest first).
    hyprctl = shutil.which("hyprctl", path=base["PATH"]) or "hyprctl"
    try:
        r = run([hyprctl, "instances", "-j"], env=base, capture_output=True, text=True, timeout=3)
        insts = json.loads(r.stdout or "[]") if r.returncode == 0 else []
    except (OSError, subprocess.SubprocessError, ValueError):
        return {}
    for inst in sorted((i for i in insts if isinstance(i, dict)), key=lambda i: i.get("time") or 0, reverse=True):
        cand = {"HYPRLAND_INSTANCE_SIGNATURE": str(inst.get("instance") or ""),
                "WAYLAND_DISPLAY": str(inst.get("wl_socket") or "")}
        if _session_live(cand):
            # DISPLAY/XAUTHORITY only when the manager's copy belongs to this same Hyprland.
            same = found.get("HYPRLAND_INSTANCE_SIGNATURE") == cand["HYPRLAND_INSTANCE_SIGNATURE"]
            return {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "Hyprland",
                    **({k: found[k] for k in ("DISPLAY", "XAUTHORITY") if found.get(k)} if same else {}), **cand}
    return {}


def desktop_env() -> dict[str, str]:
    """The live desktop session's display variables; this process's own when they're live, else looked up."""
    global _session_tried
    own = {k: os.environ[k] for k in _SESSION_KEYS if os.environ.get(k)}
    if not DISCOVER_DESKTOP or _session_live(own):
        return own
    # Nothing live found: keep its own values, minus a Hyprland signature whose socket is gone.
    fallback = {k: v for k, v in own.items() if k != "HYPRLAND_INSTANCE_SIGNATURE" or _hypr_socket_ok(v)}
    with _session_lock:
        if _session_live(_session):
            return dict(_session)
        if time.monotonic() - _session_tried < _SESSION_RETRY_S:    # looked a moment ago and found nothing
            return fallback
        _session.clear()
        _session.update(_discover_session())
        _session_tried = 0.0 if _session else time.monotonic()
        return dict(_session) or fallback


def _hypr_sig() -> str:
    return desktop_env().get("HYPRLAND_INSTANCE_SIGNATURE", "")


def _env() -> dict[str, str]:
    env = {"PATH": f"{HOME}/.local/bin:{HOME}/.config/waybar/scripts:/usr/local/bin:/usr/bin:/bin",
           "HOME": str(HOME), "LANG": "C.UTF-8",
           "LC_ALL": "C.UTF-8", "TERM": "dumb", "NO_COLOR": "1", "PAGER": "cat", "GIT_PAGER": "cat",
           "SYSTEMD_PAGER": "", "SYSTEMD_COLORS": "0"}
    # Desktop session variables: a command launched from a transient user unit still needs them to reach
    # Hyprland/Wayland (xdg-open, hyprctl, wl-copy, grim, apps with GUIs).
    for k in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "USER", "LOGNAME", "WAYLAND_SOCKET", "SWAYSOCK",
              "XDG_DATA_HOME", "XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    session = desktop_env()
    env.update(session)
    if session and not env.get("XDG_RUNTIME_DIR"):
        env["XDG_RUNTIME_DIR"] = str(_runtime_dir())
    if session and not env.get("DBUS_SESSION_BUS_ADDRESS") and (Path(env["XDG_RUNTIME_DIR"]) / "bus").exists():
        env["DBUS_SESSION_BUS_ADDRESS"] = f"unix:path={env['XDG_RUNTIME_DIR']}/bus"
    return env


def _clip(text: str) -> str:
    cap = H["output_max_chars"]
    if len(text) <= cap:
        return text
    head, tail = text[: cap * 2 // 3], text[-cap // 3:]
    return f"{head}\n... [{len(text) - len(head) - len(tail)} characters cut] ...\n{tail}"


# Programs a command starts are stopped when the command ends (its transient unit, or the subprocess and its pipes,
# go away and take the children along). She once launched Firefox with `firefox URL &`, saw it for a few seconds,
# watched it vanish and spent the rest of the turn hunting for a crash. Starting programs is open_app's job.
LAUNCH_REFUSED = ("Not run: a program started from a command (with &, setsid, nohup, xdg-open or by name) is stopped "
                  "as soon as the command finishes, so it would open and then vanish. Use open_app to start a program "
                  "and open_url for a web page.")
_WRONG_DESKTOP = {
    name: (f"Not run: their desktop is Hyprland on Wayland, so {name} doesn't work here. Use list_windows, "
           "focus_window, close_window, type_text, press_keys and click.")
    for name in ("swaymsg", "i3-msg", "xdotool", "wmctrl", "xprop", "xwininfo")}
HYPR_DISPATCH_REFUSED = ("Not run: use focus_window, close_window, open_app, move_cursor and the other desktop tools "
                         "instead of hyprctl dispatch (this Hyprland takes Lua dispatchers; the tools handle that).")
# Waiting with sleep made her answers crawl.
SLEEP_REFUSED = ("Not run: don't wait with sleep, it only makes your answer slow. open_app already waits for the "
                 "window; check once with list_windows or a screenshot, and if it still isn't there, say so and stop.")
MAX_SLEEP_S = 3.0
_LOOPS = {"for", "while", "until"}


def _sleep_seconds(args: list[str]) -> float:
    total = 0.0
    for a in args:
        m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhd]?)", a)
        if m:
            total += float(m.group(1)) * {"": 1, "s": 1, "m": 60, "h": 3600, "d": 86400}[m.group(2)]
        elif not a.startswith("-"):
            return float("inf")          # sleep $x, sleep infinity: not a short pause
    return total


_LAUNCHERS = {"setsid", "nohup", "disown", "xdg-open", "gtk-launch", "kioclient", "kioclient5", "exo-open",
              "kstart", "kstart5", "uwsm-app", "app2unit"}
# GUI apps that are also everyday command-line tools, or wrappers that aren't apps themselves.
_NOT_GUI_LAUNCH = {"code", "codium", "code-oss", "kitty", "alacritty", "foot", "wezterm", "ghostty", "konsole",
                   "xterm", "flatpak", "env", "sh", "bash", "zsh", "fish", "python", "python3", "git", "vim", "nvim",
                   "emacs", "emacsclient", "java", "node", "systemctl", "ollama", "docker", "htop", "btop",
                   "claude", "true", "false", "agent"}
_CLI_FLAGS = {"--version", "-v", "-V", "--help", "-h", "--headless", "--screenshot", "--list-extensions",
              "--install-extension", "--uninstall-extension", "--status", "--list"}


def _command_segments(command: str) -> tuple[list[list[str]], bool]:
    """The simple commands in a command line, and whether any runs in the background (a lone &)."""
    lex = shlex.shlex(command, posix=True, punctuation_chars=True)
    lex.whitespace_split = True
    try:
        toks = list(lex)
    except ValueError:
        return [], False
    segs, cur, bg = [], [], False
    for t in toks:
        if t and set(t) <= set(";&|()"):
            bg = bg or t == "&"
            if cur:
                segs.append(cur)
                cur = []
            continue
        cur.append(t)
    if cur:
        segs.append(cur)
    return segs, bg


_SHELL_WORDS = {"do", "then", "else", "elif", "!", "{", "if", "while", "until"}


def _command_word(seg: list[str]) -> tuple[str, list[str]]:
    """(program name, its arguments) of one simple command, past VAR=value and env/nice/timeout wrappers."""
    i = 0
    while i < len(seg) and seg[i] in _SHELL_WORDS:     # "do sleep 1", "then firefox", "! pgrep x"
        i += 1
    while i < len(seg):
        w = seg[i]
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*=.*", w):
            i += 1
            continue
        base = os.path.basename(w)
        if base in ("env", "nice", "ionice", "time", "stdbuf", "exec", "command"):
            i += 1
            while i < len(seg) and seg[i].startswith("-"):
                i += 1
            continue
        if base == "timeout":
            i += 1
            while i < len(seg) and (seg[i].startswith("-") or re.fullmatch(r"[\d.]+[smhd]?", seg[i])):
                i += 1
            continue
        return base, seg[i + 1:]
    return "", []


def _gui_programs() -> set[str]:
    return {os.path.basename(e["exec"][0]) for e in _desktop_entries() if not e["terminal"]} - _NOT_GUI_LAUNCH


def gui_launch_problem(command: str) -> str | None:
    """Why this command shouldn't run (it would start a GUI program that dies with it, or drive the desktop with
    tools that don't work here), or None."""
    segs, background = _command_segments(command)
    words = [_command_word(s) for s in segs]
    names = {w for w, _ in words}
    if background and "wait" not in names:
        return LAUNCH_REFUSED
    sleeps = [_sleep_seconds(args) for name, args in words if name == "sleep"]
    if sleeps and (sum(sleeps) > MAX_SLEEP_S or names & _LOOPS or {s[0] for s in segs if s} & _LOOPS):
        return SLEEP_REFUSED
    for name, args in words:
        if name in _WRONG_DESKTOP:
            return _WRONG_DESKTOP[name]
        if name == "hyprctl" and args[:1] == ["dispatch"]:
            return HYPR_DISPATCH_REFUSED
    gui = None
    for name, args in words:
        if name in _LAUNCHERS or (name == "gio" and args[:1] in (["open"], ["launch"])):
            return LAUNCH_REFUSED
        if name and not set(args) & _CLI_FLAGS:
            gui = _gui_programs() if gui is None else gui
            if name in gui:
                return LAUNCH_REFUSED
    return None


def run_command(command: str, cwd: str = "", confirmed: bool = False, timeout_s: int | None = None) -> str:
    """Run a command on the desktop. Auto commands run as argv (no shell); confirmed ones via bash -c in a
    transient user unit. The caller (the tool registry) guarantees `confirmed` means the owner tapped.
    `timeout_s` is a scheduled task's own limit; without it the limits in settings.toml count."""
    if problem := gui_launch_problem(command):
        raise HandsError(problem)
    kind, reason = classify(command, cwd)
    if kind == "refuse":
        raise HandsError(f"I won't run that: {reason}")
    if kind == "confirm" and not confirmed:
        raise HandsError(f"that needs your confirmation first ({reason})")
    folder = expand(cwd) if cwd else HOME
    if not folder.is_dir():
        raise HandsError(f"{cwd} is not a folder")
    env = _env()
    t0 = time.monotonic()
    # A simple argv command (no shell syntax) runs without a shell; pipes/redirects/variables, and
    # every confirmed action, run through bash -c in a transient user unit with a time limit.
    via_shell = kind == "confirm" or confirmed or any(c in SHELL_CHARS for c in command)
    if not via_shell:
        argv = [os.path.expanduser(w) if w.startswith("~") else w for w in shlex.split(command)]
        if argv[0] == "git":
            hooks = [] if permissions.is_trust() or confirmed else ["-c", "core.hooksPath=/dev/null"]      # in ask mode only looking runs by itself, and a hook is a program
            argv = ["git", "-c", "core.fsmonitor=false", *hooks] + argv[1:]
        timeout = timeout_s or H["command_timeout_s"]
        unit = ""
    else:
        timeout = timeout_s or (H["confirmed_timeout_s"] if (kind == "confirm" or confirmed) else H["command_timeout_s"])
        unit = f"{H['unit_prefix']}-{int(time.time())}-{secrets.token_hex(3)}"
        argv = ["/bin/bash", "-c", command]
        if SYSTEMD_RUN:
            # --expand-environment=no: systemd-run replaces ${x} and $$ itself otherwise, so `rm -rf "${d}/"` became `rm -rf /`.
            # --description: without one the whole command goes into the system journal.
            argv = [SYSTEMD_RUN, "--user", "--quiet", "--wait", "--pipe", "--collect", f"--unit={unit}",
                    "--expand-environment=no", "--description=Cerys: a command",
                    f"--property=RuntimeMaxSec={timeout}", f"--working-directory={folder}",
                    *[f"--setenv={k}={v}" for k, v in env.items()], "--", *argv]
    bounded = permissions._load_rule("bounded")
    def _over(proc):
        if unit and SYSTEMD_RUN:
            with contextlib.suppress(Exception):
                subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True, timeout=10)
        with contextlib.suppress(Exception):
            proc.kill()
    try:
        proc = subprocess.Popen(argv, cwd=folder, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except FileNotFoundError:
        raise HandsError(f"'{shlex.split(command)[0]}' is not installed here")
    out_b, err_b, code, truncated = bounded.collect(proc, timeout + (10 if unit else 0), cap=256_000, on_exceed=_over)
    output = (out_b + err_b).decode("utf-8", errors="replace")
    if truncated:
        output += "\n[output exceeded 256 KB; the command was stopped]"
    if code is None:
        if unit and SYSTEMD_RUN:
            subprocess.run(["systemctl", "--user", "stop", unit], capture_output=True, timeout=10)
        code = -1
        output += f"\n[stopped after {timeout} s]"
    net_log.command(command, folder, code)
    ms = int((time.monotonic() - t0) * 1000)
    return f"$ {command}\n(exit {code}, {ms} ms, in {folder})\n{_clip(output.rstrip()) or '(no output)'}"


# --- GUI control (desktop: Hyprland/Wayland) --------------------------------------------------------
#
# Every GUI tool checks what really happened on screen and says it in its result, because her model
# believes results: open_app waits for the window to appear (and switches to one that is already open
# instead of starting a second copy), close_window waits for the window to go, focus is verified, and
# typing/keys name the window that got them. Nothing here is stored: `_OPENED` (the windows she opened, so
# "close it" means the right one) lives only in memory.

GUI_WAIT_S = 12.0          # how long open_app/open_url wait for a window to appear
HANDOFF_GRACE_S = 1.5      # after a launcher exits: how long a new window may still take before we use the open one
CLOSE_WAIT_S = 3.0         # how long close_window waits for the window to go
CRASH_WAIT_S = 4.0         # a window that went away: how long its program may take to end, or to show another one
AGAIN_S = 90               # the same page asked for again within this time: its window comes to the front instead
COCKPIT_CLASSES = {"cerys-cockpit"}   # Cerys Desktop: the window they talk to her through
_OPENED: list[dict] = []   # {"address", "app", "t"}: windows she opened or brought up, newest last (memory only)
_opened_lock = threading.Lock()

# Words that mean "the window in front" / "the one you just opened".
_FRONT_WORDS = {"active", "focused", "current", "front", "this window", "the active window",
                "the focused window", "the current window"}
_LAST_WORDS = {"last", "latest", "newest", "recent", "it", "that", "that one", "the window", "that window",
               "yours", "the last one", "the one you opened", "last opened"}
# App families by window class, for "the browser", "a terminal", ...
_BROWSERS = ("firefox", "librewolf", "zen", "floorp", "chromium", "google-chrome", "brave-browser",
             "vivaldi-stable", "microsoft-edge")
_TERMINAL_CLASSES = ("kitty", "alacritty", "foot", "org.wezfurlong.wezterm", "com.mitchellh.ghostty", "konsole",
                     "xterm", "org.gnome.terminal", "gnome-terminal-server")
_CODE = ("code", "code-oss", "vscodium", "code-url-handler")
_FILE_MANAGERS = ("org.gnome.nautilus", "thunar", "nemo", "org.kde.dolphin", "pcmanfm")
_CLASS_ALIASES = {
    "browser": _BROWSERS, "web browser": _BROWSERS,
    "terminal": _TERMINAL_CLASSES,
    "vs code": _CODE, "vscode": _CODE, "visual studio code": _CODE,
    "file manager": _FILE_MANAGERS, "files": _FILE_MANAGERS,
    "cerys-desktop": tuple(COCKPIT_CLASSES), "cerys desktop": tuple(COCKPIT_CLASSES), "cockpit": tuple(COCKPIT_CLASSES), "cerys-desktop cockpit": tuple(COCKPIT_CLASSES),
    "chrome": ("google-chrome", "chromium"),
}
_PRETTY = {"firefox": "Firefox", "cerys-cockpit": "Cerys Desktop", "kitty": "kitty (terminal)", "code": "VS Code",
           "org.gnome.nautilus": "Files", "google-chrome": "Chrome", "chromium": "Chromium", "spotify": "Spotify",
           "discord": "Discord", "obsidian": "Obsidian", "thunar": "Thunar", "librewolf": "LibreWolf",
           "brave-browser": "Brave", "alacritty": "Alacritty (terminal)", "foot": "foot (terminal)"}


def _binary(name: str, hint: str = "") -> str:
    path = shutil.which(name, path=_env()["PATH"])
    if not path:
        raise HandsError(f"'{name}' isn't installed here" + (f" ({hint})" if hint else ""))
    return path


def _hyprctl() -> str | None:
    try:
        return _binary("hyprctl")
    except HandsError:
        return None


def _run_gui(argv: list[str], timeout: float = 15, input_text: str | None = None) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(argv, cwd=HOME, env=_env(), input=input_text, capture_output=True,
                              text=True, timeout=timeout)
    except FileNotFoundError:
        raise HandsError(f"'{argv[0]}' isn't installed here")
    except subprocess.TimeoutExpired:
        raise HandsError(f"{argv[0]} didn't finish in {timeout:.0f} s")


def _is_url(target: str) -> bool:
    return bool(re.match(r"(?i)^(https?|mailto|ftp)://", target.strip()))


def _own_scope(argv: list[str], env: dict[str, str]) -> list[str]:
    """In a systemd scope of its own (the same process, only its place is another). As a part of cerys.service every window she
    had opened was closed when the brain was restarted."""
    if not SYSTEMD_RUN or not shutil.which(argv[0], path=env["PATH"]) or not (Path(env.get("XDG_RUNTIME_DIR", "/nowhere")) / "systemd/private").exists():
        return argv
    return [SYSTEMD_RUN, "--user", "--scope", "--quiet", "--collect", "--slice=app.slice", "--", *argv]


def _spawn_detached(argv: list[str], soft: bool = False) -> subprocess.Popen | None:
    """Start a program in their desktop session. Popen with the session env works on any desktop/Hyprland
    version (Hyprland 0.57 replaced `hyprctl dispatch exec` with Lua dispatchers). soft: it draws with the processor."""
    env = _env() | (eyes.without_card() if soft else {})
    try:
        return subprocess.Popen(_own_scope(argv, env), cwd=HOME, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)
    except FileNotFoundError:
        raise HandsError(f"'{argv[0]}' isn't installed here")


def _hyprland_ok() -> bool:
    """Hyprland runs in this session and hyprctl is installed (we can see and check windows)."""
    if not _hypr_sig():
        return False
    try:
        _binary("hyprctl")
        return True
    except HandsError:
        return False


def _hypr_clients() -> list[dict]:
    hyprctl = _binary("hyprctl", "needs Hyprland")
    if not _hypr_sig():
        raise HandsError("Hyprland isn't running (they aren't logged in to the desktop right now)")
    r = _run_gui([hyprctl, "clients", "-j"], timeout=5)
    if r.returncode != 0:
        raise HandsError((r.stderr or r.stdout or "hyprctl clients failed").strip()[:300])
    try:
        clients = json.loads(r.stdout or "[]")
    except ValueError:
        raise HandsError("couldn't read the window list from Hyprland")
    return [c for c in clients if isinstance(c, dict) and c.get("mapped", True) is not False]


def _is_focused(c: dict) -> bool:
    """Hyprland 0.57 has no `focused` field: the window in front has focusHistoryID 0."""
    return bool(c.get("focused")) or c.get("focusHistoryID") == 0


def _cls(c: dict) -> str:
    return str(c.get("class") or c.get("initialClass") or "").lower()


def _is_cockpit(c: dict) -> bool:
    return _cls(c) in COCKPIT_CLASSES


def _app_name(c: dict) -> str:
    cls = _cls(c)
    if cls in _PRETTY:
        return _PRETTY[cls]
    addr = str(c.get("address") or "")
    with _opened_lock:
        mine = next((o["app"] for o in _OPENED if o["address"] == addr), "")
    return mine or str(c.get("class") or c.get("initialClass") or "") or "a window"


def _label(c: dict) -> str:
    title = " ".join(str(c.get("title") or "").split())
    if len(title) > 70:
        title = title[:69] + "…"
    return f'{_app_name(c)} ("{title}")' if title else _app_name(c)


def _ws_label_of(ws) -> str:
    if not isinstance(ws, dict):
        return ""
    for key in ("name", "id"):
        value = ws.get(key)
        if value not in (None, ""):
            return str(value)
    return ""


def _ws(c: dict) -> str:
    return _ws_label_of(c.get("workspace")) or "?"


def _ws_sort_key(name: str):
    try:
        return (0, int(name))
    except (TypeError, ValueError):
        return (1, str(name))


def _hypr_workspaces() -> list[dict]:
    hyprctl = _hyprctl()
    if not hyprctl or not _hypr_sig():
        return []
    try:
        r = _run_gui([hyprctl, "workspaces", "-j"], timeout=5)
        if r.returncode != 0:
            return []
        data = json.loads(r.stdout or "[]")
        return [w for w in data if isinstance(w, dict)] if isinstance(data, list) else []
    except Exception:  # noqa: BLE001 - layout is best-effort here
        return []


def _monitor_info_name(m: dict) -> str:
    return str(m.get("name") or "")


def _desktop_layout(clients: list[dict] | None = None, mons: list[dict] | None = None,
                    ws_rows: list[dict] | None = None) -> dict | None:
    """Live Hyprland monitors + workspaces + windows (dynamic; nothing cached).
    Workspace occupancy comes from the live window list, so it never assumes workspaces 1 and 2."""
    mons = [m for m in (_monitors() if mons is None else mons)
            if isinstance(m, dict) and not m.get("disabled")]
    if not mons:
        return None
    clients = _hypr_clients() if clients is None else clients
    ws_rows = _hypr_workspaces() if ws_rows is None else ws_rows
    mon_by_id = {str(m.get("id")): _monitor_info_name(m) for m in mons}
    active_by_mon: dict[str, str] = {}
    focused_name = ""
    monitor_info = []
    for m in mons:
        name = _monitor_info_name(m)
        aw = _ws_label_of(m.get("activeWorkspace"))
        active_by_mon[name] = aw
        if m.get("focused") and not focused_name:
            focused_name = name
        try:
            x, y, w, h = _mon_rect(m)
        except Exception:  # noqa: BLE001
            x = y = w = h = 0
        monitor_info.append({"id": m.get("id"), "name": name, "focused": bool(m.get("focused")),
                             "x": x, "y": y, "width": w, "height": h, "active_workspace": aw})
    if not focused_name:
        focused_name = monitor_info[0]["name"]
        monitor_info[0]["focused"] = True
    ws: dict[str, dict] = {}
    for row in ws_rows:
        wname = _ws_label_of(row)
        if not wname:
            continue
        try:
            rw = int(row.get("windows") or 0)
        except (TypeError, ValueError):
            rw = 0
        ws[wname] = {"name": wname, "monitor": str(row.get("monitor") or ""), "windows": rw,
                     "apps": [], "clients": [], "active": False}
    for mname, wname in active_by_mon.items():
        if not wname:
            continue
        info = ws.setdefault(wname, {"name": wname, "monitor": mname, "windows": 0,
                                      "apps": [], "clients": [], "active": False})
        info["active"] = True
        info["monitor"] = info["monitor"] or mname
    for c in clients:
        wname = _ws(c)
        if wname == "?":
            continue
        info = ws.setdefault(wname, {"name": wname, "monitor": "", "windows": 0,
                                      "apps": [], "clients": [], "active": False})
        info["clients"].append(c)
        app = _app_name(c)
        if app and app not in info["apps"]:
            info["apps"].append(app)
        mid = c.get("monitor")
        mname = mon_by_id.get(str(mid), "") if mid is not None else ""
        if mname and not info["monitor"]:
            info["monitor"] = mname
        if wname in active_by_mon.values():
            info["active"] = True
    for wname, info in ws.items():
        info["windows"] = max(info["windows"], len(info["clients"]))
        if info["active"]:
            for mname, awname in active_by_mon.items():
                if awname == wname:
                    info["monitor"] = mname
                    break
    for mi in monitor_info:
        mname = mi["name"]
        aw_info = ws.get(mi["active_workspace"], {})
        total = sum(1 for c in clients if mon_by_id.get(str(c.get("monitor"))) == mname)
        if total == 0:
            total = sum(len(info["clients"]) for info in ws.values() if info.get("monitor") == mname)
        mi["active_windows"] = len(aw_info.get("clients") or [])
        mi["active_apps"] = list(aw_info.get("apps") or [])
        mi["windows"] = total
    return {"monitors": monitor_info, "focused_monitor": focused_name,
            "focused_workspace": active_by_mon.get(focused_name, ""),
            "workspaces": ws, "clients": clients}


def _recency(c: dict) -> int:
    v = c.get("focusHistoryID")
    return v if isinstance(v, int) else 999


def _by_recent(clients: list[dict]) -> list[dict]:
    """Most recently focused first."""
    return sorted(clients, key=_recency)


def _open_summary(clients: list[dict]) -> str:
    if not clients:
        return "No windows are open."
    counts: dict[str, int] = {}
    order: list[str] = []
    for c in _by_recent(clients):
        name = _app_name(c)
        if name not in counts:
            order.append(name)
        counts[name] = counts.get(name, 0) + 1
    parts = [f"{n} ×{counts[n]}" if counts[n] > 1 else n for n in order[:10]]
    return "Open windows: " + ", ".join(parts) + "."


def _remember_opened(c: dict, app: str = "", url: str = "") -> None:
    addr = str(c.get("address") or "")
    if not addr:
        return
    app = app or _app_name(c)
    with _opened_lock:
        _OPENED[:] = [o for o in _OPENED if o["address"] != addr][-19:]
        _OPENED.append({"address": addr, "app": app, "t": time.time(), "url": url, "title": c.get("title")})


def _open_already(url: str) -> tuple[dict, bool] | None:
    """The window in which she opened this page a moment ago, and whether it still has the same title. Without this a model that
    isn't sure whether it worked opens the page again, and again."""
    with _opened_lock:
        o = next((o for o in reversed(_OPENED) if o.get("url") == url and time.time() - o["t"] < AGAIN_S), None)
    c = _client(o["address"]) if o else None
    return (c, c.get("title") == o["title"]) if c is not None else None


def _forget_opened(address: str) -> None:
    with _opened_lock:
        _OPENED[:] = [o for o in _OPENED if o["address"] != address]


def _norm_query(q: str) -> str:
    q = " ".join(str(q or "").lower().split()).strip(" .!?'\"")
    return q


def _find_windows(query: str, clients: list[dict] | None = None, strict_last: bool = False) -> list[dict]:
    """Windows matching `query`, best match first (then most recently focused). Raises with what IS open.
    'last'/'it' is the window she opened most recently; with nothing of hers open it falls back to the most recent
    window that isn't Cerys Desktop, unless strict_last (closing): then she has to name it."""
    raw = _norm_query(query)
    if not raw:
        raise HandsError("say which window (an app name like firefox, part of its title, 'active' or 'last')")
    clients = _hypr_clients() if clients is None else clients
    if raw in _FRONT_WORDS:
        front = [c for c in clients if _is_focused(c)]
        if front:
            return front
        raise HandsError("no window is in front right now. " + _open_summary(clients))
    if raw in _LAST_WORDS:
        live = {str(c.get("address")): c for c in clients}
        with _opened_lock:
            mine = [live[o["address"]] for o in reversed(_OPENED) if o["address"] in live]
        if mine:
            return mine
        others = [c for c in _by_recent(clients) if not _is_cockpit(c)]
        if strict_last and others:
            raise HandsError("I haven't opened a window that is still open, so I'm not sure which one they mean: "
                             "name the app. " + _open_summary(clients))
        if others:
            return others
        raise HandsError("there's no window I opened that is still open. " + _open_summary(clients))
    q = raw[4:] if raw.startswith("the ") else raw
    stripped = re.sub(r"\b(window|windows|app|application|program)\b", " ", q)
    stripped = " ".join(stripped.split()) or q
    tiers: list[list[dict]] = [[], [], [], [], []]
    alias = set(_CLASS_ALIASES.get(q, ()) or ()) | set(_CLASS_ALIASES.get(stripped, ()) or ())
    words = [w for w in re.findall(r"[\w.\-]+", stripped) if w not in {"the", "a", "my", "his", "in", "on"}]
    for c in clients:
        addr = str(c.get("address") or "").lower()
        cls = _cls(c)
        init = str(c.get("initialClass") or "").lower()
        title = str(c.get("title") or "").lower()
        pretty = _app_name(c).lower()
        if q == addr or (q.startswith("0x") and q.lstrip("0x") == addr.lstrip("0x")) or (q.isdigit() and q == str(c.get("pid"))):
            tiers[0].append(c)
        elif stripped in (cls, init) or stripped == pretty or cls in alias or init in alias:
            tiers[1].append(c)
        elif len(stripped) >= 3 and (stripped in cls or (len(cls) >= 3 and cls in stripped)):
            tiers[2].append(c)
        elif stripped in title:
            tiers[3].append(c)
        elif words and all(w in f"{cls} {title} {pretty}" for w in words):
            tiers[4].append(c)
    for tier in tiers:
        if tier:
            return _by_recent(tier)
    raise HandsError(f"no window matches {query!r}. " + _open_summary(clients))


def _find_window(query: str) -> dict:
    return _find_windows(query)[0]


def _layout_monitor_for_client(layout: dict | None, c: dict) -> str:
    if not layout:
        return ""
    mid = c.get("monitor")
    if mid is not None:
        for m in layout["monitors"]:
            if str(m.get("id")) == str(mid) and m.get("name"):
                return str(m["name"])
    info = layout["workspaces"].get(_ws(c))
    return str((info or {}).get("monitor") or "")


def list_windows() -> str:
    clients = _by_recent(_hypr_clients())
    if not clients:
        return "No windows are open."
    layout = _desktop_layout(clients=clients)
    lines = []
    for i, c in enumerate(clients, 1):
        mark = "*" if _is_focused(c) else " "
        mon = _layout_monitor_for_client(layout, c)
        where = f"workspace {_ws(c)}" + (f" on {mon}" if mon else "")
        lines.append(f"{mark} {i}. {_label(c)}  {where}, address {c.get('address', '?')}")
    front = next((c for c in clients if _is_focused(c)), None)
    head = f"{len(lines)} windows open" + (f"; in front: {_label(front)}" if front else "") + " (* = in front):"
    out = head + "\n" + "\n".join(lines)
    if layout:
        mons = "; ".join(
            f"{m['name']}{' (focused)' if m['focused'] else ''} showing workspace {m['active_workspace'] or '?'}"
            f" ({m['active_windows']} window{'s' if m['active_windows'] != 1 else ''})"
            for m in layout["monitors"])
        fresh = _fresh_workspace(layout)
        out += (f"\nMonitors: {mons}. Focused workspace: {layout['focused_workspace'] or '?'}. "
                f"Next fresh workspace: {fresh['name']}.")
    return out


def _lua_str(value: str) -> str:
    """A Lua string literal for hyprctl's Lua dispatcher syntax."""
    out = ['"']
    for ch in str(value):
        code = ord(ch)
        if ch in '"\\':
            out.append("\\" + ch)
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\r":
            out.append("\\r")
        elif ch == "\t":
            out.append("\\t")
        elif code < 32 or code == 127:
            out.append(f"\\{code:03d}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _hypr_dispatch(hyprctl: str, expr: str) -> None:
    """Run one Hyprland Lua dispatcher expression (Hyprland 0.57+: hyprctl dispatch 'hl.dsp...').
    Note: Hyprland answers "ok" even for a window that doesn't exist, so callers check the result themselves."""
    r = _run_gui([hyprctl, "dispatch", expr])
    out = (r.stdout or "").strip()
    err = (r.stderr or "").strip()
    if r.returncode != 0 or out.lower().startswith("error") or err.lower().startswith("error"):
        raise HandsError((err or out or "Hyprland refused the command").strip()[:300])


def _focus_address(hyprctl: str, address: str) -> None:
    _hypr_dispatch(hyprctl, f"hl.dsp.focus({{ window = {_lua_str('address:' + str(address))} }})")


# --- monitors, workspaces ("workstations") and fresh places to open things ---------------------------

def _fresh_workspace(layout: dict) -> dict:
    """Closest empty workspace to the focused workspace. Empty means no windows and not currently
    shown on another monitor; the focused monitor's own empty workspace is the closest (0 away)."""
    occupied = {name for name, info in layout["workspaces"].items() if info.get("windows", 0) > 0}
    other_active = {m["active_workspace"] for m in layout["monitors"]
                    if not m["focused"] and m.get("active_workspace")}
    cur_name = layout.get("focused_workspace") or "1"
    try:
        cur = int(cur_name)
        if cur < 1:
            cur = 1
    except (TypeError, ValueError):
        cur = 1
    nums = [cur]
    for name in list(occupied) + list(other_active) + [m.get("active_workspace") for m in layout["monitors"]]:
        try:
            v = int(name)
            if v > 0:
                nums.append(v)
        except (TypeError, ValueError):
            pass
    limit = max(20, max(nums) + 20, cur + 20)

    def available(n: int) -> bool:
        name = str(n)
        return name not in occupied and name not in other_active

    candidates = [n for n in range(1, limit + 1) if available(n)]
    if not candidates:
        n = limit + 1
        while not available(n):
            n += 1
        candidates = [n]
    pick = min(candidates, key=lambda n: (abs(n - cur), n))
    return {"name": str(pick), "id": pick, "fresh": True, "current": False,
            "focused": cur_name, "occupied": sorted(occupied, key=_ws_sort_key)}


def _resolve_workspace(raw, layout: dict) -> dict:
    text = str(raw or "").strip()
    low = text.lower()
    if low in ("fresh", "next", "next available", "next free", "available", "closest", "auto", "new"):
        return _fresh_workspace(layout)
    if low in ("current", "here"):
        name = layout.get("focused_workspace") or ""
        if not name:
            raise HandsError("there is no focused workspace right now")
        return {"name": name, "id": int(name) if name.isdigit() else None, "fresh": False,
                "current": True, "focused": name, "occupied": []}
    if text.isdigit():
        n = int(text)
        if n < 1:
            raise HandsError("workspace numbers start at 1")
        return {"name": str(n), "id": n, "fresh": False, "current": False,
                "focused": layout.get("focused_workspace", ""), "occupied": []}
    for name in layout["workspaces"]:
        if name.lower() == low:
            return {"name": name, "id": int(name) if name.isdigit() else None, "fresh": False,
                    "current": False, "focused": layout.get("focused_workspace", ""), "occupied": []}
    names = ", ".join(sorted(layout["workspaces"], key=_ws_sort_key)) or "none"
    raise HandsError(f"unknown workspace {raw!r}; use a number like 3, 'fresh', 'current', or one of: {names}")


def _focus_workspace(name: str) -> None:
    hyprctl = _binary("hyprctl", "needs Hyprland")
    val = str(int(name)) if str(name).isdigit() else _lua_str(str(name))
    _hypr_dispatch(hyprctl, f"hl.dsp.focus({{ workspace = {val} }})")
    deadline = time.monotonic() + 1.5
    last = "?"
    tried_monitor = ""
    while time.monotonic() < deadline:
        mons = [m for m in _monitors() if isinstance(m, dict) and not m.get("disabled")]
        focused = next((m for m in mons if m.get("focused")), None)
        if focused is not None:
            aw = _ws_label_of(focused.get("activeWorkspace"))
            last = aw or "?"
            if aw == str(name):
                return
        other = next((m for m in mons if _ws_label_of(m.get("activeWorkspace")) == str(name)), None)
        if other is not None:
            mname = _monitor_info_name(other)
            if mname and mname != tried_monitor:
                tried_monitor = mname
                try:
                    _hypr_dispatch(hyprctl, f"hl.dsp.focus({{ monitor = {_lua_str(mname)} }})")
                except HandsError:
                    pass
        time.sleep(0.05)
    raise HandsError(f"I asked to switch to workspace {name}, but the focused workspace is still {last}")


def _move_window_to_workspace(c: dict, name: str) -> dict:
    hyprctl = _binary("hyprctl", "needs Hyprland")
    addr = str(c.get("address") or "")
    if not addr:
        raise HandsError("that window has no address")
    val = str(int(name)) if str(name).isdigit() else _lua_str(str(name))
    _hypr_dispatch(hyprctl, f"hl.dsp.window.move({{ window = {_lua_str('address:' + addr)}, workspace = {val} }})")
    deadline = time.monotonic() + 1.2
    last = "?"
    while time.monotonic() < deadline:
        now = _client(addr)
        if now is None:
            raise HandsError(f"{_label(c)} closed before I could move it")
        last = _ws(now)
        if last == str(name):
            return now
        time.sleep(0.05)
    raise HandsError(f"I moved {_label(c)} to workspace {name}, but it's on workspace {last}")


def _target_workspace(workspace: str = "") -> dict | None:
    """Resolve and switch to the workspace an open action should use. Empty = closest fresh workspace."""
    raw = str(workspace or "").strip()
    low = raw.lower()
    explicit = bool(raw) and low not in ("fresh", "next", "next available", "next free", "available",
                                         "closest", "auto", "new", "current", "here")
    if not _hyprland_ok():
        if explicit:
            raise HandsError("Hyprland isn't answering here, so I can't switch to a workspace")
        return None
    layout = _desktop_layout()
    if layout is None:
        if explicit:
            raise HandsError("I can't see the monitors and workspaces right now, so I can't pick that workspace")
        return None
    target = _resolve_workspace(raw or "fresh", layout)
    if not target.get("current") and layout["focused_workspace"] != target["name"]:
        _focus_workspace(target["name"])
    after = _desktop_layout() or layout
    info = after["workspaces"].get(target["name"], {})
    mon = next((m for m in after["monitors"] if m["name"] == after["focused_monitor"]), None)
    return {**target, "monitor": (mon or {}).get("name", ""), "before": layout["focused_workspace"],
            "windows": info.get("windows", 0)}


_CHOSEN_WORKSPACE = {"name": "", "until": 0.0}     # memory only: switch_workspace -> next open uses it


def _consume_workspace_hint(workspace: str) -> str:
    """If they asked to go to a workspace just now and the next open has no workspace, use that one
    (only while it is still the focused workspace); otherwise the normal fresh-workspace default."""
    if str(workspace or "").strip():
        _CHOSEN_WORKSPACE["name"] = ""
        return workspace
    name = str(_CHOSEN_WORKSPACE.get("name") or "")
    if not name or time.monotonic() > float(_CHOSEN_WORKSPACE.get("until") or 0):
        return workspace
    try:
        layout = _desktop_layout()
    except Exception:  # noqa: BLE001
        layout = None
    if not layout or layout.get("focused_workspace") != name:
        return workspace
    _CHOSEN_WORKSPACE["name"] = ""
    _CHOSEN_WORKSPACE["until"] = 0.0
    return name


def _workspace_phrase(target: dict | None, win: dict | None = None) -> str:
    wsname = _ws(win) if win is not None else (target or {}).get("name", "?")
    if not wsname or wsname == "?":
        wsname = "?"
    mon = ""
    if win is not None:
        mid = win.get("monitor")
        mons = [m for m in _monitors() if isinstance(m, dict) and not m.get("disabled")]
        mon = next((_monitor_info_name(m) for m in mons
                    if mid is not None and str(m.get("id")) == str(mid)), "")
        if not mon and target and target.get("name") == wsname:
            mon = target.get("monitor", "")
    elif target:
        mon = target.get("monitor", "")
    text = f"workspace {wsname}" + (f" on {mon}" if mon else "")
    if target and target.get("fresh") and wsname == target.get("name"):
        text += f" (fresh, closest empty to workspace {target.get('before') or target.get('focused') or '?'})"
    elif target and target.get("current"):
        text += " (current)"
    return text


def list_workspaces() -> str:
    """Live monitors and numbered workspaces: what each shows, what has windows, and the next fresh one."""
    layout = _desktop_layout()
    if layout is None:
        raise HandsError("Hyprland isn't running (or no monitors are connected), so I can't read the workspaces")
    lines = ["Desktop monitors and workspaces (live):"]
    for m in layout["monitors"]:
        tag = "focused, " if m["focused"] else ""
        aw = m["active_workspace"] or "?"
        apps = m["active_apps"]
        count = m["active_windows"]
        desc = f"{count} window{'s' if count != 1 else ''}" + (f" ({', '.join(apps[:4])})" if apps else " (empty)")
        other = max(0, m["windows"] - m["active_windows"])
        extra = f"; {other} more window{'s' if other != 1 else ''} on its other workspaces" if other else ""
        lines.append(f"- Monitor {m['name']} ({tag}{m['width']}x{m['height']}): showing workspace {aw}: {desc}{extra}")
    occupied = sorted((info["name"] for info in layout["workspaces"].values() if info["windows"] > 0),
                      key=_ws_sort_key)
    for name in occupied:
        info = layout["workspaces"][name]
        show = " (showing)" if info["active"] else ""
        apps = ", ".join(info["apps"][:4]) or "?"
        count = info["windows"]
        lines.append(f"- Workspace {name} on {info.get('monitor') or '?'}{show}: "
                     f"{count} window{'s' if count != 1 else ''} ({apps})")
    fresh = _fresh_workspace(layout)
    empty = []
    for n in range(1, 21):
        name = str(n)
        if name in occupied:
            continue
        if any(m["active_workspace"] == name and not m["focused"] for m in layout["monitors"]):
            continue
        empty.append(str(n))
    others = [e for e in empty if e != fresh["name"]][:6]
    lines.append(f"Focused: workspace {layout['focused_workspace'] or '?'} on {layout['focused_monitor']}. "
                 f"Occupied: {', '.join(occupied) or 'none'}. Next fresh workspace: {fresh['name']} "
                 f"(closest empty). Other empty nearby: {', '.join(others) or 'none'}.")
    return "\n".join(lines)


def switch_workspace(workspace: str) -> str:
    """Switch to a numbered/named workspace, or 'fresh' for the closest empty one; reports what is there."""
    layout = _desktop_layout()
    if layout is None:
        raise HandsError("Hyprland isn't running (or no monitors are connected), so I can't switch workspaces")
    target = _resolve_workspace(workspace, layout)
    if not target.get("current") and layout["focused_workspace"] != target["name"]:
        _focus_workspace(target["name"])
    after = _desktop_layout() or layout
    mons = after["monitors"]
    focused = next((m for m in mons if m["focused"]), None) or mons[0]
    aw = focused["active_workspace"] or "?"
    if aw and aw != "?":
        _CHOSEN_WORKSPACE.update(name=aw, until=time.monotonic() + 120.0)
    info = after["workspaces"].get(aw, {})
    apps = ", ".join((info.get("apps") or [])[:5])
    count = info.get("windows", 0)
    desc = f"{count} window{'s' if count != 1 else ''}" + (f" ({apps})" if apps else " (empty)")
    extra = " (fresh)" if target.get("fresh") and aw == target.get("name") else ""
    return f"Switched to workspace {aw} on {focused['name']}: {desc}{extra}."


def _client(address: str) -> dict | None:
    return next((c for c in _hypr_clients() if str(c.get("address")) == str(address)), None)


def _focus(c: dict) -> dict:
    """Bring a window to the front and check that it got there. Returns its fresh state."""
    if _is_focused(c):
        return c
    addr = str(c.get("address") or "")
    _focus_address(_binary("hyprctl"), addr)
    for _ in range(12):
        now = _client(addr)
        if now is None:
            raise HandsError(f"{_label(c)} closed before I could switch to it")
        if _is_focused(now):
            return now
        time.sleep(0.05)
    raise HandsError(f"I asked for {_label(c)} to come to the front, but it didn't")


def focus_window(query: str) -> str:
    matches = _find_windows(query)
    c = _focus(matches[0])
    more = len(matches) - 1
    tail = f" ({more} other matching window{'s' if more > 1 else ''} also open.)" if more else ""
    return f"{_label(c)} is in front now, on workspace {_ws(c)}.{tail}"


def _names_cockpit(query: str) -> bool:
    q = _norm_query(query)
    return any(w in q for w in ("cerys-desktop", "cerys desktop", "cockpit")) or q.startswith("0x")


def close_window(query: str) -> str:
    clients = _hypr_clients()
    matches = _find_windows(query, clients, strict_last=True)
    c = matches[0]
    if _is_cockpit(c) and not _names_cockpit(query):
        others = [x for x in clients if not _is_cockpit(x)]
        raise HandsError("that's Cerys Desktop, the window they're talking to me in, so I left it open (use window 'cerys-desktop' "
                         "only if they really want Cerys Desktop closed). " + _open_summary(others))
    hyprctl = _binary("hyprctl")
    addr = str(c.get("address") or "")
    try:
        _hypr_dispatch(hyprctl, f"hl.dsp.window.close({{ window = {_lua_str('address:' + addr)} }})")
    except HandsError:
        _focus_address(hyprctl, addr)
        _hypr_dispatch(hyprctl, "hl.dsp.window.close()")
    deadline = time.monotonic() + CLOSE_WAIT_S
    gone = False
    while time.monotonic() < deadline:
        time.sleep(0.15)
        if _client(addr) is None:
            gone = True
            break
    label, app = _label(c), _app_name(c)
    if not gone:
        return (f"I asked {label} to close, but it is still open: it's probably asking to confirm (unsaved "
                "work or several tabs). Take a screenshot to see what it's asking before trying again.")
    _forget_opened(addr)
    live = {str(x.get("address")) for x in _hypr_clients()}
    left = [m for m in matches[1:] if str(m.get("address")) in live and _cls(m) == _cls(c)]
    tail = f" {len(left)} more {app} window{'s are' if len(left) > 1 else ' is'} still open." if left else ""
    return f"Closed {label}.{tail}"


# --- starting programs ---

_APP_DIRS = [HOME / ".local/share/applications", HOME / ".local/share/flatpak/exports/share/applications",
             Path("/var/lib/flatpak/exports/share/applications"), Path("/usr/local/share/applications"),
             Path("/usr/share/applications")]
_entries_cache: dict = {"at": 0.0, "entries": None}
_TERMINALS = ("kitty", "alacritty", "foot")


def _parse_desktop(f: Path) -> dict | None:
    try:
        text = f.read_text(encoding="utf-8", errors="replace")[:65536]
    except OSError:
        return None
    vals: dict[str, str] = {}
    main = False
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("["):
            main = s == "[Desktop Entry]"
            continue
        if not main or s.startswith("#") or "=" not in s:
            continue
        k, v = s.split("=", 1)
        vals.setdefault(k.strip(), v.strip())
    if vals.get("Type", "Application") != "Application" or vals.get("Hidden") == "true" or not vals.get("Exec"):
        return None
    try:
        words = shlex.split(vals["Exec"])
    except ValueError:
        return None
    argv = [w.replace("%%", "%") for w in words if not re.fullmatch(r"%[fFuUdDnNickvm]", w)]
    if not argv:
        return None
    return {"id": f.stem, "name": vals.get("Name", f.stem), "exec": argv,
            "wmclass": vals.get("StartupWMClass", ""), "terminal": vals.get("Terminal") == "true",
            "nodisplay": vals.get("NoDisplay") == "true"}


def _desktop_entries() -> list[dict]:
    """Installed apps (.desktop files), cached for 5 minutes."""
    if _entries_cache["entries"] is not None and time.monotonic() - _entries_cache["at"] < 300:
        return _entries_cache["entries"]
    out, seen = [], set()
    for d in _APP_DIRS:
        try:
            files = sorted(d.glob("*.desktop"))
        except OSError:
            continue
        for f in files:
            if f.name in seen:
                continue
            seen.add(f.name)
            e = _parse_desktop(f)
            if e:
                out.append(e)
    _entries_cache.update(at=time.monotonic(), entries=out)
    return out


def _squash(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", str(s).lower())


def _entry_for(name: str) -> dict | None:
    """The installed app called `name` (its menu name, desktop id or program), best match first."""
    q = _squash(name)
    if not q:
        return None
    entries = _desktop_entries()
    tiers: list[list[dict]] = [[], [], [], []]
    for e in entries:
        parts = [_squash(p) for p in e["id"].split(".")]
        if _squash(e["name"]) == q:
            tiers[0].append(e)
        elif _squash(e["id"]) == q or q in parts:
            tiers[1].append(e)
        elif _squash(os.path.basename(e["exec"][0])) == q:
            tiers[2].append(e)
        elif len(q) >= 4 and q in _squash(e["name"]):
            tiers[3].append(e)
    for tier in tiers:
        if tier:
            return sorted(tier, key=lambda e: (e["nodisplay"], len(e["name"])))[0]
    return None


def _app_classes(argv: list[str], entry: dict | None) -> set[str]:
    base = os.path.basename(argv[0]).lower()
    classes = {base} if base not in ("flatpak", "env", "sh", "bash", "gtk-launch") else set()
    if entry:
        for v in (entry.get("wmclass"), entry.get("id"), entry.get("name")):
            if v:
                classes.add(str(v).lower())
        classes.add(entry["id"].split(".")[-1].lower() if "." in entry["id"] else entry["id"].lower())
    for fam in ("firefox", "chromium", "google-chrome", "brave-browser", "code"):
        if base.startswith(fam):
            classes.add(fam)
    return {c for c in classes if c}


def _resolve_app(target: str) -> tuple[list[str], str, set[str]]:
    """(argv, a name to say, window classes to expect) for a program name, command line or app name."""
    try:
        argv = [os.path.expanduser(w) if w.startswith("~") else w for w in shlex.split(target)]
    except ValueError as e:
        raise HandsError(f"bad program name: {e}")
    if not argv:
        raise HandsError("a program name is required")
    path = _env()["PATH"]
    entry = None
    if os.path.sep in argv[0] or shutil.which(argv[0], path=path):
        pass
    elif shutil.which(argv[0].lower(), path=path):
        argv[0] = argv[0].lower()
    else:
        # Not a program on PATH: an installed app by its menu name ("Visual Studio Code", "Spotify")?
        entry = _entry_for(target)
        if entry is not None:
            argv = list(entry["exec"])
        else:
            entry = _entry_for(argv[0])
            if entry is None:
                raise HandsError(f"'{argv[0]}' isn't installed here (no program or app by that name)")
            argv = list(entry["exec"]) + argv[1:]
        if entry["terminal"]:
            term = next((t for t in _TERMINALS if shutil.which(t, path=path)), None)
            if term is None:
                raise HandsError(f"{entry['name']} runs in a terminal, and no terminal is installed")
            argv = [term, "-e", *argv]
    if entry is None:
        entry = _entry_for(os.path.basename(argv[0]))
    label = entry["name"] if entry else os.path.basename(argv[0])
    return argv, label, _app_classes(argv, entry)


def _wait_for_window(before: set[str], proc, classes: set[str], existing: list[dict]) -> tuple[dict | None, str]:
    """Wait for the window a launch makes. ("new"|"existing"|"other", window) or (None, why)."""
    pid = getattr(proc, "pid", None)
    t0 = time.monotonic()
    exited_at = None
    existing_addrs = {str(e.get("address")) for e in existing}
    while time.monotonic() - t0 < GUI_WAIT_S:
        time.sleep(0.25)
        clients = _hypr_clients()
        new = [c for c in clients if str(c.get("address")) not in before]
        hit = next((c for c in new if pid and c.get("pid") == pid), None) \
            or next((c for c in new if _cls(c) in classes), None)
        if hit:
            return hit, "new"
        if new and (not classes or time.monotonic() - t0 > 3):
            return new[0], "other"
        rc = proc.poll() if proc is not None else None
        if rc is not None:
            exited_at = exited_at or time.monotonic()
            if rc != 0 and not existing:
                return None, f"it quit right away (exit code {rc}) without opening a window"
            if existing and time.monotonic() - exited_at > HANDOFF_GRACE_S:
                # Handed to the copy that was already running (e.g. a URL opens as a tab in the open browser).
                live = [c for c in _by_recent(clients) if str(c.get("address")) in existing_addrs]
                if live:
                    return live[0], "existing"
    if existing and proc is not None and proc.poll() == 0:
        live = [c for c in _by_recent(_hypr_clients()) if str(c.get("address")) in existing_addrs]
        if live:
            return live[0], "existing"
    return None, "timeout"


def _browser_new_window_flag(argv: list[str]) -> bool:
    base = os.path.basename(str(argv[0])).lower() if argv else ""
    return any(base == b or base.startswith(b) for b in (
        "firefox", "librewolf", "zen", "floorp", "chromium", "google-chrome", "chrome",
        "brave-browser", "vivaldi-stable", "microsoft-edge"))


def _drawn(win: dict, classes: set[str], before: set[str], proc, page: bool) -> tuple[dict | None, str]:
    """Waits until a new window has drawn itself. A program may put another window in place of its first one (a picture while it
    starts): then that one counts."""
    at = [str(win.get("address"))]
    pid = getattr(proc, "pid", None)

    def window() -> dict | None:
        clients = _hypr_clients()
        c = next((c for c in clients if str(c.get("address")) == at[0]), None) or next(
            (c for c in clients if str(c.get("address")) not in before and (_cls(c) in classes or pid and c.get("pid") == pid)), None)
        if c is not None:
            at[0] = str(c.get("address"))
        return c

    def look() -> tuple[dict | None, str]:
        return eyes.settle(window, lambda c: _grab(eyes.rect_of(c)), eyes.PAGE_S if page else eyes.APP_S,
                           eyes.PAGE_STILL_S if page else eyes.STILL_S, eyes.PAGE_MIN_S if page else 0.0, page, work=eyes.Work())
    now, state = look()
    deadline = time.monotonic() + CRASH_WAIT_S
    while state == "gone" and time.monotonic() < deadline and (proc is None or proc.poll() is None):
        time.sleep(0.2)
        if window() is not None:
            now, state = look()
    return now or win, state


def _open_window(argv: list[str], label: str, classes: set[str], existing: list[dict], before: set[str], target: dict | None,
                 page: bool, soft: bool) -> tuple[dict | None, str, str, str, bool]:
    """Starts it once. (its window or None, how it got one or why not, what became of it, a note, did it crash?)"""
    proc = _spawn_detached(argv, soft=True) if soft else _spawn_detached(argv)
    win, how = _wait_for_window(before, proc, classes, existing)
    if win is None:
        return None, how, "", "", False
    note = ""
    if target is not None and not target.get("current") and _ws(win) != target.get("name"):
        try:
            win = _move_window_to_workspace(win, target["name"])
            if how == "existing":
                note = f" (it was already open; moved it to workspace {target['name']})"
        except HandsError:
            pass
    try:
        win = _focus(win)
    except HandsError:
        pass
    win, state = _drawn(win, classes, before, proc, page)
    return win, how, state, note, state == "gone" and proc is not None and proc.poll() not in (None, 0)


def _launch(argv: list[str], label: str, classes: set[str], reuse: bool, page: str = "",
            workspace: str = "", target: dict | None = None, url: str = "") -> str:
    """Start argv (or, with reuse on the current workspace, switch to the app's open window) and
    report what really happened on screen. page: the site name when this opens a web page.
    By default the window is created on the closest fresh (empty) workspace."""
    if not _hyprland_ok():
        _spawn_detached(argv)
        return f"Started {label} (I can't see the windows on this computer, so I couldn't check that it opened)."
    if target is None:
        target = _target_workspace(workspace)
    clients = _hypr_clients()
    existing = _by_recent([c for c in clients if _cls(c) in classes])
    if existing and reuse:
        if target is None or target.get("current"):
            c = _focus(existing[0])
            _remember_opened(c, label)
            where = _workspace_phrase(target, c) if target is not None else f"workspace {_ws(c)}"
            return (f"{label} was already open, so I brought it to the front instead of opening another: "
                    f"{_label(c)}, {where}.")
        if not target.get("fresh") and _ws(existing[0]) == target.get("name"):
            c = _focus(existing[0])
            _remember_opened(c, label)
            return (f"{label} was already open on workspace {target['name']}, so I brought it to the front: "
                    f"{_label(c)}, {_workspace_phrase(target, c)}.")
    before = {str(c.get("address")) for c in clients}
    free = eyes.card_free_mib()
    full = free is not None and free < eyes.ROOM_MIB
    can_soft = not existing and bool(eyes.without_card())      # a copy that is running already opens the window itself
    soft = can_soft and full and (bool(page) or not classes.isdisjoint(_BROWSERS))
    for tries in (1, 2):
        win, how, state, moved_note, crashed = _open_window(argv, label, classes, existing, before, target, bool(page), soft)
        if not crashed or tries == 2 or soft or not can_soft:
            break
        soft = True                 # it crashed: once more, without the graphics card
    if win is None:
        if how != "timeout":
            raise HandsError(f"{label} didn't open: {how}")
        return (f"I started {label}, but no window has shown up after {int(GUI_WAIT_S)} seconds. It may still be "
                "loading: check the window list in a moment instead of starting it again.")
    if crashed or state == "gone" and full:
        raise HandsError(eyes.crashed(label, tries, free))
    if state == "gone":
        return f"{label} opened, but its window was closed again right away. The program itself didn't report an error."
    _remember_opened(win, label, url)
    tail = moved_note + eyes.said(state, soft, eyes.PAGE_S if page else eyes.APP_S)
    where = _workspace_phrase(target, win) if target is not None else f"workspace {_ws(win)}"
    if page and how == "existing" and not moved_note:
        return (f"Opened {page} in a new tab of the {label} window that was already open, now in front: "
                f"{_label(win)}, {where}.{tail}")
    if page:
        return f"Opened {page} in {label}, now in front: {_label(win)}, {where}.{tail}"
    if how == "existing":
        return (f"{label} was already open, so it went to that window, now in front: {_label(win)}, "
                f"{where}.{tail}")
    return f"{label} is open and in front: {_label(win)}, {where}.{tail}"


_BROWSER_ALIASES = frozenset({"browser", "thebrowser", "mybrowser", "webbrowser", "defaultbrowser"})


def plain_app(target: str) -> bool:
    """Only the name of an installed app, or a page: what needs no tap in the moderate preset."""
    return permissions.freedom.plain_app(target, _is_url, _BROWSER_ALIASES, _entry_for, _squash)


def app_kind(target: str) -> str:
    """What `open_app` takes can be a whole command line, so the floor for commands holds for it too: "refuse", "confirm" or ""."""
    if _is_url(target or ""):
        return ""
    try:
        words = shlex.split(target or "")
    except ValueError:
        words = (target or "").split()
    if words and _runs_as_admin(words, target):
        return "refuse"
    if permissions.is_hard_floor(target or "") or _command_touches_private(target or "") or permissions.freedom.guards_itself(target or ""):
        return "confirm"
    return ""


def open_app(target: str, new_window: bool = False, workspace: str = "") -> str:
    """Open a program on the closest fresh workspace (or the chosen one) and bring it to the front,
    checking that a window really appeared. 'browser' opens their default web browser. With
    workspace='current' an open copy is reused; a fresh or other workspace gets its own new window
    so unrelated windows aren't split beside it."""
    target = (target or "").strip()
    if not target:
        raise HandsError("a program or URL is required")
    if _is_url(target):
        return open_url(target, workspace=workspace)
    if _squash(target) in _BROWSER_ALIASES:
        return _open_default_browser(new_window, workspace)
    if app_kind(target) == "refuse":
        raise HandsError("I won't open that: it needs administrator rights, so you'll have to run that one yourself")
    argv, label, classes = _resolve_app(target)
    workspace = _consume_workspace_hint(workspace)
    return _launch(argv, label, classes, reuse=len(argv) == 1 and not new_window, workspace=workspace)


_browser_cache: dict = {"at": 0.0, "value": None}


def _default_browser() -> tuple[list[str], str, set[str]] | None:
    """Their default web browser's (argv, name, window classes), from xdg-settings. Cached for 5 minutes."""
    if time.monotonic() - _browser_cache["at"] < 300:
        return _browser_cache["value"]
    value = None
    tool = shutil.which("xdg-settings", path=_env()["PATH"])
    if tool:
        try:
            r = _run_gui([tool, "get", "default-web-browser"], timeout=5)
            desktop_id = (r.stdout or "").strip().removesuffix(".desktop") if r.returncode == 0 else ""
        except HandsError:
            desktop_id = ""
        entry = next((e for e in _desktop_entries() if e["id"] == desktop_id), None) if desktop_id else None
        if entry:
            value = (list(entry["exec"]), entry["name"], _app_classes(entry["exec"], entry))
    _browser_cache.update(at=time.monotonic(), value=value)
    return value


def _open_default_browser(new_window: bool = False, workspace: str = "") -> str:
    """Open their default web browser (xdg-settings) on a fresh workspace, like an empty open_url."""
    browser = _default_browser()
    if not browser:
        raise HandsError("no default web browser is set here (xdg-settings get default-web-browser is empty)")
    argv, label, classes = browser
    argv = list(argv)
    workspace = _consume_workspace_hint(workspace)
    target = _target_workspace(workspace) if _hyprland_ok() else None
    current = bool(target and target.get("current"))
    if (new_window or (target is not None and not current)) and _browser_new_window_flag(argv):
        argv = argv + ["--new-window"]
    return _launch(argv, label, classes, reuse=not new_window and current, workspace=workspace, target=target)


def open_url(url: str, workspace: str = "") -> str:
    """Open a web page on the closest fresh workspace (or workspace='current' for a new tab in the
    open browser) in their default browser, and bring the browser forward."""
    url = (url or "").strip()
    if not _is_url(url):
        raise HandsError("only http(s) URLs can be opened here")
    site = re.sub(r"(?i)^[a-z]+://", "", url).split("/")[0][:60] or "the page"
    if not workspace and _hyprland_ok() and (found := _open_already(url)):
        c = _focus(found[0])
        return (f"{site} is still open from a moment ago, now in front: {_label(c)}, workspace {_ws(c)}.{eyes.said('ready' if found[1] else '')} "
                "(Not opened a second time; pass workspace='current' if they want one more.)")
    workspace = _consume_workspace_hint(workspace)
    browser = _default_browser()
    if not browser:
        xdg = shutil.which("xdg-open", path=_env()["PATH"])
        if not xdg:
            raise HandsError("'xdg-open' isn't installed here")
    target = _target_workspace(workspace) if _hyprland_ok() else None
    if browser:
        argv, label, classes = browser
        if target is not None and not target.get("current") and _browser_new_window_flag(argv):
            argv = argv + ["--new-window"]
        argv = argv + [url]
    else:
        argv, label, classes = [xdg, url], "the browser", {str(b) for b in _BROWSERS}
    ok = False
    try:
        opened = _launch(argv, label, classes, reuse=False, page=site, workspace=workspace, target=target, url=url)
        ok = True
        return opened
    finally:
        net_log.request(re.sub(r"(?<=://)[^/?#@]*@", "", url), "cerys.open_url", len(url.encode()), ok)      # no name and password in the log


# --- keyboard and mouse ---

_KEY_ALIASES = {"enter": "Return", "return": "Return", "esc": "Escape", "escape": "Escape", "tab": "Tab",
                "space": "space", "spacebar": "space", "backspace": "BackSpace", "delete": "Delete",
                "del": "Delete", "up": "Up", "down": "Down", "left": "Left", "right": "Right",
                "home": "Home", "end": "End", "pageup": "Prior", "pagedown": "Next",
                "pgup": "Prior", "pgdn": "Next", "insert": "Insert", "menu": "Menu",
                "super": "Super_L", "win": "Super_L", "comma": "comma", "period": "period", "dot": "period",
                "slash": "slash", "minus": "minus", "plus": "plus", "equal": "equal", "printscreen": "Print",
                "print": "Print", "capslock": "Caps_Lock"}
_MOD_ALIASES = {"ctrl": "ctrl", "control": "ctrl", "alt": "alt", "shift": "shift",
                "super": "logo", "meta": "logo", "win": "logo", "logo": "logo", "super_l": "logo"}
_KEYSYMS = {"Return", "Escape", "Tab", "BackSpace", "Delete", "Up", "Down", "Left", "Right", "Home", "End",
            "Prior", "Next", "Insert", "Menu", "space", "Print", "Pause", "Caps_Lock", "Super_L", "comma",
            "period", "slash", "minus", "plus", "equal", "semicolon", "apostrophe", "grave", "backslash",
            "bracketleft", "bracketright"}


def _wtype() -> str | None:
    return shutil.which("wtype", path=_env()["PATH"])


def _grab(rect: tuple[int, int, int, int] | None, scale: float = 0) -> bytes | None:
    """A small copy of a part of the screen, for comparing only: it stays in memory (scripts/screen.py)."""
    try:
        return eyes.grab(_binary("grim"), rect, _env(), scale or eyes.SCALE) if rect else None
    except HandsError:
        return None


def _front() -> dict | None:
    return next((c for c in _hypr_clients() if _is_focused(c)), None) if _hyprland_ok() else None


def _is_browser(c: dict | None) -> bool:
    return bool(c) and _cls(c) in _BROWSERS


class _Watch:
    """What typing, keys or a click did to the window in front: `with _Watch() as w: ...`, then w.said()."""
    WAIT_S, PAGE_WAIT_S = 1.5, 4.0

    def __enter__(self) -> "_Watch":
        try:
            self.front = _front()
        except HandsError:                   # looking on is no reason to fail
            self.front = None
        self.rect = eyes.rect_of(self.front)
        self.before = _grab(self.rect, 0.5)
        return self

    def __exit__(self, *_exc) -> None:
        return None

    def said(self) -> str:
        """What the action did, checked at once (no settle after every click or key): nothing, or another page or window is there now."""
        if self.before is None:
            return ""
        try:
            now = _front()
        except HandsError:
            return ""
        if not now:
            return ""
        if now.get("address") != self.front.get("address"):
            return f" {_label(now)} is in front now."
        if now.get("title") != self.front.get("title"):
            return f" The window now shows: {_label(now)}."
        after = _grab(eyes.rect_of(now) or self.rect, 0.5)
        return " " + eyes.UNCHANGED if after == self.before else ""


def _input_target(window: str = "") -> str:
    """Bring `window` to the front for the keyboard (when given) and name the window that will get the keys."""
    if not _hyprland_ok():
        if window:
            raise HandsError("I can't pick a window on this computer; leave window empty to use the one in front")
        return "the window in front"
    clients = _hypr_clients()
    if window:
        c = _focus(_find_windows(window, clients)[0])
        time.sleep(0.12)        # let the app take keyboard focus
        return _label(c)
    c = next((x for x in clients if _is_focused(x)), None)
    if c is None:
        raise HandsError("no window is in front, so the keys would go nowhere. Pass window (e.g. 'firefox'). "
                         + _open_summary(clients))
    if _is_cockpit(c):
        raise HandsError("Cerys Desktop is in front (they're talking to me there), so the keys would land in Cerys Desktop. Pass window "
                         "with the app to use, e.g. window 'firefox' (or window 'cerys-desktop' if Cerys Desktop really is the target). "
                         + _open_summary([x for x in clients if not _is_cockpit(x)]))
    return _label(c)


def type_text(text: str, window: str = "") -> str:
    """Type text into `window` (brought to the front first) or into the window in front (wtype on Wayland)."""
    text = str(text or "")
    if not text:
        raise HandsError("nothing to type")
    if len(text) > 8000:
        raise HandsError("that's too much text to type at once (8000 characters max)")
    wt = _wtype()
    ydotool = None if wt else shutil.which("ydotool", path=_env()["PATH"])
    if not wt and not ydotool:
        raise HandsError("typing needs wtype or ydotool installed (sudo pacman -S wtype)")
    where = _input_target(window)
    with _Watch() as watch:
        _type_raw(text, wt, ydotool)
    return f"Typed {len(text)} characters into {where}.{watch.said()}"


def _type_raw(text: str, wt: str | None, ydotool: str | None = None) -> None:
    if wt:
        r = _run_gui([wt, "--", text], timeout=60)
        if r.returncode != 0:
            raise HandsError((r.stderr or "wtype failed").strip()[:300])
        return
    if not ydotool:
        raise HandsError("typing needs wtype or ydotool installed (sudo pacman -S wtype)")
    r = _run_gui([_ydotool(), "type", "--", text], timeout=60)
    if r.returncode != 0:
        raise HandsError(" ".join((r.stderr or r.stdout or "ydotool failed").split())[:300])


def _key_argv(combo: str) -> list[str]:
    parts = [p.strip() for p in combo.replace(" ", "+").split("+") if p.strip()]
    if not parts:
        raise HandsError("empty key combination")
    mods, key = [], parts[-1]
    for p in parts[:-1]:
        low = p.lower()
        if low not in _MOD_ALIASES:
            raise HandsError(f"unknown modifier {p!r} (use ctrl, alt, shift, super)")
        mods.append(_MOD_ALIASES[low])
    key = _KEY_ALIASES.get(key.lower(), key)
    argv = []
    for m in mods:
        argv += ["-M", m]
    argv += ["-P", key, "-p", key]
    for m in reversed(mods):
        argv += ["-m", m]
    return argv


def _is_key(segment: str) -> bool:
    """A key or key combination (ctrl+l, Return, F5, a), as opposed to words to type (youtube.com, hello)."""
    s = segment.strip()
    if "+" in s and len(s) > 1:
        parts = [p.strip() for p in s.split("+")]
        return all(p.lower() in _MOD_ALIASES for p in parts[:-1] if p) and bool(parts[-1])
    if len(s) == 1:
        return True
    return (s.lower() in _KEY_ALIASES or s in _KEYSYMS or bool(re.fullmatch(r"[Ff]([1-9]|1[0-9]|2[0-4])", s))
            or s.startswith("XF86"))


def press_keys(keys: str, window: str = "") -> str:
    """Press key combinations, comma-separated, e.g. 'ctrl+l' or 'ctrl+t, ctrl+l, Return'. A segment that isn't a
    key ('ctrl+l, youtube.com, Return') is typed as text."""
    segments = [c.strip() for c in str(keys or "").split(",") if c.strip()]
    if not segments:
        raise HandsError("give at least one key combination")
    wt = _wtype()
    if not wt:
        raise HandsError("key presses need wtype installed (sudo pacman -S wtype)")
    steps: list[list[str] | str] = []      # a list = wtype key arguments, a str = text to type
    for seg in segments:
        if _is_key(seg):
            argv = _key_argv(seg)
            last = steps[-1] if steps else None
            if isinstance(last, list):
                last.extend(argv)                  # consecutive keys go in one wtype call
            else:
                steps.append(argv)
        else:
            steps.append(seg)
    where = _input_target(window)
    with _Watch() as watch:
        for step in steps:
            if isinstance(step, list):
                r = _run_gui([wt, *step], timeout=30)
                if r.returncode != 0:
                    raise HandsError((r.stderr or "wtype failed").strip()[:300])
            else:
                _type_raw(step, wt)
    done = [seg if _is_key(seg) else f"typed {seg!r}" for seg in segments]
    return f"Pressed {', '.join(done)} in {where}.{watch.said()}"


# --- the mouse ----------------------------------------------------------------------------------------
# She points at things the way her vision model does: x and y from 0 to 1000 across the picture she saw (checked
# live: asked for a target at 0-1000 (703,278) on a 2560x1440 screen shrunk to 1400 px, she answered
# (688,277)). Before, click took raw screen pixels, so every click landed somewhere else. The positions belong to
# the last screenshot (its monitor, or all screens); with none taken yet, to the focused monitor.
_LAST_SHOT: dict = {}
YDOTOOL_UNIT = "ydotool.service"   # tests set this to None (no real service is started)
YDOTOOL_WAIT_S = 3.0


def _mon_rect(m: dict) -> tuple[int, int, int, int]:
    """A monitor's place in Hyprland's layout (what cursor.move takes): x, y, width, height in logical pixels."""
    w, h = int(m.get("width") or 0), int(m.get("height") or 0)
    if int(m.get("transform") or 0) % 2:          # turned 90 or 270 degrees
        w, h = h, w
    try:
        scale = float(m.get("scale") or 1) or 1.0
    except (TypeError, ValueError):
        scale = 1.0
    return int(m.get("x") or 0), int(m.get("y") or 0), round(w / scale), round(h / scale)


def _parse_region(region) -> tuple[float, float, float, float] | None:
    """Parse 'x,y,width,height' in 0-1000 across a monitor (or a 4-number list/tuple)."""
    if region is None:
        return None
    if isinstance(region, (tuple, list)) and len(region) == 4:
        raw_vals = list(region)
    else:
        text = str(region).strip()
        if not text:
            return None
        parts = [p for p in re.split(r"[,\s]+", text) if p]
        if len(parts) != 4:
            raise HandsError("region must be four numbers: x,y,width,height from 0 to 1000 across the monitor")
        raw_vals = parts
    try:
        x, y, w, h = (float(v) for v in raw_vals)
    except (TypeError, ValueError):
        raise HandsError("region must be four numbers: x,y,width,height from 0 to 1000 across the monitor")
    if not (0 <= x < 1000 and 0 <= y < 1000 and w > 0 and h > 0
            and x + w <= 1000.001 and y + h <= 1000.001):
        raise HandsError("region is x,y,width,height on the monitor from 0 to 1000 "
                         "(x+width and y+height can't pass 1000)")
    return x, y, w, h


def _to_screen(x, y, screen: str = "", region=None) -> tuple[int, int, str]:
    """(x, y) on the 0-1000 scale of the last screenshot (or a zoomed region of it) -> Hyprland
    layout pixels, and that picture's name."""
    try:
        fx, fy = float(x), float(y)
    except (TypeError, ValueError):
        raise HandsError("x and y must be numbers")
    if not (0 <= fx <= 1000 and 0 <= fy <= 1000):
        raise HandsError("x and y are places on the last screenshot from 0 to 1000 (0,0 is its top left corner, "
                         "1000,1000 its bottom right), not screen pixels")
    mons = [m for m in _monitors() if not m.get("disabled")]
    if not mons:
        raise HandsError("I can't get the screen layout from Hyprland here, so I can't place the pointer")
    shot_mon = str(_LAST_SHOT.get("monitor") or "")
    shot_region = _LAST_SHOT.get("region")
    want = (screen or shot_mon or "").strip()
    reg = _parse_region(region) if region is not None else None
    if reg is None and (not screen or screen.lower() == shot_mon.lower()):
        reg = shot_region

    def _not_stale(m: dict) -> None:
        stored = _LAST_SHOT.get("workspaces")
        if not isinstance(stored, dict):
            return
        name = str(m.get("name") or "")
        before = str(stored.get(name) or "")
        now = _ws_label_of(m.get("activeWorkspace"))
        if before and now and before != now:
            raise HandsError(f"that screenshot was taken on workspace {before}, but {name} is showing "
                             f"workspace {now} now; take a fresh screenshot first")

    if want.lower() == "all" and len(mons) > 1:
        rects = [_mon_rect(m) for m in mons]
        x0, y0 = min(r[0] for r in rects), min(r[1] for r in rects)
        w = max(r[0] + r[2] for r in rects) - x0
        h = max(r[1] + r[3] for r in rects) - y0
        label = "all screens"
        rx, ry, rw, rh = reg or (0.0, 0.0, 1000.0, 1000.0)
        sx = x0 + min(max(w - 1, 0), round((rx + fx * rw / 1000) * w / 1000))
        sy = y0 + min(max(h - 1, 0), round((ry + fy * rh / 1000) * h / 1000))
        hit_mon = next((m for m, r in zip(mons, rects)
                        if r[0] <= sx < r[0] + r[2] and r[1] <= sy < r[1] + r[3]), None)
        if hit_mon is None:
            raise HandsError("that spot is between monitors (there is no screen there); take a screenshot of "
                             "the monitor you mean and point on that")
        _not_stale(hit_mon)
    else:
        m = (next((m for m in mons if want and str(m.get("name", "")).lower() == want.lower()), None)
             or next((m for m in mons if m.get("focused")), None) or mons[0])
        _not_stale(m)
        x0, y0, w, h = _mon_rect(m)
        label = str(m.get("name") or "the screen")
        rx, ry, rw, rh = reg or (0.0, 0.0, 1000.0, 1000.0)
        mx = rx + fx * rw / 1000
        my = ry + fy * rh / 1000
        sx = x0 + min(max(w - 1, 0), round(mx * w / 1000))
        sy = y0 + min(max(h - 1, 0), round(my * h / 1000))
    return sx, sy, label


def _cursor_pos(hyprctl: str) -> tuple[int, int] | None:
    try:
        r = _run_gui([hyprctl, "cursorpos"], timeout=5)
        a, b = (r.stdout or "").strip().split(",")
        return round(float(a)), round(float(b))
    except (HandsError, ValueError):
        return None


def _place_cursor(x, y, screen: str = "", region=None) -> tuple[int, int, int, int, str]:
    """Put the pointer on (x, y) of the last screenshot; returns (x, y, screen x, screen y, picture name)."""
    if not _hyprland_ok():
        raise HandsError("moving the pointer needs Hyprland, and it isn't answering here")
    sx, sy, label = _to_screen(x, y, screen, region)
    hyprctl = _binary("hyprctl", "needs Hyprland")
    pos = None
    for attempt in range(2):
        _hypr_dispatch(hyprctl, f"hl.dsp.cursor.move({{ x = {sx}, y = {sy} }})")
        time.sleep(0.03)
        pos = _cursor_pos(hyprctl)
        if pos is None or (abs(pos[0] - sx) <= 2 and abs(pos[1] - sy) <= 2):
            break
    if pos is not None and (abs(pos[0] - sx) > 2 or abs(pos[1] - sy) > 2):
        raise HandsError(f"the pointer didn't get there (it's at {pos[0]},{pos[1]} on the desktop, not {sx},{sy})")
    return round(float(x)), round(float(y)), sx, sy, label


def move_cursor(x, y, screen: str = "", region=None) -> str:
    """Move the mouse pointer to (x, y) on the last screenshot (0-1000 across it)."""
    px, py, sx, sy, label = _place_cursor(x, y, screen, region)
    return f"Pointer moved to {px},{py} on the screenshot ({label}, desktop pixel {sx},{sy})."


def _ydotool_socket() -> Path:
    s = os.environ.get("YDOTOOL_SOCKET")
    return Path(s) if s else _runtime_dir() / ".ydotool_socket"


def _user_systemctl(verb: str, unit: str) -> None:
    """systemctl --user <verb> <unit> (tests replace this, so no real service is touched)."""
    systemctl = shutil.which("systemctl", path=_env()["PATH"])
    if not systemctl:
        return
    try:
        subprocess.run([systemctl, "--user", verb, unit], env=_env(), capture_output=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def _ydotool() -> str:
    """ydotool with its daemon up. ydotoold is a user service that starts at boot, before they log in, while
    /dev/uinput isn't their yet; it fails a few times and systemd gives up (start-limit-hit), so every click
    failed after a reboot. Once they're logged in it starts fine, so start it here when it's needed."""
    yd = _binary("ydotool", "mouse clicks need it: sudo pacman -S ydotool")
    sock = _ydotool_socket()
    if sock.is_socket() or not YDOTOOL_UNIT:
        return yd
    _user_systemctl("reset-failed", YDOTOOL_UNIT)
    _user_systemctl("start", YDOTOOL_UNIT)
    deadline = time.monotonic() + YDOTOOL_WAIT_S
    while time.monotonic() < deadline:
        if sock.is_socket():
            return yd
        time.sleep(0.1)
    raise HandsError("the click helper (ydotoold) isn't running and wouldn't start; it needs their login's access to "
                     f"/dev/uinput. They can check it with: systemctl --user status {YDOTOOL_UNIT or 'ydotool'}")


def click(button: str = "left", x=None, y=None, count: int = 1, screen: str = "",
          region=None) -> str:
    """Click the mouse at (x, y) on the last screenshot (0-1000 across it) if given, else where it is.
    button: left/right/middle."""
    codes = {"left": "0xC0", "right": "0xC1", "middle": "0xC2"}
    code = codes.get((button or "left").strip().lower())
    if code is None:
        raise HandsError("button must be left, right or middle")
    if (x is None) != (y is None):
        raise HandsError("give both x and y (or neither, to click where the pointer is)")
    ydotool = _ydotool()
    where = ""
    if x is not None and y is not None:
        px, py, sx, sy, label = _place_cursor(x, y, screen, region)
        where = f" at {px},{py} on the screenshot ({label}, desktop pixel {sx},{sy})"
        time.sleep(0.06)        # let the hover/focus update before the button press
    clicks = max(1, min(int(count or 1), 5))
    with _Watch() as watch:
        for i in range(clicks):
            r = _run_gui([ydotool, "click", code])
            if r.returncode != 0:
                raise HandsError(" ".join((r.stderr or r.stdout or "ydotool click failed").split())[:300])
            if i + 1 < clicks:
                time.sleep(0.04)
    changed = watch.said()
    front = ""
    if _hyprland_ok():
        try:
            time.sleep(0.1)
            c = next((w for w in _hypr_clients() if _is_focused(w)), None)
            front = f" {_label(c)} is in front now." if c else ""
        except HandsError:
            front = ""
    if changed.strip() == eyes.UNCHANGED:
        front += changed + (" " + eyes.closer(x, y) if where and not region and not _LAST_SHOT.get("region") and label != "all screens" else "")
    return f"Clicked {button}{where}.{front}"


def clipboard_get() -> str:
    """Read the Wayland clipboard (bounded)."""
    wl = _binary("wl-paste", "needs wl-clipboard")
    r = _run_gui([wl, "--no-newline"], timeout=5)
    if r.returncode != 0:
        raise HandsError("the clipboard is empty or unavailable")
    text = r.stdout or ""
    if len(text) > 20000:
        text = text[:20000] + f"\n... [{len(text) - 20000} characters cut]"
    return text or "(clipboard is empty)"


def clipboard_set(text: str) -> str:
    """Put text on the Wayland clipboard."""
    wl = _binary("wl-copy", "needs wl-clipboard")
    text = str(text or "")
    r = _run_gui([wl], timeout=5, input_text=text)
    if r.returncode != 0:
        raise HandsError((r.stderr or "wl-copy failed").strip()[:300])
    return f"Copied {len(text)} characters to the clipboard."


SCREENSHOT_DIR = DATA_DIR / "screenshots"


def _monitors() -> list[dict]:
    hyprctl = _hyprctl()
    if not hyprctl or not _hypr_sig():
        return []
    try:
        r = _run_gui([hyprctl, "monitors", "-j"], timeout=5)
        if r.returncode != 0:
            return []
        data = json.loads(r.stdout or "[]")
        return [m for m in data if isinstance(m, dict)] if isinstance(data, list) else []
    except Exception:  # noqa: BLE001 - fall back to a full-desktop capture
        return []


def _until_drawn(mon: dict | None) -> None:
    """A picture of a page that is still loading is of no use to her, and she needs seconds to read it: wait for the page."""
    front = _front()
    if mon is None or front is None:
        return
    page = _is_browser(front)
    eyes.settle(lambda: _front(), lambda c: _grab(eyes.rect_of(c) or _mon_rect(mon)), _Watch.PAGE_WAIT_S if page else _Watch.WAIT_S,
                eyes.STILL_S, page=page, fill=page, work=eyes.Work() if page else None)


def screenshot(path: str = "", monitor: str = "", region: str = "") -> str:
    """Take a screenshot (default: the focused monitor, or `monitor` by name / 'all'; `region`
    x,y,width,height in 0-1000 zooms into part of one monitor), saved owner-only."""
    reg = _parse_region(region)
    grim = _binary("grim", "needs grim")
    if path:
        out = expand(path)
        out.parent.mkdir(parents=True, exist_ok=True)
    else:
        SCREENSHOT_DIR.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(SCREENSHOT_DIR, 0o700)
        out = SCREENSHOT_DIR / f"shot-{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(2)}.png"
    monitor = (monitor or "").strip()
    mon = None
    if monitor and monitor.lower() != "all":
        mons = _monitors()
        mon = next((m for m in mons if str(m.get("name", "")).lower() == monitor.lower()), None)
        if mon is None:
            names = ", ".join(str(m.get("name", "")) for m in mons) or "none found"
            raise HandsError(f"no monitor named {monitor!r} (monitors: {names})")
    elif not monitor:
        mon = next((m for m in _monitors() if m.get("focused")), None)
    if reg is not None:
        if monitor.lower() == "all":
            raise HandsError("region works on one monitor: pick a monitor name or leave monitor empty "
                             "for the focused monitor")
        if mon is None:
            raise HandsError("I need a single monitor for a zoomed region, and Hyprland didn't tell me the "
                             "focused monitor; pass its name")
    _until_drawn(mon)
    r = None
    if mon is not None:
        r = _run_gui([grim, "-o", str(mon.get("name", "")), str(out)], timeout=15)
        if r.returncode != 0:
            if monitor or reg is not None:
                raise HandsError((r.stderr or "grim failed").strip()[:300])
            mon, r = None, None
    if r is None:
        r = _run_gui([grim, str(out)], timeout=15)
    if r.returncode != 0:
        raise HandsError((r.stderr or "grim failed").strip()[:300])
    if reg is not None and mon is not None:
        try:
            from PIL import Image
            with Image.open(out) as im:
                iw, ih = im.size
                rx, ry, rw, rh = reg
                x1 = max(0, min(iw - 1, int(round(rx * iw / 1000))))
                y1 = max(0, min(ih - 1, int(round(ry * ih / 1000))))
                x2 = max(x1 + 1, min(iw, int(round((rx + rw) * iw / 1000))))
                y2 = max(y1 + 1, min(ih, int(round((ry + rh) * ih / 1000))))
                cropped = im.crop((x1, y1, x2, y2))
                cropped.load()
            cropped.save(out, format="PNG")
        except HandsError:
            raise
        except Exception as e:  # noqa: BLE001
            raise HandsError(f"couldn't crop the screenshot region: {type(e).__name__}: {e}")
    try:
        os.chmod(out, 0o600)
        size = out.stat().st_size
    except OSError:
        size = 0
    # Keep the last 20 screenshots in the owner-only folder.
    if not path and SCREENSHOT_DIR.is_dir():
        shots = sorted(SCREENSHOT_DIR.glob("shot-*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in shots[20:]:
            try:
                old.unlink()
            except OSError:
                pass
    # Her next click/move_cursor positions are on this picture (or zoomed region) at 0-1000 across it.
    _LAST_SHOT.clear()
    _LAST_SHOT["monitor"] = str(mon.get("name") or "") if mon is not None else "all"
    _LAST_SHOT["region"] = reg if mon is not None else None
    try:
        _LAST_SHOT["workspaces"] = {
            _monitor_info_name(m): _ws_label_of(m.get("activeWorkspace"))
            for m in _monitors() if isinstance(m, dict) and not m.get("disabled")}
    except Exception:  # noqa: BLE001
        _LAST_SHOT["workspaces"] = {}
    if mon is not None:
        where = f"{mon.get('name')} ({mon.get('width')}x{mon.get('height')})"
    else:
        where = "all screens"
    if reg is not None:
        where += " region " + ",".join(
            str(int(v)) if float(v).is_integer() else f"{v:g}" for v in reg)
    return f"Screenshot of {where} saved to {out} ({_human(size)})."


# --- audit log ----------------------------------------------------------------------------------------

def audit(host: str, tool: str, target: str, outcome: str, ms: int = 0) -> None:
    """One owner-only line per action: when, where, what, how it went. Never file contents or output; secrets redacted."""
    try:
        redactor = permissions._load_rule("redact_rule")
        target_text = redactor.redact(str(target))
        outcome_text = redactor.redact(str(outcome))
    except Exception:
        target_text, outcome_text = str(target), str(outcome)
    rec = {"t": round(time.time(), 3), "host": host, "tool": tool, "target": target_text[:400],
           "outcome": outcome_text[:200], "ms": ms}
    with _audit_lock:
        AUDIT_PATH.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(AUDIT_PATH, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")


def prune_audit(now: float | None = None) -> int:
    """Drop audit lines older than [privacy] tool_log_days and keep at most audit_max_lines."""
    if not AUDIT_PATH.exists():
        return 0
    days = PRIVACY.get("tool_log_days", 30)
    cutoff = (now or time.time()) - days * 86400 if days > 0 else float("-inf")       # 0: for ever, only the cap below
    with _audit_lock:
        lines = AUDIT_PATH.read_text(encoding="utf-8").splitlines()
        keep = []
        for line in lines:
            try:
                if json.loads(line).get("t", 0) >= cutoff:
                    keep.append(line)
            except json.JSONDecodeError:
                continue
        keep = keep[-H["audit_max_lines"]:]
        removed = len(lines) - len(keep)
        if removed:
            tmp = AUDIT_PATH.with_name(AUDIT_PATH.name + ".tmp")
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write("".join(line + "\n" for line in keep))
            os.replace(tmp, AUDIT_PATH)
    return removed


def forget_audit() -> int:
    if not AUDIT_PATH.exists():
        return 0
    with _audit_lock:
        n = len(AUDIT_PATH.read_text(encoding="utf-8").splitlines())
        AUDIT_PATH.unlink()
    return n
