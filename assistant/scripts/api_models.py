"""API models: a model the owner added by its address and key (Cerys Desktop's Settings).

This is the only thing here that can send her conversations off this computer, so the rules live in one file that her engine
scripts, the desk, the brain and Cerys Desktop all load:

- Nothing exists until the owner adds one, and none is ever used because something else failed.
- An address is HTTPS, or a program on this computer. Redirects are refused, so the key can't follow one to another host.
- A key is its own 0600 file in a 0700 folder (~/.config/cerys/api-keys). It is never in a list, an error or a log. It
  is not sealed with Cerys Desktop's encryption: the phone has to work while Cerys Desktop is locked, as with her engine's own key.
- `remote(entry)`: everything counts as leaving this computer, except an address on this computer which the owner said runs
  the model itself. A home network address is remote. A local program could pass things on, and nothing here can tell.
- Every request to another computer gets a row in Cerys Desktop's network log: where, when, how much; never what.
- A model that a program on this computer runs for her (`runner`: Ollama or llama.cpp; scripts/local_models.py) is an entry too, so
  there is one way to talk to a model. It always has an address on this computer, is never remote, and is made by one click.

Which model is active is ~/.config/cerys/active.json; without a sound one, or without its entry or key, it is the model
in engine.json, on this computer. Standard library only.
"""
from __future__ import annotations

import http.client
import importlib
import ipaddress
import json
import os
import re
import socket
import sys
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

MAX_MODELS = 12
MAX_LOCAL = 12                      # entries of the runners on this computer; the oldest one that isn't used goes
RUNNERS = ("ollama", "llamacpp")
MAX_REPLY = 8 << 20                 # bytes of one answer that isn't streamed; a stream may be MAX_STREAM long
MAX_STREAM = 32 << 20
CONTEXT = 65536                     # until the owner says otherwise
_ID = re.compile(r"^api-[a-z0-9-]{1,40}$")
_TEXT = re.compile(r"^[^\x00-\x1f\x7f]+$")


class ApiError(Exception):
    """Safe to show: never holds a key or what was sent."""


# ---------- places ----------

def conf_dir() -> Path:
    return Path(os.environ.get("CERYS_CONFIG_DIR") or Path.home() / ".config" / "cerys")


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(text)
    os.replace(tmp, path)


def _read(path: Path, limit: int = 262144) -> str:
    if path.is_symlink() or path.stat().st_size > limit:
        raise OSError("not a plain small file")
    return path.read_text(encoding="utf-8")


def _key_file(ident: str) -> Path:
    if not _ID.match(ident):
        raise ApiError("unknown API model")
    return conf_dir() / "api-keys" / f"{ident}.key"


# ---------- addresses ----------

def loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def clean_address(raw: object) -> str:
    """'https://api.example.com/v1/' -> 'https://api.example.com/v1'; ApiError says what is wrong."""
    text = str(raw or "").strip()
    try:
        u = urlsplit(text)
        host, port = (u.hostname or "").lower(), u.port
    except ValueError:
        raise ApiError("that isn't a web address") from None
    if not text or len(text) > 500 or not _TEXT.match(text) or " " in text or not host or u.scheme not in ("http", "https"):
        raise ApiError("write the whole address, like https://api.example.com/v1")
    if u.username or u.password or "@" in u.netloc:
        raise ApiError("leave the name and password out of the address; the key has its own field")
    if u.query or u.fragment:
        raise ApiError("leave out everything after ? or #")
    if u.scheme == "http" and not loopback(host):
        raise ApiError("the address must start with https://; without it, anyone on the way could read along")
    path = re.sub(r"/(chat/completions|models)$", "", u.path.rstrip("/"))
    netloc = f"[{host}]" if ":" in host else host
    return f"{u.scheme}://{netloc}{f':{port}' if port else ''}{path}"


def host_of(entry: dict) -> str:
    return urlsplit(str(entry.get("base_url") or "")).hostname or ""


def remote(entry: dict | None) -> bool:
    """Whether using this model sends things off this computer."""
    if entry is None:
        return False
    base = entry.get("base_url")
    return not (isinstance(base, str) and loopback(host_of(entry)) and entry.get("on_this_computer") is True)


# ---------- the list ----------

def _clean(row: object) -> dict | None:
    if not isinstance(row, dict) or not isinstance(row.get("id"), str) or not _ID.match(row["id"]):
        return None
    try:
        base = clean_address(row.get("base_url"))
    except ApiError:
        return None
    title, model = row.get("title"), row.get("model")
    if not all(isinstance(x, str) and 0 < len(x) <= 200 and _TEXT.match(x) for x in (title, model)):
        return None
    context, size, ref = row.get("context"), row.get("size_bytes"), row.get("ref")
    here = row.get("on_this_computer") is True and loopback(urlsplit(base).hostname or "")
    runner = row.get("runner") if row.get("runner") in RUNNERS else ""
    if runner and not (here and isinstance(ref, str) and 0 < len(ref) <= 4096 and _TEXT.match(ref)):
        return None
    return {"id": row["id"], "title": title[:60], "base_url": base, "model": model,
            "context": context if type(context) is int and 4096 <= context <= 4_000_000 else CONTEXT,
            "tools": row.get("tools") is True, "pictures": row.get("pictures") is True, "usage": row.get("usage") is True,
            "on_this_computer": here,
            # `runner` has it: `ref` is its name there, or its file. `prompted`: no tool calls of its own, but it follows the written ones.
            "runner": runner, "ref": ref if runner else "", "prompted": row.get("prompted") is True, "thinking": row.get("thinking") is True,
            "size_bytes": size if type(size) is int and size > 0 else 0,
            "read_tps": speed if type(speed := row.get("read_tps")) in (int, float) and 0 < speed < 1e7 else None}      # scripts/reading.py


def models() -> list[dict]:
    try:
        rows = json.loads(_read(conf_dir() / "api-models.json"))["models"]
        return [r for r in map(_clean, rows[:MAX_MODELS + MAX_LOCAL]) if r]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def get(ident: str) -> dict | None:
    return next((m for m in models() if m["id"] == ident), None)


def _save(rows: list[dict]) -> None:
    _write(conf_dir() / "api-models.json", json.dumps({"version": 1, "models": rows}, indent=1) + "\n")


def clean_key(raw: object) -> str:
    key = str(raw or "").strip()
    if len(key) > 4096 or not re.fullmatch(r"[\x21-\x7e]*", key):
        raise ApiError("that key has a space or a character that keys don't have")
    return key


def key(ident: str) -> str:
    try:
        return clean_key(_read(_key_file(ident), 8192))
    except (OSError, UnicodeError):
        return ""


def key_set(ident: str) -> bool:
    return bool(key(ident))


def set_key(ident: str, raw: object) -> None:
    if get(ident) is None:
        raise ApiError("that API model isn't on the list")
    value = clean_key(raw)
    if value:
        _write(_key_file(ident), value + "\n")
    else:
        _key_file(ident).unlink(missing_ok=True)


def add(title: object, base_url: object, model: object, raw_key: object, *, context: object = None, tools: bool = False,
        pictures: bool = False, usage: bool = False, on_this_computer: bool = False) -> dict:
    rows = models()
    if sum(not r["runner"] for r in rows) >= MAX_MODELS:
        raise ApiError(f"{MAX_MODELS} API models is the most")
    base, secret = clean_address(base_url), clean_key(raw_key)
    title = " ".join(str(title or model or "").split())[:60]
    if context is not None and (type(context) is not int or not 4096 <= context <= 4_000_000):
        raise ApiError("the context size is a number of tokens, from 4096")
    if on_this_computer and not loopback(urlsplit(base).hostname or ""):
        raise ApiError("that address isn't on this computer")
    stem = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:30].strip("-") or "model"
    ident, n = f"api-{stem}", 2
    while any(r["id"] == ident for r in rows):
        ident, n = f"api-{stem}-{n}", n + 1
    row = _clean({"id": ident, "title": title, "base_url": base, "model": str(model or "").strip(), "context": context,
                  "tools": tools, "pictures": pictures, "usage": usage, "on_this_computer": on_this_computer})
    if row is None:
        raise ApiError("a name and a model are needed")
    if secret:
        _write(_key_file(ident), secret + "\n")         # first, so a listed model always has the key it was tested with
    _save([*rows, row])
    return row


def put_local(row: dict, raw_key: object = "", keep: tuple[str, ...] = ()) -> tuple[dict, list[dict]]:
    """Add or renew the entry of a model that a runner on this computer has. Returns it, and the entries that had to make room: never
    one in `keep` (her slots), nor the one she uses."""
    entry = _clean({**row, "on_this_computer": True})
    if entry is None or not entry["runner"]:
        raise ApiError("that model can't be added")
    others = [m for m in models() if m["id"] != entry["id"]]
    spare = [m for m in others if m["runner"] and m["id"] not in keep and m["id"] != _active_id()]
    gone = spare[:max(0, sum(bool(m["runner"]) for m in others) + 1 - MAX_LOCAL)]
    secret = clean_key(raw_key)
    if secret:
        _write(_key_file(entry["id"]), secret + "\n")
    else:
        _key_file(entry["id"]).unlink(missing_ok=True)
    _save([*(m for m in others if m not in gone), entry])
    for m in gone:
        _key_file(m["id"]).unlink(missing_ok=True)
    return entry, gone


def remove(ident: str) -> None:
    """Forget the model and its key. If she was using it, she is back on the model on this computer at once."""
    if _active_id() == ident:
        set_active(None)
    elif _record().get("previous") == ident:
        set_active(_active_id())
    _save([m for m in models() if m["id"] != ident])
    _key_file(ident).unlink(missing_ok=True)


# ---------- which one is active ----------

def _record() -> dict:
    try:
        data = json.loads(_read(conf_dir() / "active.json"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _active_id() -> str | None:
    data = _record()
    return data.get("name") if data.get("kind") == "api" and isinstance(data.get("name"), str) else None


def active() -> dict | None:
    """The API model she uses now, or None: then it is the one on this computer. Any doubt means None."""
    ident = _active_id()
    return get(ident) if ident else None


def set_active(ident: str | None, previous: str | None = None) -> None:
    path = conf_dir() / "active.json"
    if ident is None and previous is None:
        path.unlink(missing_ok=True)
    else:
        _write(path, json.dumps({"version": 1, "kind": "api" if ident else "strata", "name": ident, "previous": previous}) + "\n")


def previous() -> str | None:
    """The entry she used just before the model in use now, for undo. None: it was her engine's, or there was none."""
    ident = _record().get("previous")
    return ident if isinstance(ident, str) and ident != _active_id() and get(ident) else None


def consent(entry: dict) -> str:
    """What the owner agrees to each time such a model is made active."""
    if not remote(entry):
        return ""
    return (f"{entry['title']} runs at {host_of(entry)}, not on this computer. While it is active, everything you say to Cerys in "
            "Cerys Desktop and on your phone is sent there, together with her instructions, what she remembers about you, and "
            "everything her tools read for it. The Planner stays closed to it. A new conversation starts, so nothing you "
            "said before is sent.")


# ---------- requests ----------

def headers(entry: dict) -> dict:
    secret = key(entry["id"])
    return {"Authorization": f"Bearer {secret}"} if secret else {}


def redact(text: object, *secrets: str) -> str:
    """A server's own words, without a key in them, on one short line."""
    out = str(text or "")
    for s in secrets:
        if s:
            out = out.replace(s, "[key]")
    out = re.sub(r"\b(sk|pk|key|gsk|xai)-[A-Za-z0-9_*.-]{6,}", "[key]", out)
    return " ".join(out.split())[:200]


def explain(status: int, body: object, *secrets: str) -> str:
    """An HTTP error in plain words. For a refused key the server's text is left out: it often repeats part of the key."""
    if status in (401, 403):
        return "it refused the key"
    if status in (301, 302, 303, 307, 308):
        return "it wants to send this somewhere else, which Cerys Desktop doesn't follow; use the final address"
    known = {404: "there is nothing at that address, or no such model", 429: "it says there were too many requests, or no credit left"}
    message = ""
    if isinstance(body, (bytes, str)):
        try:
            data = json.loads(body)
            err = data.get("error") if isinstance(data, dict) else None
            message = err.get("message") if isinstance(err, dict) else err if isinstance(err, str) else ""
        except (ValueError, AttributeError):
            message = ""
    detail = redact(message, *secrets)
    return known.get(status, f"it answered with an error ({status})") + (f": {detail}" if detail else "")


def log(entry: dict, sent: int, ok: bool, purpose: str = "cerys.llm.api") -> None:
    """One row in Cerys Desktop's network log. Never fails a request, and holds no text."""
    try:
        root = str(Path(os.environ.get("CERYS_APP_ROOT") or Path(__file__).resolve().parents[2]))
        if root not in sys.path:
            sys.path.append(root)
        egress = importlib.import_module("shared.egress")
        where = egress.destination_from_url(entry["base_url"])
        if not egress.is_loopback(where):
            egress.try_record(destination=where, purpose=purpose, data_class="private", bytes_sent=sent,
                              outcome="ok" if ok else "error", actor="cerys")
    except Exception:  # noqa: BLE001 - instrumentation
        pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def call(base: str, path: str, secret: str, body: dict | None = None, timeout: float = 30, purpose: str = "cerys.llm.api.test") -> dict:
    """One small request, for the Test button. Returns the JSON, or for a stream {"events": [...]}."""
    data = json.dumps(body).encode() if body is not None else None
    heads = {"Accept": "application/json", "User-Agent": "cerys"} | ({"Content-Type": "application/json"} if data else {})
    if secret:
        heads["Authorization"] = f"Bearer {secret}"
    handlers: list = [_NoRedirect()]
    if loopback(urlsplit(base).hostname or ""):
        handlers.append(urllib.request.ProxyHandler({}))
    ok = False
    try:
        with urllib.request.build_opener(*handlers).open(urllib.request.Request(base + path, data=data, headers=heads),
                                                         timeout=timeout) as r:
            raw = r.read(MAX_REPLY + 1)
        if len(raw) > MAX_REPLY:
            raise ApiError("its answer was far too long")
        ok = True
        if body and body.get("stream"):
            rows = [line[5:].strip() for line in raw.decode("utf-8", "replace").splitlines() if line.startswith("data:")]
            return {"events": [json.loads(x) for x in rows if x and x != "[DONE]"]}
        out = json.loads(raw)
        return out if isinstance(out, dict) else {"data": out}
    except urllib.error.HTTPError as err:
        text = err.read(65536)
        error = ApiError(explain(err.code, text, secret))
        error.status = err.code
        raise error from None
    except ValueError:
        raise ApiError("its answer wasn't what an OpenAI-compatible API sends; check the address") from None
    except (OSError, http.client.HTTPException) as err:
        why = getattr(err, "reason", err)
        text = ("no such address" if isinstance(why, socket.gaierror) else "it didn't answer in time" if isinstance(why, TimeoutError)
                else "its certificate can't be trusted" if "CERTIFICATE" in str(why).upper() else "it can't be reached")
        raise ApiError(text) from None
    finally:
        log({"base_url": base}, len(data or b""), ok, purpose)


def available(base_url: object, raw_key: object) -> list[str]:
    """The model names the address offers (GET /models)."""
    data = call(clean_address(base_url), "/models", clean_key(raw_key)).get("data")
    names = [m.get("id") for m in data if isinstance(m, dict)] if isinstance(data, list) else []
    return sorted({n for n in names if isinstance(n, str) and 0 < len(n) <= 200 and _TEXT.match(n)})[:500]


_TOOL = {"type": "function", "function": {"name": "get_time", "description": "The current time in a city.", "parameters": {
    "type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}
_DOT = "data:image/png;base64," + (
    "iVBORw0KGgoAAAANSUhEUgAAABAAAAAQCAIAAACQkWg2AAAAFklEQVR42mP4z8BAEmIY1TCqYfhqAACQ+f8B8u7oVw"
    "AAAABJRU5ErkJggg==")          # a small red square


def _delta(events: list) -> tuple[str, list]:
    text, calls = "", []
    for ev in events:
        choices = ev.get("choices") if isinstance(ev, dict) else None
        d = (choices[0].get("delta") or {}) if choices else {}
        text += d.get("content") or ""
        calls += d.get("tool_calls") or []
    return text, calls


def test(base_url: object, model: object, raw_key: object, *, more: dict | None = None, timeout: float = 90) -> dict:
    """What the model can do, found with fixed questions that hold nothing of the owner's: {"tools", "pictures", "usage"}. `more`: what
    to send along with each. `timeout`: a model on this computer has to be loaded first."""
    base, secret, name = clean_address(base_url), clean_key(raw_key), str(model or "").strip()
    if not name:
        raise ApiError("choose a model first")

    def ask(content: object, **extra) -> dict:
        return call(base, "/chat/completions", secret, {"model": name, "stream": True, **(more or {}), **extra,
                                                        "messages": [{"role": "user", "content": content}]}, timeout=timeout)
    out = {"tools": False, "pictures": False, "usage": True}
    try:
        events = ask("Reply with one word: ready", stream_options={"include_usage": True})["events"]
    except ApiError as err:
        if getattr(err, "status", 0) not in (400, 422):
            raise
        out["usage"] = False                       # some servers refuse the option that counts tokens
        events = ask("Reply with one word: ready")["events"]
    if not _delta(events)[0].strip():
        raise ApiError("it answered, but with nothing in it")
    for feature, question, extra in (("tools", "What time is it in Lisbon? Use the tool.", {"tools": [_TOOL]}),
                                    ("pictures", [{"type": "text", "text": "Reply with one word: the colour of this picture."},
                                                  {"type": "image_url", "image_url": {"url": _DOT}}], {})):
        try:
            text, calls = _delta(ask(question, **extra)["events"])
            out[feature] = bool(calls) if feature == "tools" else bool(text.strip())
        except ApiError as err:
            if getattr(err, "status", 0) in (401, 403, 429):
                raise
    return out
