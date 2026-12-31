"""Settings and secrets management.

Settings live in data/config.json. Secrets live in data/secrets.json (mode 0600)
and are never returned by the API or written to reports/logs.
"""

from __future__ import annotations

import copy
import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
# THINKTANK_DATA_DIR / THINKTANK_REPORTS_DIR let tests (and Cerys Desktop's tests) use throwaway folders.
DATA_DIR = Path(os.environ.get("THINKTANK_DATA_DIR") or ROOT / "data")
RUNS_DIR = DATA_DIR / "runs"
REPORTS_DIR = Path(os.environ.get("THINKTANK_REPORTS_DIR") or ROOT / "reports")
PROMPTS_DIR = ROOT / "prompts"
STATIC_DIR = ROOT / "static"
DIALOG_DIR = ROOT / "docs"
DB_PATH = DATA_DIR / "thinktank.db"
CONFIG_PATH = DATA_DIR / "config.json"
SECRETS_PATH = DATA_DIR / "secrets.json"

# Model providers. "cerys" is Cerys's brain: her one model through her model door (OpenAI-style /v1 on the brain,
# 127.0.0.1:8190), with a model-only key made by Cerys's `scripts/model_keys.py add thinktank`. Nothing to pick: her
# model is whatever she runs (/model in her REPL or Cerys Desktop switches it everywhere).
PROVIDERS = ("cerys", "ollama", "api")
CERYS_MODEL = "cerys"
# Model names from older installs that no longer exist in the owner's Ollama.
DEAD_OLLAMA_DEFAULTS = {"qwen3:14b"}

DEFAULT_CONFIG: dict[str, Any] = {
    "provider": "cerys",
    "cerys": {
        "base_url": "http://127.0.0.1:8190/v1",
        "key_file": "~/.config/cerys/keys/thinktank.key",
    },
    "ollama": {
        "base_url": "http://localhost:11434",
        "default_model": "qwen3:8b",
    },
    "api": {
        "base_url": "https://api.openai.com/v1",
        "default_model": "",
        "input_cost_per_mtok": 0.0,
        "output_cost_per_mtok": 0.0,
    },
    "role_providers": {
        "scout": "",
        "forecaster": "",
        "inventor": "",
        "critic": "",
        "judge": "",
    },
    "role_models": {
        "scout": "",
        "forecaster": "",
        "inventor": "",
        "critic": "",
        "judge": "",
    },
    "search": {
        "provider": "auto",
        "ask_first": True,                 # show the owner the exact words before any search goes out (privacy.py)
        "max_queries": 8,
        "results_per_query": 4,
        "max_pages": 8,
        "max_signals": 16,
    },
    "run": {
        "default_industry": "developer tooling",
        "industries": [
            "developer tooling",
            "small business logistics",
            "personal finance",
            "healthcare administration",
            "education technology",
        ],
        "ideas_per_report": 5,
        "predictions": 4,
        "ideas_per_inventor": 2,
        "include_wildcard": True,
        "max_ideas": 8,
        "max_llm_calls": 30,
        "max_tokens": 150000,
        "temperature": 0.2,
        "scoring_weights": {
            "buildability": 0.2,
            "timing": 0.2,
            "newness": 0.2,
            "competition": 0.1,
            "market_size": 0.15,
            "helps_people": 0.15,
        },
    },
    # Ask (thinktank/ask.py): a question or a situation, always on this computer's own models.
    "ask": {"max_llm_calls": 40, "max_tokens": 260000, "keep": 5, "deep": True},
    # The Council (thinktank/council.py): seats argue one idea out loud, the Scribe chairs and gives the verdict.
    # Each seat borrows a pipeline role's route (champion=inventor, advocate=critic, pragmatist=forecaster,
    # scribe=judge) unless it has its own provider/model here; temperatures keep the seats apart on one model.
    "council": {
        "rounds": 2,
        "pragmatist": False,
        "deep": True,
        "words_per_turn": 80,
        "max_llm_calls": 20,
        "max_tokens": 80000,
        "seat_providers": {"champion": "", "advocate": "", "pragmatist": "", "scribe": ""},
        "seat_models": {"champion": "", "advocate": "", "pragmatist": "", "scribe": ""},
        "seat_temperatures": {"champion": 0.9, "advocate": 0.6, "pragmatist": 0.4, "scribe": 0.2},
    },
}

SEAT_KEYS = ("champion", "advocate", "pragmatist", "scribe")
SEAT_ROLES = {"champion": "inventor", "advocate": "critic", "pragmatist": "forecaster", "scribe": "judge"}

SECRET_DEFAULTS: dict[str, str] = {
    "api_key": "",
    "tavily_api_key": "",
}

ENV_SECRETS = {
    "api_key": "THINKTANK_API_KEY",                     # the name of a variable, not a key; check_private: ok
    "tavily_api_key": "TAVILY_API_KEY",
}

ROLE_KEYS = ("scout", "forecaster", "inventor", "critic", "judge")


def ensure_dirs() -> None:
    """Create the project's local data directories with owner-only permissions."""
    for path in (DATA_DIR, RUNS_DIR, REPORTS_DIR, PROMPTS_DIR, STATIC_DIR, DIALOG_DIR):
        path.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(DATA_DIR, 0o700)
        os.chmod(RUNS_DIR, 0o700)
        os.chmod(REPORTS_DIR, 0o700)
    except OSError:
        pass


def _deep_merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if key in out and isinstance(out[key], dict) and isinstance(value, dict):
            out[key] = _deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _sanitize_loaded(cfg: dict[str, Any]) -> dict[str, Any]:
    """Merge loaded config over defaults, coercing a few fields to safe types."""
    pre_cerys = isinstance(cfg, dict) and "cerys" not in cfg   # written before Cerys's brain was a choice
    merged = _deep_merge(DEFAULT_CONFIG, cfg if isinstance(cfg, dict) else {})
    # Booleans / ints that come in as strings from a hand-edited file or form
    run = merged["run"]
    for key in ("ideas_per_report", "predictions", "ideas_per_inventor", "max_ideas",
                "max_llm_calls", "max_tokens"):
        try:
            run[key] = int(run[key])
        except (TypeError, ValueError):
            run[key] = DEFAULT_CONFIG["run"][key]
    run["ideas_per_report"] = max(1, min(10, run["ideas_per_report"]))
    run["predictions"] = max(1, min(8, run["predictions"]))
    run["ideas_per_inventor"] = max(1, min(4, run["ideas_per_inventor"]))
    run["max_ideas"] = max(1, min(20, run["max_ideas"]))
    run["max_llm_calls"] = max(1, run["max_llm_calls"])
    run["max_tokens"] = max(1000, run["max_tokens"])
    try:
        run["temperature"] = max(0.0, min(1.5, float(run["temperature"])))
    except (TypeError, ValueError):
        run["temperature"] = DEFAULT_CONFIG["run"]["temperature"]
    run["include_wildcard"] = bool(run.get("include_wildcard", True))
    if not isinstance(run.get("industries"), list):
        run["industries"] = list(DEFAULT_CONFIG["run"]["industries"])
    run["industries"] = [str(x).strip() for x in run["industries"] if str(x).strip()]

    weights = _deep_merge(DEFAULT_CONFIG["run"]["scoring_weights"],
                          run.get("scoring_weights") if isinstance(run.get("scoring_weights"), dict) else {})
    clean_weights: dict[str, float] = {}
    for key in DEFAULT_CONFIG["run"]["scoring_weights"]:
        try:
            clean_weights[key] = max(0.0, float(weights.get(key, 0.0)))
        except (TypeError, ValueError):
            clean_weights[key] = 0.0
    if sum(clean_weights.values()) <= 0:
        clean_weights = dict(DEFAULT_CONFIG["run"]["scoring_weights"])
    run["scoring_weights"] = clean_weights

    search = merged["search"]
    for key in ("max_queries", "results_per_query", "max_pages", "max_signals"):
        try:
            search[key] = int(search[key])
        except (KeyError, TypeError, ValueError):
            search[key] = DEFAULT_CONFIG["search"][key]
    search["ask_first"] = search.get("ask_first") is not False      # only a plain "no" turns it off
    search["max_queries"] = max(1, min(16, search["max_queries"]))
    search["results_per_query"] = max(1, min(10, search["results_per_query"]))
    search["max_pages"] = max(1, min(16, search["max_pages"]))
    search["max_signals"] = max(1, min(40, search["max_signals"]))

    if merged.get("provider") not in PROVIDERS:
        merged["provider"] = DEFAULT_CONFIG["provider"]
    # A config from before Cerys's brain existed had Ollama as its only/default provider; move it to the new default
    # once. After any save the "cerys" section is present, so an explicit choice of Ollama or API sticks.
    if pre_cerys and merged["provider"] == "ollama":
        merged["provider"] = DEFAULT_CONFIG["provider"]
    for role in ROLE_KEYS:
        merged["role_providers"][role] = str(merged["role_providers"].get(role) or "")
        if merged["role_providers"][role] not in ("",) + PROVIDERS:
            merged["role_providers"][role] = ""
        merged["role_models"][role] = str(merged["role_models"].get(role) or "")
    for section, keys in (("cerys", ("base_url", "key_file")),
                          ("ollama", ("base_url", "default_model")),
                          ("api", ("base_url", "default_model"))):
        for key in keys:
            merged[section][key] = str(merged[section].get(key) or "")
    if merged["ollama"]["default_model"] in DEAD_OLLAMA_DEFAULTS:
        merged["ollama"]["default_model"] = DEFAULT_CONFIG["ollama"]["default_model"]
    for key in ("input_cost_per_mtok", "output_cost_per_mtok"):
        try:
            merged["api"][key] = max(0.0, float(merged["api"].get(key, 0.0)))
        except (TypeError, ValueError):
            merged["api"][key] = 0.0
    merged["council"] = _sanitize_council(merged.get("council"))
    ask, base = (merged.get("ask") if isinstance(merged.get("ask"), dict) else {}), DEFAULT_CONFIG["ask"]
    merged["ask"] = {"max_llm_calls": _int_in(ask.get("max_llm_calls"), 10, 120, base["max_llm_calls"]),
                     "max_tokens": _int_in(ask.get("max_tokens"), 20000, 1000000, base["max_tokens"]),
                     "keep": _int_in(ask.get("keep"), 2, 8, base["keep"]), "deep": ask.get("deep") is not False}
    return merged


def _int_in(value: Any, low: int, high: int, default: int) -> int:
    try:
        return max(low, min(high, int(value)))
    except (TypeError, ValueError):
        return default


def _sanitize_council(raw: Any) -> dict[str, Any]:
    base = DEFAULT_CONFIG["council"]
    council = _deep_merge(base, raw if isinstance(raw, dict) else {})
    out: dict[str, Any] = {
        "rounds": _int_in(council.get("rounds"), 1, 4, base["rounds"]),
        "pragmatist": bool(council.get("pragmatist")),
        "deep": council.get("deep") is not False,
        "words_per_turn": _int_in(council.get("words_per_turn"), 30, 200, base["words_per_turn"]),
        "max_llm_calls": _int_in(council.get("max_llm_calls"), 6, 80, base["max_llm_calls"]),
        "max_tokens": _int_in(council.get("max_tokens"), 5000, 500000, base["max_tokens"]),
        "seat_providers": {}, "seat_models": {}, "seat_temperatures": {},
    }
    for seat in SEAT_KEYS:
        prov = str((council.get("seat_providers") or {}).get(seat) or "").strip()
        out["seat_providers"][seat] = prov if prov in PROVIDERS else ""
        out["seat_models"][seat] = str((council.get("seat_models") or {}).get(seat) or "").strip()[:200]
        value = (council.get("seat_temperatures") or {}).get(seat)
        try:
            temp = float(value) if value is not None else base["seat_temperatures"][seat]
        except (TypeError, ValueError):
            temp = base["seat_temperatures"][seat]
        out["seat_temperatures"][seat] = round(max(0.0, min(1.5, temp)), 2)
    return out


def _legacy_config_needs_save(raw: object, merged: dict[str, Any]) -> bool:
    """True when load_config fixed a legacy shape or a dead default and should write it back."""
    if not isinstance(raw, dict):
        return False
    if "cerys" not in raw and merged.get("provider") == DEFAULT_CONFIG["provider"]:
        return True
    ollama = raw.get("ollama")
    if isinstance(ollama, dict) and str(ollama.get("default_model") or "") in DEAD_OLLAMA_DEFAULTS:
        return True
    return False


def load_config() -> dict[str, Any]:
    ensure_dirs()
    if CONFIG_PATH.exists():
        try:
            with CONFIG_PATH.open("r", encoding="utf-8") as fh:
                raw = json.load(fh)
        except (OSError, json.JSONDecodeError):
            raw = {}
        merged = _sanitize_loaded(raw)
        if _legacy_config_needs_save(raw, merged):
            save_config(merged)
        return merged
    cfg = copy.deepcopy(DEFAULT_CONFIG)
    save_config(cfg)
    return cfg


def save_config(config: dict[str, Any]) -> dict[str, Any]:
    ensure_dirs()
    data = {k: v for k, v in (config if isinstance(config, dict) else {}).items()
            if k != "secrets_status"}
    clean = _sanitize_loaded(data)
    payload = json.dumps(clean, indent=2, ensure_ascii=False) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".config-", dir=str(DATA_DIR))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.chmod(tmp, 0o600)
        os.replace(tmp, CONFIG_PATH)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return clean


def load_secrets() -> dict[str, str]:
    ensure_dirs()
    secrets = dict(SECRET_DEFAULTS)
    if SECRETS_PATH.exists():
        try:
            with SECRETS_PATH.open("r", encoding="utf-8") as fh:
                raw = json.load(fh)
            if isinstance(raw, dict):
                for key in SECRET_DEFAULTS:
                    if isinstance(raw.get(key), str):
                        secrets[key] = raw[key]
        except (OSError, json.JSONDecodeError):
            pass
    return secrets


def redact(text: object, secrets: dict[str, str] | None = None) -> str:
    """Hide known API keys, bearer headers, URL credentials and query secrets from an error string."""
    out = str(text or "")
    values = set()
    for name in ("api_key", "tavily_api_key"):
        try:
            value = get_secret(name, secrets)
        except Exception:
            value = ""
        if value and len(value) >= 6:
            values.add(value)
    if secrets:
        for value in secrets.values():
            value = str(value or "").strip()
            if len(value) >= 6:
                values.add(value)
    for value in sorted(values, key=len, reverse=True):
        out = out.replace(value, "[redacted]")
    out = re.sub(r"(?i)(authorization:\s*bearer\s+)\S+", r"\1[redacted]", out)
    out = re.sub(r"(?i)([?&](?:api_?key|key|token|secret|password)=)[^&\s\"']+", r"\1[redacted]", out)
    out = re.sub(r"(https?://)[^/\s:@\"']+:[^/\s@\"']+@", r"\1[redacted]@", out)
    return out


def get_secret(name: str, secrets: dict[str, str] | None = None) -> str:
    """Return a secret from the private file, falling back to its env var."""
    sec = secrets if secrets is not None else load_secrets()
    value = (sec.get(name) or "").strip()
    if value:
        return value
    return os.environ.get(ENV_SECRETS.get(name, ""), "").strip()


def save_secrets(secrets: dict[str, str]) -> dict[str, str]:
    ensure_dirs()
    clean = {key: str(secrets.get(key) or "").strip() for key in SECRET_DEFAULTS}
    payload = json.dumps(clean, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".secrets-", dir=str(DATA_DIR))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        os.chmod(tmp, 0o600)
        os.replace(tmp, SECRETS_PATH)
        os.chmod(SECRETS_PATH, 0o600)
    finally:
        if os.path.exists(tmp):
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return clean


def sanitize_config(config: dict[str, Any], secrets: dict[str, str] | None = None) -> dict[str, Any]:
    """Config safe to hand to the browser: secrets replaced with flags."""
    sec = secrets if secrets is not None else load_secrets()
    out = copy.deepcopy(config)
    out["secrets_status"] = {
        "api_key_set": bool(get_secret("api_key", sec)),
        "api_key_in_file": bool((sec.get("api_key") or "").strip()),
        "tavily_api_key_set": bool(get_secret("tavily_api_key", sec)),
        "tavily_api_key_in_file": bool((sec.get("tavily_api_key") or "").strip()),
    }
    return out


def cerys_key(config: dict[str, Any]) -> str:
    """Cerys's model key for the think-tank, read from its key file (never stored here). "" when it's missing."""
    raw = (config.get("cerys", {}).get("key_file") or DEFAULT_CONFIG["cerys"]["key_file"]).strip()
    try:
        return Path(raw).expanduser().read_text(encoding="utf-8").strip()
    except (OSError, UnicodeDecodeError):
        return ""


def role_route(config: dict[str, Any], role: str) -> tuple[str, str]:
    """Return (provider, model) for a pipeline role. Cerys's brain has one model, so its model is always "cerys"."""
    provider = (config.get("role_providers", {}).get(role) or config.get("provider") or "ollama").strip()
    if provider not in PROVIDERS:
        provider = "ollama"
    if provider == "cerys":
        return provider, CERYS_MODEL
    model = (config.get("role_models", {}).get(role) or "").strip()
    if not model:
        if provider == "api":
            model = (config.get("api", {}).get("default_model") or "").strip()
        else:
            model = (config.get("ollama", {}).get("default_model") or "").strip()
    return provider, model


def all_role_routes(config: dict[str, Any]) -> dict[str, dict[str, str]]:
    return {role: {"provider": p, "model": m} for role in ROLE_KEYS for p, m in [role_route(config, role)]}


def seat_route(config: dict[str, Any], seat: str) -> dict[str, Any]:
    """(provider, model, temperature) for a council seat: its own provider/model if set, else its pipeline role's."""
    council = config.get("council") or DEFAULT_CONFIG["council"]
    provider = (council.get("seat_providers", {}).get(seat) or "").strip()
    model = (council.get("seat_models", {}).get(seat) or "").strip()
    if not provider and not model:
        provider, model = role_route(config, SEAT_ROLES[seat])
    else:
        provider = provider if provider in PROVIDERS else role_route(config, SEAT_ROLES[seat])[0]
        if provider == "cerys":
            model = CERYS_MODEL
        elif not model:
            model = role_route({**config, "provider": provider, "role_providers": {}, "role_models": {}},
                               SEAT_ROLES[seat])[1]
    temps = council.get("seat_temperatures") or {}
    try:
        temperature = float(temps.get(seat, DEFAULT_CONFIG["council"]["seat_temperatures"][seat]))
    except (TypeError, ValueError):
        temperature = DEFAULT_CONFIG["council"]["seat_temperatures"][seat]
    return {"provider": provider, "model": model, "temperature": temperature}
