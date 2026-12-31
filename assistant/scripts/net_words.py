"""Which programs in a command of hers go online? For the rows in Cerys Desktop's network log (server/net_log.py, desk/net_ledger.py): one rule for the
brain and the Repls. Standard library only; it reads the words, and a script file the command names, and runs nothing.

It answers with names from the lists below ("curl", "git", "python"), never with anything else that was written, so no word of the owner's can get
into a row that way. It is a guess from the text and guards nothing: what waits for a yes is decided in send_rule.py and outside_rule.py. Not seen:
a compiled program or one that isn't named here, a module that a script imports, and a script that is made and run in the same command.
"""
from __future__ import annotations

import importlib.util
import os
import re
from pathlib import Path


def _sibling(name: str):
    spec = importlib.util.spec_from_file_location(f"net_words_{name}", Path(__file__).with_name(f"{name}.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_line, _send = _sibling("outside_rule"), _sibling("send_rule")       # how a command line is taken apart; what connects in a few lines of code

MAX_TEXT, MAX_NAMES, MAX_COMMANDS = 100_000, 6, 2000
# These are for the network, whatever they are told to do. `curl http://localhost` isn't counted.
_ONLINE = {"curl", "wget", "ssh", "scp", "sftp", "sshfs", "mosh", "ssh-copy-id", "ftp", "lftp", "nc", "ncat", "netcat", "socat", "telnet", "rclone", "mail", "mailx",
           "mutt", "sendmail", "msmtp", "http", "https", "xh", "httpie", "hurl", "aria2c", "axel", "yt-dlp", "youtube-dl", "gallery-dl", "lynx", "w3m", "elinks",
           "dig", "nslookup", "drill", "whois", "host", "ping", "ping6", "traceroute", "traceroute6", "tracepath", "mtr", "nmap", "speedtest", "speedtest-cli",
           "gh", "glab", "aws", "gsutil", "s3cmd", "gcloud", "kubectl", "twine", "npx", "bunx", "uvx", "ddgs", "hf", "huggingface-cli", "vercel", "netlify",
           "wrangler", "flyctl", "ngrok", "cloudflared", "claude", "codex", "opencode", "gemini"}
_NODE = {"install", "i", "ci", "add", "update", "upgrade", "up", "publish", "audit", "outdated", "view", "info", "search", "create", "dlx"}
_SYSTEM = {"install", "update", "upgrade", "download", "search", "refresh", "find", "full-upgrade", "dist-upgrade"}
# These only with one of these words after them.
_VERBS = {"git": {"push", "pull", "fetch", "clone", "ls-remote"}, "npm": _NODE, "pnpm": _NODE, "yarn": _NODE | {""}, "bun": _NODE, "docker": {"pull", "push", "login", "search", "build"},
          "podman": {"pull", "push", "login", "search", "build"}, "skopeo": {"copy", "sync", "inspect"}, "pip": {"install", "download", "index", "wheel"},
          "pipx": {"install", "upgrade", "run", "inject"}, "uv": {"add", "sync", "lock", "publish", "tool", "python", "pip"}, "poetry": {"install", "add", "update", "lock", "publish"},
          "cargo": {"install", "fetch", "update", "add", "publish", "search"}, "go": {"get", "install"}, "gem": {"install", "update", "push", "fetch"}, "rustup": {"update", "install", "toolchain"},
          "ollama": {"pull", "push"}, "conda": {"install", "update", "create"}, "mamba": {"install", "update", "create"}, "openssl": {"s_client"}, "resolvectl": {"query"},
          **dict.fromkeys(("apt", "apt-get", "dnf", "zypper", "flatpak", "snap", "brew"), _SYSTEM)}
_SECOND = {("git", "remote"): {"update", "show"}, ("git", "submodule"): {"update", "add"}, ("git", "lfs"): {"push", "pull", "fetch"}, ("go", "mod"): {"download", "tidy"},
           ("docker", "compose"): {"pull", "push", "build"}, ("podman", "compose"): {"pull", "push", "build"}}
# These only when they are given an address: pages and films.
_OPENS = {"xdg-open", "gio", "kde-open", "kde-open5", "firefox", "librewolf", "chromium", "google-chrome", "google-chrome-stable", "chrome", "brave", "brave-browser", "vivaldi",
          "vivaldi-stable", "zen-browser", "qutebrowser", "epiphany", "ffmpeg", "ffprobe", "mpv", "vlc"}
_SCRIPTED = {"node", "nodejs", "deno", "perl", "ruby", "php", "lua"}
_KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "$"}
_PYTHON = re.compile(r"python[\d.]*|pypy[\d.]*")
_PY_ONLINE = re.compile(r"(?:^|;)[ \t]*(?:import|from)[ \t]+[^\n;#]{0,200}?\b(?:requests|httpx|aiohttp|urllib3|urllib\.request|http\.client|websockets?|smtplib|imaplib|poplib|ftplib|telnetlib|"
                        r"paramiko|pycurl|ddgs|duckduckgo_search|yt_dlp|huggingface_hub|feedparser|selenium|playwright)\b|(?:^|;)[ \t]*from[ \t]+urllib[ \t]+import[ \t][^\n;#]{0,80}\brequest\b"
                        r"|\bsocket\.create_connection\(|\basyncio\.open_connection\(", re.M)
_ADDRESS = re.compile(r"\b(?:https?|ftps?|sftp|ssh|git|wss?|rtsps?|rtmps?|s3)://[^\s'\"<>|;)]+", re.I)
_HERE = re.compile(r"^(?:[a-z][a-z0-9+.-]*://)?(?:[^\s/@]*@)?(?:localhost|127(?:\.\d{1,3}){3}|0\.0\.0\.0|\[?::1\]?)(?::\d{1,5})?(?:[/?#].*)?$", re.I)
_HOST = re.compile(r"^(?:[^\s/@]+@)?[a-z0-9_-]+(?:\.[a-z0-9_-]+)+(?::\d{1,5})?(?:[/?#].*)?$", re.I)
_HEREDOC = re.compile(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n(.*?)(?:^[ \t]*\2[ \t]*$|\Z)", re.S | re.M)
_INNER = re.compile(r"\$\(([^()]{1,2000})\)|`([^`]{1,2000})`")
_SOCKET = re.compile(r"/dev/(?:tcp|udp)/(?!localhost|127\.)")


def _stays_here(words: list[str], text: str = "") -> bool:
    """Every address in it is this computer's, and there is one."""
    found = _ADDRESS.findall(text or " ".join(words))
    if found:
        return all(_HERE.match(a) for a in found) and not any(w in ("-x", "--proxy", "--preproxy", "--connect-to", "--resolve") for w in words)
    plain = [w for w in words if not w.startswith("-")]
    return any(_HERE.match(w) for w in plain) and not any(_HOST.match(w) and not _HERE.match(w) for w in plain)


def code(text: str) -> list[str]:
    """The same for Python source."""
    text = (text or "")[:MAX_TEXT]
    return ["python"] if _PY_ONLINE.search(text) and not _stays_here([], text) else []


class _Reader:
    """Reads one command, with a limit on how much: a script may call itself, or a thousand others."""

    def __init__(self) -> None:
        self.left, self.seen = MAX_COMMANDS, set()

    def script(self, token: str, cwd: Path) -> str:
        """The text of a script the command runs, once; or empty."""
        try:
            path = _line._place(token, cwd)
            if path is None or path in self.seen or not path.is_file() or path.stat().st_size > MAX_TEXT:
                return ""
            self.seen.add(path)
            return path.read_text(encoding="utf-8", errors="replace")
        except (OSError, ValueError):
            return ""

    def one(self, words: list[str], cwd: Path, body: str = "") -> list[str]:
        """One command of the line. `body`: what a here-document gives it to read."""
        while words and words[0] in _KEYWORDS:
            words = words[1:]
        written, words = words, _line._program(words)[1]
        if not words or any(w in ("--version", "--help") for w in words[1:]):
            return []
        name, rest = words[0], words[1:]
        if name == "eval":
            return self.look(" ".join(rest), cwd)
        if name in _line._SHELLS or name in ("source", "."):
            inline = next((i for i, w in enumerate(rest) if re.fullmatch(r"-[a-z]*c", w)), None)
            if inline is not None:
                return self.look(" ".join(rest[inline + 1:inline + 2]), cwd)
            file = next((w for w in rest if not w.startswith("-")), "")
            return self.look(self.script(file, cwd) if file else body, cwd)
        if _PYTHON.fullmatch(name):
            if "-m" in rest[:-1]:
                return self.one(rest[rest.index("-m") + 1:], cwd)
            if "-c" in rest[:-1]:
                return code(rest[rest.index("-c") + 1])
            file = next((w for w in rest if not w.startswith("-")), "")
            return code(self.script(file, cwd) if file else body)
        if name in _SCRIPTED:
            text = " ".join(rest)
            return [name] if any(re.fullmatch(r"-[a-zA-Z]*[eErp]|--eval|--print|eval", w) for w in rest) and _send._CONNECTS.search(text) and not _stays_here([], text) else []
        if name == "find":
            at = next((i for i, w in enumerate(rest) if w in ("-exec", "-execdir", "-ok")), None)
            return self.one(rest[at + 1:], cwd) if at is not None else []
        if name in _ONLINE:
            return [] if _stays_here(rest) or name in ("nc", "ncat", "netcat") and any(re.fullmatch(r"-[a-z]*l[a-z]*", w) for w in rest) else [name]
        if name in _OPENS:
            return [name] if _ADDRESS.search(" ".join(rest)) and not _stays_here(rest) else []
        if name == "rsync":
            return [name] if any(re.match(r"^(?:rsync://|[\w.-]+@?[\w.-]*::?)", w) for w in rest) else []
        if name in ("pacman", "yay", "paru"):
            flags = next((w for w in rest if w.startswith("-")), "")
            return [name] if re.match(r"-S(?![a-z]*[ilgcs])", flags) or name != "pacman" and (not flags or re.match(r"-Ss", flags)) else []      # pacman -Ss looks in its own list
        if (name := "pip" if name == "pip3" else name) in _VERBS:
            plain = _line._plain(words)
            verb, more = (plain[0].lower() if plain else ""), plain[1:]
            if name == "uv" and verb == "pip" and not {"install", "sync", "compile"} & set(more[:1]):
                return []
            if name == "git" and verb in _VERBS["git"] and more and re.match(r"^(?:[/.~]|file://)", more[0]):
                return []                                               # a repository in a folder of this computer
            return [name] if verb in _VERBS[name] or more and more[0] in _SECOND.get((name, verb), ()) else []
        if name.endswith((".sh", ".bash", ".py")):                      # ./fetch.sh
            text = self.script(written[len(written) - len(words)], cwd)
            return code(text) if name.endswith(".py") else self.look(text, cwd)
        return []

    def look(self, command: str, cwd: Path) -> list[str]:
        if not command:
            return []
        command, found = command[:MAX_TEXT].replace("\\\n", " "), []
        bodies: list[tuple[str, str]] = []

        def taken(m: re.Match) -> str:
            bodies.append((command[:m.start()].rsplit("\n", 1)[-1], m[4]))
            return f" {m[3]}\n"
        text = _HEREDOC.sub(taken, command)
        if _SOCKET.search(text):
            found.append("bash")
        for before, body in bodies:                                     # python - <<EOF: what stands in it is run. cat > x <<EOF: it isn't
            last = (_line.parts(before) or [[]])[-1]
            name = (_line._program(last)[1] or [""])[0]
            if self._spend() and (name in _line._SHELLS or _PYTHON.fullmatch(name)):
                found += self.one(last, cwd, body)
        for m in _INNER.finditer(text):
            if self._spend():
                found += self.look(m[1] or m[2], cwd)
        lines = _line.parts(text)
        if lines is None:                                               # an apostrophe in a comment, say: then line by line, what can be read
            lines = [p for row in text.split("\n") if not row.lstrip().startswith("#") for p in _line.parts(row) or []]
        here = cwd
        for part in lines:
            if not self._spend():
                break
            found += self.one(part, here)
            if part[0] == "cd" and len(part) > 1 and (to := _line._place(part[1], here)):
                here = to
        return found

    def _spend(self) -> bool:
        self.left -= 1
        return self.left >= 0


def programs(command: str, cwd: str | os.PathLike = ".") -> list[str]:
    """The programs in this command that go online, each once, in the order they stand there."""
    return list(dict.fromkeys(_Reader().look(command or "", Path(cwd))))[:MAX_NAMES]


def looks_online(text: str) -> bool:
    """True when the text names a remote address or socket, even if no known program was recognized."""
    text = str(text or "")[:MAX_TEXT]
    if _SOCKET.search(text):
        return True
    found = _ADDRESS.findall(text)
    if found and not all(_HERE.match(a) for a in found):
        return True
    return False


def file(path: str | os.PathLike) -> list[str]:
    """The same for a script file that is run."""
    path = Path(path)
    return list(dict.fromkeys(_Reader().one([str(path)], path.parent)))[:MAX_NAMES]
