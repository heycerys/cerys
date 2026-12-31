"""Load settings.toml (editable) and secrets.toml (generated on the server, never synced)."""
import fnmatch
import os
import tomllib
from pathlib import Path

# Never let a model library phone home or talk to Hugging Face on its own: downloads are explicit, pinned
# and fetched by our own code (scripts/model_pins.py).
for _key, _value in (("HF_HUB_DISABLE_TELEMETRY", "1"), ("DO_NOT_TRACK", "1"), ("HF_HUB_DISABLE_UPDATE_CHECK", "1"),
                     ("HF_HUB_OFFLINE", "1"), ("TRANSFORMERS_OFFLINE", "1")):
    os.environ.setdefault(_key, _value)

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
# ASSISTANT_DATA_DIR / ASSISTANT_WORKSPACE exist so tests can run against throwaway folders, and ASSISTANT_SETTINGS / ASSISTANT_SECRETS /
# ASSISTANT_MODELS so they can run in a clone that isn't set up.
DATA_DIR = Path(os.environ.get("ASSISTANT_DATA_DIR") or ROOT / "data")
MODELS_DIR = Path(os.environ.get("ASSISTANT_MODELS") or ROOT / "data" / "models")   # downloaded voice models (not user data)
SYSTEM_PROMPT_PATH = CONFIG_DIR / "system_prompt.md"   # phone-mode layer, editable in the app
PERSONA_PATH = CONFIG_DIR / "cerys_persona.md"

with open(os.environ.get("ASSISTANT_SETTINGS") or CONFIG_DIR / "settings.toml", "rb") as f:
    settings = tomllib.load(f)

_secrets_path = Path(os.environ.get("ASSISTANT_SECRETS") or CONFIG_DIR / "secrets.toml")
secrets = tomllib.load(open(_secrets_path, "rb")) if _secrets_path.exists() else {}
# Who may use the app is personal, so it lives in secrets.toml (not in git). An empty list lets nobody in.
if "allowed_logins" in secrets:
    settings["server"]["allowed_logins"] = list(secrets["allowed_logins"])
settings["server"].setdefault("allowed_logins", [])

WORKSPACE = Path(os.environ.get("ASSISTANT_WORKSPACE") or ROOT / settings["workspace"]["dir"]).resolve()
NOTES_DIR = WORKSPACE / "notes"
FILES_DIR = WORKSPACE / "files"
HISTORY_DIR = WORKSPACE / ".history"  # previous versions of overwritten notes/files; not reachable by tools

# Owner-only: these hold chat history, logs and the user's notes and files. The chmod also fixes
# folders created earlier with looser permissions (e.g. by deploy.sh's mkdir).
for d in (DATA_DIR, WORKSPACE, NOTES_DIR, FILES_DIR, HISTORY_DIR):
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)

# What the assistant keeps, and for how long. settings.toml [privacy] overrides these defaults.
PRIVACY = {
    "conversation_days": 90, "tool_log_days": 30, "timings_days": 30,
    "backup_days": 30, "backup_versions": 10,
    "reminder_days": 30, "pending_hours": 24, "job_days": 30,
    "max_conversations": 300, "max_tool_log_rows": 2000, "max_timing_rows": 2000,
    "max_reminders": 500, "max_jobs": 100,
    "excluded_names": [".env", ".env.*", "*.key", "*.pem", "*.p12", "*.pfx", "*.kdbx", "*secret*",
                       "*password*", "*credential*", "id_rsa*", "id_ed25519*", "id_ecdsa*",
                       ".netrc", ".npmrc", ".pypirc"],
} | settings.get("privacy", {})


def voice_enabled() -> bool:
    """False when the owner installed without voice or switched it off explicitly."""
    if os.environ.get("CERYS_VOICE", "1").strip().lower() in ("0", "off", "false", "no"):
        return False
    return not (MODELS_DIR / "voice.disabled").exists()


def allow_model_downloads() -> bool:
    """Downloads of pinned HF models are opt-in (installer voice choice or explicit setting/env)."""
    if os.environ.get("CERYS_ALLOW_MODEL_DOWNLOADS", "").strip().lower() in ("1", "true", "yes", "on"):
        return True
    return bool(settings.get("stt", {}).get("allow_model_download", False))


def is_excluded(name: str) -> bool:
    """True if a file or folder name looks like it holds secrets (privacy exclusion list)."""
    name = name.lower()
    return any(fnmatch.fnmatchcase(name, pat.lower()) for pat in PRIVACY["excluded_names"])


def read_system_prompt() -> str:
    try:
        return SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        return "You are a helpful voice assistant. Keep answers short."


def read_persona() -> str:
    """Cerys's core persona, the same everywhere."""
    try:
        return PERSONA_PATH.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return ""


def read_light() -> tuple[str, str]:
    """(persona, instructions) of light mode: short ones, for a computer that reads slowly."""
    folder = PERSONA_PATH.parent
    return tuple((folder / name).read_text(encoding="utf-8").strip() for name in ("cerys_light.md", "system_prompt_light.md"))


def write_system_prompt(text: str) -> None:
    tmp = SYSTEM_PROMPT_PATH.with_suffix(".tmp")
    tmp.write_text(text, encoding="utf-8")
    tmp.replace(SYSTEM_PROMPT_PATH)
