"""The phone app's model list in Settings, in a phone-sized headless browser against a throwaway brain with made-up models: what Ollama has is
offered with one tap, the test's progress shows, and what a new user without a model sees. No model, no real data. Needs chromedriver.
AGENTS_SHOTS=<folder> keeps a picture of each step.
    .venv/bin/python scripts/test_models_page.py
"""
import asyncio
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
TMP = Path(tempfile.mkdtemp(prefix="cerys-models-page-"))
os.environ.update(ASSISTANT_DATA_DIR=str(TMP / "data"), ASSISTANT_WORKSPACE=str(TMP / "ws"), CERYS_APP_PEER_DIR=str(TMP / "peers"), CERYS_CONFIG_DIR=str(TMP / "conf"),
                  XDG_STATE_HOME=str(TMP / "state"), XDG_RUNTIME_DIR=str(TMP / "run"), CERYS_RUNNER_OLLAMA_URL="http://127.0.0.1:9", CERYS_RUNNER_OWN_PORTS="")
(TMP / "run").mkdir(mode=0o700)
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from server import agents, app as brain, llm, model_switch, security  # noqa: E402

results: list[bool] = []
security.TOKEN, security.ALLOWED = "test-token-not-real", {""}          # the browser can't send Tailscale's header
brain.app.router.on_startup.clear()
llm.M["base_url"], llm.warm = "http://127.0.0.1:9/v1", lambda cid: "off"      # never her real engine
agents._look = lambda: None                                            # not what really runs on this computer
GIB = 2 ** 30


def check(ok: bool, what: str, detail: object = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({str(detail)[:500]})"))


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


DATA = {"ok": True, "current": "m35", "models": [
    {"name": "m35", "title": "Qwen M35", "status": "ready", "current": True, "size_bytes": 20 * GIB},
    {"name": "api-ollama-1", "title": "mistral:7b", "status": "ready", "runner": "ollama", "where": "Ollama", "tools": "no", "size_bytes": 4 * GIB,
     "note": "It can't use tools, so she can only talk with it."}, {"name": "", "title": "Empty", "status": "empty"}],
    "others": [{"name": "ollama-1", "title": "qwen3:14b <b>x</b>", "status": "can_use", "note": "Fits on the graphics card.", "size_bytes": 9 * GIB, "path": "/secret/place",
                "runs_on": [{"title": "Ollama", "ok": True}, {"title": "llama.cpp", "ok": True}]},
               {"name": "glim", "title": "New Glim 30B", "status": "can_use", "note": "", "tested": True, "size_bytes": 17 * GIB,
                "runs_on": [{"title": "Strata 0.1.96", "ok": True}]},
               {"name": "file-9", "title": "Too Big", "status": "too_big", "note": "Too big for this computer.", "runs_on": []}],
    "start": {"chosen": True, "offer": None, "hint": ""}}
asked: list[tuple] = []


async def script(*args, on_line=None, timeout=0, script=None):
    asked.append(args)
    if not args:
        return json.loads(json.dumps(DATA))
    on_line("testing it with Ollama: does it answer, does it use tools")
    await asyncio.sleep(1.2)
    if args[-1] == "ollama-1":
        DATA["models"][2] = {"name": "api-ollama-2", "title": "qwen3:14b", "status": "ready", "current": True, "runner": "ollama", "where": "Ollama", "tools": "yes", "size_bytes": 9 * GIB}
        DATA["models"][0]["current"], DATA["others"][:] = False, DATA["others"][1:]
        DATA["start"] = {"chosen": True}
    return {"ok": True}
model_switch._script = script


def main() -> None:
    server = uvicorn.Server(uvicorn.Config(brain.app, host="127.0.0.1", port=0, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.02)
    b = Browser()
    try:
        b.call("POST", "/url", {"url": f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/"})
        b.js("localStorage.setItem('token', JSON.stringify('test-token-not-real')); location.reload(); return 1")
        b.wait("document.readyState === 'complete' && typeof HerModels !== 'undefined'")
        time.sleep(0.4)
        text = lambda: b.js("return [...document.querySelectorAll('.her-models')].map(e => e.textContent).join(' | ')")  # noqa: E731

        def until(needle: str) -> bool:
            end = time.time() + 8
            while time.time() < end:
                if needle in text():
                    return True
                time.sleep(0.1)
            return False

        def press(label: str) -> None:
            b.js(f"[...document.querySelector('.her-models').querySelectorAll('button')].find(x => x.textContent.startsWith({json.dumps(label)})).click(); return true")
        b.js("HerModels.load(); return true")
        check(until("Qwen M35") and "4 GB, on your computer with Ollama" in text() and "only talk with it" in text(), "her slots, and what runs them", text())
        check("qwen3:14b" not in text() and "Other models on your computer (2)" in text(), "the others are behind one button", text())
        press("Other models")
        check("qwen3:14b <b>x</b>" in text() and "runs on Ollama or llama.cpp. Fits on the graphics card." in text() and "Too Big" not in text(), "with what can run them, and whether they fit", text())
        b.js("showView('settings'); document.querySelector('#modelDialog'); [...document.querySelectorAll('.her-models')].at(-1).scrollIntoView(); return 1")
        b.shot("models")
        check("/secret/place" not in b.js("return document.documentElement.outerHTML"), "a path never gets to the phone")
        press("Use")
        check("tests it with a few fixed questions" in b.js("return document.querySelector('#modelText').textContent") and b.js("return document.querySelector('#modelDialog').open"),
              "a tap says what will happen first")
        check(not any(a for a in asked), "and nothing has started", asked)
        b.js("document.querySelector('#modelYes').click(); return true")
        check(until("does it use tools"), "then its progress shows", text())
        check(until("Active") and until("qwen3:14bModel 3") and "Other models" not in text(), "and she uses it", text())
        check(asked[-1] == () and ("--", "ollama-1") in asked, "with exactly that model", asked[-3:])
        check("New Glim 30B17 GB, runs on Strata 0.1.96." in text(), "a model that Strata set up is offered beside the slots", text())
        press("Use")
        check("tests it" not in b.js("return document.querySelector('#modelText').textContent") and b.js("return document.querySelector('#modelYes').textContent") == "Switch",
              "one she has used before is not said to be tested again", b.js("return document.querySelector('#modelText').textContent"))
        b.js("document.querySelector('#modelNo').click(); return true")

        DATA.update(current=None, models=[], others=[{"name": "ollama-2", "title": "gemma:12b", "status": "can_use", "note": "Fits on the graphics card.", "size_bytes": 8 * GIB,
                                                      "runs_on": [{"title": "Ollama", "ok": True}]}], start={"chosen": False, "offer": {"name": "ollama-2"}, "hint": ""})
        b.js("HerModels.load(); return true")
        check(until("She has no model yet. This one is on your computer already:") and "gemma:12b" in text(), "a new user is offered the one that is there", text())
        DATA.update(others=[], start={"chosen": False, "offer": None, "hint": "Get Ollama (ollama.com)."})
        b.js("HerModels.load(); return true")
        check(until("She has no model yet. Get Ollama"), "or told how to get one", text())
        check(b.js("return window.innerWidth >= document.documentElement.scrollWidth"), "nothing is wider than the phone")
    finally:
        b.close()
        server.should_exit = True


if __name__ == "__main__":
    if not shutil.which("chromedriver"):
        print("skipped: no chromedriver\n\n0/0 passed")
        sys.exit(0)
    try:
        main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
