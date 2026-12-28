"""Could this send something out of the computer, to a place the owner didn't name? One rule for both sides: the brain's tools
(server/tools) and the Repls (desk/safety.py). Standard library only; it reads the words and runs nothing.

The owner's rule: once she has read private things in an answer (files, notes, command output,
the screen, the clipboard, the Planner), a command that can send data out and a web address they didn't give wait for a tap. So a page or a file
that tells her to pass something on gets nowhere without them seeing it. What they asked for in their own words doesn't wait: "push it" lets
`git push` go to the remote it has, and an address they typed can be opened.

Two kinds of commands. The ones that can carry a file or any text out (curl, ssh, git push, a publish, a few lines of code that open a connection)
wait unless they asked for them. The ones that only open or look up an address (a browser, git clone, a download, a DNS lookup) wait only when that
address is one they didn't give and no web result had: the address itself can carry the words.

Like every check on command text it looks at what is written. A script file that sends something, typing into a browser, or a program that isn't
named here, isn't seen.
"""
from __future__ import annotations

import re
from urllib.parse import urlsplit

_WORD = r"(?<![\w.-])(?:%s)(?![\w.-])"
_ARG = r"""(?:"[^"]*"|'[^']*'|[^\s"']\S*)"""
_GIT = rf"git(?:\s+(?:-[Cc]\s+{_ARG}|--?[a-zA-Z][\w-]*(?:={_ARG})?))*\s+"          # `git -C ~/cerys-desktop push` is a push too
_PROGRAMS = (r"curl|wget|ssh|scp|sftp|sshfs|mosh|ftp|lftp|nc|ncat|netcat|socat|telnet|rclone|mail|mailx|mutt|sendmail|msmtp|"
             + _GIT + r"push|gh|glab|aws|gsutil|s3cmd|gcloud\s+storage|openssl\s+s_client|"
             r"(?:docker|podman|skopeo)\s+(?:push|copy)|(?:npm|pnpm|yarn|bun|cargo|poetry|uv|flit|hatch)\s+publish|twine\s+upload")
_OTHER = r"|\brsync\b[^\n;|&]*\s[^\s/]+:|/dev/(?:tcp|udp)/"
# Every mention, for a scheduled task (server/scheduled.py): nobody is there to see it, and it costs one tap when it is set up.
SENDS = re.compile(_WORD % (_PROGRAMS + r"|smtplib|urllib|requests|httpx|socket") + _OTHER)
# What is really used, for the guard: `pip install requests` and `grep curl` don't wait.
USES = re.compile(_WORD % _PROGRAMS + _OTHER + r"|\b(?:import|from)\s+(?:[\w.]+\s*,\s*)*(?:smtplib|urllib3?|requests|httpx|aiohttp|websockets?|pycurl|paramiko|ftplib|telnetlib|webbrowser|socket|http\.client)\b"
                  r"|\b(?:requests|httpx|urllib\.request|socket)\.\w+\(|\basyncio\.open_connection\(")
_TALKS = re.compile(r"^\s*(?:grep|rg|ag|echo|printf|which|type|man|whatis|cat|head|tail|less|wc|ls|(?:pacman|pip3?|uv|npm|cargo)(?!\s+publish\b)|git\s+(?:commit|log|grep|show|diff|status))\s")
_URL = re.compile(r"\b[a-z][a-z0-9+.-]{0,20}://[^\s'\"<>|;)]+", re.I)
_LOCAL = re.compile(r"^(?:localhost|127\.0\.0\.1|\[::1\])(?::\d{1,5})?$", re.I)      # the whole host part: no name, no variable in it
_HOSTISH = re.compile(r"^(?:[^\s@/]+@)?[a-z0-9_-]+(?:\.[a-z0-9_-]+)+(?::\S*)?(?:/\S*)?$|^[^\s@/]+@[^\s/]+$", re.I)
_ELSEWHERE = re.compile(r"(?<!\S)(?:-x|--proxy\S*|--preproxy|--socks\S*|--connect-to|--resolve|-K|--config|-e|--execute|-i|--input-file)(?=[\s=]|$)")
_PARTS = re.compile(r"(?:&&|\|\||[;|&\n])")
_SUBST = re.compile(r"\$[\w({]|`|<\(")                        # what it becomes can't be read here
_PUSH = re.compile(rf"(?<![\w.-]){_GIT}push(?![\w.-])(.*)", re.S)
_WHERE = re.compile(rf"\s-C\s+{_ARG}")                         # the folder git works in: not an address
_PUBLISH = re.compile(r"(?<![\w.-])(?:docker|podman|skopeo|npm|pnpm|yarn|bun|cargo|poetry|uv|flit|hatch|twine)\s+(push|copy|publish|upload)(?![\w.-])")

# These only open or fetch an address, or look a name up.
_OPENERS = re.compile(_WORD % (r"xdg-open|gio\s+open|kde-open5?|firefox|librewolf|chromium|google-chrome(?:-stable)?|chrome|brave(?:-browser)?|vivaldi(?:-stable)?|"
                               r"zen-browser|qutebrowser|epiphany|lynx|w3m|elinks|aria2c|axel|httpie|yt-dlp|youtube-dl|ffmpeg|mpv|vlc|gallery-dl|hurl")
                      + r"|(?:^|(?<=[\s'\"(]))(?:https?|xh)\s+(?=\S)")
_GIT_ANY = re.compile(rf"(?<![\w.-]){_GIT}([a-z][a-z-]*)(.*)", re.S)
_GIT_FAR = {"clone", "fetch", "pull", "ls-remote", "remote", "submodule", "archive", "subtree"}
_GIT_PLACE = re.compile(r"^(?:[^\s/:@]+@[^\s/:]+|[\w-]+(?:\.[\w-]+)+):(?!:)", re.I)           # git@host:path
_INSTALLS = re.compile(r"^\s*(?:sudo\s+)?(?:pacman|pip3?|uv|npm|pnpm|yarn|bun|cargo)(?=\s+(?:-U|pip|install|add|i|download|tool)\s)")
_LOOKUPS = re.compile(_WORD % r"dig|nslookup|drill|whois|ping6?|traceroute6?|tracepath|mtr|resolvectl\s+query|getent\s+a?hosts(?:v[46])?"
                      + r"|(?:^\s*|[(`'\"]\s*|\bsudo\s+)host(?=\s+\S)")
_NAME = re.compile(r"^(?=.*[a-z])[a-z0-9_-]+(?:\.[a-z0-9_-]+)+\.?$", re.I)
_FILE = re.compile(r"\.(?:x?html?|pdf|svg|png|jpe?g|gif|webp|mp[34]|mkv|webm|flac|ogg|wav|txt|md|json|xml|csv|torrent)$", re.I)
_HOME_NAMES = (".local", ".lan", ".home", ".internal", ".localhost", ".arpa", ".ts.net")
# A few lines of code on the command line (node -e, perl -e ...) that open a connection.
_INLINE = re.compile(r"(?<![\w.-])(?:node|nodejs|deno|bun|perl|ruby|php|lua)\b[^\n|]{0,300}?\s(?:-[a-zA-Z]{0,20}[eErp]|--eval|--print|eval)(?=[\s'\"=])")
_CONNECTS = re.compile(r"\bfetch\s*\(|\bWebSocket\b|\bXMLHttpRequest\b|\baxios\b|\bhttps?\W{1,4}(?:request|get)\b|require\(\W*(?:node:)?(?:https?|net|tls|dns|dgram)\b|"
                       r"\bfrom\s+\W(?:node:)?(?:https?|net|tls|dns|dgram)\b|\bM?(?:LWP|HTTP::Tiny|IO::Socket|Net::\w+)\b|\bopen-uri\b|\bTCPSocket\b|"
                       r"\bfsockopen\b|\bcurl_\w+|\bfile_get_contents\s*\(\W*https?:|\bstream_socket_client\b|\bsocket\.")
_GH = re.compile(r"(?<![\w.-])gh\s+([a-z-]+)")
_GH_WORDS = {"pr": r"prs?|pull\s+requests?", "issue": r"issues?", "release": r"releases?", "repo": r"repos?|repositor(?:y|ies)", "run": r"runs?|ci|workflows?",
             "workflow": r"runs?|ci|workflows?"}
_COMMON = {"www", "co", "com", "org", "net", "gov", "ac"}


def sends(command: str) -> str:
    """What in this command can send data out, as written; empty if nothing."""
    found = SENDS.search(command or "")
    return " ".join(found.group(0).split()).rstrip("(") if found else ""


def _used(text: str) -> str:
    m = USES.search(text)
    return " ".join(m.group(0).split()).rstrip("(") if m else ""


def _said(word: str, words: str) -> bool:
    return re.search(rf"(?<![\w.-]){word}(?![\w-])", words, re.I) is not None


def _bare(url: str) -> str:
    text = re.sub(r"^[a-z][a-z0-9+.-]*://", "", url.strip(), flags=re.I)
    return re.sub(r"^www\.", "", text, flags=re.I).rstrip("/")


def local(url: str) -> bool:
    """A page of a program on this computer."""
    m = re.match(r"^https?://([^/?#]*)", url.strip(), re.I)
    return bool(m and _LOCAL.match(m[1]))


def found(result: str, asked: object = "") -> set[str]:
    """The addresses in a web result, as `known` below: she has them from outside, so they can't carry anything of theirs. Not one that was in what
    she `asked` (a search for an address gives it back)."""
    asked = str(asked)
    return {_bare(u) for u in (x.rstrip(".,:!?'*_`]") for x in _URL.findall(result or "")) if _bare(u) and _bare(u) not in asked}


def given(url: str, words: str, known: set[str] | frozenset = frozenset()) -> bool:
    """The owner gave this address themselves: it stands in their words in full, or it is only a site's front page and they named the site
    ("open youtube"). Then it can't carry anything they don't know about. Nor can one of the `known`."""
    url, words = (url or "").strip(), words or ""
    if local(url):
        return True
    bare = _bare(url)
    if bare in known:
        return True
    if not bare or not words:
        return False
    if re.search(rf"(?<![\w.@-]){re.escape(bare)}(?![\w-])", re.sub(r"(?i)\bwww\.", "", words), re.I):
        return True
    try:
        parts = urlsplit(url if "://" in url else f"https://{url}")
        host, port = parts.hostname or "", parts.port
    except ValueError:
        return False
    if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username or parts.password or port or "." not in host:
        return False
    labels = [x for x in host.lower().split(".")[:-1] if x not in _COMMON]
    squashed = re.sub(r"[^a-z0-9]", "", words.lower())
    return bool(labels) and all(_said(re.escape(x), words) or (len(x) >= 5 and x in squashed) for x in labels)


def _page(token: str, program: str) -> bool:
    """An address written without http://, and not a file: `evil.example/x`, or a name long enough to hold words (`words.evil.example`)."""
    if "://" in token or token[:1] in "-./~" or program in ("ffmpeg", "mpv", "vlc"):
        return False
    host = token.partition("/")[0].partition(":")[0]
    if not _NAME.match(host):
        return False
    return program in ("http", "https", "xh", "httpie") or "/" in token or (host.count(".") > 1 and not _FILE.search(host))


def _opens(command: str, said: str, known: set[str] | frozenset) -> str:
    """What in this command opens or looks up an address that they didn't give and no web result had, or that can't be read here; or empty."""
    if (m := _INLINE.search(command)) and _CONNECTS.search(command):
        urls = _URL.findall(command)
        if not urls or _SUBST.search(command) or not all(local(u) or given(u, said, known) for u in urls):
            return m.group(0).split()[0].strip("'\"")
    for part in _PARTS.split(command):
        urls = [u for u in _URL.findall(part) if not given(u, said, known)]
        if urls and (m := _INSTALLS.match(part)):
            return m.group(0).strip()
        if _TALKS.match(part) and not _SUBST.search(part):
            continue
        if m := _GIT_ANY.search(part):
            verb, rest = m[1], [t.strip("'\"") for t in m[2].split()]
            places = [t for t in rest if _GIT_PLACE.match(t) and not _said(re.escape(t), said)] if verb in _GIT_FAR else []
            if verb != "push" and (urls or places or (verb in _GIT_FAR and any(map(_SUBST.search, rest)))):
                return f"git {verb}"
        if m := _OPENERS.search(part):
            rest = part[m.end():]
            hosts = [t for t in (x.strip("'\"") for x in rest.split()) if _page(t, m.group(0).strip()) and not given(t, said, known)]
            if urls or hosts or re.search(r"://\S*(?:\$[\w({]|`)", rest) or re.search(r"""(?:^|\s)["']?(?:\$\(|`)""", rest):
                return m.group(0).strip()
        if m := _LOOKUPS.search(part):
            rest = part[m.end():]
            names = [t.strip("'\"@").rstrip(".") for t in rest.split()]
            far = [n for n in names if _NAME.match(n) and not n.lower().endswith(_HOME_NAMES) and n.lower().removeprefix("www.").count(".") > 1 and not _said(re.escape(n), said)]
            if far or _SUBST.search(rest) or "{}" in rest:              # a name can hold their words: <words>.somebody.example
                return " ".join(m.group(0).split()).strip("('\"`")
    return ""


def _part_is_fine(part: str, words: str) -> bool:
    """One command of the line, which holds a program that can send: is that what they asked for, or does it stay here?"""
    part = _WHERE.sub("", part) if _PUSH.search(part) else part
    if _TALKS.match(part) and not _SUBST.search(part) and ">" not in part:
        return True                                                 # only a word in what it looks for or says
    program = _used(part)
    urls = _URL.findall(part)
    tokens = [t.strip("'\"") for t in part.split()]
    hosts = [t for t in tokens if "://" not in t and _HOSTISH.match(t)]
    if program in ("curl", "wget") and urls and all(map(local, urls)) and not hosts and not _ELSEWHERE.search(part):
        return len(USES.findall(part)) == 1                       # only a program on this computer hears it
    if _SUBST.search(part) or not all(given(u, words) for u in urls) or not all(_said(re.escape(h), words) for h in hosts):
        return False
    if m := _PUSH.search(part):
        to = next((t for t in m[1].split() if not t.startswith("-")), "origin")
        return _said("push(?:ed|ing)?", words) and (to == "origin" or _said(re.escape(to), words))
    if m := _GH.search(part):
        return _said("gh", words) or (m[1] in _GH_WORDS and _said(_GH_WORDS[m[1]], words))
    if m := _PUBLISH.search(part):
        return _said(rf"{m[1]}(?:e?d|ing)?", words)
    return _said(re.escape(program), words)


def waits(command: str, words: str = "", said: str = "", known: set[str] | frozenset = frozenset()) -> str:
    """After a private read: what in this command makes it wait for their tap (as written), or empty. `words` is their own message, `said` that and their
    last few (for the addresses they gave), `known` the addresses from web results."""
    command = command or ""
    if " ".join(command.split()) in " ".join((words or "").split()):
        return ""                                                   # they typed the whole command themselves
    if opened := _opens(command, said or words or "", known):
        return opened
    if not USES.search(command):
        return ""
    parts = [p for p in _PARTS.split(command) if USES.search(p)]
    for part in parts or [command]:                                 # none: a split in the middle of what it does, so all of it counts
        if not _part_is_fine(part, words or ""):
            return _used(part)
    return ""


def address_waits(text: str, words: str = "", known: set[str] | frozenset = frozenset()) -> str:
    """The first web address in this text that they didn't give, or empty (an address on its own, or the words of a program to start)."""
    text = (text or "").strip()
    urls = _URL.findall(text) or ([text] if text and " " not in text and _HOSTISH.match(text) else [])
    return next((u for u in urls if not given(u, words, known)), "")
