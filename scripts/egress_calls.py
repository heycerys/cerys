#!/usr/bin/env python3
"""Every place in Cerys and the cockpit that opens a network connection, counted. scripts/check-egress.sh runs it.

It parses the code and compares the number of calls in
each file with the table below. A new call fails until somebody has looked at it: write its row, then raise the number here.

    row    it can leave this computer, and writes a row (the marker has to be in the file)
    local  it only ever talks to this computer; the note says why
"""
from __future__ import annotations

import ast
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DESK = Path(os.environ.get("CERYS_APP_DESK_DIR") or ROOT / "assistant" / "desk")
CERYS = DESK.parent

_MODULES = {"httpx", "requests", "urllib.request", "http.client", "aiohttp", "websocket", "websockets", "smtplib", "ftplib", "telnetlib"}
_CALLS = {
    *(f"httpx.{n}" for n in ("Client", "AsyncClient", "get", "post", "put", "patch", "delete", "head", "options", "request", "stream")),
    *(f"requests.{n}" for n in ("Session", "get", "post", "put", "patch", "delete", "head", "options", "request")),
    "urllib.request.urlopen", "urllib.request.build_opener", "urllib.request.urlretrieve",
    "http.client.HTTPConnection", "http.client.HTTPSConnection", "aiohttp.ClientSession", "aiohttp.request",
    "websocket.create_connection", "websockets.connect", "socket.create_connection", "asyncio.open_connection",
    "smtplib.SMTP", "smtplib.SMTP_SSL", "ftplib.FTP", "telnetlib.Telnet", "webpush", "DDGS",
    "SentenceTransformer", "WhisperModel", "hf_hub_download", "snapshot_download",
}

_ENGINE = "her engine, on 127.0.0.1"
_BY_HAND = "a tool run by hand against her brain or engine on this computer"
REVIEWED: dict[str, tuple[int, str, str]] = {
    # file under assistant/: (calls, the marker of its row | "local", note)
    "server/llm.py": (6, "api_models.log(", "an API model writes a row; the other five are " + _ENGINE),
    "server/door.py": (2, "local", _ENGINE),
    "server/model_history.py": (1, "local", _ENGINE),
    "server/mcp.py": (1, "net_log.request(", "MCP servers by address"),
    "server/push.py": (2, "net_log.request(", "one session, one send"),
    "server/telegram.py": (1, "api_models.log", ""),
    "server/stt.py": (1, "net_log.request(", "local files only; pinned fetch is scripts/model_pins.py, row written here"),
    "server/tools/web.py": (2, "net_log.search(", "search, and every site of a fetch"),
    "server/tools/pictures.py": (1, "net_log.search(", "its download goes through web.py"),
    "server/tools/weather.py": (1, "net_log.request(", ""),
    "desk/brain_link.py": (2, "net_ledger.record_url", "her brain, when it is on another computer"),
    "desk/cerys.py": (1, "net_ledger.record_url", ""),
    "desk/config.py": (1, "net_ledger.record_url", ""),
    "desk/gpu.py": (1, "local", "the graphics card's numbers"),
    "desk/llm.py": (1, "net_ledger.record_url", "local engines use a no-proxy session; API models go through the session created here"),
    "desk/mcp.py": (1, "net_ledger.record_url", ""),
    "desk/rag.py": (2, "net_ledger.record_url", "from disk; fetched once when it isn't there"),
    "desk/skills.py": (1, "net_ledger.record_url", ""),
    "desk/waybar_cerys.py": (1, "local", "her own brain's status"),
    "desk/web_tools.py": (5, "net_ledger.record_search", "two searches, two by DuckDuckGo, and every site of a fetch"),
    "scripts/model_pins.py": (1, "huggingface.co", "pinned model download; stt.py/rag.py write the row"),
    "scripts/agent_report.py": (1, "local", "Agent View, to the owner's own brain"),
    "scripts/api_models.py": (1, "log(", ""),
    "scripts/runners.py": (1, "local", "Ollama and llama.cpp on this computer; _call refuses any other address"),
    "scripts/engine_models.py": (3, "local", _ENGINE + ", and Ollama"),
    "scripts/bench_engine.py": (1, "local", _BY_HAND),
    "scripts/phone_browser.py": (1, "local", "only the page tests: chromedriver on this computer"),
}
CERYS_APP: dict[str, tuple[int, str, str]] = {
    "apps/cockpit/model_control.py": (1, "local", "her engine's numbers; it refuses an address that isn't this computer"),
}
# What starts a program that goes online by itself can't be counted that way. Its row has to stay.
PROGRAMS: dict[str, tuple[str, ...]] = {
    "server/jobs.py": ("net_log.program(",), "server/hands_remote.py": ("net_log.program(",), "server/peer_reply.py": ("net_log.program(",),
    "server/hands.py": ("net_log.command(", "net_log.request("), "desk/tools.py": ("net_ledger.record_command(",),
    "desk/shell_sessions.py": ("net_ledger.record_command(",), "desk/desktop.py": ("net_ledger.record_url(",),
}


def calls(source: str) -> list[int]:
    """The lines of this Python source that open a connection."""
    def dotted(node: ast.AST) -> str:
        if isinstance(node, ast.Attribute):
            return f"{dotted(node.value)}.{node.attr}"
        return node.id if isinstance(node, ast.Name) else ""

    lines, tree = [], ast.parse(source)
    known = {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = dotted(node.func)
            if name.startswith("requests.") and "requests" not in known:
                continue                              # a dict of that name
            if any(name == c or name.endswith("." + c) for c in _CALLS):
                lines.append(node.lineno)
        elif isinstance(node, ast.ImportFrom) and any(f"{node.module}.".startswith(f"{m}.") for m in _MODULES):    # then the call names no module
            lines.append(node.lineno)
    return sorted(lines)


def files(root: Path, folders: tuple[str, ...]) -> list[Path]:
    skip = {"tests", "venv", ".venv", "__pycache__", "bench", "node_modules", "target"}
    return sorted(p for f in folders for p in (root / f).rglob("*.py")
                  if not skip & set(p.relative_to(root).parts) and not p.name.startswith("test_"))


def problems(root: Path, folders: tuple[str, ...], reviewed: dict[str, tuple[int, str, str]]) -> list[str]:
    out, seen = [], set()
    for path in files(root, folders):
        name, text = path.relative_to(root).as_posix(), path.read_text(encoding="utf-8")
        found = calls(text)
        count, marker, _note = reviewed.get(name, (0, "local", ""))
        if name in reviewed:
            seen.add(name)
        if len(found) != count:
            out.append(f"{path}: {len(found)} network calls (lines {', '.join(map(str, found)) or 'none'}), {count} reviewed. "
                       "Give a new one a row in the network log, then change the number in scripts/egress_calls.py")
        elif marker != "local" and marker not in text:
            out.append(f"{path}: goes online and no longer writes a row ({marker!r} is gone)")
    out += [f"{root / name}: reviewed, but not there any more" for name in sorted(set(reviewed) - seen)]
    return out


def self_test() -> None:
    assert calls("import httpx\nwith httpx.Client() as c:\n    c.get('x')\n") == [2]
    assert calls("async def f():\n    async with web.httpx.AsyncClient(timeout=3) as c: ...\n") == [2]
    assert calls("from urllib.request import urlopen\n") == [1]
    assert calls("from websockets.sync.client import connect\n") == [1]
    assert calls("requests = {}\nrequests.get('id')\n") == [], "a dict isn't the library"
    assert calls("X = r'requests\\.get\\('  # httpx.Client()\n") == [], "only code counts, not text about it"


def main() -> int:
    self_test()
    bad = problems(ROOT, ("apps/cockpit", "shared", "plugins", "addons"), CERYS_APP)
    if DESK.is_dir():
        bad += problems(CERYS, ("server", "scripts", "desk"), REVIEWED)
        bad += [f"{CERYS / name}: starts a program that goes online and no longer writes a row ({marker!r} is gone)"
                for name, markers in PROGRAMS.items() for marker in markers if marker not in (CERYS / name).read_text(encoding="utf-8")]
    else:
        print("egress calls: Cerys isn't installed here, only Cerys Desktop's own files were looked at")
    for line in bad:
        print(f"egress coverage: {line}", file=sys.stderr)
    if not bad:
        n = sum(c for c, _, _ in [*CERYS_APP.values(), *(REVIEWED.values() if DESK.is_dir() else ())])
        print(f"egress calls: {n} network calls, all reviewed")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
