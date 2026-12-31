"""Her skills at the desk, in both Repls: /skill, /<name of a skill>, and the tools load_skill and save_skill.

The format, the folders and the rules are in ../scripts/skill_store.py, the same as on the phone. Here: their own folder (~/.config/cerys/skills,
shared with the phone; CERYS_CONFIG_DIR or the desk config folder's parent in tests), the project's skills, fetching one from an address they typed,
and what the commands say.
"""
from __future__ import annotations

import os
import re
import tempfile
from pathlib import Path

import net_ledger
from safety import Safety, redact

rules = Safety.shared_rule("skill_store")
Refused, Skill = rules.Refused, rules.Skill
MAX_FETCH = 200_000


def user_dir() -> Path:
    """The same shared folder as the phone (~/.config/cerys/skills); the test overrides in env point it at their own."""
    if shared := os.environ.get("CERYS_CONFIG_DIR"):
        base = Path(shared).expanduser()
    elif desk := os.environ.get("CERYS_DESK_CONFIG_DIR"):
        base = Path(desk).expanduser().parent
    else:
        base = Path.home() / ".config" / "cerys"
    return base / "skills"


def store(workdir: str = ".") -> "rules.Store":
    return rules.Store(user_dir(), Path(workdir))


def load_all(workdir: str = ".") -> dict:
    return store(workdir).all()


def usable(workdir: str = ".") -> dict:
    return store(workdir).usable("desk")


def prompt_lines(workdir: str = ".") -> list[str]:
    return store(workdir).listing("desk")


def list_lines(workdir: str = ".") -> list[str]:
    """For /skill: built in, their own, the project's."""
    skills = load_all(workdir)
    out = []
    for source, title in (("user", "Yours"), ("project", "This project's"), ("builtin", "Built in")):
        rows = [s for s in skills.values() if s.source == source]
        if rows:
            out.append(title)
            out += [f"  /{s.name}" + ("" if s.on else "  (off)") + ("" if "desk" in s.where else "  (phone only)") + f"  {s.description}" for s in rows]
    return out or ["(no skills)"]


def instructions(name: str, workdir: str = ".", arguments: str = "") -> str:
    try:
        return store(workdir).text(name, "desk", arguments)
    except Refused as e:
        return f"Error: {e}"


def import_skill(src: str, workdir: str = ".") -> str:
    """From a file, a folder or an address they typed."""
    src = src.strip()
    if not re.match(r"^https?://", src):
        try:
            skill = store(workdir).bring(Path(src))
        except (Refused, OSError) as e:
            return f"Error: {e}"
        return f"Imported the skill '{skill.name}'. Read it once with /skill show {skill.name}: she will follow it."
    import requests
    sent = len(src.encode("utf-8"))
    try:
        with requests.get(src, timeout=20, headers={"User-Agent": "skill-import"}, stream=True) as r:
            r.raise_for_status()
            raw = r.raw.read(MAX_FETCH + 1, decode_content=True)
        net_ledger.record_url(src, "cerys.skill_import", "private", bytes_sent=sent, outcome="ok")
    except Exception as e:  # noqa: BLE001
        net_ledger.record_url(src, "cerys.skill_import", "private", bytes_sent=sent, outcome="error")
        return f"Error fetching {src}: {e}"
    text = redact(raw.decode("utf-8", "replace"))
    if len(raw) > MAX_FETCH or text.lstrip()[:1] == "<":
        return "Error: that address isn't a skill file. It has to be the .md file itself (on GitHub: the Raw button)."
    with tempfile.TemporaryDirectory(prefix="cerys-skill-") as folder:
        last = re.sub(r"[^\w.-]", "-", src.split("?")[0].rstrip("/").rsplit("/", 1)[-1]) or "skill.md"
        before = src.split("?")[0].rstrip("/").rsplit("/", 2)[-2] if last.lower() == "skill.md" and src.count("/") > 3 else ""
        path = Path(folder) / (re.sub(r"[^\w-]", "-", before) or "imported") / last
        path.parent.mkdir()
        path.write_text(text, encoding="utf-8")
        try:
            skill = store(workdir).bring(path if last.lower() != "skill.md" else path.parent)
        except (Refused, OSError) as e:
            return f"Error: {e}"
    return f"Imported the skill '{skill.name}'. It comes from outside: read it with /skill show {skill.name} before she uses it."


def remove_skill(name: str, workdir: str = ".") -> str:
    try:
        return f"Removed skill '{store(workdir).remove(name).name}'."
    except (Refused, OSError) as e:
        return f"Error: {e}"


def switch(name: str, on: bool, workdir: str = ".") -> str:
    try:
        store(workdir).switch(name, on)
    except (Refused, OSError) as e:
        return f"Error: {e}"
    return f"The skill '{rules.slug(name)}' is {'on' if on else 'off: she no longer sees it'}."


NEW = ("I want a new skill: {what}\n\nLoad the skill-maker skill and follow it. If something you need to know is missing, ask me first (at most two questions). "
       "Then save it with save_skill; I will see the whole text before it is kept.")
CHANGE = ("Change my skill '{name}': {what}\n\nLoad it with load_skill first, make that change and nothing else, and save the whole new version with save_skill under the same name.")


# --- her tools ---
def tool_load_skill(name: str) -> str:
    return instructions(name)


def tool_save_skill(name: str, description: str, instructions: str, where: str = "both") -> str:
    """Only runs after their yes (safety.py: ASK_ALWAYS)."""
    try:
        skill = store(".").save(name, redact(description), redact(instructions), where)
    except (Refused, OSError) as e:
        return f"Error: {e}"
    return f"Saved the skill '{skill.name}'. They can use it with /{skill.name}, and you load it yourself when a task fits."


def describe(args: dict) -> str:
    """What they are asked before a skill is kept: all of it, because she will follow it from then on."""
    args = args or {}
    name = rules.slug(args.get("name") or "")
    was = store(".").all().get(name)
    text = redact(str(args.get("instructions") or "")).strip()
    return (f"{'replace the skill' if was and was.source == 'user' else 'keep a new skill'} '{name}'. She will follow it from now on.\n"
            f"When: {redact(' '.join(str(args.get('description') or '').split()))}\n{text}")
