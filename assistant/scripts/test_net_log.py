"""What the brain sends out is in Cerys Desktop's network log (server/net_log.py): one row per site it reached, none for what it refused or for this
computer, and never a word of what was asked. Throwaway folders, a fake transport, no network:
    .venv/bin/python scripts/test_net_log.py
"""
import asyncio
import json
import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

TMP = Path(tempfile.mkdtemp(prefix="cerys-net-log-"))
os.environ.update(ASSISTANT_DATA_DIR=str(TMP / "data"), ASSISTANT_WORKSPACE=str(TMP / "ws"), CERYS_APP_PEER_DIR=str(TMP / "peers"),
                  XDG_STATE_HOME=str(TMP / "state"), CERYS_CONFIG_DIR=str(TMP / "conf"))      # never a row in the owner's real log
os.environ.pop("CERYS_APP_EGRESS_DIR", None)
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import httpx  # noqa: E402

from server import cerys_app_link, db, hands, hands_remote, jobs, mcp, net_log, peer_reply, push, stt, telegram  # noqa: E402
from server.tools import ToolError, pictures, weather, web  # noqa: E402

try:
    egress = cerys_app_link.shared("egress")
except ImportError:
    print("skipped: Cerys Desktop isn't installed here, so there is no log")
    sys.exit(0)

results: list[bool] = []
LOG = TMP / "state" / "cerys-desktop" / "egress"
RealAsync, RealClient, real_gai = httpx.AsyncClient, httpx.Client, socket.getaddrinfo


def check(ok: bool, what: str, detail: object = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({detail})"))


def rows() -> list[tuple]:
    """The rows since the last look, oldest first; the log is empty afterwards."""
    found = [(r["destination"], r["purpose"], r["outcome"]) for r in reversed(egress.read_events())]
    raw.append("".join(p.read_text() for p in LOG.glob("*")) if LOG.is_dir() else "")
    egress.clear()
    return found


raw: list[str] = []


def through(handler):
    """Every httpx client answers from `handler`; *.example is a public address."""
    def gai(host, port, *a, **k):
        if str(host).endswith(".example"):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        return real_gai(host, port, *a, **k)
    way = httpx.MockTransport(handler)
    return (patch.object(httpx, "AsyncClient", lambda *a, **k: RealAsync(*a, **{**k, "transport": way})),
            patch.object(httpx, "Client", lambda *a, **k: RealClient(*a, **{**k, "transport": way})), patch.object(socket, "getaddrinfo", gai))


def run(handler, work):
    a, b, c = through(handler)
    with a, b, c:
        try:
            got = work()
            return asyncio.run(got) if asyncio.iscoroutine(got) else got
        except ToolError as e:
            return e


def page(request: httpx.Request) -> httpx.Response:
    host = request.headers["host"]
    if host == "short.example":
        return httpx.Response(302, headers={"location": "https://real.example/article?id=SECRETWORD"})
    if host == "sly.example":
        return httpx.Response(302, headers={"location": "http://127.0.0.1:11434/api/tags"})
    if host == "gone.example":
        return httpx.Response(404)
    if host == "dead.example":
        raise httpx.ConnectError("no")
    return httpx.Response(200, text="hello", headers={"content-type": "text/plain"})


def web_rows() -> None:
    def fetch(url: str) -> list[tuple]:
        run(page, lambda: web.fetch_url(url))
        return rows()
    check(fetch("https://news.example/SECRETWORD?q=SECRETWORD") == [("news.example:443", "cerys.web_fetch", "ok")], "a page is one row: the site, not the address")
    got = fetch("http://short.example/x")
    check(got == [("short.example:80", "cerys.web_fetch", "ok"), ("real.example:443", "cerys.web_fetch", "ok")], "after a redirect both sites are there", got)
    got = fetch("http://sly.example/x")
    check(got == [("sly.example:80", "cerys.web_fetch", "ok")], "a redirect to this computer is refused, and only the first site was reached", got)
    check(fetch("http://127.0.0.1:8190/") == [] and fetch("http://10.0.0.1/") == [], "a refused address is no row: nothing was sent")
    check(fetch("http://gone.example/") == [("gone.example:80", "cerys.web_fetch", "error")], "a page that isn't there is an error row")
    check(fetch("http://dead.example/") == [("dead.example:80", "cerys.web_fetch", "error")], "and so is a site that doesn't answer")

    found = {"results": [{"title": "t", "url": "https://a.example/", "content": "c", "img_src": "https://pics.example/SECRETWORD.jpg"}]}
    run(lambda r: httpx.Response(200, json=found), lambda: web.web_search("SECRETWORD in my town"))
    check(rows() == [("process:searxng", "cerys.web_search", "ok")], "a search is a row, although SearXNG is on this computer")
    run(lambda r: httpx.Response(500), lambda: web.web_search("SECRETWORD"))
    check(rows() == [("process:searxng", "cerys.web_search", "error")], "a failed search too")
    with patch.dict(web.S, searxng_url="https://search.example"):
        run(lambda r: httpx.Response(200, json=found), lambda: web.web_search("SECRETWORD"))
    check(rows() == [("search.example:443", "cerys.web_search", "ok")], "a search service elsewhere is named")

    def picture(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=found) if request.url.path == "/search" else httpx.Response(200, content=b"not a picture", headers={"content-type": "image/jpeg"})
    pictures.forget()
    run(picture, lambda: pictures.show_image("SECRETWORD bird"))
    check(rows() == [("process:searxng", "cerys.show_image", "ok"), ("pics.example:443", "cerys.show_image", "ok")], "a picture: the search, and the site it came from")

    run(lambda r: httpx.Response(200, json={}), lambda: weather.get_weather(12.3456, -65.4321))
    check(rows() == [("api.open-meteo.com:443", "cerys.weather", "ok")], "the weather")


def other_rows() -> None:
    db.add_push_subscription("https://push.example/SECRETWORD", "a" * 40, "b" * 20)
    with patch("pywebpush.webpush"):
        push.notify("SECRETWORD", "SECRETWORD")
    check(rows() == [("push.example:443", "cerys.push", "ok")], "a notification to the phone")
    with patch("pywebpush.webpush", side_effect=OSError("down")):
        push.notify("SECRETWORD", "SECRETWORD")
    check(rows() == [("push.example:443", "cerys.push", "error")], "one that didn't arrive")
    db.delete_all_push_subscriptions()

    def server(url: str) -> list[tuple]:
        client = mcp.McpClient(SimpleNamespace(name="x", url=url))
        client._http = SimpleNamespace(post=lambda *a, **k: httpx.Response(200, json={"jsonrpc": "2.0", "id": 1, "result": {}}))
        client.request("tools/call", {"name": "SECRETWORD"})
        client.notify("SECRETWORD")
        return rows()
    check(server("https://mcp.example/SECRETWORD") == [("mcp.example:443", "cerys.mcp", "ok")] * 2, "an MCP server elsewhere")
    check(server("http://127.0.0.1:9000/x") == [], "one on this computer is none")

    answer = (hands_remote.MARKER + json.dumps({"ok": True})).encode()
    with patch.object(hands_remote, "host_config", return_value={"ssh": "SECRETWORD"}), \
         patch.object(hands_remote, "_run_ssh", return_value=SimpleNamespace(returncode=0, stdout=answer, stderr=b"")):
        hands_remote.request("laptop", "run_command", {"command": "SECRETWORD"})
    check(rows() == [("process:ssh", "cerys.remote_hands", "ok")], "her hands on the other computer")

    telegram.TRANSPORT = httpx.MockTransport(lambda r: httpx.Response(200, json={"ok": True, "result": {}}))
    asyncio.run(telegram._call("sendMessage", {"text": "SECRETWORD"}, key="1:SECRETWORD"))
    check(rows() == [("api.telegram.org:443", "cerys.telegram", "ok")], "a Telegram message")

    def broken(request):
        raise httpx.ReadTimeout("SECRETWORD")
    telegram.TRANSPORT = httpx.MockTransport(broken)
    try:
        asyncio.run(telegram._call("sendMessage", {"text": "SECRETWORD"}, key="1:SECRETWORD"))
    except telegram.TelegramError:
        pass
    check(rows() == [("api.telegram.org:443", "cerys.telegram", "error")], "one whose answer never came: it may have been sent")

    # A pretend job, in a throwaway repository.
    project = TMP / "project"
    project.mkdir()
    jobs._git_init(project, "x")
    with patch.object(jobs, "resolve_project", return_value=project), patch.object(jobs, "SYSTEMD_RUN", None), \
         patch.dict(jobs.J, sandbox=False, claude_command=["/bin/true"], cerys_command=["/bin/true"]):
        job = jobs.create_job("x", "claude", "SECRETWORD")
        jobs._procs[job["id"]].wait(10)
        check(rows() == [("process:claude", "cerys.job", "ok")], "a coding job names its agent, not where it went")
        job = jobs.create_job("x", "cerys", "SECRETWORD")
        jobs._procs[job["id"]].wait(10)
        check(rows() == [], "her own job has no such row: she writes hers herself")
        try:
            peer_reply._run_reply({"id": "m1", "body": "SECRETWORD"})
        except (RuntimeError, OSError, ValueError):
            pass                                          # /bin/true writes no answer
        check(rows() == [("process:cerys", "cerys.peer_reply", "ok")], "an answer to a peer's message, whose own rows get lost")

    # The speech model is pinned: cached files load without a row, a missing model is refused unless the
    # owner explicitly allowed downloads, and only then is the fetch logged.
    stt._model = None
    calls: list[tuple[str, bool]] = []

    def whisper(name, local_files_only=False, **k):
        calls.append((str(name), bool(local_files_only)))
        return "model"

    fake_pins = SimpleNamespace(WHISPER={"key": "whisper_small_en"}, cached=lambda pin: None,
                                fetch=lambda pin: str(TMP / "model"))
    with patch.object(stt, "_pins", return_value=fake_pins), patch.object(stt, "allow_model_downloads", return_value=False), \
         patch.dict(sys.modules, faster_whisper=SimpleNamespace(WhisperModel=whisper)):
        try:
            stt._get_model()
            refused = ""
        except ValueError as exc:
            refused = str(exc)
    check(not calls and rows() == [] and "allow_model_download" in refused, f"missing speech model: refused without opt-in ({refused})")
    stt._model = None
    with patch.object(stt, "_pins", return_value=fake_pins), patch.object(stt, "allow_model_downloads", return_value=True), \
         patch.dict(sys.modules, faster_whisper=SimpleNamespace(WhisperModel=whisper)):
        stt._get_model()
    stt._model = None
    check(len(calls) == 1 and calls[0][1] and rows() == [("huggingface.co:443", "cerys.model_download", "ok")],
          "her speech model, fetched only when explicitly allowed, and logged once")
    cached_pins = SimpleNamespace(WHISPER={"key": "whisper_small_en"}, cached=lambda pin: str(TMP / "cached"),
                                  fetch=lambda pin: (_ for _ in ()).throw(AssertionError("fetched a cached model")))
    with patch.object(stt, "_pins", return_value=cached_pins), patch.object(stt, "allow_model_downloads", return_value=False), \
         patch.dict(sys.modules, faster_whisper=SimpleNamespace(WhisperModel=whisper)):
        stt._get_model()
    stt._model = None
    check(len(calls) == 2 and calls[-1] == (str(TMP / "cached"), True) and rows() == [],
          "a verified cached speech model loads offline, with no download row")


def command_rows() -> None:
    """`true || curl` names curl and never starts it, so nothing leaves this computer."""
    with patch.object(hands, "SYSTEMD_RUN", None), patch.object(hands, "classify", return_value=("auto", "")):
        def ran(command: str) -> list[tuple]:
            hands.run_command(command, str(TMP))
            return rows()
        got = ran("true || curl https://a.example/SECRETWORD")
        check(got == [("process:curl", "cerys.command", "ok")], "a command that goes online: the program's name", got)
        got = ran("true || curl https://a.example/SECRETWORD; false")
        check(got == [("process:curl", "cerys.command", "unknown")], "the line failed: whether curl did isn't known", got)
        got = ran("true || (git pull && ssh SECRETWORD)")
        check(got == [("process:git", "cerys.command", "ok"), ("process:ssh", "cerys.command", "ok")], "two programs, two rows", got)
        check(ran("echo SECRETWORD curl") == [] and ran("true || curl http://localhost:1/") == [], "none for a word in a text, or for this computer")
        with patch.object(net_log.permissions.net_words, "programs", side_effect=RuntimeError):
            check("SECRETWORD" in hands.run_command("echo SECRETWORD", str(TMP)), "a mistake in the rule never stops a command")

    with patch.object(hands, "_default_browser", return_value=(["true"], "x", {"x"})), patch.object(hands, "_hyprland_ok", return_value=False):
        with patch.object(hands, "_launch", return_value="opened"):
            hands.open_url("https://me:SECRETWORD@news.example/SECRETWORD")
            check(rows() == [("news.example:443", "cerys.open_url", "ok")], "a page in the browser: the site, without a name and password")
            hands.open_app("http://localhost:3000/")
            check(rows() == [], "a page of this computer is none")
        with patch.object(hands, "_launch", side_effect=hands.HandsError("no")):
            try:
                hands.open_url("https://news.example/")
            except hands.HandsError:
                pass
            check(rows() == [("news.example:443", "cerys.open_url", "error")], "a browser that didn't open")


def never() -> None:
    text = "".join(raw)
    check(text.count("\n") >= 15 and "SECRETWORD" not in text and "12.34" not in text and "65.43" not in text, "no words, no address in full, no place, no token in any row")
    net_log.request("https://x.example/", "cerys.web_fetch", 1, True)
    modes = {oct(p.stat().st_mode & 0o777) for p in LOG.glob("*")}
    check(modes == {"0o600"} and LOG.stat().st_mode & 0o777 == 0o700, "owner-only", modes)
    with patch.object(cerys_app_link, "shared", side_effect=ImportError):
        net_log.request("https://x.example/", "cerys.web_fetch", 1, True)
        net_log.search("http://127.0.0.1:8888", "cerys.web_search", 1, True)
        got = run(page, lambda: web.fetch_url("https://news.example/"))
    check("hello" in str(got), "without Cerys Desktop she still reads pages")


if __name__ == "__main__":
    try:
        web_rows()
        other_rows()
        command_rows()
        never()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n{results.count(True)}/{len(results)} passed")
    sys.exit(1 if results.count(False) else 0)
