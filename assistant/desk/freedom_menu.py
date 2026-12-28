"""How free she is, and their own list, for both Repls and the desktop's Settings (../scripts/freedom.py has the rules and the words).

    /permissions                              the preset, the list, and the rules from a file if there are any
    /permissions careful|moderate|free
    /permissions allow|ask|block <what>       a command (git push), a folder (~/Taxes), a website (example.com) or something she can do (typing)
    /permissions remove <number>
    /permissions test <tool> [json]           what a call would do now

What takes a limit away is said first and needs a yes.
"""
from __future__ import annotations

import os
import re

import config

VERBS = {"careful": "asks before every command and change", "moderate": "works in the project, asks about the rest", "free": "only what can't be undone waits",
         "allow": "she doesn't ask", "ask": "she always asks", "block": "she doesn't do it", "remove": "take a row off the list", "test": "what a call would do now"}
LOOSER = {"moderate": "In the project folder she then works without asking, and opens programs by herself.",
          "free": "She then does nearly everything without asking you first. Only what can't be undone still waits."}


def rules():
    from safety import Safety
    return Safety.shared_rule("freedom")


def now(cfg: dict) -> str:
    """The preset that counts here: CERYS_TRUST, then what was chosen for all of Cerys, then "trust" in config.json as before."""
    if (given := os.environ.get("CERYS_TRUST", "").strip().lower()):
        return "moderate" if given in ("0", "false", "off", "no") else "free"
    return rules().preset("free" if cfg.get("trust", config.DEFAULTS["trust"]) is not False else "moderate")


def usual() -> str:
    return "free" if config.DEFAULTS["trust"] else "moderate"


# ---------- for the desktop's Settings, too ----------

def view(cfg: dict | None = None) -> dict:
    return rules().view(now(cfg if cfg is not None else config.load()))


def choose(name: str, confirm: bool = False, cfg: dict | None = None) -> None:
    fr = rules()
    if name not in fr.PRESETS:
        raise ValueError("one of: " + ", ".join(fr.PRESETS))
    if fr.freer(now(cfg if cfg is not None else config.load()), name) and confirm is not True:
        raise ValueError(f"{LOOSER[name]} {fr.YOURS} That needs a yes first.")
    fr.choose(name)


def add(do: str, kind: str, value: str, confirm: bool = False):
    if rules().loosens(do, kind, value) and confirm is not True:
        raise ValueError("That takes a limit away, so it needs a yes first.")
    return rules().add(do, kind, value)


def remove(ident: str, confirm: bool = False) -> None:
    row = next((r for r in rules().load().rules if r.id == ident), None)
    if row is not None and row.do != "allow" and confirm is not True:
        raise ValueError("That takes a limit away, so it needs a yes first.")
    rules().remove(ident)


# ---------- the command ----------

def kind_of(text: str) -> str:
    """What they mean by the words after block: a folder has a slash, a website a dot and no space, and some words are things she can do."""
    fr = rules()
    if text.lower() in fr.ABILITIES:
        return "ability"
    if text.startswith(("~", "/")):
        return "folder"
    if re.match(r"https?://", text) or " " not in text and re.fullmatch(r"(?:[\w-]+\.)+[a-z]{2,}", text, re.I) and not re.search(r"\.(?:sh|py|js|pl|rb)$", text):
        return "site"
    return "command"


def listing(cfg: dict) -> list[tuple[str, str]]:
    fr, count = rules(), now(cfg)
    state = fr.load()
    out = [(f"How free she is, in all of Cerys: {fr.WORDS[count][0].lower()}", "bold"), (f"  {fr.WORDS[count][1]}", "")]
    if state.problem:
        out.append((f"  {state.problem}", "yellow"))
    if os.environ.get("CERYS_TRUST"):
        out.append(("  CERYS_TRUST is set, and decides instead until it is gone.", "yellow"))
    if state.rules:
        out.append(("Your own list", "bold"))
        out += [(f"  {i}. {r.words()}", "") for i, r in enumerate(state.rules, 1)]
    out.append(("/permissions careful|moderate|free · allow|ask|block <command, folder, website, or: " + ", ".join(fr.ABILITIES) + "> · remove <number>", "dim"))
    return [*out, (fr.YOURS, "dim")]


def command(arg: str, cfg: dict, *, confirm, apply=lambda: None) -> list[tuple[str, str]] | None:
    """Lines to say, or None when this isn't about the preset or the list."""
    fr = rules()
    verb, _, rest = arg.strip().partition(" ")
    verb, rest = verb.lower(), rest.strip()
    try:
        if verb in fr.PRESETS and not rest:
            if verb == fr.load().preset or not fr.load().preset and verb == now(cfg):
                return [(f"She is {verb} already.", "dim")]
            if fr.freer(now(cfg), verb) and not confirm(f"{LOOSER[verb]} {fr.YOURS} Do that?"):
                return [("Nothing was changed.", "dim")]
            choose(verb, True, cfg)
            apply()
            return [(f"{fr.WORDS[verb][0]}, in all of Cerys: here, in the app and on the phone.", "green"), (fr.WORDS[verb][1], "dim")]
        if verb in fr.DOES:
            if not rest:
                return [(f"Usage: /permissions {verb} <command, folder, website, or: {', '.join(fr.ABILITIES)}>", "yellow")]
            kind = kind_of(rest)
            rest = rest.lower() if kind == "ability" else rest
            if fr.loosens(verb, kind, rest):
                said = {"command": "She then runs commands that begin so without asking.", "folder": "She may then change what is in there, as in the project.",
                        "site": "She then opens it without asking.", "ability": "She then does this without asking."}[kind]
                if not confirm(f"{said if verb == 'allow' else 'It is blocked now; she could then do it after a yes.'} {fr.Rule('', verb, kind, fr.tidy(kind, rest, verb)).words()}. Do that?"):
                    return [("Nothing was changed.", "dim")]
            row = fr.add(verb, kind, rest)
            apply()
            return [(f"On your list: {row.words()}.", "green")]
        if verb == "remove":
            state = fr.load().rules
            row = state[int(rest) - 1] if rest.isdigit() and 0 < int(rest) <= len(state) else None
            if row is None:
                return [("Which one? /permissions shows their numbers.", "yellow")]
            if row.do != "allow" and not confirm(f"That takes a limit away: {row.words()}. Take it off?"):
                return [("Nothing was changed.", "dim")]
            fr.remove(row.id)
            apply()
            return [(f"Off your list: {row.words()}.", "green")]
    except (ValueError, OSError) as err:
        return [(f"Can't do that: {err}", "yellow")]
    return None


def complete(before: str) -> list[dict]:
    fr = rules()
    _, _, rest = before.partition(" ")
    verb, space, typed = rest.partition(" ")
    if not space:
        return [{"insert": v + ("" if v in fr.PRESETS else " "), "back": len(verb), "label": v, "hint": h} for v, h in VERBS.items() if v.startswith(verb.lower())]
    if verb in fr.DOES and " " not in typed:
        return [{"insert": k, "back": len(typed), "label": k, "hint": v[0]} for k, v in fr.ABILITIES.items() if k.startswith(typed.lower())]
    if verb == "remove" and " " not in typed:
        return [{"insert": str(i), "back": len(typed), "label": str(i), "hint": r.words()[:90]} for i, r in enumerate(fr.load().rules, 1) if str(i).startswith(typed)]
    return []
