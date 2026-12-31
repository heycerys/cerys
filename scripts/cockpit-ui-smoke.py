#!/usr/bin/env python3
"""Hermetic browser smoke for the built cockpit frontend.

Starts the demo gateway with a temporary entry-gate state and a synthetic
database or two, drives the packaged ``ui/dist`` over ChromeDriver, and
checks the real navigation/module assumptions: Home default, view-local rails,
masked data, the terminal's lifecycle and no external assets.

Requires ``chromium`` and ``chromedriver``.  When either is missing it prints a
skip and exits 0, so the local desktop gate stays green on minimal machines.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from shared import addons  # noqa: E402
PASSWORD = "cockpit-ui-smoke-only-6f3a"      # check_private: ok


def free_port() -> int:
    return free_ports(1)[0]


def free_ports(count: int) -> list[int]:
    holders = []
    try:
        for _ in range(count):
            sock = socket.socket()
            sock.bind(("127.0.0.1", 0))
            holders.append(sock)
        return [int(sock.getsockname()[1]) for sock in holders]
    finally:
        for sock in holders:
            sock.close()


def http_json(url: str, *, method: str = "GET", body: dict | None = None,
              timeout: float = 30.0):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    request = urllib.request.Request(
        url, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
        return json.loads(raw) if raw else {}


def wait_http(url: str, timeout: float = 15.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            http_json(url, timeout=2)
            return
        except urllib.error.HTTPError:
            return
        except Exception:
            time.sleep(0.1)
    raise RuntimeError(f"service did not answer: {url}")


class Driver:
    def __init__(self, port: int):
        self.base = f"http://127.0.0.1:{port}"
        wait_http(f"{self.base}/status")
        payload = {
            "capabilities": {"alwaysMatch": {
                "browserName": "chrome",
                "goog:chromeOptions": {"args": [
                    "--headless=new", "--no-sandbox", "--disable-gpu",
                    "--disable-dev-shm-usage", "--hide-scrollbars",
                    "--window-size=1440,900",
                ]},
            }},
        }
        self.session = http_json(f"{self.base}/session", method="POST",
                                 body=payload)["value"]["sessionId"]

    def call(self, method: str, path: str, body: dict | None = None):
        return http_json(f"{self.base}/session/{self.session}{path}",
                         method=method, body=body)

    def get(self, url: str) -> None:
        self.call("POST", "/url", {"url": url})

    def js(self, script: str):
        return self.call("POST", "/execute/sync",
                         {"script": script, "args": []})["value"]

    def element(self, css: str) -> str:
        value = self.call("POST", "/element",
                          {"using": "css selector", "value": css})["value"]
        return next(iter(value.values()))

    def click(self, css: str) -> None:
        self.call("POST", f"/element/{self.element(css)}/click", {})

    def type(self, css: str, text: str) -> None:
        element = self.element(css)
        self.call("POST", f"/element/{element}/value",
                  {"text": text, "value": list(text)})

    def send_file(self, css: str, path: str) -> None:
        element = self.element(css)
        self.call("POST", f"/element/{element}/value",
                  {"text": str(path), "value": [str(path)]})

    def wait(self, expression: str, timeout: float = 12.0) -> None:
        deadline = time.time() + timeout
        while time.time() < deadline:
            try:
                if self.js(f"return ({expression});"):
                    return
            except Exception:
                pass
            time.sleep(0.15)
        raise AssertionError(f"timed out waiting for: {expression}")

    def menu(self, css: str, index: int = 0) -> list[str]:
        """Right-click the element (a real contextmenu event) and return the shared menu's labels."""
        self.js("document.querySelector('.ctx-menu') && document.querySelector('.ctx-menu')"
                ".dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true})); true")
        self.wait("!document.querySelector('.ctx-menu')", 3)
        hit = self.js(
            f"const el=document.querySelectorAll({json.dumps(css)})[{index}]; if(!el) return false;"
            "const r=el.getBoundingClientRect();"
            "el.dispatchEvent(new MouseEvent('contextmenu', {bubbles: true, cancelable: true,"
            " clientX: r.left + Math.min(8, r.width / 2), clientY: r.top + Math.min(8, r.height / 2)}));"
            "return true;")
        if not hit:
            raise AssertionError(f"nothing to right-click: {css}")
        self.wait("!!document.querySelector('.ctx-menu')", 5)
        return self.js("return [...document.querySelectorAll('.ctx-menu .ctx-label')]"
                       ".map(x => x.textContent.trim())")

    def menu_pick(self, label: str) -> None:
        picked = self.js(
            "const b=[...document.querySelectorAll('.ctx-menu .ctx-item')]"
            f".find(x => x.querySelector('.ctx-label')?.textContent.trim() === {json.dumps(label)});"
            "if(!b) return false; b.click(); return true;")
        if not picked:
            raise AssertionError(f"no menu item: {label}")

    def menu_close(self) -> None:
        self.js("const m=document.querySelector('.ctx-menu'); if(m) m.dispatchEvent("
                "new KeyboardEvent('keydown', {key: 'Escape', bubbles: true})); true")
        self.wait("!document.querySelector('.ctx-menu')", 3)

    def click_tab(self, label: str) -> None:
        result = self.js(
            "const b=[...document.querySelectorAll('.tab')]"
            f".find(x=>x.textContent.trim()==={json.dumps(label)});"
            "if(!b) return false; b.click(); return true;")
        if not result:
            raise AssertionError(f"missing tab: {label}")

    def tap(self, css: str, words: str) -> None:
        """Clicks the button that says this, once it can be clicked: a click on a grey one is lost."""
        find = f"((all, words) => all.find(x=>x.textContent.trim()===words) || all.find(x=>x.textContent.includes(words)))([...document.querySelectorAll({json.dumps(css)})], {json.dumps(words)})"
        self.wait(f"{find}?.disabled === false", 15)
        self.js(f"{find}.click(); return true")

    def close(self) -> None:
        try:
            self.call("DELETE", "")
        except Exception:
            pass


def on_disk(path: Path, there) -> dict:
    """What this file says, once `there` is true of it: a save waits for the disk, and a busy one takes its time."""
    deadline = time.time() + 15
    while True:
        found = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        if there(found) or time.time() > deadline:
            return found
        time.sleep(0.1)


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print(f"ok: {message}")


def diagnose(work: Path) -> None:
    for name in ("gateway.log", "chromedriver.log"):
        path = work / name
        if not path.is_file():
            continue
        lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        if lines:
            print(f"--- {name} (tail) ---", file=sys.stderr)
            print("\n".join(lines[-12:]), file=sys.stderr)


DEPLOY = """#!/usr/bin/env bash
# Copies the site, and says what it did.
set -euo pipefail
WORK=$(mktemp -d "${TMPDIR:-/tmp}/site.XXXXXX")
FLAGS=(--archive --delete)

cleanup() {
  if [ -n "$WORK" ]; then
    rm -rf "$WORK"      # it is ours
  fi
}
trap cleanup EXIT

for page in "$@"; do
  cp "$page" "$WORK/$(basename "$page")" || exit 1
done
cat > "$WORK/note.txt" <<END
made on $(date), if you ask
END
rsync "${FLAGS[@]}" "$WORK/" site/ 2>&1 | tail -n 5
"""
GREET = """function greet --description 'Says hello'
    set -l name $argv[1]
    if not test -n "$name"
        set name (whoami)
    end
    for word in Hello $name
        echo -n "$word "
    end
end
"""


def main() -> int:
    if not shutil.which("chromedriver") or not (
            shutil.which("chromium") or shutil.which("chrome")
            or shutil.which("google-chrome")):
        print("cockpit-ui-smoke: skipped (chromium/chromedriver not installed)")
        return 0

    work = Path(tempfile.mkdtemp(prefix="cerys-ui-smoke-"))
    gateway = driver_proc = run = None
    gateway_log = driver_log = None
    driver = None
    try:
        (work / "state").mkdir()
        # In memory, as on a real computer (/run/user): the login is marked as in use with every request, and each time that waits for the disk.
        memory = Path("/dev/shm")
        run = Path(tempfile.mkdtemp(prefix="cerys-ui-run-", dir=memory if os.access(memory, os.W_OK) else work))
        editor = work / "editor"
        (editor / "src").mkdir(parents=True)
        (editor / "README.md").write_text("# smoke\n", encoding="utf-8")
        (editor / "src" / "main.py").write_text("print('smoke')\n", encoding="utf-8")
        (editor / "src" / "deploy.sh").write_text(DEPLOY, encoding="utf-8")
        (editor / "src" / "greet.fish").write_text(GREET, encoding="utf-8")
        (editor / "src" / "tool").write_text("#!/usr/bin/env bash\necho hi\n", encoding="utf-8")
        (editor / "long.txt").write_text(
            "\n".join(f"line {index}" for index in range(1, 240)) + "\n",
            encoding="utf-8")
        (editor / "src" / "settings.toml").write_text('# a note\n[tool.demo]\nname = "one"\nsize = 5\nfast = true\n', encoding="utf-8")
        (editor / "src" / "release.yaml").write_text("# steps\nname: release\nretries: 3\nfast: true\nsteps:\n  - run: |\n      echo hi\n", encoding="utf-8")
        (editor / "src" / "guide.md").write_text('<p align="center"><b>A guide</b></p>\n\n# Title\n\nSome **bold** words, `code` and [a page](https://example.com/x).\n\n- one\n- [x] done\n\n'
                                                 '```sh\nif true; then echo hi; fi\n```\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n' + "long words that go on " * 30 + "\n", encoding="utf-8")
        (editor / "src" / "table.csv").write_text('name,size\n"one, two",3\n', encoding="utf-8")
        (work / "attach.txt").write_text("attached smoke text\n", encoding="utf-8")
        # Before the lines below: an add-on's tests package may point XDG_STATE_HOME at a folder of its own.
        extra = addons.each("smoke")
        for _row, module in extra:
            module.prepare(work)
        os.environ["XDG_STATE_HOME"] = str(work / "state")
        os.environ["XDG_RUNTIME_DIR"] = str(run)
        os.environ["CERYS_APP_EDITOR_ROOT"] = str(editor)
        os.environ["CERYS_APP_DEMO_SLOW"] = "1"         # the demo's Ollama model reads slowly, so it comes with the question about light mode

        from shared.auth.entry_gate import EntryGate

        gate = EntryGate()
        if not gate.has_credential():
            gate.enrol("owner", PASSWORD)

        port, driver_port = free_ports(2)
        gateway_log = open(work / "gateway.log", "wb")
        driver_log = open(work / "chromedriver.log", "wb")
        gateway = subprocess.Popen(
            [sys.executable, str(ROOT / "apps" / "cockpit" / "gateway.py"),
             "--demo", "--no-open", "--quiet", "--port", str(port)],
            cwd=ROOT, env=os.environ.copy(),
            stdout=gateway_log, stderr=subprocess.STDOUT,
        )
        driver_proc = subprocess.Popen(
            ["chromedriver", f"--port={driver_port}"],
            stdout=driver_log, stderr=subprocess.STDOUT,
        )
        driver = Driver(driver_port)
        driver.get(f"http://127.0.0.1:{port}/")
        driver.wait("!!document.querySelector('#password')")
        driver.type("#password", PASSWORD)
        driver.click("button[type=submit]")
        driver.wait("!!document.querySelector('.tab')")

        check(driver.js("return document.querySelector('.tab[aria-selected=\"true\"]')"
                        "?.textContent.trim()") == "Home",
              "Home is the default after login")
        check(not driver.js("return !!document.querySelector('.rail')"),
              "Home has no left rail")
        check(driver.js("return getComputedStyle(document.querySelector"
                        "('.workspace')).gridTemplateColumns").count("px") == 1,
              "Home uses the full workspace width")
        items = driver.menu(".home")
        check("Ask Cerys" in items and "Command palette…" in items and "Lock Cerys Desktop" in items,
              "Home right-click shows its actions and Cerys Desktop's")
        driver.menu_close()
        labels = driver.js("return [...document.querySelectorAll('.tab')]"
                           ".map(b=>b.textContent.trim())")
        check(labels == ["Home", "Brain", "Think Tank", "Model", "Planner", "Agents", "Editor", "Repl", *(row["label"] for row in addons.found())],
              f"top tabs: {labels}")

        driver.click_tab("Model")
        driver.wait("!!document.querySelector('.model-view')")
        model_sections = driver.js("return [...document.querySelectorAll('.model-view .sect-nav .sect-tab')]"
                                   ".map(b=>b.textContent.trim())")
        check(model_sections == ["Overview", "Her models", "Serving", "Requests", "Engine", "Hardware", "Logs", "Connection"],
              f"Model sections: {model_sections}")
        check(driver.js("return !!document.querySelector('.rail')"), "Model has its own rail")
        check(not driver.js("return !!document.querySelector('.context')"),
              "Model has no generic ContextRail")
        driver.wait("!!document.querySelector('.model-state-card')", 12)
        clicked_freeze = driver.js(
            "const b=[...document.querySelectorAll('.model-view .head-actions button')]"
            ".find(x=>x.textContent.trim()==='Freeze'); if(!b) return false; b.click(); return true;")
        check(clicked_freeze, "Model shows a Freeze toggle")
        driver.wait("(document.querySelector('.model-view .head-actions')?.innerText || '').includes('Resume')", 5)
        check(True, "Freeze pauses snapshots and shows Resume")
        driver.js(
            "const b=[...document.querySelectorAll('.model-view .head-actions button')]"
            ".find(x=>x.textContent.trim()==='Resume'); if(b) b.click(); true")
        driver.wait("(document.querySelector('.model-view .head-actions')?.innerText || '').includes('Freeze')", 5)
        driver.js(
            "const b=[...document.querySelectorAll('.model-view .sect-nav .sect-tab')]"
            ".find(x=>x.textContent.trim()==='Connection'); if(b) b.click(); true")
        driver.wait("(document.querySelector('.model-view')?.innerText || '').toLowerCase()"
                    ".includes('write-only')", 5)
        check("loopback" in driver.js("return document.querySelector('.model-view').innerText"),
              "Model Connection explains its local read-only scope")
        driver.js(
            "const b=[...document.querySelectorAll('.model-view .sect-nav .sect-tab')]"
            ".find(x=>x.textContent.trim()==='Overview'); if(b) b.click(); true")
        driver.wait("!!document.querySelector('.model-tiles')", 5)

        # Planner: make an event and a note, and check what lands on disk.
        planner_root = work / "state" / "cerys-desktop" / "planner"
        driver.click_tab("Planner")
        driver.wait("document.querySelectorAll('.cal-day').length === 42")
        check(driver.js("return !!document.querySelector('.rail') && !document.querySelector('.context')"),
              "Planner has its own rail and no generic ContextRail")
        driver.js("[...document.querySelectorAll('.cal-bar button')]"
                  ".find(b=>b.textContent.trim()==='New event').click(); true")
        driver.wait("!!document.querySelector('.event-title')", 5)
        driver.type(".event-title", "Smoke standup")
        driver.js("const s=document.querySelector('select[aria-label=\"Reminder\"]'); s.value='10 minutes';"
                  "s.dispatchEvent(new Event('change', {bubbles: true})); true")
        if shot := os.environ.get("CERYS_APP_SMOKE_SHOT"):
            Path(shot).with_suffix(".event.png").write_bytes(
                base64.b64decode(driver.call("GET", "/screenshot")["value"]))
        driver.click(".event-dialog button[type=submit]")
        driver.wait("!document.querySelector('.event-dialog') && [...document.querySelectorAll"
                    "('.cal-event')].some(b=>b.textContent.includes('Smoke standup'))", 5)
        driver.wait("(document.querySelector('.rail')?.innerText || '').includes('Smoke standup')", 5)
        check(True, "a new event shows in the month and in the rail")
        check(any('"remind": "10 minutes"' in p.read_text(encoding="utf-8")
                  for p in (planner_root / "calendar").glob("*.json")), "its reminder is saved with it")
        # Never clicked here: the switch installs a real timer.
        check(not (shutil.which("systemctl") and shutil.which("notify-send")) or driver.js("return !!document.querySelector('.rail .reminders input')"),
              "the rail has the reminder switch")
        items = driver.menu(".cal-event")
        check("Edit…" in items and "Delete…" in items, f"event right-click: {items}")
        driver.menu_close()
        driver.js("[...document.querySelectorAll('.planner-view .sect-tab')]"
                  ".find(b=>b.textContent.trim()==='Notes').click(); true")
        driver.wait("!!document.querySelector('.list-bar button')", 5)
        driver.click(".list-bar button")
        driver.wait("!!document.querySelector('.note .title')", 5)
        driver.type(".note .title", "Smoke note")
        driver.type(".note textarea", "**bold** <img src=x onerror=alert(1)>")
        driver.wait("(document.querySelector('.note .status')?.innerText || '').startsWith('Saved')"
                    " && document.querySelectorAll('.notes .row').length === 1", 5)
        driver.js("[...document.querySelectorAll('.note-bar button')]"
                  ".find(b=>b.textContent.trim()==='Preview').click(); true")
        driver.wait("document.querySelector('.note .page strong')?.textContent === 'bold'", 5)
        check(not driver.js("return !!document.querySelector('.note .page img')"),
              "the note preview renders Markdown and escapes HTML")
        driver.js("[...document.querySelectorAll('.note-bar button')]"
                  ".find(b=>b.textContent.trim()==='Edit').click(); true")
        driver.wait("!!document.querySelector('.note textarea')", 5)
        driver.type(".note textarea", " last words")
        driver.click_tab("Model")               # leave before the autosave timer fires
        driver.wait("!!document.querySelector('.model-view')")
        deadline, saved = time.time() + 10, []  # a save waits for the disk, and a busy one takes its time
        while time.time() < deadline and not any(text.endswith("last words") for text in saved):
            time.sleep(0.1)
            saved = [p.read_text(encoding="utf-8") for p in (planner_root / "notes").glob("*.md")]
        time.sleep(0.4)                         # a second copy would come right after it
        saved = [p.read_text(encoding="utf-8") for p in (planner_root / "notes").glob("*.md")]
        check(len(saved) == 1 and saved[0].endswith("last words"),
              f"leaving the tab saves the last keystrokes, once ({[text[-60:] for text in saved]})")
        modes = {oct(p.stat().st_mode & 0o777) for p in planner_root.rglob("*") if p.is_file()}
        check(modes == {"0o600"}, f"Planner files are owner-only: {modes}")

        # Scheduled tasks, on the demo's made-up brain: nothing is ever run.
        def task(name: str) -> str:
            return ("[...document.querySelectorAll('.tasks .task')].find(t => t.querySelector('strong').textContent === " + json.dumps(name) + ")")

        def task_button(name: str, label: str) -> None:
            driver.js(f"[...{task(name)}.querySelectorAll('button')].find(b => b.textContent.trim() === {json.dumps(label)}).click(); true")

        def picture(name: str) -> None:
            if folder := os.environ.get("CERYS_APP_SETTINGS_SHOTS"):
                time.sleep(0.2)
                Path(folder, f"{name}.png").write_bytes(base64.b64decode(driver.call("GET", "/screenshot")["value"]))
        driver.click_tab("Planner")
        driver.js("[...document.querySelectorAll('.planner-view .sect-tab')].find(b=>b.textContent.trim()==='Tasks').click(); true")
        driver.wait("document.querySelectorAll('.tasks .task').length === 2", 5)
        check("nothing runs by itself" in driver.js("return document.querySelector('.tasks .tasks-bar').innerText"), "tasks start switched off, and it says so")
        check(driver.js("return document.querySelector('.tasks .tasks-bar').getBoundingClientRect().height") >= 24, "the switch can be seen")
        driver.click("#tasks-on")
        driver.wait("document.querySelector('.tasks .tasks-bar').innerText.includes('2 on')", 5)
        driver.wait(task("Back up my notes") + ".innerText.includes('Next: tomorrow')", 5)
        check(True, "the master switch turns them on, and each says when it is next")
        driver.js("[...document.querySelectorAll('.tasks .tasks-bar button')].find(b=>b.textContent.trim()==='New task').click(); true")
        driver.wait("!!document.querySelector('.task-dialog')", 5)
        driver.click(".task-dialog button[type=submit]")
        driver.wait("document.querySelector('.task-dialog .review-note')?.innerText.includes('name')", 5)
        driver.type(".task-name", "Tidy up")
        driver.type(".task-dialog .command", "rm -f ~/tmp/old.log")
        picture("task-dialog")
        driver.click(".task-dialog button[type=submit]")
        driver.wait("!document.querySelector('.task-dialog') && !!" + task("Tidy up"), 5)
        text = driver.js(f"return {task('Tidy up')}.innerText")
        check("Waits for your approval" in text and "delete files (rm)" in text and "Run now" not in text, f"one that deletes waits for a second yes: {text!r}")
        picture("tasks")
        task_button("Tidy up", "Approve and switch on")
        driver.wait(task("Tidy up") + ".innerText.includes('Next:')", 5)
        task_button("Tidy up", "Run now")
        driver.wait(task("Tidy up") + ".querySelector('.runs pre')?.textContent.includes('nothing was run')", 5)
        check(True, "approved, it can run, and its result opens")
        task_button("Morning brief", "Pause")
        driver.wait(task("Morning brief") + ".innerText.includes('Paused')", 5)
        task_button("Morning brief", "Edit")
        driver.wait("document.querySelector('.task-dialog .prompt')?.value.includes('good question')", 5)
        driver.js("[...document.querySelectorAll('.task-dialog button')].find(b=>b.textContent.trim()==='Cancel').click(); true")
        driver.wait("!document.querySelector('.task-dialog')", 5)
        ident = driver.js(f"return {task('Tidy up')}.dataset.task")
        check("Delete…" in driver.menu(f"[data-task='{ident}']"), "a task has a menu")
        driver.js("window.confirm = () => true; true")
        driver.menu_pick("Delete…")
        driver.wait("document.querySelectorAll('.tasks .task').length === 2", 5)
        check(True, "a task can be deleted")
        driver.js("[...document.querySelectorAll('.planner-view .sect-tab')].find(b=>b.textContent.trim()==='Calendar').click(); true")
        driver.wait("document.querySelectorAll('.cal-day').length === 42", 5)

        driver.click_tab("Brain")
        driver.wait("!!document.querySelector('.brain-canvas')")
        check(not driver.js("return !!document.querySelector('.rail')"),
              "Brain has no left rail")
        check(driver.js("return getComputedStyle(document.querySelector"
                        "('.workspace')).gridTemplateColumns").count("px") == 1,
              "Brain uses the full workspace width")
        driver.wait("document.querySelectorAll('.voice-pick option').length > 1", 10)
        check("Heart (American female)" in driver.js(
            "return document.querySelector('.voice-pick').innerText"),
              "Brain lists her voices like the phone")
        check(driver.js("return document.querySelector('.brain-caption').innerText")
              == "Tap to talk with Cerys", "Brain shows the one voice button")
        driver.click(".brain-orb")
        driver.wait("[...document.querySelectorAll('.chip')]"
                    ".some(c => c.textContent.includes('mic live'))", 10)
        check(True, "voice mode shows mic live in the top bar")
        # her keywords while you talk: the demo says a sentence about the galaxy, then one about Lisbon
        driver.wait("document.querySelector('.brain')?.dataset.form === 'galaxy'", 15)
        check(True, "in voice mode her brain forms what she says (a shape word brings the shape)")
        driver.wait("document.querySelector('.brain')?.dataset.form === 'brain'", 15)
        check(True, "between her sentences it comes home while you talk")
        driver.wait("document.querySelector('.brain')?.dataset.form === 'word'", 15)
        check(True, "other keywords are spelled")
        driver.wait("!!document.querySelector('.brain-pill.end')", 5)
        driver.click(".brain-pill.end")
        driver.wait("![...document.querySelectorAll('.chip')]"
                    ".some(c => c.textContent.includes('mic live'))", 10)
        check(True, "End turns voice mode (and the mic) off")
        driver.wait("document.querySelector('.brain')?.dataset.form === 'brain'", 8)
        check(True, "the conversation is over: she goes home")

        # her shapes: the Form panel, a word, the right-click menu, home again
        driver.click(".form-pick")
        driver.wait("!!document.querySelector('.forms-panel')")
        check(driver.js("return document.querySelectorAll('.forms-panel .form-chip[data-form]').length") >= 15,
              "the Form panel offers her shapes")
        driver.click(".forms-panel .form-chip[data-form='galaxy']")
        driver.wait("document.querySelector('.brain')?.dataset.form === 'galaxy'")
        check(True, "Brain becomes a galaxy")
        driver.type(".forms-word input", "HI")
        driver.click(".forms-word button[type=submit]")
        driver.wait("document.querySelector('.brain')?.dataset.form === 'word'")
        check(not driver.js("return !!document.querySelector('.forms-panel')"), "she spells a word")
        items = driver.menu(".brain-canvas")
        check("Back to her brain" in items and any(i.startswith("Become · ") for i in items)
              and "Open the sketchboard" in items and "Talk to Cerys (voice mode)" in items,
              f"Brain right-click: voice, shapes, board ({items})")
        check("Form her keywords while you talk" in items and "Talking over her interrupts her" in items,
              f"Brain right-click: her keywords and voice interrupt switches ({items})")
        driver.menu_pick("Back to her brain")
        driver.wait("document.querySelector('.brain')?.dataset.form === 'brain'")
        check(True, "she comes home to her brain")
        driver.wait("!document.querySelector('.ctx-menu')", 3)

        # the sketchboard: write, draw, saved owner-only, Send, her answer on the board
        # The saved one is held back here until something is written: that has to stay, and so has what was there.
        driver.js("window.realFetch = window.fetch; window.saved = window.fetch('/api/command', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({type: 'brain_board_save', text: 'from before'})}).then(() => { window.boardSaved = true; });"
                  " window.fetch = async (u, o) => { const r = await window.realFetch(u, o); if (String(o?.body || '').includes('\"brain_board\"') && !window.letIn) await new Promise((done) => { (window.held ??= []).push(done); }); return r; }; return true")
        driver.wait("window.boardSaved === true", 10)
        driver.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'b', bubbles: true})); true")
        driver.wait("!!document.querySelector('.board:not(.hidden) .board-canvas')", 5)
        check(True, "B opens the sketchboard")
        glass = driver.js("const s=getComputedStyle(document.querySelector('.board'));"
                          "return [s.backgroundColor, s.backdropFilter || s.webkitBackdropFilter || ''];")
        alpha = float(glass[0].rsplit(",", 1)[-1].strip(" )")) if glass[0].startswith("rgba") else 1.0
        check(alpha < 0.8 and "blur" in glass[1], f"the board is semi-translucent glass ({glass})")
        driver.type(".board-text", "smoke: a triangle")
        driver.wait("window.held?.length > 0", 10)
        check(driver.js("return document.querySelector('.board-text').value") == "smoke: a triangle", "the board can be written on before the saved one is there")
        driver.js("window.letIn = true; window.held.forEach((done) => done()); return true")
        driver.wait("document.querySelector('.board-text').value.startsWith('from before')", 10)
        driver.js(
            "const c=document.querySelector('.board-canvas'); const r=c.getBoundingClientRect();"
            "const ev=(t,x,y)=>c.dispatchEvent(new PointerEvent(t,{bubbles:true,button:0,pointerId:7,"
            "clientX:r.left+x*r.width,clientY:r.top+y*r.height}));"
            "ev('pointerdown',.2,.8); ev('pointermove',.5,.2); ev('pointermove',.8,.8); ev('pointermove',.2,.8);"
            "ev('pointerup',.2,.8); return true;")
        board_file = work / "state" / "cerys-desktop" / "brain-board.json"
        saved = on_disk(board_file, lambda b: "triangle" in b.get("text", "") and b.get("strokes"))
        check(board_file.exists() and (board_file.stat().st_mode & 0o777) == 0o600
              and (board_file.parent.stat().st_mode & 0o777) == 0o700,
              "the board is saved owner-only (0600 in 0700)")
        check(saved["text"] == "from before\nsmoke: a triangle" and len(saved["strokes"]) == 1
              and len(saved["strokes"][0]["p"]) >= 4, f"the board keeps the text and the drawing, also what came before it was read ({saved.get('text')!r}, {len(saved.get('strokes') or [])} strokes)")
        driver.js("window.fetch = window.realFetch; return true")
        # Her answer may be here before the app has finished sending: it must not be written over by the board from before it.
        driver.js("window.realFetch = window.fetch; window.fetch = async (u, o) => { const r = await window.realFetch(u, o);"
                  " if (String(o?.body || '').includes('brain_board_send')) await new Promise((done) => setTimeout(done, 2500)); return r; }; return true")
        driver.click(".board-send")
        driver.wait("(document.querySelector('.board-reply')?.innerText || '').includes('Nice sketch')", 20)
        time.sleep(2.7)
        check(driver.js("window.fetch = window.realFetch; return document.querySelector('.board-reply')?.innerText || ''").find("Nice sketch") >= 0,
              "a quick answer stays on the board")
        reply = driver.js("return document.querySelector('.board-reply').innerText")
        check("chuckle" not in reply, "her answer is written on the board, without voice cues")
        driver.click(".form-pick")
        driver.wait("!!document.querySelector('.forms-panel .form-chip[data-form=sketch]:not(:disabled)')", 5)
        driver.click(".forms-panel .form-chip[data-form='sketch']")
        driver.wait("document.querySelector('.brain')?.dataset.form === 'sketch'")
        check(True, "she takes the shape of the sketch")
        driver.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true})); true")
        driver.wait("!document.querySelector('.forms-panel')", 3)
        driver.click(".board-head button[aria-label='Collapse the sketchboard']")
        driver.wait("!!document.querySelector('.board.collapsed')")
        check(not driver.js("return !!document.querySelector('.board .board-canvas')"), "the board collapses to its title")
        driver.click(".board-head button[aria-label='Close the sketchboard']")
        driver.wait("!document.querySelector('.board:not(.hidden)')")
        check(True, "the board closes")

        def shot(name: str) -> None:
            if name.startswith("setup"):
                driver.js("document.querySelector('.setup-card')?.scrollIntoView({block: 'end'}); true")
            if folder := os.environ.get("CERYS_APP_SETTINGS_SHOTS"):
                Path(folder, f"{name}.png").write_bytes(base64.b64decode(driver.call("GET", "/screenshot")["value"]))

        driver.click_tab("Think Tank")
        driver.wait("!!document.querySelector('.tt-view')")
        # Ask is its first page: a question, the searches that need a yes, the answer.
        driver.wait("!!document.querySelector('.ask textarea')", 10)
        driver.js("const t=document.querySelector('.ask textarea'); t.value='How do I come out of this with my landlord?'; t.dispatchEvent(new Event('input',{bubbles:true})); true")
        shot("thinktank-ask")
        driver.js("setTimeout(()=>document.querySelector('.ask .btn.primary').click(),50); true")
        driver.wait("!!document.querySelector('.ask-search')", 10)
        rows = driver.js("return [...document.querySelectorAll('.ask-row')].map(r=>[r.querySelector('.input').value, r.querySelector('[type=checkbox]').checked, r.innerText])")
        check([r[1] for r in rows] == [True, False] and "personal?" in rows[1][2], "a search that looks personal is marked and not ticked")
        check("Send this one" in driver.js("return document.querySelector('.ask-search').innerText"), "nothing is searched before the owner has seen the words")
        shot("thinktank-search")
        driver.js("setTimeout(()=>document.querySelector('.ask-search .btn.primary').click(),50); true")
        driver.wait("!!document.querySelector('.ask-answer')", 15)
        text = driver.js("return document.querySelector('.tt-view').textContent")
        check("What it would do" in text and "Let the council debate these" in text and "how tenants document ignored repairs" in driver.js("return document.querySelector('.ask-answer').textContent"),
              "the answer opens by itself and says which searches were sent")
        check("Changed the game" in text or "Biggest risk" in text or "Steps" in text, "an answer shows its steps and risk")
        shot("thinktank-answer")
        driver.js("[...document.querySelectorAll('.tt-view .sect-tab')].find(b=>b.textContent.startsWith('Research')).click(); true")
        driver.wait("!!document.querySelector('.tt-industry')", 10)
        items = driver.menu(".tt-view .view-head")
        check("Go to" in items and "Refresh" in items, "Think Tank right-click shows its actions")
        driver.menu_close()
        check(driver.js("return !!document.querySelector('.rail')"), "Think Tank has its own rail")
        tt_rail = driver.js("return document.querySelector('.rail').innerText")
        check("THINK TANK" in tt_rail and "Ideas" in tt_rail and "Council" in tt_rail and "RECENT RUNS" in tt_rail,
              "Think Tank's rail lists its sections and recent runs")
        check("Cerys's brain" in tt_rail, "Think Tank runs on Cerys's brain by default")
        sections = driver.js("return [...document.querySelectorAll('.sect-nav .sect-tab')]"
                             ".map(b=>b.firstChild.textContent.trim())")
        check(sections == ["Ask", "Research", "Runs", "Ideas", "Signals", "Predictions", "Council", "Settings"],
              f"Think Tank sections: {sections}")
        driver.js("const i=document.querySelector('.tt-industry');"
                  "const set=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;"
                  "set.call(i,'smoke farming'); i.dispatchEvent(new Event('input',{bubbles:true}));")
        driver.click(".tt-start .btn.primary")
        driver.wait("!!document.querySelector('.tt-stage.active')", 10)
        check(True, "a run shows its live steps")
        driver.wait("[...document.querySelectorAll('.tt-live .chip')]"
                    ".some(c => c.textContent.trim() === 'completed')", 20)
        check(True, "the demo run finishes")
        # A source's title is as long as somebody wrote it. It has to stay inside its card.
        section = "[...document.querySelectorAll('.tt-view .sect-tab')].find(b=>b.firstChild.textContent.trim()==='%s').click(); true"
        long_title = "G4 · " + "The EU's AI Act Delay Is Not the Reprieve Developers Think It Is, and What to Do Before Enforcement Begins " * 2 + "https://example.org/" + "a" * 90
        inside = ("const c=document.querySelector('%s'), box=c.closest('.card, .tt-live').getBoundingClientRect(); c.textContent=arguments_title;"
                  "const r=c.getBoundingClientRect(); return r.right <= box.right && c.scrollWidth <= c.clientWidth + 1 && r.height > 30;")
        check(driver.js(inside.replace("arguments_title", json.dumps(long_title)) % ".tt-summary .chip"), "a long idea's title stays in the run's card")
        driver.js(section % "Predictions")
        driver.wait("!!document.querySelector('.tt-pred .chips .chip')", 10)
        check(driver.js(inside.replace("arguments_title", json.dumps(long_title)) % ".tt-pred .chips .chip"), "a prediction's long source stays in its card")
        shot("thinktank-predictions")
        driver.js(section % "Research")
        driver.wait("!!document.querySelector('.tt-live .btn')", 10)
        driver.click(".tt-live .btn")
        driver.wait("!!document.querySelector('.tt-idea')", 10)
        check(driver.js("return document.querySelector('.section-head h2').innerText") == "smoke farming",
              "the finished run opens with its ideas")
        check(driver.js("return !!document.querySelector('.tt-idea .tt-scores')"),
              "the top idea opens with its scores")
        check(driver.js("return document.querySelectorAll('.tt-idea a[href]').length") == 0,
              "web addresses are never links")
        driver.click(".tt-idea .tt-star:nth-child(4)")
        driver.click(".tt-idea .tt-feedback .btn")
        driver.wait("!!document.querySelector('.tt-fb-stars')", 5)
        check(True, "feedback saves")
        # Delete: right-click an idea → Delete idea… → confirm → it's gone
        ideas_before = driver.js("return document.querySelectorAll('.tt-idea').length")
        items = driver.menu(".tt-idea")
        check("Delete idea…" in items, f"an idea can be deleted from its menu ({items})")
        driver.js("window.__confirms=[]; window.confirm=(m)=>{window.__confirms.push(m); return true;}; true")
        driver.menu_pick("Delete idea…")
        driver.wait(f"document.querySelectorAll('.tt-idea').length === {ideas_before - 1}", 8)
        check("can't be undone" in driver.js("return window.__confirms[0] || ''"),
              "Delete asks first and says it can't be undone")
        rail_runs = driver.js("return document.querySelectorAll('.rail .rail-case').length")
        items = driver.menu(".rail .rail-case")
        check("Delete run…" in items, f"a run can be deleted from the rail ({items})")
        driver.menu_pick("Delete run…")
        driver.wait(f"document.querySelectorAll('.rail .rail-case').length === {rail_runs - 1}", 8)
        check(True, "deleting a run takes it out of the rail")
        driver.js("const b=[...document.querySelectorAll('.sect-nav .sect-tab')]"
                  ".find(x=>x.textContent.includes('Settings')); b.click();")
        driver.wait("!!document.querySelector('.tt-seg')", 10)
        check(driver.js("return [...document.querySelectorAll('.tt-seg .sect-tab')].map(b=>b.textContent.trim())")
              == ["Cerys's brain", "Local Ollama", "OpenAI-compatible API"], "Settings offers her brain first")
        check(driver.js("return document.querySelector('.tt-seg .sect-tab.active').textContent.trim()")
              == "Cerys's brain", "and it is the one chosen")

        # The Council: full page inside Think Tank, seats with shapes, convene from an idea card and a motion,
        # gavel, the floor, resume, adjourn to a verdict, past transcript, settings.
        driver.js("const b=[...document.querySelectorAll('.sect-nav .sect-tab')]"
                  ".find(x=>x.textContent.includes('Runs')); b.click();")
        driver.wait("!!document.querySelector('.tt-view .table-wrap tbody tr')", 10)
        driver.click(".tt-view .table-wrap tbody tr")
        driver.wait("!!document.querySelector('.tt-idea')", 10)
        check(driver.js("return document.querySelectorAll('.tt-council-convene').length")
              >= driver.js("return document.querySelectorAll('.tt-idea').length"),
              "every idea card has a Convene the council button")
        driver.click(".tt-council-convene")
        driver.wait("!!document.querySelector('.cv-chamber')", 10)
        check(driver.js("return document.querySelector('.sect-tab.active')?.textContent.includes('Council')"),
              "Convene the council opens the Council page")
        driver.wait("!!document.querySelector('.cv-line')", 10)
        check(driver.js("return document.querySelectorAll('.cv-chamber .cv-seat .seat-shape canvas').length") == 3,
              "the chamber seats three councillors with their shapes")
        driver.tap(".cv-chamber .cv-controls .btn", "Stop")
        driver.wait("!!document.querySelector('.cv-chamber.ended')", 10)
        check("No verdict" in driver.js("return document.querySelector('.cv-chamber').innerText"),
              "Stop ends the council without a verdict")
        driver.tap(".cv-chamber .cv-controls .btn", "New council")
        driver.wait("!!document.querySelector('.cv-convene')", 5)
        check(driver.js("return document.querySelectorAll('.cv-convene ~ .scan-card .cv-seat').length") == 3,
              "the Council page shows its seats before convening")
        driver.js("const t=document.querySelector('.cv-convene textarea');"
                  "const set=Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set;"
                  "set.call(t,'Build a tool library for the street');"
                  "t.dispatchEvent(new Event('input',{bubbles:true})); return true;")
        driver.tap(".cv-convene .scan-actions .btn", "Convene")
        driver.wait("!!document.querySelector('.cv-chamber')", 10)
        driver.wait("!!document.querySelector('.cv-line')", 10)
        driver.tap(".cv-chamber .cv-controls .btn", "Gavel")
        driver.wait("!!document.querySelector('.cv-floor')", 5)
        check("paused" in driver.js("return document.querySelector('.cv-chamber').innerText"),
              "the gavel pauses the chamber and hands over the floor")
        driver.js("const t=document.querySelector('.cv-floor textarea');"
                  "const set=Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set;"
                  "set.call(t,'Keep it under two weeks');"
                  "t.dispatchEvent(new Event('input',{bubbles:true})); return true;")
        driver.wait("document.querySelector('.cv-floor .btn.primary')?.disabled === false", 5)
        driver.js("const b=document.querySelector('.cv-floor .btn.primary'); if(b){b.click(); return true;} return false;")
        driver.wait("!!document.querySelector('.cv-line.owner')", 5)
        check("Keep it under two weeks" in driver.js("return document.querySelector('.cv-line.owner').innerText"),
              "the owner can speak to the council")
        # The line can be here before the answer to the command is, and until then the buttons are off: a click would be lost.
        driver.wait("[...document.querySelectorAll('.cv-floor .cv-controls .btn')]"
                    ".find(x=>x.textContent.includes('Resume'))?.disabled === false", 5)
        driver.tap(".cv-floor .cv-controls .btn", "Resume")
        driver.wait("!document.querySelector('.cv-floor')", 5)
        driver.tap(".cv-chamber .cv-controls .btn", "Adjourn")
        driver.wait("!!document.querySelector('.cv-verdict')", 15)
        check("Adopt with changes" in driver.js("return document.querySelector('.cv-verdict').innerText"),
              "adjourn goes straight to the Scribe's verdict")
        driver.wait("!!document.querySelector('.cv-chamber.ended')", 5)
        driver.wait("document.querySelectorAll('.cv-root .table-wrap tbody tr').length >= 2", 10)
        items = driver.menu(".cv-root .table-wrap tbody tr")
        check("Delete council…" in items and "Download Markdown" in items,
              f"a past council's right-click offers its actions ({items})")
        driver.menu_close()
        driver.click(".cv-root .table-wrap tbody tr")
        driver.wait("!!document.querySelector('.cv-detail')", 10)
        check(driver.js("return document.querySelectorAll('.cv-detail .cv-line').length") > 0
              and "Download Markdown" in driver.js("return document.querySelector('.cv-detail').innerText"),
              "a past council opens its full transcript")
        driver.tap(".cv-detail .section-head .btn", "Council")
        driver.wait("!document.querySelector('.cv-detail')", 5)
        driver.js("document.querySelector('.cv-settings summary').click(); true")
        driver.wait("document.querySelectorAll('.cv-seat-setting').length === 4", 5)
        driver.js("const row=document.querySelectorAll('.cv-seat-setting')[1];"
                  "const sel=row.querySelector('select'); sel.value='api';"
                  "sel.dispatchEvent(new Event('change',{bubbles:true})); return true;")
        driver.wait("document.querySelectorAll('.cv-seat-setting')[1].querySelectorAll('input').length === 2", 5)
        driver.js("const row=document.querySelectorAll('.cv-seat-setting')[1];"
                  "const inp=[...row.querySelectorAll('input')].find(x=>x.type!=='number');"
                  "const set=Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set;"
                  "set.call(inp,'critic-model'); inp.dispatchEvent(new Event('input',{bubbles:true})); return true;")
        driver.tap(".cv-settings-actions .btn", "Save council settings")
        driver.wait("(document.querySelector('.cv-settings')?.innerText || '').includes('Saved. New councils use these settings.')", 10)
        check(True, "council settings save a model per seat")
        driver.tap(".cv-chamber .cv-controls .btn", "New council")
        driver.wait("!!document.querySelector('.cv-convene')", 5)
        check("api/critic-model" in driver.js("return document.querySelector('.cv-convene ~ .scan-card').innerText"),
              "the seat roster shows the seat's own route")

        driver.click_tab("Repl")
        driver.wait("!!document.querySelector('.rail')")
        cerys_rail = driver.js("return document.querySelector('.rail').innerText")
        check("CONVERSATION" in cerys_rail and "SESSION" in cerys_rail,
              "Repl rail shows session and conversation")

        for row, module in extra:
            module.drive(driver, check)
            check(True, f"the add-on {row['label']} works in the window")

        driver.click_tab("Editor")
        driver.wait("!!document.querySelector('.editor-shell')")
        check(True, "Editor opens the native editor")
        check(not driver.js("return !!document.querySelector('.editor-tui-head')"),
              "Editor has no TUI toggle")
        driver.wait("!!document.querySelector('.editor-tree .tree-row')")
        opened = driver.js(
            "const b=[...document.querySelectorAll('.editor-tree .tree-row')]"
            ".find(x=>x.querySelector('.tree-name')?.textContent.trim()==='long.txt');"
            "if(b){b.click(); return true;} return false;")
        check(opened, "Editor tree opens a file")
        driver.wait("!!document.querySelector('.cm-editor')", 10)
        items = driver.menu(".editor-tree .tree-row")
        check("Rename…" in items and "Delete…" in items and "Copy path" in items and "Command palette…" in items,
              "a file's right-click shows its actions, then Cerys Desktop's")
        driver.menu_close()
        items = driver.menu(".cm-content")
        check("Find and replace" in items and "Save" in items and "Paste" in items, "the code's right-click")
        driver.menu_close()
        # keyboard: Shift+F10 on the focused row opens the same menu, arrows move, Esc returns focus
        driver.js("const r=document.querySelector('.editor-tree .tree-row'); r.focus();"
                  "r.dispatchEvent(new KeyboardEvent('keydown', {key: 'F10', shiftKey: true, bubbles: true})); true")
        driver.wait("!!document.querySelector('.ctx-menu')", 5)
        first = driver.js("return document.activeElement?.classList.contains('ctx-item') ? "
                          "document.activeElement.innerText : ''")
        driver.js("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'ArrowDown', bubbles: true})); true")
        second = driver.js("return document.activeElement?.innerText || ''")
        check(first and second and first != second, "Shift+F10 opens the menu and the arrows move through it")
        driver.js("document.activeElement.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true})); true")
        driver.wait("!document.querySelector('.ctx-menu')", 3)
        check(driver.js("return document.activeElement?.classList.contains('tree-row')"),
              "Escape closes the menu and focus goes back")
        scrolled = driver.js(
            "const s=document.querySelector('.cm-scroller');"
            "if(!s) return false;"
            "const can = s.scrollHeight > s.clientHeight;"
            "s.scrollTop = 400;"
            "return can && s.scrollTop > 0;")
        check(scrolled, "Editor scrolls a long file")
        driver.click('.editor-bar .iconbtn[aria-label="Quick open"]')
        driver.wait("!!document.querySelector('.editor-palette')")
        driver.type('.editor-palette > input', 'main.py')
        driver.wait("[...document.querySelectorAll('.quick-row')].some(x=>x.textContent.includes('src/main.py'))")
        driver.js("[...document.querySelectorAll('.quick-row')].find(x=>x.textContent.includes('src/main.py')).click(); return true")
        driver.wait("document.querySelector('.editor-crumbs')"
                    "?.textContent.includes('main.py')", 10)
        check(driver.js("return document.querySelector('.editor-crumbs')"
                        "?.textContent.includes('src')"),
              "Editor breadcrumbs show the path segments")
        check(driver.js("return !!document.querySelector('.editor-minimap')"),
              "Editor shows the document overview")
        check(True, "Editor quick-open jumps to a file")
        # Scripts have colours: by their ending, or by their first line.
        def opened_words(name: str, keyword: str, coloured=()) -> dict:
            """Opens a file: its words and their colours, once `coloured` have one. The colours of a language are fetched when a text needs them, a moment after it is there."""
            driver.click('.editor-bar .iconbtn[aria-label="Quick open"]')
            driver.wait("!!document.querySelector('.editor-palette')")
            driver.type(".editor-palette > input", name)
            driver.wait(f"[...document.querySelectorAll('.quick-row')].some(x=>x.textContent.includes('src/{name}'))")
            driver.js(f"[...document.querySelectorAll('.quick-row')].find(x=>x.textContent.includes('src/{name}')).click(); true")
            driver.wait(f"document.querySelector('.editor-crumbs')?.textContent.includes('{name}') && document.querySelector('.cm-content').textContent.includes('{keyword}')", 10)
            deadline = time.time() + 10
            while True:
                seen = dict(driver.js("return [...document.querySelectorAll('.cm-line span')].map(s=>[s.textContent, getComputedStyle(s).color])"))
                if all(seen.get(word, plain) != plain for word in coloured) or time.time() > deadline:
                    return seen
                time.sleep(0.1)
        plain = driver.js("return getComputedStyle(document.querySelector('.cm-content')).color")
        for name, keyword, others in (("deploy.sh", "done", ("WORK", "$page", "# it is ours", "END")), ("greet.fish", "function", ("greet", "$name", "'Says hello'")), ("tool", "echo", ("#!/usr/bin/env bash",))):
            seen = opened_words(name, keyword, (keyword, *others))
            check(all(seen.get(word, plain) != plain for word in (keyword, *others)) and len(set(seen.values())) >= (4 if name != "tool" else 2), f"{name} has its colours: {seen}")
            shot("editor-" + name.replace(".", "-"))
        # So do settings and texts: TOML by highlight.js, which is loaded for it; YAML's values; the code in Markdown.
        opened_words("settings.toml", "tool.demo")
        driver.wait("[...document.querySelectorAll('.cm-line span')].some(s => s.textContent === '[tool.demo]')", 10)
        for name, keyword, others in (("settings.toml", "[tool.demo]", ("# a note", "name", '"one"', "5", "true")), ("release.yaml", "release", ("# steps", "name", "3", "true", "      echo hi")),
                                      ("guide.md", "code", ("if", "then", "a page", "https://example.com/x", "-"))):
            seen = opened_words(name, keyword.strip("[]"), (keyword, *others))
            check(all(seen.get(word, plain) != plain for word in (keyword, *others)) and len({seen[w] for w in (keyword, *others)}) >= 3, f"{name} has its colours: {seen}")
            check(name == "guide.md" or seen["true"] not in (seen["name"], seen.get('"one"'), seen.get("release")), f"{name}: true isn't coloured like a word")
            shot("editor-" + name.replace(".", "-"))
        check(driver.js("const s=document.querySelector('.cm-scroller'); return s.scrollWidth <= s.clientWidth + 1"), "a long line of text goes on in the next one")
        # And a text can be seen as it is meant to look.
        driver.js("[...document.querySelectorAll('.editor-bar button')].find(b=>b.textContent.trim()==='Formatted').click(); true")
        driver.wait("document.querySelector('.formatted h1')?.textContent === 'Title'", 5)
        page = driver.js("return document.querySelector('.formatted .body').innerHTML")
        check("<strong>A guide</strong>" in page and "<table>" in page and "align=" not in page and "md-box ticked" in page, "Markdown is shown formatted, without the HTML around it")
        check(driver.wait("!!document.querySelector('.formatted .hljs-keyword')", 8) is not False, "with colours in its code")
        check(driver.js("return !document.querySelector('.formatted a, .formatted img')"), "nothing in it opens or fetches anything")
        shot("editor-formatted")
        driver.js("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'M', ctrlKey: true, shiftKey: true })); true")
        driver.wait("!document.querySelector('.formatted') && document.querySelector('.cm-content').offsetParent !== null", 5)
        opened_words("table.csv", "one, two")
        driver.js("window.dispatchEvent(new KeyboardEvent('keydown', { key: 'm', ctrlKey: true, shiftKey: true })); true")
        driver.wait("[...document.querySelectorAll('.formatted td')].some(c => c.textContent === 'one, two')", 5)
        check(True, "a CSV is shown as a table")
        opened_words("main.py", "print")
        check(driver.js("return ![...document.querySelectorAll('.editor-bar button')].some(b=>b.textContent.trim()==='Formatted')"), "a program has no such button")

        # Someone else (Cerys, git, another window) changes the file while it is open here.
        source = editor / "src" / "main.py"
        save = ("[...document.querySelectorAll('.editor-shell button')]"
                ".find(b => b.textContent.trim().startsWith('Save'))")
        driver.click(".cm-content")
        driver.type(".cm-content", "# mine ")
        source.write_text("print('theirs')\n", encoding="utf-8")
        driver.js("window.asked = []; window.confirm = (text) => { window.asked.push(text); return false; }; true")
        driver.wait(f"!!{save} && !{save}.disabled", 5)
        driver.js(f"{save}.click(); true")
        driver.wait("window.asked.length === 1", 5)
        check("changed on disk" in driver.js("return window.asked[0]") and source.read_text() == "print('theirs')\n",
              "Editor asks before it saves over someone else's change")
        driver.js("window.confirm = () => true; true")
        driver.wait(f"!{save}.disabled", 5)
        driver.js(f"{save}.click(); true")
        for _ in range(50):
            if "# mine" in source.read_text():
                break
            time.sleep(0.1)
        check("# mine" in source.read_text(), "and overwrites it when told to")

        driver.click('.editor-bar .iconbtn[aria-label="Project search"]')
        driver.wait("!!document.querySelector('.search-palette')")
        driver.type('.search-palette > input', 'smoke')
        driver.wait("!!document.querySelector('.search-palette .quick-row')", 10)
        check(True, "Editor project search finds a literal match")
        driver.click('.search-palette .search-close')
        driver.wait("!document.querySelector('.search-palette')")

        driver.click('.editor-root')
        driver.wait("!!document.querySelector('.root-modal')")
        driver.wait("document.querySelectorAll('.root-row').length > 0", 10)   # the rows load after the modal opens
        check(True, "Editor root chooser lists confined roots")
        driver.tap(".root-modal button", "Cancel")
        driver.wait("!document.querySelector('.root-modal')")

        driver.tap(".editor-bar button", "Terminal")
        driver.wait("!!document.querySelector('.xterm')", 10)
        driver.wait("document.querySelector('.term-state')"
                    "?.textContent.trim().startsWith('running')", 15)
        check(True, "Editor integrated shell starts")
        driver.click(".xterm-helper-textarea")
        driver.type(".xterm-helper-textarea", "echo CERYS_APP_SHELL_OK\n")
        # The shell startup may run a banner/animation that treats the first
        # key as dismiss. The PTY guards that with one Ctrl-U; this marker
        # proves the human's own command still reaches the shell intact.
        driver.wait("(document.querySelector('.xterm-rows')?.innerText || '')"
                    ".includes('CERYS_APP_SHELL_OK')", 15)
        check(True, "Editor shell accepts ordered input")
        time.sleep(10.5)  # fish warns after 10 s if DA1 went unanswered
        check("could not read response" not in driver.js(
            "return document.querySelector('.xterm-rows')?.innerText || ''"),
              "Editor shell answers terminal device queries")
        driver.tap(".term-head button", "Hide")
        driver.wait("document.querySelector('.editor-terminal')"
                    "?.classList.contains('hidden')")
        driver.click_tab("Home")
        driver.click_tab("Editor")
        check(driver.js("return !!document.querySelector('.editor-shell')"),
              "Editor survives a tab switch")

        driver.tap(".editor-side-foot button", "New file")
        driver.wait("!!document.querySelector('.editor-new input')")
        driver.type('.editor-new input', 'notes.txt')
        driver.tap(".editor-new .btn", "Create")
        driver.wait("document.querySelector('.editor-crumbs')"
                    "?.textContent.includes('notes.txt')", 10)
        check(True, "Editor creates a new file")

        driver.click_tab("Repl")
        driver.wait("!!document.querySelector('.attach-input')")
        items = driver.menu(".composer textarea")
        check("Paste" in items and ("Send" in items or "Queue message" in items) and "Mode" in items,
              "the composer's right-click: text, message and Repl actions")
        driver.menu_close()
        driver.send_file(".attach-input", str(work / "attach.txt"))
        driver.wait("!!document.querySelector('.attach-chip')")
        check("attach.txt" in driver.js(
            "return document.querySelector('.attach-chip')?.innerText || ''"),
              "Repl composer accepts a local attachment")
        driver.tap(".composer button", "Send")
        driver.wait("(document.querySelector('.transcript')?.innerText || '')"
                    ".includes('Attached file: attach.txt')", 15)
        # Her steps arrive one by one: the first is drawn while the second may still be on its way.
        driver.wait("(document.querySelector('.activity > summary')?.innerText || '').includes('reads 1')", 15)
        activity_summary = driver.js(
            "return document.querySelector('.activity > summary')?.innerText || ''")
        check("edits 1" in activity_summary and "reads 1" in activity_summary,
              f"Repl collapses tool activity into counts: {activity_summary!r}")
        driver.js("const d=document.querySelector('.activity'); if(d){d.open=true;} return true;")
        check(driver.js("return document.querySelectorAll('.activity .activity-tool').length") == 2,
              "Repl activity expands to show every tool call")
        heights = driver.js(
            "const t=document.querySelector('.transcript'); const a=document.querySelector('.activity');"
            "const wasOpen=a.open; a.open=false;"
            "const before=a.getBoundingClientRect().height; const added=[];"
            "for(let i=0;i<45;i++){const d=document.createElement('div'); d.className='msg';"
            "d.textContent='grow '+i; t.appendChild(d); added.push(d);}"
            "const after=a.getBoundingClientRect().height; added.forEach(d=>d.remove());"
            "a.open=wasOpen; return [before, after];")
        check(heights[0] > 24 and heights[1] >= heights[0] - 1,
              f"activity bars keep their height as the chat grows ({heights})")
        check("old line" in driver.js(
            "return document.querySelector('.activity .diff-inline')?.innerText || ''")
              and "Revert" in driver.js(
            "return document.querySelector('.activity .diff-inline')?.innerText || ''"),
              "the expanded activity shows the diff and Revert")
        colours = driver.js("return ['add','del','head'].map(k=>{const e=document.querySelector('.activity .diff-inline .'+k); return [e.textContent, getComputedStyle(e).color]})")
        check([c[0] for c in colours] == ["+new line", "-old line", "--- a/demo.txt"] and len({c[1] for c in colours}) == 3, f"added and removed lines have colours of their own ({colours})")
        driver.wait("/diffs\\s+1/.test(document.querySelector('.rail')?.innerText || '')", 8)
        check("diffs\n1" in driver.js("return document.querySelector('.rail').innerText").lower(), "the rail counts the change")
        staged = list((work / "state" / "cerys-desktop" / "attachments")
                      .rglob("*attach.txt"))
        check(len(staged) == 1, "Attachment is staged below the state root")
        check((staged[0].stat().st_mode & 0o777) == 0o600,
              "Staged attachment is owner-only")
        check(staged[0].read_text(encoding="utf-8") == "attached smoke text\n",
              "Staged attachment preserves the bytes")
        # /btw: a separate side panel with read-only context and its own footer hints.
        driver.js("const t=document.querySelector('.composer textarea');"
                  "const set=Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set;"
                  "set.call(t,'/btw what changed?'); t.dispatchEvent(new Event('input',{bubbles:true})); return true;")
        driver.tap(".composer button", "Send")
        driver.wait("!!document.querySelector('.btw-panel')", 10)
        driver.wait("(document.querySelector('.btw-panel')?.innerText || '')"
                    ".includes('Side answer about: what changed?')", 10)
        check("Esc to exit and c to copy" in driver.js(
            "return document.querySelector('.btw-panel')?.innerText || ''"),
              "the /btw side panel shows its Esc/copy footer")
        check("Side answer about: what changed?" not in driver.js(
            "return document.querySelector('.transcript')?.innerText || ''"),
              "/btw answers stay out of the main transcript")
        driver.js("document.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true})); true")
        driver.wait("!document.querySelector('.btw-panel')", 5)
        check(True, "Esc closes the /btw side panel")

        # A model that reads slowly says nothing until its first word, so the line under the conversation says what it is doing.
        driver.js("const t=document.querySelector('.composer textarea');"
                  "const set=Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set;"
                  "set.call(t,'demo reading'); t.dispatchEvent(new Event('input',{bubbles:true})); return true;")
        driver.tap(".composer button", "Send")
        driver.wait("(document.querySelector('[data-reading]')?.innerText || '') === 'reading her instructions, about 24%, about 6 minutes left'", 5)
        if folder := os.environ.get("COCKPIT_SHOTS"):
            Path(folder, "repl-reading.png").write_bytes(base64.b64decode(driver.call("GET", "/screenshot")["value"]))
        driver.wait("(document.querySelector('[data-reading]')?.innerText || '').includes('50%')", 5)
        driver.wait("!document.querySelector('[data-reading]') && document.querySelector('.transcript').innerText.includes('Read.')", 6)
        check(True, "while a model reads, the wait is shown, and it goes away with her first word")

        # Her words: Markdown, code in colours, folding, copying, and a file she made.
        driver.js("window.copied=[]; Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async t=>{copied.push(t);}}});"
                  "const t=document.querySelector('.composer textarea');"
                  "const set=Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set;"
                  "set.call(t,'demo words'); t.dispatchEvent(new Event('input',{bubbles:true})); return true;")
        driver.tap(".composer button", "Send")
        driver.wait("!!document.querySelector('.made-file')", 10)
        body = "[...document.querySelectorAll('.msg.assistant .body')].find(b=>b.querySelector('.md-code-block'))"
        driver.wait(f"{body}.querySelector('.md-code-block .hljs-keyword')?.textContent === 'def'", 10)
        check(driver.js(f"const b={body}; return [b.querySelector('p > code').textContent, b.querySelector('strong').textContent, "
                        "b.querySelector('ol ul code').textContent, b.querySelector('.md-cue').textContent];") == ["speed", "settings", "a[i]", "chuckles"],
              "her Markdown is drawn: highlight, bold, a list in a list, a cue")
        check(driver.js(f"return !window.bad && !{body}.querySelector('img') && {body}.innerText.includes('<img src=x')"), "her words never become HTML")
        driver.js(f"{body}.querySelector('.md-code-copy').click(); return true;")
        driver.wait("copied.length === 1", 5)
        check(driver.js("return copied[0]") == "def f(a):\n    return a[0]  # <b>", "Copy on a block takes exactly the code")
        if folder := os.environ.get("COCKPIT_SHOTS"):
            driver.js(f"{body}.scrollIntoView({{block:'start'}}); return true;")
            for theme in ("widow", "moonsilk", "graphite", "parchment"):
                was = driver.js(f"const d=document.documentElement, w=d.dataset.theme || ''; d.dataset.theme='{theme}'; return w;")
                Path(folder, f"repl-words-{theme}.png").write_bytes(base64.b64decode(driver.call("GET", "/screenshot")["value"]))
                driver.js(f"document.documentElement.dataset.theme='{was}'; return true;")
        fold = driver.js(f"const x={body}.querySelector('.md-code-more'), p=x.closest('.md-code-block').querySelector('pre'); const h=p.clientHeight, t=x.textContent;"
                         "x.click(); return [t, x.textContent, p.clientHeight > h * 1.5, p.scrollHeight <= p.clientHeight + 1];")
        check(fold == ["Show all 40 lines", "Show less", True, True], f"a long block folds and opens ({fold})")
        check("books & more.csv" in driver.js("return document.querySelector('.made-file').innerText") and "1.2 kB" in driver.js("return document.querySelector('.made-file').innerText"),
              "a file she made is a card")
        check("Open its folder" in driver.menu(".made-file") and "Copy path" in driver.menu(".made-file"), "its right-click")
        driver.js("[...document.querySelectorAll('.made-file button')].find(b=>b.textContent==='Save').click(); return true;")
        driver.wait("document.body.innerText.includes('Saved as /tmp/downloads/books & more.csv')", 5)
        check(True, "Save says where it went")
        # What she looked at, and the menu for what they type.
        typed = ("const t=document.querySelector('.composer textarea'); Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype,'value').set.call(t,%s);"
                 "t.focus(); t.setSelectionRange(t.value.length,t.value.length); t.dispatchEvent(new Event('input',{bubbles:true})); return true;")
        press = "document.querySelector('.composer textarea').dispatchEvent(new KeyboardEvent('keydown',{key:'%s',bubbles:true,cancelable:true})); return true;"
        driver.js(typed % "'demo pictures'")
        driver.js("[...document.querySelectorAll('.composer button')].find(x=>x.textContent.trim()==='Send').click(); return true;")
        driver.wait("[...document.querySelectorAll('.shot img')].filter(i=>i.naturalWidth).length === 2", 10)
        check(driver.js("return document.querySelectorAll('.shots').length") == 1 and driver.js("return document.querySelector('.shots').innerText.includes('<b>(phone)</b>')"), "what she looked at is one row of pictures")
        if folder := os.environ.get("COCKPIT_SHOTS"):
            Path(folder, "repl-pictures.png").write_bytes(base64.b64decode(driver.call("GET", "/screenshot")["value"]))
        driver.js("document.querySelectorAll('.shot')[1].click(); return true;")
        driver.wait("document.querySelector('.shot-whole img')?.naturalWidth === 390", 5)
        driver.js("document.querySelector('.lightbox').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true})); return true;")
        driver.wait("!document.querySelector('.shot-whole')", 5)
        check(True, "a click shows one whole, Esc closes it")
        driver.js(typed % "'/com'")
        driver.wait("document.querySelectorAll('.offer button').length === 2", 5)
        if folder := os.environ.get("COCKPIT_SHOTS"):
            Path(folder, "repl-menu.png").write_bytes(base64.b64decode(driver.call("GET", "/screenshot")["value"]))
        driver.js(press % "ArrowDown")
        driver.js(press % "Tab")
        driver.wait("document.querySelector('.composer textarea').value === '/compact '", 5)
        driver.js(typed % "'read @app'")
        driver.wait("document.querySelector('.offer .offer-label')?.textContent === 'src/app.py'", 5)
        driver.js(press % "Enter")
        driver.wait("document.querySelector('.composer textarea').value === 'read @src/app.py ' && !document.querySelector('.offer')", 5)
        check(True, "/ and @ offer what there is; the keys choose")
        driver.js(typed % "''")
        driver.js("document.querySelector('.composer textarea').dispatchEvent(new ClipboardEvent('paste',{bubbles:true,cancelable:true})); return true;")
        driver.wait("document.querySelector('.composer textarea').value === '[picture 1] '", 5)
        check(True, "a pasted picture goes with the message")
        driver.js(typed % "''")
        items = driver.menu(".transcript .msg")
        check("Copy message" in items and "Quote in a reply" in items, "a message's right-click")
        driver.menu_pick("Quote in a reply")
        driver.wait("(document.querySelector('.composer textarea')?.value || '').startsWith('> ')", 5)
        check(True, "Quote in a reply puts the message in the composer")

        driver.click_tab("Home")
        driver.wait("(document.querySelector('[aria-label=Pulse]')?.innerText || '').includes('demo.txt')", 8)
        pulse = driver.js("return document.querySelector('[aria-label=Pulse]').innerText")
        check("edited demo.txt" in pulse and "read_file · README.md" in pulse, f"Home's Pulse lists what she did ({pulse!r})")
        for _ in range(3):
            driver.js("document.querySelector('button[aria-label=\"Switch theme\"]')"
                      ".click(); true")
            time.sleep(0.2)
        check(driver.js("return document.documentElement.dataset.theme") == "widow",
              "theme cycle reaches Widow")
        kept = on_disk(work / "state" / "cerys-desktop" / "settings.json", lambda s: s.get("theme") == "widow")
        time.sleep(0.3)
        check(kept.get("theme") == "widow" and driver.js("return document.documentElement.dataset.theme") == "widow", f"and stays there, on the disk too, after three quick clicks ({kept.get('theme')})")
        external = driver.js(
            "return performance.getEntriesByType('resource').map(e=>e.name)"
            ".filter(n=>!n.startsWith(location.origin) && !n.startsWith('data:'));")
        check(external == [], f"no external resources: {external}")

        # Approval keys answer only a request that can be read (its card is on the Repl tab).
        press = ("(document.activeElement && document.activeElement !== document.body && document.activeElement.blur(),"
                 " document.body.dispatchEvent(new KeyboardEvent('keydown', {key: %r, bubbles: true, cancelable: true})), true)")
        ask = ("fetch('/api/command', {method: 'POST', headers: {'Content-Type': 'application/json'},"
               " body: JSON.stringify({type: 'input', text: 'demo approval'})}); return true")
        waiting = "(document.querySelector('.topmeta')?.innerText || '').includes('waiting')"
        driver.click_tab("Planner")
        driver.js(ask)
        driver.wait(waiting, 5)
        for key in ("Enter", "y", "n", "Escape"):
            driver.js("return " + press % key)
        time.sleep(0.4)
        check(driver.js(f"return {waiting}"), "keys on another tab never answer an approval")
        driver.click_tab("Repl")
        driver.wait("!!document.querySelector('[data-approval]')", 5)
        driver.js("const t=document.querySelector('.tab[aria-selected=\"true\"]'); t.focus();"
                  "t.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', bubbles: true, cancelable: true})); return true")
        driver.js("document.body.dispatchEvent(new KeyboardEvent('keydown', {key: 'y', ctrlKey: true, bubbles: true})); return true")
        time.sleep(0.3)
        check(driver.js("return !!document.querySelector('[data-approval]')"),
              "Enter on a focused button and Ctrl+Y don't approve")
        driver.call("POST", "/window/rect", {"width": 900, "height": 800})
        driver.wait("document.querySelector('[data-approval]').getBoundingClientRect().width > 100", 5)
        check(True, "a waiting request shows in a narrow window too")
        driver.js("return " + press % "y")
        driver.wait("(document.querySelector('.transcript')?.innerText || '').includes('Demo answer: approved')", 5)
        check(not driver.js(f"return {waiting}"), "Y approves the request that is on screen")
        driver.js(ask)
        driver.wait("!!document.querySelector('[data-approval]')", 5)
        driver.js("return " + press % "n")
        driver.wait("(document.querySelector('.transcript')?.innerText || '').includes('Demo answer: denied')", 5)
        check(True, "N denies it")
        driver.call("POST", "/window/rect", {"width": 1440, "height": 900})

        # Lock and unlock: the Repl transcript stays in the window and we come back to the Repl tab.
        driver.click_tab("Repl")
        driver.wait("!!document.querySelector('.transcript')")
        driver.js("document.querySelector('button[aria-label=\"Lock session\"]').click(); true")
        driver.wait("!!document.querySelector('#password')")
        driver.type("#password", PASSWORD)
        driver.click("button[type=submit]")
        driver.wait("!!document.querySelector('.tab')")
        check(driver.js("return document.querySelector('.tab[aria-selected=\"true\"]')"
                        "?.textContent.trim()") == "Repl",
              "re-login returns to the tab that was open")
        check("Attached file: attach.txt" in driver.js(
            "return document.querySelector('.transcript')?.innerText || ''"),
              "the Repl chat survives lock and re-login")
        check(not driver.js("return !!document.querySelector('.unlock-data')"),
              "without a state key nothing asks for a second password")

        # Agent View: who is at work, live; a project can be hidden; it can be switched off.
        driver.click_tab("Agents")
        driver.wait("document.querySelectorAll('.agents-view .agent').length === 4", 6)
        def agents_text(where: str = ".agents-view") -> str:
            return driver.js(f"return document.querySelector('{where}').innerText")
        check("1 needs you, 2 working" in agents_text(".agents-view .view-head"), "Agent View counts who needs you")
        first = agents_text(".agents-view .agent")
        check("OpenCode" in first and "laptop" in first and "Waiting for you" in first, f"the one that needs you is first: {first!r}")
        before = agents_text("[data-agent=claude] .does")
        driver.wait(f"document.querySelector('[data-agent=claude] .does').innerText !== {json.dumps(before)}", 5)
        check(True, "it changes by itself")
        if folder := os.environ.get("CERYS_APP_SETTINGS_SHOTS"):
            Path(folder, "agents.png").write_bytes(base64.b64decode(driver.call("GET", "/screenshot")["value"]))
        check("Never show garden" in driver.menu("[data-agent=claude]"), "an agent has a menu")
        driver.menu_pick("Never show garden")
        driver.wait("!document.querySelector('[data-agent=claude]') && document.querySelector('.shown').innerText.includes('garden is hidden')", 5)
        driver.js("[...document.querySelectorAll('.devices button')].find(b => b.innerText === 'laptop').click(); true")
        driver.wait("document.querySelectorAll('.agents-view .agent').length === 1", 3)
        driver.click("#ag-on")
        driver.wait("document.querySelector('.agents-view .view-head').innerText.includes('Agent View is off')", 5)
        check(not driver.js("return !!document.querySelector('.agents-view .agent')"), "off shows nobody")
        driver.click("#ag-on")

        # Settings: the gear, every section, a change that is really saved, and a refused password.
        def settings_text() -> str:
            return driver.js("return document.querySelector('.settings-view')?.innerText || ''")

        def settings_section(label: str) -> None:
            driver.js(f"[...document.querySelectorAll('.rail .rail-item')].find(b=>b.innerText.includes({json.dumps(label)}))"
                      ".click(); true")
            driver.wait(f"document.querySelector('.settings-view h1')?.innerText === {json.dumps(label)}", 5)

        def set_value(css: str, value: str, event: str = "input") -> None:
            driver.js(f"const e=document.querySelector({json.dumps(css)}); e.value={json.dumps(value)};"
                      f"e.dispatchEvent(new Event({json.dumps(event)}, {{bubbles:true}})); true")

        saved_settings = work / "state" / "cerys-desktop" / "settings.json"
        driver.click("button[aria-label=\"Settings\"]")
        driver.wait("!!document.querySelector('.settings-view .scan-card')", 5)
        check(driver.js("return document.querySelector('button[aria-label=\"Settings\"]').ariaPressed") == "true",
              "the gear opens Settings")
        check(not driver.js("return !!document.querySelector('.context')"), "Settings has its own rail and no context rail")
        set_value("#set-start", "planner", "change")
        driver.js("[...document.querySelectorAll('.settings-view .seg button')].find(b=>b.innerText==='Graphite').click(); true")
        driver.wait("document.documentElement.dataset.theme === 'graphite'", 5)
        stored = on_disk(saved_settings, lambda s: (s.get("theme"), s.get("start_tab")) == ("graphite", "planner"))
        check((stored["theme"], stored["start_tab"]) == ("graphite", "planner"), "theme and start tab are saved")
        check(oct(saved_settings.stat().st_mode & 0o777) == "0o600", "the settings file is owner-only")
        shot("general")
        for label, needle in (("Cerys", "Thinking"), ("Notifications", "Event reminders"),
                              ("Privacy and security", "Network log"), ("Keys", "Think Tank settings"),
                              ("Shortcuts", "Command palette"), ("About", "Network log")):
            settings_section(label)
            driver.wait(f"(document.querySelector('.settings-view')?.innerText || '').includes({json.dumps(needle)})", 8)
            check(needle in settings_text(), f"Settings · {label}")
            shot(label.lower().replace(" ", "-"))
        # Her Telegram, on the demo's made-up one: nobody is asked anything.
        settings_section("Skills")
        driver.wait("document.querySelectorAll('.skill-row').length === 2", 5)
        driver.js("[...document.querySelectorAll('.scan-card button')].find(b=>b.textContent.trim()==='New skill').click(); true")
        driver.wait("!!document.querySelector('#skill-name')", 5)
        driver.js("for (const [id, v] of [['name','Release Notes'],['when','Write release notes.'],['text','1. Read the log.']]) { const e=document.querySelector('#skill-'+id); e.value=v; e.dispatchEvent(new Event('input',{bubbles:true})); } true")
        driver.js("setTimeout(()=>document.querySelector('.skill-form button[type=submit]').click(),50); true")
        driver.wait("[...document.querySelectorAll('.skill-row')].some(r=>r.innerText.includes('/release-notes') && r.innerText.includes('yours'))", 5)
        shot("skills")
        driver.js("document.querySelector('.skill-row input').click(); true")
        driver.wait("!!document.querySelector('.skill-row.off')", 5)
        check(True, "a skill is written, kept and switched off")
        # How free she is, made up: nothing is kept.
        settings_section("How free she is")
        driver.wait("document.querySelector('[data-preset=moderate]')?.getAttribute('aria-checked') === 'true'", 5)
        driver.js("window.__asked=[]; window.confirm = (t) => { window.__asked.push(t); return false; }; document.querySelector('[data-preset=free]').click(); true")
        check("your responsibility" in driver.js("return window.__asked.join(' ')") and driver.js("return document.querySelector('[data-preset=moderate]').getAttribute('aria-checked')") == "true",
              "freer says whose responsibility it is, and a no changes nothing")
        driver.js("document.querySelector('[data-preset=careful]').click(); true")
        driver.wait("document.querySelector('[data-preset=careful]').getAttribute('aria-checked') === 'true'", 5)
        check(driver.js("return window.__asked.length") == 1, "stricter asks nothing")
        driver.js("const e=document.querySelector('#freedom-value'); e.value='git push'; e.dispatchEvent(new Event('input',{bubbles:true})); setTimeout(()=>document.querySelector('form.own button[type=submit]').click(),50); true")
        driver.wait("document.querySelector('[data-rule=\"git push\"]')?.innerText.includes('Block')", 5)
        shot("freedom")
        driver.js("window.confirm = () => true; document.querySelector('[data-rule=\"git push\"] button').click(); true")
        driver.wait("!document.querySelector('[data-rule=\"git push\"]')", 5)
        check(True, "a row goes on the list and off it")
        # MCP servers, made up: nothing is started.
        settings_section("MCP servers")
        driver.wait("document.querySelectorAll('.mcp-row').length === 1", 5)
        check("Sets VIDEO_KEY" in driver.js("return document.querySelector('.mcp-row').innerText"), "a server shows the names of its keys")
        driver.js("window.__asked=[]; window.confirm = (t) => { window.__asked.push(t); return true; }; "
                  "[...document.querySelectorAll('.scan-card button')].find(b=>b.textContent.trim()==='Add a server').click(); true")
        driver.wait("!!document.querySelector('#mcp-name')", 5)
        driver.js("for (const [id, v] of [['name','far'],['what','https://mcp.example.com/rpc']]) { const e=document.querySelector('#mcp-'+id); e.value=v; e.dispatchEvent(new Event('input',{bubbles:true})); } true")
        driver.wait("document.querySelector('.mcp-form').innerText.includes('leaves this computer')", 3)
        driver.js("setTimeout(()=>document.querySelector('.mcp-form button[type=submit]').click(),50); true")
        driver.wait("document.querySelector('[data-server=far] select')?.value === 'confirm'", 5)
        check("leaves this computer" in driver.js("return window.__asked.join(' ')"), "adding an address says that things leave, and it asks each time")
        driver.js("[...document.querySelectorAll('[data-server=demo-video] button')].find(b=>b.textContent.trim()==='Check').click(); true")
        driver.wait("document.querySelector('[data-server=demo-video]').innerText.includes('with 2 tools')", 5)
        shot("mcp")
        driver.js("document.querySelector('[data-server=far] button[aria-label=\"Remove far\"]').click(); true")
        driver.wait("document.querySelectorAll('.mcp-row').length === 1", 5)
        check(True, "a server is checked and removed")

        settings_section("Telegram")
        driver.wait("!!document.querySelector('.telegram input[type=password]')", 5)
        check("Not set up" in settings_text(), "Telegram starts out not set up")
        driver.js("const i=document.querySelector('.telegram input[type=password]'); i.value='123456789:demo'; i.dispatchEvent(new Event('input',{bubbles:true})); true")
        driver.js("setTimeout(()=>document.querySelector('.telegram form button').click(),50); true")
        driver.wait("document.querySelector('.telegram').innerText.includes('@demo_bot is ready')", 5)
        check("123456789" not in driver.js("return document.documentElement.outerHTML"), "the bot's token isn't kept on the page")
        driver.js("[...document.querySelectorAll('.telegram button')].find(b=>b.textContent.trim()==='Pair my account').click(); true")
        driver.wait("document.querySelector('.telegram input.mono')?.value.startsWith('https://t.me/')", 5)
        shot("telegram-pair")
        driver.wait("document.querySelector('.telegram').innerText.includes('for your account only')", 8)
        check(True, "the page follows when the account is paired")
        shot("telegram")
        # Model slots (demo models): an inactive slot changes at once, the active one asks, a failure goes back.
        settings_section("Models")
        slot = "[data-slot=\"{}\"]".format
        driver.wait("document.querySelectorAll('.settings-view [data-slot]').length === 3", 5)
        check(driver.js("return document.querySelectorAll('.settings-view .slot.active').length") == 1, "exactly one slot is active")
        options = driver.js(f"return [...document.querySelectorAll('{slot(1)} option')].map(o=>[o.textContent,o.disabled])")
        check(["Demo Coder · 55 GB · already Model 3", True] in options and not any("Gone" in o[0] for o in options),
              f"only models that can run are offered, and one model fits in one slot: {options}")
        others = driver.js("return [...document.querySelectorAll('.others [data-model]')].map(r=>r.querySelector('.title').textContent"
                           " + ': ' + r.querySelector('.chip').textContent)")
        check(others == ["Demo Spare: Can be used", "Demo Broken: Can be used", "Demo Newer: Can be used", "Demo Gone: Files missing", "Demo New: Needs setup",
                         "Demo Other Kind: Can be used", "Demo Too Big: Too big"], f"the others say in plain words what they need: {others}")
        text = driver.js("return document.querySelector('.others [data-model=\"demo-newer\"]').innerText")
        check("Strata 0.1.96" in text and "The first time, it is tested" in text and "Use" in text.split("\n")[-1].split("\t")[-1], f"a model of a newer Strata has a button: {text!r}")
        row = "[data-model=\"file-other\"]"
        text = driver.js(f"return document.querySelector('{row}').innerText")
        check("Fits on the graphics card" in text and "Ollama has it already" in text, f"whether it fits, and what runs it best: {text!r}")
        check(driver.js(f"return [...document.querySelectorAll('{row} select option')].map(o=>o.textContent)") == ["Ollama", "llama.cpp"], "both programs can be chosen")
        check(driver.js("return document.querySelectorAll('.first-model').length") == 0, "with a model in use, none is suggested")
        set_value(f"{slot(1)} select", "demo-spare", "change")
        driver.wait(f"(document.querySelector('{slot(1)}')?.innerText || '').includes('demo-spare')", 5)
        check(driver.js(f"return document.querySelector('{slot(2)}').classList.contains('active')"), "she still runs Model 2")
        shot("models")
        driver.js("window.asked = ''; window.confirm = (text) => { window.asked = text; return false; }; true")
        set_value(f"{slot(2)} select", "demo-small", "change")
        driver.wait("!!window.asked", 8)
        check("Switch Cerys to Demo Small?" in driver.js("return window.asked"), "changing the active slot asks first")
        check(driver.js(f"return document.querySelector('{slot(2)} select').value") == "demo-large", "saying no changes nothing")
        driver.js("window.confirm = () => true; true")
        set_value(f"{slot(3)} select", "demo-broken", "change")
        driver.wait(f"(document.querySelector('{slot(3)}')?.innerText || '').includes('demo-broken')", 5)

        # Setting up a new model: a plan first, then a question before any download, then ready.
        def press(label: str, within: str = ".setup-card") -> None:
            # found and clicked in one step: between two, a button that is only there for a moment can go
            driver.wait(f"(b => !!b && (b.click(), true))([...document.querySelectorAll('{within} button')].find(b=>b.innerText.startsWith({json.dumps(label)}) && !b.disabled))", 5)

        def card_says(text: str) -> None:
            driver.wait(f"(document.querySelector('.setup-card')?.innerText || '').includes({json.dumps(text)})", 6)

        press("Set up", "[data-model=\"file-new\"]")
        card_says("Demo 35B Q4")
        shot("setup-plan")
        press("Set up")
        card_says("step 1: checking the files")
        press("Cancel")
        card_says("cancelled")
        press("Close")
        press("Set up", "[data-model=\"file-new\"]")
        press("Set up")
        card_says("nothing was downloaded")
        check("draft.gguf" in driver.js("return document.querySelector('.setup-card').innerText"), "a download is named before it is made")
        shot("setup-download")
        press("Download 2 GB and set up")
        card_says("is ready")
        check(driver.js(f"return [...document.querySelectorAll('{slot(1)} option')].some(o=>o.value === 'demo-new' && !o.disabled)"),
              "a model that was set up can go in a slot")
        press("Close")

        # An API model: added after a test, asked about each time, and the top bar says so.
        press("Add a model", ".api-models")
        set_value("#api-address", "https://api.example.com/v1")
        set_value("#api-key", "wrong-key")
        press("Find models", ".api-models")
        driver.wait("(document.querySelector('.api-models .notice.error')?.innerText || '').includes('refused the key')", 5)
        set_value("#api-key", "demo-key")
        press("Find models", ".api-models")
        driver.wait("document.querySelector('#api-model')?.tagName === 'SELECT'", 5)
        driver.js("document.querySelector('.api-models').scrollIntoView(); true")
        set_value("#api-title", "Far Model")
        shot("api-form")
        press("Test and add", ".api-models")
        driver.wait("!!document.querySelector('[data-api=\"api-demo\"]')", 5)
        driver.wait("!document.querySelector('#api-key')", 5)
        check(driver.js("return !document.querySelector('#api-key') && !document.body.innerHTML.includes('demo-key')"),
              "an API model is added, and its key is nowhere on the page")
        set_value(f"{slot(3)} select", "api-demo", "change")
        driver.wait(f"(document.querySelector('{slot(3)}')?.innerText || '').includes('it runs at api.example.com')", 5)
        driver.js("window.asked = []; window.confirm = (text) => { window.asked.push(text); return false; }; true")
        press("Make active", slot(3))
        driver.wait("window.asked.length > 0", 8)
        check("not on this computer" in driver.js("return window.asked[0]") and
              driver.js(f"return document.querySelector('{slot(2)}').classList.contains('active')"), "making it active asks, and no means no")
        driver.js("window.confirm = () => true; true")
        press("Make active", slot(3))
        driver.wait("(document.querySelector('.topmeta')?.innerText || '').includes('leaves this computer · Far Model')", 6)
        driver.js("document.querySelector('.settings-body').scrollIntoView(); true")
        shot("api-active")
        press("Make active", slot(2))
        driver.wait("[...document.querySelectorAll('.topmeta .chip')].some(c=>c.innerText.trim() === 'local')", 6)
        check(True, "the top bar says when her model leaves this computer, and when it doesn't")
        set_value(f"{slot(3)} select", "demo-broken", "change")
        driver.wait(f"(document.querySelector('{slot(3)}')?.innerText || '').includes('demo-broken')", 5)

        # One click on a model that Ollama has: it is tested, then she uses it, and it can be taken off her list again.
        driver.js("window.asked = []; window.confirm = (text) => { window.asked.push(text); return true; }; true")
        press("Use", "[data-model=\"file-other\"]")
        driver.wait("(document.querySelector('.others [role=status]')?.innerText || '').includes('testing it with Ollama')", 5)
        check("Ollama loads it" in driver.js("return window.asked[0]") and "keeps the model she has" in driver.js("return window.asked[0]"), "one click says what will happen")
        driver.wait("(document.querySelector('[data-used]')?.innerText || '').includes('In use')", 6)
        check("Ollama" in driver.js("return document.querySelector('[data-used]').innerText") and not driver.js("return !!document.querySelector('[data-model=\"file-other\"]')"),
              "then she uses it, and it is listed once")
        check(driver.js("return [...document.querySelectorAll('.topmeta .chip')].some(c=>c.innerText.trim() === 'local')"), "and nothing leaves this computer")
        driver.js("document.querySelector('.others').scrollIntoView(); true")
        shot("one-click")
        offer = driver.js("return document.querySelector('.light-offer')?.innerText || ''")
        check("Use light mode with Demo Other Kind?" in offer and "about 17 minutes" in offer and "ten tools" in offer, f"a model that reads slowly comes with a question: {offer!r}")
        driver.js("document.querySelector('.light-offer').scrollIntoView({block: 'center'}); true")
        shot("light-offer")
        press("Use light mode", ".light-offer")
        driver.wait("!document.querySelector('.light-offer')", 5)
        check(True, "it goes away with the answer")
        press("Make active", slot(2))
        driver.wait("(document.querySelector('[data-used]')?.innerText || '').includes('Take off')", 6)
        press("Take off", "[data-used]")
        driver.wait("!document.querySelector('[data-used]')", 5)

        # The same click on a model that Strata has set up, in no slot.
        driver.js("window.asked = []; true")
        press("Use", ".others [data-model=\"demo-newer\"]")
        driver.wait("(document.querySelector('.others [role=status]')?.innerText || '').includes('first use')", 5)
        asked = driver.js("return window.asked[0]")
        check("The first time, it is tested with a few fixed questions. Then Cerys uses it everywhere" in asked and "keeps the model she has" in asked, f"it says what will happen: {asked!r}")
        driver.wait("(document.querySelector('.settings-body')?.innerText || '').includes('She runs Demo Newer now')", 6)
        check(not driver.js("return !!document.querySelector('.others [data-model=\"demo-newer\"]')"), "then she uses it, and it is off that list")
        driver.js("document.querySelector('.others').scrollIntoView(); true")
        shot("one-click-strata")
        press("Make active", slot(2))
        driver.wait("(document.querySelector('.others [data-model=\"demo-newer\"]')?.innerText || '').includes('She has used it before')", 6)
        check(True, "and back: the next time it needs no test")
        check(True, "a model can be taken off her list")

        driver.click_tab("Model")
        driver.wait("document.querySelector('#model-switch')?.value === '2'", 6)
        names = driver.js("return [...document.querySelectorAll('#model-switch option')].map(o=>o.textContent)")
        check(names == ["Model 1 · Demo Spare", "Model 2 · Demo Large", "Model 3 · Demo Broken"], f"the Model tab lists the slots: {names}")
        set_value("#model-switch", "1", "change")
        driver.wait("document.querySelector('#model-switch').disabled", 3)
        check(True, "the box is locked while she switches")
        driver.wait("!document.querySelector('#model-switch').disabled && document.querySelector('#model-switch').value === '1'", 6)
        shot("model-tab")
        set_value("#model-switch", "3", "change")
        driver.wait("(document.querySelector('.model-view .notice.error')?.innerText || '').includes('she is back on')", 6)
        check(driver.js("return document.querySelector('#model-switch').value") == "1", "a failed switch shows the model she really runs")
        # Her models: test, library, settings per model, load and unload, why she is slow, and the speed history.
        def card(where: str) -> str:
            return driver.js(f"return document.querySelector('{where}')?.innerText || ''")
        press("Her models", ".model-view .sect-nav")
        driver.wait("!!document.querySelector('.library [data-model]')", 8)
        check("Nothing is tested yet" in card(".tests") and "1 in no slot" in card(".library"), "the library counts what is in no slot")
        driver.js("window.confirm = () => true; true")
        press("Compare all slots", ".tests")
        driver.wait("[...document.querySelectorAll('.tests button')].some(b=>b.textContent.includes('Stop the test'))", 4)
        driver.wait("document.querySelectorAll('.tests [data-score]').length === 2", 8)
        first = card(".tests [data-score]")
        check(first.startswith("1. Demo Large") and "4 of 4" in first and "Works well" in first and "8 of 8" in first, f"the best model comes first, with its grade: {first!r}")
        check("Works well" in card("[data-model=\"demo-large\"]") and "Not tested" in card("[data-model=\"demo-coder\"]"), "the library says what is tested")
        check("demo-small:9b" in card(".suggest") and "Nobody has put it through" in card(".suggest"), "a suggestion says that it isn't tested")
        press("What went wrong", ".tests")
        check("Open the calculator" in card(".tests .misses"), "a missed request can be looked at")
        cut = driver.js("return [...document.querySelectorAll('.model-view .table-wrap, .agents-view .agent')]"
                        ".filter(e => e.scrollHeight > e.clientHeight + 2).map(e => e.className)")
        check(cut == [], f"no table is cut off: {cut}")
        shot("her-models")
        set_value("[data-model=\"demo-coder\"] select", "low", "change")
        driver.wait("document.querySelector('[data-model=\"demo-coder\"] select').value === 'low'", 5)
        set_value("[data-model=\"demo-coder\"] select[aria-label^=Context]", "65536", "change")
        driver.wait("document.querySelector('[data-model=\"demo-coder\"] select[aria-label^=Context]').value === '65536'", 5)
        driver.js("document.querySelector('[data-model=\"demo-coder\"] input[aria-label^=Light]').click(); true")
        driver.wait("document.querySelector('[data-model=\"demo-coder\"] input[aria-label^=Light]')?.checked === true", 5)
        check(driver.js("return document.querySelector('[data-model=\"demo-large\"] input[aria-label^=Light]').checked") is False, "each model has its own thinking level, context and light mode")
        driver.js("document.querySelector('.library [data-model=\"demo-coder\"]').scrollIntoView({block: 'center', behavior: 'instant'}); true")
        shot("light-column")
        check("unloads by itself in 20 min" in card(".memory"), "the countdown to the unload shows")
        press("Unload now", ".memory")
        driver.wait("document.querySelector('.memory').innerText.includes('Not in memory')", 6)
        press("Load now", ".memory")
        driver.wait("document.querySelector('.memory').innerText.includes('In memory')", 6)
        check(True, "her model can be unloaded and loaded")
        press("Why is she slow?", ".memory")
        driver.wait("!!document.querySelector('.memory .why strong')", 5)
        check("Off." in card(".history"), "the speed history is off by default")
        driver.js("document.querySelector('.history input').scrollIntoView({block: 'center', behavior: 'instant'}); true")      # not under the message at the bottom
        driver.click(".history input")
        driver.wait("document.querySelectorAll('.history .day').length === 1", 5)
        check("80 tok/s" in card(".history"), "and shows speeds per day once it is on")
        shot("speed-history")
        driver.click("button[aria-label=\"Settings\"]")
        driver.wait(f"document.querySelector('{slot(1)}')?.classList.contains('active')", 6)
        check(True, "Settings and the Model tab agree")

        settings_section("Privacy and security")
        set_value("#set-autolock", "5", "change")
        check(on_disk(saved_settings, lambda s: s.get("autolock_min") == 5).get("autolock_min") == 5, "auto-lock is saved")
        for field, value in (("old", "not the password"), ("new", PASSWORD + "-2"), ("again", PASSWORD + "-2")):
            set_value(f"#set-{field}", value)
        driver.js("document.querySelector('.settings-view form button[type=submit]').click(); true")
        driver.wait("(document.querySelector('.settings-view .notice.error')?.innerText || '').includes('current password is wrong')", 8)
        check(driver.js("return ['old','new','again'].map(f=>document.querySelector('#set-'+f).value).join('')") == "",
              "a refused password change says why and empties the fields")
        time.sleep(1.1)                          # the login's backoff
        driver.js("window.dispatchEvent(new KeyboardEvent('keydown', {key: ',', ctrlKey: true})); true")
        driver.wait("!document.querySelector('.settings-view') && !!document.querySelector('.model-view')", 5)
        check(True, "Ctrl+, goes back to where you were")

        # Auto-lock follows the owner, not the requests an open tab makes by itself.
        driver.click_tab("Home")
        driver.js("const real = Date.now; Date.now = () => real() + 6 * 60_000;"
                  "window.dispatchEvent(new Event('pointerdown')); Date.now = real; true")
        driver.wait("!!document.querySelector('#password')", 8)
        check(True, "a window left alone past its time locks, also with Home open")
        driver.type("#password", PASSWORD)
        driver.click("button[type=submit]")
        driver.wait("!!document.querySelector('.tab')")

        # Encrypted state with its own password: login works, then the cockpit asks for the data password.
        from shared import state_crypto
        state_crypto.init_state_key(PASSWORD + "-data")
        driver.js("document.querySelector('button[aria-label=\"Lock session\"]').click(); true")
        driver.wait("!!document.querySelector('#password')")
        driver.type("#password", PASSWORD)
        driver.click("button[type=submit]")
        driver.wait("!!document.querySelector('.unlock-data')")
        driver.click_tab("Planner")
        driver.wait("(document.querySelector('.planner-view')?.innerText || '').includes('encrypted and locked')", 5)
        check(True, "a locked Planner says so instead of looking empty")
        if shot := os.environ.get("CERYS_APP_SMOKE_SHOT"):
            Path(shot).write_bytes(base64.b64decode(driver.call("GET", "/screenshot")["value"]))
        driver.type("#state-password", "not the password")
        driver.click(".unlock-data button")
        driver.wait("(document.querySelector('.unlock-data .error')?.innerText || '').includes('wrong password')", 5)
        check(driver.js("return document.querySelector('#state-password').value") == "",
              "a wrong data password is refused and cleared")
        time.sleep(1.1)                          # the login's backoff after one wrong password
        driver.type("#state-password", PASSWORD + "-data")
        driver.click(".unlock-data button")
        driver.wait("!document.querySelector('.unlock-data')", 5)
        driver.wait("[...document.querySelectorAll('.planner-view .row, .cal-event')].length > 0", 5)
        driver.wait("(document.querySelector('.rail')?.innerText || '').includes('Local files · encrypted')", 5)
        check(True, "the data password opens the Planner without a terminal")

        print("cockpit-ui-smoke: OK")
        return 0
    except AssertionError as exc:
        print(f"cockpit-ui-smoke: FAIL: {exc}", file=sys.stderr)
        diagnose(work)
        return 1
    except Exception as exc:                       # noqa: BLE001 - diagnostic
        print(f"cockpit-ui-smoke: ERROR: {type(exc).__name__}: {exc}",
              file=sys.stderr)
        diagnose(work)
        return 1
    finally:
        if driver is not None:
            driver.close()
        for proc in (driver_proc, gateway):
            if proc is not None:
                try:
                    proc.terminate()
                    proc.wait(timeout=5)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        for handle in (driver_log, gateway_log):
            if handle is not None:
                try:
                    handle.close()
                except Exception:
                    pass
        shutil.rmtree(work, ignore_errors=True)
        if run is not None:
            shutil.rmtree(run, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
