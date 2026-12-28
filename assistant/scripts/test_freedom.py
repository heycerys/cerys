"""How free she is, on the brain's side: the three presets, the owner's own list, and the phone's page for both (scripts/freedom.py, server/permissions.py)."""
import asyncio
import json
import os
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

TMP = Path(tempfile.mkdtemp(prefix="cerys-freedom-"))
os.environ.update(ASSISTANT_DATA_DIR=str(TMP / "data"), ASSISTANT_WORKSPACE=str(TMP / "ws"), CERYS_CONFIG_DIR=str(TMP / "conf"), XDG_STATE_HOME=str(TMP / "state"),
                  CERYS_FREEDOM_FILE=str(TMP / "conf" / "freedom.json"))
os.environ.pop("CERYS_PERMISSION_MODE", None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import config, db, hands, hands_remote, permissions, tools  # noqa: E402
from server.tools import web  # noqa: E402

fr = permissions.freedom
done = failed = 0


def check(name, ok, extra=""):
    global done, failed
    done += 1
    if not ok:
        failed += 1
        print("FAIL", name, extra)


def reset(preset=""):
    fr.path().unlink(missing_ok=True)
    if preset:
        fr.choose(preset)


def go(tool, args, turn=None):
    """"runs", "waits" or "refused", and what she is told."""
    ok, said, _, pid = asyncio.run(tools.run(tool, args, None, turn))
    return ("waits" if pid else "runs" if ok else "refused"), said


W = Path(tempfile.mkdtemp(prefix="cerys-freedom-", dir=TMP))
(W / "a.txt").write_text("hello")
settings = config.settings.setdefault("permissions", {})
db.init() if hasattr(db, "init") else None

# -- which preset counts
for older, want in (("trust", "free"), ("ask", "careful"), ("moderate", "moderate"), ("nonsense", "careful")):
    reset()
    settings["mode"] = older
    check(f"without a choice the older setting counts: {older}", permissions.preset() == want, permissions.preset())
settings["mode"] = "trust"
reset("moderate")
check("what was chosen counts before settings.toml", permissions.preset() == "moderate" and not permissions.is_trust())
os.environ["CERYS_PERMISSION_MODE"] = "ask"
check("the variable counts before both", permissions.preset() == "careful")
del os.environ["CERYS_PERMISSION_MODE"]
token = permissions.ask_here.set(True)
reset("free")
check("from Telegram it is careful, whatever was chosen", permissions.preset() == "careful")
fr.add("allow", "ability", "commands")
check("and an allow doesn't count there", permissions.listed("run_command", {"command": "ls"}) == "")
fr.add("block", "ability", "web")
check("but a block does", permissions.listed("web_search", {}) == "block")
permissions.ask_here.reset(token)

# -- what each preset does
opened = []
app = {"id": "org.demo.Paint", "name": "Demo Paint", "exec": ["/usr/bin/demo-paint"], "terminal": False, "nodisplay": False}
with patch.object(hands, "_desktop_entries", lambda: [app]), patch.object(hands, "_hyprland_ok", lambda: False), patch.object(hands, "_spawn_detached", opened.append), \
        patch.object(hands, "_resolve_app", lambda t: ([t], t, set())), patch.object(hands, "type_text", lambda *a: "typed"), patch.object(hands, "list_windows", lambda: "none"), \
        patch.object(hands, "close_window", lambda *a: "closed"):
    rows = (("run_command", {"command": "ls", "cwd": str(W)}, "runs", "runs", "runs"),
            ("run_command", {"command": f"touch {W}/made"}, "waits", "waits", "runs"),
            ("open_app", {"app": "demo-paint"}, "waits", "runs", "runs"),
            ("open_app", {"app": "demo-paint --run x"}, "waits", "waits", "runs"),
            ("open_app", {"app": "reboot"}, "waits", "waits", "waits"),
            ("open_app", {"app": "bash -c 'mkfs.ext4 /dev/sdz'"}, "waits", "waits", "waits"),
            ("list_windows", {}, "waits", "runs", "runs"),
            ("type_text", {"text": "x"}, "waits", "waits", "runs"),
            ("close_window", {"window": "x"}, "waits", "waits", "runs"),
            ("run_command", {"command": "mkfs.ext4 /dev/sdz"}, "waits", "waits", "waits"),
            ("run_command", {"command": "sudo ls"}, "refused", "refused", "refused"))
    for preset, column in (("careful", 2), ("moderate", 3), ("free", 4)):
        reset(preset)
        for row in rows:
            got = go(row[0], row[1])[0]
            check(f"{preset}: {row[0]} {row[1]} {row[column]}", got == row[column], got)
    reset("free")
    before = len(opened)
    check("free: sudo isn't opened either", go("open_app", {"app": "sudo id"})[0] in ("waits", "refused") and len(opened) == before)
for name in ("start_job", "start_new_project"):
    if name in tools.REGISTRY:
        for preset, want in (("careful", True), ("moderate", True), ("free", False)):
            reset(preset)
            check(f"{preset}: {name} waits: {want}", permissions.wants_tap(name, {}, everyday=False) == want)

# -- their own list
reset("free")
fr.add("block", "folder", str(W))
for tool, args in (("list_dir", {"path": str(W)}), ("read_host_file", {"path": str(W / "a.txt")}), ("search_files", {"path": str(W), "pattern": "h"}), ("run_command", {"command": f"cat {W}/a.txt"}),
                   ("run_command", {"command": "ls", "cwd": str(W)}), ("run_command", {"command": f"cd {TMP} && cat {W.name}/a.txt", "cwd": str(TMP)})):
    state, said = go(tool, args)
    check(f"a blocked folder: {tool} {args}", state == "refused" and "list" in said, (state, said))
check("and a search around it leaves it out", "a.txt" not in go("search_files", {"path": str(TMP), "pattern": "hello"})[1])
check("it says so instead of offering a way round", "ask me to run" not in go("read_host_file", {"path": str(W / "a.txt")})[1])
asked = []
with patch.object(hands, "resolve_host", lambda h: h or "desktop"), patch.object(hands_remote, "call", lambda *a, **k: asked.append(a) or "x"), patch.object(hands_remote, "classify", lambda *a: ("auto", "")):
    for tool, args in (("run_command", {"command": f"cat {W}/a.txt"}), ("read_host_file", {"path": str(W / "a.txt")})):
        check(f"also on another computer: {tool}", go(tool, {**args, "host": "laptop"})[0] == "refused" and not asked, asked)
    reset("careful")
    check("careful asks for the other computer too", go("run_command", {"command": "touch x", "host": "laptop"})[0] == "waits" and not asked)
    reset("free")
    check("free asks the other computer, as before", go("run_command", {"command": "touch x", "host": "laptop"})[0] == "runs" and len(asked) == 1)

reset("careful")
fr.add("allow", "command", "touch")
check("an allowed command runs", go("run_command", {"command": f"touch {W}/b"})[0] == "runs" and (W / "b").exists())
for command in (f"touch {W}/c; id", f"touch {W}/c && id", "touch $(id)", "touching x", f"touch {Path.home()}/.ssh/x"):
    check(f"but not with more in it: {command}", go("run_command", {"command": command})[0] == "waits")
fr.add("allow", "ability", "commands")
check("an allow stops at the floor", go("run_command", {"command": "mkfs.ext4 /dev/sdz"})[0] == "waits" and go("run_command", {"command": "sudo ls"})[0] == "refused")
fr.add("ask", "command", "ls")
check("the strictest counts", go("run_command", {"command": f"ls {W}"})[0] == "waits")
reset("free")
fr.add("ask", "ability", "web")
state, _ = go("web_search", {"query": "x"})
card = next(p for p in db.list_pending() if p["tool"] == "web_search") if hasattr(db, "list_pending") else None
check("a tool that never asks waits when the list says so", state == "waits")
if card:
    args = card["args"] if isinstance(card["args"], dict) else json.loads(card["args"])
    check("and a tap can let it through", tools.can_confirm(tools.REGISTRY["web_search"], args), args)
fr.add("block", "ability", "web")
try:
    asyncio.run(tools.run_confirmed("web_search", {"query": "x", "_via": "list"}, None))
    check("a card from before a block doesn't run", False)
except tools.ToolError:
    check("a card from before a block doesn't run", True)

reset("free")
fr.add("block", "site", "example.com")


async def redirected():
    with patch.object(web, "_resolve_public", lambda *a: (_ for _ in ()).throw(AssertionError("asked for its address"))):
        await web._guarded_get("https://www.example.com/")
try:
    asyncio.run(redirected())
    check("a blocked site isn't even looked up", False)
except tools.ToolError as e:
    check("a blocked site isn't even looked up", "list" in str(e), e)
check("nor opened on the screen", go("open_url", {"url": "https://example.com/x"})[0] == "refused")

# -- she can't take a limit away herself
reset("free")
check("free and an empty list: nothing new asks", hands.classify(f"cat {fr.path()}")[0] == hands.classify(f"cat {fr.path().with_name('other.json')}")[0])
fr.add("block", "command", "git push")
check("with a limit on it, a command on that file waits", hands.classify(f"rm {fr.path()}")[0] == "confirm")

# -- the names behind "what she can do"
here = set(tools.REGISTRY)
known = {"run_command", "write_file", "open_app", "open_url", "focus_window", "close_window", "switch_workspace", "type_text", "press_keys", "click", "move_cursor", "screenshot", "list_windows",
         "list_workspaces", "clipboard_get", "clipboard_set", "web_search", "fetch_url", "show_image", "planner_agenda", "planner_notes", "planner_add", "planner_change", "planner_delete"}
check("the brain's tools are named as they are called", known <= here and known <= {t for _, names in fr.ABILITIES.values() for t in names}, known - here)
check("every tool on the screen is in one of them", {t for t in here if t in tools.LOOKING_TOOLS and t.startswith(("list_w", "clip", "screen"))} <= set().union(*(n for _, n in fr.ABILITIES.values())))

# -- the phone's page
reset("moderate")
from fastapi.testclient import TestClient  # noqa: E402

from server import app as server_app  # noqa: E402
from server import security  # noqa: E402

security.ALLOWED.add("someone@example")
security.TOKEN = "t"
H = {"tailscale-user-login": "someone@example", "authorization": "Bearer t"}
client = TestClient(server_app.app)
check("not without the token", client.get("/api/freedom", headers={"tailscale-user-login": "someone@example"}).status_code == 401)
r = client.get("/api/freedom", headers=H).json()
check("it shows the presets, the words and the list", r["preset"] == "moderate" and [p["id"] for p in r["presets"]] == list(fr.PRESETS) and r["yours"] == fr.YOURS and r["rules"] == [])
check("freer needs a yes", client.put("/api/freedom", headers=H, json={"preset": "free"}).status_code == 409 and permissions.preset() == "moderate")
check("with it, it counts", client.put("/api/freedom", headers=H, json={"preset": "free", "confirm": True}).json()["preset"] == "free")
check("stricter needs none", client.put("/api/freedom", headers=H, json={"preset": "careful"}).json()["preset"] == "careful")
check("nonsense is refused", client.put("/api/freedom", headers=H, json={"preset": "wild"}).status_code == 422)
r = client.post("/api/freedom/rules", headers=H, json={"do": "block", "kind": "folder", "value": "~/Taxes"}).json()
check("a block goes on the list", [(x["do"], x["text"]) for x in r["rules"]] == [("block", "~/Taxes")])
row = r["rules"][0]["id"]
check("an allow needs a yes", client.post("/api/freedom/rules", headers=H, json={"do": "allow", "kind": "command", "value": "ls"}).status_code == 409)
check("a folder with keys can't be allowed", client.post("/api/freedom/rules", headers=H, json={"do": "allow", "kind": "folder", "value": "~/.ssh", "confirm": True}).status_code == 400)
check("taking a block away needs a yes", client.delete(f"/api/freedom/rules/{row}", headers=H).status_code == 409)
check("with it, it is gone", client.delete(f"/api/freedom/rules/{row}?confirm=true", headers=H).json()["rules"] == [])

print(f"{done - failed}/{done} passed")
sys.exit(bool(failed))
