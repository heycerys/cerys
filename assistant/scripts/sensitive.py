"""One table and one check for key/secret places, shared by the sandbox, the Repls, the brain and the indexer.

Standard library only. The list is deliberately conservative: a path is sensitive when it is in a key folder, is a
known credential/history file, or has a name on the privacy exclusion list (with harmless code/example files left
out). Callers can still add the owner's own blocks (freedom.py); this module never reads settings or files.
"""
from __future__ import annotations

import fnmatch
import os
import pwd
import re
import shlex
from pathlib import Path

HOME = Path.home()
HOMES = tuple(dict.fromkeys((HOME, Path(pwd.getpwuid(os.getuid()).pw_dir))))

# Folders that hold logins, keys, tokens or private app state. Paths are relative to a home folder.
KEY_FOLDERS = (
    ".ssh", ".gnupg", ".password-store", ".pki", ".aws", ".azure", ".kube", ".docker", ".mozilla", ".librewolf",
    ".thunderbird", ".zen", ".tor", ".android",
    ".config/gh", ".config/glab-cli", ".config/google-chrome", ".config/chromium", ".config/BraveSoftware",
    ".config/vivaldi", ".config/microsoft-edge", ".config/librewolf", ".config/mozilla", ".config/rclone",
    ".config/gcloud", ".config/op", ".config/Bitwarden", ".config/1Password", ".config/keepassxc", ".config/discord",
    ".config/Signal", ".config/Element", ".config/hub", ".config/cerys", ".config/Code/User/globalStorage",
    ".local/share/keyrings", ".local/share/kwalletd", ".local/share/torbrowser", ".local/share/TelegramDesktop",
    ".local/share/opencode", ".local/state/opencode", ".local/state/cerys-desktop",
    ".local/share/com.heycerys.app", ".local/share/cerys/data", ".local/share/cerys/peers",
    ".local/share/cerys/searxng", ".cache/mozilla", ".cache/librewolf", ".cache/chromium",
)

# Single files (relative to a home folder) that usually hold a login or history of what was typed.
KEY_FILES = (
    ".claude.json", ".claude/.credentials.json", ".codex/auth.json", ".gemini/oauth_creds.json",
    ".local/share/opencode/auth.json", ".git-credentials", ".emulator_console_auth_token",
    ".config/git/credentials", ".config/gh/hosts.yml", ".config/rclone/rclone.conf", ".pgpass", ".my.cnf",
    ".vault-token", ".bash_history", ".zsh_history", ".local/share/fish/fish_history", ".python_history",
    ".psql_history", ".netrc", ".npmrc", ".pypirc",
)

# Names (case-insensitive) that look like secrets. The privacy exclusion list adds to these.
SECRET_NAME_PATTERNS = (
    ".env", ".env.*", "*.key", "*.pem", "*.p12", "*.pfx", "*.kdbx", "*secret*", "*password*", "*passwd*",
    "*credential*", "*credential*", "id_rsa*", "id_ed25519*", "id_ecdsa*", "id_dsa*", "*apikey*", "*api_key*",
    "*api-key*", "*api.txt", "*pwd*", "*sshkey*", "*ssh_key*", "*ssh-key*", "*token.txt", "*tokens.txt", "*.token",
    "*.gpg", "*.asc", "*.age", "*.ovpn", "*.jks", "*.keystore", "*wallet*", "*mnemonic*", "*private*",
    "*.db", "*.db-wal", "*.db-shm", "*.db-journal", "*.sqlite", "*.sqlite3",
    ".netrc", ".npmrc", ".pypirc", ".git-credentials", ".bash_history", ".zsh_history",
)
_GLOBAL_KEY_DIRS = frozenset(k for k in KEY_FOLDERS if "/" not in k) | {"google-chrome", "chromium", "BraveSoftware", "keyrings"}
_SYSTEM_PREFIXES = frozenset(("usr", "etc", "var", "opt", "proc", "sys", "dev", "bin", "sbin", "lib", "lib64", "run", "boot"))
_WORDS = ("*secret*", "*password*", "*passwd*", "*credential*", "*apikey*", "*api_key*", "*api-key*", "*pwd*")
_CODE = {
    ".py", ".pyc", ".pyi", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".svelte", ".vue", ".rs", ".go", ".c", ".h",
    ".cc", ".cpp", ".hpp", ".java", ".kt", ".swift", ".rb", ".php", ".nim", ".zig", ".lua", ".sh", ".bash", ".fish",
    ".zsh", ".css", ".scss", ".html", ".md", ".rst", ".adoc", ".svg", ".png", ".jpg", ".ogg", ".page", ".so", ".o", ".d",
    ".rlib", ".rmeta", ".map", ".snap", ".1", ".3", ".5", ".8", ".gz", ".jar", ".dll", ".exe", ".crate", ".sql",
    ".patch", ".diff",
}
_EXAMPLE = re.compile(r"\.(?:example|sample|template|dist|defaults?)$", re.I)
_SYSTEM = (Path("/etc/shadow"), Path("/etc/gshadow"))

# Extra names from the privacy list are merged in by callers that have settings; these keep the shared check useful on its own.
_extra_names: tuple[str, ...] = ()


def add_names(names: list[str] | tuple[str, ...]) -> None:
    """Add the owner's privacy exclusion list (from settings.toml) to the shared name patterns."""
    global _extra_names
    merged = tuple(dict.fromkeys([*SECRET_NAME_PATTERNS, *(str(n).lower() for n in names if str(n).strip())]))
    _extra_names = merged


def name_patterns() -> tuple[str, ...]:
    return _extra_names or SECRET_NAME_PATTERNS


def name_hit(name: str) -> str:
    low = str(name or "").lower()
    return next((p for p in name_patterns() if fnmatch.fnmatchcase(low, p.lower())), "")


def _is_code(name: str) -> bool:
    low = name.lower()
    hit = name_hit(name)
    if not hit or _EXAMPLE.search(low):
        return False
    if hit in _WORDS and os.path.splitext(low)[1] in _CODE:
        return False
    return True


def _under(p: Path, root: Path) -> bool:
    try:
        return p == root or root in p.parents
    except (TypeError, ValueError):
        return False


def _rel_key(rel: Path, table: tuple[str, ...]) -> bool:
    text = rel.as_posix()
    return any(text == k or text.startswith(k + "/") for k in table)


def _one(p: Path, allowed: tuple[Path, ...] = (), open_folders: tuple[Path, ...] = ()) -> str | None:
    """Why one path is sensitive, without looking at symlinks. Exact `allowed` folders are exempt from
    their own name matching (children with their own sensitive names stay sensitive). Paths under an
    exact `open_folders` tree are exempt from the key-folder check only, for a folder that has to live
    inside one by design (her skills in ~/.config/cerys); their children still get the name checks."""
    if p in _SYSTEM:
        return f"{p} holds system passwords"
    opened = any(_under(p, root) for root in open_folders)
    for home in HOMES:
        if _under(p, home) and p != home:
            try:
                rel = p.relative_to(home)
            except ValueError:
                continue
            if _rel_key(rel, KEY_FOLDERS) and not opened:
                return f"'{rel.parts[0] if len(rel.parts) == 1 else '/'.join(rel.parts[:2])}' holds keys or private app data"
            if _rel_key(rel, KEY_FILES):
                return f"'{rel.as_posix()}' holds a login or history"
            current = home
            for i, part in enumerate(rel.parts):
                current = current / part
                if current in allowed:
                    continue
                if name_hit(part) and _is_code(part):
                    return f"'{part}' looks like it holds secrets (privacy exclusion list)"
                if i == len(rel.parts) - 1 and part.startswith(".") and name_hit(part):
                    return f"'{part}' looks like it holds secrets"
            # Hidden files directly in the home folder that are not in the allow-list are private too.
            if len(rel.parts) == 1 and rel.name.startswith(".") and rel.name not in (".bashrc", ".profile", ".zshrc", ".zprofile", ".gitconfig", ".gitignore", ".vimrc", ".tmux.conf", ".editorconfig"):
                if name_hit(rel.name) or rel.name.endswith("_history") or rel.name.startswith(("_history", ".bash_history", ".zsh_history")):
                    return "hidden files in the home folder hold keys and history"
    # Anywhere else (projects in /tmp, other accounts): names and key folders still count.
    cur = Path(p.anchor)
    parts = p.parts[1:]
    skip_components = bool(parts) and parts[0] in _SYSTEM_PREFIXES
    for index, part in enumerate(parts):
        cur = cur / part
        if cur in allowed:
            continue
        if index == len(parts) - 1:
            if name_hit(part) and _is_code(part):
                return f"'{part}' looks like it holds secrets (privacy exclusion list)"
        elif not skip_components and (
                part in _GLOBAL_KEY_DIRS
                or (name_hit(part) and name_hit(part).lower() != "*private*" and _is_code(part))):
            return f"'{part}' looks like it holds secrets (privacy exclusion list)"
    return None


def reason(path: str | os.PathLike, *, allowed: tuple[Path, ...] | list[Path] = (),
           open_folders: tuple[Path, ...] | list[Path] = ()) -> str | None:
    """Why this path is sensitive, or None. Checks both the path as named and its real target."""
    try:
        p = Path(os.path.normpath(os.path.expanduser(str(path))))
        allow = tuple(Path(os.path.normpath(os.path.expanduser(str(a)))) for a in allowed)
        opened = tuple(Path(os.path.normpath(os.path.expanduser(str(a)))) for a in open_folders)
    except (TypeError, ValueError):
        return None
    if why := _one(p, allow, opened):
        return why
    try:
        real = Path(os.path.realpath(p))
    except OSError:
        return None
    if real != p and (why := _one(real, allow, opened)):
        return why
    return None


def is_sensitive(path: str | os.PathLike, *, allowed: tuple[Path, ...] | list[Path] = (),
                 open_folders: tuple[Path, ...] | list[Path] = ()) -> bool:
    return reason(path, allowed=allowed, open_folders=open_folders) is not None


def _walk_words(command: str) -> list[str]:
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    out: list[str] = []
    for w in words:
        w = w.strip("'\"(){}[],;<>")
        if w and w not in out:
            out.append(w)
    out += re.findall(r"(?:~|\$HOME|/)[^\s'\"`;|&)]+", command)
    return out


def command_touches_private(command: str, cwd: str = "", base: str | os.PathLike | None = None) -> bool:
    """True when a command names a sensitive place, file or cwd, including relative names."""
    text = str(command or "")
    try:
        basep = Path(os.path.expanduser(str(cwd))) if cwd else Path(os.path.expanduser(str(base or HOME)))
        if not basep.is_absolute():
            basep = Path(base or HOME) / basep
        basep = Path(os.path.normpath(basep))
    except (OSError, ValueError):
        basep = HOME
    if reason(basep):
        return True
    for tok in _walk_words(text):
        if not tok or tok in (".", "..", "-") or tok.startswith("-"):
            continue
        low = tok.lower()
        # Ordinary words like "private" or "words" are not file names unless they look like a path or exist.
        pathish = ("/" in tok or tok.startswith(("~", ".")) or bool(Path(tok).suffix)
                   or low.startswith(("id_rsa", "id_ed25519", "id_ecdsa", "id_dsa")))
        if not pathish:
            try:
                if not (basep / tok).exists():
                    continue
            except OSError:
                continue
        if name_hit(os.path.basename(tok)) and _is_code(os.path.basename(tok)):
            return True
        try:
            expanded = os.path.expanduser(tok.replace("$HOME", str(HOME)).replace("${HOME}", str(HOME)))
            p = Path(expanded)
            if not p.is_absolute():
                p = basep / p
            p = Path(os.path.normpath(p))
        except (OSError, ValueError):
            continue
        if reason(p):
            return True
        try:
            if p.exists() and reason(Path(os.path.realpath(p))):
                return True
        except OSError:
            pass
    return False
