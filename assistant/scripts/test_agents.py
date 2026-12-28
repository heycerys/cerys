"""Agent View (server/agents.py, scripts/agent_report.py, scripts/setup_agents.py, scripts/agent_view_opencode.js). A real brain app on
a throwaway port, folders and token; never the owner's settings, agents or brain:
    .venv/bin/python scripts/test_agents.py
"""
import http.client
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="cerys-agents-"))
HOME = TMP / "home"
HOME.mkdir()
os.environ.update(ASSISTANT_DATA_DIR=str(TMP / "data"), ASSISTANT_WORKSPACE=str(TMP / "ws"), CERYS_APP_PEER_DIR=str(TMP / "peers"),
                  CERYS_CONFIG_DIR=str(TMP / "conf"), XDG_STATE_HOME=str(TMP / "state"), XDG_RUNTIME_DIR=str(TMP / "run"))
(TMP / "run").mkdir(mode=0o700)
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import uvicorn  # noqa: E402

from server import activity, agents, app as brain, security  # noqa: E402

results: list[bool] = []
TOKEN, LOGIN = "test-token-not-real", "owner@example.com"
security.TOKEN, security.ALLOWED = TOKEN, {LOGIN}
brain.app.router.on_startup.clear()                       # no models, no loops: only the routes
hub = agents.hub


def check(ok: bool, what: str, detail: object = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({detail})"))


server = uvicorn.Server(uvicorn.Config(brain.app, host="127.0.0.1", port=0, log_level="error"))
threading.Thread(target=server.run, daemon=True).start()
while not server.started:
    time.sleep(0.02)
PORT = server.servers[0].sockets[0].getsockname()[1]
HEAD = {"Authorization": f"Bearer {TOKEN}", "Tailscale-User-Login": LOGIN, "Content-Type": "application/json"}


def call(method: str, path: str, body=None, headers=None):
    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=10)
    c.request(method, path, json.dumps(body) if body is not None else None, HEAD if headers is None else headers)
    r = c.getresponse()
    raw = r.read()
    c.close()
    return r.status, json.loads(raw or b"{}")


def one(**fields):
    return hub.report({"kind": "claude", "session": "s1", "device": "desk", "project": "garden", **fields})


def shown(session="s1", kind="claude", device="desk"):
    return next((a for a in hub.everything()["agents"] if a["id"] == f"{device}/{kind}/{session}"), None)


def wait(what, seconds=6):
    end = time.time() + seconds
    while time.time() < end:
        if value := what():
            return value
        time.sleep(0.05)
    return None


def hub_tests() -> None:
    one(event="start")
    check(shown()["state"] == "idle" and shown()["name"] == "Claude Code", "a session shows as soon as it starts")
    one(event="turn")
    one(event="tool", tool="Edit", detail="/home/me/garden/plants.py")
    a = shown()
    check((a["state"], a["doing"], a["tools"]) == ("working", "editing files", 1), "what it does, in plain words", a)
    check(a["detail"] == "" and "plants" not in json.dumps(a), "file names stay out while details are off")
    one(event="tool_done", tool="Edit")
    check(shown()["doing"] == "thinking" and shown()["steps"][0]["ok"] is True, "and what it did before")
    one(event="waiting")
    check(shown()["state"] == "waiting", "waiting for the owner stands out")
    one(event="answered")
    one(event="sub_start")
    one(event="sub_start")
    one(event="sub_end")
    check(shown()["helpers"] == 1, "its helper agents are counted")
    one(event="idle")
    check(shown()["state"] == "idle" and shown()["helpers"] == 0, "a finished turn is idle")
    words = {"Bash": "running a command", "WebSearch": "looking something up on the web", "Read": "reading files", "Grep": "searching", "Task": "working with a helper agent",
             "TodoWrite": "planning", "run_shell": "running a command", "web_search": "looking something up on the web", "open_app": "using the desktop",
             "mcp__my_server__do_it": "using my server", "Frobnicate": "using Frobnicate", "apply_patch": "editing files", "save_note": "using save_note"}
    check({t: agents.doing_for(t) for t in words} == words, "tools of every program get the same words", {t: agents.doing_for(t) for t in words if agents.doing_for(t) != words[t]})
    one(event="tool", tool="AskUserQuestion")
    check(shown()["state"] == "waiting", "a question to the owner counts as waiting")

    # reports that overtake each other
    one(session="s2", event="turn", at=100.0)
    one(session="s2", event="idle", at=105.0)
    one(session="s2", event="tool", tool="Bash", at=104.0)
    check(shown("s2")["state"] == "idle" and shown("s2")["tools"] == 1, "a late report doesn't bring an old state back")

    # what can't get in
    before = len(hub.everything()["agents"])
    bad = [{"kind": "Claude Code!"}, {"session": "a b"}, {"session": None}, {"event": "explode"}, {"event": None}, {"kind": ["claude"]}, {"session": "x" * 81}]
    check(not any(one(**{"event": "start", **b}) for b in bad) and len(hub.everything()["agents"]) == before, "nonsense is refused")
    one(session="s3", event="tool", tool="rm -rf ~; echo", prompt="my secret plan", command="cat x", project="a/../../etc\n<b>", device="../evil")
    a = shown("s3", device="another-computer")
    check(a and "secret plan" not in json.dumps(a) and "rm -rf" not in json.dumps(a) and "/" not in a["project"], "words it has no field for never arrive", a)
    for i in range(agents.MAX_AGENTS + 20):
        one(session=f"many-{i}", event="start")
    check(len(hub.everything()["agents"]) <= agents.MAX_AGENTS, "the list is capped")
    hub.forget()

    # details, hidden projects, off
    hub.choose({"details": True})
    one(event="tool", tool="Read", detail="/home/me/garden/plants.py")
    check(shown()["detail"] == "plants.py", "with details on: the file's name, never its folder")
    for secret in (".env", "server.key", "id_ed25519", "my-secrets.txt", "credentials.json"):
        one(event="tool", tool="Read", detail=f"/x/{secret}")
        check(shown()["detail"] == "a private file", f"{secret} is never named")
    hub.choose({"details": False})
    check(all(not s["detail"] for s in shown()["steps"]), "switching details off forgets the names already there")
    hub.choose({"hidden": ["Garden"]})
    check(shown() is None and not one(event="start"), "a hidden project disappears and stays away")
    hub.choose({"hidden": []})
    one(event="start")
    hub.choose({"on": False})
    check(not hub.everything()["agents"] and not one(event="start"), "off means off: nothing kept, nothing taken")
    hub.choose({"on": True})
    mode = stat.S_IMODE(agents._settings_file().stat().st_mode)
    check(mode == 0o600 and agents.Hub().settings == hub.settings, "the choices are kept, owner-only", oct(mode))
    for wrong in ({"on": "yes"}, {"details": 1}, {"hidden": "garden"}, {"hidden": [1]}):
        try:
            hub.choose(wrong)
            check(False, f"{wrong} should be refused")
        except ValueError:
            check(True, f"{wrong} is refused")

    # Cerys herself
    origin = {"device": "laptop", "session": "desk-42", "project": "garden", "title": "Cerys's Repl"}
    activity.publish({"kind": "turn", "phase": "start", "src": "desk"}, origin)
    activity.publish({"kind": "tool", "phase": "start", "name": "edit_file", "src": "desk"}, origin)
    a = shown("desk-42", "cerys", "laptop")
    check(a and (a["name"], a["doing"], a["project"]) == ("Cerys's Repl", "editing files", "garden"), "her Repl on the laptop", a)
    activity.publish({"kind": "tokens", "n": 5, "src": "app"})
    check(shown("app", "cerys", agents.HERE)["name"] == "Cerys's phone chat" and shown("app", "cerys", agents.HERE)["doing"] == "writing", "her phone chat")
    activity.publish({"kind": "turn", "phase": "start", "src": "door", "via": "opencode"})
    check("for opencode" in shown("door:opencode", "cerys", agents.HERE)["name"], "a program that uses her model")
    activity.publish({"kind": "form", "form": "heart", "src": "desk"})
    check(not activity.publish({"kind": "nonsense"}), "and her Brain still gets the same events")

    # what is found by looking
    hub.forget()
    child = subprocess.Popen(["sleep", "60"])
    look = [{"pid": child.pid, "kind": "codex", "project": "shed", "started": time.time() - 60}]
    hub.look([{"kind": "garden", "state": "running", "progress": 40}], look)
    rows = {a["kind"]: a for a in hub.everything()["agents"]}
    check(rows["garden"]["state"] == "working" and rows["garden"]["progress"] == 40, "what an add-on of Cerys Desktop's runs")
    check(rows["codex"]["state"] == "quiet" and rows["codex"]["how"] == "seen", "a program that doesn't report is still there")
    hub.report({"kind": "codex", "session": "r1", "device": agents.HERE, "project": "shed", "event": "turn", "pid": child.pid})
    hub.look([], look)
    rows = [a for a in hub.everything()["agents"] if a["kind"] == "codex"]
    check(len(rows) == 1 and rows[0]["how"] == "reports", "one that reports isn't shown twice", rows)
    check(next(a for a in hub.everything()["agents"] if a["kind"] == "garden")["state"] == "ended", "a run that is over says so")
    child.kill()
    child.wait()
    hub.look([], [])
    check(shown("r1", "codex", agents.HERE)["state"] == "ended", "one that crashed doesn't look busy for ever")
    hub._agents[f"{agents.HERE}/codex/r1"]["seen"] -= agents.KEEP_ENDED_S + 1
    check(shown("r1", "codex", agents.HERE) is None, "and is dropped after a while")
    one(event="turn")
    hub._agents["desk/claude/s1"]["seen"] -= agents.QUIET_S + 1
    check(shown()["state"] == "quiet", "long silence is shown as silence")
    found = agents.programs()
    check(all(set(p) == {"pid", "kind", "project", "started"} for p in found), "looking takes a name, a folder's name and a start, nothing else")
    hub.forget()


def route_tests() -> None:
    check(call("GET", "/api/agents", headers={"Tailscale-User-Login": LOGIN})[0] == 401, "no token, no list")
    check(call("GET", "/api/agents", headers={"Authorization": f"Bearer {TOKEN}"})[0] == 403, "nor from another login")
    code, r = call("POST", "/api/agents/report", {"events": [{"kind": "claude", "session": "w1", "device": "desk", "event": "turn", "project": "garden"}, "x", {"kind": 1}]})
    check(code == 200 and r == {"taken": 1, "on": True, "details": False}, "a report over the network", r)
    check(any(a["id"] == "desk/claude/w1" for a in call("GET", "/api/agents")[1]["agents"]), "and the list has it")
    check(call("PUT", "/api/agents/settings", {"on": "maybe"})[0] == 400, "a wrong setting is refused")

    c = http.client.HTTPConnection("127.0.0.1", PORT, timeout=8)
    c.request("GET", "/api/agents/stream", headers=HEAD)
    r = c.getresponse()

    def event():
        while True:
            line = r.readline().decode()
            if line.startswith("data:"):
                return json.loads(line[5:])
    first = event()
    check(first["type"] == "all" and any(a["session"] if "session" in a else a["id"].endswith("w1") for a in first["agents"]), "the live feed starts with everything")
    t0 = time.time()
    hub.report({"kind": "claude", "session": "w1", "device": "desk", "event": "tool", "tool": "Bash"})
    new = event()
    check(new["type"] == "changes" and [a["doing"] for a in new["changed"]] == ["running a command"] and time.time() - t0 < 3, "then only what changed, within a moment", new)
    c.close()


def fake_home() -> dict:
    env = {**os.environ, "HOME": str(HOME), "PATH": f"{TMP / 'bin'}:{os.environ['PATH']}"}
    env.pop("AGENT_VIEW_URL", None)
    return env


def reporter_tests() -> None:
    secrets = TMP / "secrets.toml"
    secrets.write_text(f'token = "{TOKEN}"\nallowed_logins = ["{LOGIN}"]\n')
    (HOME / ".claude").mkdir()
    settings = HOME / ".claude" / "settings.json"
    mine = {"model": "x", "theme": "dark", "hooks": {"Stop": [{"hooks": [{"type": "command", "command": "notify-me"}]}], "PreToolUse": [{"matcher": "Bash", "hooks": [{"type": "command", "command": "guard"}]}]}}
    settings.write_text(json.dumps(mine))
    (HOME / ".config" / "opencode").mkdir(parents=True)
    env = fake_home()
    setup = lambda *a: subprocess.run([sys.executable, str(ROOT / "scripts" / "setup_agents.py"), *a], env=env, capture_output=True, text=True)  # noqa: E731
    r = setup("install", "--url", f"http://127.0.0.1:{PORT}", "--secrets", str(secrets), "--device", "bench")
    now = json.loads(settings.read_text())
    check(r.returncode == 0 and now["model"] == "x" and now["hooks"]["Stop"][0] == mine["hooks"]["Stop"][0] and now["hooks"]["PreToolUse"][0] == mine["hooks"]["PreToolUse"][0],
          "installing keeps every setting and hook that was there", r.stderr)
    check(len(now["hooks"]) == 12 and len(now["hooks"]["Stop"]) == 2, "and adds ours")
    check(all(h["hooks"][-1].get("async") is True for e, g in now["hooks"].items() if e != "SessionEnd" for h in g[-1:]), "which never make Claude Code wait")
    setup("install")
    check(json.loads(settings.read_text()) == now, "installing twice changes nothing more")
    conf = HOME / ".config" / "agent-view" / "config.json"
    check(TOKEN not in conf.read_text() and stat.S_IMODE(conf.stat().st_mode) == 0o600, "the token isn't copied")
    check(setup("install", "--url", "http://192.0.2.1:8190").returncode == 2, "no address without encryption")

    # Claude Code's hooks, run exactly as it runs them: through a shell, with its JSON on stdin
    work = HOME / "garden" / "src"
    work.mkdir(parents=True)
    (HOME / "garden" / ".git").mkdir()

    def claude(name, **more):
        body = {"session_id": "c1", "cwd": str(work), "hook_event_name": name, "transcript_path": "/x", **more}
        return subprocess.run(["sh", "-c", now["hooks"].get(name, now["hooks"]["Stop"])[-1]["hooks"][0]["command"]], input=json.dumps(body), env=env, capture_output=True, text=True)
    hub.forget()
    r = claude("UserPromptSubmit", prompt="please fix my very private diary")
    check((r.returncode, r.stdout, r.stderr) == (0, "", ""), "a hook says nothing and never fails", r)
    claude("PreToolUse", tool_name="Bash", tool_input={"command": "cat ~/diary.txt"})
    a = shown("c1", device="bench")
    check(a and (a["project"], a["doing"]) == ("garden", "running a command"), "Claude Code's tool shows, with its project", a)
    text = json.dumps(hub.everything())
    check("diary" not in text and str(HOME) not in text, "neither the prompt, the command nor a path arrives")
    claude("Notification", notification_type="permission_prompt", message="Claude wants to read diary.txt")
    check(shown("c1", device="bench")["state"] == "waiting", "it waits for a permission")
    claude("SubagentStart", agent_id="h1", agent_type="Explore")
    claude("Stop", agent_id="h1")
    check(shown("c1", device="bench")["state"] == "waiting" and shown("c1", device="bench")["helpers"] == 1, "a helper that stops doesn't end the session's turn")
    hub.choose({"details": True})
    claude("PreToolUse", tool_name="Edit", tool_input={"file_path": str(work / "one.py")})
    claude("PreToolUse", tool_name="Edit", tool_input={"file_path": str(work / "two.py")})
    check(shown("c1", device="bench")["detail"] == "two.py", "file names come once the owner wants them", shown("c1", device="bench"))
    hub.choose({"details": False})
    claude("SessionEnd", reason="other")
    check(shown("c1", device="bench")["state"] == "ended", "the end is seen")
    t0 = time.time()
    dead = subprocess.run([sys.executable, "-I", "-S", str(ROOT / "scripts" / "agent_report.py"), "hook", "claude"], input=json.dumps({"session_id": "x", "hook_event_name": "Stop"}),
                          env={**env, "AGENT_VIEW_URL": "http://127.0.0.1:9"}, capture_output=True, text=True)
    check(dead.returncode == 0 and not dead.stdout and time.time() - t0 < 3, "with the brain away it gives up quietly")
    check(subprocess.run([sys.executable, str(ROOT / "scripts" / "agent_report.py"), "hook", "claude"], input="not json", env=env, capture_output=True, text=True).returncode == 0, "nonsense on stdin is no error either")

    # any other program
    r = subprocess.run([sys.executable, str(ROOT / "scripts" / "agent_report.py"), "run", "--kind", "mybot", "--", "sh", "-c", "echo hi; exit 3"], env=env, capture_output=True, text=True, cwd=work)
    bots = [a for a in hub.everything()["agents"] if a["kind"] == "mybot"]
    check((r.returncode, r.stdout) == (3, "hi\n") and bots and bots[0]["state"] == "ended" and bots[0]["name"] == "Mybot", "any program can be shown while it runs, and behaves as always", [r, bots])

    # OpenCode's plugin, run by node with a made-up event stream
    plugin = HOME / ".config" / "opencode" / "plugins" / "agent-view.js"
    check(plugin.exists(), "OpenCode's plugin is in its folder")
    if node := shutil.which("node"):
        place = str(work)
        ev = lambda type_, **data: {"type": type_, "created": time.time() * 1000, "location": {"directory": place}, "data": {"sessionID": "ses_1", **data}}  # noqa: E731
        events = [ev("session.inbox.enqueued", item={"payload": "a private question"}), {**ev("session.execution.started"), "location": None},
                  ev("session.tool.input.started", id="k1", name="bash"), ev("session.tool.called", id="k1", input={"command": "cat diary"}), {**ev("session.execution.started"), "data": {"sessionID": "ses_other"}, "location": {"directory": "/elsewhere"}}]
        js = TMP / "drive.mjs"
        shutil.copy(plugin, TMP / "plugin.mjs")
        js.write_text(f"""import plugin from "./plugin.mjs";
const events = {json.dumps(events)};
await plugin.setup({{ location: {{ directory: {json.dumps(place)} }}, event: {{ async *subscribe() {{ yield* events; await new Promise((r) => setTimeout(r, 900)); }} }} }});
await new Promise((r) => setTimeout(r, 1500));""")
        subprocess.run([node, str(js)], env=env, timeout=20)
        a = wait(lambda: shown("ses_1", "opencode", "bench"))
        check(a and (a["doing"], a["project"]) == ("running a command", "garden"), "OpenCode's tool shows", a)
        check("diary" not in json.dumps(hub.everything()) and "private question" not in json.dumps(hub.everything()), "and none of its words")
        check(shown("ses_other", "opencode", "bench") is None, "a session of another folder is left to that folder's plugin")
    setup("remove")
    check(json.loads(settings.read_text()) == mine and not plugin.exists() and not conf.exists(), "removing puts everything back as it was", settings.read_text())
    settings.write_text("{ not json")
    setup("install")
    check(settings.read_text() == "{ not json", "settings that can't be read are left alone")


try:
    hub_tests()
    route_tests()
    reporter_tests()
finally:
    server.should_exit = True
    shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{sum(results)}/{len(results)} passed")
sys.stdout.flush()
os._exit(0 if all(results) else 1)
