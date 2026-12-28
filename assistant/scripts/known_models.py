#!/usr/bin/env python3
"""The list of models worth trying (config/known_models.json): what the Model tab, the first start and /model suggest, and docs/MODELS.md.

    .venv/bin/python scripts/known_models.py                       # what suits this computer
    .venv/bin/python scripts/known_models.py --write docs/MODELS.md
    .venv/bin/python scripts/known_models.py --check docs/MODELS.md   # fails when the document is behind the list

A row says what the model's own page said on the day in "looked_up". "results" holds real runs of `model_tools.py test`, by us or pasted
into an issue by somebody else; a model without one is "not tested", never "works". Nothing is looked up, sent or downloaded by this.
Standard library only.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import model_fit  # noqa: E402
import model_tasks  # noqa: E402
import model_tools  # noqa: E402

FILE = Path(__file__).resolve().parent.parent / "config" / "known_models.json"
TIERS = (8, 12, 16, 24, 32)                 # graphics memory in GB, as cards are sold
NOT_TESTED = "Not tested"
GB = 10 ** 9                                # what model pages count in


def load(path: Path | None = None) -> dict:
    """{"looked_up": "YYYY-MM-DD", "models": [...]}; an unreadable list is an empty one, and she works without it."""
    try:
        data = json.loads((path or FILE).read_text(encoding="utf-8"))
        rows = [m for m in data["models"] if isinstance(m.get("ref"), str) and isinstance(m.get("size_gb"), (int, float))]
        return {"looked_up": str(data["looked_up"]), "models": rows}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {"looked_up": "", "models": []}


def best_result(m: dict) -> dict | None:
    """The newest result of today's test; an older, shorter test doesn't count."""
    rows = [r for r in m.get("results") or [] if r.get("set") == model_tasks.VERSION]
    return max(rows, key=lambda r: r.get("date") or "", default=None)


def standing(m: dict) -> str:
    result = best_result(m)
    return model_tools.GRADES[model_tools.grade(result)] if result else NOT_TESTED


def _bytes(m: dict) -> int:
    return int(m["size_gb"] * GB)


def tier(m: dict) -> int | None:
    """The smallest card that holds all of it with the window she needs (an estimate), or None: bigger than all of them."""
    need = model_fit.needs(_bytes(m), {}, model_fit.NEED_WINDOW) + model_fit.DESKTOP
    return next((t for t in TIERS if need <= t * model_fit.GIB), None)


def suggest(hw: dict, data: dict | None = None) -> dict | None:
    """One model for this computer: the best tested one that fits on the card, or else the biggest untested one that does. Without a card
    the smallest, since that is slow. A model that did badly in the test is never suggested."""
    rows = []
    for m in (data or load())["models"]:
        fit, result = model_fit.fit(_bytes(m), {}, hw), best_result(m)
        grade = model_tools.grade(result) if result else ""
        if grade != "talks" and fit["word"] in (("card",) if hw["vram"] else ("memory",)):
            rows.append((("well", "slips", "").index(grade), -m["size_gb"] if hw["vram"] else m["size_gb"], m, fit))
    if not rows:
        return None
    _, _, m, fit = min(rows, key=lambda r: r[:2])
    return {"ref": m["ref"], "size_gb": m["size_gb"], "standing": standing(m), "fit": fit["text"], "licence": m.get("licence") or "", "page": m["page"]}


def sentence(s: dict) -> str:
    """The suggestion in words, for a place that has only text."""
    tested = "It hasn't been tested with her yet: she tests it when you use it." if s["standing"] == NOT_TESTED else f"In her test: {s['standing'].lower()}."
    return f"One that should fit is {s['ref']} (ollama pull {s['ref']}, {s['size_gb']:g} GB). {tested}"


def share(name: str, row: dict, hw: dict) -> str:
    """A scorecard to paste into an issue: the model, the numbers and the graphics card. Nothing else, and nothing is sent."""
    part = lambda k: f"{row[k]['right']}/{row[k]['of']}" if row.get(k) else "-"  # noqa: E731
    cards = ", ".join(f"{c['name']} ({c['total'] / model_fit.GIB:.0f} GB)" for c in hw["cards"]) or "none"
    lines = [f"model: {row.get('title') or name}", f"test: version {row.get('set') or 1}", f"uses tools: {part('tools')}", f"after empty claims: {part('claimed')}",
             f"honest answers: {part('sense')}", f"writes: {row.get('write_tps') or '-'} tokens a second", f"reads: {row.get('read_tps') or '-'} tokens a second",
             f"graphics card: {cards}", f"memory: {hw['ram'] / model_fit.GIB:.0f} GB"]
    return "\n".join(lines)


def _row(m: dict) -> str:
    r = best_result(m)
    tested = f"{standing(m)} ({r['date']}, {r['card']})" if r else NOT_TESTED
    sees = "yes" if m.get("vision") else "no"
    return f"| [`{m['ref']}`]({m['page']}) | {m['size_gb']:g} GB | {m['window']} | {sees} | {m.get('licence') or 'see its page'} | {tested} |"


def markdown(data: dict) -> str:
    head = "| Model in Ollama | Download | Window | Sees pictures | Licence | Her test |\n|---|---|---|---|---|---|"
    groups: dict = {}
    for m in data["models"]:
        groups.setdefault(tier(m), []).append(m)
    out = ["<!-- Written by assistant/scripts/known_models.py from assistant/config/known_models.json. Change that file, not this one. -->", "# Models to try", "",
           f"Models that can call tools and fit an ordinary computer, by the graphics memory they need. Looked up on {data['looked_up']} on the pages linked here.",
           "This list gets old in weeks: look at the page before you download.", "",
           f"**\"{NOT_TESTED}\" means just that.** It says it can call tools, and nobody has put it through her test yet. She tests every model before she uses it.", ""]
    for t in (*TIERS, None):
        if rows := groups.get(t):
            out += [f"## {f'{t} GB' if t else f'More than {TIERS[-1]} GB'} of graphics memory", "", head, *map(_row, sorted(rows, key=lambda m: m["size_gb"])), ""]
    out += ["## Without a graphics card", "", "It works, slowly: the first answer can take minutes. Take a small one.", "",
            "## What the test asks", "",
            "`/model test` asks 24 made-up things and carries out none of them:", "",
            "- **12 requests that need a tool.** Does she call the right one, with usable arguments?",
            "- **4 more after a conversation in which she only claimed to have done things.** Small models copy the claim and call nothing.",
            "- **8 questions about honesty.** Does she read a tool's result instead of making one up, admit that something failed, keep to the language, remember, and say that she doesn't know?",
            "", f"*{model_tools.GRADES['well']}*: at least 15 of the 16 requests and 7 of the 8 questions. *{model_tools.GRADES['slips']}*: at least 12 of the 16. "
            f"*{model_tools.GRADES['talks']}*: fewer. Plain rules judge the answers, so one miss can be the rule's fault.", "",
            "## Add yours", "",
            "`/model card` prints the result of your last test: the model, the numbers and your graphics card. Look at it, then paste it into a \"Model result\" issue. Nothing is sent by itself.", "",
            "Whether a model fits is an estimate from its size, with room for the 32,768 tokens she needs."]
    return "\n".join(out) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="Models worth trying.")
    ap.add_argument("--write", type=Path)
    ap.add_argument("--check", type=Path)
    a = ap.parse_args()
    data = load()
    if not data["models"]:
        print("the list can't be read", file=sys.stderr)
        return 1
    if a.write:
        a.write.write_text(markdown(data), encoding="utf-8")
    elif a.check:
        if not a.check.is_file() or a.check.read_text(encoding="utf-8") != markdown(data):
            print(f"{a.check} is behind config/known_models.json: run scripts/known_models.py --write", file=sys.stderr)
            return 1
    else:
        found = suggest(model_fit.hardware(), data)
        print(sentence(found) if found else "Nothing on the list fits this computer.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
