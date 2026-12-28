"""Telegram in the phone app's Settings, its waiting cards and the link from a notification, in a phone-sized headless browser against a
throwaway brain and a pretend Telegram. No model, no network. Needs chromedriver. TASKS_SHOTS=<folder> keeps a picture of each step.
    .venv/bin/python scripts/test_telegram_page.py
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
TMP = Path(tempfile.mkdtemp(prefix="cerys-telegram-page-"))
os.environ.update(ASSISTANT_DATA_DIR=str(TMP / "data"), ASSISTANT_WORKSPACE=str(TMP / "ws"), CERYS_APP_PEER_DIR=str(TMP / "peers"), CERYS_CONFIG_DIR=str(TMP / "conf"),
                  XDG_STATE_HOME=str(TMP / "state"), XDG_RUNTIME_DIR=str(TMP / "run"), CERYS_APP_ROOT=str(TMP / "no-cerys-desktop"))
(TMP / "run").mkdir(mode=0o700)
sys.path.insert(0, str(ROOT))

import httpx  # noqa: E402
import uvicorn  # noqa: E402

from server import app as brain, db, hands, llm, security, telegram, tools  # noqa: E402

results: list[bool] = []
security.TOKEN, security.ALLOWED = "test-token-not-real", {""}          # the browser can't send Tailscale's header
brain.app.router.on_startup.clear()
llm.M["base_url"], llm.warm = "http://127.0.0.1:9/v1", lambda cid: "off"      # never her real engine
hands.HOME, hands.SYSTEMD_RUN = TMP, None
KEY = "123456789:" + "Fake_bot-token" * 3                    # check_private: ok (made up)


def pretend(request: httpx.Request) -> httpx.Response:
    key, method = request.url.path.removeprefix("/bot").split("/", 1)
    if key != KEY:
        return httpx.Response(401, json={"ok": False, "error_code": 401})
    return httpx.Response(200, json={"ok": True, "result": {"getMe": {"username": "her_test_bot"}, "getWebhookInfo": {"url": ""}}.get(method, {})})


telegram.TRANSPORT = httpx.MockTransport(pretend)


def check(ok, what: str, detail: object = "") -> None:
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

    def wait(self, expression, seconds=6):
        end = time.time() + seconds
        while time.time() < end:
            if value := self.js(f"return {expression}"):
                return value
            time.sleep(0.05)
        return None

    def shot(self, name):
        if folder := os.environ.get("TASKS_SHOTS"):
            Path(folder, f"telegram-{name}.png").write_bytes(base64.b64decode(self.call("GET", "/screenshot")["value"]))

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
status = "document.querySelector('#tgStatus').textContent"
shown = "(id => !!document.querySelector(id).offsetParent)"
tap = "(id => { const e = document.querySelector(id); e.scrollIntoView({block: 'center'}); e.click(); return 1; })"
try:
    db.add_message(db.new_conversation("Yesterday"), "user", "an ordinary chat")
    b.call("POST", "/url", {"url": url})
    b.js("localStorage.setItem('token', JSON.stringify('test-token-not-real')); location.reload(); return 1")
    check(b.wait("typeof Telegram === 'object' && document.querySelector('#messages').textContent.includes('ordinary chat')"), "the app opens")
    b.js("showView('settings'); return 1")
    check(b.wait(f"{status}.includes('Not set up') && {shown}('#tgToken') && !{shown}('#tgOn')"), "Settings: not set up, with a field for the token", b.js(f"return {status}"))
    b.js("document.querySelector('#telegramGroup').scrollIntoView(); return 1")
    b.shot("1-setup")
    b.js(f"document.querySelector('#tgToken').value = 'nonsense'; return {tap}('#tgSave')")
    check(b.wait("document.querySelector('#tgMsg.error')?.textContent.includes(\"isn't a bot token\")") and b.js("return document.querySelector('#tgToken').value") == "", "a wrong token: said in words, and the field is emptied")
    b.js(f"document.querySelector('#tgToken').value = {json.dumps(KEY)}; return {tap}('#tgSave')")
    check(b.wait(f"{status}.includes('@her_test_bot is ready') && {shown}('#tgPair') && !{shown}('#tgToken')"), "the right one: her bot is ready to be paired", b.js(f"return {status}"))
    check(KEY not in b.js("return document.documentElement.outerHTML + JSON.stringify(localStorage)"), "the token stays nowhere in the app")
    b.js(f"return {tap}('#tgPair')")
    check(b.wait(f"{shown}('#tgOpen') && document.querySelector('#tgOpen').href.startsWith('https://t.me/her_test_bot?start=')"), "Pair gives a link to open Telegram with")
    b.shot("2-pair")
    telegram._save(owner=1, chat=1)
    telegram._live.update(state="connected")
    check(b.wait(f"{status}.includes('for your account only') && {shown}('#tgUnpair') && {shown}('#tgNotices') && !{shown}('#tgOpen')"), "once they pressed Start there, the page follows by itself", b.js(f"return {status}"))
    b.shot("3-connected")
    b.js(f"return {tap}('#tgNotices')")
    b.wait("!document.querySelector('#tgNotices').disabled")
    time.sleep(0.2)
    check(telegram._load()["notices"] is False and telegram._load()["enabled"], "the switch for notices")
    check(b.js("return document.documentElement.scrollWidth <= innerWidth"), "nothing sticks out of the screen")

    # A card that was asked for on Telegram, and the notification that leads to its conversation.
    cid = db.new_conversation("Telegram", "telegram")
    db.add_message(cid, "user", "save this for me", via="telegram")
    db.add_message(cid, "assistant", "The private answer.")
    asyncio.run(tools.run("make_attachment", {"name": "list.txt", "content": "eggs, milk and TOPAZ"}, cid, {"channel": "telegram"}))
    b.call("POST", "/url", {"url": f"{url}#chat={cid}"})
    b.js("location.reload(); return 1")
    check(b.wait("document.querySelector('#messages').textContent.includes('The private answer.')") and b.js("return location.hash") == "", "a notification opens the conversation it is about")
    card = b.wait("document.querySelector('#messages .pending-card')?.textContent")
    check(card and "Asked on Telegram" in card and "eggs, milk and TOPAZ" in card and "_via" not in card, "the card says that it came from there, and shows all of it", card)
    b.js("document.querySelector('#messages .pending-card').scrollIntoView({block: 'center'}); return 1")
    b.shot("4-card")
    b.js("const y = document.querySelector('#messages .pending-card .primary'); y.click(); y.click(); return 1")
    check(b.wait("document.querySelector('#messages').textContent.includes('Confirmed') && document.querySelector('#messages').textContent.includes('list.txt')"), "their tap makes the file, and it is there")
    b.call("POST", "/url", {"url": url})
    b.js("location.reload(); return 1")
    check(b.wait("document.querySelector('#messages').textContent.includes('ordinary chat')"), "without a link the app opens their own chat, not the one on Telegram")
    b.js("navigator.serviceWorker.dispatchEvent(new MessageEvent('message', {data: {open: '/#chat=%d'}})); return 1" % cid)
    check(b.wait("document.querySelector('#messages').textContent.includes('The private answer.')"), "a notification tapped while the app is open does the same")

    b.js("showView('settings'); return 1")
    b.wait(f"{shown}('#tgRemove')")
    b.js("const y = document.querySelector('#tgRemove'); y.click(); return 1")
    time.sleep(0.1)
    check(telegram.token(), "removing the bot asks twice")
    b.js("document.querySelector('#tgRemove').click(); return 1")
    check(b.wait(f"{status}.includes('Not set up')") and not telegram.token(), "and then it is gone")
finally:
    b.close()
    server.should_exit = True
    shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{results.count(True)}/{len(results)} passed")
sys.exit(1 if False in results else 0)
