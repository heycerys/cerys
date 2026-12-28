"""The phone app's chat, in a phone-sized headless browser against a throwaway brain: the thread of what she does, sending, scrolling,
the confirmation card, recording, holding messages while home is away, her words (Markdown, code, colours), files she makes, and what stays on the phone. No model and no real data: her
answers are made up in the page and read by the app's own code. Needs chromedriver and node. CHAT_SHOTS=<folder> keeps pictures.
    .venv/bin/python scripts/test_chat_page.py [part ...]        (parts: the names of the functions below, for a quicker look)
"""
import base64
import json
import os
import re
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
TMP = Path(tempfile.mkdtemp(prefix="cerys-chat-page-"))
os.environ.update(ASSISTANT_DATA_DIR=str(TMP / "data"), ASSISTANT_WORKSPACE=str(TMP / "ws"), CERYS_APP_PEER_DIR=str(TMP / "peers"), CERYS_CONFIG_DIR=str(TMP / "conf"),
                  XDG_STATE_HOME=str(TMP / "state"), XDG_RUNTIME_DIR=str(TMP / "run"), CERYS_PERMISSION_MODE="ask")
(TMP / "run").mkdir(mode=0o700)
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from server import agents, app as brain, attachments, config, db, llm, security  # noqa: E402

results: list[bool] = []
security.TOKEN, security.ALLOWED = "test-token-not-real", {""}          # the browser can't send Tailscale's header
brain.app.router.on_startup.clear()
agents._look = lambda: None
llm.M["base_url"], llm.warm = "http://127.0.0.1:9/v1", lambda cid: "off"      # never her real engine


def check(ok: bool, what: str, detail: object = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({detail})"))


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Browser:
    def __init__(self, width=390, height=844):
        port = free_port()
        self.proc = subprocess.Popen(["chromedriver", f"--port={port}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.base = f"http://127.0.0.1:{port}"
        for _ in range(100):
            try:
                self.call("GET", "/status")
                break
            except OSError:
                time.sleep(0.05)
        args = ["--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars", f"--window-size={width},{height}", "--use-fake-ui-for-media-stream",
                "--use-fake-device-for-media-stream", "--autoplay-policy=no-user-gesture-required"]
        s = self.call("POST", "/session", {"capabilities": {"alwaysMatch": {"browserName": "chrome", "goog:loggingPrefs": {"browser": "ALL"},
            "goog:chromeOptions": {"args": args, "mobileEmulation": {"deviceMetrics": {"width": width, "height": height, "pixelRatio": 2}}}}}})
        self.base += f"/session/{s['value']['sessionId']}"

    def call(self, method, path, body=None):
        req = urllib.request.Request(self.base + path, method=method, data=json.dumps(body).encode() if body is not None else None, headers={"Content-Type": "application/json"})
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=30) as r:
            return json.loads(r.read())

    def js(self, script):
        return self.call("POST", "/execute/sync", {"script": script, "args": []})["value"]

    def get(self, expression):
        return self.js(f"return {expression}")

    def wait(self, expression, seconds=8):
        end = time.time() + seconds
        while time.time() < end:
            if value := self.get(expression):
                return value
            time.sleep(0.05)
        return None

    def media(self, **features):
        self.call("POST", "/goog/cdp/execute", {"cmd": "Emulation.setEmulatedMedia", "params": {"features": [{"name": k.replace("_", "-"), "value": v} for k, v in features.items()]}})

    def size(self, width, height):
        self.call("POST", "/goog/cdp/execute", {"cmd": "Emulation.setDeviceMetricsOverride", "params": {"width": width, "height": height, "deviceScaleFactor": 2, "mobile": True}})

    def shot(self, name):
        if folder := os.environ.get("CHAT_SHOTS"):
            Path(folder, f"chat-{name}.png").write_bytes(base64.b64decode(self.call("GET", "/screenshot")["value"]))

    def errors(self):
        return [e["message"] for e in self.call("POST", "/se/log", {"type": "browser"})["value"] if e["level"] == "SEVERE" and "Failed to load resource" not in e["message"]]

    def close(self):
        try:
            self.call("DELETE", "")
        except OSError:
            pass
        self.proc.terminate()


# Stands in for /api/chat: each step is [ms to wait, event]; `hold` keeps the answer unfinished. Everything else goes to the throwaway brain.
FAKE = r"""
window.sent = []; window.real = window.fetch;
window.fetch = (url, o = {}) => {
  window.sent.push(String(url));
  if (window.away && String(url).startsWith('/api/')) return Promise.reject(new TypeError('Failed to fetch'));
  if (!String(url).startsWith('/api/chat')) return window.real(url, o);
  window.lastBody = JSON.parse(o.body);
  const { events, hold } = window.next || { events: [[0, { type: 'token', text: 'Fine.' }]] }; window.next = null;
  const enc = new TextEncoder();
  return Promise.resolve(new Response(new ReadableStream({ async start(c) {
    if (o.signal) o.signal.addEventListener('abort', () => { try { c.error(new DOMException('stop', 'AbortError')); } catch {} });
    window.more = (ev) => c.enqueue(enc.encode('data: ' + JSON.stringify(ev) + '\n\n'));
    for (const [ms, ev] of events) { if (ms) await new Promise((r) => setTimeout(r, ms)); window.more(ev); }
    if (!hold) { window.more({ type: 'done', timings: {} }); c.close(); }
  } }), { status: 200 }));
};
S.speak = false; showView('chat'); return 1"""


def step(name, done=None, ok=True, status="Working"):
    events = [[0, {"type": "tool", "phase": "start", "name": name, "status": status}]]
    return events + ([[0, {"type": "tool", "phase": "done", "name": name, "ok": ok, "summary": done}]] if done else [])


def token(text):
    return [[0, {"type": "token", "text": text}]]


def say(text, events, hold=False):
    b.js(f"next = {{ events: {json.dumps(events)}, hold: {json.dumps(hold)} }}; sendMessage({json.dumps(text)}); return 1")
    if not hold:
        b.wait("S.phase === 'idle' && !S.chatAbort")


def fresh():
    b.js("interrupt(); clearChat(); renderEmpty(); return 1")


def reload():
    b.js("location.reload(); return 1")
    b.wait("document.readyState === 'complete' && typeof showView === 'function' && S.cid")
    b.js(FAKE)


SAME_COLOURS = r"""
const fs = require('fs'), [appFile, brainFile, names] = process.argv.slice(1);
const cut = (src, from) => { const a = src.indexOf(from); let d = 0, i = src.indexOf('{', a); const s = i; do { d += { '{': 1, '}': -1 }[src[i]] || 0; i++; } while (d); return src.slice(a, i); };
const app = fs.readFileSync(appFile, 'utf8'), brain = fs.readFileSync(brainFile, 'utf8');
const kind = new Function(cut(app, 'function toolKind') + '; return toolKind;')();
const list = brain.slice(brain.indexOf('const REGIONS = ['), brain.indexOf('];', brain.indexOf('const REGIONS = [')) + 2);
const region = new Function(list + ' const R = Object.fromEntries(REGIONS.map((r) => [r.id, r.key])); ' + cut(brain, 'function toolRegion') + '; return toolRegion;')();
console.log(JSON.stringify(JSON.parse(names).filter((n) => kind(n) !== region(n))));
"""


def colours():
    names = re.findall(r"(\w+): '", re.search(r"const TOOL_LABEL = \{(.*?)\};", (ROOT / "web/app.js").read_text(), re.S)[1])
    names += list(llm.tools.REGISTRY) + ["screenshot", "rag_search", "python", "module.open", "ask_peer", "something_new"]
    r = subprocess.run(["node", "-e", SAME_COLOURS, str(ROOT / "web/app.js"), str(ROOT / "web/brain.js"), json.dumps(names)], capture_output=True, text=True)
    check(r.stdout.strip() == "[]" and len(names) > 40, "every step has the colour her brain lights up in for it", r.stdout + r.stderr[-300:])


def empty_and_typing():
    check(b.wait("document.querySelectorAll('#messages .empty button').length === 4"), "an empty chat offers four things to ask")
    check(b.get("[3, 8, 14, 19, 23].map(greeting).join('|')") == "Still up?|Morning.|Afternoon.|Evening.|Still up?" and b.get("document.querySelector('.empty .hello').textContent === greeting()"), "and opens with a word that fits the hour")
    check(not b.get("/\\bboss\\b/i.test(document.documentElement.innerHTML)"), "nobody is called boss, and she has one name")
    b.shot("new")
    check(b.get("$('#toLatest').hidden && msgs.scrollTop === 0"), "and starts at its top")
    shown = "['voiceChat', 'sendBtn'].map((id) => getComputedStyle($('#' + id)).display !== 'none')"
    check(b.get(shown) == [True, False], "nothing typed: voice chat, no send button", b.get(shown))
    b.js("const t = $('#textInput'); t.value = 'a longer thought '.repeat(12); t.dispatchEvent(new Event('input')); return 1")
    check(b.get(shown) == [False, True] and b.get("$('#textInput').clientHeight") > 80, "typing: the send button, and room for the words", b.get("$('#textInput').clientHeight"))
    enter = "$('#textInput').dispatchEvent(new KeyboardEvent('keydown', {{ key: 'Enter', shiftKey: {}, bubbles: true, cancelable: true }})); return 1"
    b.js(enter.format("true"))
    check(b.get("!document.querySelector('.msg.user')"), "shift and enter doesn't send")
    b.js(enter.format("false"))
    check(b.wait("document.querySelector('.msg.user') && S.phase === 'idle'") and b.get("lastBody.text").startswith("a longer thought"), "the keyboard's send key does")
    check(b.get(shown) == [True, False] and b.get("$('#textInput').value === '' && $('#textInput').clientHeight < 60"), "and the composer is empty again")
    fresh()
    b.js("document.querySelectorAll('#messages .empty button')[1].click(); return 1")
    check(b.wait("S.phase === 'idle' && document.querySelector('.msg.user')") and b.get("lastBody.text") == "What's in the news today?", "a suggestion is asked with one tap")


def thread():
    fresh()
    say("look", step("web_search", "Searched <b>the</b> web") + step("read_note", "No such note", ok=False) + step("run_command"), hold=True)
    b.wait("document.querySelectorAll('.chip').length === 3")
    b.shot("thread")
    check(b.get("document.querySelectorAll('.trail').length") == 1, "what she does is one thread")
    check(b.get("[...document.querySelectorAll('.chip')].map((c) => c.dataset.kind + c.className)") == ["webchip", "memorychip failed", "handschip running"], "a node each, by kind, and how it went",
          b.get("[...document.querySelectorAll('.chip')].map((c) => c.dataset.kind + c.className)"))
    check(b.get("getComputedStyle(document.querySelector('.msg.assistant.pending')).display") == "none", "a running step says it all: no second 'Thinking'")
    check(b.get("getComputedStyle($('#talk')).display !== 'none' && $('#talk').getAttribute('aria-label')") == "Stop", "the button stops her")
    b.js("more({ type: 'token', text: 'Hm <img src=x onerror=window.bad=1> [chuckle] done' }); return 1")
    b.wait("document.querySelector('.msg.assistant').innerText.includes('done')")
    check(b.get("!document.querySelector('#messages img, #messages .chip b') && !window.bad && document.querySelector('.chip').textContent.includes('<b>')"), "her words and a step's are only ever text")
    b.js("$('#talk').click(); return 1")
    check(b.wait("S.phase === 'idle' && !document.querySelector('.chip.running, .pending')"), "stopped: nothing keeps glowing")
    fresh()
    say("a lot", step("list_dir", "Looked") * 4 + step("read_file", "No", ok=False) + step("run_command", "Ran") + token("Done."))
    seen = "[...document.querySelectorAll('.chip')].filter((c) => c.offsetParent).map((c) => c.textContent)"
    check(b.get(seen) == ["Took 6 steps", "No"], "a long thread folds, what failed stays in sight", b.get(seen))
    b.js("document.querySelector('.trail-more').click(); return 1")
    check(len(b.get(seen)) == 7 and b.get("document.querySelector('.trail-more').getAttribute('aria-expanded')") == "true", "a tap opens it", b.get(seen))


def scrolling():
    fresh()
    say("tell me", token("One line of it.\n" * 60), hold=True)
    b.wait("document.querySelector('.msg.assistant').innerText.length > 800")
    end = "msgs.scrollHeight - msgs.scrollTop - msgs.clientHeight < 3"
    check(b.wait(end), "it follows her words")
    b.js("msgs.scrollTop = 100; return 1")
    check(b.wait("!$('#toLatest').hidden"), "scrolled up to read: a way back shows")
    b.js("more({ type: 'token', text: 'And more.\\n'.repeat(5) }); return 1")
    time.sleep(0.2)
    check(b.get("msgs.scrollTop") == 100, "and new words don't pull you down", b.get("msgs.scrollTop"))
    b.js("$('#toLatest').click(); return 1")
    check(b.wait(end) and b.get("$('#toLatest').hidden"), "one tap goes back to the newest")
    b.js("interrupt(); return 1")


def card():
    fresh()
    pid = db.add_pending("run_command", {"command": "echo '<i>hi</i>'", "cwd": "~"}, None)
    ask = {"type": "pending", "id": pid, "tool": "run_command", "args": {"command": "echo '<i>hi</i>'", "cwd": "~"}}
    say("run it", step("run_command") + [[0, ask]] + token("Your call."))
    card_ = "document.querySelector('#messages .pending-card')"
    check(b.get(f"{card_}.querySelector('.pending-title').textContent") == "Run this command?" and b.get(f"{card_}.querySelector('code').textContent") == "echo '<i>hi</i>'", "the card shows the exact command")
    b.shot("card")
    before = b.get(f"{card_}.offsetHeight")
    b.js(f"{card_}.querySelector('.primary').click(); return 1")
    check(b.get(f"{card_}.querySelector('.primary').textContent") == "Tap again to confirm" and not b.get("sent.some((u) => u.includes('/confirm'))"), "one tap runs nothing")
    check(b.get(f"{card_}.offsetHeight") == before, "and the card keeps its size", (before, b.get(f"{card_}.offsetHeight")))
    b.js(f"{card_}.querySelector('.secondary').click(); return 1")
    check(b.wait("document.querySelector('#messages .decided')") and pid not in [p["id"] for p in db.list_pending()], "cancel cancels it at home too")
    check(b.get("!document.querySelector('.chip.waiting')"), "and its step stops waiting")


def recording():
    fresh()
    b.js("sent.length = 0; $('#talk').click(); return 1")
    check(b.wait("S.phase === 'recording'"), "a tap on the mic records")
    check(b.wait("$('#recTime').textContent === '0:01'", 4) and b.get("getComputedStyle($('#textInput')).display") == "none", "the capsule shows the time")
    b.shot("recording")
    b.js("window.track = recStream.getTracks()[0]; $('#recCancel').click(); return 1")
    check(b.wait("track.readyState === 'ended'") and b.get("S.phase") == "idle", "cancel closes the mic")
    time.sleep(0.3)
    check(not b.get("sent.some((u) => /stt|chat/.test(u))") and b.get("!document.querySelector('.msg')"), "and nothing was sent", b.get("sent"))
    b.js("$('#talk').click(); return 1")
    b.wait("S.phase === 'recording'")
    b.js("window.track = recStream.getTracks()[0]; $('#newChat').click(); return 1")
    check(b.wait("track.readyState === 'ended'"), "a new chat closes it too")
    b.wait("document.querySelector('.empty')")


def away():
    fresh()
    b.js("away = true; return 1")
    say("did it come?", [], hold=True)
    check(b.wait("document.querySelector('.msg.user.held') && !$('#offlineBanner').hidden"), "home is away: the message is held, and it says so")
    check(b.get("!!$('#offlineBanner').closest('.dock')"), "right where you type")
    check("did it come?" not in b.get("JSON.stringify(localStorage)"), "what you typed isn't stored on the phone")
    b.shot("away")
    b.js("next = null; away = false; scheduleReconnect(true); return 1")
    check(b.wait("!document.querySelector('.held') && document.querySelector('.msg.assistant') && $('#offlineBanner').hidden"), "back home: it sends by itself")


def answers():
    fresh()
    b.js("window.copied = null; Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async (t) => { copied = t; } } }); return 1")
    say("hello", token("[chuckle] Two things. [sarcastic] Great."))
    check(b.get("copied") is None, "nothing goes to the clipboard by itself")
    b.js("document.querySelector('.after .copy').click(); return 1")
    check(b.wait("copied") == "Two things. Great.", "copy takes her words, without the cues", b.get("copied"))
    check(b.get("/^First word \\d/.test(document.querySelector('.after .timing').textContent)"), "and how long it took is beside it")
    cid = db.new_conversation("From before")
    db.add_message(cid, "user", "is it on?")
    db.add_message(cid, "assistant", "It is.")
    b.js(f"loadConversation({cid}); return 1")
    check(b.wait("document.querySelector('.msg.assistant')?.textContent === 'It is.' && document.querySelectorAll('.after').length === 1"), "a chat from before looks the same")


LONG = "\n".join(f"line_{i} = {i}" for i in range(84))
WORDS = f"""Sure. Set `speed` in **config/settings.toml**, then restart `cerys`. [chuckle]

## What changes

1. Open the file and find the `[tts]` part, which is the one for my voice
2. Then:
   - set `speed` to *1.1*
   - keep `voice` as it is
3. Read [the docs](https://docs.example.org/tts?x=1) if you like

```python
def pick(rows, i):
    \"\"\"Return <b>one</b> row, [sigh] and a very long line that has to scroll inside its own block.\"\"\"
    return rows[i] * 2  # arr[index]
```

- [x] tried it
- [ ] told you

| Mode | Who can read it | Good for |
|------|:---------------:|---------:|
| `600` | only you | secrets, keys and everything private |
| `644` | everyone | web pages |

> Quoted, on
> two lines.

That is all."""


def words():
    fresh()
    b.js("window.copied = null; Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async (t) => { copied = t; } } }); return 1")
    say("how?", token(WORDS))
    msg = "document.querySelector('.msg.assistant')"
    q = lambda sel: f"{msg}.querySelector({json.dumps(sel)})"  # noqa: E731
    check(b.get(f"[...{msg}.children].map((e) => e.className || e.tagName)") == ["P", "head big", "OL", "code", "UL", "table", "BLOCKQUOTE", "P"], "her Markdown becomes blocks", b.get(f"[...{msg}.children].map((e) => e.className || e.tagName)"))
    check(not b.get(f"/[*`#|]|\\[tts\\]\\(/.test({msg}.innerText.replace(/\\* 2|# arr|\\*chuckles\\*/g, ''))"), "with no symbols left over", b.get(f"{msg}.innerText"))
    check(b.get(f"{q('p code')}.textContent") == "speed" and b.get(f"getComputedStyle({q('p code')}).color === getComputedStyle({q('.tip') + '||document.body'}).color") is False, "the little highlight is there")
    colour = "(() => {{ const e = document.createElement('i'); e.style.color = 'var({})'; document.body.append(e); const c = getComputedStyle(e).color; e.remove(); return c; }})()"
    check(b.get(f"getComputedStyle({q('p code')}).color") == b.get(colour.format("--accent-2")), "in mint, as in Cerys Desktop")
    check(b.wait(f"{q('.code .hljs-keyword')}?.textContent === 'def'") and b.get(f"getComputedStyle({q('.code .hljs-keyword')}).color") == b.get(colour.format("--brain-think")), "code has its colours")
    code = WORDS.split("```python\n")[1].split("\n```")[0]
    check(b.get(f"{q('.code pre code')}.textContent") == code, "and is exactly the code, brackets and tags too", b.get(f"{q('.code pre code')}.textContent"))
    ticks = f"[...{msg}.parentElement.querySelectorAll('.copy .done')].filter((e) => getComputedStyle(e).display !== 'none').length"
    check(b.get(ticks) == 0, "no tick before anything is copied", b.get(ticks))
    gaps = b.get(f"[...{msg}.children].slice(1).map((e, k) => Math.round(e.getBoundingClientRect().top - {msg}.children[k].getBoundingClientRect().bottom))")
    check(min(gaps) >= 6, "there is room between the blocks", gaps)
    b.js(f"{q('.code .copy')}.click(); return 1")
    check(b.wait("copied") == code and b.wait(f"{ticks} === 1"), "its Copy takes exactly the code, and says so", b.get("copied"))
    b.js("copied = null; document.querySelector('.after .copy').click(); return 1")
    check(b.wait("copied") == WORDS.replace(" [chuckle]", " ").replace("`.  \n", "`. \n").replace("`. \n", "`. \n"), "the answer's Copy takes what she wrote", b.get("copied"))
    check(b.get(f"{q('a')}.href") == "https://docs.example.org/tts?x=1" and b.get(f"{q('a')}.target + {q('a')}.rel") == "_blanknoopener noreferrer" and b.get(f"{q('a .host')}.textContent") == "docs.example.org", "a link opens outside, and says where it goes")
    pre = q(".code pre")
    b.js(f"{q('tbody td')}.textContent = 'x'.repeat(9); {q('tr')}.append(...Array.from({{ length: 4 }}, () => {q('th')}.cloneNode(true))); return 1")
    check(b.get(f"{pre}.scrollWidth > {pre}.clientWidth && {q('.table')}.scrollWidth > {q('.table')}.clientWidth && msgs.scrollWidth <= msgs.clientWidth"), "wide code and tables scroll by themselves, not the page", b.get(f"[{pre}.scrollWidth, {pre}.clientWidth, {q('.table')}.scrollWidth, {q('.table')}.clientWidth, msgs.scrollWidth, msgs.clientWidth]"))
    b.js(f"{q('.code .wrap')}.click(); return 1")
    check(b.get(f"{pre}.scrollWidth <= {pre}.clientWidth && {q('.code .wrap')}.getAttribute('aria-pressed')") == "true", "and long lines can wrap")
    b.js(f"{q('.code .wrap')}.click(); return 1")
    check(b.get("!document.querySelector('.msg .tip')") and b.get("getComputedStyle(document.querySelector('.msg.assistant'), '::after').content") == "none", "nothing glows once she is done")

    fresh()
    say("long", token(f"Here:\n\n```toml\n{LONG}\n```\n\nDone."))
    more = q(".code-more")
    check(b.get(f"{more}.textContent") == "Show all 84 lines" and b.get(f"{pre}.clientHeight") < 450, "a long block folds", (b.get(f"{more}.textContent"), b.get(f"{pre}.clientHeight")))
    b.js(f"{more}.click(); return 1")
    check(b.get(f"{more}.textContent") == "Show less" and b.get(f"{pre}.clientHeight") > 1500, "and opens with a tap")

    fresh()
    evil = "<img src=x onerror=window.bad=1>"
    say("evil", token(f"{evil} **{evil}** `{evil}` [{evil}](javascript:window.bad=1) ![x](https://e.example/a.png)\n\n```{evil}\n{evil}\n```\n\n```html\n{evil}\n```\n\n| {evil} |\n|---|\n| {evil} |"))
    b.wait(f"{q('.code .hljs-tag')}")
    time.sleep(0.2)
    check(b.get(f"!{q('img, script, [onerror]')} && !window.bad && ![...{msg}.querySelectorAll('a')].some((a) => !a.href.startsWith('https://e.example/'))"), "nothing of hers becomes HTML, and no picture is fetched", b.get(f"{msg}.innerHTML"))

    fresh()
    say("slowly", token("First *part*.\n\n```js\nconst a = [1"), hold=True)
    b.wait(q(".code.open"))
    b.js(f"window.kept = [{msg}.children[0], {q('.code')}]; more({{ type: 'token', text: ', 2];\\nlet b' }}); return 1")
    b.wait(f"{q('.code code')}.textContent.endsWith('let b')")
    check(b.get(f"kept[0] === {msg}.children[0] && kept[1] === {q('.code')}"), "while she writes, what is finished stays as it is")
    check(b.get(f"{q('.code-top .tip')} && getComputedStyle({q('.code .copy')}).display") == "none", "the glowing dot is on the block, and Copy waits until it is done")
    b.js("more({ type: 'token', text: ' = 1;\\n```\\nAnd **bo' }); return 1")
    b.wait(f"{q('strong')}?.textContent === 'bo'")
    check(b.get(f"{q('.code')} === kept[1] && !{q('.code.open')} && {msg}.lastElementChild.lastElementChild.className") == "tip", "half a bold word is bold already, with the dot right behind it")
    check(b.get(f"{q('strong .in')} && getComputedStyle({q('strong .in')}).animationName") == "ink", "new words fade in")
    b.shot("writing")
    b.js("$('#talk').click(); return 1")
    check(b.wait("S.phase === 'idle' && !document.querySelector('.tip')") and b.get(f"{q('strong')}.textContent") == "bo", "stopped half-way, it stays readable")

    b.js("window.said = []; window.keptEnqueue = speaker.enqueue; speaker.enqueue = (t) => said.push(t); S.speak = true; return 1")
    say("aloud", token("Here is one:\n\n") + token("```python\nprint(1)\n") + token("```\n\nIt prints `one` thing, see [the docs](https://e.example/a).\n\n| a | b |\n|--|--|\n| 1 | 2 |\n"))
    b.js("S.speak = false; speaker.enqueue = keptEnqueue; return 1")
    check(" ".join(" ".join(b.get("said")).split()) == "Here is one: The code is in the chat. It prints one thing, see the docs.", "read aloud, code and tables are only mentioned, once", b.get("said"))

    for lang, src, cls in (("cobol", "MOVE 1 TO A.", "keyword"), ("haskell", "data A = B Int", "keyword"), ("nosuchlang", "a b c", None)):
        fresh()
        say(lang, token(f"```{lang}\n{src}\n```"))
        ok = b.wait(f"{q('.code .hljs-' + cls)}") if cls else b.get(f"{q('.code code')}.textContent") == src
        check(ok, f"{lang}: " + ("its grammar comes when it is needed" if cls else "a language nobody knows stays plain"), b.get(f"{msg}.innerHTML"))

    cid = db.new_conversation("Older")
    db.add_message(cid, "user", "how?")
    db.add_message(cid, "assistant", WORDS)
    db.add_message(cid, "user", "and?")
    db.add_message(cid, "assistant", "Half a **thought\n\n```sh\nls -", partial=True)
    b.js(f"loadConversation({cid}); return 1")
    check(b.wait(f"document.querySelectorAll('.msg.assistant .hljs-keyword, .msg.assistant .hljs-built_in').length > 1") and b.get("document.querySelectorAll('.msg.assistant')[1].lastElementChild.className") == "partial-note" and b.get("!document.querySelector('.msg .in, .msg .tip')"), "older and interrupted answers look the same, and don't fade")


def made():
    fresh()
    cid = db.new_conversation("With files")

    def keep(name, data):
        meta = attachments.STORE.save(name, data)
        db.add_message(cid, "tool", "Made it.", tool_call_id="c1", name="make_attachment", attachment=meta)
        return meta
    db.add_message(cid, "user", "make me a csv")
    csv = keep("books & more.csv", 'title,author\n"One, two",<b>Ann</b>\n' + "x,y\n" * 3)
    db.add_message(cid, "assistant", "Here it is.")
    b.js(f"S.cid = {cid}; sent.length = 0; return 1")
    say("make me a csv", step("make_attachment", "Made a file") + [[0, {"type": "attachment", **csv}]] + token("Here `it` is."))
    order = "[...msgs.children].slice(-4).map((e) => e.className.split(' ').pop())"
    check(b.get(order) == ["trail", "assistant", "file-card", "after"], "the card is under her words, what she did above them", b.get(order))
    card_ = "document.querySelector('.file-card')"
    check(b.get(f"{card_}.innerText").split("\n")[:2] == ["books & more.csv", f"Table (CSV), {csv['size']} B"], "with its name, kind and size", b.get(f"{card_}.innerText"))
    check(b.wait(f"sent.filter((u) => u === '/api/attachments/{csv['id']}').length === 1"), "the file is fetched before they tap", b.get("sent"))
    b.shot("file")

    b.js("""window.shared = []; window.refuse = () => false;
      Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async (t) => { copied = t; } } });
      Object.defineProperty(navigator, 'canShare', { configurable: true, value: (d) => !refuse(d.files[0]) });
      Object.defineProperty(navigator, 'share', { configurable: true, value: async (d) => { shared.push([d.files[0].name, d.files[0].type, await d.files[0].text(), Object.keys(d).join()]); } });
      window.clicked = []; HTMLAnchorElement.prototype.click = function () { clicked.push(this.download); }; return 1""")
    b.js(f"{card_}.querySelector('.file-save').click(); return 1")
    check(b.wait("shared.length") and b.get("shared[0]") == ["books & more.csv", "text/csv", attachments.STORE.path(csv["id"]).read_text(), "files"], "Save opens the share sheet with the file and nothing else", b.get("shared"))
    check(b.wait(f"{card_}.querySelector('.file-save').textContent === 'Saved'") and not b.get("clicked"), "and never downloads on a phone")
    b.js(f"refuse = (f) => f.type !== 'text/plain'; {card_}.querySelector('.file-save').click(); return 1")
    check(b.wait("shared.length === 2") and b.get("shared[1].slice(0, 2)") == ["books & more.csv", "text/plain"], "a kind that can't be shared goes as text, under its own name", b.get("shared"))
    b.js(f"window.copied = null; refuse = () => true; {card_}.querySelector('.file-save').click(); return 1")
    check(b.wait("copied") and b.wait(f"{card_}.querySelector('.file-save').textContent === 'Copied instead'"), "and if nothing can be shared, it is copied", b.get(f"{card_}.innerText"))
    b.js("window.realMedia = matchMedia; window.matchMedia = (q) => (/coarse/.test(q) ? { matches: false } : realMedia(q)); return 1")
    b.js(f"{card_}.querySelector('.file-save').click(); return 1")
    check(b.wait("clicked.length === 1") and b.get("clicked[0]") == "books & more.csv" and b.get("shared.length") == 2, "on a computer it is a download", b.get("clicked"))
    b.js("window.matchMedia = realMedia; return 1")

    b.js(f"{card_}.querySelector('.file-open').click(); return 1")
    check(b.wait("$('#fileSheet').open && document.querySelectorAll('#fileBody td').length === 8") and b.get("document.querySelector('#fileBody td').textContent + document.querySelectorAll('#fileBody td')[1].textContent") == "One, two<b>Ann</b>", "a tap shows a table as a table", b.get("$('#fileBody').innerHTML"))
    b.shot("file-open")
    b.js("$('#fileKeep').click(); return 1")
    check(b.wait("/books & more.csv/.test($('#fileMsg').textContent)") and (config.FILES_DIR / "books & more.csv").exists(), "Keep in Files keeps a copy", b.get("$('#fileMsg').textContent"))
    b.js("$('#fileClose').click(); return 1")
    check(b.get("!$('#fileSheet').open") and b.wait("!$('#fileBody').childNodes.length"), "and it closes again")

    page = '<img src=x onerror="window.bad=1"><script>window.bad=1</script>'
    for name, text, expect in (("page.html", page, "document.querySelector('#fileBody .code .hljs-tag')"), ("draw.svg", page, "document.querySelector('#fileBody .code code')"), ("notes.md", f"# Hi\n\n- a `b`\n\n{page}", "document.querySelector('#fileBody ul code')"),
                               ("plain.txt", page + "\n**x**", "document.querySelector('#fileBody .file-plain')?.textContent.includes('**x**')"), ("odd.bin", b"\x00\x01", "/can.t be shown/.test($('#fileBody').textContent)")):
        meta = keep(name, text)
        b.js(f"ChatFiles.card({json.dumps(meta)}).querySelector('.file-open').click(); return 1")
        if not b.wait(expect) or b.get("!!document.querySelector('#fileBody img, #fileBody script, #fileBody iframe') || !!window.bad"):
            check(False, f"{name} is shown safely", b.get("$('#fileBody').innerHTML"))
        b.js("$('#fileClose').click(); return 1")
    check(True, "pages and drawings are shown as code, never opened; Markdown formatted; other kinds say so")

    gone = keep("old.txt", "x")
    attachments.STORE.delete([gone["id"]])
    b.js(f"loadConversation({cid}); return 1")
    check(b.wait("document.querySelectorAll('.file-card').length === 7") and b.get("[...msgs.children].map((e) => e.className.split(' ').pop()).slice(0, 5).join()") == "user,assistant,file-card,after,file-card", "opened again, the cards are where they were", b.get("[...msgs.children].map((e) => e.className)"))
    check(b.get("document.querySelector('.file-card.gone').innerText.replace('\\n', ' ')") == "old.txt Not kept any more" and b.get("!document.querySelector('.file-card.gone .file-save')"), "and one that is gone says so")


def extras():
    fresh()
    cid = db.new_conversation("Harbour <b>notes</b>")
    db.add_message(cid, "user", "what is a bollard?")
    db.add_message(cid, "assistant", "A [chuckle] **post** for ropes.")
    b.js(f"loadConversation({cid}); return 1")
    b.wait("document.querySelector('.after .again')")
    again = "[...document.querySelectorAll('.after .again')].filter((e) => e.offsetParent).length"
    say("and a cleat?", step("web_search", "Searched") + token("A fitting.") + [[0, {"type": "sources", "items": [{"host": "boats.example", "url": "https://boats.example/a"}, {"host": "x", "url": "javascript:window.bad=1"}]}]])
    check(b.get("[...document.querySelectorAll('.sources a')].map((a) => [a.textContent, a.href, a.target, a.rel, !!a.querySelector('img')])") == [["boats.example", "https://boats.example/a", "_blank", "noopener noreferrer", False]], "an answer from the web names its sites", b.get("document.querySelector('.sources')?.outerHTML"))
    check(b.get(again) == 1, "only the last answer can be tried again", b.get(again))
    b.js("next = { events: [[0, { type: 'token', text: 'A better answer.' }]] }; [...document.querySelectorAll('.again')].pop().click(); return 1")
    check(b.wait("msgs.lastElementChild.previousElementSibling?.textContent === 'A better answer.' && S.phase === 'idle'") and b.get("lastBody") == {"conversation_id": b.get("S.cid"), "again": True} and b.get("[...document.querySelectorAll('.msg.user')].map((e) => e.textContent)") == ["what is a bollard?", "and a cleat?"]
          and not b.get("document.querySelector('.sources')"), "Try again: the old answer goes, a new one comes, their message stays once", b.get("lastBody"))

    b.js("openDrawer(); const f = $('#findChats'); f.value = 'bollard'; f.dispatchEvent(new Event('input')); return 1")
    check(b.wait("document.querySelector('.recent-item.found')?.innerText.includes('You: what is a bollard?')") and b.get("document.querySelector('.found-title').textContent") == "Harbour <b>notes</b>", "search finds a conversation by its words", b.get("$('#recentList').innerText"))
    b.shot("search")
    b.js("newConversation(); return 1")
    b.wait(f"S.cid !== {cid}")
    b.js("document.querySelector('.recent-item.found').click(); return 1")
    check(b.wait(f"S.cid === {cid} && document.querySelector('.msg.hit')?.textContent.includes('bollard')"), "and opens it at that place")
    check("bollard" not in b.get("JSON.stringify([localStorage, sent])"), "what they looked for is in no address and not stored", b.get("sent"))
    b.js("$('#findChats').value = ''; findChats(); return 1")

    b.js("""window.shared = []; Object.defineProperty(navigator, 'canShare', { configurable: true, value: () => true });
      Object.defineProperty(navigator, 'share', { configurable: true, value: async (d) => { shared.push([d.files[0].name, await d.files[0].text()]); } }); showView('settings'); return 1""")
    b.wait("[...document.querySelectorAll('.item.conv')].some((e) => e.textContent.includes('Harbour') && e.querySelector('.conv-save'))")
    b.js("[...document.querySelectorAll('.item.conv')].find((e) => e.textContent.includes('Harbour')).querySelector('.conv-save').click(); return 1")
    b.wait("shared.length")
    got = b.get("shared[0]") or ["", ""]
    check(got[0] == "Harbour b notes b.md" and "**You:** what is a bollard?" in got[1] and "**Cerys:** A **post** for ropes." in got[1], "a whole chat can be saved as Markdown", got)
    b.js("showView('chat'); return 1")


def menu():
    """The conversations in the menu: whole rows that scroll, however little room is left (they were squashed on a small phone)."""
    for n in range(9):
        cid = db.new_conversation(f"Say gypsy jumping quay number {n} " + "and a long title " * (n % 3))
        db.add_message(cid, "user", f"a quay, {n}")
    squashed = "[...document.querySelectorAll('#recentList > *, #recentList .found-title')].filter((e) => e.scrollHeight > e.clientHeight + 1).length"
    tight, search, narrow = [], [], []
    for name, width, height, top, bottom in (("an Android", 411, 866, 0, 0), ("a big iPhone", 428, 926, 47, 34), ("an iPhone", 390, 844, 47, 34), ("a small phone", 360, 640, 0, 0)):
        b.size(width, height)
        b.js(f"const r = document.documentElement.style; r.setProperty('--sat', '{top}px'); r.setProperty('--sab', '{bottom}px'); $('#findChats').value = ''; $('#recentList').textContent = ''; openDrawer(); return 1")
        b.wait("document.querySelectorAll('.recent-item:not(.found)').length === 8")
        if n := b.get(squashed):
            tight.append((name, n, b.get("document.querySelector('.recent-item').clientHeight")))
        if b.get("[...document.querySelectorAll('.recent-item')].some((e) => e.getBoundingClientRect().height < 36)"):
            narrow.append(name)
        b.js("const l = $('#recentList'); l.scrollTop = l.scrollHeight; return 1")
        if not b.get("(() => { const l = $('#recentList').getBoundingClientRect(), e = $('#recentList').lastElementChild.getBoundingClientRect(); return e.bottom <= l.bottom + 1 && l.bottom <= innerHeight; })()"):
            narrow.append(name + ": the last one")
        b.shot("menu-" + name.replace(" ", "-").lower())
        b.js("const f = $('#findChats'); f.value = 'quay'; f.dispatchEvent(new Event('input')); return 1")
        b.wait("document.querySelectorAll('.recent-item.found').length > 3")
        if n := b.get(squashed):
            search.append((name, n))
    check(not tight, "no title in the menu is cut off or runs into the next, on four phones", tight)
    check(not narrow, "each is big enough for a thumb, and the last can be scrolled to", narrow)
    check(not search, "nor when looking through them", search)
    b.js("const r = document.documentElement.style; r.removeProperty('--sat'); r.removeProperty('--sab'); $('#findChats').value = ''; findChats(); closeDrawer(); return 1")
    b.size(390, 844)


def voice():
    pixels = "(() => { const c = $('#vcThread'); return [...c.getContext('2d').getImageData(0, 0, c.width, c.height).data].reduce((a, v, i) => (a * 31 + v * (i % 97)) % 1e9, 7); })()"
    b.js("VC.on = true; document.body.classList.add('voice-on'); setVoiceState('hearing'); VC.lvl = .8; return 1")
    time.sleep(0.4)
    check(b.get("getComputedStyle($('#composer')).display === 'none' && getComputedStyle($('#voicePanel')).display === 'flex'"), "voice chat takes the composer's place")
    first = b.get(pixels)
    time.sleep(0.2)
    check(first != 7 and first != b.get(pixels), "its thread moves")
    b.shot("voice")
    b.js("showView('settings'); return 1")
    time.sleep(0.2)
    first = b.get(pixels)
    time.sleep(0.2)
    check(first == b.get(pixels), "and rests when the chat isn't on screen")
    b.media(prefers_reduced_motion="reduce")
    b.js("showView('chat'); setVoiceState('speaking'); return 1")
    time.sleep(0.3)
    first = b.get(pixels)
    time.sleep(0.2)
    check(first != 7 and first == b.get(pixels), "with reduced motion it is one still picture")
    b.js("stopVoiceChat(); return 1")
    check(b.wait("getComputedStyle($('#composer')).display === 'block'"), "ending it brings the composer back")
    say("still", step("web_search"), hold=True)
    b.wait("document.querySelector('.chip.running')")
    check(b.get("getComputedStyle(document.querySelector('.chip.running'), '::before').animationName") == "none", "and no node pulses")
    b.js("interrupt(); return 1")
    b.media(prefers_reduced_motion="no-preference")


def fits():
    bad = []
    say("a" * 90, step("web_search", "Searched " + "x" * 80) + token("y" * 120 + " `" + "z" * 90 + "`\n\n" + WORDS + "\n\n- " + "w" * 90 + "\n\n[" + "l" * 60 + "](https://" + "h" * 50 + ".example/)"))
    b.js("$('#locationPreview').hidden = $('#photoPreview').hidden = false; $('#hint').textContent = 'Too short. Tap, talk, then tap again.'; return 1")
    for width in (320, 390, 820):
        b.size(width, 640)
        for theme in b.get("THEMES.map(([id]) => id)"):
            b.js(f"applyTheme('{theme}', false); return 1")
            pre = "document.querySelector('.msg .code pre code')"
            if b.get(f"getComputedStyle({pre}).fontSize !== '13px' || getComputedStyle({pre}).backgroundColor !== 'rgba(0, 0, 0, 0)'"):
                bad.append(("code", theme))
            if b.get("document.documentElement.scrollWidth > innerWidth || msgs.scrollWidth > msgs.clientWidth || [...document.querySelectorAll('.dock *')].some((e) => e.offsetParent && e.getBoundingClientRect().right > innerWidth)"):
                bad.append((width, theme))
    check(not bad, "nothing is wider than the screen, in nine themes and three sizes", bad)
    small = b.get("[...document.querySelectorAll('#chatView button')].filter((e) => e.offsetParent && !e.classList.contains('trail-more')).filter((e) => { const r = e.getBoundingClientRect(); return r.width < 40 || r.height < 40; }).map((e) => e.id || e.className)")
    check(not small, "every button is big enough for a thumb", small)
    unnamed = b.get("[...document.querySelectorAll('#chatView button, #chatView textarea')].filter((e) => !(e.getAttribute('aria-label') || e.textContent.trim())).map((e) => e.id || e.className)")
    check(not unnamed, "and has a name for a screen reader", unnamed)


def policy():
    """The page's Content-Security-Policy (server/app.py): what the app does works, what got in from outside doesn't. Last: it causes errors on purpose."""
    b.js("""window.refused = []; document.addEventListener('securitypolicyviolation', (e) => refused.push(e.effectiveDirective)); window.ran = false; window.did = {};
      const dot = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==';
      const load = (tag, src, ok) => new Promise((r) => { const e = document.createElement(tag); e[ok] = () => r(true); e.onerror = () => r(false); e.src = src; });
      const bytes = Uint8Array.from(atob(dot.split(',')[1]), (c) => c.charCodeAt(0));
      load('img', URL.createObjectURL(new Blob([bytes], { type: 'image/png' })), 'onload').then((v) => { did.photo = v; });
      load('img', dot, 'onload').then((v) => { did.data = v; });
      new AudioContext().audioWorklet.addModule('/voice-worklet.js').then(() => { did.mic = true; }, () => { did.mic = false; });
      navigator.serviceWorker.register('/sw.js').then(() => { did.worker = true; }, () => { did.worker = false; });
      const ws = new WebSocket(location.origin.replace('http', 'ws') + '/api/voice'); ws.onopen = ws.onclose = () => { did.voice = true; };
      return 1""")
    check(b.wait("['photo', 'data', 'mic', 'worker', 'voice'].every((k) => k in did)") and b.get("Object.values(did).every(Boolean)"), "photos, sound, the mic, the worker and voice chat are allowed", b.get("did"))
    check(b.get("refused.length") == 0, "and none of it is refused by the page's policy", b.get("refused"))
    b.js("""refused.length = 0; const s = document.createElement('script'); s.textContent = 'window.ran = true'; document.body.append(s);
      const i = document.createElement('div'); i.innerHTML = '<img src=x onerror="window.ran = true">'; document.body.append(i);
      real('https://example.invalid/?t=' + 1).catch(() => {}); new Image().src = 'https://example.invalid/t.png'; return 1""")
    check(b.wait("refused.includes('connect-src') && refused.includes('img-src') && refused.some((d) => d.startsWith('script-src'))"), "script and addresses from outside are refused", b.get("refused"))
    check(not b.get("ran"), "script that got into the page doesn't run")
    head = urllib.request.urlopen(url).headers
    check("frame-ancestors 'none'" in head["Content-Security-Policy"] and head["X-Content-Type-Options"] == "nosniff", "and nobody can put the app in a frame")


def pictures():
    """What she looked at, while she answers and when the conversation is opened again."""
    import io
    from PIL import Image
    from server import images

    def stored(w, h, colour):
        out = io.BytesIO()
        Image.new("RGB", (w, h), colour).save(out, "JPEG")
        return images.save(out.getvalue())
    wide, tall = stored(1280, 800, "#2a5a8a"), stored(780, 1688, "#8a5a2a")
    fresh()
    say("how does it look?", step("look_at", "Looked at index.html (desktop)") + [[0, {"type": "picture", "image": wide, "words": "index.html (desktop)"}], [0, {"type": "picture", "image": tall, "words": "index.html <b>(phone)</b>"}]] + token("Both are fine."))
    check(b.wait("[...document.querySelectorAll('.shots img')].filter((i) => i.naturalWidth).length === 2"), "what she saw is in the chat")
    check(b.get("document.querySelectorAll('.shots').length === 1 && document.querySelector('.msg.assistant').nextElementSibling.className") == "shots", "in one row under her answer", b.get("document.querySelector('.msg.assistant').nextElementSibling.className"))
    check(b.get("document.querySelectorAll('.shot b').length") == 0, "its words are only text")
    check(b.get("document.documentElement.scrollWidth <= innerWidth"), "and the page gets no wider")
    b.shot("pictures")
    b.js("document.querySelectorAll('.shot')[1].click(); return 1")
    check(b.wait("$('#fileSheet').open && document.querySelector('.file-picture')?.naturalWidth === 780"), "a tap shows it whole, with Save")
    check(b.get("$('#fileKeep').hidden"), "it isn't a file of hers")
    b.shot("picture-open")
    b.js("$('#fileSheet').close(); return 1")
    fresh()
    say("show me a cardinal", step("show_image", "Showed a picture: cardinal") + [[0, {"type": "picture", "image": wide, "words": "Cardinal <b>x</b>, birds.example", "web": True}]] + token("A male one."))
    size = "(() => { const i = document.querySelector('.shot.web img'); return i && i.naturalWidth ? [i.naturalWidth, i.clientWidth, i.clientHeight] : null; })()"
    check(b.wait(f"{size}?.[0] === 1280") and b.get(size)[1] > 330 and abs(b.get(size)[1] / b.get(size)[2] - 1.6) < 0.02, "a picture she found for them is as wide as the chat, and whole", b.get(size))
    check(b.get("document.querySelectorAll('.shot b').length") == 0 and b.get("document.documentElement.scrollWidth <= innerWidth"), "its title is only text, and the page gets no wider")
    b.shot("picture-web")
    fresh()
    say("a tall one", step("show_image", "Showed a picture") + [[0, {"type": "picture", "image": tall, "words": "Tall", "web": True}]] + token("There."))
    check(b.wait(f"{size}?.[0] === 780") and b.get(size)[2] <= 360 and abs(b.get(size)[1] / b.get(size)[2] - 780 / 1688) < 0.02, "a tall one fits on the screen, whole too", b.get(size))
    b.shot("picture-web-tall")
    cid = db.new_conversation("Looked")
    db.add_message(cid, "user", "show me")
    db.add_message(cid, "assistant", "", tool_calls=[{"id": "c1", "type": "function", "function": {"name": "look_at", "arguments": "{}"}}])
    db.add_message(cid, "tool", llm._wrap_tool_output("look_at", "Looked at shop.html (phone): 390x844."), tool_call_id="c1", name="look_at", image=wide)
    db.add_message(cid, "assistant", "There.")
    b.js(f"loadConversation({cid}); return 1")
    check(b.wait("document.querySelector('.shot img')?.naturalWidth === 1280") and b.get("document.querySelector('.shot-words').textContent") == "shop.html (phone)", "opened again: the picture is there", b.get("document.querySelector('.shot-words')?.textContent"))
    db.delete_conversation(cid)
    check(images.path(wide) is None, "deleted with its conversation")


def skill():
    """The skills in Settings and behind "/"."""
    fresh()
    b.js("showView('settings'); return 1")
    check(b.wait("document.querySelectorAll('.item.skill').length > 8"), "the built-in skills are listed")
    b.js("$('#skillNew').click(); $('#skillName').value = 'Plant Care'; $('#skillWhen').value = 'Look after the plants. For anything about plants.'; $('#skillText').value = '1. Ask which plant.\\n2. Say how much water.'; return 1")
    b.shot("skill-new")
    b.js("$('#skillSave').click(); return 1")
    check(b.wait("[...document.querySelectorAll('.item.skill .skill-name')].some((e) => e.textContent === '/plant-careyours')"), "a new one is kept", b.get("$('#skillSaid').textContent + $('#skillMsg').textContent"))
    kept = TMP / "conf" / "skills" / "plant-care" / "SKILL.md"
    check(kept.is_file() and kept.stat().st_mode & 0o777 == 0o600 and kept.parent.stat().st_mode & 0o777 == 0o700, "as a file only they can read")
    b.js("document.querySelector('.item.skill').scrollIntoView(); return 1")
    b.shot("skills")
    b.js("[...document.querySelectorAll('.item.skill')].find((e) => e.textContent.includes('/research')).querySelector('input').click(); return 1")
    for _ in range(100):                           # until she has it: the list in the chat is asked for anew, and may otherwise be the one from before
        b.js("api('/api/skills').then((r) => r.json()).then((d) => { window.researchOff = !d.items.find((s) => s.name === 'research').on; }); return 1")
        if b.wait("window.researchOff === true", 0.1):
            break
    b.js("showView('chat'); const t = $('#textInput'); t.value = '/'; t.dispatchEvent(new Event('input')); return 1")
    names = "[...document.querySelectorAll('.slash .skill-name')].map((e) => e.textContent)"
    check(b.wait("!$('#slashMenu').hidden") and "/plant-care" in b.get(names), "a / in the chat offers them", b.get(names))
    check("/commit" not in b.get(names) and "/research" not in b.get(names), "not those for the Repls, nor one that is off", b.get(names))
    b.shot("slash")
    b.js("const t = $('#textInput'); t.value = '/pla'; t.dispatchEvent(new Event('input')); return 1")
    b.wait(f"{names}.length === 1")
    b.js("document.querySelector('.slash').click(); return 1")
    check(b.get("$('#textInput').value") == "/plant-care " and b.get("$('#slashMenu').hidden"), "a tap puts it in the message")
    b.js("$('#textInput').value = ''; composerState(); showView('settings'); return 1")
    b.wait("document.querySelector('.item.skill')")
    b.js("[...document.querySelectorAll('.skill-open')].find((e) => e.textContent.includes('plant')).click(); return 1")
    check(b.wait("$('#skillText').value.includes('how much water')") and not b.get("$('#skillDelete').hidden"), "their own can be changed and deleted")
    b.js("$('#skillDelete').click(); return 1")
    check(kept.is_file(), "one tap deletes nothing")
    b.js("$('#skillDelete').click(); return 1")
    check(b.wait("!$('#skillSheet').open") and not kept.exists(), "the second does")
    b.js("showView('chat'); return 1")


server = uvicorn.Server(uvicorn.Config(brain.app, host="127.0.0.1", port=0, log_level="error"))
threading.Thread(target=server.run, daemon=True).start()
while not server.started:
    time.sleep(0.02)
url = f"http://127.0.0.1:{server.servers[0].sockets[0].getsockname()[1]}/"
b = Browser()
try:
    colours()
    b.call("POST", "/url", {"url": url})
    b.js("localStorage.setItem('token', JSON.stringify('test-token-not-real')); return 1")
    reload()
    before = set(b.get("Object.keys(localStorage)"))
    parts = (empty_and_typing, thread, scrolling, card, recording, away, answers, words, made, pictures, skill, extras, menu, voice, fits)
    for part in [p for p in parts if p.__name__ in sys.argv[1:]] or parts:
        part()
    check(set(b.get("Object.keys(localStorage)")) == before, "using the chat leaves nothing new on the phone", b.get("Object.keys(localStorage)"))
    outside = b.get("performance.getEntriesByType('resource').map((e) => e.name).filter((n) => !n.startsWith(location.origin) && !/^(blob|data):/.test(n))")
    check(not outside, "nothing is loaded from anywhere else", outside)
    errors = b.errors()
    check(not errors, "no errors in the page", errors[:3])
    if not sys.argv[1:] or "policy" in sys.argv[1:]:
        policy()
finally:
    b.close()
    server.should_exit = True
    shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{sum(results)}/{len(results)} passed")
sys.stdout.flush()
os._exit(0 if results and all(results) else 1)
