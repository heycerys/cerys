"""Does this command of hers need more than the sandbox gives (sandbox.py), and did they ask for just that? For both Repls (desk/safety.py).

- needs(command, ...): what in it can't work inside, in plain words. A guess from the text, so that they are asked at once and the command isn't
  started in vain. It guards nothing: what it misses is stopped by the sandbox, and she is told why.
- asked(command, words): they asked for it in their own message ("push it", "install this", "restart the service"), so it runs outside without a
  question. This one is strict, since nothing stands behind it: every part of the line has to be something they asked for or plainly harmless, and
  whatever can't be read here ($(...), a script, an unknown program) is asked about.

Only their own last message counts. Plain code, no model; standard library only.
"""
from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

HOME = Path.home()
_REDIRECT = {">", ">>", ">|", "&>", "&>>"}
_PREFIX = {"time", "nohup", "exec", "command", "builtin", "setsid", "nice", "ionice", "stdbuf", "env", "timeout", "xargs", "sudo", "doas"}
_ADMIN = {"sudo", "doas", "pkexec", "su", "run0"}
_SHELLS = {"sh", "bash", "zsh", "fish", "dash"}
_UNREADABLE = re.compile(r"\$[({\w]|`|<\(|>\(|\\\n|<<")

_SERVICES = {"systemctl", "systemd-run", "loginctl", "busctl", "hostnamectl", "timedatectl", "localectl", "machinectl"}
_CONTAINERS = {"docker", "podman", "docker-compose"}
_SYSTEM_PACKAGES = {"pacman", "yay", "paru", "apt", "apt-get", "dnf", "zypper", "flatpak", "snap", "brew"}
_DESKTOP = {"hyprctl": "windows?|workspaces?|monitors?|hyprland|screens?", "notify-send": "notif(?:y|ications?)|remind", "wl-copy": "copy|clipboard", "wl-paste": "paste|clipboard",
            "xclip": "copy|paste|clipboard", "xdg-open": "open|show", "gio": "open|show", "playerctl": "music|play|pause|song|track|spotify", "pactl": "volume|sound|audio|mute|speakers?|mic",
            "wpctl": "volume|sound|audio|mute|speakers?|mic", "pamixer": "volume|sound|audio|mute", "brightnessctl": "bright(?:er|ness)?|dim(?:mer)?", "gsettings": "settings?|theme", "dconf": "settings?|theme",
            "grim": "screenshot", "kitty": "kitty|terminal", "swaymsg": "windows?|workspaces?", "xdotool": "", "ydotool": "", "wtype": "", "wmctrl": "windows?"}
_KEYS = {"ssh", "scp", "sftp", "ssh-copy-id", "ssh-add", "gpg", "sshfs", "mosh"}
_HOSTED = {"gh": "github|gh", "glab": "gitlab|glab"}
_GPU = {"nvidia-smi", "nvtop", "nvidia-settings"}
_TIMERS = {"crontab", "at", "batch"}
_KILL = {"kill", "pkill", "killall"}
_PROCESSES = {"ps", "pgrep", "pidof", "top", "htop", "btop", "pstree", "lsof", "fuser", "netstat"}     # inside they would say "nothing is running", which is worse than an error
_WRITERS_LAST = {"cp", "ln", "install", "rsync"}                          # the last word is where it goes
_WRITERS_ALL = {"mv", "mkdir", "touch", "tee", "rm", "rmdir", "truncate", "chmod", "chown", "unlink", "shred"}
_DELETES = {"rm", "rmdir", "unlink", "shred", "truncate"}
_READS = {"systemctl": {"status", "is-active", "is-enabled", "is-failed", "show", "cat", "list-units", "list-timers", "list-unit-files"},
          "docker": {"ps", "logs", "images", "stats", "inspect", "top", "version", "info", "port"}}
_READS["podman"] = _READS["docker"]
_READS["tailscale"] = {"status", "ip", "netcheck"}
_GIT_PLAIN = {"status", "log", "diff", "show", "add", "commit", "branch", "rev-parse", "remote", "stash", "tag"}
_VALUES = {"git": {"-C", "-c", "--git-dir", "--work-tree", "--depth", "-m", "--message"}, "docker": {"-H", "--host", "--context", "-f", "--file", "-p", "--tail", "-n", "--since", "--format", "-t"},
           "systemctl": {"-M", "--machine", "-H", "--host", "-n", "--lines", "-t", "--type", "-p", "--property"}, "gh": {"-R", "--repo", "-t", "--title", "-b", "--body", "-B", "--base", "-H", "--head", "-L", "--limit", "-s", "--state", "--json", "-F"},
           "notify-send": {"-a", "-u", "-t", "-i", "-c", "-h"}, "wl-copy": {"-t", "--type"}, "kill": {"-s"}, "head": {"-n", "-c"}, "tail": {"-n", "-c"}, "tar": {"-C", "-f"}, "unzip": {"-d"}}
_VALUES["podman"] = _VALUES["docker-compose"] = _VALUES["docker"]


# -- reading a command line --------------------------------------------------------------------------
def parts(command: str) -> list[list[str]] | None:
    """The commands of a line, each as its words, redirections included (">", place). None: it can't be read."""
    out: list[list[str]] = [[]]
    try:
        lex = shlex.shlex(command, posix=True, punctuation_chars="();<>|&\n")
        lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
        for token in lex:
            if token and set(token) <= set("();|&\n"):
                out.append([])
                continue
            if token and set(token) <= set("<>&|") and out[-1] and re.fullmatch(r"\d", out[-1][-1]):
                out[-1].pop()                                             # the 2 of 2>&1
            out[-1].append(token)
    except ValueError:
        return None
    return [p for p in out if p]


def _program(words: list[str]) -> tuple[bool, list[str]]:
    """(as administrator?, the words from the program on), past `sudo`, `env A=b`, `timeout 5`."""
    admin, i = False, 0
    while i < len(words):
        word = os.path.basename(words[i])
        if re.fullmatch(r"[A-Za-z_]\w*=.*", words[i], re.S):
            i += 1
        elif word == "command" and words[i + 1:i + 2] in (["-v"], ["-V"]):
            break                                                                # it only says where a program is
        elif word in _PREFIX and i + 1 < len(words):
            admin = admin or word in ("sudo", "doas")
            i += 1
            while i < len(words) and (words[i].startswith("-") or re.fullmatch(r"[\d.]+[smhd]?|[A-Za-z_]\w*=.*", words[i], re.S)):
                i += 2 if words[i] in ("-u", "--user", "-n", "-I", "-s", "-k") and word != "env" else 1
        else:
            break
    rest = words[i:]
    return admin, [os.path.basename(rest[0]), *rest[1:]] if rest else []


def _plain(words: list[str]) -> list[str]:
    """The words after the program, without options and redirections."""
    out, skip, takes = [], False, _VALUES.get(os.path.basename(words[0]) if words else "", set())
    for w in words[1:]:
        if skip:
            skip = False
        elif w in takes or w and set(w) <= set("<>&|"):
            skip = True
        elif not w.startswith("-"):
            out.append(w)
    return out


def _verb(words: list[str]) -> str:
    rest = _plain(words)
    return rest[0].lower() if rest else ""


def _place(token: str, cwd: Path) -> Path | None:
    """The absolute place a word means, when it is written as one."""
    token = re.sub(r"^\$(?:HOME|\{HOME\})(?=/|$)", str(HOME), token)
    if not token or "://" in token or token.startswith("-") or re.match(r"^[\w.-]+@?[\w.-]*:", token):
        return None
    return Path(os.path.normpath(cwd / os.path.expanduser(token)))


def _written(words: list[str], cwd: Path) -> list[tuple[str, Path]]:
    """Places outside or inside that this command writes to, as far as the text shows: (as written, where)."""
    out = [words[i + 1] for i, w in enumerate(words[:-1]) if w in _REDIRECT]
    if words:
        rest = _plain(words)
        if words[0] in _WRITERS_LAST and rest:
            out += rest[-1:]
        elif words[0] in _WRITERS_ALL:
            out += rest[1:] if words[0] in ("chmod", "chown") else rest
        elif words[0] == "git" and "-C" in words[:-1] and _verb(words) not in ("status", "log", "diff", "show", "branch", "rev-parse", "ls-files", "remote", "grep", "blame", "describe", "cat-file", "push"):
            out.append(words[words.index("-C") + 1])
        elif words[0] in ("tar", "unzip"):
            out += [words[i + 1] for i, w in enumerate(words[:-1]) if w in ("-C", "-d", "--directory")]
    return [(t, p) for t in out if (p := _place(t, cwd)) is not None]


# -- what needs more -----------------------------------------------------------------------------------
def _remote_needs_keys(cwd: Path) -> bool:
    for top in (cwd, *cwd.parents):
        config = top / ".git" / "config"
        if config.is_file():
            try:
                return re.search(r"(?m)^\s*url\s*=\s*(?:ssh://|[\w.-]+@[\w.-]+:)", config.read_text(encoding="utf-8", errors="replace")) is not None
            except OSError:
                return False
    return False


def _need(words: list[str], cwd: Path, may_write) -> str:
    """Why this one command can't work inside, or empty."""
    admin, words = _program(words)
    if not words:
        return "it asks for administrator rights" if admin else ""
    name, verb = words[0], _verb(words)
    if any(w in ("--version", "--help") for w in words[1:]) and not admin:
        return ""
    if name in _SHELLS and "-c" in words[:-1]:
        inner = parts(words[words.index("-c") + 1])
        return next((why for p in inner or [] if (why := _need(p, cwd, may_write))), "")
    if admin or name in _ADMIN:
        return "it asks for administrator rights"
    if name in _SERVICES:
        return "it talks to systemd, which runs your services"
    if name in _CONTAINERS:
        return "it talks to Docker, and that is full control of this computer" if name != "podman" else "it starts or reads containers"
    if name in _SYSTEM_PACKAGES or name == "makepkg" and "-i" in "".join(words[1:]):
        return "it changes the programs installed on this computer" if name != "pacman" or not re.match(r"-(?:Q|Ss|Si|F)", next((w for w in words[1:] if w.startswith("-")), "")) else ""
    if name in _DESKTOP and not (name == "gio" and verb != "open"):
        return "it reaches your desktop"
    if name == "tailscale" and verb not in ("", "version"):
        return "it talks to Tailscale, your private network"
    if name in _KEYS or name in _HOSTED:
        return "it needs your keys or logins"
    if name == "rsync" and any(re.match(r"^[\w.@-]+:", w) for w in words[1:]):
        return "it needs your keys or logins"
    if name == "git":
        if verb == "push" or verb in ("pull", "fetch", "clone", "ls-remote", "submodule") and (_remote_needs_keys(cwd) if verb != "clone" else any(re.match(r"^(?:ssh://|[\w.-]+@[\w.-]+:)", w) for w in words)):
            return "it needs your keys or logins"
        if verb == "config" and "--global" in words and len(_plain(words)) > 2:
            return "it changes your settings for git"
        if verb == "config" and "--global" not in words and len(_plain(words)) > 2 or verb == "remote" and re.search(r" (?:add|set-url|remove|rename) ", " ".join(words)):
            return "it changes this repository's settings"
    if name in _GPU:
        return "it needs the graphics card"
    if name in _PROCESSES or name == "ss" and re.search(r" -\w*p", " ".join(words)):
        return "it looks at the programs that run on this computer"
    if name in _TIMERS:
        return "it changes what runs by itself on this computer"
    if name in _KILL and verb:
        return "it stops programs that aren't its own"
    if (name in ("npm", "pnpm", "yarn", "bun") and (("-g" in words or "--global" in words) and verb in ("i", "install", "add", "uninstall", "remove", "rm", "update", "link") or verb == "link")
            or name in ("pip", "pip3") and verb in ("install", "uninstall") and ("--user" in words or "--break-system-packages" in words)
            or name == "pipx" and verb in ("install", "uninstall", "upgrade", "inject") or name == "uv" and re.search(r" (?:tool|python) (?:install|uninstall|upgrade)\b", " ".join(words))
            or name in ("cargo", "go", "gem", "rustup") and verb in ("install", "uninstall", "update", "toolchain")):
        return "it installs for all of your computer, not for the project"
    if re.fullmatch(r"(?:pip3?|uv|npm|pnpm|yarn|bun) (?:cache|store|pm) (?:cache )?(?:purge|clean|prune|clear|remove|rm)|go clean|ccache", " ".join([name, *_plain(words)[:2]])) and (name not in ("go", "ccache") or re.search(r"-(?:mod|test|fuzz)?cache|-C\b|--clear", " ".join(words))):
        return "it clears your build caches, and in the sandbox she has her own"
    for written, place in _written(words, cwd):
        if not may_write(place):
            return f"it writes outside the project, to {written}"
    return ""


def needs(command: str, cwd: str | Path, may_write) -> str:
    """The first thing in this command that can't work inside the sandbox, in plain words, or empty. may_write(path): can a command write there?"""
    here = Path(cwd)
    for part in parts(command or "") or []:
        if why := _need(part, here, may_write):
            return why
        if part[0] == "cd" and len(part) > 1 and (to := _place(part[1], here)):
            here = to
    return ""


# -- did they ask for it? ----------------------------------------------------------------------------------
_NOT = re.compile(r"(?:\b(?:don'?t|dont|do not|doesn'?t|didn'?t|never|without|not|no need to|instead of|rather than|before you|before|until|unless|stop|avoid|skip|no)\b[^.,;!?\n]{0,30})$", re.I)
_WONDERS = re.compile(r"(?:\b(?:how (?:do|does|can|could|would|should|to)|what (?:happens|if|does|would)|why|should (?:i|we)|would it|is it safe|can i|do i (?:have|need) to|explain|tell me about|did you|have you|when did|was it|were they)\b[^.;!?\n]*)$", re.I)
_IT = r"\b(?:it|this|that|these|those|them|everything|all|both|what(?:ever)? (?:you|we|it|is|i)\b.*need\w*|the (?:service|services|deps|dependencies|requirements|packages?|rest|container|containers|brain|bot|server|changes|commits?|branch))\b|\b(?:dependencies|requirements|missing)\b"


def _wants(verb: str, words: str) -> bool:
    """They say this verb as something to do: not "don't push", not "how do I push"."""
    if not verb:
        return False
    for m in re.finditer(rf"(?<![\w.-])(?:{verb})(?![\w-])", words, re.I):
        before = words[:m.start()]
        if not _NOT.search(before) and not _WONDERS.search(before):
            return True
    return False


def _named(token: str, words: str) -> bool:
    """Does they say this name? "cerys" also as "cerys", and without .service."""
    bare = re.sub(r"\.(?:service|timer|socket|target)$|[@=<>~^].*$", "", token.strip("'\"").lower())
    said = words.lower()
    loose = re.sub(r"[^a-z0-9]+", r"[\\W_]*", bare).strip()
    return len(bare) > 1 and re.search(rf"(?<![\w-]){loose}(?![\w-])", said) is not None


def _object_said(tokens: list[str], words: str) -> bool:
    """All of the things it acts on were named by them, or they said "it", "the dependencies" and the like. A path or an address only when they gave it."""
    if any(("/" in t and not re.fullmatch(r"@[\w.-]+/[\w.-]+", t) or t[:1] in ".~" or ":" in t or re.search(r"\.(?:whl|zip|t?gz|zst|xz|bz2|deb|rpm)$", t)) and t not in words.split() for t in tokens):
        return False
    return all(_named(t, words) for t in tokens) if tokens and any(_named(t, words) for t in tokens) else re.search(_IT, words, re.I) is not None


def _place_said(written: str, place: Path, words: str) -> bool:
    """They named the place: as a path, or a folder of their home by its name ("my Documents folder"). Not "don't touch ~/x"."""
    said = words.replace(str(HOME), "~")
    for p in (place, place.parent):
        if p == HOME or p in HOME.parents:
            continue
        short = str(p).replace(str(HOME), "~", 1)
        hits = [m.start() for m in re.finditer(rf"(?<![\w./~-]){re.escape(short)}(?![\w-])", said)]
        if p.parent == HOME and _named(p.name.lstrip("."), words):
            hits += [m.start() for m in re.finditer(re.sub(r"[^a-z0-9]+", r"[\\W_]*", p.name.lstrip(".").lower()), said, re.I)]
        if hits:
            return not any(_NOT.search(said[:at]) for at in hits)
    return False


_INSTALL = r"install(?:ed|ing|s)?|set (?:it |this |that )?up|add(?:ing)?|get me|upgrade|update"
_REMOVE = r"uninstall|remove|delete|get rid of"
_SERVICE_VERBS = {"start": r"start|launch|run|turn (?:it |that )?on|bring (?:it )?up", "stop": r"stop|shut (?:it )?down|turn (?:it |that )?off|kill|bring (?:it )?down", "restart": r"restart|reload|bounce", "reload": r"restart|reload",
                  "try-restart": r"restart|reload", "enable": r"enable|autostart|start (?:it )?at boot|on boot", "disable": r"disable", "daemon-reload": r"restart|reload|enable|start", "reset-failed": r"restart|reset|start",
                  "down": r"stop|shut (?:it )?down|bring (?:it )?down"}
_LOOK = r"status|running|runs|active|alive|up|check|look at|logs?|working|works|list|show|which|is|are|did"
# The options that may be in a line that runs without a question. Others can name a program or a place (--receive-pack, --index-url, -c core.sshCommand=...).
_OPTIONS = {
    "git push": r"-u|--set-upstream|--tags|--follow-tags|-q|-v|--quiet|--verbose|--progress|--dry-run", "git pull": r"--rebase|--ff-only|--no-rebase|--all|--tags|--prune|-p|-q|-v", "git clone": r"--depth(?:=\d+)?|-q|-v",
    "git": r"-[aAmvqsupn\d]+|--(?:all|message|amend|no-edit|oneline|stat|short|cached|staged|verbose|quiet|porcelain|branch|graph|decorate|name-only|name-status|update|show-current|signoff)(?:=[\w ]*)?",
    "systemctl": r"--user|--now|--no-pager|-l|--full|-q|--quiet|-a|--all|--no-block|-n|--lines(?:=\d+)?|-t|--type(?:=\w+)?|--failed", "docker": r"-a|--all|-q|--quiet|-f|--follow|--tail(?:=\w+)?|-n|--since(?:=\w+)?|--no-trunc|--format(?:=.*)?|-t",
    "install": r"-g|--global|--user|-U|--upgrade|-D|--save-dev|-y|--yes|--noconfirm|--needed|-Sy{0,2}u?|-R[ns]*|--break-system-packages|--no-fund|--no-audit|--locked",
    "gh": r"-t|--title(?:=.*)?|-b|--body(?:=.*)?|-B|--base(?:=.*)?|-H|--head(?:=.*)?|-d|--draft|-f|--fill|-L|--limit(?:=\d+)?|-s|--state(?:=\w+)?|--json(?:=.*)?", "kill": r"-\w{1,7}|--signal(?:=\w+)?|-s", "files": r"-[rRapfvuinPd]+|--parents|--verbose|--recursive",
    "helper": r"-[a-zA-Z\d]+|--color=\w+",
}
_DESK_READS = {"hyprctl": {"clients", "monitors", "workspaces", "activewindow", "activeworkspace", "version", "devices", "layers", "binds"}, "gsettings": {"get", "list-keys", "list-schemas"}, "dconf": {"read", "list"},
               "pactl": {"info", "list", "set-sink-volume", "set-sink-mute", "set-source-volume", "set-source-mute", "get-sink-volume", "get-sink-mute", "get-default-sink", "set-default-sink"},
               "wpctl": {"status", "get-volume", "set-volume", "set-mute", "set-default", "inspect"}}


def _only(words: list[str], family: str) -> bool:
    takes, options = _VALUES.get(words[0], set()), [w for i, w in enumerate(words[1:]) if w.startswith("-") and w != "-" and words[i] not in _VALUES.get(words[0], set())]
    return all(re.fullmatch(_OPTIONS[family], w) for w in options) and (family != "git push" or not takes & set(options))


def _helper(words: list[str]) -> bool:
    """head, tail, wc, sort, cat, grep at the end of a pipe: they read what comes in and print. Not a file (grep -r, -f) and they write none (sort -o)."""
    bad = {"grep": "rRf", "sort": "oT"}.get(words[0], "")
    return (_only(words, "helper") and len(_plain(words)) <= (words[0] == "grep") and words[0] in ("head", "tail", "wc", "sort", "cat", "grep")
            and not any(w[:1] == "-" and w[:2] != "--" and any(c in w for c in bad) for w in words[1:]))


def _nearest_git(folder: Path) -> Path | None:
    return next((top / ".git" for top in (folder, *folder.parents) if os.path.lexists(top / ".git")), None)


def _git_is_his(here: Path, box) -> bool:
    """A repository whose settings and hooks a command can't have changed: outside the sandbox git runs the programs they name."""
    git = _nearest_git(here)
    return git is not None and (not box.may_write(git) or any(_nearest_git(Path(r)) == git for r in box.roots))


def _part_asked(words: list[str], here: Path, said: str, box) -> bool:
    """This one command: something they asked for, or harmless beside it?"""
    admin = words[0] == "sudo"
    words = words[1:] if admin else words
    if not words or "/" in words[0] or "=" in words[0] or words[0] in _PREFIX or words[0].startswith("-"):
        return False                                                         # ./git, X=1 git, env ... git: that could be anything
    name, things = words[0], _plain(words)
    verb, rest = things[0].lower() if things else "", things[1:]
    for w in words[1:]:                                                      # a file or folder that isn't the project's: only one they named
        w = w.partition("=")[2] if w.startswith("--") and "=" in w else w
        if ("/" in w or w[:1] == "~" or w == "..") and "://" not in w and not re.fullmatch(r"@?[\w.-]+/[\w.@-]+", w) and (p := _place(w, here)) is not None and not box.may_write(p) and not _place_said(w, p, said):
            return False
    if any(not box.may_write(p) and not _place_said(w, p, said) for w, p in _written(words, here)):
        return False
    if name == "git":
        folder = Path(os.path.normpath(here / os.path.expanduser(words[2]))) if words[1:2] == ["-C"] and len(words) > 3 else here
        if admin or not _git_is_his(folder, box) or (not any(folder == r or r in folder.parents for r in box.roots) and not _place_said("", folder, said)):
            return False
        words = ["git", *words[3:]] if folder != here else words
        things = _plain(words)
        verb, rest = things[0] if things else "", things[1:]
        if words[1:2] != [verb]:
            return False                                                     # git -c something ...
        if verb == "push":
            return _only(words, "git push") and _wants(r"push(?:ed|ing|es)?", said) and (not rest or rest[0] == "origin" or _named(rest[0], said) and "/" not in rest[0]) and not any(r[:1] in "+:" for r in rest)
        if verb in ("pull", "fetch"):
            return _only(words, "git pull") and _wants(r"pull|fetch|update|sync|get the latest|up to date", said) and (not rest or rest[0] == "origin")
        return verb in _GIT_PLAIN and _only(words, "git")
    if name in _SYSTEM_PACKAGES:
        if not _only(words, "install"):
            return False
        if name in ("pacman", "yay", "paru"):
            flags = "".join(w for w in words[1:] if w.startswith("-") and not w.startswith("--"))
            if "R" in flags:
                return _wants(_REMOVE, said) and bool(things) and all(_named(t, said) for t in things)
            return "S" in flags and _wants(_INSTALL, said) and _object_said(things, said)
        return (verb in ("install", "add") and _wants(_INSTALL, said) or verb in ("remove", "uninstall") and _wants(_REMOVE, said)) and _object_said(rest, said)
    if name == "systemctl":
        if not _only(words, "systemctl"):
            return False
        if verb in _READS["systemctl"]:
            return not admin and re.search(rf"\b(?:{_LOOK})\b", said, re.I) is not None and (not rest or _object_said(rest, said))
        return _wants(_SERVICE_VERBS.get(verb, "") if verb != "down" else "", said) and (verb in ("daemon-reload", "reset-failed") or bool(rest) and _object_said(rest, said))
    if admin:
        return False
    if name in ("docker", "podman"):
        compose = verb == "compose" and bool(rest)
        if words[1:2] != [verb] or not _only(words, "docker") or compose and rest and words[2:3] != rest[:1]:
            return False
        sub, on = (rest[0], rest[1:]) if compose else (verb, rest)
        about = re.search(r"\b(?:docker|podman|compose|containers?)\b", said, re.I) is not None or any(_named(t, said) for t in on)
        if sub in _READS["docker"] - {"inspect"}:
            return about
        return sub in ("start", "stop", "restart", "down") and about and _wants(_SERVICE_VERBS[sub], said) and (compose or _object_said(on, said))       # `up` and `run` take a file or a flag that can do anything
    if name in _DESKTOP:
        if name in ("kitty", "xdotool", "ydotool", "wtype", "swaymsg") or name in _DESK_READS and verb not in _DESK_READS[name]:
            return False
        if name in ("xdg-open", "gio"):
            targets = rest if name == "gio" else things
            return bool(targets) and _wants(_DESKTOP[name], said) and all(t in said.split() if "://" in t or ":" in t else (p := _place(t, here)) is not None and p.suffix.lower() != ".desktop" and os.path.exists(p) for t in targets)
        return _wants(_DESKTOP[name], said) if name not in ("hyprctl", "gsettings", "dconf") else re.search(rf"\b(?:{_DESKTOP[name]})\b", said, re.I) is not None
    if name in _GPU:
        return re.search(r"\b(?:gpu|graphics|vram|nvidia|card|cuda)\b", said, re.I) is not None and name == "nvidia-smi"
    if name in _PROCESSES or name == "ss":
        return re.search(r"\b(?:process(?:es)?|running|runs?|cpu|memory|ram|slow|ports?|up)\b", said, re.I) is not None or any(_named(t, said) for t in things)
    if name in _HOSTED:
        kinds = {"pr": r"prs?|pull requests?", "issue": r"issues?", "release": r"releases?", "repo": r"repos?|repositor(?:y|ies)", "run": r"runs?|ci|workflows?", "workflow": r"runs?|ci|workflows?"}
        deed = rest[0] if rest else ""
        if verb not in kinds or words[1:2] != [verb] or not _only(words, "gh") or not re.search(rf"\b(?:{kinds[verb]})\b", said, re.I):
            return False
        return deed in ("list", "view", "status", "checks", "diff") or deed in ("create", "close", "merge", "comment", "rerun") and _wants({"create": r"create|open|make"}.get(deed, deed), said)
    if name in _KILL:
        return _only(words, "kill") and _wants(r"kill|stop|end|quit|close|shut (?:it )?down", said) and bool(things) and all(_named(t, said) for t in things)
    if name in ("npm", "pnpm", "yarn", "bun", "pip", "pip3", "pipx", "uv", "cargo", "go", "gem", "rustup"):
        if not _only(words, "install"):
            return False
        on = rest[1:] if name == "uv" else rest
        if verb in ("uninstall", "remove", "rm"):
            return _wants(_REMOVE, said) and _object_said(on, said)
        return (verb in ("i", "install", "add", "update", "upgrade", "inject") if name != "uv" else verb in ("tool", "python") and rest[:1] == ["install"]) and _wants(_INSTALL, said) and _object_said(on, said)
    if name in ("cp", "mv", "mkdir", "touch", "rm", "rmdir"):
        if not _only(words, "files") or not things:
            return False
        if name in ("rm", "rmdir", "mv"):                                    # what goes away they have to have named themselves
            going = things[:-1] if name == "mv" else things
            return _wants(r"delete|remove|get rid of|clear|clean(?: up)?|rm|move|mv|put", said) and all((p := _place(t, here)) is not None and (_place_said_itself(p, said) or name == "mv" and box.may_write(p)) for t in going)
        return True                                                          # the places were looked at above
    if name in ("head", "tail", "wc", "sort", "cat", "grep"):                # at the end of a pipe, not reading a file
        return _helper(words)
    return name in ("cd", "echo", "printf", "true", "sleep", "pwd", "date") and "<" not in words


def _place_said_itself(place: Path, words: str) -> bool:
    short = re.escape(str(place).replace(str(HOME), "~", 1))
    return re.search(rf"(?<![\w./~-]){short}/?(?![\w/-])", words.replace(str(HOME), "~")) is not None or place.parent == HOME and _named(place.name.lstrip("."), words)


def asked(command: str, words: str, cwd: str | Path, box) -> bool:
    """They asked for this in their own message, all of it. box: sandbox.Box (roots, may_write)."""
    command, words = (command or "").strip(), words or ""
    if not command or not words:
        return False
    whole, said = " ".join(command.split()), " ".join(words.split())
    if len(whole) > 5 and " " in whole and (m := re.search(rf"(?<![\w./-]){re.escape(whole)}(?![\w/-])", said)) and not _NOT.search(said[:m.start()]) and not _WONDERS.search(said[:m.start()]):
        return True                                                          # they typed the whole command
    if _UNREADABLE.search(command.replace("$HOME/", "~/")):
        return False
    found = parts(command)
    if not found:
        return False
    here, some = Path(cwd), False
    for part in found:
        if not _part_asked(part, here, words, box):
            return False
        some = some or bool(_need(part, here, box.may_write))
        if part[0] == "cd":
            here = (_place(part[1], here) if len(part) > 1 else None) or HOME
    return some


# -- "always, in this session" -------------------------------------------------------------------------
_NEVER_ALWAYS = _ADMIN | _SHELLS | _KEYS | _KILL | _DELETES | {"mv", "dd", "find", "xargs", "chmod", "chown", "curl", "wget", "python", "python3", "node", "eval", "env", "kitty", "xdg-open", "gio", "hyprctl", "xdotool", "ydotool",
                                                               "wtype", "crontab", "at", "batch", "systemd-run", "busctl", "machinectl", "make", "npx", "uvx", "swaymsg"}


def kind(command: str) -> str:
    """What "always" would cover, or empty when each one has to be asked about: the program and its first word, never one that can do anything at all.
    Filters behind it (`| grep x`) and nothing written but to /dev/null don't count."""
    found = parts(command or "")
    if not found or _UNREADABLE.search(command):
        return ""
    kinds = set()
    for words in found:
        words = _without_silence(words)
        if words and (words[0] == "echo" and _only(words, "helper") or _helper(words)) and not any(set(w) <= set("<>&") for w in words):
            continue
        kinds.add(_kind(words))
    return kinds.pop() if len(kinds) == 1 else ""


def _without_silence(words: list[str]) -> list[str]:
    out = list(words)
    for i in range(len(out) - 2, -1, -1):
        if out[i] in (">", "&>") and out[i + 1] == "/dev/null" or out[i] == ">&" and out[i + 1] in ("1", "2"):
            del out[i:i + 2]
    return out


def _kind(part: list[str]) -> str:
    if not part or any(w and set(w) <= set("<>&") for w in part):
        return ""
    admin, words = _program(part)
    if admin or not words or words[0] != part[0] or words[0] in _NEVER_ALWAYS:
        return ""
    name, verb = words[0], _verb(words)
    if name in _READS or name == "docker-compose":
        if name in _CONTAINERS and verb == "compose":
            rest = _plain(words)[1:2]
            return f"{name} compose {rest[0]}" if rest and rest[0] in ("ps", "logs") else ""
        return f"{name} {verb}" if verb in _READS.get(name, ()) else ""
    if name in _GPU | _PROCESSES | {"ss"} or name in _DESKTOP:
        return name
    if name in _HOSTED:
        rest = _plain(words)[1:2]
        return f"{name} {verb} {rest[0]}" if rest and rest[0] in ("list", "view", "status", "checks", "diff") else ""
    return f"git {verb}" if name == "git" and verb in ("push", "pull", "fetch") else ""       # `npm run x` is whatever a command wrote into package.json
