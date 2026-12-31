"""Cerys configuration (Cerys desk): ~/.config/cerys/desk/config.json (owner-only, 0600).

Cerys: this is the desktop side of the one brain. Her model is the brain's engine
("cerys" provider: Strata on 127.0.0.1:8191, key in ~/.config/cerys/engine.env). One brain, one model: the model
is whatever her engine runs (engine.json's model_name), switched with /model for the phone, Cerys Desktop and the REPL at once
(../scripts/use_model.py). Only models that run on her Strata engine can be picked.

Ollama stays as a provider for a model of your own there. It is chosen with
CERYS_MODEL=ollama:<model> (and CERYS_OLLAMA_URL), never saved, and never offered by /model.

Precedence: CERYS_* env vars > saved config > built-in defaults.

A configured Ollama URL that points back at this machine (its own hostname,
LAN address, or Tailscale IP) resolves to localhost, so the machine that hosts
the model always runs it natively; only genuinely remote callers use the
network.
"""

import json
import os
import socket
import subprocess
import threading
import time
import tomllib
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit

# Model libraries never phone home or reach Hugging Face on their own (scripts/model_pins.py does pinned, explicit fetches).
for _hf_key, _hf_val in (("HF_HUB_DISABLE_TELEMETRY", "1"), ("DO_NOT_TRACK", "1"), ("HF_HUB_DISABLE_UPDATE_CHECK", "1"),
                         ("HF_HUB_OFFLINE", "1"), ("TRANSFORMERS_OFFLINE", "1")):
    os.environ.setdefault(_hf_key, _hf_val)



def _brain_settings() -> dict:
    """The brain's settings.toml (or ASSISTANT_SETTINGS). The desk has no model settings of its own."""
    try:
        with open(os.environ.get("ASSISTANT_SETTINGS") or Path(__file__).resolve().parent.parent / "config" / "settings.toml", "rb") as f:
            data = tomllib.load(f)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def _brain_model() -> dict:
    """[model] of the brain's settings.toml. One brain, one model: the desk has no address, key or model name of its own."""
    return dict(_brain_settings().get("model") or {})


def brain_unload_model() -> str:
    """The Ollama model to drop before her engine wakes: CERYS_UNLOAD_OLLAMA_MODEL, else [engine] unload_ollama_model."""
    if (env := os.environ.get("CERYS_UNLOAD_OLLAMA_MODEL")) is not None:
        return env
    engine = _brain_settings().get("engine")
    return str(engine.get("unload_ollama_model") or "") if isinstance(engine, dict) else ""


_BRAIN = _brain_model()
DEFAULT_MODEL_ID = str(_BRAIN.get("name") or "no-model-set")
DEFAULT_MODEL = f"cerys:{DEFAULT_MODEL_ID}"


def config_dir() -> Path:
    """~/.config/cerys/desk (overridable with CERYS_DESK_CONFIG_DIR, resolved at call time)."""
    return Path(os.environ.get("CERYS_DESK_CONFIG_DIR", Path.home() / ".config" / "cerys" / "desk"))


def config_path() -> Path:
    return config_dir() / "config.json"


_own_hosts: set[str] | None = None


def own_hosts() -> set[str]:
    """Hostnames/IPs that mean 'this machine' (hostname, LAN, Tailscale)."""
    global _own_hosts
    if _own_hosts is not None:
        return _own_hosts
    hosts = {"localhost", "127.0.0.1", "::1", "0.0.0.0"}
    try:
        name = socket.gethostname()
        hosts.add(name.lower())
        for info in socket.getaddrinfo(name, None):
            hosts.add(str(info[4][0]).lower())
    except OSError:
        pass
    try:
        out = subprocess.run(["tailscale", "ip", "-4"], capture_output=True,
                             text=True, timeout=2)
        if out.returncode == 0:
            hosts.update(ip.strip().lower() for ip in out.stdout.split() if ip.strip())
    except (OSError, subprocess.SubprocessError):
        pass
    _own_hosts = hosts
    return hosts


def local_ollama_url(url: str) -> str:
    """Rewrite an endpoint that points back at this machine to localhost.

    The same config is often shared between the box that hosts Ollama and a
    laptop that reaches it over Tailscale.  On the host, a URL using its own
    Tailscale/LAN address would take the slow path through the tunnel; here it
    becomes the plain local socket.  Any other host is returned untouched.
    """
    try:
        parts = urlsplit(url)
    except ValueError:
        return url
    host = (parts.hostname or "").lower()
    if host not in own_hosts():
        return url
    netloc = "localhost" if parts.port is None else f"localhost:{parts.port}"
    return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))

DEFAULTS = {
    "model": DEFAULT_MODEL,            # current model, "provider:id"
    "think": "high",                   # reasoning level: off | low | medium | high
    "ollama_url": "http://localhost:11434",
    "num_ctx": 65536,                  # Ollama only: on her engine num_ctx() uses the engine's own window
    "keep_alive": "30m",               # don't unload the model mid-project
    "cerys_url": str(_BRAIN.get("base_url") or "http://127.0.0.1:8191").rstrip("/").removesuffix("/v1"),     # her engine (the brain's [model] base_url, OpenAI-compatible)
    "cerys_key_file": str(_BRAIN.get("key_file", "~/.config/cerys/engine.env")),   # STRATA_API_KEY=... (0600), never stored here; empty: none
    "theme": "auto",                   # REPL skin: auto | stardrift | widow | fernlight
    "auto_compact": True,              # summarize old turns when the window fills
    "compact_at": 0.55,                # fraction of num_ctx that triggers compaction
    "max_tool_rounds": 96,             # hard safety cap per user turn (compaction lets it continue)
    "sandbox": True,                   # her commands run in a sandbox (confined.py); CERYS_SANDBOX and /sandbox override it
    "rag_allow_download": False,       # semantic search's embedding model is only downloaded when explicitly allowed
    "trust": False,                    # the older switch, until something is chosen for all of Cerys (freedom_menu.py): on is free, off is moderate
    "lsp": {},                         # optional language servers: {"python": {"command": [...], "args": [...],
                                       # "root_markers": [...], "request_timeout_s": ...}}; empty = auto-detect only
    "lsp_auto_diagnostics": True,      # append diagnostics after edit/write only when that language's server is already running
    "lsp_idle_s": 900,                 # shut an idle language server down after this many seconds (checked lazily)
    "subagent_concurrency": 1,         # background subagent runs allowed at once (1 = never starve the one model)
    "subagent_max": 32,                # max live/remembered subagents
    "subagent_write_roles": False,     # opt-in write-capable subagent role (still governed by Safety)
    "research_parallel": 1,            # deep-research sub-question workers (1 = sequential, one model at a time)
    "web_search": {                    # local-first provider + configurable fallback
        "provider": "auto",            # auto | searxng | ddg
        "searxng_url": "http://127.0.0.1:8888",
        "fallback": "none",            # local-only by default; ddg/duckduckgo/true explicitly opts into third-party fallback
        "timeout_s": 20,
        "max_results": 6,
        "privacy_filter": True,        # deterministic local rejection of secrets/paths/code-like queries
        "max_per_turn": 6,             # per user-turn search budget (0 = unlimited)
        "cache_ttl_s": 7 * 24 * 3600,  # search result cache TTL
        "fresh_ttl_s": 24 * 3600,      # shorter TTL for latest/news/version queries
        "max_cache_entries": 128,
    },
    "web_fetch": {                     # guarded fetch limits/cache
        "timeout_s": 15,
        "max_bytes": 5_000_000,
        "max_chars": 8000,
        "max_redirects": 5,
        "cache_ttl_s": 3600,
        "max_cache_entries": 64,
        "max_spill_files": 40,
        "max_per_turn": 8,             # per user-turn network fetch budget (cache hits free)
    },
    "tool_parallel_max": 4,            # bounded concurrent safe tool calls (only used for multi-call replies)
    "code_mode": False,                # opt-in restricted Python `execute` tool (zero schema when false)
    "desktop_tools": False,            # opt-in desktop control tools (zero schema/import when false)
    "post_edit": {                     # opt-in post-edit hooks (zero import/subprocess when off)
        "format": False,               # auto-format after successful write/edit/apply_patch
        "lint": False,                 # run linter after successful edits and append findings
        "formatters": {},              # extension -> argv template with {path}/{root}; empty = auto-detect
        "linters": {},
        "timeout_s": 5,
        "max_output_chars": 1500,
    },
    "pictures": True,                  # draw what she looks at in the terminal, where it can (pictures.py)
    "keep_sessions": False,            # keep conversations to go on with later (sessions.py); stores what they say, so off until they want it
    "look": True,                      # after a change to a page she looks at it before she says it is done (cerys.py)
    "checkpoints": True,               # persistent edit checkpoints for /undo and /rewind
    "read_before_write": True,         # require read_file before edit_file/write_file overwrite/apply_patch
    "permissions": {                   # owner-only per-tool/path rules (see permissions.py)
        "rules": [],                   # [{tool, action: allow|ask|deny, path?, pattern?, name?}]
    },
    "desktop": {                       # P2.11 desktop control policy (enforced by desktop.py)
        "allow_apps": [],              # fnmatch patterns; empty = any app except deny_apps
        "deny_apps": [],               # fnmatch patterns (deny wins)
        "allow_origins": [],           # URL host patterns; empty = any except deny_origins
        "deny_origins": [],
        "audit_max_lines": 2000,
        "keep_screenshots": 20,
    },
}


LOCAL_PROVIDERS = ("cerys", "ollama")   # her engine, and Ollama: both on the owner's own machines


def is_local(provider: str) -> bool:
    """Her engine and Ollama run on the owner's machines. An API model may not: ask llm.is_local(model)."""
    return provider in LOCAL_PROVIDERS


def parse_model(spec: str) -> tuple[str, str]:
    """'cerys:<id>' → ('cerys', '<id>'); 'ollama:qwen3:14b' → ('ollama', 'qwen3:14b'). A bare id is an Ollama model
    (CERYS_MODEL)."""
    if spec.startswith("cerys:"):
        return "cerys", spec.split(":", 1)[1]
    if spec.startswith("api:"):
        return "api", spec[len("api:"):]
    if spec.startswith("ollama:"):
        return "ollama", spec[len("ollama:"):]
    return "ollama", spec


def format_model(provider: str, model_id: str) -> str:
    return f"{provider}:{model_id}"


def engine_config_path(cfg: dict) -> Path:
    """Her engine's engine.json (the model /model switched to, anywhere), beside the engine key;
    CERYS_ENGINE_CONFIG in tests."""
    override = os.environ.get("CERYS_ENGINE_CONFIG")
    if override:
        return Path(override)
    key = cfg.get("cerys_key_file") or DEFAULTS["cerys_key_file"] or "~/.config/cerys/engine.env"
    return Path(os.path.expanduser(key)).with_name("engine.json")


def engine_is_here(cfg: dict) -> bool:
    """Whether her engine runs on this computer. On the laptop it doesn't: cerys_url is the main computer."""
    return (urlsplit(str(cfg.get("cerys_url") or DEFAULTS["cerys_url"])).hostname or "") in ("127.0.0.1", "localhost", "::1")


FAR_AGAIN_S = 30.0
FAR_LOGGED_S = 3600.0                   # it is asked all the time and says nothing of the owner's: one row an hour in the network log
_far_logged: dict = {}
_far: dict = {"url": None, "at": 0.0, "model": None, "context": None}
_far_lock = threading.Lock()


def _ask_far(url: str) -> None:
    """Ask the engine on the other computer what it runs. No answer: what was known stays, and it is asked again later."""
    import requests
    with _far_lock:
        new = {"url": url, "at": time.monotonic()}
        if _far["url"] != url:
            new.update(model=None, context=None)
        ok = False
        try:
            told = requests.get(f"{url}/health", timeout=3).json()
            if isinstance(told.get("model"), str) and told["model"]:
                n = told.get("max_context")
                # newer kinds of models say 4,096 until they are loaded: that isn't their window
                known = isinstance(n, int) and (n > 4096 or n == 4096 and told.get("loaded") is True)
                new.update(model=told["model"], context=n if known else None)
            ok = True
        except Exception:  # noqa: BLE001 - off, asleep or out of reach
            pass
        if time.monotonic() - _far_logged.get(url, float("-inf")) > FAR_LOGGED_S:
            import net_ledger
            _far_logged[url] = time.monotonic()
            net_ledger.record_url(url, "cerys.engine_health", "internal", outcome="ok" if ok else "error")
        _far.update(new)


def far_engine(cfg: dict, fresh: bool = False) -> dict:
    """{"model", "context"} of an engine on another computer. This computer's engine.json is only a copy from the day it was set up, so
    after a /model switch it names the wrong model, and her engine refuses that. `fresh`: ask now, before a message goes out. Otherwise the
    first call asks and later ones do it in the background: the toolbar must not wait for a computer that is off."""
    url = str(cfg["cerys_url"]).rstrip("/")
    known, age = _far["url"] == url, time.monotonic() - _far["at"]
    if not known or (fresh and age > 1):
        _ask_far(url)
    elif age > FAR_AGAIN_S and not _far_lock.locked():
        threading.Thread(target=_ask_far, args=(url,), name="cerys-far-engine", daemon=True).start()
    return _far


def forget_far_engine() -> None:
    """After a switch: the next look asks again."""
    _far.update(url=None)


_engine_ctx: dict = {"path": None, "mtime": None, "n": None}


def engine_context(cfg: dict) -> int | None:
    """The window her engine really has: --max-context in engine.json (--ctx for newer kinds of models), re-read when the file changes (a
    /model switch made from the phone or Cerys Desktop counts too). An engine on another computer is asked. None when it can't be read."""
    if not engine_is_here(cfg) and (n := far_engine(cfg)["context"]):
        return n
    p = engine_config_path(cfg)
    try:
        mtime = p.stat().st_mtime_ns
    except OSError:
        return None
    if (_engine_ctx["path"], _engine_ctx["mtime"]) != (p, mtime):
        try:
            args = [str(a) for a in json.loads(p.read_text(encoding="utf-8")).get("args") or []]
            n = int(args[args.index("--max-context" if "--max-context" in args else "--ctx") + 1])
        except (OSError, ValueError, TypeError, IndexError, AttributeError):
            n = None
        _engine_ctx.update(path=p, mtime=mtime, n=n if n and n >= 4096 else None)
    return _engine_ctx["n"]


OLLAMA_WINDOW = 32768                # what the guide says to give it, and what is planned for until Ollama says otherwise
_ollama_ctx: dict = {"key": None, "at": 0.0, "n": None}


def on_ollama(cfg: dict) -> bool:
    """Whether her model runs in this computer's Ollama instead of her engine (the port says so, as in server/llm.py)."""
    return engine_is_here(cfg) and str(cfg.get("cerys_url") or "").rstrip("/").endswith(":11434")


def ollama_context(cfg: dict) -> int | None:
    """The window Ollama gives her model. It cuts off what doesn't fit without a word, so planning for more loses the start of a conversation.
    Asked at most every ten seconds: the toolbar wants to know all the time. None when it isn't Ollama."""
    if not on_ollama(cfg):
        return None
    key = (cfg["cerys_url"], parse_model(str(cfg.get("model") or ""))[1])
    if _ollama_ctx["key"] != key or time.monotonic() - _ollama_ctx["at"] > 10:
        import gpu
        known = _ollama_ctx["n"] if _ollama_ctx["key"] == key else None
        _ollama_ctx.update(key=key, at=time.monotonic(), n=gpu.ollama_window(*key) or known)      # unloaded after a while: it comes back with the same window
    return _ollama_ctx["n"] or OLLAMA_WINDOW


api_context = lambda: None          # noqa: E731 - bound by llm.py: the active API model's window, or None
model_context = lambda cfg: None    # noqa: E731 - bound by llm.py: the owner's smaller window for this model, or None


def num_ctx(cfg: dict) -> int:
    """The context window the REPL plans for (compaction at compact_at of it, the reply budget above it). On her
    engine it is the engine's own --max-context, so it can't fall behind the model (it said 65,536 while every slot ran
    131,072), or less if the owner chose so for this model (/model context). CERYS_NUM_CTX overrides; other providers (Ollama) use the saved num_ctx."""
    if v := os.environ.get("CERYS_NUM_CTX"):
        try:
            return int(v)
        except ValueError:
            pass
    if parse_model(str(cfg.get("model") or ""))[0] == "cerys":
        if n := api_context() or ollama_context(cfg) or engine_context(cfg):
            return min(n, model_context(cfg) or n)
    return int(cfg.get("num_ctx") or DEFAULTS["num_ctx"])


def load() -> dict:
    cfg = dict(DEFAULTS)
    try:
        saved = json.loads(config_path().read_text())
        if isinstance(saved, dict):
            cfg.update({k: v for k, v in saved.items() if k in DEFAULTS})
    except (OSError, ValueError):
        pass
    # Only her engine's models can be saved (one brain, one model); any older choice goes back to her engine.
    if not str(cfg.get("model") or "").startswith("cerys:"):
        cfg["model"] = DEFAULT_MODEL
    # Env overrides (CERYS_MODEL=ollama:<its CPU model>)
    if v := os.environ.get("CERYS_MODEL"):
        cfg["model"] = v
    if v := os.environ.get("CERYS_THINK"):
        cfg["think"] = v
    explicit_url = os.environ.get("CERYS_OLLAMA_URL")
    if explicit_url:
        cfg["ollama_url"] = explicit_url
    if cfg["ollama_url"] != DEFAULTS["ollama_url"]:
        # Native-first: a URL aimed at this very machine (own hostname, LAN
        # address, or Tailscale IP) collapses to localhost, whether it came
        # from the saved config or the environment.  Remote hosts are untouched.
        cfg["ollama_url"] = local_ollama_url(cfg["ollama_url"])
    cfg["num_ctx"] = num_ctx(cfg)      # her engine's window (or CERYS_NUM_CTX); callers that keep cfg use num_ctx()
    if v := os.environ.get("CERYS_ENGINE_URL"):
        cfg["cerys_url"] = v
    if v := os.environ.get("CERYS_THEME"):
        cfg["theme"] = v
    if v := os.environ.get("CERYS_AUTO_COMPACT"):
        cfg["auto_compact"] = v.strip().lower() not in ("0", "false", "off", "no")
    if v := os.environ.get("CERYS_COMPACT_AT"):
        try:
            cfg["compact_at"] = float(v)
        except ValueError:
            pass
    if v := os.environ.get("CERYS_MAX_TOOL_ROUNDS"):
        try:
            cfg["max_tool_rounds"] = int(v)
        except ValueError:
            pass
    if v := os.environ.get("CERYS_TRUST"):
        cfg["trust"] = v.strip().lower() not in ("0", "false", "off", "no")
    if v := os.environ.get("CERYS_SUBAGENT_WRITE_ROLES"):
        cfg["subagent_write_roles"] = v.strip().lower() not in ("0", "false", "off", "no")
    for env_key, cfg_key, lo, hi in (
            ("CERYS_SUBAGENT_CONCURRENCY", "subagent_concurrency", 1, 8),
            ("CERYS_RESEARCH_PARALLEL", "research_parallel", 1, 6),
            ("CERYS_TOOL_PARALLEL_MAX", "tool_parallel_max", 1, 8)):
        if v := os.environ.get(env_key):
            try:
                cfg[cfg_key] = max(lo, min(hi, int(v)))
            except ValueError:
                pass
    if v := os.environ.get("CERYS_CODE_MODE"):
        cfg["code_mode"] = v.strip().lower() not in ("0", "false", "off", "no")
    if v := os.environ.get("CERYS_DESKTOP_TOOLS"):
        cfg["desktop_tools"] = v.strip().lower() not in ("0", "false", "off", "no")
    if v := os.environ.get("CERYS_CHECKPOINTS"):
        cfg["checkpoints"] = v.strip().lower() not in ("0", "false", "off", "no")
    if v := os.environ.get("CERYS_READ_BEFORE_WRITE"):
        cfg["read_before_write"] = v.strip().lower() not in ("0", "false", "off", "no")
    if any(k in os.environ for k in ("CERYS_POST_EDIT_FORMAT", "CERYS_POST_EDIT_LINT")):
        pe = dict(cfg.get("post_edit") or {})
        for env_key, key in (("CERYS_POST_EDIT_FORMAT", "format"),
                             ("CERYS_POST_EDIT_LINT", "lint")):
            if env_key in os.environ:
                pe[key] = os.environ[env_key].strip().lower() not in ("0", "false", "off", "no")
        cfg["post_edit"] = pe
    return cfg


def change(key: str, value) -> Path:
    """Keep one setting ("theme", or "web_search.provider" in a group) and leave the rest of the file as it is. `save` writes everything it is
    given: with it, whatever a CERYS_* variable said for this one run was kept for good by the next /theme."""
    top, _, sub = key.partition(".")
    if top not in DEFAULTS or (sub and sub not in DEFAULTS[top]):
        raise ValueError(f"no setting '{key}'")
    try:
        saved = json.loads(config_path().read_text())
    except FileNotFoundError:
        saved = {}
    except (OSError, ValueError) as err:
        raise ValueError(f"{config_path()} can't be read, so nothing was changed ({type(err).__name__})") from None
    if not isinstance(saved, dict):
        raise ValueError(f"{config_path()} holds no settings, so nothing was changed")
    if sub:
        saved[top] = {**(saved[top] if isinstance(saved.get(top), dict) else {}), sub: value}
    else:
        saved[top] = value
    return save(saved)


def save(cfg: dict) -> Path:
    cdir = config_dir()
    cdir.mkdir(parents=True, exist_ok=True)
    os.chmod(cdir, 0o700)
    tmp = cdir / "config.json.tmp"
    tmp.write_text(json.dumps(cfg, indent=2))
    os.chmod(tmp, 0o600)
    tmp.replace(cdir / "config.json")
    return cdir / "config.json"
