"""The Android app (android/) in an emulator, against a throwaway brain: her address, her page, the back button, the words, saving a file,
links, voice chat with the screen off, the widgets, and home being away. No model and no real data; the test build has its own app id and data.
Needs a running emulator (android/README.md) and `android/build.sh test-app`. ANDROID_SHOTS=<folder> keeps pictures.
    .venv/bin/python scripts/test_android.py [pages|hands|home]      (one part; with two emulators, both at once: ANDROID_EMULATOR=emulator-5586)
"""
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="cerys-android-"))
os.environ.update(ASSISTANT_DATA_DIR=str(TMP / "data"), ASSISTANT_WORKSPACE=str(TMP / "ws"), CERYS_APP_PEER_DIR=str(TMP / "peers"), CERYS_CONFIG_DIR=str(TMP / "conf"),
                  XDG_STATE_HOME=str(TMP / "state"), XDG_RUNTIME_DIR=str(TMP / "run"), CERYS_PERMISSION_MODE="ask")
(TMP / "run").mkdir(mode=0o700)
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402
from websockets.sync.client import connect  # noqa: E402

from server import agents, app as brain, llm, security, voice as voice_door  # noqa: E402

security.TOKEN, security.ALLOWED = "test-token-not-real", {""}          # the emulator can't send Tailscale's header
voice_door.TOKEN, voice_door.ALLOWED = security.TOKEN, security.ALLOWED
brain.app.router.on_startup.clear()
agents._look = lambda: None
llm.M["base_url"], llm.warm = "http://127.0.0.1:9/v1", lambda cid: "off"      # never her real engine

APP, WINDOW = "app.cerys.test", "app.cerys.test/app.cerys.MainActivity"
APK = ROOT / "android/app/build/outputs/apk/debug/app-debug.apk"
ADB = [os.environ.get("ADB", str(Path.home() / "Android/Sdk/platform-tools/adb")), "-s", os.environ.get("ANDROID_EMULATOR", "emulator-5584")]
if not ADB[-1].startswith("emulator-"):
    sys.exit("only ever an emulator: this clears the test app and turns the screen off")
results: list[bool] = []


def check(ok, what, detail=""):
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({detail})"), flush=True)


def adb(*args, ok=True):
    r = subprocess.run([*ADB, *args], capture_output=True, text=True, timeout=60)
    if ok and r.returncode:
        raise RuntimeError(f"adb {args[0]}: {r.stderr.strip() or r.stdout.strip()}")
    return r.stdout


def sh(command):
    return adb("shell", command, ok=False)


def until(what, seconds=10.0, every=0.2):
    end = time.time() + seconds
    while time.time() < end:
        try:
            if value := what():
                return value
        except (OSError, RuntimeError, ValueError):
            pass
        time.sleep(every)
    return None


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def shot(name):
    if folder := os.environ.get("ANDROID_SHOTS"):
        (Path(folder) / f"{name}.png").write_bytes(subprocess.run([*ADB, "exec-out", "screencap", "-p"], capture_output=True, timeout=30).stdout)


def screen():
    """What Android shows: [(words, class, x, y)]."""
    sh("uiautomator dump /sdcard/ui.xml >/dev/null 2>&1")
    out = []
    for node in re.findall(r"<node [^>]*>", sh("cat /sdcard/ui.xml")):
        got = dict(re.findall(r'([\w-]+)="([^"]*)"', node))
        x0, y0, x1, y1 = map(int, re.findall(r"\d+", got["bounds"]))
        out.append((got.get("text") or got.get("content-desc") or "", got["class"], (x0 + x1) // 2, (y0 + y1) // 2))
    return out


def tap(words, seconds=8):
    found = until(lambda: [n for n in screen() if n[0].lower() == words.lower()], seconds)
    if found:
        sh(f"input tap {found[-1][2]} {found[-1][3]}")
    return bool(found)


class Page:
    """Her page inside the app, through WebView's own debugging door (test build only)."""
    def __init__(self):
        pid = until(lambda: sh(f"pidof {APP}").strip())
        port = free_port()
        adb("forward", f"tcp:{port}", f"localabstract:webview_devtools_remote_{pid}")

        def target():
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=5) as r:
                return next((t for t in json.loads(r.read()) if t["type"] == "page"), None)
        self.ws, self.n = connect(until(target, 15)["webSocketDebuggerUrl"].replace("localhost", "127.0.0.1"), max_size=None, ping_interval=None), 0

    def js(self, code, gesture=False):
        self.n += 1
        self.ws.send(json.dumps({"id": self.n, "method": "Runtime.evaluate", "params": {"expression": code, "awaitPromise": True, "returnByValue": True, "userGesture": gesture}}))
        while True:
            m = json.loads(self.ws.recv(timeout=10))
            if m.get("id") == self.n:
                r = m.get("result", {})
                if "exceptionDetails" in r:
                    raise RuntimeError(r["exceptionDetails"].get("exception", {}).get("description", "error in the page"))
                return r["result"].get("value")

    def wait(self, code, seconds=8):
        return until(lambda: self.js(code), seconds)


def in_front():
    return APP in sh("dumpsys activity activities | grep -m1 topResumedActivity")


def back():
    sh("input keyevent BACK")
    time.sleep(0.6)


def door(port):
    seen = until(lambda: (lambda s: s if any(n[0] == "Where is Cerys?" for n in s) else None)(screen()), 15)
    check(seen, "the first start asks for her address")
    shot("1-door")
    box = next(n for n in seen if n[1].endswith("EditText"))

    def typed(text):
        sh(f"input tap {box[2]} {box[3]}")
        sh("input keycombination 113 29 && input keyevent DEL")          # Ctrl+A, delete
        sh(f"input text '{text}'")
        sh("input keyevent ENTER")
    typed("http://example.com")
    check(until(lambda: any("isn't an address" in n[0].replace("&#39;", "'") for n in screen())), "an address without https is refused")
    typed(f"http://localhost:{port}")
    check(until(lambda: not any(n[0] == "Where is Cerys?" for n in screen())), "and hers opens")


def page(p):
    check(p.wait("typeof CerysAndroid === 'object' && !!document.querySelector('#tokenDialog[open]')"), "her page asks for the token, as on the iPhone")
    p.js("localStorage.setItem('token', JSON.stringify('test-token-not-real')); location.reload()")
    time.sleep(1)
    check(p.wait("document.readyState === 'complete' && !document.querySelector('#tokenDialog[open]') && document.body.dataset.view === 'brain'"), "with it, her brain is home")
    check(p.js("isStandalone()"), "the page knows it is an app")
    got = p.js("[getComputedStyle(document.documentElement).getPropertyValue('--sat'), getComputedStyle(document.documentElement).getPropertyValue('--sab'), innerWidth, innerHeight]")
    check(re.match(r"[1-9]\d*px", got[0].strip()) and re.match(r"\d+px", got[1].strip()), "it keeps clear of the status bar and the gesture line", got)
    time.sleep(2)
    shot("2-brain")


def words(p):
    p.js("showView('settings')")
    time.sleep(0.8)
    left = p.js(r"(document.querySelector('#settings').innerText.match(/[^.\n]*(iPhone|iOS|Safari|Apple)[^.\n]*/g) || [])")
    check(not left, "Settings speaks of Android, not the iPhone", left)
    check("screen locked" in p.js("document.querySelector('#vcWhere').textContent"), "and says how voice chat works here")
    shot("3-settings")


def back_button(p):
    back()
    check(p.js("document.body.dataset.view") == "brain" and in_front(), "back goes from a page to her brain")
    p.js("openDrawer()")
    time.sleep(0.6)
    shot("4-menu")
    back()
    check(not p.js("document.querySelector('#drawer').classList.contains('open')") and in_front(), "back closes the menu")
    p.js("document.querySelector('#library').showModal(); document.querySelector('#fileSheet').showModal()")
    back()
    check(p.js("!document.querySelector('#fileSheet').open && document.querySelector('#library').open"), "back closes the top sheet first")
    back()
    check(p.js("!document.querySelector('#library').open") and in_front(), "then the one under it")
    back()
    check(not in_front(), "at home, back leaves the app")
    sh(f"am start -n {WINDOW}")
    check(until(in_front) and p.js("document.body.dataset.view") == "brain", "and it comes back as it was")


def files(p):
    sh("rm -f /sdcard/Download/cerys-test*.txt")
    p.js("window.__said = null; ChatFiles.save('cerys-test.txt', new Blob(['hello from her \\u2726'])).then((s) => { window.__said = s; }); 0", gesture=True)
    check(tap("SAVE", 12), "Save opens Android's own save screen")
    check(p.wait("window.__said") == "Saved", "and says so", p.js("window.__said"))
    check("hello from her ✦" in sh("cat /sdcard/Download/cerys-test.txt"), "the file is there, whole")
    sh("rm -f /sdcard/Download/cerys-test*.txt")
    p.js("window.__said = null; ChatFiles.save('cerys-test.txt', new Blob(['x'])).then((s) => { window.__said = s; }); 0", gesture=True)
    until(lambda: any(n[0].upper() == "SAVE" for n in screen()), 12)
    for _ in range(4):
        if in_front():
            break
        back()
    check(p.wait("window.__said !== null") and p.js("window.__said") == "", "closing it saves nothing and says nothing")
    p.js("navigator.clipboard.writeText('copied').then(() => { window.__copied = 1; }, (e) => { window.__copied = String(e); }); 0", gesture=True)
    check(p.wait("window.__copied") == 1, "Copy works", p.js("window.__copied"))


def links(p):
    here = p.js("location.href")
    p.js("location.href = 'https://example.com/'")
    time.sleep(1)
    check(p.js("location.href") == here and in_front(), "a page can't leave her address by itself")


def service():
    return sh(f"dumpsys activity services {APP}")


def voice(p):
    for name in ("RECORD_AUDIO", "POST_NOTIFICATIONS"):
        sh(f"pm grant {APP} android.permission.{name}")
    p.js("startVoiceChat()", gesture=True)
    check(p.wait("VC.on && VC.state === 'listening' && !!VC.stream", 15), "voice chat starts and listens", p.js("[VC.on, VC.state]"))
    if not results[-1]:
        return                                                       # nothing below can be true then
    check(until(lambda: "isForeground=true" in service()), "Android shows that she listens (the service runs)")
    before = p.js("VC.lastPcm")
    sh("input keyevent SLEEP")
    time.sleep(12)
    now = p.js("[document.hidden, VC.state, performance.now() - VC.lastPcm, VC.lastPcm, !!VC.ws && VC.ws.readyState]")
    check("mWakefulness=Awake" not in sh("dumpsys power | grep mWakefulness="), "the screen is off")
    check(now[0] is False and now[1] == "listening" and now[2] < 1000 and now[3] > before + 9000 and now[4] == 1, "and she still hears, 12 seconds later", now)
    sh("input keyevent WAKEUP; wm dismiss-keyguard; input keyevent HOME")
    time.sleep(3)
    now = p.js("[VC.state, performance.now() - VC.lastPcm]")
    check(not in_front() and now[0] == "listening" and now[1] < 1000, "also with another app in front", now)
    sh("cmd statusbar expand-notifications")
    time.sleep(1.5)
    shot("5-voice-notification")
    check(any(n[0] == "Voice chat is on" for n in screen()), "the notification says so, and nothing of what is said")
    check(tap("End"), "it has an End button")
    check(p.wait("!VC.on") and until(lambda: "isForeground=true" not in service()), "End ends it, and the microphone with it")
    sh("cmd statusbar collapse")
    check(p.wait("document.hidden === true"), "then the page rests in the background again")
    sh(f"am start -n {WINDOW}")
    until(in_front)
    p.js("startVoiceChat()", gesture=True)
    p.wait("VC.state === 'listening'", 10)
    p.js("stopVoiceChat()")
    check(until(lambda: "isForeground=true" not in service()), "ending it in the page ends the service too")


def shows(*words, seconds=10):
    """Waits until all of these words are on the screen."""
    return bool(until(lambda: set(words) <= {n[0] for n in screen()}, seconds))


def picture(box):
    """The pixels of one part of the screen, to see whether it moves. box: x, y, wide, high."""
    raw = subprocess.run([*ADB, "exec-out", "screencap"], capture_output=True, timeout=30).stdout
    wide, x, y, w, h = int.from_bytes(raw[:4], "little"), *box
    return b"".join(raw[16 + 4 * (row * wide + x):16 + 4 * (row * wide + x + w)] for row in range(y, y + h))


def moves(box):
    first = picture(box)
    time.sleep(0.5)
    return first != picture(box)


def widgets(p):
    """Her voice panel and her core on the home screen: each on its own, and voice chat without leaving the home screen."""
    sh(f"pm grant {APP} android.permission.RECORD_AUDIO; pm clear com.google.android.apps.nexuslauncher; input keyevent HOME")
    time.sleep(2)
    for kind in ("Core", "Voice"):
        sh(f"am start -n {APP}/app.cerys.PinActivity --es kind {kind}")
        tap("Add to home screen", 10) or tap("Add automatically", 3)
        time.sleep(1)
    sh("input keyevent HOME")
    check(shows("Talk to Cerys", "Photo", "Chat", "Talk"), "the panel is on the home screen, with Photo, Chat and Talk", [n[0] for n in screen()][:12])
    time.sleep(1)
    shot("6-widgets")
    seen = screen()
    label = next(n for n in seen if n[0] == "Talk to Cerys" and n[1].endswith("TextView"))
    button = next(n for n in seen if n[0] == "Talk")
    core = next((n for n in seen if n[0] == "Talk to Cerys" and not label[3] <= n[3] <= button[3]), None)      # outside the panel
    line = (60, (label[3] + button[3]) // 2 - 40, 600, 60)
    check(core and abs(core[2] - label[2]) < 4, "and her core is there too, in line with it", (core, label))
    check(not moves(line), "at rest nothing moves")

    def ends(how):
        check(tap("End") and p.wait("!VC.on") and shows("Talk to Cerys", "Talk") and until(lambda: "isForeground=true" not in service()), how)

    check(tap("Talk") and p.wait("VC.on && VC.state === 'listening' && !!VC.stream", 15) and not in_front(), "Talk starts her behind the home screen", p.js("[VC.on, VC.state, document.hidden]"))
    check(shows("Listening", "Mute", "End") and "isForeground=true" in service(), "the panel says Listening, with Mute and End, and nothing is asked over it", [n[0] for n in screen() if n[0]][:12])
    if not results[-1]:
        return                                                       # nothing below can be true then
    before = p.js("VC.lastPcm")
    time.sleep(1.5)
    check(p.js("VC.lastPcm") > before + 1000, "and the microphone really is open")
    check(moves(line), "its thread moves")
    shot("7-widgets-on")
    check(tap("Mute") and shows("Mic muted", "Unmute") and p.js("VC.userMuted"), "Mute mutes")
    check(tap("Unmute") and shows("Listening", "Mute"), "and Unmute listens again")
    p.js("setVoiceState('speaking')")
    check(shows("Speaking… tap to interrupt"), "it follows what she does")
    shot("8-widgets-speaking")
    p.js("setVoiceState('listening')")
    shows("Listening")
    ends("End ends it, and the microphone with it")
    time.sleep(1)
    check(not moves(line), "then nothing moves again")

    if core:
        sh(f"input tap {core[2]} {core[3]}")
        check(p.wait("VC.on && VC.state === 'listening'", 15) and not in_front(), "a tap on her core starts her too")
        shows("End")
        ends("and the panel ends that")
    p.js("document.documentElement.dataset.theme = 'parchment'")
    time.sleep(1.5)
    shot("9-widgets-parchment")
    p.js("document.documentElement.dataset.theme = 'widow'")

    check(tap("Chat") and until(in_front) and p.wait("document.body.dataset.view === 'chat'"), "Chat opens the chat")
    sh("input keyevent HOME")
    check(tap("Photo") and until(lambda: not in_front() and any("photo" in n[0].lower() for n in screen()), 8), "Photo asks for a photo", [n[0] for n in screen()][:8])
    shot("10-photo")
    back()
    check(until(in_front) and p.js("$('#photoPreview').hidden"), "closing that gives her nothing")
    p.js("CerysAndroid.photo('image/png', 'iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==')")
    check(p.wait("!$('#photoPreview').hidden && $('#photoThumb').naturalWidth > 0") and p.js("S.phase") == "idle", "a photo picked there waits in the chat, not sent")
    p.js("$('#photoRemove').click()")
    sh("input keyevent HOME")

    sh(f"run-as {APP} kill -9 $(pidof {APP})")                            # as Android does when it needs the memory
    time.sleep(1.5)
    check(tap("Talk") and until(in_front), "with the app closed, Talk opens it")
    q = Page()
    check(q.wait("typeof VC !== 'undefined' && VC.on && VC.state === 'listening'", 20) and until(lambda: not in_front()) and shows("Listening", "End"), "starts her, and goes back to the home screen by itself", q.js("[S.cid, S.offline, VC.on, VC.state]"))
    check(tap("End") and q.wait("!VC.on") and shows("Talk"), "and End ends that one")
    sh(f"am start -n {WINDOW}")


def away(server):
    server.should_exit = True
    time.sleep(1.5)
    sh(f"am force-stop {APP}")
    sh(f"am start -n {WINDOW}")
    p = Page()
    check(p.wait("document.body && document.body.dataset.view === 'brain' && /Can't reach home/.test(document.querySelector('#drawerStatus').textContent)", 15), "with home away the app still opens, and says so")


def main():
    if not APK.exists():
        sys.exit("build it first: android/build.sh test-app")
    if not until(lambda: sh("getprop sys.boot_completed").strip() == "1", 100, 1):
        sys.exit("no running emulator: see android/README.md")
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(brain.app, host="127.0.0.1", port=port, log_level="error"))
    threading.Thread(target=server.run, daemon=True).start()
    until(lambda: server.started)
    adb("install", "-r", "-t", str(APK))
    sh(f"pm clear {APP}")
    adb("reverse", f"tcp:{port}", f"tcp:{port}")
    sh("settings put global window_animation_scale 0; settings put global transition_animation_scale 0; input keyevent WAKEUP; wm dismiss-keyguard")
    sh(f"am start -W -n {WINDOW}")
    door(port)
    p = Page()
    page(p)
    half = sys.argv[1] if len(sys.argv) > 1 else ""
    for name, parts in (("pages", (words, back_button, links)), ("hands", (files, voice)), ("home", (widgets,))):
        for part in parts if half in ("", name) else ():
            began = time.time()
            try:
                part(p)
            except Exception as e:                                    # the other parts still say how they are
                check(False, f"{part.__name__}: stopped", f"{type(e).__name__}: {e}")
                sh(f"am start -n {WINDOW}")
            print(f"     ({part.__name__}: {time.time() - began:.0f} s)", flush=True)
    if half in ("", "pages"):
        away(server)
    sh(f"pm clear {APP}")


if __name__ == "__main__":
    main()
    print(f"{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
