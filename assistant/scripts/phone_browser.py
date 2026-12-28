"""A phone-sized headless browser for the page tests (test_*_page.py). Needs chromedriver. AGENTS_SHOTS=<folder> keeps pictures of the steps."""
import base64
import json
import os
import socket
import subprocess
import time
import urllib.request
from pathlib import Path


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
