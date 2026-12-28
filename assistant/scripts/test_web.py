"""fetch_url must never reach private addresses (loopback, LAN, tailnet, link-local, IPv6 private),
also not through a redirect, and it must connect to the address it checked (no DNS rebinding).
No network: literal IPs, /etc/hosts, a fake DNS answer and a fake HTTP transport.
    .venv/bin/python scripts/test_web.py
"""
import asyncio
import os
import shutil
import socket
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="assistant-web-"))
os.environ["ASSISTANT_DATA_DIR"] = str(TMP / "data")
os.environ["ASSISTANT_WORKSPACE"] = str(TMP / "workspace")
os.environ["XDG_STATE_HOME"] = str(TMP / "state")          # never Cerys Desktop's real state: its key, Planner or mailbox
os.environ["CERYS_CONFIG_DIR"] = str(TMP / "cerys")  # never the owner's slots, API models or their keys
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from server.tools import ToolError, web  # noqa: E402

results: list[bool] = []


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


def refused(fn, *a) -> str | None:
    try:
        r = fn(*a)
        if asyncio.iscoroutine(r):
            asyncio.run(r)
        return None
    except ToolError as e:
        return str(e)


def main():
    private = ["127.0.0.1", "localhost", "10.0.0.1", "192.168.1.20", "172.17.0.1", "100.101.102.103",
               "169.254.169.254", "0.0.0.0", "::1", "fd7a:115c:a1e0::dc38:c777", "fe80::1"]
    for host in private:
        why = refused(web._host_is_public, host, 80)
        check(why is not None and "private" in why, f"refused: {host}", why or "allowed!")
    check(refused(web._host_is_public, "1.1.1.1", 443) is None, "allowed: a public address (1.1.1.1)")

    for url in ("file:///etc/passwd", "ftp://example.com/x", "http://127.0.0.1:8080/api/health",
                "http://[::1]:11434/api/tags", "http://100.101.102.103:8443/"):
        why = refused(web.fetch_url, url)
        check(why is not None, f"fetch_url refuses {url}", why or "fetched!")

    # Credentials in the URL would put a secret into the tool log and the conversation.
    why = refused(web.fetch_url, "http://user:pass@public.example/")
    check(why is not None and "username or password" in why, "refused: a URL with credentials", why or "fetched!")
    why = refused(web.fetch_url, "http://public.example:99999/")
    check(why is not None and "invalid port" in why, "refused: an invalid port", why or "fetched!")

    # A public-looking site that redirects to the local Ollama: the hop must be checked too.
    real_gai = socket.getaddrinfo

    def fake_gai(host, port, *a, **k):
        if host == "public.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]
        if host == "mixed.example":
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
                    (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.0.0.1", port))]
        return real_gai(host, port, *a, **k)

    fetched: list[tuple[str, str | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        fetched.append((str(request.url), request.headers.get("host")))
        if request.headers.get("host") == "public.example":
            return httpx.Response(302, headers={"location": "http://127.0.0.1:11434/api/tags"})
        return httpx.Response(200, text="SECRET LOCAL DATA", headers={"content-type": "text/plain"})

    real_client = httpx.AsyncClient
    socket.getaddrinfo = fake_gai
    web.httpx.AsyncClient = lambda *a, **k: real_client(*a, transport=httpx.MockTransport(handler), **k)
    try:
        why = refused(web.fetch_url, "http://public.example/start")
        check(why is not None and "private" in why and len(fetched) == 1,
              "a redirect to a private address is refused before it's requested", f"{why}; requested {fetched}")
        check(fetched and fetched[0][0].startswith("http://93.184.216.34/")
              and fetched[0][1] == "public.example",
              "fetch_url connects to the checked IP, with the original Host header", str(fetched))
        fetched.clear()

        why = refused(web.fetch_url, "http://mixed.example/")
        check(why is not None and "private" in why and not fetched,
              "a name with one private answer is refused before connecting", f"{why}; requested {fetched}")

        seen: dict = {}

        def make_client(*a, **k):
            seen.update(k)
            return real_client(*a, transport=httpx.MockTransport(
                lambda request: httpx.Response(200, text="hello", headers={"content-type": "text/plain"})), **k)

        web.httpx.AsyncClient = make_client
        out = asyncio.run(web.fetch_url("http://public.example/page"))
        check("hello" in out and "URL: http://public.example/page" in out,
              "a public page is fetched normally (and keeps its real URL)")
        check(seen.get("trust_env") is False, "fetch_url ignores proxy environment variables")

        web.httpx.AsyncClient = lambda *a, **k: real_client(*a, transport=httpx.MockTransport(
            lambda request: httpx.Response(200, text='{"temp": -4}', headers={"content-type": "application/geo+json"})), **k)
        check('{"temp": -4}' in asyncio.run(web.fetch_url("http://public.example/points")), "a kind of JSON is read too (weather.gov sends geo+json)")
        found = {"results": [{"title": "Broken", "url": "http:///url?q=x", "content": "a"}, {"title": "Real", "url": "https://news.example/1", "content": "b"}, {"title": "None"}]}
        web.httpx.AsyncClient = lambda *a, **k: real_client(*a, transport=httpx.MockTransport(lambda request: httpx.Response(200, json=found)), **k)
        out = asyncio.run(web.web_search("news", "news"))
        check(out.startswith("1. Real\n   https://news.example/1") and "http:///" not in out and out.count("(no address)") == 2, "results without a real address come last, and without it", out)
    finally:
        socket.getaddrinfo = real_gai
        web.httpx.AsyncClient = real_client


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    sys.exit(1 if failed else 0)
