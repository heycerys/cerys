"""Cerys on Telegram: the owner writes to her there, and she can tell them there that something happened.

Nothing of this runs until the owner gives her a bot of their own (made with @BotFather) and pairs their account with it. This computer asks
Telegram for new messages (long polling), so no port is opened and nobody can reach her from outside.

The owner's rules. Telegram's bot chats aren't end-to-end encrypted, and with trust mode a stolen Telegram account would be a key
to their computers, so:
- Only their own account, in a private chat, is heard. Everybody else is ignored without an answer, and nothing about them is kept.
- From there she chats and looks things up. Whatever changes something waits for their tap in the Cerys app (tools/__init__.py, `from_telegram`).
- An answer that comes from their own things (files, notes, calendar, command output, the screen) stays in the app; Telegram gets one fixed
  sentence. She doesn't have their memory note there either, and what stayed in the app is not in that chat's history (llm._telegram_rows).
- Notices are short and say no more than that something happened. No link to the app: its address names their network.

Kept here: the bot's token in ~/.config/cerys/telegram.key and the switches, the paired account's number and the last update's number in
data/telegram.json, both 0600. The words are in her conversations, like everywhere, under the same [privacy] rules. The log has counts and
kinds, never words, names or the token. "Forget everything" also unpairs.

  GET    /api/telegram         how it stands; never the token
  PUT    /api/telegram         {enabled?, notices?}
  PUT    /api/telegram/bot     {token}     checked with Telegram first
  DELETE /api/telegram/bot     forget the token and the pairing
  POST   /api/telegram/pair    a link that pairs whoever opens it in the next ten minutes, once
  DELETE /api/telegram/pair    unpair
  POST   /api/telegram/test    send a line there
"""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import html
import json
import logging
import re
import secrets
import threading
import time
from collections import deque

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from . import db, expressive, llm, memory, model_switch, push
from .cerys_app_api import _body
from .config import DATA_DIR
from .security import rate_limit

log = logging.getLogger("assistant.telegram")
router = APIRouter(prefix="/api/telegram")

API = "https://api.telegram.org"
TRANSPORT: httpx.AsyncBaseTransport | None = None         # tests put a pretend Telegram here
POLL_S = 50
PAIR_S = 600
PER_MIN = 20
PIECE = 3500                      # characters of one message (Telegram takes 4096)
MAX_NOTICED = 100
_TOKEN = re.compile(r"^\d{5,20}:[A-Za-z0-9_-]{30,80}$")
_USERNAME = re.compile(r"^[A-Za-z0-9_]{4,40}$")

HELLO = ("Hi. It's me, Cerys. Write to me here like you do in the app.\n\nWhat comes from your own files, notes, calendar or screen I answer in the app, "
         "because Telegram can read this chat. Anything that changes something waits there for your tap.\n\n/new starts a fresh conversation.")
HELP = "Just write. /new starts a fresh conversation. Photos, voice messages and files only work in the Cerys app."
IN_APP = "I've answered that in the Cerys app. It came from your own things, and those don't go through Telegram."
TAP = "It waits for your tap in the Cerys app."
ONLY_TEXT = "I can only read text here. For photos, voice and files, use the Cerys app."
FAILED = "Something went wrong, so I have no answer to that. Try again in a moment."
CHANGING = "I'm changing models right now. Ask me again in a minute."
TOO_FAST = "That's a lot at once. Give me a minute."

_lock = threading.RLock()
_loop: asyncio.AbstractEventLoop | None = None
_wake: asyncio.Event | None = None
_sending: asyncio.Lock | None = None
_tasks: set[asyncio.Task] = set()
_pair = {"code": "", "until": 0.0}                         # in memory only
_live = {"state": "off", "error": "", "strangers": 0}      # how it goes right now; `strangers` is only a count
_recent: deque[float] = deque()
_logged_poll = float("-inf")


class TelegramError(Exception):
    """Safe to show: never holds the token, an address or anybody's words."""

    def __init__(self, message: str, code: int = 0, wait: float = 0):
        super().__init__(message)
        self.code, self.wait = code, wait


# ---------- what is kept ----------

def _key_path():
    return llm.api_models.conf_dir() / "telegram.key"


def _state_path():
    return DATA_DIR / "telegram.json"


def token() -> str:
    try:
        value = llm.api_models._read(_key_path(), 4096).strip()
        return value if _TOKEN.match(value) else ""
    except (OSError, UnicodeError):
        return ""


def _load() -> dict:
    try:
        raw = json.loads(llm.api_models._read(_state_path()))
    except (OSError, ValueError, UnicodeError):
        raw = {}
    raw = raw if isinstance(raw, dict) else {}

    def number(name: str) -> int:
        return raw[name] if type(raw.get(name)) is int else 0
    bot = raw.get("bot") if isinstance(raw.get("bot"), str) and _USERNAME.match(raw["bot"]) else ""
    noticed = raw.get("noticed") if isinstance(raw.get("noticed"), list) else []
    return {"bot": bot, "enabled": raw.get("enabled") is True, "notices": raw.get("notices") is not False, "owner": number("owner"),
            "chat": number("chat"), "offset": number("offset"), "conversation": number("conversation"),
            "noticed": [x for x in noticed if isinstance(x, str) and len(x) <= 60][-MAX_NOTICED:]}


def _save(**changes) -> dict:
    with _lock:
        state = {**_load(), **changes}
        llm.api_models._write(_state_path(), json.dumps(state) + "\n")
        return state


def ready() -> bool:
    """On, with a bot and their account paired."""
    state = _load()
    return bool(state["enabled"] and state["owner"] and state["chat"] and token())


def _pairing() -> bool:
    return bool(_pair["code"]) and time.monotonic() < _pair["until"]


def _listening() -> bool:
    state = _load()
    return bool(state["enabled"] and token() and (state["owner"] or _pairing()))


def status() -> dict:
    state, has = _load(), bool(token())
    if not has or not state["bot"]:
        now = "no_bot"
    elif not state["enabled"]:
        now = "off"
    elif not state["owner"]:
        now = "pairing" if _pairing() else "unpaired"
    else:
        now = _live["state"] if _live["state"] in ("connected", "error") else "connecting"
    return {"state": now, "error": _live["error"] if now == "error" else "", "bot": state["bot"] if has else "", "paired": bool(state["owner"]),
            "enabled": state["enabled"], "notices": state["notices"], "strangers": _live["strangers"]}


# ---------- talking to Telegram ----------

async def _log_row(method: str, sent: int, ok: bool) -> None:
    """A row in Cerys Desktop's network log for what is sent. For asking and "typing…", which say nothing, one an hour."""
    global _logged_poll
    quiet = method in ("getUpdates", "sendChatAction")
    if quiet and time.monotonic() - _logged_poll <= 3600:
        return
    if quiet:
        _logged_poll = time.monotonic()
    await asyncio.to_thread(llm.api_models.log, {"base_url": API}, sent, ok, "cerys.telegram")


async def _call(method: str, payload: dict | None = None, *, key: str = "", timeout: float = 20):
    key = key or token()
    if not key:
        raise TelegramError("she has no bot yet")
    body = json.dumps(payload or {}).encode()
    try:
        # Like an API model: through the owner's proxy, if one is set. Redirects aren't followed, so the token stays with Telegram.
        async with httpx.AsyncClient(transport=TRANSPORT, timeout=httpx.Timeout(timeout, connect=15), trust_env=TRANSPORT is None) as client:
            answer = await client.post(f"{API}/bot{key}/{method}", content=body, headers={"Content-Type": "application/json"})
        data = answer.json()
        if not isinstance(data, dict):
            raise ValueError
    except (httpx.HTTPError, ValueError, UnicodeError):       # its text can hold the address, and that holds the token
        await _log_row(method, len(body), False)             # it may have got there before the line broke
        raise TelegramError("Telegram can't be reached right now") from None
    await _log_row(method, len(body), data.get("ok") is True)
    if data.get("ok") is True:
        return data.get("result")
    code = data.get("error_code")
    code = code if type(code) is int else answer.status_code
    extra = data.get("parameters")
    wait = extra.get("retry_after") if isinstance(extra, dict) else 0
    said = {401: "Telegram doesn't accept that token", 404: "Telegram doesn't know that token",
            403: "the bot was blocked in Telegram", 409: "another program is reading this bot's messages",
            429: "Telegram asks for a pause"}.get(code, f"Telegram said no ({code})")
    raise TelegramError(said, code, float(wait) if isinstance(wait, (int, float)) else 0)


_FENCE = re.compile(r"^\s*```\s*([\w+#.-]*)\s*$")


def pieces(text: str, limit: int = PIECE) -> list[str]:
    """A long answer as several messages, cut between lines; a code block that is cut is closed and opened again."""
    out, now, fence = [], "", ""

    def flush() -> None:
        nonlocal now
        body = now + ("\n```" if fence else "")
        if body.strip().strip("`").strip():
            out.append(body.strip("\n"))
        now = fence
    for line in text.split("\n"):
        while len(line) > limit - 100:
            if now.strip():
                flush()
            now = (now + "\n" if now else "") + line[:limit - 100]
            line = line[limit - 100:]
            flush()
        if len(now) + len(line) + 5 > limit:
            flush()
        now = f"{now}\n{line}" if now else line
        if m := _FENCE.match(line):
            fence = "" if fence else f"```{m[1]}"
    flush()
    return out


def to_html(text: str) -> str:
    """Her light Markdown as the few tags Telegram knows. What isn't recognised stays as she wrote it."""
    kept: list[str] = []

    def keep(tag: str) -> str:
        kept.append(tag)
        return f"\x00{len(kept) - 1}\x00"
    text = text.replace("\x00", "")
    text = re.sub(r"(?m)^\s*```\s*([\w+#.-]*)[ \t]*\n(.*?)\n?^\s*```[ \t]*$", lambda m: keep(
        f'<pre><code class="language-{html.escape(m[1])}">{html.escape(m[2])}</code></pre>' if m[1] else f"<pre>{html.escape(m[2])}</pre>"), text, flags=re.S)
    text = re.sub(r"`([^`\n]+)`", lambda m: keep(f"<code>{html.escape(m[1])}</code>"), text)
    text = re.sub(r"\[([^\]\n]+)\]\((https?://[^\s)]+)\)", lambda m: keep(f'<a href="{html.escape(m[2])}">{html.escape(m[1])}</a>'), text)
    text = html.escape(text, quote=False)
    text = re.sub(r"(?m)^#{1,6}\s+(.+?)\s*#*$", r"<b>\1</b>", text)
    text = re.sub(r"\*\*(?=\S)(.+?)(?<=\S)\*\*", r"<b>\1</b>", text)
    text = re.sub(r"(?<![\w*])\*(?=[^\s*])([^*\n]+?)(?<=[^\s*])\*(?![\w*])", r"<i>\1</i>", text)
    text = re.sub(r"(?m)^(\s*)[-*]\s+", r"\1• ", text)
    return re.sub(r"\x00(\d+)\x00", lambda m: kept[int(m[1])], text)


def _clean(text: str) -> str:
    """No spoken cues, and nothing that looks like a password or a key."""
    text = re.sub(" ?" + expressive.CUE.pattern, lambda m: "" if expressive.canonical(m[1]) else m[0], text)
    return memory._redact(text).strip()


async def _send_piece(piece: str, tries: int = 5) -> bool:
    form = {"text": to_html(piece), "parse_mode": "HTML"}
    for n in range(tries):
        if not ready():
            return False                         # switched off or unpaired in the meantime
        try:
            await _call("sendMessage", {**form, "chat_id": _load()["chat"], "link_preview_options": {"is_disabled": True}})
            return True
        except TelegramError as err:
            if err.code == 400 and "parse_mode" in form:
                form = {"text": piece}           # it couldn't read the tags: as she wrote it
                continue
            if err.code in (400, 401, 403, 404) or n == tries - 1:
                log.warning("a message wasn't sent (%s)", err.code or "no connection")
                return False
            await asyncio.sleep(max(err.wait, 2 ** (n + 1)))
    return False


async def _send(text: str) -> bool:
    """One answer or notice, in as many messages as it takes, in order."""
    global _sending
    _sending = _sending or asyncio.Lock()
    async with _sending:
        for n, piece in enumerate(pieces(_clean(text))):
            if n:
                await asyncio.sleep(1)           # Telegram's own limit for one chat
            if not await _send_piece(piece):
                return False
    return True


async def _typing() -> None:
    with contextlib.suppress(TelegramError):
        while True:
            await _call("sendChatAction", {"chat_id": _load()["chat"], "action": "typing"})
            await asyncio.sleep(4.5)


# ---------- a message from them ----------

def _spawn(work) -> None:
    task = asyncio.create_task(work)
    _tasks.add(task)

    def done(t: asyncio.Task) -> None:
        _tasks.discard(t)
        if not t.cancelled() and t.exception() is not None:
            log.warning("a message couldn't be handled (%s)", type(t.exception()).__name__)      # the error's own text can hold their words
    task.add_done_callback(done)


def _conversation() -> int:
    cid = _load()["conversation"]
    if not cid or not db.conversation_exists(cid) or db.conversation_channel(cid) != "telegram":
        cid = db.new_conversation("Telegram", "telegram")
    cid = llm.conversation_for_model(cid)
    _save(conversation=cid)
    return cid


async def _tell_app(body: str, cid: int) -> None:
    """The phone app's own notification, which is encrypted to the phone; without one they see it when they open the app."""
    try:
        await asyncio.to_thread(push.notify, "Cerys", body, tag="telegram", url=f"/#chat={cid}")
    except Exception as err:  # noqa: BLE001 - the answer is in the app either way
        log.info("no notification sent (%s)", type(err).__name__)


async def answer(text: str) -> None:
    if model_switch.running():
        await _send(CHANGING)
        return
    typing = asyncio.create_task(_typing())
    cid, parts, done, failed = _conversation(), [""], None, False
    try:
        async for ev in llm.chat(cid, text, channel="telegram"):
            if ev["type"] == "token":
                parts[-1] += ev["text"]
            elif ev["type"] == "tool" and ev.get("phase") == "start" and parts[-1].strip():
                parts.append("")
            elif ev["type"] == "error":
                failed = True
            elif ev["type"] == "done":
                done = ev
    finally:
        typing.cancel()
        await asyncio.gather(typing, return_exceptions=True)
    if failed or done is None:
        await _send(FAILED)
        return
    if done.get("duplicate") or done.get("superseded") or done.get("stopped"):
        return                                   # their newer message gets the answer
    if done["private"]:
        # Nothing of it goes out, not even its messages' marks, so she won't have it in this chat later either.
        await _send(IN_APP + (" Something there also waits for your tap." if done["waiting"] else ""))
        await _tell_app("Your answer from Telegram is here.", cid)
        return
    db.mark_via(done["messages"], "telegram")
    said = "\n\n".join(p.strip() for p in parts if p.strip())
    if done["waiting"] and not re.search(r"\bapp\b", said, re.I):
        said = f"{said}\n\n{TAP}".strip()
    await _send(said or "Done.")
    if done["waiting"]:
        await _tell_app("Something you asked for on Telegram waits for your tap.", cid)


def _too_fast() -> bool:
    now = time.monotonic()
    while _recent and now - _recent[0] > 60:
        _recent.popleft()
    _recent.append(now)
    return len(_recent) > PER_MIN


def _take(update: dict) -> None:
    """One update. No waiting in here: once its number is saved it is never handled twice."""
    m = update.get("message")
    if not isinstance(m, dict):
        return
    who, chat = m.get("from") or {}, m.get("chat") or {}
    text = m.get("text")
    text = text if isinstance(text, str) else ""
    if chat.get("type") != "private" or who.get("is_bot") is not False or type(who.get("id")) is not int or type(chat.get("id")) is not int:
        return
    state = _load()
    forwarded = any(k in m for k in ("forward_origin", "forward_date", "forward_from", "forward_sender_name"))
    if not state["owner"]:
        code = text.partition(" ")[2].strip() if text.startswith("/start ") and not forwarded else ""
        if code and _pairing() and hmac.compare_digest(code.encode(), _pair["code"].encode()):
            _pair.update(code="", until=0.0)
            _save(owner=who["id"], chat=chat["id"], conversation=0, noticed=[])
            _live["strangers"] = 0
            log.info("paired with the owner's account")
            _spawn(_send(HELLO))
        else:
            _live["strangers"] += 1
        return
    if who["id"] != state["owner"] or chat["id"] != state["chat"]:
        _live["strangers"] += 1                  # no answer, and nothing about them is kept
        return
    if _too_fast():
        if len(_recent) == PER_MIN + 1:
            _spawn(_send(TOO_FAST))
        return
    if not text.strip():
        _spawn(_send(ONLY_TEXT))
        return
    command = text.split()[0].lower().partition("@")[0] if text.startswith("/") and not forwarded else ""
    if command == "/new":
        _save(conversation=0)
        _spawn(_send("A fresh start. What is it?"))
    elif command == "/start":
        _spawn(_send(HELLO))
    elif command == "/help":
        _spawn(_send(HELP))
    else:
        if forwarded:
            text = llm.FORWARDED + "\n" + "\n".join(f"> {line}" for line in text.replace(llm.FORWARDED, "").splitlines())
        written = m.get("date") if type(m.get("date")) is int else 0
        if written and (late := llm.held_note(written)):
            text += "\n\n" + late.replace("on the phone", "on Telegram")
        _spawn(answer(text))


async def _poll() -> float:
    """Ask once. Returns how long to wait before asking again."""
    try:
        updates = await _call("getUpdates", {"offset": _load()["offset"], "timeout": POLL_S, "allowed_updates": ["message"]}, timeout=POLL_S + 15)
    except TelegramError as err:
        if _live["error"] != str(err):
            log.warning("not listening: %s", err)
        _live.update(state="error", error=str(err))
        return max(err.wait, {401: 900, 404: 900, 409: 60}.get(err.code, 15))
    if _live["state"] != "connected":
        log.info("listening")
    _live.update(state="connected", error="")
    for update in updates if isinstance(updates, list) else []:
        if isinstance(update, dict) and type(update.get("update_id")) is int:
            _save(offset=update["update_id"] + 1)          # first: a message that breaks something isn't tried again at every start
            _take(update)
    return 0


def _poke() -> None:
    """Something changed: look at the settings again now."""
    if _loop is not None and _wake is not None:
        _loop.call_soon_threadsafe(_wake.set)


async def loop() -> None:
    global _loop, _wake
    _loop, _wake = asyncio.get_running_loop(), asyncio.Event()
    while True:
        _wake.clear()
        wait: float = 3600
        try:
            if _listening():
                poll, changed = asyncio.create_task(_poll()), asyncio.create_task(_wake.wait())
                try:
                    await asyncio.wait({poll, changed}, return_when=asyncio.FIRST_COMPLETED)
                finally:
                    changed.cancel()
                    if not poll.done():
                        poll.cancel()
                    await asyncio.gather(poll, changed, return_exceptions=True)
                if poll.cancelled():
                    continue
                wait = poll.result()
            else:
                _live.update(state="off", error="")
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001 - one bad update must not end it
            log.warning("listening failed (%s)", type(err).__name__)
            wait = 30
        if wait:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(_wake.wait(), wait)


# ---------- notices ----------

def notice(text: str, once: str = "") -> bool:
    """Tell them that something happened, never what. From any thread. `once`: a name for it, so it isn't said twice."""
    state = _load()
    if _loop is None or not ready() or not state["notices"]:
        return False
    if once:
        with _lock:
            noticed = _load()["noticed"]
            if once in noticed:
                return False
            _save(noticed=[*noticed, once][-MAX_NOTICED:])

    def go() -> None:
        _spawn(_send(text))
    _loop.call_soon_threadsafe(go)
    return True


# ---------- setting up ----------

async def set_bot(raw: object) -> dict:
    value = str(raw or "").strip()
    if not _TOKEN.match(value):
        raise TelegramError("that isn't a bot token; BotFather's look like 123456789:AAE…")
    me = await _call("getMe", key=value)
    name = me.get("username") if isinstance(me, dict) else ""
    if not isinstance(name, str) or not _USERNAME.match(name):
        raise TelegramError("Telegram's answer about that bot made no sense")
    hook = await _call("getWebhookInfo", key=value)
    if isinstance(hook, dict) and hook.get("url"):
        raise TelegramError("another program already uses that bot; make a new one for her")
    same = value == token()
    llm.api_models._write(_key_path(), value + "\n")
    _save(bot=name, enabled=True, **({} if same else {"owner": 0, "chat": 0, "offset": 0, "conversation": 0, "noticed": []}))
    _poke()
    return status()


def remove_bot() -> dict:
    _pair.update(code="", until=0.0)
    _key_path().unlink(missing_ok=True)
    _state_path().unlink(missing_ok=True)
    _live.update(state="off", error="", strangers=0)
    _poke()
    return status()


def pair() -> dict:
    state = _load()
    if not token() or not state["bot"]:
        raise TelegramError("give her a bot first")
    if state["owner"]:
        raise TelegramError("an account is already paired; unpair it first")
    _pair.update(code=secrets.token_urlsafe(24), until=time.monotonic() + PAIR_S)
    _save(enabled=True)
    _poke()
    return {**status(), "link": f"https://t.me/{state['bot']}?start={_pair['code']}", "minutes": PAIR_S // 60}


def unpair() -> dict:
    _pair.update(code="", until=0.0)
    _save(owner=0, chat=0, conversation=0, noticed=[])
    _poke()
    return status()


def forget() -> int:
    """For "Forget everything": who they are on Telegram and which conversation it was. The bot itself stays set up."""
    had = _load()["owner"] != 0
    if _state_path().exists():
        unpair()
    return int(had)


@router.get("", dependencies=[Depends(rate_limit("telegram_read", 120))])
async def get_status():
    return status()


@router.put("", dependencies=[Depends(rate_limit("telegram_write", 30))])
async def put_switches(request: Request):
    body = await _body(request)
    changes = {k: body[k] for k in ("enabled", "notices") if k in body}
    if not changes or not all(type(v) is bool for v in changes.values()):
        raise HTTPException(400, "enabled and notices are yes or no")
    _save(**changes)
    _poke()
    return status()


@router.put("/bot", dependencies=[Depends(rate_limit("telegram_bot", 10))])
async def put_bot(request: Request):
    body = await _body(request)
    try:
        return await set_bot(body.get("token"))
    except TelegramError as err:
        raise HTTPException(400, str(err)) from None


@router.delete("/bot", dependencies=[Depends(rate_limit("telegram_write", 30))])
async def delete_bot():
    return remove_bot()


@router.post("/pair", dependencies=[Depends(rate_limit("telegram_write", 30))])
async def post_pair():
    try:
        return pair()
    except TelegramError as err:
        raise HTTPException(409, str(err)) from None


@router.delete("/pair", dependencies=[Depends(rate_limit("telegram_write", 30))])
async def delete_pair():
    return unpair()


@router.post("/test", dependencies=[Depends(rate_limit("telegram_test", 5))])
async def post_test():
    if not ready():
        raise HTTPException(409, "it isn't on, or no account is paired")
    if not await _send("This is a test. I can reach you here."):
        raise HTTPException(502, "Telegram didn't take it")
    return {"ok": True}
