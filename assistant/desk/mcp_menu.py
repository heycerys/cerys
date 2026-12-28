"""/mcp: the MCP servers of all of Cerys (mcp_list.py), for both Repls and the desktop's Settings.

    /mcp                          the list: on or off, what it is, and whether she asks first
    /mcp check [name]             start them, and show the tools they offer
    /mcp add <name> <program ...> or <https://address>
    /mcp on|off|remove <name>
    /mcp ask <name>               a yes before every use · /mcp trust <name>  like her own tools

A server is somebody else's program: it runs as you, outside her sandbox, and the network log doesn't see what it sends. That is said before
one is added. Values of its environment can be keys, so only their names are shown.
"""
from __future__ import annotations

import shlex

import mcp_list

WARN_PROGRAM = "This is somebody else's program. It runs as you, outside her sandbox, and the network log doesn't see what it sends."
WARN_ADDRESS = "What she gives this server leaves this computer. Every use is a row in the network log, and she asks you each time."
BRAIN_LATER = "The Repls have it now. The phone gets it when her brain is restarted: systemctl --user restart cerys"
WORDS = {"trust": "like her own tools", "allow": "never asks", "confirm": "asks each time", "deny": "blocked"}
VERBS = ("check", "add", "on", "off", "remove", "ask", "trust")


def view(cfg) -> dict:
    """What a page may show of one server: no value of its environment, and of an address only the part before its query."""
    return {"name": cfg.name, "kind": "address" if cfg.url else "program", "where": cfg.url.split("?")[0] if cfg.url else shlex.join(cfg.command)[:200],
            "enabled": cfg.enabled and cfg.permission != "deny", "permission": cfg.permission, "permission_text": WORDS[cfg.permission], "env": sorted(cfg.env)}


def servers() -> list[dict]:
    return [view(cfg) for _, cfg in sorted(mcp_list.load().items())]


def check(name: str) -> dict:
    """Start one server and ask for its tools: {"name", "ok", "error", "tools": [{"name", "what", "blocked"}]}."""
    import mcp
    cfg = mcp_list.load().get(name)
    if cfg is None:
        raise ValueError(f"there is no server '{name}'")
    try:
        tools = mcp._client_for(cfg).get_tools()
    except mcp.McpError as err:
        return {"name": name, "ok": False, "error": mcp._redact(str(err)), "tools": []}
    return {"name": name, "ok": True, "error": "", "tools": [
        {"name": mcp._one_line(t.get("name"), 80), "what": mcp._one_line(t.get("description"), 160), "blocked": t.get("name") in cfg.deny_tools} for t in tools[:200]]}


def switch(name: str, on: bool) -> dict:
    out = view(mcp_list.change(name, enabled=on))
    _let_go(name)
    return out


def permission(name: str, word: str) -> dict:
    out = view(mcp_list.change(name, permission=word))
    _let_go(name)
    return out


def add(name: str, what: str) -> dict:
    """`what`: an address, or a program with its arguments as one types them."""
    what = what.strip()
    if what.startswith(("http://", "https://")):
        return view(mcp_list.add(name, url=what))
    try:
        return view(mcp_list.add(name, command=shlex.split(what)))
    except ValueError as err:
        raise ValueError("a quote isn't closed" if "quotation" in str(err) else str(err)) from None


def remove(name: str) -> None:
    mcp_list.remove(name)
    _let_go(name)


def _let_go(name: str) -> None:
    """A changed server isn't used on with what it had before."""
    import mcp
    with mcp._lock:
        client = mcp._clients.pop(name, None)
    if client is not None:
        client.close()


def warning(what: str) -> str:
    return WARN_ADDRESS if what.strip().startswith(("http://", "https://")) else WARN_PROGRAM


def command(arg: str, *, confirm) -> list[tuple[str, str]]:
    """Lines to say, with their style."""
    verb, _, rest = arg.strip().partition(" ")
    verb, rest = verb.lower(), rest.strip()
    try:
        if not verb or verb == "list":
            rows = servers()
            if not rows:
                return [("No MCP server yet. With one she can use another program's tools.", ""), ("/mcp add <name> <program ...> or <https://address>", "dim")]
            out = [("MCP servers, for all of Cerys", "bold")]
            out += [(f"  {'on ' if r['enabled'] else 'off'} {r['name']:<16} {r['permission_text']:<20} {r['where']}" + (f"  (sets {', '.join(r['env'])})" if r["env"] else ""),
                     "" if r["enabled"] else "dim") for r in rows]
            return [*out, ("/mcp check starts them and shows their tools · add · on|off|ask|trust|remove <name>", "dim")]
        if verb == "check":
            names = [rest] if rest else [r["name"] for r in servers() if r["enabled"]]
            out = []
            for name in names:
                got = check(name)
                out.append((f"{name}: " + (f"answers, {len(got['tools'])} tools" if got["ok"] else got["error"]), "bold" if got["ok"] else "yellow"))
                out += [(f"  {t['name']}  {'(blocked) ' if t['blocked'] else ''}{t['what']}", "dim") for t in got["tools"][:40]]
                if len(got["tools"]) > 40:
                    out.append((f"  and {len(got['tools']) - 40} more", "dim"))
            return out or [("No server is on.", "dim")]
        if verb == "add":
            name, _, what = rest.partition(" ")
            if not what.strip():
                return [("Usage: /mcp add <name> <program ...> or <https://address>", "yellow")]
            if not confirm(f"{warning(what)} Add '{name}'?"):
                return [("Nothing was added.", "dim")]
            row = add(name, what)
            return [(f"{name} is added: {row['permission_text']}. /mcp check {name} shows its tools.", "green"), (BRAIN_LATER, "dim")]
        if verb in VERBS and rest:
            if verb in ("on", "off"):
                switch(rest, verb == "on")
                return [(f"{rest} is {verb}.", "green"), (BRAIN_LATER, "dim")]
            if verb == "ask":
                permission(rest, "confirm")
                return [(f"She asks before every use of {rest}.", "green"), (BRAIN_LATER, "dim")]
            if verb == "trust":
                if not confirm(f"She then uses the tools of '{rest}' without asking, like her own. Do that?"):
                    return [("Nothing was changed.", "dim")]
                permission(rest, "trust")
                return [(f"{rest} counts like her own tools now.", "green"), (BRAIN_LATER, "dim")]
            if not confirm(f"Take '{rest}' off the list? The program itself stays."):
                return [("Nothing was removed.", "dim")]
            remove(rest)
            return [(f"{rest} is off the list.", "green"), (BRAIN_LATER, "dim")]
    except (ValueError, OSError) as err:
        return [(f"Can't do that: {err}", "yellow")]
    return [("Usage: /mcp · check [name] · add <name> <program or address> · on|off|ask|trust|remove <name>", "yellow")]


def complete(before: str) -> list[dict]:
    _, _, rest = before.partition(" ")
    verb, space, typed = rest.partition(" ")
    if not space:
        hints = {"check": "start them, show their tools", "add": "a program or an address", "on": "use it", "off": "don't use it", "remove": "take it off the list",
                 "ask": "a yes before every use", "trust": "like her own tools"}
        return [{"insert": v + " ", "back": len(verb), "label": v, "hint": hints[v]} for v in VERBS if v.startswith(verb.lower())]
    if verb in VERBS and verb != "add" and " " not in typed:
        return [{"insert": r["name"], "back": len(typed), "label": r["name"], "hint": f"{'on' if r['enabled'] else 'off'} · {r['where']}"[:90]}
                for r in servers() if r["name"].lower().startswith(typed.lower())]
    return []
