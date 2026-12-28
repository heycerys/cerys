"""MCP client tests: a fake stdio server in a throwaway folder; no network or real apps touched.
    .venv/bin/python scripts/test_mcp.py
"""
import asyncio
import os
import shutil
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="cerys-mcp-"))
os.environ["ASSISTANT_DATA_DIR"] = str(TMP / "data")
os.environ["ASSISTANT_WORKSPACE"] = str(TMP / "workspace")
os.environ["XDG_STATE_HOME"] = str(TMP / "state")          # never Cerys Desktop's real state: its key, Planner or mailbox
os.environ["CERYS_CONFIG_DIR"] = str(TMP / "cerys")  # never the owner's slots, API models or their keys
os.environ["CERYS_APP_PEER_DIR"] = str(TMP / "peers")
os.environ["CERYS_MCP_CONFIG"] = str(TMP / "mcp.toml")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

FAKE = r'''
import json, sys
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": "2025-03-26", "capabilities": {"tools": {}},
            "serverInfo": {"name": "fake", "version": "1"}}}), flush=True)
    elif method == "notifications/initialized":
        pass
    elif method == "tools/list":
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "method": "ping"}), flush=True)      # a question of its own first, with a number we use too
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": {"tools": [
            {"name": "echo", "description": "Echo text back",
             "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}},
                             "required": ["text"]}},
            {"name": "guarded", "description": "Always asks", "inputSchema": {"type": "object", "properties": {}}},
            {"name": "hidden", "description": "Denied", "inputSchema": {"type": "object", "properties": {}}},
            {"name": "boom", "description": "Fails", "inputSchema": {"type": "object", "properties": {}}},
        ]}}), flush=True)
    elif method == "tools/call":
        p = msg.get("params") or {}
        name = p.get("name")
        args = p.get("arguments") or {}
        if name == "echo":
            out = {"content": [{"type": "text", "text": "echo: " + str(args.get("text", ""))}]}
        elif name == "boom":
            out = {"content": [{"type": "text", "text": "boom"}], "isError": True}
        else:
            out = {"content": [{"type": "text", "text": "did " + str(name)}]}
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "result": out}), flush=True)
    elif mid is not None and method:
        print(json.dumps({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "no such method"}}),
              flush=True)
'''

fails = passes = 0


def check(desc, cond, detail=""):
    global fails, passes
    if cond:
        passes += 1
        print("PASS", desc)
    else:
        fails += 1
        print("FAIL", desc, detail)


fake_py = TMP / "fake_mcp.py"
fake_py.write_text(FAKE)
(TMP / "mcp.toml").write_text(f'''
[servers.fake]
command = ["{sys.executable}", "{fake_py}"]
permission = "trust"
deny_tools = ["hidden"]
confirm_tools = ["guarded"]

[servers.broken]
command = ["/nonexistent/mcp-server"]
enabled = true
''')

try:
    from server import config, db, mcp, permissions, tools  # noqa: E402
    import tomllib
    # a leading ~ expands in the command and in each part of an env list; other text is left alone
    home = os.path.expanduser("~")
    tilde = TMP / "tilde.toml"
    tilde.write_text('''
[servers.t]
command = ["~/bin/x", "--out=~/y", "a~b", "~"]
[servers.t.env]
ONE = "~/state"
LIST = "~/Videos:/srv/m:~"
PLAIN = "https://example.com/~me"
''')
    t = mcp.load_config(tilde)["t"]
    check("~ expands in the command", t.command == [home + "/bin/x", "--out=~/y", "a~b", home], t.command)
    check("~ expands in env values and lists", t.env == {
        "ONE": home + "/state", "LIST": f"{home}/Videos:/srv/m:{home}", "PLAIN": "https://example.com/~me"}, t.env)
    typo = Path(tilde).with_name("typo.toml")
    typo.write_text('[servers.t]\ncommand = ["x"]\npermission = "confrim"\n')
    check("a permission with a typo asks every time, it doesn't become trust", mcp.load_config(typo)["t"].permission == "confirm")

    # permissions default is trust
    permissions.settings.setdefault("permissions", {})["mode"] = "trust"
    os.environ.pop("CERYS_PERMISSION_MODE", None)

    reg = tools.REGISTRY
    check("MCP echo tool registered", "mcp__fake__echo" in reg)
    check("MCP guarded tool registered", "mcp__fake__guarded" in reg)
    check("denied MCP tool hidden", "mcp__fake__hidden" not in reg)
    check("broken server skipped without stopping the brain", "mcp__broken__x" not in reg)
    echo = reg.get("mcp__fake__echo")
    check("MCP description has server prefix", echo and echo.description.startswith("[MCP:fake]"),
          echo and echo.description)
    check("MCP schema kept", echo and echo.parameters.get("required") == ["text"], echo and echo.parameters)
    check("configured clients tracked", set(mcp.clients()) == {"fake"}, str(set(mcp.clients())))

    cid = db.new_conversation("mcp test")

    async def run(name, args):
        return await tools.run(name, args, cid, {"private_read": False})

    ok, result, summary, pid = asyncio.run(run("mcp__fake__echo", {"text": "hi"}))
    check("trust mode: MCP call runs at once", ok and pid == 0 and result == "echo: hi", (ok, result, pid))
    ok, result, summary, pid = asyncio.run(run("mcp__fake__echo", {}))
    check("missing required arg rejected from schema", not ok and "required" in result and pid == 0, result)
    ok, result, summary, pid = asyncio.run(run("mcp__fake__boom", {}))
    check("MCP isError surfaces as tool error text", "MCP tool error: boom" in result, result)

    ok, result, summary, pid = asyncio.run(run("mcp__fake__guarded", {}))
    check("confirm_tools still asks in trust mode", not ok and pid > 0, (ok, result, pid))
    if pid:
        db.resolve_pending(pid, "cancelled")

    permissions.settings["permissions"]["mode"] = "ask"
    ok, result, summary, pid = asyncio.run(run("mcp__fake__echo", {"text": "ask"}))
    check("ask mode: trust-permission MCP tool waits for a tap", not ok and pid > 0, (ok, result, pid))
    if pid:
        db.resolve_pending(pid, "cancelled")
    ok, result, summary = asyncio.run(tools.run_confirmed("mcp__fake__echo", {"text": "confirmed"}, cid))
    check("confirmed MCP tool runs after the tap", ok and result == "echo: confirmed", result)
    permissions.settings["permissions"]["mode"] = "trust"

    info = mcp.clients()["fake"].server_info
    check("serverInfo captured", info.get("name") == "fake", info)
finally:
    try:
        mcp.shutdown()
    except Exception:
        pass
    shutil.rmtree(TMP, ignore_errors=True)

print(f"{passes}/{passes + fails} passed")
print("FAILURES:", fails)
sys.exit(1 if fails else 0)
