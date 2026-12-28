"""The Planner's Tasks in the phone app, in a phone-sized headless browser against a throwaway brain: no model, no real data, and the
commands are echo and rm in a throwaway home. Needs chromedriver. TASKS_SHOTS=<folder> keeps a picture of each step.
    .venv/bin/python scripts/test_tasks_page.py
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
TMP = Path(tempfile.mkdtemp(prefix="cerys-tasks-page-"))
os.environ.update(ASSISTANT_DATA_DIR=str(TMP / "data"), ASSISTANT_WORKSPACE=str(TMP / "ws"), CERYS_APP_PEER_DIR=str(TMP / "peers"), CERYS_CONFIG_DIR=str(TMP / "conf"),
                  XDG_STATE_HOME=str(TMP / "state"), XDG_RUNTIME_DIR=str(TMP / "run"), CERYS_PERMISSION_MODE="trust", CERYS_TASKS_FILE=str(TMP / "data" / "tasks.json"))
(TMP / "run").mkdir(mode=0o700)
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from server import app as brain, hands, llm, scheduled, security  # noqa: E402

results: list[bool] = []
security.TOKEN, security.ALLOWED = "test-token-not-real", {""}          # the browser can't send Tailscale's header
brain.app.router.on_startup.clear()
llm.M["base_url"], llm.warm = "http://127.0.0.1:9/v1", lambda cid: "off"      # never her real engine
hands.HOME, hands.SYSTEMD_RUN = TMP, None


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
        if folder := os.environ.get("TASKS_SHOTS"):
            Path(folder, f"phone-{name}.png").write_bytes(base64.b64decode(self.call("GET", "/screenshot")["value"]))

    def close(self):
        try:
            self.call("DELETE", "")
        except OSError:
            pass
        self.proc.terminate()


server = uvicorn.Server(uvicorn.Config(brain.app, host="127.0.0.1", port=0, log_level="error"))
threading.Thread(target=server.run, daemon=True).start()
while not server.started:
    time.sleep(0.02)
url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/"
b = Browser()
try:
    (TMP / "old.log").write_text("x")
    b.call("POST", "/url", {"url": url})
    b.js("localStorage.setItem('token', JSON.stringify('test-token-not-real')); location.reload(); return 1")
    b.wait("document.readyState === 'complete' && typeof showView === 'function'")
    b.js("window.confirm = () => true; showView('planner'); return 1")
    text = lambda css: b.js(f"return document.querySelector({json.dumps(css)})?.innerText || ''")  # noqa: E731
    click = lambda css: b.js(f"document.querySelector({json.dumps(css)}).click(); return 1")  # noqa: E731
    press = lambda label: b.js(f"[...document.querySelectorAll('#tkList button')].find(x => x.textContent === {json.dumps(label)}).click(); return 1")  # noqa: E731

    def fill(**fields):
        for name, value in fields.items():
            b.js(f"const e = document.querySelector('#tkForm').elements[{json.dumps(name)}]; e.value = {json.dumps(value)}; e.dispatchEvent(new Event('change', {{bubbles: true}})); return 1")
    click("#plTabTasks")
    check(b.wait("document.querySelector('#tkSummary').innerText.includes('Nothing runs by itself yet')"), "an empty list says what a task is", text("#tkSummary"))
    check(b.js("return document.querySelector('#plLocked').hidden && !document.querySelector('#plAdd').hidden"), "the tab needs no unlock of Cerys Desktop's data")
    click("#plAdd")
    check(b.js("return document.querySelector('#tkSheet').open"), "plus opens a new task")
    click("#tkForm button[type=submit]")
    check(b.wait("document.querySelector('#tkError').innerText.includes('name')"), "what is missing is said")
    fill(name="<b>Hello</b>", command="echo hi from the phone")
    b.shot("dialog")
    fill(kind="ai")
    check(b.js("const f = document.querySelector('#tkForm'); return [f.notify.value, document.querySelector('#tkCommand').hidden]") == ["always", True], "asking her: her answer is told by default")
    fill(kind="command", repeat="weekly", weekday="6", time="09:30")
    click("#tkForm button[type=submit]")
    check(b.wait("document.querySelectorAll('.tk-card').length === 1 && !document.querySelector('#tkSheet').open"), "it is saved", text("#tkError"))
    t = scheduled.list_tasks()["tasks"][0]
    check((t["schedule"], t["notify"], t["enabled"]) == ({"repeat": "weekly", "time": "09:30", "weekday": 6}, "on_fail", True), "as it was filled in", t)
    card = text(".tk-card")
    check("<b>Hello</b>" in card and "every Sunday at 9:30 AM" in card and "all tasks are switched off" in card, "the card says when, and that all is switched off", card)
    click("#tkOn")
    check(b.wait("document.querySelector('.tk-card').innerText.includes('Next: ')") and scheduled.list_tasks()["enabled"], "the switch turns them on", text(".tk-card"))
    click(".tk-top")
    b.wait("document.querySelector('.tk-card .row-actions')")
    press("Run now")
    check(b.wait("document.querySelector('.tk-result')?.innerText.includes('hi from the phone')"), "it runs, and its result shows", text(".tk-card"))
    press("Pause")
    check(b.wait("document.querySelector('.tk-card').innerText.includes('Paused')") and not scheduled.get(1)["enabled"], "it can be paused")

    click("#plAdd")
    fill(name="Tidy", command="rm -f old.log")
    click("#tkForm button[type=submit]")
    check(b.wait("document.querySelector('.tk-card.ask')?.innerText.includes('It can delete files (rm)')"), "one that deletes waits for a second yes", text("#tkList"))
    check(not scheduled.get(2)["enabled"] and (TMP / "old.log").exists(), "and is paused until then")
    b.shot("list")
    press("Approve and switch on")
    check(b.wait("!document.querySelector('.tk-card.ask')") and scheduled.get(2)["enabled"], "the yes switches it on")
    click("[data-task='2'] .tk-top")
    press("Edit")
    check(b.js("const f = document.querySelector('#tkForm'); return [f.command.value, document.querySelector('#tkKind').hidden]") == ["rm -f old.log", True], "edit opens it as it is")
    fill(command="sudo rm old.log")
    click("#tkForm button[type=submit]")
    check(b.wait("document.querySelector('#tkError').innerText.includes('administrator')"), "what can't be scheduled says why, and the form stays", text("#tkError"))
    click("#tkDelete")
    check(b.wait("document.querySelectorAll('.tk-card').length === 1") and len(scheduled.list_tasks()["tasks"]) == 1, "it can be deleted")
    click("#plTabNotes")
    check(text("#tkList") == "" and b.js("return document.querySelector('#plTasks').hidden"), "another tab drops the list")
    click("#plTabTasks")
    b.wait("document.querySelectorAll('.tk-card').length === 1")
    b.js("showView('chat'); return 1")
    check(b.js("return document.querySelector('#tkList').textContent") == "", "leaving the page drops everything")
    stored = b.js("return JSON.stringify([localStorage, sessionStorage])")
    check("Hello" not in stored and "echo" not in stored, "nothing of it is stored on the phone", stored)
finally:
    b.close()
    server.should_exit = True
    shutil.rmtree(TMP, ignore_errors=True)
print(f"{sum(results)}/{len(results)} passed")
sys.stdout.flush()
os._exit(0 if all(results) else 1)
