"""One permission policy for Cerys's brain (hands, tools, MCP): how free she is, the owner's own list, and the hard safety floor.

Three presets, careful, moderate and free, and the list are shared with the Repls: scripts/freedom.py. "Trust mode" below is the free one.

In trust mode Cerys acts on her own like the owner would -
reading, writing, installing, launching apps, restarting user services - and only genuinely
destructive, no-way-back actions still stop for a confirmation tap:

  * disk wipes / formatting / writing to block devices
  * deleting the home folder, root, or whole system paths (a project subfolder is fine)
  * shutdown, reboot, poweroff, halt, suspend, hibernate, loginctl power actions
  * network teardown (nmcli, iptables, nft, ufw, resolvectl, state-changing ip commands)
  * sudo / su / doas / pkexec (refused by hands: the owner runs those themselves)
  * sensitive files: key/credential folders and secret-file names

What is chosen in Settings counts; until then `mode` in [permissions]: a preset, or "trust" for free and "ask" for careful, as before 2026-12-28.
CERYS_PERMISSION_MODE overrides both. Nothing here talks to the network or stores anything.
"""
from __future__ import annotations

import contextvars
import importlib.util
import os
import re

from .config import ROOT, settings

DEFAULT_MODE = "moderate"
# Set while a tool runs for a message that came from somewhere trust mode doesn't reach (Telegram: server/telegram.py). Then every
# change asks, whatever the setting says.
ask_here: contextvars.ContextVar[bool] = contextvars.ContextVar("ask_here", default=False)


def preset() -> str:
    """careful, moderate or free. Read live, so that a change in Settings counts at once."""
    if ask_here.get():
        return "careful"
    env = (os.environ.get("CERYS_PERMISSION_MODE") or "").strip().lower()
    if (env := freedom.OLDER.get(env, env)) in freedom.PRESETS:
        return env
    return freedom.preset(str((settings.get("permissions") or {}).get("mode") or DEFAULT_MODE))


def is_trust() -> bool:
    return preset() == "free"


def listed(tool: str, args: dict | None = None, cwd: str = "") -> str:
    """What the owner's own list says to this call: "block", "ask", "allow" or "". From Telegram an allow doesn't count."""
    rule = freedom.says(tool, args, cwd)
    return "" if rule is None or rule.do == "allow" and ask_here.get() else rule.do


def wants_tap(tool: str, args: dict | None = None, everyday: bool = True) -> bool:
    """Does a tool that acts on the computer wait for a tap? `everyday`: this call is harmless enough for the moderate preset."""
    said = listed(tool, args)
    if said:
        return said != "allow"
    now = preset()
    return now == "careful" or now == "moderate" and not (everyday and tool in freedom.EVERYDAY)


# Catastrophic, hard to undo, or system-wide in a way that can strand the machine. These survive
# trust mode and always need the owner's confirmation tap. Kept deliberately narrow and aligned
# with desk/safety.py's AUTO_HARD_FLOOR.
HARD_FLOOR = [
    r"\bmkfs(?:\.\w+)?\b", r"\bwipefs\b",
    r"\bdd\b[^\n]*\bof=/dev/(?:sd|nvme|hd|vd|disk|mmcblk)", r">\s*/dev/(?:sd|nvme|hd|vd|disk|mmcblk)",
    r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:",                       # fork bomb
    # deleting a whole root-ish path, not a project subdirectory
    r"\brm\s+(?:-\S+\s+)*-\S*[rf]\S*\s+(?:--\s+)?(?:"
    r"/(?:\s|$|\*)|~/?\s*$|\$HOME/?\s*$|\./?\s*$|/\*|\*|"
    r"/(?:etc|usr|boot|dev|sys|var|root)(?:/|\s|$)|/home(?:\s|$))",
    r"\bch(?:mod|own)\s+-R\b[^\n]*\s/(?:\s|$)",
    r"\b(?:shutdown|reboot|poweroff|halt)\b",
    r"\bsystemctl\s+(?:poweroff|reboot|halt|suspend|hibernate)\b",
    r"\bloginctl\s+(?:poweroff|reboot|halt|suspend|hibernate)\b",
    # destructive git history/work loss
    r"\bgit\s+reset\s+--hard\b", r"\bgit\s+clean\s+-\S*f",
    r"\bgit\s+push\b[^\n]*(?:--force|\s-f\b)", r"\bgit\s+checkout\s+--\s",
    r"\b(?:nmcli|iptables|nft|ufw|resolvectl)\b",                      # can cut the network
    r"\bip\s+(?:link|addr|address|route|rule|neighbor|neigh)\b[^\n]*"
    r"\b(?:set|add|del|delete|change|replace|flush|append|prepend|down|up)\b",
    r"shutil\.rmtree\(\s*['\"](?:/|~|\.)['\"]",
]
HARD_FLOOR_RE = re.compile("|".join(HARD_FLOOR), re.IGNORECASE)
# Alias used by the desk.
AUTO_HARD_FLOOR_RE = HARD_FLOOR_RE

# Arbitrary Python/one-liners naming a system path AND doing something destructive still ask.
_SYS_PATH_RE = re.compile(r"['\"](?:/(?:etc|usr|boot|dev|sys|var|root)(?:/|['\"]|$)|~|\$HOME)")
_PY_RISK_RE = re.compile(
    r"shutil\.rmtree|os\.remove|os\.unlink|os\.rmdir|\.unlink\(|\.rmdir\(|subprocess|os\.system|os\.popen|"
    r"open\(|write_text|write_bytes", re.IGNORECASE)


def _load_rule(name: str):
    spec = importlib.util.spec_from_file_location(f"server_{name}", ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# The desk uses the same files.
delete_rule = _load_rule("delete_rule")     # deleting the home folder or the system, however it is written
net_words = _load_rule("net_words")         # which programs in a command go online, for the network log
freedom = _load_rule("freedom")             # the three presets and their own list
send_rule = _load_rule("send_rule")         # sending something out of this computer to a place they didn't name
sensitive = _load_rule("sensitive")         # one shared table of keys, secret folders and secret names
sensitive.add_names((settings.get("privacy") or {}).get("excluded_names") or [])


def is_hard_floor(text: str, cwd: str = "") -> bool:
    text = text or ""
    if HARD_FLOOR_RE.search(text) or delete_rule.deletes_core(text, cwd):
        return True
    return bool(_PY_RISK_RE.search(text) and _SYS_PATH_RE.search(text))
