"""scripts/look.py: her eyes on her own work. Pages are made up here, and "outside" is a listener on 127.0.0.2: nobody is asked anything. Needs Chromium and tmux.
    .venv/bin/python scripts/test_look.py"""
import concurrent.futures
import http.server
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import look  # noqa: E402

results: list[bool] = []
made: list[str] = []                                   # every folder it used
_real = look._folder
look._folder = lambda prefix: made.append(_real(prefix)) or made[-1]


def check(ok, what, detail: object = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({str(detail)[:400]})"))


def refused(fn, *a, **k) -> str:
    try:
        fn(*a, **k)
    except look.LookError as e:
        return str(e)
    return ""


def dims(png: bytes) -> tuple[int, int]:
    return struct.unpack(">II", png[16:24])


if not look.browser() or not shutil.which("tmux"):
    print("SKIPPED: needs Chromium and tmux")
    sys.exit(0)

TMP = Path(tempfile.mkdtemp(prefix="cerys-test-look-"))
hits: list[str] = []                                   # what reached "outside"
out = socket.create_server(("127.0.0.2", 0))
port = out.getsockname()[1]


def outside() -> None:
    while True:
        try:
            c, _ = out.accept()
        except OSError:
            return
        hits.append(c.recv(300).decode("latin-1").split("\r\n")[0])
        c.close()


threading.Thread(target=outside, daemon=True).start()
site = TMP / "project" / "web"
site.mkdir(parents=True)
(TMP / "private.txt").write_text("private")
(TMP / "project" / "secret.key").write_text("private")
(site / "link.txt").symlink_to(TMP / "private.txt")
(site / "style.css").write_text("body{background:#fff;margin:0}.on{outline:1px solid}#wide{width:1500px}")
(site / "mod.js").write_text("document.title = 'module';")
(site / "index.html").write_text(f"""<!doctype html><meta name=viewport content="width=device-width"><link rel=stylesheet href=/style.css><script type=module src=./mod.js></script>
<button onclick="this.after(Object.assign(document.createElement('i'),{{id:'new',textContent:'opened'}}))">Open it</button><div id=wide>wide</div><img src=missing.png>
<script>console.error('told you'); setTimeout(() => {{ throw new Error('broken') }});</script>""")
O = f"127.0.0.2:{port}"
(site / "leak.html").write_text(f"""<img src=http://{O}/img><link rel=stylesheet href=http://{O}/css><link rel=preconnect href=http://{O}><iframe src=http://{O}/frame></iframe><script>
fetch('http://{O}/fetch',{{mode:'no-cors'}}).catch(()=>0); new WebSocket('ws://{O}/socket'); navigator.sendBeacon('http://{O}/beacon','x'); new EventSource('http://{O}/events');
new Worker(URL.createObjectURL(new Blob([`fetch('http://{O}/worker',{{mode:'no-cors'}}).catch(()=>0); new WebSocket('ws://{O}/workersocket')`])));
const p=new RTCPeerConnection({{iceServers:[{{urls:'stun:{O}'}}]}}); p.createDataChannel('x'); p.createOffer().then(o=>p.setLocalDescription(o)); setTimeout(()=>{{ location.href='http://{O}/away' }}, 300);</script>leak""")
(site / "files.html").write_text("""<body>start<script>(async()=>{ for (const u of ['/link.txt','/../../private.txt','/%2e%2e/%2e%2e/private.txt','/secret.key','file:///etc/passwd']) { try { const r = await fetch(u); document.body.append(u+'='+r.status+'='+(await r.text()).slice(0,20)+' ') } catch { document.body.append(u+'=no ') } } document.title='read'})()</script>""")
# A malicious local page must not POST to local services or open a WebSocket to them.
(site / "csrf.html").write_text(f"""<body><script>
fetch('http://127.0.0.1:{{port}}/delete',{{method:'POST',body:'x',mode:'no-cors'}}).catch(()=>0);
fetch('http://127.0.0.1:{{port}}/ok',{{cache:'no-store'}}).catch(()=>0);
try {{ new WebSocket('ws://127.0.0.1:{{port}}/ws'); }} catch (e) {{}}
</script>""")
(site / "art.svg").write_text('<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 50"><circle cx="20" cy="25" r="20" fill="red"/></svg>')
(site / "box.html").write_text("<script>alert('hello there'); confirm('sure?')</script>after")
allow = lambda p: not p.name.endswith(".key")          # noqa: E731
proj = TMP / "project"


class Quiet(http.server.SimpleHTTPRequestHandler):
    posts: list[str] = []

    def log_message(self, *_):
        pass

    def do_POST(self):
        length = int(self.headers.get("content-length") or 0)
        if length:
            self.rfile.read(min(length, 4096))
        Quiet.posts.append(self.path)
        self.send_response(204)
        self.end_headers()


server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), lambda *a: Quiet(*a, directory=str(site)))
threading.Thread(target=server.serve_forever, daemon=True).start()
(site / "csrf.html").write_text((site / "csrf.html").read_text().replace("{port}", str(server.server_port)))
page = lambda t, **k: look.page(str(t), root=proj, allow=allow, **k)        # noqa: E731
with concurrent.futures.ThreadPoolExecutor(6) as pool:
    jobs = {"plain": pool.submit(page, site / "index.html"), "phone": pool.submit(page, "web/index.html", size="phone", click="Open it", element="#new"), "leak": pool.submit(page, site / "leak.html", wait=1.5),
            "files": pool.submit(page, site / "files.html", wait=0.5), "svg": pool.submit(page, site / "art.svg", dark=True), "box": pool.submit(page, site / "box.html"),
            "server": pool.submit(page, f"localhost:{server.server_port}/index.html", size="700x500", full=True),
            "csrf": pool.submit(page, site / "csrf.html", wait=0.8),
            "colours": pool.submit(look.terminal, r"printf 'plain \033[1;31mred\033[0m \033[38;2;1;2;3mrgb\033[0m <b>&'; exit 3"),
            "crash": pool.submit(look.terminal, "printf red; kill -SEGV $$"),
            "keys": pool.submit(look.terminal, "sh -c 'read a; echo got $a; sleep 60'", keys="hello, Enter")}
    got = {k: j.result() for k, j in jobs.items()}

p = got["plain"]
check(dims(p["png"]) == (1280, 800) and p["title"] == "module", "a file: its /style.css and its module are found", p["title"])
check(any("wider" in f and "wide" in f for f in p["facts"]) and any("didn't load" in f for f in p["facts"]), "too wide and a missing picture are measured", p["facts"])
check(any("told you" in e for e in p["errors"]) and any("broken" in e for e in p["errors"]), "errors on the page are told", p["errors"])
check(not any("favicon" in e for e in p["errors"]), "a missing favicon is no error", p["errors"])
check(got["phone"]["part"] and got["phone"]["width"] < 200, "a click by its words, then one element", got["phone"]["width"])
check(dims(got["server"]["png"])[0] == 700, "a page of a running server, in a size of its own")
check(dims(got["svg"]["png"]) == (1280, 800) and not got["svg"]["errors"], "a drawing")
check(any("hello there" in e for e in got["box"]["errors"]), "a box the page opens doesn't hold it up", got["box"]["errors"])
check(hits == [], "nothing reached outside: pictures, styles, frames, fetch, sockets, beacons, workers, WebRTC, leaving the page", hits)
check(Quiet.posts == [], "a looked-at page can't POST to a local service", Quiet.posts)
check(any("POST" in r or "WebSocket" in r for r in got["csrf"]["refused"]), "and the refusal is named", got["csrf"]["refused"])
check("127.0.0.2" in got["leak"]["outside"], "what was wanted from outside is named", got["leak"]["outside"])
check("Not loaded" in look.words(got["leak"], "leak.html"), "and she reads that it isn't a fault")
seen = " ".join(got["files"]["refused"])
check("/link.txt" in seen and "/secret.key" in seen, "a link out of the project and a key are refused", got["files"])
check("ended" in got["colours"] and got["colours"]["code"] == "3" and got["colours"]["text"].startswith("plain red rgb <b>&"), "a terminal program: its text and exit code",
      {k: v for k, v in got["colours"].items() if k != "png"})
check("exit code 3" in look.words(got["colours"], "x") and "SIGSEGV" in look.words(got["crash"], "x") and "exit code" not in look.words(got["crash"], "x"), "a crash isn't told as a success", look.words(got["crash"], "x"))
check("isn't known" in look.words({**got["colours"], "code": ""}, "x"), "and an exit code nobody knows isn't told as 0")
shoot, look._shoot = look._shoot, lambda *a, **k: {"png": b"", "width": 1, "height": 1}          # without pictures it is quick: tmux 3.4 loses about one end in twenty
try:
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        ends = [pool.submit(look.terminal, c) for c in ["printf red; kill -KILL $$"] * 20 + ["exit 3"] * 20]          # not SEGV: each one would leave a crash report on the disk
        ends = [(r["signal"], r["code"], r["ended"]) for r in (f.result() for f in ends)]
finally:
    look._shoot = shoot
check(all(e[0] for e in ends[:20]) and all(e[1] == "3" for e in ends[20:]), "how a program ended is known every time", [e for n, e in enumerate(ends) if not (e[0] if n < 20 else e[1] == "3")])
check("got hello" in got["keys"]["text"] and not got["keys"]["ended"], "keys are pressed, and a program that goes on is stopped", got["keys"]["text"][:80])
html = look.ansi_html("\x1b[1;31mred\x1b[0m\x1b[38;5;196mx\x1b[48;2;1;2;3my\x1b[7mz\x1b[0m <i>\x1b]0;title\x07\x1b[2J")
check("&lt;i&gt;" in html and "title" not in html and "\x1b" not in html and "#ff0000" in html and "#010203" in html, "colours become HTML, everything else stays text", html)
for bad in ("https://example.com", "http://127.0.0.1@example.com/", f"http://{O}/", "http://192.168.0.1", "ftp://localhost/x", "http://localhost.example.com"):
    check(refused(look.page, bad), f"refused: {bad}")
check("secrets" in refused(look.page, str(proj / "secret.key"), allow=allow) or "only pages" in refused(look.page, str(proj / "secret.key"), allow=allow), "a file that isn't a page")
check("Is its server running" in refused(look.page, "localhost:9"), "nobody answers: said so")
check("nothing to click" in refused(page, site / "index.html", click="Nowhere"), "a button that isn't there")
check(refused(look.size_of, "huge") and look.size_of("800x600")[:2] == (800, 600), "sizes")
left = subprocess.run(["pgrep", "-fc", "|".join(re.escape(Path(f).name) for f in made)], capture_output=True, text=True).stdout.strip()
folders = [f for f in made if os.path.exists(f)]
check(left in ("0", "") and not folders, "no browser, terminal or folder is left behind", (left, folders))
server.shutdown()
out.close()
shutil.rmtree(TMP)
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
