"""Assistant app server. Binds to 127.0.0.1 only; `tailscale serve` fronts it with HTTPS."""
import asyncio
import base64
import contextlib
import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Literal

from fastapi import Depends, FastAPI, Form, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.formparsers import MultiPartException, MultiPartParser, parse_options_header

from . import activity, attachments, db, door, images, job_ask, jobs, library, llm, mailbox, memory, model_history, model_switch, peer_reply, permissions, push, reminders, retention, scheduled, skills, stt, telegram, tts, vad, voice
from .agents import router as agents_router
from .cerys_app_api import router as cerys_app_router
from .model_switch import router as models_router
from .cerys_app_unlock import phone as cerys_app_phone
from .config import PRIVACY, ROOT, allow_model_downloads, read_system_prompt, settings, voice_enabled, write_system_prompt
from .tools import REGISTRY, ToolError, can_confirm, pictures, run_confirmed, web
from .security import AuthMiddleware, rate_limit

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
log = logging.getLogger("assistant")
for _name in ("httpx", "httpx2"):                      # they log every address in full: search words, and coordinates for the weather
    logging.getLogger(_name).setLevel(logging.WARNING)


class _NoQuery(logging.Filter):
    """The access log keeps the path and drops what is after the ? (names of files)."""

    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.args, tuple) and len(record.args) == 5 and isinstance(record.args[2], str):
            record.args = (*record.args[:2], record.args[2].partition("?")[0], *record.args[3:])
        return True


logging.getLogger("uvicorn.access").addFilter(_NoQuery())
WEB = ROOT / "web"
L = settings["limits"]

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(AuthMiddleware)


@app.on_event("startup")
def _preload():
    if not voice_enabled():
        return
    stt.preload()
    tts.preload()
    vad.preload()


@app.on_event("shutdown")
def _lock_app():
    cerys_app_phone.lock()


@app.on_event("startup")
async def _start_cleanup():
    """Privacy retention (settings.toml [privacy]): once at startup, then hourly."""
    async def run(vacuum: bool):
        try:
            await run_in_threadpool(retention.cleanup, None, vacuum)
        except Exception:
            log.exception("cleanup failed")

    async def hourly():
        while True:
            await asyncio.sleep(3600)
            await run(False)

    await run(True)
    app.state.cleanup_task = asyncio.create_task(hourly())   # keep a reference so it isn't collected


@app.on_event("startup")
async def _start_reminders():
    app.state.reminder_task = asyncio.create_task(reminders.loop())
    app.state.job_task = asyncio.create_task(jobs.monitor_loop())
    app.state.peer_reply_task = asyncio.create_task(peer_reply.loop())
    app.state.history_task = asyncio.create_task(model_history.loop())
    app.state.scheduled_task = asyncio.create_task(scheduled.loop())
    app.state.telegram_task = asyncio.create_task(telegram.loop())      # asks nobody anything until the owner has set it up


# ---------- auth / health ----------

@app.get("/api/health")
def health(request: Request):
    # busy: whether she is answering, so the desk doesn't switch her model in the middle of it. No words, no names.
    return {"ok": True, "tailscale_user": request.headers.get("tailscale-user-login"),
            "busy": llm._active_chats > 0 or door.active() > 0, "switching": model_switch.running()}


@app.get("/api/auth/check")
def auth_check():
    return {"ok": True}


# ---------- conversations ----------

@app.get("/api/conversations")
def conversations():
    return {"current": db.latest_conversation(), "items": db.list_conversations()}


class SearchIn(BaseModel):
    words: str = Field(max_length=200)


@app.post("/api/conversations/search", dependencies=[Depends(rate_limit("search", 120))])
def search_conversations(body: SearchIn):         # a POST, so that what they look for is in no address and no log
    return {"items": db.search(body.words)}


@app.post("/api/conversations")
def create_conversation():
    return {"id": db.new_conversation()}


@app.get("/api/conversations/{cid}/messages")
def conversation_messages(cid: int):
    if not db.conversation_exists(cid):
        raise HTTPException(404, "no such conversation")
    out, looked = [], []
    for m in db.get_messages(cid):
        if m["role"] == "tool" and m["name"] in llm.WEB_TOOLS:
            looked.append((m["name"], m["content"] or ""))
        if m["role"] == "user":
            looked = []
            out.append({"role": "user", "text": m["content"], "image": m.get("image"),
                        "location": m.get("location")})
        elif m["role"] == "assistant":
            if m["content"]:
                out.append({"role": "assistant", "text": m["content"], "partial": bool(m.get("partial"))})
                if looked and not m["tool_calls"] and (found := llm.sources(looked)):
                    out.append({"role": "sources", "items": found})
                    looked = []
            for c in m["tool_calls"] or []:
                out.append({"role": "tool", "name": c["function"]["name"]})
        elif m.get("attachment") and (file := attachments.public(m["attachment"])):
            out.append({"role": "attachment", **file})
        elif m["role"] == "tool" and m.get("image"):
            out.append({"role": "picture", "image": m["image"], "words": llm.picture_words(m["name"], m["content"]), "web": m["name"] == "show_image"})
    return {"id": cid, "channel": db.conversation_channel(cid), "messages": out}


@app.delete("/api/conversations/{cid}")
def delete_conversation(cid: int):
    if not db.delete_conversation(cid):
        raise HTTPException(404, "no such conversation")
    return {"ok": True, "current": db.latest_conversation()}


# ---------- privacy ----------

@app.get("/api/privacy")
def privacy_settings():
    keys = ("conversation_days", "tool_log_days", "timings_days", "backup_days", "backup_versions",
            "reminder_days", "pending_hours", "job_days", "max_conversations",
            "max_reminders", "max_jobs")
    return {**{k: PRIVACY[k] for k in keys},
            "peer_days": mailbox.max_age_days(), "peer_max": mailbox.max_messages()}


class ForgetIn(BaseModel):
    confirm: Literal[True]   # an empty or accidental POST is rejected


@app.post("/api/forget")
def forget_everything(body: ForgetIn):
    removed = retention.forget_everything()
    pictures.forget()
    return {"ok": True, "removed": removed, "current": db.latest_conversation()}


class LocationIn(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    accuracy: float | None = Field(None, ge=0, le=100000)


class ChatIn(BaseModel):
    conversation_id: int | None = None
    text: str = Field("", max_length=L["max_message_chars"])
    continue_after: int | None = Field(None, ge=1)           # a just-confirmed action: she reports how it went
    queued_at: int | None = Field(None, ge=0)                # ms since 1970: when a message the phone held was written
    image: str | None = Field(None, max_length=20_000_000)   # base64 / data: URL of a photo
    location: LocationIn | None = None                       # attached to this message only
    voice: bool = False                                      # spoken transcript (notified to the model as such)
    again: bool = False                                      # answer the last message once more, in place of the answer it got


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event)}\n\n"


@app.post("/api/chat", dependencies=[Depends(rate_limit("chat", L["chat_per_min"]))])
async def chat(body: ChatIn, request: Request):
    if model_switch.running():                 # before anything is saved: the app holds the message and sends it afterwards
        raise HTTPException(409, model_switch.CHANGING)
    src = activity.source(request.headers.get("x-cerys-client"))
    if body.continue_after:
        item = db.get_pending(body.continue_after)
        ccid = (item or {}).get("conversation_id")
        if not ccid or not db.conversation_exists(ccid) or not llm.can_continue(ccid, body.continue_after):
            raise HTTPException(409, "nothing to continue")

        async def gen_continue():
            yield _sse({"type": "start", "conversation_id": ccid, "image": None})
            async for ev in llm.chat(ccid, None, src=src):
                yield _sse(ev)
        return StreamingResponse(gen_continue(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    if body.again:
        acid = body.conversation_id
        if acid is None or not db.conversation_exists(acid) or llm.conversation_for_model(acid) != acid:
            raise HTTPException(409, "nothing to answer again")
        last = db.take_back(acid)
        if last is None:
            raise HTTPException(409, "nothing to answer again")

        async def gen_again():
            yield _sse({"type": "start", "conversation_id": acid, "image": None})
            async for ev in llm.chat(acid, last["content"], last["image"], None, src=src, voice=bool(last["voice"]), again=True):
                yield _sse(ev)
        return StreamingResponse(gen_again(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    cid = body.conversation_id
    if cid is None or not db.conversation_exists(cid):
        cid = db.latest_conversation()
    text = body.text.strip()
    if not text and not body.image:
        raise HTTPException(400, "empty message")
    asked, cid = cid, llm.conversation_for_model(cid)      # the app follows the conversation named in the "start" event below
    if not text:
        text = "What's in this photo?"
    if body.queued_at:
        note = llm.held_note(body.queued_at / 1000)
        if note:
            text = f"{text}\n\n{note}"
    photo = None
    if body.image:
        try:
            photo = images.save(await run_in_threadpool(images.clean, images.decode(body.image)))
        except images.BadImage as e:
            raise HTTPException(400, str(e))

    async def gen():
        yield _sse({"type": "start", "conversation_id": cid, "image": photo,
                    **({"new_for": llm.leaves_this_computer() or ""} if cid != asked else {})})
        location = body.location.model_dump() if body.location else None
        async for ev in llm.chat(cid, text, photo, location, src=src, voice=body.voice):
            yield _sse(ev)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})


@app.get("/api/images/{name}")
def get_image(name: str):
    p = images.path(name)   # only our own random names; anything else (paths, ..) is a 404
    if p is None:
        raise HTTPException(404, "no such photo")
    return FileResponse(p, media_type="image/jpeg")


# ---------- files she made ----------

def _attachment(ident: str) -> dict:
    meta = db.get_attachment(ident)
    if not meta or attachments.STORE.path(ident) is None:       # only our own random names; anything else (paths, ..) is a 404
        raise HTTPException(404, "that file isn't kept any more")
    return meta


@app.get("/api/attachments/{ident}", dependencies=[Depends(rate_limit("library_read", 120))])
def get_attachment(ident: str):
    meta = _attachment(ident)
    return FileResponse(attachments.STORE.path(ident), media_type="application/octet-stream", headers=attachments.headers(meta["name"]))


@app.post("/api/attachments/{ident}/keep", dependencies=[Depends(rate_limit("library_write", 60))])
def keep_attachment(ident: str):
    """A copy in the Files page, where it stays when the conversation goes."""
    try:
        return {"ok": True, "name": attachments.keep(_attachment(ident))}
    except (attachments.Refused, OSError) as e:
        raise HTTPException(400, str(e))


class WarmIn(BaseModel):
    conversation_id: int | None = None


@app.post("/api/warm", dependencies=[Depends(rate_limit("warm", 30))])
async def warm(body: WarmIn):
    """Pre-load the model and this conversation's prompt while the user is still talking."""
    tts.warm()                     # the studio voice too, if it's on: it takes a few seconds to load
    cid = body.conversation_id
    if cid is None or not db.conversation_exists(cid):
        cid = db.latest_conversation()
    return {"status": "busy" if model_switch.running() else llm.warm(cid)}


@app.get("/api/model")
async def model_status():
    return await llm.model_status()


# ---------- voice ----------

class _MemoryMultipartParser(MultiPartParser):
    """Multipart parsing that never spools an upload to disk (SpooledTemporaryFile max_size=0 = memory only)."""
    spool_max_size = 0


async def _bounded_stream(request: Request, limit: int):
    seen = 0
    async for chunk in request.stream():
        seen += len(chunk)
        if seen > limit:
            raise HTTPException(413, "recording too long")
        yield chunk


@app.post("/api/stt", dependencies=[Depends(rate_limit("stt", L["stt_per_min"]))])
async def speech_to_text(request: Request):
    if not voice_enabled():
        raise HTTPException(503, "voice isn't installed (installed with --without voice)")
    cap = settings["stt"]["max_upload_mb"] * 1024 * 1024
    content_type, _ = parse_options_header(request.headers.get("content-type") or "")
    if content_type != b"multipart/form-data":
        raise HTTPException(400, "expected a multipart recording upload")
    parser = _MemoryMultipartParser(request.headers, _bounded_stream(request, cap + 65536),
                                    max_files=1, max_fields=8, max_part_size=65536)
    try:
        form = await parser.parse()
    except MultiPartException as e:
        raise HTTPException(413 if "exceeded" in str(e).lower() else 400, e.message)
    audio = form.get("audio")
    if audio is None or not hasattr(audio, "read"):
        raise HTTPException(400, "an audio recording is required")
    try:
        data = await audio.read(cap + 1)
    finally:
        with contextlib.suppress(Exception):
            await audio.close()
    if len(data) > cap:
        raise HTTPException(413, "recording too long")
    if len(data) < 100:
        raise HTTPException(400, "empty recording")
    conversation_id = None
    raw_cid = form.get("conversation_id")
    if isinstance(raw_cid, str) and raw_cid.strip().isdigit():
        conversation_id = int(raw_cid.strip())
    src = activity.source(request.headers.get("x-cerys-client"))
    prompt = None
    if conversation_id and db.conversation_exists(conversation_id):
        prompt = await run_in_threadpool(stt.context_prompt, conversation_id)
    activity.publish({"kind": "stt", "phase": "start", "src": src})
    try:
        result = await run_in_threadpool(stt.transcribe, data, prompt)
    except ValueError as e:
        raise HTTPException(400, str(e))
    finally:
        activity.publish({"kind": "stt", "phase": "done", "src": src})
    db.add_timing("stt", result["timings"])
    return result


# Hands-free voice chat. Checks its own auth: the HTTP middleware never sees WebSockets.
app.add_api_websocket_route("/api/voice", voice.voice_ws)


class TTSIn(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    voice: str | None = None
    speed: float | None = None
    volume: float | None = Field(None, ge=0.0, le=1.0)   # Settings → Cerys's volume (amplitude)
    format: Literal["aac", "wav"] | None = None         # the app can ask for WAV on old browsers


@app.post("/api/tts", dependencies=[Depends(rate_limit("tts", L["tts_per_min"]))])
async def text_to_speech(body: TTSIn, request: Request):
    if not voice_enabled():
        raise HTTPException(503, "voice isn't installed (installed with --without voice)")
    if not tts.available():
        raise HTTPException(503, "TTS model not installed")
    activity.publish({"kind": "speak", "src": activity.source(request.headers.get("x-cerys-client"))})
    try:
        audio, media_type, ms = await run_in_threadpool(
            tts.synthesize_media, body.text, body.voice, body.speed, body.volume, body.format)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return Response(audio, media_type=media_type,
                    headers={"X-TTS-ms": str(ms), "Cache-Control": "no-store"})


@app.get("/api/voices")
async def voices():
    if not voice_enabled():
        return {"available": False, "voices": [], "default": settings["tts"]["voice"],
                "current": "", "chosen": None}
    if not tts.available():
        return {"available": False, "voices": [], "default": settings["tts"]["voice"],
                "current": tts.current_voice(), "chosen": tts.voice_chosen()}
    return {"available": True, "voices": await run_in_threadpool(tts.voices),
            "default": settings["tts"]["voice"], "speed": settings["tts"]["speed"],
            "current": tts.current_voice(), "chosen": tts.voice_chosen()}


class VoiceIn(BaseModel):
    voice: str = Field(min_length=1, max_length=40)


@app.put("/api/voices/current", dependencies=[Depends(rate_limit("voice_set", 30))])
async def set_voice(body: VoiceIn):
    """Her voice everywhere: the phone's Settings and Cerys Desktop's Brain module are the two places that set it."""
    if not voice_enabled():
        raise HTTPException(503, "voice isn't installed (installed with --without voice)")
    if not tts.available():
        raise HTTPException(503, "TTS model not installed")
    try:
        voice = await run_in_threadpool(tts.set_voice, body.voice)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "current": voice}


# ---------- her activity, live (the Brain visualizer in Cerys Desktop) ----------
ACTIVITY_BEAT_S = 5


async def _activity_status() -> dict:
    return {"type": "activity", "kind": "status", "engine": await llm.engine_state(),
            "busy": llm._active_chats > 0 or door.active() > 0, "voice": tts.current_voice()}


@app.get("/api/activity")
async def activity_stream(request: Request):
    """What kind of thing she is doing, as it happens (server/activity.py): kinds and tool names, never words.
    Every few seconds a status line says whether her engine is awake. Nothing is stored. Watched by Cerys Desktop's Brain and
    by the phone's home-screen brain (X-Cerys-Client: phone; at most two, a newer one replaces the oldest)."""
    try:
        q = activity.subscribe(request.headers.get("x-cerys-client", ""))
    except activity.TooManyWatchers:
        raise HTTPException(429, "too many watchers")

    async def gen():
        try:
            yield _sse(await _activity_status())
            beat = time.monotonic()
            while True:
                try:
                    ev = await asyncio.wait_for(q.get(), timeout=max(0.1, ACTIVITY_BEAT_S - (time.monotonic() - beat)))
                    if ev is activity.CLOSED:          # a newer phone stream replaced this one
                        return
                    yield _sse(ev)
                except asyncio.TimeoutError:
                    pass
                if time.monotonic() - beat >= ACTIVITY_BEAT_S:
                    beat = time.monotonic()
                    yield _sse(await _activity_status())
        finally:
            activity.unsubscribe(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


class ActivityIn(BaseModel):
    events: list[dict] = Field(min_length=1, max_length=64)
    origin: dict = Field(default_factory=dict)      # device, pid, project folder's name and frontend, for Agent View


@app.post("/api/activity", dependencies=[Depends(rate_limit("activity", 1200))])
def activity_report(body: ActivityIn, request: Request):
    """Desk processes (the REPL, Cerys Desktop, the editor's panel, coding jobs) report their kinds here; whitelisted, never stored."""
    if not body.origin and not door.is_local(request):         # an older copy of her desk on another computer
        body.origin = {"device": "another-computer"}
    origin = {"session": f"desk-{body.origin.get('pid')}" if type(body.origin.get("pid")) is int else "desk",
              "pid": body.origin.get("pid"), **{k: str(body.origin.get(k) or "") for k in ("device", "project", "title")}}
    accepted = sum(1 for ev in body.events if activity.publish({**ev, "src": "desk"}, origin))
    return {"ok": True, "accepted": accepted}


# ---------- the model door: her model for this computer's own tools (server/door.py) ----------

@app.get("/v1/models")
def door_models():
    """Her one model, as the OpenAI API lists models. Local tools with a model key only (security.py)."""
    return door.models()


@app.post("/v1/chat/completions", dependencies=[Depends(rate_limit("door", L.get("door_per_min", 240)))])
async def door_chat(request: Request):
    """A plain completion on her engine: no tools, no memory, nothing stored. Local tools with a model key only."""
    return await door.chat(request)


# ---------- how free she is ----------
# The presets and the owner's own list (scripts/freedom.py), one for all of Cerys. What takes a limit away needs a yes: `confirm`.

class FreedomIn(BaseModel):
    preset: Literal["careful", "moderate", "free"]
    confirm: bool = False


class FreedomRuleIn(BaseModel):
    do: Literal["allow", "ask", "block"]
    kind: Literal["command", "folder", "site", "ability"]
    value: str = Field(min_length=1, max_length=300)
    confirm: bool = False


def _freedom_view() -> dict:
    return permissions.freedom.view(permissions.preset())


@app.get("/api/freedom")
def freedom_get():
    return _freedom_view()


@app.put("/api/freedom", dependencies=[Depends(rate_limit("freedom", 30))])
def freedom_choose(body: FreedomIn):
    if permissions.freedom.freer(permissions.preset(), body.preset) and not body.confirm:
        raise HTTPException(409, "that needs a yes first")
    try:
        permissions.freedom.choose(body.preset)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))
    return _freedom_view()


@app.post("/api/freedom/rules", dependencies=[Depends(rate_limit("freedom", 30))])
def freedom_rule_add(body: FreedomRuleIn):
    if permissions.freedom.loosens(body.do, body.kind, body.value) and not body.confirm:
        raise HTTPException(409, "that needs a yes first")
    try:
        permissions.freedom.add(body.do, body.kind, body.value)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))
    return _freedom_view()


@app.delete("/api/freedom/rules/{ident}", dependencies=[Depends(rate_limit("freedom", 30))])
def freedom_rule_remove(ident: str, confirm: bool = False):
    row = next((r for r in permissions.freedom.load().rules if r.id == ident), None)
    if row is not None and row.do != "allow" and not confirm:
        raise HTTPException(409, "that needs a yes first")
    try:
        permissions.freedom.remove(ident)
    except (ValueError, OSError) as e:
        raise HTTPException(400, str(e))
    return _freedom_view()


# ---------- settings / diagnostics ----------

class PromptIn(BaseModel):
    text: str = Field(min_length=1, max_length=20000)


@app.get("/api/system_prompt")
def get_prompt():
    return {"text": read_system_prompt()}


@app.put("/api/system_prompt")
def put_prompt(body: PromptIn):
    write_system_prompt(body.text)
    return {"ok": True}


def _limit(limit: int, default: int = 500) -> int:
    return max(1, min(limit, default))


@app.get("/api/log")
def tool_log(limit: int = 100):
    return {"items": db.get_tool_log(_limit(limit))}


class TimingIn(BaseModel):
    data: dict


@app.post("/api/timings", dependencies=[Depends(rate_limit("timings", 120))])
def report_timing(body: TimingIn):
    clean = {k: v for k, v in body.data.items() if isinstance(v, (int, float)) and len(k) < 40}
    db.add_timing("turn", clean)
    return {"ok": True}


@app.get("/api/timings")
def timings(limit: int = 50):
    return {"items": db.get_timings(_limit(limit))}


# ---------- memory ----------

class MemoryIn(BaseModel):
    text: str = Field(max_length=20000)


class MemoryFactIn(BaseModel):
    text: str = Field(min_length=1, max_length=2000)


@app.get("/api/memory")
def get_memory():
    return {"text": memory.read()}


@app.put("/api/memory")
def put_memory(body: MemoryIn):
    try:
        memory.write(body.text)
    except (ValueError, ToolError) as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "text": memory.read()}


# One memory everywhere: the desk Repls (incl. the laptop, over Tailscale) remember and forget
# through these, so every surface shares one file with one format and one dedup. Same token as the
# rest of /api; the fact is redacted server-side before storage.
@app.post("/api/memory/remember", dependencies=[Depends(rate_limit("memory_write", 60))])
def memory_remember(body: MemoryFactIn):
    try:
        return {"ok": True, "result": memory.remember(body.text), "text": memory.read()}
    except (ValueError, ToolError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/memory/forget", dependencies=[Depends(rate_limit("memory_write", 60))])
def memory_forget(body: MemoryFactIn):
    try:
        return {"ok": True, "result": memory.forget(body.text), "text": memory.read()}
    except (ValueError, ToolError) as e:
        raise HTTPException(400, str(e))


# ---------- search ----------
# For the Repl on their laptop: it has no SearXNG, and this keeps its searches off other companies' servers. The words aren't stored or logged here.

class WebSearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    category: Literal["general", "images"] = "general"


@app.post("/api/search", dependencies=[Depends(rate_limit("web_search", 60))])
async def search_web(body: WebSearchIn):
    try:
        data = await web.raw_search(body.query, body.category)
    except (ToolError, ValueError):
        raise HTTPException(502, "the search isn't answering")
    keep = ("title", "url", "content", "publishedDate", "img_src")
    return {"answers": (data.get("answers") or [])[:2], "results": [{k: r.get(k) for k in keep if r.get(k)} for r in (data.get("results") or [])[:60] if isinstance(r, dict)]}


# ---------- skills ----------
# Their skills and the built-in ones (server/skills.py), for the app's Settings, Cerys Desktop's, and the "/" in the chat.

class SkillIn(BaseModel):
    description: str = Field(max_length=1000)
    text: str = Field(max_length=40_000)
    new: bool = False                        # refuse instead of replacing one they already have


class SkillSwitchIn(BaseModel):
    on: bool


def _skill(name: str):
    if (skill := skills.store().all().get(name)) is None:
        raise HTTPException(404, "no such skill")
    return skill


@app.get("/api/skills")
def list_skills():
    return {"items": skills.all_of_them()}


@app.get("/api/skills/{name}")
def get_skill(name: str):
    return skills.view(_skill(name), text=True)


@app.put("/api/skills/{name}", dependencies=[Depends(rate_limit("skills_write", 60))])
def put_skill(name: str, body: SkillIn):
    try:
        if body.new and skills.rules.slug(name) in skills.store().all():
            raise skills.Refused(f"there is a skill named '{skills.rules.slug(name)}' already")
        return skills.view(skills.store().save(name, memory._redact(body.description), memory._redact(body.text)), text=True)
    except (skills.Refused, OSError) as e:
        raise HTTPException(400, str(e))


@app.post("/api/skills/{name}/switch", dependencies=[Depends(rate_limit("skills_write", 60))])
def switch_skill(name: str, body: SkillSwitchIn):
    skills.store().switch(_skill(name).name, body.on)
    return skills.view(_skill(name))


@app.delete("/api/skills/{name}", dependencies=[Depends(rate_limit("skills_write", 60))])
def delete_skill(name: str):
    try:
        skills.store().remove(_skill(name).name)
    except (skills.Refused, OSError) as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


# ---------- scheduled tasks ("cronjobs") ----------

class ScheduleIn(BaseModel):
    repeat: Literal["once", "hourly", "daily", "weekday", "weekly"]
    time: str | None = Field(None, max_length=5)
    minute: int | None = Field(None, ge=0, le=59)
    weekday: int | None = Field(None, ge=0, le=6)
    at: str | None = Field(None, max_length=40)


class TaskIn(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    kind: Literal["command", "ai"]
    schedule: ScheduleIn
    command: str = Field("", max_length=4000)
    cwd: str = Field("", max_length=1000)
    prompt: str = Field("", max_length=4000)
    enabled: bool = True
    catch_up: bool = True
    notify: Literal["never", "on_fail", "always"] | None = None      # none: always for an AI task, on_fail for a command
    timeout_s: int = Field(300, ge=5, le=3600)
    approved: bool = False                                           # the second yes for one that can delete or send


class TaskUpdate(BaseModel):
    name: str | None = Field(None, max_length=120)
    schedule: ScheduleIn | None = None
    command: str | None = Field(None, max_length=4000)
    cwd: str | None = Field(None, max_length=1000)
    prompt: str | None = Field(None, max_length=4000)
    enabled: bool | None = None
    catch_up: bool | None = None
    notify: Literal["never", "on_fail", "always"] | None = None
    timeout_s: int | None = Field(None, ge=5, le=3600)
    approved: bool | None = None


class TasksEnabledIn(BaseModel):
    enabled: bool


def _task_error(e: scheduled.TaskError) -> HTTPException:
    return HTTPException(404 if isinstance(e, scheduled.TaskMissing) else 400, str(e))


@app.get("/api/tasks")
def tasks_list():
    return scheduled.list_tasks()


@app.put("/api/tasks/enabled", dependencies=[Depends(rate_limit("tasks_write", 30))])
def tasks_set_enabled(body: TasksEnabledIn):
    return {"ok": True, **scheduled.set_enabled(body.enabled)}


@app.post("/api/tasks", dependencies=[Depends(rate_limit("tasks_write", 30))])
def tasks_create(body: TaskIn):
    try:
        t = scheduled.create(body.name, body.kind, body.schedule.model_dump(exclude_none=True),
                             command=body.command, cwd=body.cwd, prompt=body.prompt,
                             enabled=body.enabled, catch_up=body.catch_up, notify=body.notify,
                             timeout_s=body.timeout_s, approved=body.approved)
    except scheduled.TaskError as e:
        raise _task_error(e)
    return {"ok": True, "task": t}


@app.put("/api/tasks/{tid}", dependencies=[Depends(rate_limit("tasks_write", 30))])
def tasks_update(tid: int, body: TaskUpdate):
    fields = body.model_dump(exclude_none=True)
    try:
        t = scheduled.update(tid, **fields)
    except scheduled.TaskError as e:
        raise _task_error(e)
    return {"ok": True, "task": t}


@app.delete("/api/tasks/{tid}")
def tasks_delete(tid: int):
    try:
        return {"ok": True, **scheduled.delete(tid)}
    except scheduled.TaskError as e:
        raise _task_error(e)


@app.post("/api/tasks/{tid}/run", dependencies=[Depends(rate_limit("tasks_run", 20))])
async def tasks_run(tid: int):
    try:
        return {"ok": True, **(await scheduled.run_now(tid))}
    except scheduled.TaskError as e:
        raise _task_error(e)


# ---------- reminders / push ----------

class ReminderIn(BaseModel):
    text: str = Field(min_length=1, max_length=500)
    when: str = Field(min_length=1, max_length=100)
    kind: Literal["reminder", "timer", "alarm"] = "reminder"


@app.get("/api/reminders")
def get_reminders():
    return {"items": db.list_reminders(200)}


@app.post("/api/reminders", dependencies=[Depends(rate_limit("reminders", 30))])
def make_reminder(body: ReminderIn):
    try:
        r = reminders.create(body.text, body.when, body.kind)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "item": r}


@app.delete("/api/reminders/{rid}")
def cancel_reminder(rid: int):
    if not db.delete_reminder(rid):
        raise HTTPException(404, "no such reminder")
    return {"ok": True}


@app.post("/api/reminders/{rid}/ack")
def ack_reminder(rid: int):
    if not db.get_reminder(rid):
        raise HTTPException(404, "no such reminder")
    db.mark_reminder_notified(rid)
    return {"ok": True}


class PushKeys(BaseModel):
    p256dh: str = Field(min_length=10, max_length=300)
    auth: str = Field(min_length=5, max_length=100)


class PushIn(BaseModel):
    endpoint: str = Field(min_length=10, max_length=2000)
    keys: PushKeys


@app.get("/api/push/key")
def push_key():
    return {"public_key": push.public_key()}


@app.get("/api/push/status")
def push_status():
    return {"subscriptions": len(db.list_push_subscriptions())}


@app.post("/api/push/subscribe", dependencies=[Depends(rate_limit("push", 20))])
def push_subscribe(body: PushIn):
    if not body.endpoint.startswith("https://"):
        raise HTTPException(400, "push endpoint must be https")
    db.add_push_subscription(body.endpoint, body.keys.p256dh, body.keys.auth)
    return {"ok": True}


class PushUnsubIn(BaseModel):
    endpoint: str = Field(min_length=10, max_length=2000)


@app.post("/api/push/unsubscribe")
def push_unsubscribe(body: PushUnsubIn):
    db.delete_push_subscription(body.endpoint)
    return {"ok": True}


@app.post("/api/push/test", dependencies=[Depends(rate_limit("push_test", 5))])
async def push_test():
    sent = await run_in_threadpool(push.notify, "Cerys", "Notifications are working.",
                                   tag="cerys-test")
    if not sent:
        raise HTTPException(400, "no notification subscription yet")
    return {"ok": True, "sent": sent}


# ---------- notes / files screen ----------

class NoteIn(BaseModel):
    text: str = Field(max_length=library.MAX_TEXT)


class FileIn(BaseModel):
    path: str = Field(min_length=1, max_length=500)
    text: str = Field(max_length=library.MAX_TEXT)


class FolderIn(BaseModel):
    path: str = Field(min_length=1, max_length=500)


def _library_error(e: Exception):
    if isinstance(e, FileNotFoundError):
        raise HTTPException(404, str(e))
    raise HTTPException(400, str(e))


@app.get("/api/notes", dependencies=[Depends(rate_limit("library_read", 120))])
def notes_list():
    return {"items": library.list_notes()}


@app.get("/api/notes/{slug}", dependencies=[Depends(rate_limit("library_read", 120))])
def note_get(slug: str):
    try:
        return {"name": slug, "text": library.read_note(slug)}
    except (ValueError, ToolError, OSError) as e:
        _library_error(e)


@app.put("/api/notes/{slug}", dependencies=[Depends(rate_limit("library_write", 60))])
def note_put(slug: str, body: NoteIn):
    try:
        library.write_note(slug, body.text)
    except (ValueError, ToolError, OSError) as e:
        _library_error(e)
    return {"ok": True}


@app.delete("/api/notes/{slug}", dependencies=[Depends(rate_limit("library_write", 60))])
def note_delete(slug: str):
    try:
        if not library.delete_note(slug):
            raise HTTPException(404, "note not found")
    except (ValueError, ToolError, OSError) as e:
        _library_error(e)
    return {"ok": True}


@app.get("/api/files", dependencies=[Depends(rate_limit("library_read", 120))])
def files_list(path: str = ""):
    try:
        return library.list_files(path)
    except (ValueError, ToolError, FileNotFoundError, OSError) as e:
        _library_error(e)


@app.get("/api/files/content", dependencies=[Depends(rate_limit("library_read", 120))])
def file_get(path: str):
    try:
        return {"path": path, "text": library.read_file(path)}
    except (ValueError, ToolError, IsADirectoryError, FileNotFoundError, OSError) as e:
        _library_error(e)


@app.put("/api/files/content", dependencies=[Depends(rate_limit("library_write", 60))])
def file_put(body: FileIn):
    try:
        library.write_file(body.path, body.text)
    except (ValueError, ToolError, IsADirectoryError, OSError) as e:
        _library_error(e)
    return {"ok": True}


@app.delete("/api/files", dependencies=[Depends(rate_limit("library_write", 60))])
def file_delete(path: str):
    try:
        if not library.delete_file(path):
            raise HTTPException(404, "file not found")
    except (ValueError, ToolError, OSError) as e:
        _library_error(e)
    return {"ok": True}


@app.post("/api/files/folder", dependencies=[Depends(rate_limit("library_write", 60))])
def folder_make(body: FolderIn):
    try:
        library.make_folder(body.path)
    except (ValueError, ToolError, OSError) as e:
        _library_error(e)
    return {"ok": True}


# ---------- pending actions + coding jobs ----------

class ProjectIn(BaseModel):
    name: str = Field(min_length=1, max_length=40)
    path: str = Field(min_length=1, max_length=500)


@app.get("/api/pending")
def pending_list():
    # Expired cards disappear from the list (and are marked expired) instead of sitting there until a tap returns 410.
    cutoff = time.time() - PRIVACY["pending_hours"] * 3600
    db.expire_pending(cutoff)
    items = []
    for item in db.list_pending("pending", 50):
        try:
            item["args"] = json.loads(item["args"] or "{}")
        except ValueError:                             # cut off by an older version: it can't be run, and must not hide the others
            db.resolve_pending(item["id"], "failed")
            continue
        items.append(item)
        item["via"] = item["args"].pop("_via", "")     # "telegram": asked from there, and the card says so
        item["status_text"] = REGISTRY[item["tool"]].status if item["tool"] in REGISTRY else item["tool"]
    return {"items": items}


@app.post("/api/pending/{pid}/confirm", dependencies=[Depends(rate_limit("confirm", 30))])
async def pending_confirm(pid: int):
    item = db.get_pending(pid)
    if not item:
        raise HTTPException(404, "no such pending action")
    if item["status"] == "expired":
        raise HTTPException(410, "this request has expired; ask again")
    if item["status"] != "pending":
        raise HTTPException(409, f"this action is already {item['status']}")
    if time.time() - item["created"] > PRIVACY["pending_hours"] * 3600:
        db.resolve_pending(pid, "expired")
        raise HTTPException(410, "this request has expired; ask again")
    tool = REGISTRY.get(item["tool"])
    # needs_confirmation: always asks (jobs). confirm_if: asks per call (hands' run_command, fetch_url after a
    # private read). Both kinds are confirmable here; run_confirmed() applies the same rule.
    try:
        args = json.loads(item["args"] or "{}")
    except ValueError:
        args = {}
    if not can_confirm(tool, args):
        raise HTTPException(400, "that action is not confirmable")
    if not db.claim_pending(pid):                      # a second tap, here or on another device
        raise HTTPException(409, "that was just confirmed or cancelled")
    made = attachments.begin()                         # a file she was allowed to make goes with the conversation it was asked in
    try:
        ok, result, summary = await run_confirmed(item["tool"], args, item["conversation_id"])
    except Exception as e:
        log.exception("confirm failed")
        db.finish_pending(pid, "failed")
        raise HTTPException(400, str(e)[:300])
    db.finish_pending(pid, "done" if ok else "failed")
    cid = item.get("conversation_id")
    can_continue = bool(cid and db.conversation_exists(cid))
    file = made.pop() if made else None
    if can_continue:
        llm.record_confirmed(cid, pid, item["tool"], {k: v for k, v in args.items() if k not in ("_shown", "_via")}, result, file)
    elif file:
        attachments.STORE.delete([file["id"]])
    return {"ok": ok, "result": result, "summary": summary, "conversation_id": cid, "can_continue": can_continue,
            "file": attachments.public(file) if file and can_continue else None}


@app.post("/api/pending/{pid}/cancel")
def pending_cancel(pid: int):
    if db.resolve_pending(pid, "cancelled"):
        return {"ok": True}
    item = db.get_pending(pid)
    if not item:
        raise HTTPException(404, "no such pending action")
    if item["status"] == "running":
        raise HTTPException(409, "too late to cancel: it is already running")
    if item["status"] in ("cancelled", "expired"):
        return {"ok": True, "status": item["status"]}             # idempotent: already gone
    raise HTTPException(404, "no such pending action")


@app.get("/api/jobs/projects")
def job_projects():
    return {"items": jobs.list_projects(), "agents": jobs.agent_names()}


@app.post("/api/jobs/projects", dependencies=[Depends(rate_limit("jobs_write", 20))])
def job_project_add(body: ProjectIn):
    try:
        return {"ok": True, "item": jobs.add_project(body.name, body.path)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/jobs/projects/{name}")
def job_project_remove(name: str):
    if not jobs.remove_project(name):
        raise HTTPException(404, "no such project")
    return {"ok": True}


def _public_job(j: dict) -> dict:
    return {k: v for k, v in j.items() if k != "prompt"}


@app.get("/api/jobs")
def job_list():
    return {"items": [_public_job(j) for j in db.list_jobs(50)], "enabled": jobs.enabled()}


class JobAskIn(BaseModel):
    text: str = Field(min_length=1, max_length=8000)
    session: str = Field(pattern=r"^[a-z0-9-]{1,40}$")


@app.post("/api/jobs/ask", dependencies=[Depends(rate_limit("jobs_write", 20))])
async def job_ask_for(body: JobAskIn):
    """Both Repls hand over a message that asks for a coding job (desk/cerys.py). `handled` false: it is hers to answer."""
    done = await job_ask.handle(body.text, f"desk-{body.session}")
    return {"handled": done is not None, "say": done["say"] if done else "", "waiting": bool(done and done["waiting"]),
            "pending": (done or {}).get("pending") or 0}


@app.get("/api/jobs/{jid}")
def job_get(jid: int):
    try:
        return {"item": _public_job(jobs.status(jid))}
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.get("/api/jobs/{jid}/logs")
def job_get_logs(jid: int):
    try:
        return {"text": jobs.logs(jid)}
    except ValueError as e:
        raise HTTPException(404, str(e))


@app.get("/api/jobs/{jid}/stream")
def job_stream(jid: int):
    """Live log tail for the job sheet: SSE over fetch (EventSource can't send the token)."""
    try:
        jobs.status(jid)
    except ValueError as e:
        raise HTTPException(404, str(e))

    async def gen():
        offset = 0
        last = time.monotonic()
        while True:
            try:
                text, offset, job = await asyncio.to_thread(jobs.log_chunk, jid, offset)
            except ValueError:
                break
            state = job.get("status")
            if text or state not in ("starting", "running"):
                yield "data: " + json.dumps({"id": jid, "status": state, "text": text}) + "\n\n"
                last = time.monotonic()
            elif time.monotonic() - last > 15:
                yield ": ping\n\n"
                last = time.monotonic()
            if state not in ("starting", "running"):
                yield "event: end\ndata: {}\n\n"
                break
            await asyncio.sleep(0.5)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


class SteerIn(BaseModel):
    instruction: str = Field(min_length=1, max_length=4000)


@app.post("/api/jobs/{jid}/steer", dependencies=[Depends(rate_limit("jobs_write", 20))])
def job_steer(jid: int, body: SteerIn):
    try:
        new = jobs.steer_job(jid, body.instruction)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except jobs.JobConflict as e:
        raise HTTPException(409, str(e))
    except ValueError as e:
        msg = str(e)
        raise HTTPException(500 if msg.startswith("could not start the job") else 400, msg)
    except RuntimeError as e:
        raise HTTPException(500, str(e)[:300])
    return {"ok": True, "job": _public_job(new)}


@app.post("/api/jobs/{jid}/stop", dependencies=[Depends(rate_limit("jobs_write", 20))])
def job_stop(jid: int):
    try:
        return {"ok": True, "result": jobs.stop_job(jid)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/jobs/{jid}", dependencies=[Depends(rate_limit("jobs_write", 20))])
def job_delete(jid: int):
    if not jobs.cleanup_job(jid):
        raise HTTPException(404, "no such job")
    return {"ok": True}


# ---------- PWA shell ----------

def _page_policy() -> str:
    """What the app's page may load: only this app's own files, and nobody may put it in a frame. A second wall behind chat-words.js, which draws
    her words as text: script that got in anyway couldn't run or send anything away. The page's one inline script is allowed by its sum."""
    page = (WEB / "index.html").read_text(encoding="utf-8")
    sums = " ".join("'sha256-" + base64.b64encode(hashlib.sha256(s.encode()).digest()).decode() + "'" for s in re.findall(r"<script>(.*?)</script>", page, re.S))
    return (f"default-src 'none'; script-src 'self' {sums}; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; media-src 'self' blob: data:; "
            "connect-src 'self' blob:; worker-src 'self' blob:; manifest-src 'self'; font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")


@app.get("/")
def index():
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-cache", "Content-Security-Policy": _page_policy(),
                                                     "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                                                     "X-Frame-Options": "DENY"})


@app.get("/index.html")
def index_html_alias():
    # StaticFiles would serve index.html directly without CSP/frame headers; always send it to the protected route.
    return RedirectResponse("/", status_code=307)


@app.middleware("http")
async def _static_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    if str(response.headers.get("content-type") or "").lower().startswith("text/html"):
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Content-Security-Policy", _page_policy())
        response.headers.setdefault("Cache-Control", "no-cache")
    return response


@app.get("/sw.js")
def service_worker():
    # A service worker must never be stale: the browser checks it on every visit.
    return FileResponse(WEB / "sw.js", media_type="application/javascript",
                        headers={"Cache-Control": "no-cache", "Service-Worker-Allowed": "/"})


app.include_router(cerys_app_router)
app.include_router(models_router)
app.include_router(agents_router)
app.include_router(telegram.router)
app.mount("/", StaticFiles(directory=WEB), name="web")
