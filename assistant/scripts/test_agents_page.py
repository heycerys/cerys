"""The phone app's Agent View page, and asking for a coding job in its chat, in a phone-sized headless browser against a throwaway
brain: no model, no real data. Needs chromedriver. AGENTS_SHOTS=<folder> keeps a picture of each step.
    .venv/bin/python scripts/test_agents_page.py
"""
import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="cerys-agents-page-"))
os.environ.update(ASSISTANT_DATA_DIR=str(TMP / "data"), ASSISTANT_WORKSPACE=str(TMP / "ws"), CERYS_APP_PEER_DIR=str(TMP / "peers"), CERYS_CONFIG_DIR=str(TMP / "conf"),
                  XDG_STATE_HOME=str(TMP / "state"), XDG_RUNTIME_DIR=str(TMP / "run"), CERYS_PERMISSION_MODE="trust")
(TMP / "run").mkdir(mode=0o700)
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from server import agents, app as brain, cerys_app_api, jobs, llm, security  # noqa: E402

results: list[bool] = []
security.TOKEN, security.ALLOWED = "test-token-not-real", {""}          # the browser can't send Tailscale's header
brain.app.router.on_startup.clear()
llm.M["base_url"], llm.warm = "http://127.0.0.1:9/v1", lambda cid: "off"      # never her real engine
agents._look = lambda: None                                            # not what really runs on this computer
jobs.HOME, jobs.SYSTEMD_RUN = TMP / "home", None
(jobs.HOME / "Projects").mkdir(parents=True)
jobs.J.update(cerys_command=["/bin/true"], default_agent="cerys")
hub = agents.hub
PAGE = {"tank": {"there": True, "runs": [], "councils": []}, "running": [{"kind": "garden", "name": "Garden", "state": "running", "progress": 40, "started_at": ""}],
        "addons": [{"name": "garden", "label": "Garden", "doing": "The garden grows.", "blocks": [["head", "Beds"], ["row", "Roses", 3], ["evil", "evil"],
                    ["item", "<img src=x onerror=alert(1)>", [["fine", False], ["careful", True]]]]}, {"name": "shed", "label": "Shed", "doing": "", "blocks": None}]}
cerys_app_api._need_open = lambda used=False: None                          # made-up data: nothing to unlock
cerys_app_api._tank_part, cerys_app_api._addon_parts = lambda: PAGE["tank"], lambda: PAGE["addons"]
cerys_app_api._think_tank, cerys_app_api._cockpit = lambda: [], lambda: PAGE["running"]


def check(ok: bool, what: str, detail: object = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({detail})"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Browser:
    def __init__(self):
        port = free_port()
        self.proc = subprocess.Popen(["chromedriver", f"--port={port}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.base = f"http://127.0.0.1:{port}"
        for _ in range(100):
            try:
                self.call("GET", "/status")
                break
            except OSError:
                time.sleep(0.05)
        args = ["--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", "--window-size=430,932"]
        s = self.call("POST", "/session", {"capabilities": {"alwaysMatch": {"browserName": "chrome", "goog:chromeOptions": {"args": args, "mobileEmulation": {
            "deviceMetrics": {"width": 430, "height": 932, "pixelRatio": 2}}}}}})
        self.base += f"/session/{s['value']['sessionId']}"

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.base + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=30) as r:
            return json.loads(r.read())

    def js(self, script):
        return self.call("POST", "/execute/sync", {"script": script, "args": []})["value"]

    def wait(self, expression, seconds=8):
        end = time.time() + seconds
        while time.time() < end:
            if value := self.js(f"return {expression}"):
                return value
            time.sleep(0.1)
        return None

    def shot(self, name):
        if folder := os.environ.get("AGENTS_SHOTS"):
            Path(folder, f"phone-{name}.png").write_bytes(base64.b64decode(self.call("GET", "/screenshot")["value"]))

    def close(self):
        try:
            self.call("DELETE", "")
        except OSError:
            pass
        self.proc.terminate()


def report(**fields):
    hub.report({"kind": "claude", "session": "s1", "device": "workstation", "project": "garden", **fields})


server = uvicorn.Server(uvicorn.Config(brain.app, host="127.0.0.1", port=0, log_level="error"))
threading.Thread(target=server.run, daemon=True).start()
while not server.started:
    time.sleep(0.02)
url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/"
b = Browser()
try:
    report(event="turn")
    report(event="tool", tool="Edit")
    hub.report({"kind": "opencode", "session": "o1", "device": "laptop", "project": "<b>shed</b>", "event": "waiting"})
    b.call("POST", "/url", {"url": url})
    b.js("localStorage.setItem('token', JSON.stringify('test-token-not-real')); location.reload(); return 1")
    b.wait("document.readyState === 'complete' && typeof showView === 'function'")
    b.js("showView('agents'); return 1")
    text = lambda css: b.js(f"return document.querySelector({json.dumps(css)})?.innerText || ''")  # noqa: E731
    check(b.wait("document.querySelectorAll('.ag-card').length === 2"), "both agents are on the page")
    cards = b.js("return [...document.querySelectorAll('.ag-card')].map(c => c.innerText)")
    check("OpenCode" in cards[0] and "laptop" in cards[0] and "Waiting for you" in cards[0], "the one that needs you comes first, with its computer", cards)
    check("Editing files" in cards[1] and "garden" in cards[1] and "workstation" in cards[1], "and what the other one is doing", cards)
    check(b.js("return !document.querySelector('.ag-card b b') && document.querySelector('.ag-card').innerText.includes('<b>shed<')"), "a name is only ever text", cards)
    check(text("#agSummary") == "1 needs you, 1 working", "the line at the top counts them", text("#agSummary"))
    b.shot("list")
    report(event="tool", tool="Bash")
    check(b.wait("document.querySelector('.ag-card.working').innerText.includes('Running a command')", 4), "it changes by itself, live")
    b.js("document.querySelector('.ag-card.working .ag-top').click(); return 1")
    check(b.wait("document.querySelectorAll('.ag-steps li').length === 2"), "a tap shows its last steps")
    b.shot("steps")
    b.js("document.querySelector('.ag-card.working .secondary').click(); return 1")
    check(b.wait("document.querySelectorAll('.ag-card').length === 1") and hub.settings["hidden"] == ["garden"], "a project can be hidden", hub.settings)
    b.js("document.querySelector('#agHidden button').click(); return 1")
    check(b.wait("!document.querySelector('#agHidden button')"), "and shown again")
    b.js("document.querySelector('#agOn').click(); return 1")
    check(b.wait("document.querySelector('#agSummary').innerText.includes('is off')") and not hub.settings["on"], "it can be switched off")
    b.js("document.querySelector('#agOn').click(); return 1")
    b.wait("document.querySelector('#agSummary').innerText.includes('No agent')")
    check(agents._watching["n"] == 1, "one stream is open", agents._watching)
    b.js("showView('chat'); return 1")
    check(b.js("return document.querySelector('#agList').innerText") == "", "leaving the page drops everything")
    end = time.time() + 5
    while agents._watching["n"] and time.time() < end:
        time.sleep(0.1)
    check(agents._watching["n"] == 0, "and closes the stream", agents._watching)
    wide = b.js("return document.documentElement.scrollWidth <= innerWidth")
    check(wide, "nothing is wider than the phone")

    # Activity: a tab for each add-on Cerys Desktop has, drawn from what it says, and none when it has none
    b.js("showView('activity'); return 1")
    tabs = "[...document.querySelectorAll('#activityView [data-act]')].map(x => x.innerText).join()"
    check(b.wait(f"{tabs} === 'Think Tank,Garden,Shed'"), "the page has a tab for each add-on", b.js(f"return {tabs}"))
    b.js("document.querySelector('[data-act=garden]').click(); return 1")
    check(b.wait("document.querySelector('#acBody').innerText.includes('Beds')"), "its page opens", text("#acBody"))
    body = text("#acBody")
    check("The garden grows. 40%" in body and "3" in body and "<img src=x" in body and not b.js("return !!document.querySelector('#acBody img')"), "with what runs, its numbers, and its words only ever as text", body)
    check(b.js("return document.querySelector('#acBody .bad').innerText") == "careful" and "evil" not in body, "red where it says so; a block it doesn't know is left out", body)
    b.shot("activity")
    b.js("document.querySelector('[data-act=shed]').click(); return 1")
    check("can't be read right now" in text("#acBody"), "a part that fails says so", text("#acBody"))
    PAGE.update(addons=[], running=[])
    b.js("showView('chat'); showView('activity'); return 1")
    check(b.wait(f"{tabs} === 'Think Tank'") and "Runs" in text("#acBody"), "and without add-ons there is only the Think Tank", b.js(f"return {tabs}"))
    b.js("showView('chat'); return 1")

    # a coding job from the chat
    b.js("const i = document.querySelector('.composer input[type=text], .composer input:not([type]), .composer textarea, #textInput');"
         "i.value = 'Start a coding job called moon page in my projects folder: a page with the phase of the moon';"
         "i.dispatchEvent(new Event('input', {bubbles: true})); i.closest('form').requestSubmit(); return 1")
    check(b.wait("document.querySelector('#messages').innerText.includes('Started \"moon page\" in ~/Projects/moon-page')", 10), "a coding job starts from the chat", text("#messages"))
    check((jobs.HOME / "Projects" / "moon-page" / ".git").exists(), "in the folder that was named")
    b.shot("job")
finally:
    b.close()
    server.should_exit = True
    shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{sum(results)}/{len(results)} passed")
sys.stdout.flush()
os._exit(0 if all(results) else 1)
