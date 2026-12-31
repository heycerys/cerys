"""Her eyes on her own work: a picture of a web page, a drawing or a terminal program, made off the screen. One file for the brain
(server/tools/look.py, the phone) and the desk (both Repls). Standard library only; needs Chromium, and tmux for terminal programs.

    python scripts/look.py page.html --size phone -o /tmp/shot.png
    python scripts/look.py localhost:5173 --click "Settings" --element "#card"
    python scripts/look.py --terminal "htop" --keys "F2, Down"

What it keeps to, because a page can hold anything:
- **Nothing leaves this computer.** Only localhost is reachable: every request is checked here, and the browser itself has no names to look up and a
  dead proxy for the rest. What a page wanted from outside is named in the result, so a missing web font isn't taken for a bug.
- A file is served from its own project folder, through `allow` (the caller's rules for reading), so a page can't show a key or another folder.
- A browser profile of its own, empty and deleted afterwards: no logins, no history, nothing of the owner's browser. No port is opened (a pipe).
- No graphics card: it never takes memory from her model.
Nothing is written but the profile. The caller gets the picture's bytes and decides where they go.
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import html as html_mod
import json
import mimetypes
import os
import re
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path
from typing import Callable

SIZES = {"desktop": (1280, 800, 1, False), "laptop": (1440, 900, 1, False), "tablet": (820, 1180, 1.5, True), "phone": (390, 844, 2, True)}
BROWSERS = ("chromium", "google-chrome-stable", "google-chrome", "chromium-browser", "brave", "brave-browser", "microsoft-edge-stable")
HOST = "look.localhost"                 # files are served under this name, by us, without a server
# Local services a looked-at page must never reach (state-changing GETs or unauthenticated APIs).
BLOCKED_PORTS = frozenset({8888, 8190, 8191, 8192, 8194, 11434, 8443})
MAX_S = 25.0                            # one look, all in all
MAX_FILE = 40_000_000
MAX_TALL = 6000                         # a full page is cut here
PAGE_ENDINGS = (".html", ".htm", ".xhtml", ".svg")
PICTURE_ENDINGS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".avif")


class LookError(ValueError):
    """Why there is no picture. Safe to show."""


def _folder(prefix: str) -> str:
    """A folder of our own (0700). Chromium and tmux keep a socket in it, whose whole path may only have about 100 characters."""
    return tempfile.mkdtemp(prefix=prefix, dir=None if len(tempfile.gettempdir()) <= 48 else "/tmp")


def browser() -> str | None:
    named = os.environ.get("CERYS_BROWSER", "").strip()
    return shutil.which(named) if named else next((p for b in BROWSERS if (p := shutil.which(b))), None)


def is_here(host: str | None) -> bool:
    host = (host or "").lower().strip("[]").rstrip(".")
    return host in ("localhost", "127.0.0.1", "::1") or host.endswith(".localhost")


def size_of(size: str) -> tuple[int, int, float, bool]:
    size = str(size or "desktop").strip().lower()
    if size in SIZES:
        return SIZES[size]
    if m := re.fullmatch(r"(\d{2,4})\s*[x×]\s*(\d{2,4})", size):
        w, h = int(m[1]), int(m[2])
        if 200 <= w <= 3840 and 200 <= h <= 2400:
            return w, h, 2 if w <= 600 else 1, w <= 600
    raise LookError(f"size is one of {', '.join(SIZES)}, or WIDTHxHEIGHT like 1024x768")


def address(target: str) -> str | None:
    """The address in `target` when it is a page on this computer, None when it is a path. Anything outside is refused."""
    t = str(target or "").strip()
    if re.match(r"^:\d{2,5}(/|$)", t):
        t = "localhost" + t
    if re.match(r"^(localhost|127\.0\.0\.1|\[::1\]|[\w-]+\.localhost)(:\d+)?(/|\?|$)", t, re.I):
        t = "http://" + t
    if not re.match(r"^[a-z][a-z0-9+.-]*://", t, re.I):
        return None
    if t.lower().startswith("file://"):
        return None
    parts = urllib.parse.urlsplit(t)
    if parts.scheme not in ("http", "https"):
        raise LookError("only pages on this computer (localhost) and files can be looked at")
    if parts.username or parts.password or not is_here(parts.hostname):
        raise LookError("that page isn't on this computer. This only looks at your own work: localhost, or a file")
    return t


# ---------------------------------------------------------------------------
# Chromium, over a pipe
# ---------------------------------------------------------------------------

class _Browser:
    def __init__(self, deadline: float):
        exe = browser()
        if not exe:
            raise LookError("looking at a page needs Chromium (or Chrome) on this computer")
        self.deadline, self.pid, self.buf, self.next, self.events = deadline, 0, b"", 0, []
        self.on: Callable[[dict], None] | None = None
        self.profile = _folder("cerys-look-")
        ours: list[int] = []
        try:
            r1, w1 = os.pipe()
            r2, w2 = os.pipe()
            ours += [r1, w1, r2, w2]
            hi_r, hi_w = fcntl.fcntl(r1, fcntl.F_DUPFD_CLOEXEC, 20), fcntl.fcntl(w2, fcntl.F_DUPFD_CLOEXEC, 20)      # out of the way of 3 and 4
            ours += [hi_r, hi_w]
            args = [exe, "--headless=new", "--remote-debugging-pipe", f"--user-data-dir={self.profile}", "--disable-gpu", "--enable-unsafe-swiftshader",
                    "--no-first-run", "--no-default-browser-check", "--disable-extensions", "--disable-sync", "--disable-background-networking",
                    "--disable-component-update", "--disable-domain-reliability", "--disable-breakpad", "--disable-default-apps", "--no-pings", "--metrics-recording-only",
                    "--password-store=basic", "--use-mock-keychain", "--mute-audio", "--hide-scrollbars", "--force-color-profile=srgb",
                    "--disable-features=Translate,OptimizationHints,MediaRouter,DialMediaRouteProvider,AutofillServerCommunication",
                    "--force-webrtc-ip-handling-policy=disable_non_proxied_udp",
                    # The second lock behind _Page._request: nothing but this computer has a name or a way out.
                    "--host-resolver-rules=MAP * ~NOTFOUND , EXCLUDE localhost , EXCLUDE *.localhost , EXCLUDE 127.0.0.1 , EXCLUDE [::1]",
                    "--proxy-server=http://127.0.0.1:9", "--proxy-bypass-list=<-loopback>;localhost;*.localhost;127.0.0.1;[::1]", "about:blank"]
            env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LC_ALL", "TZ", "XDG_RUNTIME_DIR", "FONTCONFIG_FILE", "FONTCONFIG_PATH")}
            env["TMPDIR"] = self.profile
            self.pid = os.posix_spawn(exe, args, env, setpgroup=0, file_actions=[      # a group of its own, to stop all of it (setsid isn't in every Python)
                (os.POSIX_SPAWN_OPEN, 0, os.devnull, os.O_RDONLY, 0), (os.POSIX_SPAWN_OPEN, 1, os.devnull, os.O_WRONLY, 0), (os.POSIX_SPAWN_OPEN, 2, os.devnull, os.O_WRONLY, 0),
                (os.POSIX_SPAWN_DUP2, hi_r, 3), (os.POSIX_SPAWN_DUP2, hi_w, 4)])
            for fd in (r1, w2, hi_r, hi_w):
                os.close(fd)
                ours.remove(fd)
            self.to, self.frm = w1, r2
        except BaseException:
            for fd in ours:
                os.close(fd)
            self._gone()
            raise

    def _read(self, until: float) -> dict | None:
        """The next message, or None when `until` comes first."""
        while b"\0" not in self.buf:
            left = min(until, self.deadline) - time.monotonic()
            if left <= 0:
                if time.monotonic() >= self.deadline:
                    raise LookError(f"the page took too long (more than {MAX_S:.0f} s)")
                return None
            if select.select([self.frm], [], [], left)[0]:
                piece = os.read(self.frm, 1 << 20)
                if not piece:
                    raise LookError("the browser closed before there was a picture")
                self.buf += piece
        raw, self.buf = self.buf.split(b"\0", 1)
        return json.loads(raw)

    def send(self, method: str, params: dict | None = None, session: str = "") -> int:
        self.next += 1
        msg = {"id": self.next, "method": method, "params": params or {}} | ({"sessionId": session} if session else {})
        data = json.dumps(msg).encode() + b"\0"
        try:
            while data:
                data = data[os.write(self.to, data):]
        except OSError:
            raise LookError("the browser closed before there was a picture") from None
        return self.next

    def call(self, method: str, params: dict | None = None, session: str = "") -> dict:
        ident = self.send(method, params, session)
        while True:
            msg = self._read(self.deadline)
            if msg is None:
                raise LookError("the browser didn't answer")
            if msg.get("id") == ident:
                if "error" in msg:
                    raise LookError(str(msg["error"].get("message") or "the browser refused")[:200])
                return msg.get("result") or {}
            if "method" in msg and self.on:
                self.on(msg)

    def pump(self, seconds: float) -> None:
        """Handles what comes in for a while."""
        until = time.monotonic() + seconds
        while (msg := self._read(until)) is not None:
            if "method" in msg and self.on:
                self.on(msg)

    def _gone(self) -> None:
        if self.pid:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            try:
                os.waitpid(self.pid, 0)
            except ChildProcessError:
                pass
            self.pid = 0
        for _ in range(5):
            shutil.rmtree(self.profile, ignore_errors=True)
            if not os.path.exists(self.profile):
                break
            time.sleep(0.05)

    def close(self) -> None:
        for fd in (self.to, self.frm):
            try:
                os.close(fd)
            except OSError:
                pass
        self._gone()


_FIND = r"""(want => {
  const seen = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e); return r.width > 0 && r.height > 0 && s.visibility !== 'hidden' && s.display !== 'none'; };
  let el = null;
  try { el = [...document.querySelectorAll(want)].find(seen) || null; } catch {}
  if (!el) {
    const low = want.trim().toLowerCase(), words = e => (e.getAttribute('aria-label') || e.innerText || e.value || e.title || '').trim().toLowerCase();
    const all = [...document.querySelectorAll('button,a,[role=button],[role=tab],[role=menuitem],summary,label,input,select,textarea,h1,h2,h3,h4,li,td,span,p,div')].filter(seen);
    el = all.find(e => words(e) === low) || all.filter(e => words(e).includes(low)).sort((a, b) => words(a).length - words(b).length)[0] || null;
  }
  return el;
})"""

# What a glance at a small picture misses, measured.
_FACTS = r"""(() => {
  const d = document.documentElement, over = d.scrollWidth - innerWidth, out = [];
  if (over > 1) {
    const wide = [...document.body.querySelectorAll('*')].filter(e => { const r = e.getBoundingClientRect(); return r.right > innerWidth + 1 && r.width > 0 && !e.closest('svg'); }).slice(-1)[0];
    out.push(`the page is ${over}px wider than the screen` + (wide ? `, because of <${wide.tagName.toLowerCase()}${wide.id ? ' id=' + wide.id : ''}${typeof wide.className === 'string' && wide.className ? ' class="' + wide.className.slice(0, 60) + '"' : ''}>` : ''));
  }
  const gone = [...document.images].filter(i => i.complete && !i.naturalWidth && i.src && /^(data:|blob:|https?:\/\/(localhost|127\.0\.0\.1|\[::1\]|[\w-]+\.localhost)[:\/])/.test(i.src)).length;
  if (gone) out.push(`${gone} picture(s) on the page didn't load`);
  if (!document.body || (!document.body.innerText.trim() && !document.querySelector('canvas,svg,img,video,iframe'))) out.push('the page is empty');
  return {facts: out, title: document.title, height: d.scrollHeight};
})()"""


class _Page:
    def __init__(self, chrome: _Browser, root: Path | None, allow: Callable[[Path], bool], own: dict[str, tuple[str, bytes]]):
        self.c, self.root, self.allow, self.own = chrome, root, allow, own
        self.tops = [root] if root else []
        self.errors: list[str] = []
        self.outside: list[str] = []
        self.refused: list[str] = []
        self.open: set[str] = set()
        self.quiet_since = time.monotonic()
        self.loaded = False
        self.s = ""
        chrome.on = self._event
        target = chrome.call("Target.createTarget", {"url": "about:blank"})["targetId"]
        self.s = chrome.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
        chrome.call("Browser.setDownloadBehavior", {"behavior": "deny"})
        for domain in ("Page", "Runtime", "Log", "Network"):
            self.call(f"{domain}.enable")
        self.call("Network.setBypassServiceWorker", {"bypass": True})
        self.call("Fetch.enable", {"patterns": [{"urlPattern": "*"}]})

    def call(self, method: str, params: dict | None = None) -> dict:
        return self.c.call(method, params, self.s)

    def js(self, expression: str):
        got = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True, "awaitPromise": True, "userGesture": True})
        if "exceptionDetails" in got:
            raise LookError("the page's own code failed while it was looked at")
        return (got.get("result") or {}).get("value")

    def _say(self, where: list[str], text: str) -> None:
        text = " ".join(str(text).split())[:300]
        if text and text not in where and len(where) < 12:
            where.append(text)

    def _event(self, msg: dict) -> None:
        if not self.s or msg.get("sessionId") != self.s:
            return
        kind, p = msg["method"], msg.get("params") or {}
        if kind == "Fetch.requestPaused":
            self._request(p)
        elif kind == "Network.requestWillBeSent":
            if (p.get("type") or "") not in ("EventSource", "WebSocket", "Ping"):
                self.open.add(p.get("requestId", ""))
        elif kind in ("Network.loadingFinished", "Network.loadingFailed"):
            self.open.discard(p.get("requestId", ""))
            self.quiet_since = time.monotonic()
        elif kind == "Page.loadEventFired":
            self.loaded = True
            self.quiet_since = time.monotonic()
        elif kind == "Page.javascriptDialogOpening":
            self._say(self.errors, f"the page opened a box saying: {p.get('message', '')}")
            self.c.send("Page.handleJavaScriptDialog", {"accept": False}, self.s)
        elif kind == "Runtime.exceptionThrown":
            d = p.get("exceptionDetails") or {}
            words = (d.get("exception") or {}).get("description") or d.get("text") or "error"
            line = f" (line {d['lineNumber'] + 1} of {d['url'].split('?')[0].rsplit('/', 1)[-1]})" if d.get("url") and isinstance(d.get("lineNumber"), int) else ""
            self._say(self.errors, words.split("\n    at ")[0] + line)
        elif kind == "Runtime.consoleAPICalled" and p.get("type") == "error":
            self._say(self.errors, " ".join(str(a.get("value", a.get("description", ""))) for a in p.get("args") or []))
        elif kind == "Log.entryAdded":
            e = p.get("entry") or {}
            if e.get("level") == "error" and "ERR_BLOCKED_BY_CLIENT" not in str(e.get("text")) and not str(e.get("url")).endswith("/favicon.ico"):
                self._say(self.errors, f"{e.get('text', '')} {e.get('url', '')}")

    def _request(self, p: dict) -> None:
        ident, url = p["requestId"], (p.get("request") or {}).get("url", "")
        method = str((p.get("request") or {}).get("method") or "GET").upper()
        parts = urllib.parse.urlsplit(url)
        if parts.hostname == HOST:
            code, mime, body = self._file(urllib.parse.unquote(parts.path))
            self.c.send("Fetch.fulfillRequest", {"requestId": ident, "responseCode": code, "body": base64.b64encode(body).decode(),
                                                 "responseHeaders": [{"name": "Content-Type", "value": mime}, {"name": "Cache-Control", "value": "no-store"}]}, self.s)
        elif parts.scheme in ("data", "blob", "about"):
            self.c.send("Fetch.continueRequest", {"requestId": ident}, self.s)
        elif parts.scheme in ("http", "https") and is_here(parts.hostname):
            # A looked-at page may load a local preview, but only read-only methods and never a known local service.
            try:
                port = parts.port or (443 if parts.scheme == "https" else 80)
            except ValueError:
                port = 0
            if method not in ("GET", "HEAD", "OPTIONS") or port in BLOCKED_PORTS:
                self._say(self.refused, f"{method} {parts.hostname}:{port}{parts.path or '/'}")
                self.c.send("Fetch.failRequest", {"requestId": ident, "errorReason": "BlockedByClient"}, self.s)
            else:
                self.c.send("Fetch.continueRequest", {"requestId": ident}, self.s)
        elif parts.scheme in ("ws", "wss") and is_here(parts.hostname):
            self._say(self.refused, f"WebSocket {parts.hostname}:{parts.port or ''}")
            self.c.send("Fetch.failRequest", {"requestId": ident, "errorReason": "BlockedByClient"}, self.s)
        else:
            self._say(self.outside, parts.hostname or parts.scheme)
            self.c.send("Fetch.failRequest", {"requestId": ident, "errorReason": "BlockedByClient"}, self.s)

    def _file(self, path: str) -> tuple[int, str, bytes]:
        if path in self.own:
            return 200, *self.own[path]
        if path == "/favicon.ico" and not (self.root and (self.root / "favicon.ico").is_file()):
            return 204, "image/x-icon", b""             # every page asks for one; not having it is no fault
        if self.root is None:
            return 404, "text/plain", b""
        # "/style.css" means the site's own top folder, which may be any folder between the project's and the page's.
        for folder in self.tops:
            asked = Path(os.path.normpath(folder / path.lstrip("/")))
            real = Path(os.path.realpath(asked))
            if real.exists():
                break
        if real.is_dir():
            asked, real = asked / "index.html", Path(os.path.realpath(real / "index.html"))
        if self.root not in real.parents or not self.allow(asked) or not self.allow(real):
            self._say(self.refused, path)
            return 403, "text/plain", b""
        try:
            if not real.is_file() or real.stat().st_size > MAX_FILE:
                raise OSError
            body = real.read_bytes()
        except OSError:
            return 404, "text/plain", b"not found"
        mime = {".js": "text/javascript", ".mjs": "text/javascript", ".wasm": "application/wasm", ".svg": "image/svg+xml", ".woff2": "font/woff2"}.get(real.suffix.lower()) \
            or mimetypes.guess_type(real.name)[0] or "application/octet-stream"
        return 200, mime + ("; charset=utf-8" if mime.startswith("text/") else ""), body

    def settle(self, still: float = 0.4, most: float = 6.0) -> None:
        """Until nothing has loaded for a moment. A page that never stops (a live feed) is taken as it is."""
        until = time.monotonic() + most
        while time.monotonic() < until and (self.open or time.monotonic() - self.quiet_since < still):
            self.c.pump(0.1)

    def go(self, url: str) -> None:
        got = self.call("Page.navigate", {"url": url})
        if got.get("errorText"):
            raise LookError(f"nothing answers at {url} ({got['errorText'].removeprefix('net::')}). Is its server running?")
        until = time.monotonic() + 8
        while not self.loaded and time.monotonic() < until:
            self.c.pump(0.1)
        self.settle()
        self.js("document.fonts ? document.fonts.ready.then(() => true) : true")


def _shoot(url: str, *, size: tuple[int, int, float, bool], root: Path | None = None, allow: Callable[[Path], bool] = lambda p: True, own: dict | None = None,
           element: str = "", click: str = "", dark: bool | None = None, full: bool = False, wait: float = 0.0) -> dict:
    width, height, ratio, touch = size
    chrome = _Browser(time.monotonic() + MAX_S)
    try:
        page = _Page(chrome, root, allow, own or {})
        if root and (at := urllib.parse.unquote(urllib.parse.urlsplit(url).path)) != "/__look":
            page.tops = [root / p for p in Path(at.lstrip("/")).parents if str(p) != "."] + [root]          # the nearest first
        page.call("Emulation.setDeviceMetricsOverride", {"width": width, "height": height, "deviceScaleFactor": ratio, "mobile": touch})
        if touch:
            page.call("Emulation.setTouchEmulationEnabled", {"enabled": True})
        if dark is not None:
            page.call("Emulation.setEmulatedMedia", {"features": [{"name": "prefers-color-scheme", "value": "dark" if dark else "light"}]})
        page.go(url)
        for step in [s.strip() for s in str(click or "").split(";") if s.strip()][:8]:
            if not page.js(f"(el => {{ if (!el) return false; el.scrollIntoView({{block: 'center'}}); el.click(); if (el.focus) el.focus(); return true; }})({_FIND}({json.dumps(step)}))"):
                raise LookError(f"there is nothing to click called {step!r} on the page (a CSS selector, or the words on it)")
            page.quiet_since = time.monotonic()
            page.settle()
        if wait > 0:
            chrome.pump(min(float(wait), 10.0))
        facts = page.js(_FACTS) or {}
        params: dict = {"format": "png"}
        if element:
            page.js(f"(el => el && el.scrollIntoView({{block: 'center'}}))({_FIND}({json.dumps(element)}))")
            chrome.pump(0.15)
            box = page.js(f"(el => {{ if (!el) return null; const r = el.getBoundingClientRect(); return [r.left + scrollX, r.top + scrollY, r.width, r.height]; }})({_FIND}({json.dumps(element)}))")
            if not box:
                raise LookError(f"there is no {element!r} to see on the page (a CSS selector, or the words in it)")
            x, y, w, h = max(0, box[0] - 8), max(0, box[1] - 8), box[2] + 16, min(box[3] + 16, MAX_TALL)
            params |= {"captureBeyondViewport": True, "clip": {"x": x, "y": y, "width": w, "height": h, "scale": 2 if ratio == 1 and w < 700 else 1}}
            width, height = round(w), round(h)
        elif full:
            tall = min(max(int(facts.get("height") or height), height), MAX_TALL)
            params |= {"captureBeyondViewport": True, "clip": {"x": 0, "y": 0, "width": width, "height": tall, "scale": 1}}
            height = tall
        png = base64.b64decode(page.call("Page.captureScreenshot", params)["data"])
        chrome.pump(0.05)
        return {"png": png, "part": bool(element), "title": str(facts.get("title") or "")[:120], "width": width, "height": height, "tall": int(facts.get("height") or 0),
                "facts": facts.get("facts") or [], "errors": page.errors, "outside": page.outside, "refused": page.refused}
    finally:
        chrome.close()


def page(target: str, *, root: Path | None = None, allow: Callable[[Path], bool] = lambda p: True, size: str = "desktop", element: str = "", click: str = "",
         dark: bool | None = None, full: bool = False, wait: float = 0.0) -> dict:
    """A look at `target`: a page on localhost, or an .html or .svg file. `root`: the project the file belongs to (its own folder if it is outside of it).
    `allow` is asked about every file the page wants. The answer has the picture ("png") and what went wrong on the page."""
    dims = size_of(size)
    rest = {"size": dims, "element": element, "click": click, "dark": dark, "full": full, "wait": wait}
    if url := address(target):
        return _shoot(url, **rest)
    raw = str(target or "").strip()
    raw = urllib.parse.unquote(urllib.parse.urlsplit(raw).path) if raw.lower().startswith("file://") else raw
    file = Path(raw).expanduser()
    file = Path(os.path.normpath(file if file.is_absolute() else (root or Path.cwd()) / file))
    if file.is_dir():
        file = file / "index.html"
    if not file.is_file():
        raise LookError(f"there is no file {raw!r} here, and it isn't an address on this computer")
    if file.suffix.lower() in PICTURE_ENDINGS:
        raise LookError("that is a picture already; look at it with view_image")
    if file.suffix.lower() not in PAGE_ENDINGS:
        raise LookError("only pages (.html), drawings (.svg) and addresses on this computer (localhost:5173) can be looked at")
    real = Path(os.path.realpath(file))
    if not allow(file) or not allow(real):
        raise LookError("that file is in a private place or looks like it holds secrets")
    base = Path(os.path.realpath(root)) if root else real.parent
    if base not in real.parents:
        base = real.parent
    at = "/" + urllib.parse.quote(real.relative_to(base).as_posix())
    if real.suffix.lower() == ".svg":
        shade = "#17181c" if dark else "#ffffff"
        own = {"/__look": ("text/html; charset=utf-8", f'<!doctype html><title>{html_mod.escape(real.name)}</title><style>html,body{{margin:0;height:100%;background:{shade}}}body{{display:grid;place-items:center}}'
                           f'img{{max-width:92vw;max-height:92vh;min-width:min(40vw,320px)}}</style><img src="{html_mod.escape(at)}">'.encode())}
        return _shoot(f"http://{HOST}/__look", root=base, allow=allow, own=own, **rest)
    return _shoot(f"http://{HOST}{at}", root=base, allow=allow, **rest)


# ---------------------------------------------------------------------------
# A terminal program: run in a tmux of its own, its screen drawn as a picture
# ---------------------------------------------------------------------------

_BASE16 = "#1b1d23 #f07178 #9ece6a #e6b455 #7aa2f7 #c099ff #6fd3d8 #c8ccd8 #5a6072 #ff8f96 #b9f27c #ffd479 #9dbcff #d8b9ff #9bf0f3 #ffffff".split()
_BG, _FG = "#101116", "#d7dae3"
_KEYS = {k.lower(): k for k in ("Enter Escape Tab BTab Space BSpace Up Down Left Right Home End PPage NPage DC IC".split() + [f"F{n}" for n in range(1, 13)])}
_KEYS |= {"esc": "Escape", "return": "Enter", "pageup": "PPage", "pagedown": "NPage", "delete": "DC", "backspace": "BSpace", "shift+tab": "BTab"}


def _colour256(n: int) -> str:
    if n < 16:
        return _BASE16[n]
    if n < 232:
        n -= 16
        return "#" + "".join(f"{0 if v == 0 else 55 + 40 * v:02x}" for v in (n // 36, n // 6 % 6, n % 6))
    return "#" + f"{8 + 10 * (n - 232):02x}" * 3


def ansi_html(text: str) -> str:
    """A captured terminal screen as HTML spans. Only colours and weights; every other sequence is dropped."""
    out, st = [], {}
    text = re.sub(r"\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)", "", text)
    for piece in re.split(r"(\x1b\[[0-9;:]*m)", text):
        if not piece.startswith("\x1b["):
            piece = re.sub(r"\x1b(?:\[[0-?]*[ -/]*[@-~]|[ -/]*[0-~])|[\x00-\x08\x0b-\x1f\x7f]", "", piece)
            if piece:
                fg, bg = st.get("fg"), st.get("bg")
                if st.get("rev"):
                    fg, bg = bg or _BG, fg or _FG
                css = (f"color:{fg};" if fg else "") + (f"background:{bg};" if bg else "") + ("font-weight:700;" if st.get("bold") else "") + ("opacity:.6;" if st.get("dim") else "") \
                    + ("font-style:italic;" if st.get("it") else "") + (f"text-decoration:{'underline ' if st.get('ul') else ''}{'line-through' if st.get('st') else ''};" if st.get("ul") or st.get("st") else "")
                out.append(f'<span style="{css}">{html_mod.escape(piece)}</span>' if css else html_mod.escape(piece))
            continue
        codes = [int(c or 0) for c in piece[2:-1].replace(":", ";").split(";")]
        i = 0
        while i < len(codes):
            c = codes[i]
            if c == 0:
                st = {}
            elif c in (38, 48):
                key = "fg" if c == 38 else "bg"
                if codes[i + 1:i + 2] == [5] and i + 2 < len(codes):
                    st[key], i = _colour256(min(codes[i + 2], 255)), i + 2
                elif codes[i + 1:i + 2] == [2] and i + 4 < len(codes):
                    st[key], i = "#" + "".join(f"{min(v, 255):02x}" for v in codes[i + 2:i + 5]), i + 4
            elif 30 <= c <= 37 or 90 <= c <= 97:
                st["fg"] = _BASE16[c - 30 if c < 40 else c - 82]
            elif 40 <= c <= 47 or 100 <= c <= 107:
                st["bg"] = _BASE16[c - 40 if c < 50 else c - 92]
            elif c in (39, 49):
                st.pop("fg" if c == 39 else "bg", None)
            elif c == 22:
                st.pop("bold", None)
                st.pop("dim", None)
            elif c in (1, 2, 3, 4, 7, 9):
                st[{1: "bold", 2: "dim", 3: "it", 4: "ul", 7: "rev", 9: "st"}[c]] = True
            elif c in (23, 24, 27, 29):
                st.pop({23: "it", 24: "ul", 27: "rev", 29: "st"}[c], None)
            i += 1
    return "".join(out)


def _is_over(pid: str) -> bool:
    """Has this program ended, whether or not the terminal has noticed? One that crashed has, too, while the system still writes its crash report:
    that takes seconds on a small computer, and until then it looks asleep."""
    try:
        said = Path(f"/proc/{int(pid)}/status").read_text(errors="replace")
        return re.search(r"^State:\s+[ZX]|^CoreDumping:\s+1", said, re.M) is not None
    except ValueError:
        return False
    except OSError:
        return True


def _signal_name(number: str) -> str:
    try:
        return signal.Signals(int(number)).name
    except ValueError:
        return f"signal {number}"


def terminal(command: str, *, cwd: str | Path = ".", cols: int = 100, rows: int = 30, keys: str = "", wait: float = 0.0, env: dict | None = None, wrap: Callable[[str], str] | None = None, ready: str = "", longest: float = MAX_S) -> dict:
    """Runs `command` in a terminal nobody sees, presses `keys` (comma-separated: "Down, Enter, hello"), and draws what is on its screen.
    The program is stopped afterwards. The answer has the picture ("png") and the screen as plain text ("text").
    wrap(private folder): the line to start instead, for a command that belongs in the sandbox (sandbox.py).
    ready: what the screen shows once the program listens; nothing is typed before that. longest: seconds for all of it."""
    if not str(command or "").strip():
        raise LookError("which program?")
    exe = shutil.which("tmux")
    if not exe:
        raise LookError("looking at a terminal program needs tmux on this computer")
    cols, rows = max(20, min(int(cols or 100), 240)), max(5, min(int(rows or 30), 80))
    folder = _folder("cerys-term-")
    end = time.monotonic() + longest - 8
    base = [exe, "-S", f"{folder}/s", "-f", f"{folder}/conf"]
    clean = {k: v for k, v in (env if env is not None else os.environ).items() if k not in ("TMUX", "TMUX_PANE", "NO_COLOR")} | {"TERM": "xterm-256color", "COLORTERM": "truecolor"}

    def tmux(*args: str) -> str:
        r = subprocess.run([*base, *args], capture_output=True, text=True, errors="replace", timeout=8, env=clean, cwd=str(cwd), stdin=subprocess.DEVNULL)
        if r.returncode:
            raise LookError("the terminal closed before there was a picture: " + (r.stderr.strip()[:200] or "no reason given"))
        return r.stdout

    def still(least: float) -> None:
        last, since, start = None, time.monotonic(), time.monotonic()
        while time.monotonic() < end:
            now = tmux("capture-pane", "-e", "-p", "-t", "0")
            if now != last:
                last, since = now, time.monotonic()
            dead = tmux("display-message", "-p", "-t", "0", "#{pane_dead}").strip() == "1"
            if dead or (time.monotonic() - since > 0.6 and time.monotonic() - start > least and now.strip()):
                return
            time.sleep(0.08)

    try:
        Path(folder, "conf").write_text("set -g status off\nset -g remain-on-exit on\nset -g remain-on-exit-format ''\nset -g default-shell /bin/sh\nset -g default-terminal tmux-256color\nset -s escape-time 0\nset -g history-limit 2000\n"
                                        "set -g exit-empty on\nset -g allow-passthrough off\nset -s set-clipboard off\n", encoding="utf-8")
        tmux("new-session", "-d", "-x", str(cols), "-y", str(rows), "-c", str(Path(cwd).resolve()), wrap(folder) if wrap else command)
        still(0.8)
        while ready and time.monotonic() < end and ready not in tmux("capture-pane", "-p", "-t", "0"):
            time.sleep(0.1)
        for key in [k.strip() for k in str(keys or "").split(",") if k.strip()][:30]:
            low = key.lower()
            name = _KEYS.get(low) or (f"C-{low[5:]}" if re.fullmatch(r"ctrl\+[a-z]", low) else f"M-{low[4:]}" if re.fullmatch(r"alt\+[a-z]", low) else "")
            tmux("send-keys", "-t", "0", name) if name else tmux("send-keys", "-t", "0", "-l", key)
            still(0.15)
        if wait > 0:
            time.sleep(min(float(wait), max(0.0, end - time.monotonic())))
        patience = min(end, time.monotonic() + 5)                     # on a busy computer tmux learns of the end, and then of the exit code, a while later
        while True:
            dead, code, killed, whole, pid, server = (tmux("display-message", "-p", "-t", "0", "#{pane_dead}|#{pane_dead_status}|#{pane_dead_signal}|#{alternate_on}|#{pane_pid}|#{pid}").strip() + "|||||").split("|")[:6]
            if code or killed or time.monotonic() > patience or (dead != "1" and not _is_over(pid)):
                break
            if server.isdigit() and int(server) > 1:                 # tmux 3.4 (Ubuntu 24.04) misses the end of a program now and then, and never asks how it ended until it is told once more
                with contextlib.suppress(OSError):
                    os.kill(int(server), signal.SIGCHLD)
            time.sleep(0.05)
        reach = [] if whole == "1" else ["-S", "-90"]               # an ordinary program: also what has scrolled by
        screen = tmux("capture-pane", "-e", "-N", "-p", *reach, "-t", "0").rstrip("\n")
        plain = tmux("capture-pane", "-p", *reach, "-t", "0").rstrip()
    except subprocess.TimeoutExpired:
        raise LookError("the terminal didn't answer") from None
    finally:
        subprocess.run([*base, "kill-server"], capture_output=True, env=clean, check=False)
        shutil.rmtree(folder, ignore_errors=True)
    if whole != "1":
        screen = re.sub(r"(?:\n(?:\x1b\[[0-9;:]*m|\s)*)+$", "", screen)
    lines = max(3, screen.count("\n") + 1)
    doc = (f"<!doctype html><meta charset=utf-8><style>html,body{{margin:0;background:{_BG}}}pre{{margin:0;padding:14px 16px;display:inline-block;min-width:{cols}ch;color:{_FG};"
           f"font:14px/18px 'JetBrains Mono','JetBrainsMono Nerd Font','Fira Code','DejaVu Sans Mono','Noto Sans Mono',monospace;font-variant-ligatures:none;white-space:pre}}</style><pre>{ansi_html(screen)}</pre>")
    shot = _shoot(f"http://{HOST}/__look", own={"/__look": ("text/html; charset=utf-8", doc.encode())}, element="pre",
                  size=(int(cols * 8.6) + 60, lines * 18 + 60, 1, False))
    return {"png": shot["png"], "text": plain, "ended": dead == "1", "code": code if dead == "1" else "", "signal": killed if dead == "1" else "", "cols": cols, "rows": lines, "width": shot["width"], "height": shot["height"]}


def words(shot: dict, name: str) -> str:
    """What she reads beside the picture."""
    name = name if len(name) <= 90 else name[:89] + "…"
    if "text" in shot:
        said = f"Looked at {name} in a terminal ({shot['cols']}x{shot['rows']})."
        if not shot["ended"]:
            return said + " It was still running and has been stopped."
        if shot["signal"]:
            return said + f" It crashed or was killed ({_signal_name(shot['signal'])})."
        return said + (f" It has ended (exit code {shot['code']})." if shot["code"] else " It has ended; its exit code isn't known.")
    said = [f"Looked at {name}: {shot['width']}x{shot['height']}" + (f", titled {shot['title']!r}" if shot["title"] else "") + "."]
    if shot["tall"] > shot["height"] + 40 and not shot["part"]:
        said.append(f"The page goes on below ({shot['tall']}px in all): full=true or element='...' shows more.")
    if shot["facts"]:
        said.append("Measured: " + "; ".join(shot["facts"]) + ".")
    if shot["errors"]:
        said.append("Errors on the page:\n" + "\n".join(f"- {e}" for e in shot["errors"]))
    if shot["outside"]:
        said.append(f"Not loaded, because looking never goes online: {', '.join(shot['outside'])}. In their browser they load, so don't fix that.")
    if shot["refused"]:
        said.append(f"Not shown, because it is private or outside the project: {', '.join(shot['refused'])}.")
    return "\n".join(said)


def main() -> int:
    import argparse
    ap = argparse.ArgumentParser(description="A picture of a page on this computer, or of a terminal program.")
    ap.add_argument("target", nargs="?", default="")
    ap.add_argument("--terminal", default="", metavar="COMMAND")
    ap.add_argument("--keys", default="")
    ap.add_argument("--size", default="desktop")
    ap.add_argument("--element", default="")
    ap.add_argument("--click", default="")
    ap.add_argument("--dark", action="store_true", default=None)
    ap.add_argument("--full", action="store_true")
    ap.add_argument("--wait", type=float, default=0)
    ap.add_argument("-o", "--out", default="look.png")
    a = ap.parse_args()
    try:
        shot = terminal(a.terminal, keys=a.keys, wait=a.wait) if a.terminal else page(a.target, size=a.size, element=a.element, click=a.click, dark=a.dark, full=a.full, wait=a.wait)
    except LookError as e:
        print(f"No picture: {e}", file=sys.stderr)
        return 1
    fd = os.open(a.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(shot["png"])
    print(words(shot, a.terminal or a.target) + f"\n{a.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
