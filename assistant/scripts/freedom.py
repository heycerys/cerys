"""How free she is, and the owner's own list: one file for all of Cerys, ~/.config/cerys/freedom.json (0600). Her brain (server/permissions.py), the
Repls (desk/safety.py), the sandbox and the app read it here; Settings and /permissions change it here.

    {"preset": "moderate", "rules": [{"id": "3f9a1c", "do": "block", "kind": "folder", "value": "~/Taxes"}]}

Three presets, and what each means is in WORDS below, once for every page that shows it. Without a file, or without a preset in it, the older settings
count ([permissions] mode in settings.toml, "trust" in the terminal's config.json).

The list: allow (no question), ask (always a question), block (never). The strictest that fits wins. It holds in every preset, and it is empty until the
owner writes something. An allow never goes past sudo, what can't be undone, keys and secrets, or the guard on sending.

What a block can hold, honestly: her own tools keep to it, and a blocked folder is hidden in the sandbox. A command outside the sandbox is checked by its
text, which stops habits and accidents, not a program that hides what it does.

A limit never disappears silently: a file that can't be read, or that somebody else could have written, counts as "careful", and problem() says why.
Standard library only: every part of Cerys loads this file by its path.
"""
from __future__ import annotations

import contextlib
import fcntl
import importlib.util
import json
import os
import pwd
import re
import secrets
import shlex
import stat
from pathlib import Path
from typing import NamedTuple

PRESETS = ("careful", "moderate", "free")
OLDER = {"ask": "careful", "trust": "free"}                  # what the settings said before there were three
DOES = ("allow", "ask", "block")
KINDS = ("command", "folder", "site", "ability")
MAX_RULES, MAX_VALUE, MAX_BYTES = 200, 300, 1 << 18

WORDS = {
    "careful": ("Careful", "She asks before every command that does more than look, every file of yours she changes, and everything she does on your screen. "
                           "Looking things up needs no yes, and neither does what she keeps in her own folder: notes, reminders and files you ask her for."),
    "moderate": ("Moderate", "In the terminal she works by herself in the project folder: the sandbox holds her there. She also opens programs and pages by "
                             "herself. She asks before the rest: commands outside the sandbox, installing things, deleting whole folders, work in other folders, "
                             "typing and clicking, coding jobs, other programs' tools."),
    "free": ("Free", "She acts as you would, without asking. Only what can't be undone still waits for you: wiping disks, deleting system folders or your home, "
                     "shutting down, taking the network down, and keys and secrets. Editing her own code asks once; after you approve the first edit in Free, "
                     "she continues without asking, while deleting files and internet actions still wait."),
}
YOURS = ("How free she is, is your decision, and what she does with it is your responsibility. A model can misunderstand you, make mistakes, or be tricked by "
         "a page it reads.")
ALWAYS = ("In every one: changes to your calendar wait for you, and so does a command that could send something out after she read your files. On the phone, by voice "
          "and in the Brain tab sudo is refused. Auto mode in the terminal, which only you can start, works without asking until you leave it.")
LIST = ("Allow: she doesn't ask. Ask: she always asks. Block: she doesn't do it. The strictest one counts. Her own tools keep to this, and her sandbox hides a "
        "blocked folder. A command outside the sandbox is only checked by its text.")

# What she can do, in words a person would use, and the tools behind each: the brain's and the terminal's. test_freedom.py checks that they exist.
ABILITIES: dict[str, tuple[str, frozenset[str]]] = {
    "commands": ("Run commands", frozenset({"run_command", "run_shell", "run_python", "run_file", "shell_start", "shell_write", "look_at_terminal", "module_run", "execute"})),
    "files": ("Change files", frozenset({"edit_file", "write_file", "apply_patch", "notebook_edit", "delete_file", "move_file", "save_file"})),
    "programs": ("Open programs, pages and windows", frozenset({"open_app", "open_url", "focus_window", "close_window", "switch_workspace"})),
    "typing": ("Type, click and press keys", frozenset({"type_text", "press_keys", "click", "move_cursor"})),
    "screen": ("See your screen and windows", frozenset({"screenshot", "list_windows", "list_workspaces"})),
    "clipboard": ("Use the clipboard", frozenset({"clipboard_get", "clipboard_set"})),
    "web": ("Search the web and read pages", frozenset({"web_search", "web_fetch", "fetch_url", "show_image"})),
    "jobs": ("Start coding jobs", frozenset({"start_job", "start_new_project"})),
    "calendar": ("Use your calendar and notes in the Planner", frozenset({"planner_agenda", "planner_notes", "planner_add", "planner_change", "planner_delete"})),
    "servers": ("Use other programs' tools (MCP)", frozenset({"mcp_call", "mcp_list_tools", "mcp_list_resources", "mcp_read_resource"})),
}
COMMANDS = ABILITIES["commands"][1]
# What needs no yes in the moderate preset, although it does something on the screen. close_window can lose unsaved work, so it isn't here; open_app only
# with the bare name of a program (plain_app).
EVERYDAY = frozenset({"open_app", "open_url", "focus_window", "switch_workspace", "list_windows", "list_workspaces", "screenshot", "clipboard_get", "clipboard_set"})

HOME = Path.home()
HOMES = tuple(dict.fromkeys((HOME, Path(pwd.getpwuid(os.getuid()).pw_dir))))      # her replies to messages run with a throwaway HOME
REPO = Path(__file__).resolve().parent.parent
_shared: dict = {}


def _rule(name: str):
    if name not in _shared:
        spec = importlib.util.spec_from_file_location(f"freedom_{name}", Path(__file__).with_name(f"{name}.py"))
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _shared[name] = module
    return _shared[name]


class Rule(NamedTuple):
    id: str
    do: str
    kind: str
    value: str

    def words(self) -> str:
        what = {"command": f"the command '{self.value}'", "folder": f"the folder {self.value}", "site": f"the site {self.value}"}.get(self.kind) \
            or f"'{ABILITIES[self.value][0]}'"
        return f"{self.do} {what}"


class State:
    def __init__(self, preset: str = "", rules: list[Rule] | None = None, problem: str = "") -> None:
        self.preset = preset                                  # "" while the older settings count
        self.rules = rules or []
        self.problem = problem


# ---------- the file ----------

def path() -> Path:
    if given := os.environ.get("CERYS_FREEDOM_FILE"):
        return Path(given).expanduser()
    desk = os.environ.get("CERYS_DESK_CONFIG_DIR")
    return Path(os.environ.get("CERYS_CONFIG_DIR") or (Path(desk).expanduser().parent if desk else HOME / ".config" / "cerys")).expanduser() / "freedom.json"


def _broken(why: str) -> State:
    return State("careful", [], f"{path()} {why}, so she is careful until that is put right")


def _read() -> State:
    p = path()
    try:
        st = p.lstat()
    except FileNotFoundError:
        return State()
    except OSError as e:
        return _broken(f"can't be read ({type(e).__name__})")
    if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o022 or st.st_size > MAX_BYTES:
        return _broken("isn't a file that only you can change")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        preset, raw = data.get("preset") or "", data.get("rules") or []
        if not isinstance(raw, list) or preset and preset not in PRESETS:
            raise ValueError
    except (OSError, ValueError, AttributeError, TypeError):
        return _broken("can't be understood")
    rules, odd = [], 0
    for row in raw[:MAX_RULES]:
        try:
            rules.append(Rule(str(row["id"]), row["do"], row["kind"], tidy(row["kind"], row["value"], row["do"], stored=True)))
            if row["do"] not in DOES:
                raise ValueError
        except (KeyError, TypeError, ValueError):
            odd += 1
    if odd or len(raw) > MAX_RULES:                           # a limit somebody wrote and that can't be read: not as if it weren't there
        return State("careful", [r for r in rules if r.do in DOES], f"{odd or 'some'} of the rows in {p} can't be understood, so she is careful until that is put right")
    return State(preset, rules)


_cache: dict = {"sig": None, "state": State()}


def load() -> State:
    """What the file says now; read again only when it changed."""
    p = path()
    try:
        st = p.lstat()
        sig = (str(p), st.st_mtime_ns, st.st_ctime_ns, st.st_size, st.st_ino)
    except OSError:
        sig = (str(p),)
    if _cache["sig"] != sig:
        _cache.update(sig=sig, state=_read())
    return _cache["state"]


def problem() -> str:
    return load().problem


def preset(older: str) -> str:
    """The preset that counts. `older`: what the settings from before say ("trust", "ask" or a preset)."""
    older = str(older or "").strip().lower()
    older = OLDER.get(older, older)
    return load().preset or (older if older in PRESETS else "careful")


# ---------- what a row may hold ----------

_SITE = re.compile(r"(?:[a-z0-9_](?:[a-z0-9_-]*[a-z0-9_])?\.)+[a-z0-9][a-z0-9-]*[a-z0-9]")


def tidy(kind: str, value: str, do: str = "block", stored: bool = False) -> str:
    """The value as it is kept; ValueError says in plain words what is wrong with it."""
    if kind not in KINDS or not isinstance(value, str):
        raise ValueError("a row is about a command, a folder, a website or something she can do")
    value = value.strip()
    if not value or len(value) > MAX_VALUE or any(ord(c) < 32 for c in value):
        raise ValueError("write what it is about, in one line")
    if kind == "ability":
        if value not in ABILITIES:
            raise ValueError("one of: " + ", ".join(ABILITIES))
        return value
    if kind == "command":
        try:
            words = shlex.split(value)
        except ValueError:
            raise ValueError("a quote isn't closed") from None
        if not words or re.search(r"[;&|<>`$\n(){}]", value):
            raise ValueError("write the beginning of one command, like: git push")
        return shlex.join(words)
    if kind == "site":
        host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", value.lower()).split("/")[0].split("@")[-1].split(":")[0].strip(".").removeprefix("*.").removeprefix("www.")
        with contextlib.suppress(UnicodeError):
            host = host.encode("idna").decode("ascii")
        if not _SITE.fullmatch(host):
            raise ValueError("write a website like example.com")
        return host
    folder = Path(os.path.normpath(os.path.expanduser(value)))
    if not folder.is_absolute():
        raise ValueError("write the whole path, like ~/Documents/Taxes")
    if folder == HOME or folder in HOME.parents:
        raise ValueError("that is everything you have; name a folder in it" if do != "allow" else "she can't be given everything at once; name a folder")
    if do == "allow" and not stored and (why := _closed(folder)):
        raise ValueError(why)
    try:
        return "~/" + folder.relative_to(HOME).as_posix()
    except ValueError:
        return str(folder)


def _closed(folder: Path) -> str:
    """Why this folder can't be allowed: keys, her own settings and code stay what they are."""
    box, real = _rule("sandbox"), Path(os.path.realpath(folder))
    keys = [HOME / k for k in box.KEY_FOLDERS] + box._lists()[1]
    if any(_inside(p, k) or _inside(k, p) for p in (folder, real) for k in keys):
        return "keys and secrets are kept in there, and those always stay closed"
    if any(_inside(p, k) or _inside(k, p) for p in (folder, real) for k in (REPO, path().parent, HOME / ".config" / "cerys", HOME / ".local" / "share" / "cerys")):
        return "her own code, settings and memory are in there; /selfedit is the way for her code"
    return ""


def _inside(p: Path, folder: Path) -> bool:
    return p == folder or folder in p.parents


# ---------- changing ----------

@contextlib.contextmanager
def _changing():
    p = path()
    p.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = os.open(p.parent / ".freedom.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = _read()
        if state.problem:
            raise ValueError(f"{state.problem}. Look at the file first, so that nothing in it is lost")
        yield state
        text = json.dumps({"preset": state.preset, "rules": [r._asdict() for r in state.rules]}, indent=1, ensure_ascii=False) + "\n"
        tmp = p.with_name(p.name + ".tmp")
        with contextlib.suppress(FileNotFoundError):
            tmp.unlink()
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, p)
    finally:
        os.close(lock)


def choose(name: str) -> None:
    if name not in PRESETS:
        raise ValueError("one of: " + ", ".join(PRESETS))
    with _changing() as state:
        state.preset = name


def add(do: str, kind: str, value: str) -> Rule:
    if do not in DOES:
        raise ValueError("one of: " + ", ".join(DOES))
    value = tidy(kind, value, do)
    with _changing() as state:
        same = [r for r in state.rules if (r.kind, r.value) == (kind, value)]
        if any(r.do == do for r in same):
            raise ValueError("that is on the list already")
        state.rules = [r for r in state.rules if r not in same]      # one row for one thing: the new one counts
        if len(state.rules) >= MAX_RULES:
            raise ValueError(f"{MAX_RULES} rows are the most")
        rule = Rule(secrets.token_hex(3), do, kind, value)
        state.rules.append(rule)
    return rule


def remove(ident: str) -> Rule:
    with _changing() as state:
        gone = next((r for r in state.rules if r.id == ident), None)
        if gone is None:
            raise ValueError("there is no such row any more")
        state.rules.remove(gone)
    return gone


def freer(before: str, after: str) -> bool:
    return PRESETS.index(after) > PRESETS.index(before)


def loosens(do: str, kind: str, value: str) -> bool:
    """Does this row take a limit away? Then it needs a yes first."""
    with contextlib.suppress(ValueError):
        value = tidy(kind, value, do, stored=True)
    was = next((r.do for r in load().rules if (r.kind, r.value) == (kind, value)), "")
    return do == "allow" or was == "block" and do == "ask"


# ---------- what the list says ----------

_ORDER = {"block": 3, "ask": 2, "allow": 1}
_SHELL = set("|;&<>$`(){}!#\\\n*?[")
_PATHS = ("path", "destination", "paths", "cwd", "target", "worktree", "file")
_SITES = ("url", "app", "target")
_TEXTS = ("command", "code", "input", "args", "app")


def _loose(value: str) -> re.Pattern:
    """This command anywhere in a line, also by its whole path and with options between the words: /usr/bin/git -C x push."""
    first, *rest = shlex.split(value)
    between = r"(?:\s+-\S+(?:\s+[^-\s]\S*)?)*?\s+"
    return re.compile(r"(?<![\w.-])" + re.escape(first) + "".join(between + re.escape(w) for w in rest) + r"(?![\w-])")


def _hits_command(value: str, text: str) -> bool:
    rx = _loose(value)
    lines = [text, re.sub(r"[\\'\"]", "", text)]
    lines += [" ".join(p) for p in _rule("outside_rule").parts(text) or []]
    return any(rx.search(line) for line in lines)


def _is_command(value: str, text: str) -> bool:
    """Is this line exactly one plain command that begins so? Anything more, and an allow doesn't count."""
    if set(text) & _SHELL:
        return False
    try:
        words, want = shlex.split(text), shlex.split(value)
    except ValueError:
        return False
    return words[:len(want)] == want


def _place(text: str, cwd: Path) -> list[Path]:
    p = Path(os.path.expanduser(text))
    p = Path(os.path.normpath(p if p.is_absolute() else cwd / p))
    return [p, Path(os.path.realpath(p))]


def _folder(value: str) -> list[Path]:
    """A folder on the list, as it is written and as it is on the disk."""
    return [q for home in HOMES for q in _place(str(home / value[2:]) if value.startswith("~/") else value, home)]


def _named(text: str, cwd: Path) -> list[Path]:
    """The places a command names."""
    words = [w for part in _rule("outside_rule").parts(text) or [text.split()] for w in part]
    words += [w.partition("=")[2] for w in words if "=" in w] + re.findall(r"(?:~|\$HOME|/)[^\s'\"`;|&)]*", text)
    return [q for w in words if w and not w.startswith("-") for q in _place(w.replace("$HOME", str(HOME)).replace("${HOME}", str(HOME)), cwd)]


def _hits_site(value: str, text: str) -> bool:
    return re.search(rf"(?<![\w-])(?:[\w-]+\.)*{re.escape(value)}(?![\w-]|\.\w)", text, re.I) is not None


def _fits(rule: Rule, tool: str, args: dict, cwd: Path) -> bool:
    if rule.kind == "ability":
        return tool in ABILITIES[rule.value][1] or rule.value == "servers" and tool.startswith("mcp__")
    runs = tool in COMMANDS or tool == "open_app"
    texts = [str(args[k]) for k in _TEXTS if args.get(k)] if runs else []
    if rule.kind == "command":
        return any((_is_command if rule.do == "allow" else _hits_command)(rule.value, t) for t in texts)
    if rule.kind == "site":
        given = [str(args[k]) for k in _SITES if args.get(k)] if not runs or tool == "open_app" else texts
        return not (rule.do == "allow" and runs and tool != "open_app") and any(_hits_site(rule.value, t) for t in given)
    if rule.do == "allow":                                    # an allowed folder is one she works in: the terminal adds it to the project (folders())
        return False
    folder = _folder(rule.value)
    names = [v for k in _PATHS if (raw := args.get(k)) for v in (raw if isinstance(raw, (list, tuple)) else [raw])]
    places = [q for n in names if isinstance(n, str) and n for q in _place(n, cwd)] + [q for t in texts for q in _named(t, cwd)] + ([cwd] if runs else [])
    return any(_inside(p, f) for p in places for f in folder)


def says(tool: str, args: dict | None = None, cwd: str | Path = "") -> Rule | None:
    """The row that decides about this call, the strictest one, or None. With an empty list nothing is looked at."""
    rules = load().rules
    if not rules:
        return None
    args = args or {}
    here = Path(os.path.expanduser(str(args.get("cwd") or cwd or HOME)))
    hits = [r for r in rules if _fits(r, tool, args, here if here.is_absolute() else Path(cwd or HOME) / here)]
    return max(hits, key=lambda r: _ORDER[r.do], default=None)


def blocks_folder(p: Path) -> Rule | None:
    for rule in load().rules:
        if rule.kind == "folder" and rule.do == "block" and any(_inside(q, f) for q in {p, Path(os.path.realpath(p))} for f in _folder(rule.value)):
            return rule
    return None


def blocks_site(host: str) -> Rule | None:
    host = (host or "").lower().strip(".")
    return next((r for r in load().rules if r.kind == "site" and r.do == "block" and (host == r.value or host.endswith("." + r.value))), None)


def folders(do: str) -> list[Path]:
    """The folders on the list, as they are on the disk."""
    return list(dict.fromkeys(p for r in load().rules if r.kind == "folder" and r.do == do for p in _folder(r.value)[1::2]))


def refused(rule: Rule) -> str:
    """What she is told."""
    return f"The user's own list says: {rule.words()}. Don't look for another way to the same thing. Tell them that their list stops it (Settings > How free she is)."


def guards_itself(text: str) -> bool:
    """Does this command name the file with the list or the preset, while it holds a limit? Else she could take the limit away herself."""
    state = load()
    return (state.preset not in ("", "free") or any(r.do != "allow" for r in state.rules) or bool(state.problem)) and path().name in text


def plain_app(target: str, is_url, aliases, entry_for, squash) -> bool:
    """Is this only the name of an installed program, or a page? `open_app` also takes a whole command line, and that is a command."""
    target = (target or "").strip()
    if is_url(target) or squash(target) in aliases:
        return True
    try:
        words = shlex.split(target)
    except ValueError:
        return False
    entry = entry_for(target) if words and "/" not in target and not any(w.startswith("-") for w in words) else None
    return entry is not None and (len(words) == 1 and os.path.basename(entry["exec"][0]) == words[0] or squash(entry["name"]) == squash(target))


# ---------- for the pages ----------

def view(now: str) -> dict:
    """What Settings shows, in the app and on the phone. `now`: the preset that counts."""
    state = load()
    return {"preset": now, "presets": [{"id": p, "name": WORDS[p][0], "text": WORDS[p][1]} for p in PRESETS], "yours": YOURS, "always": ALWAYS, "about_list": LIST,
            "rules": [{**r._asdict(), "text": ABILITIES[r.value][0] if r.kind == "ability" else r.value} for r in state.rules],
            "abilities": [{"id": k, "name": v[0]} for k, v in ABILITIES.items()], "problem": state.problem}
