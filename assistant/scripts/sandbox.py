"""The sandbox for her commands: bubblewrap, and Landlock (or seccomp) for what bubblewrap leaves open. Used by both Repls (desk/confined.py) and
the coding jobs (server/jobs.py). Standard library only; Linux with bubblewrap.

What a command in it can do:
- write in the project, in temp folders and in build caches; everything else is read-only;
- read as they can, except keys and secrets: the privacy exclusion list, key folders, browser profiles, her own keys and data;
- use the network;
- see and stop only its own processes. When it ends, all it started ends too.

What it can't, and why that needs more than a read-only disk:
- Sockets. A read-only disk doesn't stop a program from connecting to one, and Docker's, systemd's or their terminal's socket is full control of the
  computer. /run is empty in here, and the kernel refuses every socket that was made outside, wherever it is (/tmp has kitty's and tmux's), also those
  without a file. An older kernel can't tell them apart: there no unix sockets at all.
- Git. `git status`, which they, Cerys Desktop or their prompt runs a second later outside, starts programs that .git/config names, and hooks. So those are
  read-only, .git can't be swapped for another, and a repository that a command made with such settings is set aside (Box.after).
- Build caches are her own (~/.cache/cerys/sandbox), not theirs: their next build outside would run what a command left in their.

`python3 scripts/sandbox.py run [--root DIR] -- command ...` runs one by hand, `... job AGENT -- command ...` is what a coding job uses.
"""
from __future__ import annotations

import ctypes
import fnmatch
import importlib.util
import os
import pwd
import re
import shutil
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Iterable
from pathlib import Path

HOME = Path.home()
REPO = Path(__file__).resolve().parent.parent
UID = os.getuid()
# Their real home folder too: her replies to messages run with a throwaway HOME, and their keys aren't in that one.
HOMES = tuple(dict.fromkeys((HOME, Path(pwd.getpwuid(UID).pw_dir))))
RUNTIME = f"/run/user/{UID}"
HER_CODE = ("desk", "scripts", "server", "config", "web", "skills", "systemd")   # what she runs from: read-only without /selfedit

# -- what is hidden ----------------------------------------------------------------------------------
def _sensitive_mod():
    spec = importlib.util.spec_from_file_location("cerys_sensitive", Path(__file__).with_name("sensitive.py"))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


SENSITIVE = _sensitive_mod()
KEY_FOLDERS = SENSITIVE.KEY_FOLDERS
KEY_FILES = SENSITIVE.KEY_FILES
DEFAULT_NAMES = list(SENSITIVE.SECRET_NAME_PATTERNS)
_WORDS = ("*secret*", "*password*", "*credential*")                    # "cheap_passwords.py" is code, not a password
_CODE = {".py", ".pyc", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".svelte", ".vue", ".rs", ".go", ".c", ".h", ".cc", ".cpp", ".hpp", ".java", ".kt", ".swift", ".rb", ".php", ".nim", ".zig",
         ".lua", ".sh", ".bash", ".fish", ".zsh", ".css", ".scss", ".html", ".md", ".rst", ".adoc", ".svg", ".png", ".jpg", ".ogg", ".page", ".so", ".o", ".d", ".rlib", ".rmeta", ".map", ".snap", ".1", ".3", ".5",
         ".8", ".gz", ".jar", ".dll", ".exe", ".crate", ".sql", ".patch", ".diff"}
_EXAMPLE = re.compile(r"\.(?:example|sample|template|dist|defaults?)$", re.I)
_NOT_LOOKED_IN = (".git", "node_modules", "site-packages")
_SECRET_ENV = re.compile(r"(?:^|_)(?:API_?KEY|KEY|TOKEN|SECRET|PASSWORD|PASSWD|PASS|PASSPHRASE|CREDENTIALS?|COOKIE|AUTH_SOCK)(?:_|$)", re.I)
_OUTSIDE_ENV = re.compile(r"^(?:DBUS_|KITTY_|TMUX|HYPRLAND_|SWAYSOCK|I3SOCK|DISPLAY$|WAYLAND_|XAUTHORITY$|GPG_|GNOME_KEYRING|SSH_|DOCKER_HOST$|NOTIFY_SOCKET$|LISTEN_|JOURNAL_STREAM$|INVOCATION_ID$|MANAGERPID)")
_LOGIN_URL = re.compile(r"://[^/\s:@]+:[^@\s]+@")

# -- build caches ------------------------------------------------------------------------------------
# In ~/.cache these are her own; what else is there is theirs, to read.
BUILD = {"pip", "uv", "go-build", "go-mod", "pnpm", "yarn", "bun", "deno", "node", "node-gyp", "npm", "cargo", "gradle", "electron", "electron-builder", "pre-commit", "ccache", "sccache", "mypy", "ruff", "black",
         "pypoetry", "pdm", "hatch", "virtualenv", "typescript", "turbo", "esbuild", "vitest", "matplotlib", "fontconfig", "nim", "zig", "composer", "nuget", "maven", "pytest", "opencode", "mesa_shader_cache"}

# Folders in a project that make other programs run something: read-only when they are there.
_STARTS_THINGS = (".claude", ".codex", ".opencode", ".mcp.json", ".vscode", ".idea", ".envrc", ".husky")
_SET_ASIDE = (".claude", ".codex", ".mcp.json")                        # new ones a command left: their next session with that program would run them
_GIT_FINE = re.compile(r"^(?:core\.(?:repositoryformatversion|filemode|bare|logallrefupdates|ignorecase|precomposeunicode|symlinks|autocrlf|eol|safecrlf)|"
                       r"extensions\.(?:objectformat|refstorage|partialclone|compatobjectformat)|remote\..*\.(?:url|pushurl|fetch|tagopt|prune|promisor|partialclonefilter)|"
                       r"branch\..*\.(?:remote|merge|rebase|description)|user\.(?:name|email)|submodule\..*\.(?:url|active)|submodule\.active|pull\.(?:rebase|ff)|"
                       r"push\.(?:default|autosetupremote|followtags)|commit\.gpgsign)$", re.I)         # not on it: anything that names a program, a hook or another folder

# -- pid 1 in the sandbox ----------------------------------------------------------------------------
# Closes the sockets, starts the command, waits for it. When it leaves, the kernel ends everything the command started. Given as text (in the
# environment, so that `ps` stays readable), so that no file a command could change is read for it.
_INIT = r'''
import ctypes, os, signal, struct, sys
how, status, argv = sys.argv[1], int(sys.argv[2]), sys.argv[3:]
libc = ctypes.CDLL(None, use_errno=True)
def no(what):
    os.write(2, ("[Sandbox] The command was not started: %s.\n" % what).encode())
    os._exit(125)
libc.prctl(1, 9, 0, 0, 0)
if libc.prctl(38, 1, 0, 0, 0):
    no("the kernel refused no_new_privs")
if how == "landlock":
    attr = struct.pack("=QQQ", (1 << 16) | (1 << 13), 0, 3)
    fd = libc.syscall(444, attr, len(attr), 0)
    if fd < 0:
        no("Landlock couldn't close the sockets")
    # Handling any filesystem right (RESOLVE_UNIX, 1<<16) also denies REFER (1<<13) by default,
    # so renaming between folders (git commit, mv) needs REFER allowed for the whole file tree.
    root = os.open("/", os.O_PATH | os.O_CLOEXEC)
    try:
        rule = struct.pack("=Qi", 1 << 13, root)
        if libc.syscall(445, fd, 1, rule, 0):
            no("Landlock couldn't allow renames between folders")
    finally:
        os.close(root)
    if libc.syscall(446, fd, 0):
        no("Landlock couldn't close the sockets")
    os.close(fd)
else:
    arch, nr = {"x86_64": (0xC000003E, 41), "aarch64": (0xC00000B7, 198)}[os.uname().machine]
    op = lambda code, k, t=0, f=0: struct.pack("=HBBI", code, t, f, k)
    LD, JEQ, JGE, RET, ERR = 0x20, 0x15, 0x35, 0x06, 0x00050000
    prog = b"".join([op(LD, 4), op(JEQ, arch, 1, 0), op(RET, ERR | 38), op(LD, 0), op(JGE, 0x40000000, 4, 0), op(JEQ, 425, 3, 0), op(JEQ, nr, 0, 3),
                     op(LD, 16), op(JEQ, 1, 0, 1), op(RET, ERR | 1), op(RET, 0x7FFF0000)])
    held = ctypes.create_string_buffer(prog, len(prog))
    fprog = struct.pack("=H6xQ", len(prog) // 8, ctypes.addressof(held))
    if libc.prctl(22, 2, fprog, 0, 0):
        no("seccomp couldn't close the sockets")
def tell(what):
    try:
        os.write(status, what)
    except OSError:
        pass
if status >= 0:
    os.set_inheritable(status, False)
pid = os.fork()
if pid == 0:
    for s in range(1, 65):
        try:
            signal.signal(s, signal.SIG_DFL)
        except (OSError, ValueError):
            pass
    tell(b"up\n")
    try:
        os.execvp(argv[0], argv)
    except OSError as e:
        os.write(2, ("%s: %s\n" % (argv[0], e.strerror)).encode())
        os._exit(127 if e.errno == 2 else 126)
while True:
    try:
        done, how_it_ended = os.wait()
    except InterruptedError:
        continue
    if done == pid:
        break
if status >= 0:
    left = sum(1 for d in os.listdir("/proc") if d.isdigit() and d != "1" and open("/proc/%s/stat" % d).read().rsplit(")", 1)[1].split()[0] != "Z")
    tell(b"left %d\n" % left)
code = os.waitstatus_to_exitcode(how_it_ended)
os._exit(code if code >= 0 else 128 - code)
'''


class SandboxError(RuntimeError):
    pass


def _landlock() -> bool:
    """Can this kernel refuse sockets that were made outside (since 2026)?"""
    libc = ctypes.CDLL(None, use_errno=True)
    attr = struct.pack("=QQQ", (1 << 16) | (1 << 13), 0, 3)
    fd = libc.syscall(444, attr, len(attr), 0)
    if fd < 0:
        return False
    os.close(fd)
    return True


_state: dict = {"why": None, "sockets": ""}
SOCKETS = ""                                   # tests set "seccomp" to try the way of older kernels


def sockets() -> str:
    if SOCKETS:
        return SOCKETS
    if not _state["sockets"]:
        _state["sockets"] = "landlock" if _landlock() else "seccomp"
    return _state["sockets"]


def why_not() -> str:
    """Empty when it works here (tried once, for real), else the reason in plain words."""
    if _state["why"] is None:
        if not sys.platform.startswith("linux"):
            _state["why"] = "it needs Linux"
        elif not shutil.which("bwrap"):
            _state["why"] = "bubblewrap (bwrap) isn't installed"
        elif sockets() == "seccomp" and os.uname().machine not in ("x86_64", "aarch64"):
            _state["why"] = "this processor isn't supported"
        else:
            try:
                r = subprocess.run([*_front(), "--unshare-user", "--unshare-pid", "--as-pid-1", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--", *_init(-1), "true"],
                                   capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL, env={"PATH": os.environ.get("PATH", "/usr/bin"), "_CERYS_BOX": _INIT})
                _state["why"] = "" if r.returncode == 0 else (r.stderr.strip().splitlines() or ["bubblewrap doesn't work here"])[-1][:200]
            except (OSError, subprocess.TimeoutExpired) as e:
                _state["why"] = f"bubblewrap doesn't work here ({type(e).__name__})"
    return _state["why"]


def _front() -> list[str]:
    # Ctrl+C and a stop go to the command, not to bubblewrap: that would end it before it could clean up.
    return [shutil.which("env") or "/usr/bin/env", "--ignore-signal=INT,TERM,HUP,QUIT", shutil.which("bwrap") or "bwrap"]


def _init(status: int) -> list[str]:
    return [sys.executable, "-I", "-S", "-c", "import os; exec(os.environ.pop('_CERYS_BOX'))", sockets(), str(status)]


# -- secrets -----------------------------------------------------------------------------------------
def _settings() -> dict:
    try:
        import tomllib
        return tomllib.loads((REPO / "config" / "settings.toml").read_text(encoding="utf-8"))
    except (OSError, ValueError, ImportError):
        return {}


_conf: dict = {}


def _lists() -> tuple[list[str], list[Path]]:
    """(the names on the exclusion list, private folders) from settings.toml, read once."""
    if not _conf:
        s = _settings()
        _conf["names"] = [str(n).lower() for n in (s.get("privacy", {}).get("excluded_names") or DEFAULT_NAMES)]
        SENSITIVE.add_names(_conf["names"])
        _conf["deny"] = [Path(os.path.expanduser(str(p))) for p in s.get("hands", {}).get("deny_paths") or []]
    return _conf["names"], _conf["deny"]


_freedom = None


def closed_folders() -> list[Path]:
    """Folders nothing in here sees: those from settings.toml, and the ones on their own list (freedom.py), as it is now."""
    global _freedom
    if _freedom is None:
        spec = importlib.util.spec_from_file_location("sandbox_freedom", Path(__file__).with_name("freedom.py"))
        assert spec and spec.loader
        _freedom = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_freedom)
    return [*_lists()[1], *_freedom.folders("block")]


def _name_hits(name: str) -> str:
    low = name.lower()
    return next((p for p in _lists()[0] if fnmatch.fnmatchcase(low, p)), "")


def _is_secret(path: str) -> bool:
    """A file whose name is on the list, and that isn't one of the well-known harmless ones."""
    name = os.path.basename(path)
    hit = _name_hits(name)
    if not hit or _EXAMPLE.search(name):
        return False
    low = name.lower()
    if hit in _WORDS and os.path.splitext(low)[1] in _CODE:
        return False
    if low.endswith((".pem", ".npmrc", ".pypirc")):                    # a certificate everybody has, or settings without a login
        try:
            with open(path, "rb") as f:
                head = f.read(400_000)
        except OSError:
            return True
        return re.search(rb"PRIVATE KEY" if low.endswith(".pem") else rb"(?i)_auth|password|token", head) is not None
    return True


def _find(root: Path, skip: tuple[str, ...] = ()) -> list[str]:
    """Files under root whose name, or a folder's name on the way, is on the exclusion list."""
    names = _lists()[0]
    if rg := shutil.which("rg"):
        cmd = [rg, "--no-config", "--files", "--hidden", "--no-ignore", "--null", "--no-messages"]
        for n in names:
            cmd += ["--iglob", f"**/{n}"] + (["--iglob", f"**/{n}/**"] if n in _WORDS else [])
        cmd += [x for d in (*_NOT_LOOKED_IN, *skip) for x in ("-g", f"!**/{d}/**" if "/" not in d else f"!{d}/**")]
        cmd.append(str(root))
    else:
        cmd = ["find", str(root), "-xdev", "("] + [x for d in _NOT_LOOKED_IN for x in ("-name", d, "-o")][:-1] + [")", "-prune", "-o", "-type", "f", "("]
        cmd += [x for n in names for x in ("-iname", n, "-o")] + [x for n in names if n in _WORDS for x in ("-ipath", f"*/{n}/*", "-o")]      # and what lies in a folder with such a name
        cmd = cmd[:-1] + [")", "-print0"]
    try:
        r = subprocess.run(cmd, capture_output=True, timeout=60, stdin=subprocess.DEVNULL, cwd="/")
    except (OSError, subprocess.TimeoutExpired) as e:
        raise SandboxError(f"the search for secret files didn't finish ({type(e).__name__})") from None
    return [os.fsdecode(p) for p in r.stdout.split(b"\0") if p]


def _collapse(files: list[str], base: Path, roots: list[Path]) -> tuple[set[str], set[str]]:
    """(folders, files) to hide. Outside the project a folder with such a name goes as a whole; in it only the files in it that aren't code."""
    folders: set[str] = set()
    single: set[str] = set()
    top = len(base.parts)
    for f in files:
        parts = Path(f).parts
        folder = next((i for i in range(top, len(parts) - 1) if _name_hits(parts[i]) in _WORDS), 0)
        if folder:
            where = Path(*parts[:folder + 1])
            if not any(r == where or where in r.parents or r in where.parents for r in roots):
                folders.add(str(where))
                continue
            if os.path.splitext(f)[1].lower() not in _CODE:
                single.add(f)
                continue
        if _is_secret(f):
            single.add(f)
    return folders, single


class _Secrets:
    """Where the secret files in their home folder are. Only in memory, looked up again every ten minutes."""
    EVERY = 600

    def __init__(self) -> None:
        self.lock, self.files, self.at, self.busy = threading.Lock(), None, 0.0, False

    def _look(self) -> None:
        try:
            found = [f for home in HOMES if home.is_dir() for f in _find(home)]
            self.files, self.at = found, time.monotonic()
        finally:
            self.busy = False

    def get(self, fresh: bool = False) -> list[str]:
        with self.lock:
            if self.files is None or fresh:
                self._look()
            elif time.monotonic() - self.at > self.EVERY and not self.busy:
                self.busy = True
                threading.Thread(target=self._look, name="sandbox-secrets", daemon=True).start()
            return list(self.files or [])


_secrets = _Secrets()


def warm() -> None:
    """Looks for the secret files now, in the background, so that her first command doesn't wait for it."""
    if not why_not():
        threading.Thread(target=_secrets.get, name="sandbox-warm", daemon=True).start()


# -- git ---------------------------------------------------------------------------------------------
def _repo(root: Path) -> tuple[Path, Path, Path] | None:
    """(.git, its git folder, the shared git folder) of the repository that root is in. A .git file only counts when the place it names knows it too:
    a command could have written one that points at any folder, and that folder would become writable."""
    for top in (root, *root.parents):
        dot = top / ".git"
        if not os.path.lexists(dot):
            continue
        if dot.is_symlink():
            return None
        if dot.is_dir():
            return (dot, dot, dot) if _is_git(dot) and not (dot / "commondir").exists() else None
        try:
            folder = Path(os.path.normpath(top / dot.read_text(encoding="utf-8").partition("gitdir:")[2].strip()))
            if folder.is_symlink() or not folder.is_dir():
                return None
            if (folder / "commondir").is_file():                       # a linked worktree
                shared = Path(os.path.normpath(folder / (folder / "commondir").read_text(encoding="utf-8").strip()))
                back = Path(os.path.normpath((folder / "gitdir").read_text(encoding="utf-8").strip()))
                return (dot, folder, shared) if back == dot and folder.parent == shared / "worktrees" and _is_git(shared) else None
            tree = re.search(r"(?im)^\s*worktree\s*=\s*(.+?)\s*$", (folder / "config").read_text(encoding="utf-8"))      # a submodule
            return (dot, folder, folder) if tree and _is_git(folder) and Path(os.path.normpath(folder / tree[1])) == top else None
        except (OSError, UnicodeDecodeError):
            return None
    return None


def _is_git(folder: Path) -> bool:
    return (folder / "HEAD").is_file() and (folder / "objects").is_dir() and (folder / "refs").is_dir() and (folder / "config").is_file()


def _git_settings(config: Path) -> dict[str, str] | None:
    try:
        r = subprocess.run(["git", "config", "--file", str(config), "--no-includes", "--null", "--list"], capture_output=True, text=True, errors="replace", timeout=5, stdin=subprocess.DEVNULL, cwd="/",
                           env={"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": "/nonexistent"})
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode:
        return None
    rows = [row.partition("\n") for row in r.stdout.split("\0") if row]
    return {key: value for key, _, value in rows}


def _starts_programs(git: Path) -> bool:
    """Would git, run in this repository by somebody else, start a program that its settings or hooks name?"""
    if (git / "commondir").exists() or (git / "config.worktree").exists() or git.is_symlink() or not git.is_dir():
        return True
    settings = _git_settings(git / "config") if (git / "config").is_file() else {}
    if settings is None or any(not _GIT_FINE.match(k) or "ext::" in v for k, v in settings.items()):
        return True
    hooks = git / "hooks"
    return hooks.is_symlink() or (hooks.is_dir() and any(not h.name.endswith(".sample") for h in hooks.iterdir()))


# -- the box -----------------------------------------------------------------------------------------
def store() -> Path:
    base = os.environ.get("CERYS_CACHE_DIR")
    return (Path(base).expanduser() if base else HOME / ".cache" / "cerys") / "sandbox"


def _own(path: Path) -> Path:
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    return path


def is_project(root: Path) -> bool:
    """Their home folder, or one above it, isn't a project: writable there would mean everything."""
    return root != HOME and root not in HOME.parents and len(root.parts) > 1


class Box:
    """One policy: where commands may write, and what they don't see. `roots`: the project and the folders they granted."""

    def __init__(self, roots: list[Path], *, read_only: Iterable[Path] = (), selfedit: bool = False, also_write: Iterable[Path] = (), show: Iterable[Path] = (), nobody: bool = False):
        self.asked_roots = [Path(r).resolve() for r in roots]
        self.roots = [r for r in self.asked_roots if is_project(r) and r.is_dir()]
        self.read_only = [Path(r).resolve() for r in read_only]
        self.selfedit, self.nobody = selfedit, nobody
        self.also_write, self.show = [Path(p) for p in also_write], [Path(p) for p in show]
        self.hidden: set[str] = set()
        self.path = ""                                                 # another PATH than this program's own
        self._before: dict = {}

    def writable(self) -> list[Path]:
        """Where a write lands where it says. Not ~/.cache: in there it is her own that a command changes, so naming it means their."""
        return [*self.roots, *self.also_write, Path("/tmp"), Path("/var/tmp"), Path("/dev")]

    def may_write(self, path: Path) -> bool:
        return any(path == w or w in path.parents for w in self.writable())

    def _git(self, ops: dict) -> None:
        for root in self.roots:
            found = _repo(root)
            if not found:
                continue
            dot, folder, shared = found
            if folder == shared:
                ops[folder] = ("--bind", folder)                       # a mount of its own: it can't be renamed and replaced
                if dot != folder:
                    ops[dot] = ("--ro-bind", dot)
            else:                                                      # a linked worktree: its own part, and what a commit adds to the shared one
                ops[dot] = ("--ro-bind", dot)
                ops[folder] = ("--bind", folder)
                for name in ("objects", "refs", "logs"):
                    if (shared / name).is_dir():
                        ops[shared / name] = ("--bind", shared / name)
                for name in ("commondir", "gitdir"):
                    ops[folder / name] = ("--ro-bind", folder / name)
            guarded = [shared, *(Path(d) for d, _, files in os.walk(shared / "modules") if "HEAD" in files and "config" in files)] if (shared / "modules").is_dir() else [shared]
            for one in guarded:
                hooks = one / "hooks"
                if not os.path.lexists(hooks):
                    hooks.mkdir(exist_ok=True)                         # else a command could make it
                for guard in (one / "config", hooks, one / "config.worktree", folder / "config.worktree"):
                    if guard.exists() and not guard.is_symlink():
                        ops[guard] = ("--ro-bind", guard)
            hooks_path = (_git_settings(shared / "config") or {}).get("core.hookspath", "")
            if hooks_path:
                where = Path(os.path.normpath(dot.parent / os.path.expanduser(hooks_path)))
                if where.is_dir() and not where.is_symlink():
                    ops[where] = ("--ro-bind", where)

    def _ops(self, fresh: bool, quick: bool) -> list[tuple[Path, tuple]]:
        """What is mounted where. A dict by place, then sorted so that a folder comes before what is in it."""
        ops: dict[Path, tuple] = {}
        own = store()
        _own(own)
        for tmp in {Path("/tmp"), Path("/var/tmp"), Path(os.environ.get("TMPDIR") or "/tmp").resolve()}:
            if tmp.is_dir() and is_project(tmp):
                ops[tmp] = ("--bind", tmp)
        cache = HOME / ".cache"
        if cache.is_dir():
            real = cache.resolve()
            ops[real] = ("--bind", _own(own / "cache"))
            for entry in os.scandir(real):
                if entry.name in BUILD:
                    if entry.is_dir():
                        _own(own / "cache" / entry.name)
                elif not entry.is_symlink():
                    ops[real / entry.name] = ("--ro-bind-try", Path(entry.path))      # programs come and go in there
        pnpm = HOME / ".local/share/pnpm/store"
        if pnpm.is_dir():
            ops[pnpm.resolve()] = ("--bind", _own(own / "pnpm-store"))
        for w in self.also_write:
            if w.exists():
                ops[w.resolve()] = ("--bind", w.resolve())
        for root in self.roots:
            ops[root] = ("--bind", root)
        self._git(ops)
        for root in self.roots:
            for name in _STARTS_THINGS:
                if (root / name).exists() and not (root / name).is_symlink():
                    ops[root / name] = ("--ro-bind", root / name)
        if not self.selfedit:
            for name in HER_CODE:
                if (REPO / name).is_dir():
                    ops[REPO / name] = ("--ro-bind", REPO / name)
        for r in self.read_only:
            if r.exists():
                ops[r] = ("--ro-bind", r)

        config = Path(os.environ.get("CERYS_CONFIG_DIR") or HOME / ".config" / "cerys").expanduser()
        data = Path(os.environ.get("ASSISTANT_DATA_DIR") or HOME / ".local/share/cerys/data").expanduser()
        folders = {str(p.resolve()) for p in (*(h / k for h in HOMES for k in KEY_FOLDERS), *(h / k for h in HOMES for k in (".config/cerys", ".local/share/cerys/data")),
                                             *closed_folders(), config, data, REPO / "data") if p.is_dir()}
        files = {str(p.resolve()) for p in (*(h / k for h in HOMES for k in KEY_FILES), *(p for h in HOMES for p in h.glob(".*_history*")), REPO / "config" / "secrets.toml", REPO / "config" / "private_strings.txt") if p.is_file()}
        groups = [*([] if quick else [(h, [f for f in _secrets.get(fresh) if f.startswith(f"{h}/")]) for h in HOMES]), *((r, _find(r)) for r in self.roots)]
        for base, found in groups:
            more, single = _collapse(found, base, self.roots)
            folders |= more
            files |= single
        shown = {str(p.resolve()) for p in self.show}
        # Never un-hide a key folder or private app dir just because it was made a working root: a session
        # that moves into ~/.config/cerys or ~/.config/gh must not expose it.
        folders = {f for f in folders - shown if os.path.isdir(f)}
        built = tuple(str(HOME / ".cache" / b) + "/" for b in BUILD)
        inside = tuple(f + "/" for f in folders)
        keep = tuple(str(r) + "/" for r in self.roots)
        files = {f for f in files - shown if not f.startswith(built) and (not f.startswith(inside) or f.startswith(keep)) and os.path.isfile(f) and not os.path.islink(f)}
        denied = own / "denied"
        if not denied.exists():
            os.close(os.open(denied, os.O_CREAT | os.O_WRONLY, 0o000))
        for f in folders:
            ops[Path(f)] = ("--tmpfs", None)
        for f in files:
            ops[Path(f)] = ("--ro-bind", denied)
        if (config / "skills").is_dir() and str(config.resolve()) in folders:       # a skill can bring a script
            ops[config.resolve() / "skills"] = ("--ro-bind", config / "skills")
        self.hidden = folders | files
        return sorted(ops.items(), key=lambda kv: len(kv[0].parts))

    def args(self, cwd: Path, *, fresh: bool = False, quick: bool = False, also_hide: Iterable[str] = ()) -> list[str]:
        out = [*(["--unshare-net"] if quick else []), "--unshare-user", "--unshare-pid", "--unshare-ipc", "--unshare-uts", "--as-pid-1", "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc", "--tmpfs", "/run"]
        out += ["--perms", "0700", "--dir", RUNTIME]
        names = Path("/etc/resolv.conf").resolve()
        if source := _names_from(names):
            out += ["--ro-bind", str(source), str(names)]
        if Path("/run/media").is_dir():
            out += ["--ro-bind", "/run/media", "/run/media"]
        for place, (how, source) in self._ops(fresh, quick):
            out += [how, str(source), str(place)] if source is not None else ["--perms", "0700", how, str(place)]
        for place in also_hide:
            out += ["--perms", "0700", "--tmpfs", place]
        return [*out, "--unsetenv", "TMUX", "--unsetenv", "TMUX_PANE", "--chdir", str(cwd)]

    def env(self, given: dict | None = None) -> dict[str, str]:
        source = dict(os.environ if given is None else given)
        out = {k: v for k, v in source.items() if not _SECRET_ENV.search(k) and not _OUTSIDE_ENV.match(k) and not _LOGIN_URL.search(v)}
        cache = f"{HOME}/.cache"
        if self.path:
            out["PATH"] = self.path
        return out | {"XDG_RUNTIME_DIR": RUNTIME, "XDG_CACHE_HOME": cache, "CARGO_HOME": f"{cache}/cargo", "GOMODCACHE": f"{cache}/go-mod", "GRADLE_USER_HOME": f"{cache}/gradle", "npm_config_cache": f"{cache}/npm",
                      "BUN_INSTALL_CACHE_DIR": f"{cache}/bun", "NUGET_PACKAGES": f"{cache}/nuget", "UV_LINK_MODE": "copy", "GIT_TERMINAL_PROMPT": "0", "CERYS_SANDBOXED": "1", "_CERYS_BOX": _INIT}

    # -- running --
    def ready(self, argv: list[str], cwd: str | Path, *, fresh: bool = False, quick: bool = False, status: int = -1) -> tuple[list[str], int]:
        """(what to start, a file descriptor it needs). The list of what is hidden goes in through that, not over the command line, where every process can read it.
        quick: for a short look by the desk itself; without a network, so their home folder needn't be searched for secrets first."""
        self._note_before()
        rows = self.args(Path(cwd), fresh=fresh, quick=quick)
        fd = os.memfd_create("cerys-sandbox")
        os.write(fd, b"".join(os.fsencode(a) + b"\0" for a in rows))
        os.lseek(fd, 0, os.SEEK_SET)
        return [*_front(), "--args", str(fd), "--", *_init(status), *argv], fd

    def start(self, argv: list[str], cwd: str | Path, *, fresh: bool = False, quick: bool = False, status: int = -1, env: dict | None = None, **popen) -> subprocess.Popen:
        ready, fd = self.ready(argv, cwd, fresh=fresh, quick=quick, status=status)
        try:
            return subprocess.Popen(ready, env=self.env(env), cwd="/", pass_fds=(fd, status) if status >= 0 else (fd,), **popen)
        finally:
            os.close(fd)

    def in_terminal(self, command: str, cwd: str | Path, folder: str) -> str:
        """The same as a line for a shell that somebody else starts (tmux, scripts/look.py), with its list in `folder`, which the command doesn't see."""
        self._note_before()
        rows = self.args(Path(cwd), also_hide=[folder])
        import shlex
        fd = os.open(f"{folder}/box", os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(b"".join(os.fsencode(a) + b"\0" for a in rows))
        return "exec " + shlex.join([*_front(), "--args", "9", "--", *_init(-1), "/bin/sh", "-c", command]) + f" 9<{shlex.quote(folder + '/box')}"

    # -- afterwards --
    def _note_before(self) -> None:
        self._before = {str(r): ({n for n in _SET_ASIDE if os.path.lexists(r / n)}, os.path.lexists(r / ".git")) for r in self.roots}

    def after(self, long: bool = False) -> str:
        """Sets aside what a command left in the project so that a program outside would run it: a repository with such settings, settings of a coding agent.
        long: it ran for so long (a server) that they may have made them themselves in the meantime. Then they are only named."""
        gone, seen = [], []
        for root in self.roots:
            had, had_git = self._before.get(str(root), (set(_SET_ASIDE), True))
            for name in _SET_ASIDE:
                if name not in had and os.path.lexists(root / name):
                    seen.append(name) if long else gone.append(self._aside(root / name))
            git = root / ".git"
            if had_git:
                planted = git / "commondir"
                if git.is_dir() and not git.is_symlink() and os.path.lexists(planted):
                    planted.unlink(missing_ok=True)
                    gone.append(f"{planted} (removed)")
            elif os.path.lexists(git) and _starts_programs(git):
                seen.append(".git") if long else gone.append(self._aside(git))
        if seen:
            return (f"[Sandbox] While this ran, {', '.join(seen)} appeared in the project, and programs outside the sandbox run what it names. If the command made it and not they, "
                    "say so to them before anything else happens in this folder.")
        if not gone:
            return ""
        return ("[Sandbox] This was set aside, because programs outside the sandbox would run what it names: " + ", ".join(gone) + ". Make such files with write_file, where they see them.")

    @staticmethod
    def _aside(path: Path) -> str:
        to = path.with_name(f"{path.name.lstrip('.')}.set-aside-{time.strftime('%H%M%S')}")
        os.rename(path, to)
        return f"{path.name} (now {to.name})"

    # -- why it failed --
    def explain(self, text: str) -> str:
        """What stopped a command, in plain words, or empty when it wasn't the sandbox."""
        why = self._why(text[-20_000:])
        if not why:
            return ""
        if self.nobody:
            then = "Nobody can be asked in here. Do it in a way that fits, or leave that part out and say so at the end."
        else:
            then = "If the task needs it, call the same tool again with outside=true: they are asked first. Otherwise do it inside the project. Trying other ways around it won't work."
        return f"[Sandbox] {why} {then}"

    def _why(self, text: str) -> str:
        where = ", ".join(str(r).replace(str(HOME), "~", 1) for r in self.roots)
        may = f"Commands can write only in the project ({where}), temp folders and build caches." if where else \
              "She was started in their home folder, which is no project, so commands can write only in temp folders and build caches."
        for line in text.splitlines():
            if re.search(r"could not lock config file|unable to (?:create|write).*\.git/(?:config|hooks)|\.git/(?:config|hooks).*(?:busy|unwritable|read-only)", line, re.I):
                return "Commands can't change git's settings or hooks: programs outside would run what they name."
            if re.search(r"read-only file system|EROFS|os error 30\b", line, re.I):
                about = re.sub(r"^\S+:\s", "", line)                      # without the program's own name in front
                paths = [p for p in _paths(about) or _paths(line) if not self.may_write(Path(p))]
                return f"The command was stopped from writing{' to ' + paths[0] if paths else ' outside the project'}. {may}"
            if re.search(r"denied|EACCES|no such file|ENOENT|cannot access|can't open|cannot open|not found|unable to", line, re.I):
                for p in _paths(line):
                    if any(p == h or p.startswith(h + "/") for h in self.hidden):
                        return f"{p} is a key or a secret, or lies in a folder with them. Commands don't get to see those."
        for pattern, why in _SIGNS:
            if re.search(pattern, text, re.I):
                return why
        return ""


_SIGNS = (
    (r"docker\.sock|docker daemon|docker API|podman\.sock|cannot connect to podman", "Docker can't be reached from here: whoever talks to it controls the whole computer."),
    (r"failed to connect to (?:the )?(?:\w+ scope )?bus|failed to get d-bus|connect to system bus|system has not been booted with systemd|org\.freedesktop\.|dbus-launch|cannot autolaunch d-bus|\$DBUS_SESSION_BUS_ADDRESS",
     "Services, notifications and the desktop can't be reached from here."),
    (r"no new privileges|must be (?:run as )?(?:root|superuser)|unless you are root|are you root\?|effective uid is not 0|sudo: ", "This needs administrator rights, and there are none in here."),
    (r"permission denied \(publickey|host key verification failed|could not open a connection to your authentication agent|could not read from remote repository|no ssh-agent|gpg: (?:can't connect|no secret key|signing failed)",
     "This needs their keys (ssh or gpg), and commands don't get to see those."),
    (r"could not read username for|could not read password for|gh auth login|terminal prompts disabled|HTTP 401.*github", "This needs their login, and commands don't get to see that."),
    (r"cannot open display|can't open display|could not connect to display|failed to connect to wayland|no wayland display|missing x server|HYPRLAND_INSTANCE_SIGNATURE", "The desktop can't be reached from here."),
    (r"nvidia-smi has failed|couldn't communicate with the nvidia driver|no cuda gpus|no cuda-capable|failed to initialize nvml|cuda.{0,40}not available", "The graphics card can't be reached from here."),
    (r"no such process|no process found|\bpkill: |no matching processes", "A command sees only its own processes. What was started with shell_start is stopped with shell_stop."),
)


_STUB = Path("/run/systemd/resolve/stub-resolv.conf")


def _names_from(names: Path, stub: Path = _STUB, switch: Path = Path("/etc/nsswitch.conf")) -> Path | None:
    """The file that says who turns names into addresses in there; None: the one of this computer is seen anyway. Programs outside ask systemd-resolved
    over its socket, and /run is empty in here, so only the file counts. When that names just a server on this computer that isn't resolved's own (on the
    owner's laptop nothing listens there), nothing on the internet was found: then resolved's own file is shown, the same server as for all their programs."""
    if str(names).startswith("/run/"):
        return names if names.is_file() else None
    try:
        servers = re.findall(r"(?m)^\s*nameserver\s+(\S+)", names.read_text(encoding="utf-8", errors="replace"))
        through = re.search(r"(?m)^\s*hosts:.*\bresolve\b", switch.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    dead = all((s.startswith("127.") or s == "::1") and s not in ("127.0.0.53", "127.0.0.54") for s in servers)
    return stub if dead and through and stub.is_file() else None


def _paths(line: str) -> list[str]:
    found = re.findall(r"(?:~|/)[^\s'\"`‘’“”:;,()\[\]]*[^\s'\"`‘’“”:;,()\[\].]", line)
    found += re.findall(r"['\"‘“]((?:~|/)[^'\"’”]+)['\"’”]", line)
    return [os.path.normpath(os.path.expanduser(p)) for p in dict.fromkeys(found) if len(p) > 1]


# -- by hand, and coding jobs ------------------------------------------------------------------------
# What a coding agent needs beyond the project: its own state and login. What makes it run things later, outside, stays read-only.
_AGENTS = {
    "claude": {"write": [".claude", ".claude.json"], "show": [".claude.json", ".claude/.credentials.json"],
               "keep": [".claude/" + n for n in ("settings.json", "settings.local.json", "CLAUDE.md", "agents", "commands", "skills", "plugins", "hooks", "output-styles", "rules", "statusline-command.sh")]},
    "opencode": {"write": [".local/share/opencode", ".local/state/opencode"], "show": [".local/share/opencode/auth.json"], "keep": [".local/share/opencode/bin"]},
}


def agent_box(agent: str, root: Path) -> Box:
    needs = _AGENTS.get(agent, {"write": [], "show": [], "keep": []})
    return Box([root], also_write=[HOME / p for p in needs["write"]], show=[HOME / p for p in needs["show"]], read_only=[p for k in needs["keep"] if (p := HOME / k).exists()], nobody=True)


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("run", "job", "check") or (argv[0] != "check" and "--" not in argv):
        print(__doc__, file=sys.stderr)
        return 2
    if argv[0] == "check":
        if why := why_not():
            print(f"[Sandbox] There is no sandbox on this computer: {why}.", file=sys.stderr, flush=True)
            return 125
        return 0
    cut = argv.index("--")
    options, command = argv[1:cut], argv[cut + 1:]
    root = Path(options[options.index("--root") + 1] if "--root" in options else os.getcwd())
    if why := why_not():
        # Fail closed: a coding job must never run outside the sandbox just because bubblewrap/user namespaces
        # are unavailable on this machine. The owner can still choose [jobs] sandbox = false explicitly.
        print(f"[Sandbox] There is no sandbox on this computer: {why}. Nothing was started.", file=sys.stderr, flush=True)
        return 125
    box = agent_box(options[0], root) if argv[0] == "job" else Box([root])
    try:
        proc = box.start(command, root, stdin=subprocess.DEVNULL if argv[0] == "job" else None)
    except SandboxError as e:
        print(f"[Sandbox] The command was not started: {e}.", file=sys.stderr)
        return 125
    while True:
        try:
            code = proc.wait()
            break
        except KeyboardInterrupt:
            continue
    if said := box.after():
        print(said, file=sys.stderr)
    return code


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
