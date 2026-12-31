"""LLM providers for Cerys (Cerys desk): her engine, Ollama, and models behind an API.

  * cerys  — her engine: the brain's pinned Strata on 127.0.0.1:8191 (OpenAI-compatible, native tools, thinking). One
             brain, one model: the model is whatever her engine runs now (engine.json's model_name), the same for the
             phone, Cerys Desktop and the REPL. /model lists and switches it through ../scripts/use_model.py (her_models,
             switch_model); every request asks for the engine's current model, so a switch made elsewhere is followed.
  * ollama — local models via /api/chat (CERYS_MODEL=ollama:<model>). Native tool-calling
             models get a real JSON tool schema; models without tool support fall back to prompt mode (fenced
             ```tool blocks, parsed by parsing.py). /model never offers them.
  * api    — an entry of ../scripts/api_models.py. Either a model that Ollama or llama.cpp runs on this computer for her
             (../scripts/runners.py): that one is used by everything, like her engine. Or one the owner added by its address and
             key: it may run somewhere else, so only a frontend the owner is talking in uses it (follow_api), and only for a
             conversation started for it (may_send).
"""

import contextlib
import importlib.util
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import requests

import config
import net_ledger
import safety
from parsing import RepeatHold, extract_tool_calls, detect_degeneration, once, wants_repeats, written_calls_quoted

DEFAULT_MODEL = config.parse_model(config.DEFAULT_MODEL)   # ("cerys", her engine's model)

# Local engines and Ollama are loopback: never send their traffic through an environment proxy.
_LOCAL_HTTP = None


def _local_http():
    global _LOCAL_HTTP
    factory = getattr(requests, "Session", None)
    if factory is None:                 # a test stand-in for the requests module
        return requests
    if _LOCAL_HTTP is None:
        _LOCAL_HTTP = factory()
        _LOCAL_HTTP.trust_env = False
    return _LOCAL_HTTP

# UI hook: cerys.py replaces this to print provider notices through rich.
notice = lambda text: print(text)

# Capability cache: {(provider, id): {"tools": bool, "thinking": bool}}
_caps_cache: dict = {}


def _shown_context_limit(data: dict) -> int | None:
    """The model's own declared context window from /api/show (model_info or details), if it says one."""
    found = []
    for section in ("model_info", "details"):
        info = data.get(section)
        if not isinstance(info, dict):
            continue
        for key, value in info.items():
            if (key == "context_length" or str(key).endswith(".context_length")) and isinstance(value, int) and value > 0:
                found.append(value)
    return max(found) if found else None


class LLMError(Exception):
    """A provider-level failure. If the failing model isn't the local default,
    chat_with_fallback will retry on the default. `again`: whether the same request may help."""

    def __init__(self, *args, again: bool = True):
        super().__init__(*args)
        self.again = again


# ---------------------------------------------------------------------------
# Capabilities & model listing
# ---------------------------------------------------------------------------
def capabilities(model: tuple[str, str]) -> dict:
    provider, mid = model
    key = (provider, mid)
    if key in _caps_cache:
        return _caps_cache[key]
    caps = {"tools": False, "thinking": False}
    if provider == "api":                    # what the test found when the owner added it; may change, so not cached
        entry = api_models.get(mid)
        return {"tools": bool(entry and entry["tools"]), "thinking": bool(entry and entry["runner"] and entry["thinking"])}
    if provider == "cerys":                  # her engine: native tools, Qwen4 thinking levels
        caps = {"tools": True, "thinking": True}
        _caps_cache[key] = caps
        return caps
    if provider == "ollama":
        url = f"{config.load()['ollama_url']}/api/show"
        payload = {"model": mid}
        try:
            r = _local_http().post(url, json=payload, timeout=15)
            r.raise_for_status()
            data = r.json() or {}
            model_caps = data.get("capabilities", []) or []
            caps["tools"] = "tools" in model_caps
            caps["thinking"] = "thinking" in model_caps
            limit = _shown_context_limit(data)
            if limit:
                caps["context_length"] = limit
            net_ledger.record_url(
                url, "cerys.llm.capabilities", "internal",
                bytes_sent=len(json.dumps(payload).encode("utf-8")),
                outcome="ok",
            )
        except Exception:
            net_ledger.record_url(
                url, "cerys.llm.capabilities", "internal",
                bytes_sent=len(json.dumps(payload).encode("utf-8")),
                outcome="error",
            )
    _caps_cache[key] = caps
    return caps


# ---------------------------------------------------------------------------
# Her model: one brain, one model (switched for the phone, Cerys Desktop and the REPL at once)
# ---------------------------------------------------------------------------
_CERYS_MAIN = Path(__file__).resolve().parent.parent       # ~/cerys: the brain, and scripts/use_model.py
_engine_conf = {"path": None, "mtime": None, "name": None}


def _engine_config_path(cfg: dict) -> Path:
    """engine.json, beside the engine key (CERYS_ENGINE_CONFIG in tests)."""
    return config.engine_config_path(cfg)


def cerys_model_id(cfg: dict | None = None, fresh: bool = False) -> str:
    """The model her engine runs now (engine.json's model_name), re-read when the file changes; the built-in default
    before her engine has been set up. An engine on another computer is asked instead (`fresh`: right now)."""
    cfg = cfg or config.load()
    if not config.engine_is_here(cfg) and (name := config.far_engine(cfg, fresh)["model"]):
        return name
    p = _engine_config_path(cfg)
    try:
        mtime = p.stat().st_mtime_ns
        if (_engine_conf["path"], _engine_conf["mtime"]) != (p, mtime):
            name = json.loads(p.read_text(encoding="utf-8")).get("model_name")
            _engine_conf.update(path=p, mtime=mtime, name=name if isinstance(name, str) and name else None)
    except (OSError, ValueError, AttributeError):
        _engine_conf.update(path=None, mtime=None, name=None)
    return _engine_conf["name"] or config.DEFAULT_MODEL_ID


# ---------- API models (../scripts/api_models.py): a model the owner added, which may run somewhere else ----------
def _load_script(name: str):
    spec = importlib.util.spec_from_file_location(f"cerys_{name}", _CERYS_MAIN / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


api_models = _load_script("api_models")
runners = _load_script("runners")                # Ollama and llama.cpp, for the entries they have
model_live = _load_script("model_live")
reading = _load_script("reading")                # how long a runner here reads before its first word
READING = reading.Progress()
reading_now = READING.view                       # for the terminal's waiting line and Cerys Desktop: {"share", "left_s", "text"} or None
model_store = _load_script("model_store")        # the owner's settings for each model (thinking, context)
job_words = _load_script("job_words")            # reads "start a coding job called X in Y"

# Only a frontend the owner is talking in follows an API model (CerysSession sets this). Headless runs, jobs and anything else
# that imports this file stay on this computer (the owner's choice: the phone and Cerys Desktop yes, programs no): on her engine, or on the model
# that a runner here has.
follow_api = False


def _followed() -> dict | None:
    """The active entry, if this process may use it."""
    entry = api_models.active()
    return entry if entry and (follow_api or entry["runner"]) else None

# Bound by cerys.py: raises LLMError unless this conversation was started for exactly this model. Unbound means refuse, so no
# code path can send a conversation out by accident.
def may_send(ident: str) -> None:
    raise LLMError("this conversation was not started for a model outside this computer")


def live_model(model: tuple[str, str]) -> tuple[str, str]:
    """A session's model as it is right now, wherever it was switched: the active API model, or the one her engine runs."""
    if model[0] not in ("cerys", "api"):
        return model
    if entry := _followed():
        return ("api", entry["id"])
    return ("cerys", cerys_model_id())


def is_local(model: tuple[str, str]) -> bool:
    """Whether what is said to this model stays on this computer (or, for Ollama, on the owner's own box)."""
    if model[0] == "api":
        entry = api_models.get(model[1])
        return entry is not None and not api_models.remote(entry)
    return config.is_local(model[0])


def model_title(model: tuple[str, str]) -> str:
    entry = api_models.get(model[1]) if model[0] == "api" else None
    return entry["title"] if entry else model[1]


def runs_on(model: tuple[str, str]) -> str:
    """"Ollama" or "llama.cpp", when one of them runs this model here for her; else ""."""
    entry = api_models.get(model[1]) if model[0] == "api" else None
    return runners.TITLES[entry["runner"]] if entry and entry["runner"] else ""


def has_engine() -> bool:
    """Whether her own engine was ever set up here (else she needs Ollama or llama.cpp)."""
    return _engine_config_path(config.load()).exists()


def _api_context() -> int | None:
    entry = _followed()
    return entry["context"] if entry else None


config.api_context = _api_context


def _model_context(cfg: dict) -> int | None:
    entry = _followed()
    return model_store.pref(entry["id"] if entry else cerys_model_id(cfg))["context"]


config.model_context = _model_context


class ModelSwitchError(Exception):
    """/model couldn't list or switch; the message is meant for the owner. `consent`: what they have to agree to first."""

    def __init__(self, message: str, consent: str = ""):
        super().__init__(message)
        self.consent = consent


def _use_model_cmd(args: list[str], script_name: str = "use_model.py") -> list[str]:
    python = _CERYS_MAIN / ".venv" / "bin" / "python"
    script = _CERYS_MAIN / "scripts" / script_name
    return [str(python if python.exists() else sys.executable), str(script), "--json", *args]


def _run_use_model(args: list[str], on_line=None, timeout: float = 3600, *, cmd: list[str] | None = None,
                   on_start=None) -> dict:
    """Run ../scripts/use_model.py --json: progress lines (stderr) go to on_line as they come, the result is the JSON
    on stdout. The one place a model is listed or switched, for every frontend. When her engine is on another computer the
    brain there runs the same script."""
    cmd = cmd or _use_model_cmd(args)
    if not config.engine_is_here(config.load()):
        return _run_on_brain(Path(cmd[1]).stem, cmd[3:], on_line, on_start)
    try:
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                cwd=str(_CERYS_MAIN))
    except OSError as e:
        raise ModelSwitchError(f"couldn't run scripts/use_model.py ({_short_error(e)})")

    if on_start:
        on_start(proc)                              # so the caller can stop it (terminate: the script cleans up)

    def pump() -> None:                             # progress, live (pinning a big model takes a minute or two)
        for line in proc.stderr:
            if on_line and line.strip():
                on_line(line.rstrip())

    reader = threading.Thread(target=pump, daemon=True)
    reader.start()
    try:
        proc.wait(timeout=timeout)                  # stdout is one short JSON line: it can't fill the pipe
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        raise ModelSwitchError("the model switch took too long and was stopped") from None
    reader.join(timeout=5)
    out = proc.stdout.read()
    try:
        data = json.loads(out.strip().splitlines()[-1]) if out.strip() else {}
    except ValueError:
        data = {}
    if not data.get("ok"):
        raise ModelSwitchError(data.get("error") or f"scripts/use_model.py failed (exit {proc.returncode})",
                               str(data.get("consent") or ""))
    return data


class _FarScript:
    """A script that runs on the main computer, for a caller that wants to stop it: like Popen, as far as it is used."""

    def __init__(self):
        self.holder, self.done = {}, False

    def poll(self):
        return 0 if self.done else None

    def terminate(self) -> None:
        from brain_link import close_stream
        close_stream(self.holder)                   # the brain notices, and stops the script the same way


def _run_on_brain(script: str, args: list[str], on_line=None, on_start=None) -> dict:
    """The same as _run_use_model, on the main computer (server/model_switch.py, POST /api/models/run): the laptop has no engine to look
    after. Only what that list allows; slots, folders, setting up a model and models that run elsewhere are chosen over there."""
    from brain_link import BrainClient, BrainError
    far, data = _FarScript(), None
    if on_start:
        on_start(far)
    try:
        for event in BrainClient(client="desk").stream("POST", "/api/models/run", {"script": script, "args": args}, holder=far.holder, read_timeout=60):
            if "line" in event and on_line:
                on_line(str(event["line"]))
            elif isinstance(event.get("result"), dict):
                data = event["result"]
    except BrainError as e:
        raise ModelSwitchError(str(e)) from None
    finally:
        far.done = True
        config.forget_far_engine()                  # it may run another model now
    if not (data or {}).get("ok"):
        raise ModelSwitchError((data or {}).get("error") or "the main computer stopped answering before it was done")
    if script == "model_tools" and args[0] == "pref":
        pref = data["pref"]                         # one brain: remembered there, and followed here
        try:
            model_store.set_pref(pref["name"], context=pref.get("context"))
        except (OSError, ValueError):
            pass
    return data


def her_models() -> dict:
    """{"current", "default", "models": her slots, "others": what else Ollama, llama.cpp or Strata could run here, "start"}."""
    return _run_use_model([], timeout=120)


def her_slots() -> dict:
    """{"current", "default", "previous", "slots", "models"}: her three slots, and every model to choose from."""
    return _run_use_model(["--slots"], timeout=120)


def set_slot(number: int, name: str | None, *, activate: bool = False, agreed: bool = False, on_line=None) -> dict:
    """Another model for a slot (None empties it). `activate` allows the switch that changing her active slot is."""
    if activate:
        _phone_is_idle()
    args = ["--clear-slot", str(number)] if name is None else ["--set-slot", str(number), name]
    return _run_use_model(args + (["--activate"] if activate else []) + (["--agreed"] if agreed else []), on_line=on_line)


def model_places(add: str | None = None, remove: str | None = None) -> dict:
    """The files and folders searched for models besides Strata's and Ollama's."""
    return _run_use_model(["--add-place", add] if add else ["--remove-place", remove] if remove else ["--places"], timeout=60)


def retry_model(name: str) -> dict:
    """Let a model that didn't work on its first switch be tried again."""
    return _run_use_model(["--retry", name], timeout=60)


def forget_model(name: str, on: str = "") -> dict:
    """Take a model of Ollama or llama.cpp off her list. The model itself stays. `on`: with which of the two, if she has it with both."""
    return _run_use_model(["--forget", name, *(["--on", on] if on else [])], timeout=120)


def plan_setup(ident: str) -> dict:
    """What setting up a model would do and need (../scripts/setup_model.py); changes nothing."""
    return _run_use_model([], timeout=180, cmd=_use_model_cmd(["plan", ident], "setup_model.py"))


def setup_model(ident: str, name: str = "", *, download: bool = False, on_line=None, on_start=None) -> dict:
    """Run Strata's own setup for a model. Without `download` it stops and says what it would fetch."""
    args = ["run", ident, *(["--name", name] if name else []), *(["--download"] if download else [])]
    return _run_use_model([], on_line=on_line, timeout=6 * 3600, cmd=_use_model_cmd(args, "setup_model.py"), on_start=on_start)


def model_tools(*args: str, on_line=None, on_start=None) -> dict:
    """../scripts/model_tools.py: load, unload, test, library, why, settings per model, history. For both Repls and Cerys Desktop."""
    if args[0] in ("unload", "test"):
        _phone_is_idle()
    return _run_use_model([], on_line=on_line, on_start=on_start, timeout=3 * 3600, cmd=_use_model_cmd(list(args), "model_tools.py"))


def _phone_is_idle() -> None:
    """Refuse a switch in the middle of an answer on the phone. Between two tool calls her engine is quiet, so only the
    brain knows. A brain that is off, or too old to say, isn't answering."""
    try:
        from brain_link import BrainClient
        busy = BrainClient().request("GET", "/api/health", timeout=3).get("busy") is True
    except Exception:  # noqa: BLE001 - a courtesy check, never a reason to fail
        return
    if busy:
        raise ModelSwitchError("she is answering on the phone or for a program; try again when she has finished")


def switch_model(target: str | None = None, *, default: bool = False, undo: bool = False, agreed: bool = False,
                 on: str = "", on_line=None) -> dict:
    """Switch her everywhere (phone, Cerys Desktop, REPL). target: a number as /model lists them, or a name. One she never used is tested first;
    `on` picks the program that runs it (ollama, llamacpp), when more than one can. A model that runs somewhere else raises ModelSwitchError with `consent`; `agreed` says the owner agreed to exactly that, this time."""
    _phone_is_idle()
    args = ["--default"] if default else ["--undo"] if undo else [str(target)]
    return _run_use_model(args + (["--on", on] if on else []) + (["--agreed"] if agreed else []), on_line=on_line)


# ---------------------------------------------------------------------------
# Her engine ("cerys"): the brain's Strata, shared with the phone
# ---------------------------------------------------------------------------
def _cerys_key(cfg: dict) -> str:
    """STRATA_API_KEY from the key file (0600, made by the brain's scripts/setup_engine.py). Never printed."""
    try:
        text = Path(os.path.expanduser(cfg.get("cerys_key_file") or "")).read_text(encoding="utf-8")
    except OSError:
        return ""
    for line in text.splitlines():
        if line.startswith("STRATA_API_KEY="):
            return line.split("=", 1)[1].strip()
    return ""


def _cerys_headers(cfg: dict) -> dict:
    key = _cerys_key(cfg)
    return {"Authorization": f"Bearer {key}"} if key else {}


# Her levels -> her engine's words ("none" switches thinking off; the engine maps medium per family).
CERYS_EFFORT = {"off": "none", "low": "low", "medium": "medium", "high": "high", "xhigh": "xhigh"}
_engine_checked = [0.0]


def _cerys_wake(cfg: dict) -> None:
    """One big model fits on the GPU: when her engine has unloaded itself (idle), ask Ollama to drop its model (the Think
    Tank's Oracle, or a local runner) before this request wakes her (the brain does the same, server/llm.py ensure_engine).
    At most every 10 s; never blocks a turn."""
    now = time.monotonic()
    if now - _engine_checked[0] < 10:
        return
    _engine_checked[0] = now
    try:
        if _local_http().get(f"{cfg['cerys_url']}/health", timeout=3).json().get("loaded"):
            return
        runners.make_room(api_models.models(), None)
        old = config.brain_unload_model()
        if old:
            _local_http().post("http://127.0.0.1:11434/api/generate", json={"model": old, "keep_alive": 0}, timeout=20)
    except Exception:
        pass


def _short_error(e: Exception) -> str:
    s = str(e)
    return s[:120] if len(s) > 120 else s


def _http_error_detail(e: Exception) -> str:
    """Best-effort: pull the upstream error message out of a failed response body."""
    try:
        raw = e.response.text
        return _parse_error_body(raw)
    except Exception:
        return ""


def _parse_error_body(raw: str) -> str:
    """Extract a human-readable message from an API error body (JSON or plain)."""
    try:
        data = json.loads(raw)
        err = data.get("error")
        if isinstance(err, dict):
            msg = err.get("message") or err.get("code")
        else:
            msg = err
        if isinstance(msg, str) and msg.strip():
            return msg.strip()[:300]
    except (ValueError, AttributeError):
        pass
    return (raw or "").strip()[:300]


# ---------------------------------------------------------------------------
# Generation options
# ---------------------------------------------------------------------------
def _budgets(caps: dict, think: str = "medium") -> dict:
    cfg = config.load()
    return runners.budgets(cfg["num_ctx"], think, bool(caps.get("thinking")),
                           cfg.get("compact_at", runners.DEFAULT_COMPACT_AT), caps.get("context_length"))


def _options_for(caps: dict, think: str = "medium") -> dict:
    """Generation budgets for Ollama /api/chat.

    Sampling is left to the model's own Modelfile/card (P0-2): nothing here
    forces a Qwen recipe or any other temperature/top_p/top_k. num_ctx is the
    configured window capped only by the model's declared context limit, and
    num_predict covers thinking + answer + written tool calls, scaled from the
    window and kept inside what remains above the compaction trigger. Chosen
    budgets are shown by /context and /model why.
    """
    b = _budgets(caps, think)
    return {"num_ctx": b["num_ctx"], "num_predict": b["num_predict"]}


def context_budgets(model: tuple[str, str] | None = None, think: str | None = None) -> dict:
    """The budgets /context and /model why show: {"num_ctx", "num_predict", "model_limit", "configured_ctx"}."""
    cfg = config.load()
    provider, mid = model or _current_model()
    if think is None:
        think = model_store.effective_think(mid, cfg.get("think", "high"))
    if provider == "ollama":
        b = _budgets(capabilities((provider, mid)), think)
        return {"num_ctx": b["num_ctx"], "num_predict": b["num_predict"],
                "model_limit": b["model_limit"], "configured_ctx": b["configured_ctx"]}
    if provider == "api":
        entry = api_models.get(mid) or {}
        limit = entry.get("context") if isinstance(entry.get("context"), int) and entry["context"] > 0 else None
        ctx = config.num_ctx(cfg)
        if limit:
            ctx = min(ctx, limit)
        return {"num_ctx": ctx, "num_predict": None, "model_limit": limit, "configured_ctx": cfg["num_ctx"]}
    return {"num_ctx": config.num_ctx(cfg), "num_predict": None,
            "model_limit": None, "configured_ctx": cfg["num_ctx"]}


# ---------------------------------------------------------------------------
# Message format conversion (neutral → provider)
# ---------------------------------------------------------------------------
# Neutral history format (what cerys.py keeps):
#   {"role": "user"|"assistant", "content": str}
#   assistant may carry "tool_calls": [{"name": str, "arguments": dict, "id": str}]
#   {"role": "tool", "content": str, "tool_name": str, "tool_call_id": str}
# A user/tool message may also carry "images": [{"path": cached_jpeg, "mime": "image/jpeg"}];
# the base64 data URL is built only while building a provider request, never stored in history.

IMAGE_MAX_READ_BYTES = 25 * 1024 * 1024
eyes = safety._rule("screen")       # how a model on this computer gets a screenshot: the same as in the brain
_rereads, _picture = eyes.Rereads(), {"s": 0.0}


def _shots(messages: list[dict]) -> list[tuple]:
    return [(m.get("role"), m.get("tool_name"), bool(m.get("images"))) for m in messages]


def _aiming(messages: list[dict]) -> bool:
    """She has just got a screenshot: the next step points at something on it, and there chance only does harm (server/llm.py _aiming)."""
    return bool(messages) and _shots(messages[-1:]) == [("tool", "screenshot", True)]


def _smaller(raw: bytes, side: int) -> bytes:
    try:
        return eyes.smaller(raw, side)
    except Exception:  # noqa: BLE001 - then as it is
        return raw


def _message_images(message: dict, *, data_url: bool = True, side: int = 0) -> list[str]:
    refs = message.get("images") or []
    if not refs:
        return []
    import base64
    out: list[str] = []
    for ref in refs:
        if isinstance(ref, str):
            path, mime = ref, "image/jpeg"
        elif isinstance(ref, dict):
            path = str(ref.get("path") or "")
            mime = str(ref.get("mime") or "image/jpeg")
        else:
            continue
        if not path:
            continue
        if not mime.startswith("image/"):
            mime = "image/jpeg"
        try:
            with open(path, "rb") as fh:
                raw = fh.read(IMAGE_MAX_READ_BYTES + 1)
        except OSError:
            continue
        if not raw or len(raw) > IMAGE_MAX_READ_BYTES:
            continue
        if side:
            raw, mime = _smaller(raw, side), "image/jpeg"
        b64 = base64.b64encode(raw).decode("ascii")
        out.append(f"data:{mime};base64,{b64}" if data_url else b64)
    return out


def _to_ollama(messages: list[dict], system: str) -> list[dict]:
    out = [{"role": "system", "content": system}]
    for m in messages:
        role = m.get("role")
        if role == "assistant":
            msg = {"role": "assistant", "content": m.get("content", "")}
            if m.get("reasoning_content"):
                msg["thinking"] = m["reasoning_content"]
            if m.get("tool_calls"):
                msg["tool_calls"] = [
                    {"function": {"name": tc["name"], "arguments": tc.get("arguments") or {}}}
                    for tc in m["tool_calls"]
                ]
            out.append(msg)
        elif role == "tool":
            msg = {"role": "tool", "content": m.get("content", ""),
                   "tool_name": m.get("tool_name", "")}
            images = _message_images(m, data_url=False)
            if images:
                msg["images"] = images
            out.append(msg)
        else:
            msg = {"role": role, "content": m.get("content", "")}
            images = _message_images(m, data_url=False)
            if images:
                msg["images"] = images
            out.append(msg)
    return out


def _said_once(messages: list[dict]) -> RepeatHold:
    """For an answer to these messages: what she writes a second time right away is dropped, unless they asked for it (parsing.py)."""
    return RepeatHold(on=not wants_repeats(next((m.get("content") for m in reversed(messages) if m.get("role") == "user"), "")))


def _to_openai(messages: list[dict], system: str, here: str = "") -> list[dict]:
    """here: the model's name when it runs on this computer."""
    out, twice = [{"role": "system", "content": system}], False
    over = set(eyes.used_shots(_shots(messages))) if here and _rereads.known(here) else set()
    for i, m in enumerate(messages):
        if i in over:
            m = {**m, "content": str(m.get("content", "")) + eyes.USED, "images": []}
        if m.get("role") == "user":
            twice = wants_repeats(m.get("content"))
        if m.get("role") == "assistant":
            text = m.get("content", "")
            msg = {"role": "assistant", "content": once(text) if text and not twice else text}
            if here and m.get("reasoning_content"):
                msg["reasoning_content"] = m["reasoning_content"]
            if m.get("tool_calls"):
                msg["tool_calls"] = [
                    {"id": tc.get("id") or f"call_{i}", "type": "function",
                     "function": {"name": tc["name"],
                                  "arguments": json.dumps(tc.get("arguments") or {})}}
                    for i, tc in enumerate(m["tool_calls"])
                ]
            out.append(msg)
        elif m.get("role") == "tool":
            content = m.get("content", "")
            images = _message_images(m, side=eyes.SIDE if here and m.get("tool_name") == "screenshot" else 0)
            if images:
                content = ([{"type": "text", "text": str(content)}]
                           + [{"type": "image_url", "image_url": {"url": u}} for u in images])
            out.append({"role": "tool", "tool_call_id": m.get("tool_call_id") or "call_0",
                        "content": content})
        else:
            content = m.get("content", "")
            images = _message_images(m)
            if images:
                content = ([{"type": "image_url", "image_url": {"url": u}} for u in images]
                           + [{"type": "text", "text": str(content)}])
            out.append({"role": m.get("role"), "content": content})
    return out


def _norm_ollama_calls(raw: list) -> list[dict]:
    """Ollama tool_calls → neutral [{'name', 'arguments', 'id'}]."""
    norm = []
    for i, tc in enumerate(raw or []):
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function", {}) if isinstance(tc.get("function"), dict) else {}
        name = fn.get("name")
        if not name:
            continue
        args = fn.get("arguments", {})
        if isinstance(args, str):
            try:
                args = json.loads(args)
            except Exception:
                args = {}
        norm.append({"name": name, "arguments": args or {}, "id": tc.get("id") or f"call_{i}"})
    return norm


class _OpenAIToolAccumulator:
    """Accumulates streamed OpenAI tool_call fragments (indexed deltas)."""

    def __init__(self):
        self.slots: dict[int, dict] = {}

    def add(self, deltas: list) -> None:
        for tc in deltas or []:
            if not isinstance(tc, dict):
                continue
            idx = tc.get("index", 0) or 0
            slot = self.slots.setdefault(idx, {"id": None, "name": "", "arguments": ""})
            if tc.get("id"):
                slot["id"] = tc["id"]
            fn = tc.get("function") or {}
            if fn.get("name") and fn["name"] not in slot["name"]:
                slot["name"] += fn["name"]
            slot["arguments"] += fn.get("arguments", "") or ""

    def result(self) -> list[dict]:
        out = []
        for idx in sorted(self.slots):
            slot = self.slots[idx]
            if not slot["name"]:
                continue
            try:
                args = json.loads(slot["arguments"]) if slot["arguments"] else {}
            except Exception:
                args = {}
            out.append({"name": slot["name"], "arguments": args or {},
                        "id": slot["id"] or f"call_{idx}"})
        return out


# ---------------------------------------------------------------------------
# One LLM turn
# ---------------------------------------------------------------------------
def chat(messages: list[dict], system: str, *, model: tuple[str, str] | None = None,
         think: str | None = None, tools_schema: list | None = None,
         tool_names: set[str] | None = None, on_token=None, on_thinking=None,
         should_stop=None) -> dict:
    """One turn. Returns:
      {"content": str,
       "tool_calls": [{"tool", "args"}],
       "raw_tool_calls": [{"name", "arguments", "id"}],
       "usage": {"prompt": int, "eval": int, "llm_calls": 1},
       "model": (provider, id)}

    Raises LLMError when the provider fails (caller may fall back).
    """
    provider, mid = model or _current_model()
    if think is None:
        think = model_store.effective_think(mid, config.load().get("think", "high"))
    if provider == "ollama":
        return _chat_ollama(messages, system, mid, think, tools_schema,
                            tool_names, on_token, on_thinking, should_stop=should_stop)
    if provider == "cerys":
        # Always the model her engine runs now: it refuses any other name (strict), and a switch may come from elsewhere.
        return _chat_cerys(messages, system, cerys_model_id(fresh=True), think, tools_schema, on_token, on_thinking,
                           should_stop=should_stop)
    if provider == "api":
        return _chat_api(messages, system, mid, tools_schema, on_token, on_thinking, think=think, tool_names=tool_names, should_stop=should_stop)
    raise LLMError(f"unknown model provider '{provider}' (her engine is 'cerys')")


def _current_model() -> tuple[str, str]:
    return live_model(config.parse_model(config.load()["model"]))


def _open_ollama(url: str, payload: dict):
    """Send /api/chat; an older Ollama that only knows think true/false gets a second try without the level word."""
    r = _local_http().post(url, json=payload, stream=True, timeout=600)
    if r.status_code in (400, 422) and isinstance(payload.get("think"), str):
        detail = _parse_error_body(r.text)
        close = getattr(r, "close", None)
        if callable(close):
            close()
        else:
            r.__exit__(None, None, None)
        if "think" in detail.lower() or not detail:
            payload = {**payload, "think": True}
            r = _local_http().post(url, json=payload, stream=True, timeout=600)
    return r, payload


def _chat_ollama(messages, system, mid, think, tools_schema, tool_names,
                 on_token, on_thinking, *, should_stop=None) -> dict:
    cfg = config.load()
    caps = capabilities(("ollama", mid))
    native = caps["tools"]
    options = _options_for(caps, think)

    payload = {
        "model": mid,
        "messages": _to_ollama(messages, system),
        "stream": True,
        "options": options,
        "keep_alive": cfg.get("keep_alive", "30m"),
    }
    if caps["thinking"]:
        payload["think"] = False if think == "off" else (think if think in ("low", "medium", "high") else True)
    if native:
        payload["tools"] = tools_schema or []

    response_text = ""
    thought_parts: list[str] = []
    raw_tool_calls: list = []
    stopped = False
    thinking_started = False
    thinking_done = False
    degen_checks = 0
    usage = {"prompt": 0, "eval": 0, "llm_calls": 0}
    payload_bytes = len(json.dumps(payload).encode("utf-8"))
    url = f"{cfg['ollama_url']}/api/chat"
    succeeded = False

    try:
        r, payload = _open_ollama(url, payload)
        payload_bytes = len(json.dumps(payload).encode("utf-8"))
        with r as r:
            # Read the error body while the connection is still open —
            # after the `with` exits, the body is gone.
            if r.status_code >= 400:
                detail = _parse_error_body(r.text)
                raise LLMError(f"Ollama HTTP {r.status_code}" +
                               (f": {detail}" if detail else ""))
            for line in r.iter_lines():
                if should_stop is not None and should_stop():
                    stopped = True
                    break
                if not line:
                    continue
                try:
                    chunk = json.loads(line)
                except json.JSONDecodeError:
                    continue
                msg = chunk.get("message", {})

                if msg.get("thinking"):
                    thought_parts.append(str(msg["thinking"]))
                    if not thinking_started:
                        thinking_started = True
                        if on_thinking:
                            on_thinking()
                    continue

                for tc in msg.get("tool_calls", []) or []:
                    raw_tool_calls.append(tc)

                token = msg.get("content", "")
                if token:
                    if thinking_started and not thinking_done:
                        thinking_done = True
                    response_text += token
                    if on_token:
                        on_token(token)

                    # Degeneration guard only for prompt-mode (modified) models
                    if not native:
                        degen_checks += len(token)
                        if degen_checks >= 100:
                            degen_checks = 0
                            if detect_degeneration(response_text):
                                notice("[yellow]⚠ Output was degenerating — stopped early.[/yellow]")
                                for i in range(len(response_text) - 1,
                                               max(0, len(response_text) - 400), -1):
                                    if response_text[i] in ".!?\n":
                                        response_text = response_text[:i + 1]
                                        break
                                break

                if chunk.get("done"):
                    usage = {"prompt": chunk.get("prompt_eval_count", 0) or 0,
                             "eval": chunk.get("eval_count", 0) or 0, "llm_calls": 1}
                    break
        succeeded = True
    except requests.ConnectionError as e:
        raise LLMError(f"Ollama connection failed ({_short_error(e)})")
    except requests.HTTPError as e:
        detail = _http_error_detail(e)
        raise LLMError(f"Ollama HTTP error: {e}" + (f" — {detail}" if detail else ""))
    except requests.Timeout:
        raise LLMError("Ollama timed out after 600s")
    finally:
        net_ledger.record_url(url, "cerys.llm.ollama", "private",
                              bytes_sent=payload_bytes,
                              outcome="ok" if succeeded else "error")

    if native:
        raw = _norm_ollama_calls(raw_tool_calls)
        tool_calls = [{"tool": c["name"], "args": c["arguments"]} for c in raw]
    else:
        raw = []
        if written_calls_quoted(messages, response_text, tool_names or ()):
            tool_calls = []
        else:
            tool_calls = extract_tool_calls(response_text, tool_names or set())
        # keep neutral shape for history reconstruction in prompt mode
        raw = [{"name": c["tool"], "arguments": c["args"], "id": f"call_{i}"}
               for i, c in enumerate(tool_calls)]

    result = {"content": response_text, "tool_calls": tool_calls, "raw_tool_calls": raw,
              "usage": usage, "model": ("ollama", mid)}
    if thought := "".join(thought_parts).strip():
        result["reasoning_content"] = thought
    if stopped:
        result["stopped"] = True
    return result


def _chat_cerys(messages, system, mid, think, tools_schema, on_token, on_thinking,
                *, should_stop=None) -> dict:
    """One turn on her engine (OpenAI-compatible, streamed, native tools, thinking level per turn)."""
    cfg = config.load()
    _cerys_wake(cfg)
    payload = {
        "model": mid,
        "messages": _to_openai(messages, system, mid),
        "stream": True,
        "reasoning_effort": CERYS_EFFORT.get(str(think), "high"),
        "stream_options": {"include_usage": True},
    }
    if _aiming(messages):
        payload["temperature"] = 0.0
    if tools_schema:
        payload["tools"] = tools_schema
    acc = _OpenAIToolAccumulator()
    response_text, said = "", _said_once(messages)
    thought_parts: list[str] = []
    stopped = False
    thinking_started = False
    usage = {"prompt": 0, "eval": 0, "llm_calls": 0}
    payload_bytes = len(json.dumps(payload).encode("utf-8"))
    url = f"{cfg['cerys_url']}/v1/chat/completions"
    succeeded = False
    t0, first_s = time.monotonic(), None
    try:
        with _local_http().post(url, json=payload, headers=_cerys_headers(cfg), stream=True, timeout=900) as r:
            if r.status_code >= 400:
                detail = _parse_error_body(r.text)
                hint = " (the engine key in ~/.config/cerys/engine.env)" if r.status_code in (401, 403) else ""
                raise LLMError(f"engine HTTP {r.status_code}{hint}" + (f": {detail}" if detail else ""))
            for line in r.iter_lines():
                if should_stop is not None and should_stop():
                    stopped = True
                    break
                if not line:
                    continue
                text = line.decode("utf-8", errors="replace").strip()
                if not text.startswith("data:"):
                    continue
                data = text[len("data:"):].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if isinstance(chunk.get("usage"), dict):
                    usage = {"prompt": chunk["usage"].get("prompt_tokens", 0) or 0,
                             "eval": chunk["usage"].get("completion_tokens", 0) or 0, "llm_calls": 1}
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                if first_s is None and any(delta.get(k) for k in ("content", "tool_calls", "reasoning_content", "reasoning")):
                    first_s = time.monotonic() - t0
                acc.add(delta.get("tool_calls"))
                if delta.get("reasoning_content") or delta.get("reasoning"):
                    thought_parts.append(str(delta.get("reasoning_content") or delta.get("reasoning")))
                    if on_thinking and not thinking_started:
                        thinking_started = True
                        on_thinking()
                    continue
                token = said.feed(delta.get("content") or "")
                if token:
                    response_text += token
                    if on_token:
                        on_token(token)
            if token := said.flush():
                response_text += token
                if on_token:
                    on_token(token)
        succeeded = True
        if first_s is not None:
            new = next((bool(m.get("images")) for m in reversed(messages) if m.get("role") != "tool" or m.get("images")), False)
            sent = any(isinstance(m["content"], list) and m["role"] == "tool" for m in payload["messages"])
            _picture["s"] = _rereads.step(mid, first_s, new, sent, _picture["s"])
    except requests.ConnectionError as e:
        raise LLMError(f"her engine isn't answering on {cfg['cerys_url']} ({_short_error(e)}); "
                       "check: systemctl --user status cerys-engine")
    except requests.Timeout:
        raise LLMError("her engine timed out after 900s")
    finally:
        net_ledger.record_url(url, "cerys.llm.cerys", "internal", bytes_sent=payload_bytes,
                              outcome="ok" if succeeded else "error")
    raw = acc.result()
    tool_calls = [{"tool": c["name"], "args": c["arguments"]} for c in raw]
    usage["llm_calls"] = 1
    result = {"content": response_text, "tool_calls": tool_calls, "raw_tool_calls": raw,
              "usage": usage, "model": ("cerys", mid)}
    if thought := "".join(thought_parts).strip():
        result["reasoning_content"] = thought
    if stopped:
        result["stopped"] = True
    return result


class _BearerAuth(requests.auth.AuthBase):
    """The entry's own key and nothing else: without this, requests would add a login from ~/.netrc by itself."""

    def __init__(self, headers: dict):
        self.headers = headers

    def __call__(self, r):
        r.headers.pop("Authorization", None)
        r.headers.update(self.headers)
        return r


@contextlib.contextmanager
def _hang_up_on(should_stop, session):
    """Stop works while nothing arrives, too. A runner that reads sends nothing at all, not even the start of an answer, so whoever
    waits for it can't look at Stop. This looks in the meantime, and closes the line: the runner then stops reading. Yields a
    function that says whether that happened."""
    socks, done, hung = [], threading.Event(), threading.Event()
    if should_stop is None:
        yield hung.is_set
        return

    def known(pool_class):
        class Line(pool_class.ConnectionCls):
            def connect(self):
                super().connect()
                socks.append(self.sock)
        return type(pool_class.__name__, (pool_class,), {"ConnectionCls": Line})
    adapter = requests.adapters.HTTPAdapter()
    manager = adapter.poolmanager
    manager.pool_classes_by_scheme = {scheme: known(c) for scheme, c in manager.pool_classes_by_scheme.items()}
    session.mount("http://", adapter)                # a runner is on this computer, so it is never https

    def watch() -> None:
        while not done.wait(0.2):
            if should_stop():
                hung.set()
                for sock in list(socks):
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass
                if socks:
                    return
    threading.Thread(target=watch, name="cerys-stop", daemon=True).start()
    try:
        yield hung.is_set
    finally:
        done.set()


def _read_order(messages: list[dict], tools_schema) -> str:
    """What a model is about to read, as one text: only to see how much of it is new since the last request."""
    return json.dumps([messages[:1], tools_schema or [], messages[1:]], ensure_ascii=False)


_runner_checked: dict = {"id": None, "at": 0.0}


def _runner_wake(entry: dict) -> bool:
    """Before Ollama or llama.cpp answers for her: her engine lets go of the graphics card, and llama.cpp is started (the brain does the
    same, server/llm.py _ensure_runner). At most every 10 s. True: the model was in memory already."""
    if _runner_checked["id"] == entry["id"] and time.monotonic() - _runner_checked["at"] < 10:
        return True
    cfg = config.load()
    try:
        loaded = runners.state(entry)["loaded"]
        if not loaded:
            if config.engine_is_here(cfg) and _engine_config_path(cfg).exists():
                try:
                    if _local_http().get(f"{cfg['cerys_url']}/health", timeout=3).json().get("loaded"):
                        _local_http().post(f"{cfg['cerys_url']}/unload", json={}, headers=_cerys_headers(cfg), timeout=60)
                except (requests.RequestException, ValueError):
                    pass
            runners.make_room(api_models.models(), entry["id"])
        runners.ready(entry, api_models.key(entry["id"]), lambda line: notice(f"[dim]{line}[/dim]"))
    except runners.RunnerError as e:
        raise LLMError(f"{entry['title']}: {e}") from None
    _runner_checked.update(id=entry["id"], at=time.monotonic())
    return loaded


def _chat_api(messages, system, ident, tools_schema, on_token, on_thinking, *, think="off", tool_names=None, should_stop=None) -> dict:
    """One turn on an API model or on one that a runner here has (OpenAI-compatible, streamed). There is nothing to fall back to, on
    purpose."""
    entry = api_models.get(ident)
    if entry is None or not (follow_api or entry["runner"]):
        raise LLMError("that API model isn't on the list any more; choose another with /model")
    if api_models.remote(entry):
        may_send(ident)
    if not entry["pictures"]:
        messages = [{k: v for k, v in m.items() if k != "images"} for m in messages]
    payload = {"model": entry["model"], "messages": _to_openai(messages, system, ident if entry["runner"] else ""), "stream": True}
    if tools_schema and entry["tools"]:
        payload["tools"] = tools_schema
    if entry["usage"]:
        payload["stream_options"] = {"include_usage": True}
    now = None                                       # what a runner here is reading
    if entry["runner"]:
        payload.update(runners.extras(entry, str(think)))
        if _aiming(messages):
            payload["temperature"] = 0.0
        kept = _runner_wake(entry)
        now = READING.begin(ident, _read_order(payload["messages"], payload.get("tools")), entry["read_tps"], kept)
    body = json.dumps(payload).encode("utf-8")
    secret, title = api_models.key(ident), entry["title"]
    said = _said_once(messages) if entry["runner"] else RepeatHold(on=False)
    acc, response_text, thought_parts, stopped, thinking_started, size = _OpenAIToolAccumulator(), "", [], False, False, 0
    usage = {"prompt": 0, "eval": 0, "llm_calls": 1}
    succeeded, t0, first_s, counted, timings = False, time.monotonic(), None, None, None
    session = requests.Session()
    session.trust_env = not api_models.loopback(api_models.host_of(entry))      # the owner's proxy, if one is set
    hung_up = lambda: False  # noqa: E731
    try:
        with _hang_up_on(should_stop if entry["runner"] else None, session) as hung_up, \
             session.post(f"{entry['base_url']}/chat/completions", data=body, headers={"Content-Type": "application/json"},
                          auth=_BearerAuth(api_models.headers(entry)), stream=True,
                          timeout=(15, runners.patience(now["total_s"]) if now else 300),       # without a graphics card the first reading takes minutes
                          allow_redirects=False) as r:
            if r.status_code != 200:
                raise LLMError(f"{title}: {api_models.explain(r.status_code, r.raw.read(65536, decode_content=True), secret)}")
            for line in r.iter_lines():
                if should_stop is not None and should_stop():
                    stopped = True
                    break
                size += len(line)
                if size > api_models.MAX_STREAM:
                    raise LLMError(f"{title}: its answer was far too long")
                text = line.decode("utf-8", errors="replace").strip()
                if not text.startswith("data:"):
                    continue
                data = text[len("data:"):].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                except json.JSONDecodeError:
                    continue
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("error"):
                    raise LLMError(f"{title}: {api_models.explain(500, data, secret)}")
                timings = chunk.get("timings") or timings
                if isinstance(chunk.get("usage"), dict):
                    counted = chunk["usage"]
                    usage.update(prompt=chunk["usage"].get("prompt_tokens", 0) or 0,
                                 eval=chunk["usage"].get("completion_tokens", 0) or 0)
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                delta = choices[0].get("delta") or {}
                acc.add(delta.get("tool_calls"))
                if delta.get("reasoning_content") or delta.get("reasoning"):
                    if entry["runner"]:
                        thought_parts.append(str(delta.get("reasoning_content") or delta.get("reasoning")))
                    if on_thinking and not thinking_started:
                        thinking_started = True
                        on_thinking()
                if now and any(delta.get(k) for k in ("content", "reasoning_content", "reasoning", "tool_calls")):
                    READING.end(now)
                if first_s is None and delta:
                    first_s = time.monotonic() - t0
                token = said.feed(delta.get("content") or "")
                if token:
                    response_text += token
                    if on_token:
                        on_token(token)
            if token := said.flush():
                response_text += token
                if on_token:
                    on_token(token)
        succeeded, stopped = True, stopped or hung_up()       # a line that was closed can also just end
    except requests.Timeout:
        raise LLMError(f"{title} didn't answer in time", again=False) from None         # the same again would take as long
    except (requests.RequestException, OSError, ValueError) as e:                       # a line that was closed ends in one of these
        if not hung_up():
            raise LLMError(f"{title} can't be reached ({type(e).__name__})") from None  # its text can hold the address and more
        stopped = True
    finally:
        session.close()
        if now:
            READING.end(now, answered=succeeded and not stopped)
            if succeeded or stopped:
                _hold(entry)
        api_models.log(entry, len(body), succeeded)
    if entry["runner"] and not stopped:
        _count(ident, model_live.counts(counted, timings, first_s, time.monotonic() - t0))
    raw = acc.result()
    if not entry["tools"] and tool_names and not stopped:      # no tool calls of its own: she writes them, and they are read here
        calls = [] if written_calls_quoted(messages, response_text, tool_names) else extract_tool_calls(response_text, tool_names)
        raw = [{"name": c["tool"], "arguments": c["args"], "id": f"call_{i}"} for i, c in enumerate(calls)]
    result = {"content": response_text, "tool_calls": [{"tool": c["name"], "args": c["arguments"]} for c in raw],
              "raw_tool_calls": raw, "usage": usage, "model": ("api", ident)}
    if thought := "".join(thought_parts).strip():
        result["reasoning_content"] = thought
    if stopped:
        result["stopped"] = True
    return result


def _hold(entry: dict) -> None:
    """She keeps what she has read for half an hour (runners.IDLE_S). In the background: nobody waits for it."""
    threading.Thread(target=runners.hold, args=(entry,), name="cerys-hold", daemon=True).start()


def _count(ident: str, row: dict) -> None:
    """An answer in numbers, for the Model tab, and for the speed history when it is on."""
    model_live.add(ident, row)
    try:
        model_store.add_history(ident, {"requests": 1, **{k: row.get(k) for k in ("read", "reused", "written", "read_ms", "write_ms")}})
    except (OSError, ValueError):
        pass


# ---------------------------------------------------------------------------
# Fallback — her engine is the model of record
# ---------------------------------------------------------------------------
def chat_with_fallback(messages: list[dict], system: str, **kwargs) -> dict:
    """chat() with automatic fallback: if an Ollama model fails (Ollama's), retry the whole turn on her engine and
    say why. Her engine itself has nothing to fall back to: it holds one model, and that model is the one asked for."""
    try:
        return chat(messages, system, **kwargs)
    except LLMError as e:
        model = kwargs.get("model") or _current_model()
        if model[0] != "ollama":           # an API model's error is shown, never answered by quietly using another model
            raise
        notice(f"[yellow]↩ {e}[/yellow]")
        notice(f"[yellow]Falling back to the local default: {config.format_model(*DEFAULT_MODEL)}[/yellow]")
        result = chat(messages, system, **{**kwargs, "model": DEFAULT_MODEL})
        result["fallback_from"] = model
        return result
