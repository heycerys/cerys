"""Auto mode: what runs without a question, and what doesn't. safety.py asks this only in auto mode and only when they are there; the other modes, the phone and headless jobs keep their rules.

- Getting something from the web never asks. Sending something out does, after she read private things: an upload, ssh, a push they didn't ask for. One yes
  covers the same program to the same place until they leave. After she read something personal (Planner, clipboard, screen, their documents, what they attached)
  the strict rule of the other modes holds for that answer (../scripts/send_rule.py): then an address could carry it out too.
- A new folder she makes in their home is her project: she may write in it. An existing folder is hers to work in when they named it, else after one yes.
- Only looking (ps, docker ps, systemctl status) and opening a page run outside the sandbox without a question. The whole line has to be that.
- "outside=true" for something that needs nothing from outside, as far as the text shows, is tried inside first. The same command again asks.
- Sharing a port over Tailscale asks once for that port, until they leave.
- What a command deletes is copied first (checkpoints.py, /undo). What can't be copied and was there before asks.

Like every check on command text it reads what is written; a script that deletes or sends inside isn't seen. The sandbox stands behind it: a command can
only write in those folders. Standard library only.
"""
from __future__ import annotations

import glob
import os
import re
from pathlib import Path

HOME = Path.home()
PERSONAL_TOOLS = {"clipboard_get", "screenshot", "planner_agenda", "planner_notes"}
PERSONAL = ("Documents", "Downloads", "Pictures", "Videos", "Mail", "Notes", "notes", "Obsidian", "Nextcloud", "Dropbox", "Sync", ".local", ".config")
SHELVES = {"Desktop", "Documents", "Downloads", "Pictures", "Videos", "Music", "Projects", "projects", "Code", "code", "src", "dev", "repos", "git", "work", "Work"}    # they hold projects, they aren't one
MADE_AGAIN = {"node_modules", "dist", "build", "out", "target", ".next", ".nuxt", ".svelte-kit", ".turbo", ".parcel-cache", ".cache", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
              ".venv", "venv", "coverage", "htmlcov", ".tox", ".gradle"}
MAX_FILES, MAX_BYTES, MAX_ONE = 200, 10_000_000, 5 * 1024 * 1024               # what is copied before one deletion
LONG = 300                                                                    # an address with more than this in it carries something
_ODD = re.compile(r"[$`*?\[\]{}~\\'\"<>|&;\s]")
_CURL_SENDS = re.compile(r"""(?:^|\s)(?:-[a-zA-Z]*[dFTK]|--(?:data|form|upload-file|json|config|post|body|method|url-query)[\w-]*|(?:-[a-zA-Z]*X|--request)[\s=]*["']?(?!GET\b|HEAD\b)\w+)""")
_CODE_SENDS = re.compile(r"\.post\s*\(|\b(?:requests|httpx|session|sess|client|http|axios|api|s|c)\.(?:put|patch|delete)\s*\(|\.(?:sendall|sendmail|sendto|storbinary|storlines|send_message)\s*\(|"
                         r"[(,]\s*(?:data|files|content|json)\s*=(?!=)|\b(?:Request|urlopen)\(\s*[^,()]+,\s*(?!\w+\s*=)[^)\s]|"
                         r"\bmethod\s*[=:]\s*['\"](?:POST|PUT|PATCH|DELETE)|\b(?:smtplib|ftplib|paramiko|telnetlib|websockets?|pycurl)\b|\bcreate_connection\(\s*\((?!\s*['\"](?:127\.|localhost))|"
                         r"\.connect(?:_ex)?\(\s*\((?!\s*['\"](?:127\.|localhost))|\bopen_connection\(|\bWebSocket\b|\bTCPSocket\b|\bfsockopen\b|\brequest\(\s*['\"](?:POST|PUT|PATCH|DELETE)", re.I)
_CODE_WRITES = re.compile(r"mkdir|makedirs|write|copy|save|extract|['\"][wax]b?\+?['\"]|dump")
_GETS = {"curl", "wget"}
_GH_READS = {"list", "view", "status", "checks", "diff"}


# -- sending -----------------------------------------------------------------------------------------
def uploads(text: str, rule) -> str:
    """What in this command or code can carry something out, as written; empty when it only gets things. rule: scripts/send_rule.py."""
    if not rule.USES.search(text) and not rule._INLINE.search(text):
        return ""
    code = _CODE_SENDS.search(text)
    for part in rule._PARTS.split(text):
        used = rule._used(part)
        if used in _GETS:
            if _CURL_SENDS.search(part[part.find(used) + len(used):]) or _filled(part[part.find(used):], text):
                return used
        elif m := rule._GH.search(part):
            if len(words := part[m.start():].split()) < 3 or words[2] not in _GH_READS:
                return used
        elif used and not re.match(r"(?:import|from)\s|(?:requests|httpx|urllib\.request|socket)\.|asyncio", used):
            return used
    return " ".join(code.group(0).split()) if code else ""


def only_here(text: str, rule) -> bool:
    """All the addresses in it are programs on this computer (her own site, while she builds it)."""
    urls = rule._URL.findall(text)
    return bool(urls) and all(map(rule.local, urls))


def _filled(part: str, text: str) -> bool:
    """Does something that a command read go into this download: $(...) in it, or a variable that got its value that way? Not one that is the whole address
    (a list of addresses), nor where it is saved."""
    part, text = (re.sub(r"\$\(\s*hostname\s+-[iI]\s*\)", "127.0.0.1", t) for t in (part, text))         # this computer's own address
    part = re.sub(r"""(?:^|\s)(?:-o|-O|--output|--output-document|-w|--write-out)[\s=]*(?:"[^"]*"|'[^']*'|\S+)""", " ", part)
    if re.search(r"\$\(|`|<\(", part) or "{}" in part and re.search(r"\bxargs\b", text):
        return True
    for m in re.finditer(r"\$\{?(\w+)", re.sub(r"""(?<=\s)["']?\$\{?\w+\}?["']?(?=\s|$)""", " ", part + " ") if "://" not in part else re.sub(r"'[^']*'", " ", part)):
        name = m[1]
        if re.search(rf"\b{name}=\S*[\"']?[^;&|\n]*(?:\$\(|`)|\bread\b[^;|&\n]*\b{name}\b|\bfor\s+{name}\s+in\b[^;\n]*(?:\$\(|`)", text):
            return True
    return False


def carries(text: str, rule, said: str, known) -> str:
    """An address with a lot of text in it, that they didn't give and no web result had."""
    for url in rule._URL.findall(text):
        host = re.sub(r"^\w+://", "", url).split("/", 1)[0]
        if (len(url) > LONG or len(host) > 80) and not rule.given(url, said, known):
            return url[:120] + "…"
    return ""


def places(text: str, rule) -> frozenset:
    """Where it goes, for "one yes covers it": the hosts that can be read, or nothing."""
    hosts = {re.sub(r"^\w+://(?:[^/@\s]*@)?", "", u).split("/", 1)[0].lower() for u in rule._URL.findall(text)}
    return frozenset() if not hosts or any(_ODD.search(h) for h in hosts) else frozenset(hosts)


def personal(tool: str, text: str, paths: list[Path], cwd: Path, roots: list[Path], attached: list[Path]) -> bool:
    """Does this read something that is about them, not the work at hand?"""
    def their(p: Path) -> bool:
        if any(p == a or a in p.parents for a in attached):
            return True
        if any(r != HOME and r not in HOME.parents and (p == r or r in p.parents) for r in roots):
            return False
        return any(p == HOME / n or HOME / n in p.parents for n in PERSONAL)
    if tool in PERSONAL_TOOLS or any(their(p) for p in paths):
        return True
    if tool == "grep_files" and any(p == HOME or p in HOME.parents for p in paths):
        return True
    if not text:
        return False
    names = "|".join(map(re.escape, PERSONAL))
    for m in re.finditer(rf"(?:(?:~|\$HOME|\$\{{HOME\}}|{re.escape(str(HOME))})/|(?<![\w./~-]))((?:{names})(?:/[^\s'\";|&)]*)?)(?![\w-])", text):
        if (m[0] != m[1] or cwd == HOME and "/" in m[1]) and their(Path(os.path.normpath(HOME / m[1]))):
            return True
    return False


# -- where she may work --------------------------------------------------------------------------------
def runs_from(folder: Path) -> bool:
    """Their shell looks for programs in here."""
    return any(folder == Path(p) or folder in Path(p).parents for p in os.environ.get("PATH", "").split(os.pathsep) if p) or folder in (HOME / "bin", HOME / "go", HOME / "Android")


def _plain_name(name: str) -> bool:
    return bool(name) and not name.startswith(".") and not _ODD.search(name)


def new_folder(place: Path) -> Path | None:
    """The first folder on the way to `place` that isn't there yet, in their home, nothing hidden and no links on the way."""
    if HOME not in place.parents:
        return None
    here = HOME
    for name in place.relative_to(HOME).parts:
        if not _plain_name(name):
            return None
        here = here / name
        if here.is_symlink():
            return None
        if not here.exists():
            return here
        if not here.is_dir():
            return None
    return None


def work_folder(place: Path) -> Path | None:
    """The project an existing place belongs to: its repository, or the folder in their home (or on a shelf like Desktop) that it is in."""
    if HOME not in place.parents:
        return None
    parts = place.relative_to(HOME).parts
    if any(p.startswith(".") for p in parts[:1]):
        return None
    top = HOME
    for name in parts:
        top = top / name
        if top.is_symlink() or not top.is_dir():
            return None
        if name not in SHELVES:
            return next((p for p in (place, *place.parents) if top in p.parents and (p / ".git").exists() and not (top / ".git").exists()), top)
    return None


def _walk(command: str, cwd: Path, rule):
    """(words, the folder it runs in) for every command of the line. rule: scripts/outside_rule.py."""
    here = cwd
    for words in rule.parts(command) or []:
        yield words, here
        if words[0] == "cd" and len(words) > 1 and (to := rule._place(words[1], here)):
            here = to


def new_places(command: str, cwd: Path, rule) -> list[Path]:
    """The folders this command would make or fill, as far as the text shows."""
    out = []
    for words, here in _walk(command, cwd, rule):
        _, words = rule._program(words)
        if not words:
            continue
        things, name = rule._plain(words), words[0]
        if name == "mkdir":
            out += [p for t in things if (p := rule._place(t, here))]
        elif name == "git" and things[:1] == ["clone"] and len(things) > 1:
            to = things[2] if len(things) > 2 else re.sub(r"\.git$", "", things[1].rstrip("/").rsplit("/", 1)[-1])
            out += [p] if (p := rule._place(to, here)) else []
        elif name == "git" and things[:1] == ["init"] and len(things) > 1:
            out += [p] if (p := rule._place(things[1], here)) else []
        elif name in ("npm", "pnpm", "yarn", "bun") and things[:1] in (["create"], ["init"]) and len(things) > 2 or name in ("npx", "bunx", "pnpx") and things and things[0].startswith("create-") and len(things) > 1:
            out += [p] if (p := rule._place(things[2 if name not in ("npx", "bunx", "pnpx") else 1], here)) else []
        elif name in ("cp", "rsync", "unzip", "tar"):
            out += [p for _, p in rule._written(words, here) if not p.suffix]
    return out


def code_places(code: str, home: str) -> list[Path]:
    """The same for a few lines of Python that write: the places in their home that are written out in it."""
    if not _CODE_WRITES.search(code):
        return []
    found = re.findall(rf"""['"](?:~|{re.escape(home)})/([^'"\n]+)['"]""", code) + re.findall(r"""Path\.home\(\)\s*/\s*f?['"]([^'"\n]+)['"]""", code)
    places = [Path(os.path.normpath(HOME / t.split("{", 1)[0].rstrip("/"))) for t in found if t.split("{", 1)[0].strip("/")]
    return [p.parent if p.suffix else p for p in places]


def outside_places(command: str, cwd: Path, rule, may_write, told: bool) -> list[Path] | None:
    """The places outside her folders that this command writes to, when that is all it needs. None: it needs something else as well.
    told: she says that it didn't work inside; then the folder it runs in counts."""
    out, last = [], cwd
    for words, here in _walk(command, cwd, rule):
        why = rule._need(words, here, may_write)
        if why and not why.startswith("it writes outside"):
            return None
        _, plain = rule._program(words)
        far = [p for _, p in rule._written(plain, here) if not may_write(p)] if why else []
        if plain and plain[0] in rule._DELETES | {"mv"} and any(work_folder(p) in (p, None) for p in far):
            return None                                                        # the folder itself goes away: that is no "work in it"
        out += far
        last = here if words[0] != "cd" else (rule._place(words[1], here) if len(words) > 1 else None) or here
    if told and not out and not may_write(last):
        out.append(last)
    return out


def named(folder: Path, messages: list[str], rule) -> bool:
    """They named this folder themselves, as somewhere to work: a path, or a folder of their home by its name. Not "don't touch ~/x"."""
    short = re.escape(str(folder).replace(str(HOME), "~", 1))
    ways = [rf"(?<![\w./~-]){short}(?![\w-])"] + ([rf"(?<![\w./~-]){re.escape(folder.name)}(?![\w.-])"] if folder.parent == HOME and len(folder.name) > 3 else [])
    hits = [(m, text) for text in (t.replace(str(HOME), "~") for t in messages) for w in ways for m in re.finditer(w, text, re.I)]
    return bool(hits) and not any(rule._NOT.search(text[:m.start()]) or rule._WONDERS.search(text[:m.start()]) for m, text in hits)


# -- only looking ----------------------------------------------------------------------------------------
def _looks(words: list[str], here: Path, rule, box) -> bool:
    words = rule._without_silence(words)
    if not words or "/" in words[0] or "=" in words[0] or any(w and set(w) <= set("<>&") for w in words):
        return False
    name, verb, things = words[0], rule._verb(words), rule._plain(words)
    rest = things[1:]
    if name in ("ps", "pgrep", "pidof", "pstree", "lsof", "netstat", "uptime", "free", "nproc", "id", "whoami", "pwd", "true", "echo", "printf", "sleep", "cd"):
        return True
    if name in ("which", "type", "whereis", "uname") or name == "command" and words[1:2] in (["-v"], ["-V"]):
        return True
    if name == "hostname":
        return all(re.fullmatch(r"-[iIsfd]", w) for w in words[1:])              # with a name it sets one
    if name == "ls":                                                             # names only, and not of what is hidden in their home
        return not any("{" in w or re.match(r"-\w*R|--rec", w) for w in words) and all(
            (p := rule._place(t, here)) is not None and (HOME not in p.parents or box.may_write(p) or not any(n.startswith(".") for n in p.relative_to(HOME).parts)) for t in things or ["."])
    if name == "curl":                                                           # a page on this computer, which it could read inside as well
        line = " ".join("''" if w == "" else w.replace(" ", "_") for w in words[1:])
        return re.fullmatch(r"(?:(?:-[sSfIi]+|-m \d+|--max-time \d+|-o /dev/null|-w (?!@)(?:[^\s%]|%\{\w+\})+|https?://(?:127\.0\.0\.1|localhost)(?::\d+)?(?:/[^\s]*)?)(?: |$))+", line) is not None
    if name == "tailscale":
        return words[1:2] == [verb] and (verb in rule._READS["tailscale"] or verb in ("serve", "funnel") and (rest == ["status"] or "--help" in words)) and all(
            re.fullmatch(r"--(?:json|self|active|help|peers(?:=\w+)?)|-[146]", w) for w in words[1:] if w.startswith("-"))
    if name == "date":
        return all(w[0] == "+" for w in words[1:])                               # date -f prints a file
    if name == "ss":
        return all(re.fullmatch(r"-[tulnpaemios46xH]+", w) for w in words[1:])
    if name == "nvidia-smi":
        return all(re.fullmatch(r"-L|-q|--list-gpus|--query.*|--format=.*", w) for w in words[1:])
    if name == "systemctl":
        return verb in rule._READS["systemctl"] and rule._only(words, "systemctl")
    if name in ("docker", "podman"):
        sub = rest[0] if verb == "compose" and rest else verb
        return sub in rule._READS["docker"] - {"inspect"} and words[1] == verb and (verb != "compose" or words[2:3] == [sub]) and rule._only(words, "docker")
    if name == "gh":
        return verb in ("pr", "issue", "run", "release", "repo", "workflow") and bool(rest) and rest[0] in _GH_READS and words[1:3] == [verb, rest[0]] and rule._only(words, "gh")
    if name == "git":
        return (verb == "fetch" or verb == "pull" and box.may_write(here)) and words[1] == verb and rule._only(words, "git pull") and rest in ([], ["origin"]) and rule._git_is_his(here, box)
    if name == "hyprctl":
        return verb in rule._DESK_READS["hyprctl"] and [w for w in words[1:] if w != "-j"] == [verb]
    if name == "notify-send":
        return True
    if name == "xdg-open" and len(things) == 1 and len(words) == 2:
        if re.match(r"https?://", things[0]):
            return True
        p = rule._place(things[0], here)
        return p is not None and p.is_file() and box.may_write(p) and p.suffix.lower() in (".html", ".htm", ".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg", ".pdf", ".txt", ".md")
    if name in ("cut", "uniq", "column"):                                        # behind a pipe: no file, neither read nor written
        return all(re.fullmatch(r"\W|[\d,-]+", t) for t in things) and not any("/" in w for w in words[1:])
    return name == "tr" or rule._helper(words)


def only_looks(command: str, cwd: Path, rule, box) -> bool:
    """Every part of this line only looks, or opens something for them. It runs outside the sandbox, so one part that isn't known is a no."""
    if rule._UNREADABLE.search(command):
        return False
    command = _ENV_GREP.sub(lambda m: "true" if _env_is_plain(m[2]) else m[0], command)
    found = list(_walk(command, cwd, rule))
    return bool(found) and all(_looks(words, here, rule, box) for words, here in found)


_ENV_GREP = re.compile(r"""(?<![\w./-])env\s*\|\s*grep(?:\s+-[iEFwn]+)*\s+(['"]?)([\w.-]{3,})\1(?=\s*(?:$|[;&|\n]))""")


def _env_is_plain(word: str) -> bool:
    """`env | grep word`: does it show no key and no token? Inside they are taken out of the environment, outside they are there."""
    from safety import Safety
    secret = Safety.shared_rule("sandbox")
    seen = [(k, v) for k, v in os.environ.items() if re.search(word, f"{k}={v}", re.I)]
    return not any(secret._SECRET_ENV.search(k) or secret._LOGIN_URL.search(v) for k, v in seen)


# -- sharing a port ----------------------------------------------------------------------------------------
def shares(command: str, cwd: Path, rule, box) -> tuple[set[tuple[str, str]], bool]:
    """({(serve or funnel, port)} that this line shares over Tailscale, does the line otherwise only look?). As administrator it isn't seen here: that always asks."""
    if rule._UNREADABLE.search(command):
        return set(), False
    out, only = set(), True
    for words, here in _walk(command, cwd, rule):
        if _looks(words, here, rule, box):
            continue
        words = rule._without_silence(words)
        if words[0] == "tailscale" and words[1:2] in (["serve"], ["funnel"]) and re.fullmatch(r"\d{2,5}", words[-1]) and not any(re.search(r"[/<>]", w) for w in words) \
                and all(w.startswith("--") or before.startswith("--") and "=" not in before for before, w in zip(words[1:], words[2:-1])):
            out.add((f"tailscale {words[1]}", words[-1]))
        else:
            only = False
    return out, only and bool(out)


# -- what goes away ----------------------------------------------------------------------------------------
def going(command: str, cwd: Path, rule, private=lambda p: False) -> tuple[list[Path], str]:
    """(the files that this command deletes, why they can't all be copied first or empty). Not temp files, nor what a build makes again."""
    files, size = [], 0
    for words, here in _walk(command, cwd, rule):
        _, words = rule._program(words)
        if not words or words[0] not in rule._DELETES:
            continue
        for token in rule._plain(words):
            place = rule._place(token, here)
            if place is None or any(t == place or t in place.parents for t in (Path("/tmp"), Path("/var/tmp"))):
                continue
            for top in map(Path, glob.glob(str(place), include_hidden=True) if re.search(r"[*?\[]", token) else [str(place)]):
                if not os.path.lexists(top):
                    continue
                if top.name in MADE_AGAIN:                                     # a build makes it again: a copy when it is small, never a question
                    some = [f for _, f in zip(range(MAX_FILES + 1), _files(top, everything=True)) if not private(f)]
                    if len(files) + len(some) <= MAX_FILES and size + (more := sum(f.stat().st_size for f in some)) <= MAX_BYTES and all(f.stat().st_size <= MAX_ONE for f in some):
                        files, size = files + some, size + more
                    continue
                if top.name == ".git" or top.is_dir() and not top.is_symlink() and (top / ".git").exists():
                    return files, f"{_short(top)} has a repository's history in it"
                for f in _files(top):
                    if private(f):
                        return files, f"{_short(f)} holds secrets, and of those no copy is kept"
                    try:
                        one = f.stat().st_size
                    except OSError:
                        continue
                    files.append(f)
                    size += one
                    if len(files) > MAX_FILES or size > MAX_BYTES or one > MAX_ONE:
                        return files, f"{_short(top)} is too big to keep a copy of"
    return files, ""


def _files(top: Path, everything: bool = False):
    if top.is_symlink():
        return
    if top.is_file():
        yield top
        return
    for folder, inner, names in os.walk(top):
        inner[:] = [n for n in inner if everything or n not in MADE_AGAIN]
        yield from (p for n in names if not (p := Path(folder, n)).is_symlink() and p.is_file())


def _short(p: Path) -> str:
    return str(p).replace(str(HOME), "~", 1)
