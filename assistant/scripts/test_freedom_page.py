"""How free she is, in the phone app's Settings, in a phone-sized headless browser against a throwaway brain: the presets, the question before a freer
one, and the list. No model, no real data, and never the owner's own choice. Needs chromedriver. AGENTS_SHOTS=<folder> keeps a picture of each step.
    .venv/bin/python scripts/test_freedom_page.py
"""
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="cerys-freedom-page-"))
os.environ.update(ASSISTANT_DATA_DIR=str(TMP / "data"), ASSISTANT_WORKSPACE=str(TMP / "ws"), CERYS_APP_PEER_DIR=str(TMP / "peers"), CERYS_CONFIG_DIR=str(TMP / "conf"),
                  CERYS_FREEDOM_FILE=str(TMP / "conf" / "freedom.json"), XDG_STATE_HOME=str(TMP / "state"), XDG_RUNTIME_DIR=str(TMP / "run"), CERYS_PERMISSION_MODE="")
(TMP / "run").mkdir(mode=0o700)
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from phone_browser import Browser, free_port  # noqa: E402
from server import agents, app as brain, llm, permissions, security  # noqa: E402

results: list[bool] = []
security.TOKEN, security.ALLOWED = "test-token-not-real", {""}          # the browser can't send Tailscale's header
brain.app.router.on_startup.clear()
llm.M["base_url"], llm.warm = "http://127.0.0.1:9/v1", lambda cid: "off"      # never her real engine
agents._look = lambda: None                                            # not what really runs on this computer
freedom = permissions.freedom


def check(ok: bool, what: str, detail: object = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({str(detail)[:500]})"))


def main() -> None:
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(brain.app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    freedom.choose("moderate")
    b = Browser()
    try:
        b.call("POST", "/url", {"url": f"http://127.0.0.1:{port}/"})
        b.js("localStorage.setItem('token', JSON.stringify('test-token-not-real')); location.reload(); return 1")
        b.wait("document.readyState === 'complete' && typeof showView === 'function' && !!document.querySelector('#frAdd')")
        time.sleep(0.4)
        b.js("showView('settings'); return 1")
        chosen = "[...document.querySelectorAll('.fr-preset')].findIndex(e => e.getAttribute('aria-checked') === 'true')"
        press = lambda what: b.js(f"document.querySelector({json.dumps(what)}).click(); return 1")  # noqa: E731
        check(b.wait(f"document.querySelectorAll('.fr-preset').length === 3 && {chosen} === 1"), "three presets, and the one that counts is marked")
        check(freedom.YOURS in b.js("return document.querySelector('#frYours').textContent"), "it says whose decision and responsibility that is")
        b.js("document.querySelector('#freedomGroup').scrollIntoView(); return 1")
        b.shot("freedom")
        b.js("document.querySelectorAll('.fr-preset')[2].click(); return 1")
        check(b.js("return !document.querySelector('#frAsk').hidden") and freedom.YOURS in b.js("return document.querySelector('#frAskText').textContent"), "a freer one asks first")
        b.shot("freedom-ask")
        press("#frAskNo")
        check(b.js("return document.querySelector('#frAsk').hidden") and permissions.preset() == "moderate", "a no changes nothing", permissions.preset())
        b.js("document.querySelectorAll('.fr-preset')[2].click(); return 1")
        press("#frAskYes")
        check(b.wait(f"{chosen} === 2") and permissions.preset() == "free", "a yes does", permissions.preset())
        b.js("document.querySelectorAll('.fr-preset')[0].click(); return 1")
        check(b.wait(f"{chosen} === 0") and permissions.preset() == "careful", "a stricter one counts at once", permissions.preset())

        def put(do: str, kind: str, value: str) -> None:
            b.js(f"const set = (id, v) => {{ const e = document.querySelector(id); e.value = v; e.dispatchEvent(new Event('change')); }}; set('#frDo', {json.dumps(do)}); set('#frKind', {json.dumps(kind)}); "
                 f"set({json.dumps(kind)} === 'ability' ? '#frAbility' : '#frValue', {json.dumps(value)}); document.querySelector('#frAdd').click(); return 1")
        rows = lambda: b.js("return [...document.querySelectorAll('#frRules .conv-title')].map(e => e.textContent)")  # noqa: E731
        put("block", "command", "git push <b>x</b>")
        check(b.wait("document.querySelector('#frMsg').classList.contains('error')") and not rows(), "what isn't one command is refused, in words", b.js("return document.querySelector('#frMsg').textContent"))
        put("block", "folder", "~/Documents/Taxes")
        check(b.wait("document.querySelectorAll('#frRules .conv-title').length === 1") and rows() == ["Block: ~/Documents/Taxes"], "a block goes on the list without a question", rows())
        put("allow", "ability", "typing")
        check(b.js("return !document.querySelector('#frAsk').hidden") and len(freedom.load().rules) == 1, "an allow asks first")
        press("#frAskYes")
        check(b.wait("document.querySelectorAll('#frRules .conv-title').length === 2") and "Allow: Type, click and press keys" in rows(), "and is there after a yes", rows())
        b.js("document.querySelector('#frRules').scrollIntoView(); return 1")
        b.shot("freedom-list")
        press("#frRules .conv-del")
        check(b.js("return !document.querySelector('#frAsk').hidden"), "taking a block away asks first")
        press("#frAskYes")
        check(b.wait("document.querySelectorAll('#frRules .conv-title').length === 1") and [r.do for r in freedom.load().rules] == ["allow"], "and then it is gone", rows())
        freedom.path().write_text("{")
        b.js("showView('chat'); showView('settings'); return 1")
        check(b.wait("!document.querySelector('#frProblem').hidden") and b.wait(f"{chosen} === 0"), "a damaged file is said, and counts as careful")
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
