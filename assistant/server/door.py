"""The model door: her brain as a model for the owner's other local tools (the think tank, an editor).

One brain, one model. GET /v1/models and POST /v1/chat/completions speak the OpenAI API, so anything that can talk
to OpenAI (or to Ollama's /v1) can use her. Every call goes to her engine and the model /model picked, with the same
GPU hand-off and wake-up the phone gets.

What it is not: no hands (the caller passes its own tool schemas and tool results and runs its own tools), no memory,
no persona, no conversation. A call is a plain completion; the door executes nothing and stores nothing.

Who may use it:
- Only this computer's own tools. A request that came through `tailscale serve` (it carries Tailscale or forwarding
  headers) or from anything but loopback is refused, and the phone's token doesn't open it.
- Each tool has its own model-only key: one file per tool in the keys folder (default ~/.config/cerys/keys,
  0700; `<name>.key`, 0600), made and revoked with scripts/model_keys.py. The brain keeps no copy of its own; a key
  file anyone else can read, or one that isn't the user's, is ignored.

Privacy: nothing is stored or logged (prompts, replies, which tool called). The Brain's activity feed gets kinds only:
a turn starts and ends and words are being written, with src "door" and the tool's name ("via").
"""
import asyncio
import hmac
import json
import logging
import os
import re
import stat
from pathlib import Path

import httpx
from fastapi import Request
from fastapi.responses import JSONResponse, StreamingResponse

from . import activity, llm
from .config import settings

log = logging.getLogger("assistant.door")
D = settings.get("door", {})
M = llm.M

PUBLIC_MODEL = "cerys"
# A name, "-mk-" and what is secret in it. Any name: a key made before the program was called something else still opens the door (2026-12-28: after her
# change of name every older key got a 401). scripts/check_private.py and desk/redact_rule.py know a key by the same shape.
KEY = re.compile(r"[a-z]{2,24}-mk-[A-Za-z0-9_-]{32,}")
KEY_NAME = re.compile(r"^[a-z][a-z0-9-]{0,23}$")
MAX_KEYS = 32
MAX_BODY = int(D.get("max_body_bytes", 4_000_000))
MAX_MESSAGES = int(D.get("max_messages", 256))
MAX_TOKENS = int(D.get("max_tokens", 16384))
MAX_WAITING = int(D.get("max_waiting", 8))
ROLES = frozenset({"system", "user", "assistant", "tool"})
EFFORTS = frozenset({"none", "low", "medium", "high"})
MAX_TOOLS = 128
LOOPBACK = {"127.0.0.1", "::1"}
# Headers a proxy in front of the brain adds (tailscale serve sets the Tailscale-* identity; any X-Forwarded-*/Forwarded
# means someone relayed the request). A tool on this computer talking to 127.0.0.1 sends none of them.
RELAYED = ("tailscale-user-login", "tailscale-user-name", "tailscale-user-profile-pic", "tailscale-headers-info",
           "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded", "x-real-ip")


class DoorError(ValueError):
    """A request the door won't pass on. The message is safe to send back (it never quotes the request)."""


def keys_dir() -> Path:
    return Path(os.environ.get("CERYS_DOOR_KEYS") or D.get("keys_dir") or "~/.config/cerys/keys").expanduser()


def is_local(request: Request) -> bool:
    """Straight from a process on this computer: loopback, and no proxy's headers."""
    if any(h in request.headers for h in RELAYED):
        return False
    return bool(request.client) and request.client.host in LOOPBACK


def _key_files() -> list[tuple[str, Path]]:
    try:
        entries = sorted(keys_dir().iterdir())
    except OSError:
        return []
    out = []
    for p in entries:
        if p.suffix == ".key" and KEY_NAME.match(p.stem):
            out.append((p.stem, p))
        if len(out) >= MAX_KEYS:
            break
    return out


def read_key(path: Path) -> str:
    """A key file's key, or "" when it isn't a safe, well-formed one (a symlink, someone else's, readable by others)."""
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            return ""
        value = path.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""
    return value if KEY.fullmatch(value) else ""


def key_owner(given: str) -> str | None:
    """The name of the tool whose key this is, or None."""
    if not KEY.fullmatch(given):
        return None
    owner = None
    for name, path in _key_files():
        key = read_key(path)
        if key and hmac.compare_digest(given.encode(), key.encode()) and owner is None:
            owner = name                          # keep comparing: the time taken doesn't say which key matched
    return owner


def error(status: int, message: str, kind: str = "invalid_request_error") -> JSONResponse:
    """The OpenAI error shape, so a tool's client shows the message."""
    return JSONResponse({"error": {"message": message, "type": kind, "code": status}}, status_code=status,
                        headers={"Cache-Control": "no-store"})


def models() -> dict:
    return {"object": "list", "data": [{"id": PUBLIC_MODEL, "object": "model", "created": 0, "owned_by": "cerys",
                                        "root": llm.place()[2]}]}


def _number(body: dict, name: str, lo: float, hi: float) -> float | None:
    v = body.get(name)
    if v is None:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi:
        raise DoorError(f"{name} must be a number from {lo} to {hi}")
    return v


def _content(value) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):                   # [{"type": "text", "text": ...}, ...]
        parts = []
        for part in value:
            if not isinstance(part, dict) or part.get("type") != "text" or not isinstance(part.get("text"), str):
                raise DoorError("messages may hold text only")
            parts.append(part["text"])
        return "".join(parts)
    if value is None:
        return ""
    raise DoorError("a message's content must be text")


def _tool_name(value) -> str:
    if not isinstance(value, str) or not re.match(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$", value):
        raise DoorError("a tool function needs a name (letters, digits, _ . -, up to 64)")
    return value


def _tool_calls(value) -> list[dict]:
    if not isinstance(value, list) or len(value) > MAX_TOOLS:
        raise DoorError("tool_calls must be a list of at most 128 calls")
    calls = []
    for call in value:
        if not isinstance(call, dict):
            raise DoorError("each tool call must be an object")
        fn = call.get("function")
        if not isinstance(fn, dict):
            raise DoorError("a tool call needs a function")
        name = _tool_name(fn.get("name"))
        args = fn.get("arguments", "")
        if isinstance(args, dict):
            args = json.dumps(args, separators=(",", ":"))
        if not isinstance(args, str):
            raise DoorError("a tool call's arguments must be a string or an object")
        cid = call.get("id")
        if not isinstance(cid, str) or not cid or len(cid) > 128:
            raise DoorError("a tool call needs an id")
        calls.append({"id": cid, "type": "function", "function": {"name": name, "arguments": args}})
    return calls


def _clean_tools(value) -> list[dict]:
    """The caller's own OpenAI-style tool schemas, passed to her model unchanged (nothing is executed here)."""
    if not isinstance(value, list) or not value or len(value) > MAX_TOOLS:
        raise DoorError(f"tools must be a list of 1 to {MAX_TOOLS} tool schemas")
    tools = []
    for tool in value:
        if not isinstance(tool, dict) or tool.get("type") != "function":
            raise DoorError("each tool must be type function")
        fn = tool.get("function")
        if not isinstance(fn, dict):
            raise DoorError("each tool needs a function")
        name = _tool_name(fn.get("name"))
        desc = fn.get("description", "")
        if desc is not None and not isinstance(desc, str):
            raise DoorError("a tool description must be text")
        params = fn.get("parameters", {"type": "object", "properties": {}})
        if not isinstance(params, dict):
            raise DoorError("a tool's parameters must be a JSON schema object")
        clean = {"type": "function", "function": {"name": name, "parameters": params}}
        if isinstance(desc, str) and desc:
            clean["function"]["description"] = desc
        if "strict" in fn:
            clean["function"]["strict"] = bool(fn["strict"])
        tools.append(clean)
    return tools


def _tool_choice(value):
    if value in ("auto", "none", "required"):
        return value
    if isinstance(value, dict) and value.get("type") == "function" and isinstance(value.get("function"), dict):
        return {"type": "function", "function": {"name": _tool_name(value["function"].get("name"))}}
    raise DoorError("tool_choice must be auto, none, required or one named function")


def clean_request(body) -> dict:
    """What goes to her engine: her model, the messages as text, the caller's tool schemas, the sampling settings."""
    if not isinstance(body, dict):
        raise DoorError("the body must be a JSON object")
    if body.get("functions") is not None:
        raise DoorError("use OpenAI tools, not the legacy functions field")
    msgs = body.get("messages")
    if not isinstance(msgs, list) or not msgs or len(msgs) > MAX_MESSAGES:
        raise DoorError(f"messages must be a list of 1 to {MAX_MESSAGES}")
    messages = []
    for m in msgs:
        if not isinstance(m, dict) or m.get("role") not in ROLES:
            raise DoorError("each message needs a role: system, user, assistant or tool")
        role = m["role"]
        if role == "tool":
            if not isinstance(m.get("tool_call_id"), str) or not m["tool_call_id"]:
                raise DoorError("a tool message needs a tool_call_id")
            entry = {"role": "tool", "content": _content(m.get("content")),
                     "tool_call_id": m["tool_call_id"]}
            if isinstance(m.get("name"), str) and m["name"]:
                entry["name"] = m["name"][:128]
            messages.append(entry)
            continue
        content = _content(m.get("content"))
        if role == "assistant" and m.get("tool_calls") is not None:
            entry = {"role": "assistant", "content": content, "tool_calls": _tool_calls(m["tool_calls"])}
            if m.get("name") and isinstance(m["name"], str):
                entry["name"] = m["name"][:128]
            messages.append(entry)
            continue
        if content == "" and role == "assistant" and m.get("content") is None:
            content = ""
        messages.append({"role": role, "content": content})
    out = {"model": llm.model_name(), "messages": messages, "stream": bool(body.get("stream"))}
    tools = body.get("tools")
    if tools is not None:
        out["tools"] = _clean_tools(tools)
        if body.get("tool_choice") is not None:
            choice = _tool_choice(body.get("tool_choice"))
            out["tool_choice"] = choice
    elif body.get("tool_choice") not in (None, "none"):
        raise DoorError("tool_choice needs tools")
    t = _number(body, "temperature", 0, 2)
    out["temperature"] = M["temperature"] if t is None else t
    p = _number(body, "top_p", 0, 1)
    out["top_p"] = M.get("top_p", 0.95) if p is None else p
    for name in ("presence_penalty", "frequency_penalty"):
        v = _number(body, name, -2, 2)
        if v is not None:
            out[name] = v
    n = body.get("max_completion_tokens", body.get("max_tokens"))
    if n is not None:
        if isinstance(n, bool) or not isinstance(n, int) or n < 1:
            raise DoorError("max_tokens must be a whole number above 0")
        out["max_tokens"] = min(n, MAX_TOKENS)
    stop = body.get("stop")
    if isinstance(stop, str):
        out["stop"] = [stop]
    elif isinstance(stop, list) and len(stop) <= 4 and all(isinstance(s, str) for s in stop):
        out["stop"] = stop
    elif stop is not None:
        raise DoorError("stop must be a string or up to 4 strings")
    seed = body.get("seed")
    if isinstance(seed, int) and not isinstance(seed, bool):
        out["seed"] = seed
    fmt = body.get("response_format")
    if isinstance(fmt, dict) and fmt.get("type") in ("json_object", "text"):
        out["response_format"] = {"type": fmt["type"]}
    elif fmt is not None:
        raise DoorError("response_format may be json_object or text")
    effort = body.get("reasoning_effort")
    if effort is not None and effort not in EFFORTS:
        raise DoorError("reasoning_effort may be none, low, medium or high")
    out["reasoning_effort"] = effort or ("none" if not M.get("thinking", False) else "medium")
    if out["stream"]:
        out["stream_options"] = {"include_usage": True}
    return out


# One call at a time on her engine; the rest wait their turn (at most MAX_WAITING, then 429).
_gate = asyncio.Semaphore(1)
_state = {"active": 0, "waiting": 0}


def active() -> int:
    return _state["active"]


def _strip_think(text):
    if not isinstance(text, str):
        return text
    s = llm.ThinkStripper()
    return (s.feed(text) + s.flush()).strip() if "<think>" in text else text


def _publish(kind: str, via: str, **extra) -> None:
    activity.publish({"kind": kind, "src": "door", "via": via, **extra})


def _engine_error(status: int, data) -> str:
    """Her engine's own short error message (about the request, e.g. too long), or just its status."""
    msg = ""
    if isinstance(data, dict):
        err = data.get("error")
        msg = err.get("message") if isinstance(err, dict) else err if isinstance(err, str) else data.get("detail")
    return f"her engine said {status}" + (f": {msg[:200]}" if isinstance(msg, str) and msg else "")


async def _aim(body: dict) -> tuple[str, dict]:
    """The model on this computer that answers programs now, made ready: her engine, or the one a runner has for her (llm.place). A
    model that runs somewhere else never answers here."""
    base, heads, body["model"], entry = llm.place()
    if entry:
        effort = body.pop("reasoning_effort", "none")
        body.update(llm.runners.extras(entry, "off" if effort == "none" else effort))
    await llm.ensure_engine(entry)
    return base, heads


async def chat(request: Request):
    via = getattr(request.state, "door_client", "tool")
    raw = await request.body()
    if len(raw) > MAX_BODY:
        return error(413, f"the request is over {MAX_BODY // 1_000_000} MB")
    try:
        body = clean_request(json.loads(raw))
    except (ValueError, UnicodeDecodeError) as e:
        return error(400, str(e) if isinstance(e, DoorError) else "the body isn't JSON")
    if _state["waiting"] >= MAX_WAITING:
        return error(429, "too many calls waiting for her; try again shortly", "rate_limit_error")
    if body["stream"]:
        return StreamingResponse(_stream(body, via), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
    async with _turn(via):
        try:
            base, heads = await _aim(body)
        except llm.runners.RunnerError as e:
            _publish("error", via)
            return error(503, str(e), "server_error")
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=10), trust_env=False) as c:
                r = await c.post(f"{base}/chat/completions", json=body, headers=heads)
        except httpx.HTTPError as e:
            log.warning("door: her engine didn't answer (%s)", type(e).__name__)
            _publish("error", via)
            return error(503, "her engine isn't answering", "server_error")
        try:
            data = r.json()
        except ValueError:
            data = None
        if r.status_code != 200 or not isinstance(data, dict):
            log.warning("door: her engine returned %s", r.status_code)
            _publish("error", via)
            # The request's own fault (too long, bad values) goes back as is; anything else is the door's problem.
            status = r.status_code if r.status_code in (400, 413, 422) else 502
            return error(status, _engine_error(r.status_code, data),
                         "invalid_request_error" if status != 502 else "server_error")
        data["model"] = PUBLIC_MODEL
        for choice in data.get("choices") or []:
            msg = choice.get("message") if isinstance(choice, dict) else None
            if isinstance(msg, dict):
                msg["content"] = _strip_think(msg.get("content"))
        n = (data.get("usage") or {}).get("completion_tokens")
        if isinstance(n, int) and n > 0:
            _publish("tokens", via, n=n)
        return JSONResponse(data, headers={"Cache-Control": "no-store"})


class _turn:
    """Waits for the gate, then reports the turn to the Brain (start, end) and counts it as busy."""

    def __init__(self, via: str):
        self.via = via

    async def __aenter__(self):
        _state["waiting"] += 1
        try:
            await _gate.acquire()
        finally:
            _state["waiting"] -= 1
        _state["active"] += 1
        _publish("turn", self.via, phase="start")
        return self

    async def __aexit__(self, *exc):
        _state["active"] -= 1
        _gate.release()
        _publish("turn", self.via, phase="end")
        return False


def _sse(obj) -> str:
    return f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"


async def _stream(body: dict, via: str):
    async with _turn(via):
        try:
            base, heads = await _aim(body)
        except llm.runners.RunnerError as e:
            _publish("error", via)
            yield _sse({"error": {"message": str(e), "type": "server_error"}})
            yield "data: [DONE]\n\n"
            return
        tokens = activity.Tokens("door", via=via)
        stripper = llm.ThinkStripper()
        try:
            async with httpx.AsyncClient(timeout=httpx.Timeout(600, connect=10), trust_env=False) as c:
                async with c.stream("POST", f"{base}/chat/completions", json=body, headers=heads) as r:
                    if r.status_code != 200:
                        try:
                            data = json.loads(await r.aread())
                        except ValueError:
                            data = None
                        log.warning("door: her engine returned %s", r.status_code)
                        _publish("error", via)
                        yield _sse({"error": {"message": _engine_error(r.status_code, data), "type": "server_error"}})
                        yield "data: [DONE]\n\n"
                        return
                    async for line in r.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        payload = line[5:].strip()
                        if payload == "[DONE]":
                            break
                        try:
                            chunk = json.loads(payload)
                        except ValueError:
                            continue
                        chunk["model"] = PUBLIC_MODEL
                        for choice in chunk.get("choices") or []:
                            delta = choice.get("delta") if isinstance(choice, dict) else None
                            if isinstance(delta, dict) and isinstance(delta.get("content"), str):
                                delta["content"] = stripper.feed(delta["content"])
                                if delta["content"]:
                                    tokens.add()
                        yield _sse(chunk)
                    tail = stripper.flush()
                    if tail:
                        yield _sse({"object": "chat.completion.chunk", "model": PUBLIC_MODEL,
                                    "choices": [{"index": 0, "delta": {"content": tail}, "finish_reason": None}]})
                    yield "data: [DONE]\n\n"
        except httpx.HTTPError as e:
            log.warning("door: her engine didn't answer (%s)", type(e).__name__)
            _publish("error", via)
            yield _sse({"error": {"message": "her engine isn't answering", "type": "server_error"}})
            yield "data: [DONE]\n\n"
        finally:
            tokens.flush()
