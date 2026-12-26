"""Would this command delete the home folder, the root, or a system folder? One rule for both sides: the brain's hands (server/permissions.py)
and the Repls (desk/safety.py). Standard library only; it reads the command and runs nothing.

The owner's rule: such a command waits for a tap, also in trust mode. A folder inside the home folder ("a project subfolder") doesn't.
The older regular expressions only knew `rm -rf ~` at the very end of a command. This works out what each `rm` and `find ... -delete` is really
aimed at: quotes, ~, $HOME, ${HOME}, a variable set earlier in the command, `cd` before it, {a,b}, and `bash -c "..."`.
Like every check on command text it stops mistakes, not a program that hides what it does.
"""
from __future__ import annotations

import os
import re
import shlex
from pathlib import Path

SYSTEM = ("/etc", "/usr", "/boot", "/dev", "/sys", "/var", "/root", "/bin", "/sbin", "/lib", "/lib32", "/lib64")      # and everything in them
_WRAPPERS = {"env", "nice", "ionice", "time", "stdbuf", "exec", "command", "builtin", "nohup", "setsid", "timeout", "xargs", "busybox", "then", "do",
             "else", "elif", "if", "while", "until", "!", "{", "sudo", "doas"}
_SHELLS = {"sh", "bash", "zsh", "fish", "dash", "ksh"}
_ASSIGN = re.compile(r"^([A-Za-z_]\w*)=(.*)$", re.S)
_VAR = re.compile(r"\$(?:\{([A-Za-z_]\w*)([^}]*)\}|([A-Za-z_]\w*))")
_UNKNOWN = "\0"                       # stands for a value that can't be known from the text: never counts as the home folder
# Tests of `find` that don't narrow it down: with only these it takes everything.
_FIND_WIDE = {"-delete", "-depth", "-d", "-xdev", "-mount", "-print", "-print0", "-type", "-mindepth", "-maxdepth", "-exec", "-execdir", "-o", "-a", "-not", "!",
              "-follow", "-noleaf", "-ls"}
_PY_HOME = re.compile(r"rmtree\(\s*(?:str\(\s*)?(?:(?:pathlib\.)?Path\.home\(\)|os\.path\.expanduser\(\s*['\"]~/?['\"]\s*\)|(?:pathlib\.)?Path\(\s*['\"]~/?['\"]\s*\)\.expanduser\(\)"
                      r"|os\.environ\[\s*['\"]HOME['\"]\s*\])\s*\)?\s*[,)]")


def _words(text: str) -> list[list[str]]:
    """The simple commands of a command line, as words."""
    lex = shlex.shlex(text, posix=True, punctuation_chars="();<>|&\n")
    lex.whitespace, lex.whitespace_split, lex.commenters = " \t\r", True, ""
    try:
        tokens = list(lex)
    except ValueError:                # a quote that never closes: as well as it goes
        tokens = re.sub(r"['\"]", " ", text).replace("\n", " ; ").replace(";", " ; ").replace("&&", " ; ").split(" ")
    out, now, skip = [], [], False
    for t in tokens:
        if t and set(t) <= set("();|&\n"):
            out.append(now)
            now = []
        elif t and set(t) <= set("<>&|"):
            skip = True               # the word after a redirection is a file, not a target
        elif skip:
            skip = False
        elif t:
            now.append(t)
    return [seg for seg in [*out, now] if seg]


def _braces(word: str) -> list[str]:
    """~/{a,b} is two words."""
    m = re.search(r"(?<!\$)\{([^{}]*,[^{}]*)\}", word)
    return [w for part in m[1].split(",") for w in _braces(word[:m.start()] + part + word[m.end():])] if m else [word]


def _expand(word: str, known: dict[str, str], home: Path) -> str:
    def value(m: re.Match) -> str:
        name, more = m[1] or m[3], m[2] or ""
        if name == "HOME":
            return known.get("HOME", str(home))
        if more or known.get(name) == _UNKNOWN:
            return _UNKNOWN
        return known[name] if name in known else os.environ.get(name, "")
    word = _VAR.sub(value, word)
    if "$(" in word or "`" in word:
        return _UNKNOWN
    if word == "~" or word.startswith("~/"):
        return str(home) + word[1:]
    return str(home) + word[len(home.name) + 1:] if word == f"~{home.name}" or word.startswith(f"~{home.name}/") else word


def _is_core(target: str, cwd: Path, home: Path) -> bool:
    """Whether deleting `target` takes the home folder, something above it, or something of the system."""
    if not target or _UNKNOWN in target:
        return False
    path = target if target.startswith("/") else f"{cwd}/{target}"
    whole = False                     # the target is what is in a folder: ~/* or ~/.*
    while (last := path.rstrip("/").rsplit("/", 1)[-1]) and re.fullmatch(r"\.{0,2}[*?]+|\.\[!?\^?\.\]\*|\.\?\?\*|\[!\.\]\*", last):
        path, whole = path.rstrip("/")[:-len(last)] or "/", True
    names = {os.path.normpath(path)}
    if whole or path.endswith("/"):
        names.add(os.path.realpath(path))
    homes = {str(home), os.path.realpath(home)}
    for p in names:
        p = "/" + p.lstrip("/")
        if p == "/" or any(h == p or h.startswith(p + "/") for h in homes):
            return True
        if any(p == s or p.startswith(s + "/") for s in SYSTEM) and p != "/dev/null":
            return True
    return False


def _rm_targets(args: list[str]) -> list[str]:
    """What `rm` would delete, when it is told to go through folders or not to ask."""
    flags, targets, rest = [], [], False
    for a in args:
        if a == "--" and not rest:
            rest = True
        elif a.startswith("-") and a != "-" and not rest:
            flags.append(a)
        else:
            targets.append(a)
    forced = any(f in ("--recursive", "--force") or not f.startswith("--") and re.search("[rRf]", f) for f in flags)
    return targets if forced else []


def _find_targets(args: list[str]) -> list[str]:
    starts = []
    for a in args:
        if a.startswith("-") or a in ("(", "!"):
            break
        starts.append(a)
    tests = [a for a in args[len(starts):] if a.startswith("-") and not re.fullmatch(r"-[rRfv]+", a)]
    deletes = "-delete" in args or any(a in ("-exec", "-execdir") and os.path.basename((args[i + 1:] or [""])[0]) == "rm" for i, a in enumerate(args))
    return (starts or ["."]) if deletes and set(tests) <= _FIND_WIDE else []


def deletes_core(text: str, cwd: str | Path = "", home: Path | None = None, _depth: int = 0) -> bool:
    """True when `text` (a shell command, or Python) would delete the home folder, the root or a system folder."""
    text, home = text or "", home or Path.home()
    if _PY_HOME.search(text) or re.search(r"rmtree\(\s*['\"]" + re.escape(str(home)) + r"/?['\"]", text):
        return True
    if not re.search(r"\brm\b|\bfind\b|-c\b|\beval\b", text) or _depth > 3:
        return False
    here = Path(os.path.expanduser(str(cwd))) if cwd else home
    known: dict[str, str] = {}
    for seg in _words(text):
        for inner in seg:             # "$(rm -rf ~)" inside a word
            if ("$(" in inner or "`" in inner) and deletes_core(re.sub(r"\$\(|`", " ; ", inner).replace(")", " ; "), here, home, _depth + 1):
                return True
        i = 0
        while i < len(seg):
            if m := _ASSIGN.match(seg[i]):
                known[m[1]] = _expand(m[2], known, home)
            elif os.path.basename(seg[i]).lstrip("\\") not in _WRAPPERS and not (i and (seg[i].startswith("-") or re.fullmatch(r"[\d.]+[smhd]?", seg[i]))):
                break
            i += 1
        if i >= len(seg):
            continue
        name, args = os.path.basename(seg[i]).lstrip("\\"), seg[i + 1:]
        if name in ("export", "local", "declare", "typeset", "readonly"):
            for a in args:
                if m := _ASSIGN.match(a):
                    known[m[1]] = _expand(m[2], known, home)
        elif name in ("for", "read", "select", "mapfile", "readarray"):
            for a in args[:1] if name in ("for", "select") else args:
                known[a] = _UNKNOWN
        elif name in ("cd", "pushd"):
            to = _expand(next((a for a in args if not a.startswith("-")), "~"), known, home)
            here = Path("/\0") if _UNKNOWN in to else Path(os.path.normpath(here / to))
        elif name in _SHELLS and "-c" in " ".join(a for a in args if a.startswith("-")) or name == "eval":
            if any(deletes_core(a, here, home, _depth + 1) for a in args if not a.startswith("-")) or name == "eval" and deletes_core(" ".join(args), here, home, _depth + 1):
                return True
        elif name in ("rm", "find"):
            for target in (_rm_targets if name == "rm" else _find_targets)(args):
                if any(_is_core(_expand(w, known, home), here, home) for w in _braces(target)):
                    return True
    return False
