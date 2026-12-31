"""/settings: every setting of the Repls from one table, with what it does, its value and its default.

    /settings                       all of them, by section
    /settings safety                one section, with what each does
    /settings sandbox               one setting
    /settings sandbox off           change it; "default" puts it back

The names and values are in the menu while they type (mentions.complete), so the arrow keys choose, in the line REPL and in the Repl tab alike.
A new setting needs a row here or a line in ELSEWHERE: tests/test_settings_menu.py compares both with config.DEFAULTS. What a change takes away
from their safety or privacy is said first and needs a yes. Changes are kept in config.json (0600), one key at a time.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

import config
import freedom_menu

SECTIONS = {"general": "General", "safety": "Safety", "privacy": "Privacy", "look": "Look", "advanced": "Advanced"}


@dataclass(frozen=True)
class Row:
    key: str                        # in config.json; "web_search.provider" is a key in a group
    section: str
    what: str
    kind: str = "switch"            # switch | choice | number | share
    choices: tuple = ()             # choice: the values; number and share: lowest, highest
    env: str = ""                   # decides instead, while it is set
    ask: tuple = ()                 # (value, what to say first): that value needs a yes


ROWS = (
    Row("think", "general", "How long she thinks before she answers", "choice", ("off", "low", "medium", "high"), "CERYS_THINK"),
    Row("auto_compact", "general", "Shorten a long conversation by itself, before it stops fitting", env="CERYS_AUTO_COMPACT"),
    Row("compact_at", "general", "How full the window gets before that happens", "share", (0.2, 0.9), "CERYS_COMPACT_AT"),
    Row("max_tool_rounds", "general", "How many steps she takes for one message at most", "number", (4, 500), "CERYS_MAX_TOOL_ROUNDS"),
    Row("freedom", "safety", "How free she is, in all of Cerys; /permissions says more, and has your own list", "choice", ("careful", "moderate", "free"), "CERYS_TRUST"),
    Row("sandbox", "safety", "Her commands can only write in the project and see no secrets", env="CERYS_SANDBOX",
        ask=("off", "Without the sandbox her commands can write everywhere you can, and read your keys.")),
    Row("read_before_write", "safety", "She has to read a file before she changes it", env="CERYS_READ_BEFORE_WRITE"),
    Row("checkpoints", "safety", "Keep what a file was before, for /undo and /rewind", env="CERYS_CHECKPOINTS",
        ask=("off", "Without this, /undo and /rewind can't bring back what she changed.")),
    Row("keep_sessions", "privacy", "Keep conversations, to go on with them later (/sessions)",
        ask=("on", "Your conversations are then kept on this computer, readable only by you, until you delete them.")),
    Row("web_search.privacy_filter", "privacy", "Refuse a web search that holds a key, a path or your code",
        ask=("off", "Then a search can carry keys, file paths or code of yours to a search engine.")),
    Row("web_search.provider", "privacy", "Who searches: searxng is your own, ddg is DuckDuckGo", "choice", ("auto", "searxng", "ddg")),
    Row("web_search.fallback", "privacy", "Who searches when your own search doesn't answer", "choice", ("ddg", "none")),
    Row("theme", "look", "Colours; auto follows the desktop", "choice", ("auto", "stardrift", "widow", "fernlight"), "CERYS_THEME"),
    Row("pictures", "look", "Draw pictures in the terminal, where it can"),
    Row("look", "look", "She looks at a page she changed before she says it is done"),
    Row("post_edit.format", "advanced", "Format a file after she changed it", env="CERYS_POST_EDIT_FORMAT"),
    Row("post_edit.lint", "advanced", "Check a file with its linter after she changed it", env="CERYS_POST_EDIT_LINT"),
    Row("lsp_auto_diagnostics", "advanced", "Show her what the language server says after a change"),
    Row("lsp_idle_s", "advanced", "Stop an unused language server after this many seconds", "number", (0, 86400)),
    Row("web_search.max_results", "advanced", "Results for each search", "number", (1, 20)),
    Row("web_search.max_per_turn", "advanced", "Searches for one message at most; 0 is no limit", "number", (0, 100)),
    Row("web_fetch.max_per_turn", "advanced", "Pages she reads for one message at most; 0 is no limit", "number", (0, 100)),
    Row("tool_parallel_max", "advanced", "How many harmless tools run at once", "number", (1, 8), "CERYS_TOOL_PARALLEL_MAX"),
    Row("subagent_concurrency", "advanced", "How many subagents work at once; they share one model", "number", (1, 8), "CERYS_SUBAGENT_CONCURRENCY"),
    Row("subagent_max", "advanced", "How many subagents are remembered", "number", (1, 200)),
    Row("subagent_write_roles", "advanced", "Subagents may change files too", env="CERYS_SUBAGENT_WRITE_ROLES",
        ask=("on", "Subagents can then change files. The same rules hold for them as for her.")),
    Row("research_parallel", "advanced", "Questions a deep research works on at once", "number", (1, 6), "CERYS_RESEARCH_PARALLEL"),
    Row("code_mode", "advanced", "A tool with which she runs small Python programs", env="CERYS_CODE_MODE",
        ask=("on", "She can then run Python of her own in one step.")),
    Row("desktop_tools", "advanced", "She may see and use your screen, mouse and keyboard from the Repl", env="CERYS_DESKTOP_TOOLS",
        ask=("on", "She can then take pictures of your screen, click and type.")),
)
BY_KEY = {row.key: row for row in ROWS}

# Settings that aren't changed here, and where they are.
ELSEWHERE = {
    "model": "/model, for all of Cerys", "cerys_url": "her brain's settings.toml", "cerys_key_file": "her brain's settings.toml",
    "ollama_url": "only for the Oracle, which has a model of its own", "num_ctx": "only for the Oracle, which has a model of its own; /model context for hers", "keep_alive": "only for the Oracle, which has a model of its own",
    "trust": "/settings freedom, which holds for all of Cerys", "permissions": "/permissions shows them; config.json", "lsp": "config.json", "desktop": "config.json",
    "rag_allow_download": "config.json, off by default (semantic search downloads its pinned model only when explicitly allowed)",
    "web_search.searxng_url": "config.json", "web_search.timeout_s": "config.json", "web_search.cache_ttl_s": "config.json",
    "web_search.fresh_ttl_s": "config.json", "web_search.max_cache_entries": "config.json",
    "web_fetch.timeout_s": "config.json", "web_fetch.max_bytes": "config.json", "web_fetch.max_chars": "config.json", "web_fetch.max_redirects": "config.json",
    "web_fetch.cache_ttl_s": "config.json", "web_fetch.max_cache_entries": "config.json", "web_fetch.max_spill_files": "config.json",
    "post_edit.formatters": "config.json", "post_edit.linters": "config.json", "post_edit.timeout_s": "config.json", "post_edit.max_output_chars": "config.json",
}
ALSO = "Also: /model her model · /voice and /listen her voice · /permissions what she may do · /mcp other programs' tools · /telegram · /tasks"


# ---------- values ----------

def default(key: str):
    if key == "freedom":                # not in config.json: one choice for all of Cerys (freedom_menu.py)
        return freedom_menu.usual()
    top, _, sub = key.partition(".")
    return config.DEFAULTS[top][sub] if sub else config.DEFAULTS[top]


def value(cfg: dict, key: str):
    if key == "freedom":
        return freedom_menu.now(cfg)
    top, _, sub = key.partition(".")
    if not sub:
        return cfg.get(top, default(key))
    group = cfg.get(top)
    return group.get(sub, default(key)) if isinstance(group, dict) else default(key)


def shown(row: Row, val) -> str:
    if row.kind == "switch":
        return "on" if val is not False and str(val).lower() not in ("0", "false", "off", "no", "none", "") else "off"
    if row.kind == "share":
        return f"{float(val):.0%}"
    if row.key == "web_search.fallback":
        return "none" if not val or str(val).lower() in ("none", "false", "0", "off") else "ddg"
    return str(val)


def options(row: Row) -> list[str]:
    if row.kind == "switch":
        return ["on", "off"]
    if row.kind == "choice":
        return list(row.choices)
    low, high = row.choices
    return [f"{x:.0%}" for x in (0.4, 0.55, 0.7, 0.85)] if row.kind == "share" else sorted({str(low), str(default(row.key)), str(high)}, key=int)


def read(row: Row, text: str):
    """What they typed, as the value to keep; ValueError says what fits."""
    word = text.strip().lower()
    if word == "default":
        return default(row.key)
    if row.kind == "switch":
        if word in ("on", "yes", "true", "1"):
            return True
        if word in ("off", "no", "false", "0"):
            return False
        raise ValueError("on or off")
    if row.kind == "choice":
        if word in row.choices:
            return word
        raise ValueError("one of: " + ", ".join(row.choices))
    low, high = row.choices
    try:
        if row.kind == "share":
            number = float(word.rstrip("% ")) / (100 if word.endswith("%") or float(word.rstrip("% ")) > 1 else 1)
            if low <= number <= high:
                return round(number, 3)
            raise ValueError
        number = int(word.replace(",", ""))
        if low <= number <= high:
            return number
        raise ValueError
    except ValueError:
        raise ValueError(f"{low:.0%} to {high:.0%}" if row.kind == "share" else f"a number from {low:,} to {high:,}") from None


def find(name: str) -> Row | None:
    """By its name, or by a part that only one of them has."""
    want = name.strip().lower().replace("-", "_").replace(" ", "_")
    if want in BY_KEY:
        return BY_KEY[want]
    ends = [r for r in ROWS if r.key.rpartition(".")[2] == want]
    hits = ends or [r for r in ROWS if want and want in r.key]
    return hits[0] if len(hits) == 1 else None


# ---------- the command ----------

def _line(row: Row, cfg: dict) -> str:
    now, was = shown(row, value(cfg, row.key)), shown(row, default(row.key))
    return f"  {row.key:<27} {now:<10} {row.what}" + (f"  (default: {was})" if now != was else "")


def _forced(row: Row) -> str:
    return f"{row.env} is set, and decides instead until it is gone." if row.env and row.env in os.environ else ""


def _about(row: Row, cfg: dict) -> list[tuple[str, str]]:
    rule = " | ".join(options(row)) if row.kind in ("switch", "choice") else f"{row.choices[0]:.0%} to {row.choices[1]:.0%}" if row.kind == "share" else \
        f"{row.choices[0]:,} to {row.choices[1]:,}"
    out = [(f"{row.key}: {shown(row, value(cfg, row.key))}", "bold"), (f"  {row.what}. Default: {shown(row, default(row.key))}.", ""),
           (f"  /settings {row.key} {rule if row.kind in ('switch', 'choice') else '<' + rule + '>'} | default", "dim")]
    if row.ask:
        out.append((f"  {row.ask[0]}: {row.ask[1]}", "dim"))
    return out + ([(f"  {_forced(row)}", "yellow")] if _forced(row) else [])


def command(arg: str, cfg: dict, *, confirm, apply=lambda key, val: None) -> list[tuple[str, str]]:
    """Lines to say, with their style. `confirm(text)` asks them; `apply(key, value)` makes a change count at once in this session."""
    name, _, new = arg.strip().partition(" ")
    if not name:
        out = []
        for ident, title in SECTIONS.items():
            out += [(title, "bold"), *((_line(r, cfg), "") for r in ROWS if r.section == ident)]
        return [*out, ("These are for the Repls on this computer. /settings <name> <value> changes one; the menu shows them while you type.", "dim"), (ALSO, "dim")]
    if name.lower() in SECTIONS and not new.strip():
        rows = [r for r in ROWS if r.section == name.lower()]
        return [(SECTIONS[name.lower()], "bold"), *((_line(r, cfg), "") for r in rows), (f"/settings {rows[0].key} says more about one.", "dim")]
    row = find(name)
    if row is None:
        if (where := ELSEWHERE.get(name.lower())):
            return [(f"{name} isn't changed here: {where}.", "yellow")]
        close = [r.key for r in ROWS if name.lower() in r.key]
        return [(f"No setting '{name}'." + (f" Did you mean: {', '.join(close[:6])}?" if close else " /settings lists them."), "yellow")]
    if not new.strip():
        return _about(row, cfg)
    try:
        val = read(row, new)
    except ValueError as err:
        return [(f"{row.key} takes {err}.", "yellow")]
    if shown(row, val) == shown(row, value(cfg, row.key)):
        return [(f"{row.key} is {shown(row, val)} already.", "dim")]
    if row.key == "freedom":
        return freedom_menu.command(val, cfg, confirm=confirm, apply=lambda: apply("freedom", val)) or []
    if row.ask and shown(row, val) == row.ask[0] and not confirm(f"{row.ask[1]} Set {row.key} to {row.ask[0]}?"):
        return [("Nothing was changed.", "dim")]
    config.change(row.key, val)
    if _forced(row):                    # kept for later; now the variable has the say
        return [(f"{row.key}: {shown(row, val)}. Saved.", "green"), (_forced(row), "yellow")]
    top, _, sub = row.key.partition(".")
    cfg[top] = {**config.DEFAULTS[top], **(cfg.get(top) or {}), sub: val} if sub else val
    apply(row.key, val)
    return [(f"{row.key}: {shown(row, val)}. Saved.", "green")]


# ---------- the menu while they type ----------

def complete(before: str, cfg: dict) -> list[dict]:
    """For "/settings ..." up to the cursor: names (and sections), and after a name its values."""
    _, _, rest = before.partition(" ")
    name, space, typed = rest.partition(" ")
    if not space:
        rows = [r for r in ROWS if name.lower() in r.key]
        rows.sort(key=lambda r: not r.key.startswith(name.lower()))
        return [{"insert": r.key + " ", "back": len(name), "label": r.key, "hint": f"{shown(r, value(cfg, r.key))} · {r.what}"[:90]} for r in rows]
    row = find(name)
    if row is None or " " in typed:
        return []
    now, was = shown(row, value(cfg, row.key)), shown(row, default(row.key))
    hint = lambda o: " · ".join(w for w, yes in (("now", o == now), ("default", o == was)) if yes)  # noqa: E731
    return [{"insert": o, "back": len(typed), "label": o, "hint": hint(o)} for o in options(row) if o.startswith(typed.lower())]
