"""P1.9 — local-first web search + guarded fetch (temp cache/config, fake network only)."""

import os
import stat
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

import httpx

import net_ledger
import safety
import tools
import web_tools


def make_text_pdf(text: str) -> bytes:
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1", errors="replace")
    objs = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n".encode() + b"0000000000 65535 f \n"
    for off in offsets[1:]:
        out += f"{off:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)


HTML = """<html><head><title>T</title><style>.x{color:red}</style><script>secret()</script></head>
<body><nav>NAVIGATION</nav><header>HEADER</header>
<h1>Title</h1><p>Hello <a href="/x">link</a> and <strong>bold</strong>.</p>
<ul><li>One</li><li>Two</li></ul><footer>FOOTER</footer></body></html>"""


class WebToolBase(unittest.TestCase):
    ENV_KEYS = ("CERYS_CACHE_DIR", "CERYS_DESK_CONFIG_DIR", "CERYS_WEB_FETCH_CACHE_TTL",
                "CERYS_WEB_MAX_BYTES", "CERYS_WEB_MAX_CHARS", "CERYS_WEB_SEARCH_PROVIDER",
                "CERYS_WEB_SEARCH_FALLBACK", "CERYS_SEARXNG_URL", "CERYS_WEB_SEARCH_TIMEOUT")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.cache = self.base / "cache"
        cfg = self.base / "cfg"
        cfg.mkdir(mode=0o700)
        self._env = {key: os.environ.get(key) for key in self.ENV_KEYS}
        os.environ["CERYS_CACHE_DIR"] = str(self.cache)
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(cfg)
        os.environ["CERYS_WEB_FETCH_CACHE_TTL"] = "0"   # network tests opt into cache explicitly
        for key in self.ENV_KEYS[3:]:
            os.environ.pop(key, None)

    def tearDown(self):
        for key, value in self._env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.tmp.cleanup()

    def _client_patch(self, handler, seen=None):
        real_client = httpx.Client
        def make_client(*args, **kwargs):
            if seen is not None:
                seen.append(dict(kwargs))
            return real_client(*args, transport=httpx.MockTransport(handler), **kwargs)
        return mock.patch.object(web_tools.httpx, "Client", new=make_client)


class WebSearchTest(WebToolBase):
    def test_searxng_local_provider_params_format_and_egress(self):
        captured = {}
        class FakeResp:
            status_code = 200
            def raise_for_status(self):
                return None
            def json(self):
                return {"answers": ["Direct 42"], "results": [
                    {"title": "Answer", "url": "https://example.com/a",
                     "content": "  the   answer  ", "publishedDate": "2026-01-02T03:04:05Z"}]}
        class FakeClient:
            def __init__(self, **kwargs):
                captured["kwargs"] = kwargs
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def get(self, url, params=None):
                captured["url"] = url
                captured["params"] = params
                return FakeResp()
        with mock.patch.object(web_tools.httpx, "Client", FakeClient), \
             mock.patch.object(web_tools.net_ledger, "record_process") as rec:
            out = web_tools.web_search("what is 42?", max_results=3)
        self.assertIn("Direct answer: Direct 42", out)
        self.assertIn("[1] Answer (2026-01-02)", out)
        self.assertIn("https://example.com/a", out)
        self.assertIn("the answer", out)
        self.assertEqual(captured["url"], "http://127.0.0.1:8888/search")
        self.assertEqual(captured["params"]["format"], "json")
        self.assertEqual(captured["params"]["q"], "what is 42?")
        self.assertIs(captured["kwargs"].get("trust_env"), False)
        # SearXNG runs here, but it passes the words on: that is a row, although the address is this computer's.
        rec.assert_called_once_with("searxng", "cerys.web_search", bytes_sent=len("what is 42?"), outcome="ok")

    def test_fallback_to_ddg_and_provider_config(self):
        calls = []

        class FakeDDGS:
            def __enter__(self):
                return self
            def __exit__(self, *a):
                return False
            def text(self, query, max_results=5):
                calls.append(("ddg", query, max_results))
                return [{"title": "Duck", "href": "https://duck.example", "body": "snippet"}]

        fake_mod = types.ModuleType("ddgs")
        fake_mod.DDGS = FakeDDGS
        # Local-first by default: a failed SearXNG stays local and reports the error.
        with mock.patch.dict(sys.modules, {"ddgs": fake_mod}), \
             mock.patch.object(web_tools, "_searxng_search", side_effect=web_tools.WebError("down")), \
             mock.patch.object(web_tools.net_ledger, "record_process") as rec:
            out = web_tools.web_search("hello", max_results=2)
        self.assertIn("Search error:", out)
        self.assertNotIn("Duck", out)
        self.assertFalse(rec.called)
        # DuckDuckGo only when explicitly allowed.
        os.environ["CERYS_WEB_SEARCH_FALLBACK"] = "ddg"
        with mock.patch.dict(sys.modules, {"ddgs": fake_mod}), \
             mock.patch.object(web_tools, "_searxng_search", side_effect=web_tools.WebError("down")), \
             mock.patch.object(web_tools.net_ledger, "record_process") as rec:
            out = web_tools.web_search("hello", max_results=2)
        self.assertIn("[1] Duck", out)
        self.assertIn("https://duck.example", out)
        self.assertEqual(calls, [("ddg", "hello", 2)])
        self.assertTrue(rec.called)
        self.assertEqual(rec.call_args.args[0], "ddgs")

        # Explicit ddg skips SearXNG entirely.
        os.environ["CERYS_WEB_SEARCH_PROVIDER"] = "ddg"
        with mock.patch.dict(sys.modules, {"ddgs": fake_mod}), \
             mock.patch.object(web_tools, "_searxng_search", side_effect=AssertionError("called")):
            out = web_tools.web_search("again", max_results=1)
        self.assertIn("Duck", out)

        # Local-only (fallback none) reports the SearXNG failure without DDG.
        os.environ["CERYS_WEB_SEARCH_PROVIDER"] = "auto"
        os.environ["CERYS_WEB_SEARCH_FALLBACK"] = "none"
        with mock.patch.dict(sys.modules, {"ddgs": fake_mod}), \
             mock.patch.object(web_tools, "_searxng_search", side_effect=web_tools.WebError("down")):
            out = web_tools.web_search("only local", max_results=1)
        self.assertIn("Search error:", out)
        self.assertIn("searxng", out)
        self.assertNotIn("Duck", out)
        self.assertIn("Search error: empty query", web_tools.web_search("  "))
        # env URL override reaches the client
        os.environ["CERYS_SEARXNG_URL"] = "http://127.0.0.1:9999"
        self.assertEqual(web_tools._search_cfg()["searxng_url"], "http://127.0.0.1:9999")


class WebFetchSecurityTest(WebToolBase):
    def test_private_hosts_and_bad_urls_refused(self):
        private = ["127.0.0.1", "localhost", "10.0.0.1", "192.168.1.20", "172.17.0.1",
                   "100.101.102.103", "169.254.169.254", "0.0.0.0", "::1",
                   "fd7a:115c:a1e0::dc38:c777", "fe80::1"]
        for host in private:
            with self.assertRaises(web_tools.WebError) as cm:
                web_tools._host_is_public(host, 80)
            self.assertIn("private", str(cm.exception), host)
        web_tools._host_is_public("1.1.1.1", 443)
        for url in ("file:///etc/passwd", "ftp://example.com/x",
                    "http://127.0.0.1:8080/api/health", "http://[::1]:11434/api/tags",
                    "http://100.101.102.103:8443/", "http://user:pass@public.example/",
                    "http://public.example:99999/"):
            out = web_tools.web_fetch(url)
            self.assertTrue(out.startswith("Fetch error:"), (url, out))
            self.assertNotIn("x" * 100, out)

    def test_redirect_to_private_refused_and_connects_to_checked_ip_with_host(self):
        seen_clients = []
        fetched = []
        real_gai = web_tools.socket.getaddrinfo

        def fake_gai(host, port, *a, **k):
            if host == "public.example":
                return [(web_tools.socket.AF_INET, web_tools.socket.SOCK_STREAM, 6, "",
                         ("93.184.216.34", port))]
            if host == "mixed.example":
                return [(web_tools.socket.AF_INET, web_tools.socket.SOCK_STREAM, 6, "",
                         ("93.184.216.34", port)),
                        (web_tools.socket.AF_INET, web_tools.socket.SOCK_STREAM, 6, "",
                         ("10.0.0.1", port))]
            return real_gai(host, port, *a, **k)

        def handler(request: httpx.Request) -> httpx.Response:
            fetched.append((str(request.url), request.headers.get("host")))
            if request.headers.get("host") == "public.example":
                return httpx.Response(302, headers={"location": "http://127.0.0.1:11434/api/tags"})
            return httpx.Response(200, text="SECRET LOCAL DATA",
                                  headers={"content-type": "text/plain"})

        with mock.patch.object(web_tools.socket, "getaddrinfo", fake_gai), \
             self._client_patch(handler, seen_clients):
            out = web_tools.web_fetch("http://public.example/start")
            self.assertIn("private network", out)
            self.assertEqual(len(fetched), 1)
            self.assertTrue(fetched[0][0].startswith("http://93.184.216.34/start"))
            self.assertEqual(fetched[0][1], "public.example")
            self.assertTrue(any(c.get("trust_env") is False for c in seen_clients))
            fetched.clear()
            out = web_tools.web_fetch("http://mixed.example/")
            self.assertIn("private network", out)
            self.assertEqual(fetched, [])

    def test_public_fetch_modes_and_unsupported_content(self):
        real_gai = web_tools.socket.getaddrinfo
        def fake_gai(host, port, *a, **k):
            if host == "public.example":
                return [(web_tools.socket.AF_INET, web_tools.socket.SOCK_STREAM, 6, "",
                         ("93.184.216.34", port))]
            return real_gai(host, port, *a, **k)

        def handler(request: httpx.Request) -> httpx.Response:
            path = request.url.path
            if path == "/page":
                return httpx.Response(200, content=HTML.encode(), headers={"content-type": "text/html; charset=utf-8"})
            if path == "/plain":
                return httpx.Response(200, text="hello plain", headers={"content-type": "text/plain"})
            if path == "/json":
                return httpx.Response(200, text='{"a": 1}', headers={"content-type": "application/json"})
            if path == "/big":
                return httpx.Response(200, text="x" * 500, headers={"content-type": "text/plain"})
            if path == "/bin":
                return httpx.Response(200, content=b"\x00\x01\x02", headers={"content-type": "application/octet-stream"})
            if path == "/pdf":
                return httpx.Response(200, content=make_text_pdf("Hello PDF 123"),
                                      headers={"content-type": "application/pdf"})
            return httpx.Response(404, text="no")

        with mock.patch.object(web_tools.socket, "getaddrinfo", fake_gai), \
             self._client_patch(handler):
            text = web_tools.web_fetch("http://public.example/page", mode="text")
            self.assertIn("URL: http://public.example/page", text)
            self.assertIn("Title", text)
            self.assertIn("Hello link and bold", text)
            self.assertIn("One", text)
            self.assertNotIn("secret()", text)
            self.assertNotIn("NAVIGATION", text)
            self.assertNotIn("FOOTER", text)

            md = web_tools.web_fetch("http://public.example/page", mode="markdown")
            self.assertIn("# Title", md)
            self.assertIn("[link](http://public.example/x)", md)
            self.assertIn("**bold**", md)
            self.assertIn("- One", md)
            self.assertNotIn("NAVIGATION", md)

            raw_html = web_tools.web_fetch("http://public.example/page", mode="html")
            self.assertIn("<script>secret()</script>", raw_html)
            self.assertIn("<h1>Title</h1>", raw_html)

            self.assertIn("hello plain", web_tools.web_fetch("http://public.example/plain"))
            self.assertIn('{"a": 1}', web_tools.web_fetch("http://public.example/json"))
            self.assertIn("unsupported content type", web_tools.web_fetch("http://public.example/bin"))
            self.assertIn("HTTP 404", web_tools.web_fetch("http://public.example/missing"))
            self.assertIn("Hello PDF 123", web_tools.web_fetch("http://public.example/pdf"))

            os.environ["CERYS_WEB_MAX_BYTES"] = "100"
            limited = web_tools.web_fetch("http://public.example/big")
            self.assertIn("network response capped at 100 bytes", limited)
            self.assertLess(limited.count("x"), 150)

    def test_focus_extraction_is_local_and_selects_relevant_paragraph(self):
        body = ("Cats are furry animals that sleep all day.\n\n"
                "Quantum physics studies tiny particles and entanglement in detail.\n\n"
                "Gardening tips for tomatoes and basil in spring.\n")
        real_gai = web_tools.socket.getaddrinfo
        def fake_gai(host, port, *a, **k):
            if host == "public.example":
                return [(web_tools.socket.AF_INET, web_tools.socket.SOCK_STREAM, 6, "",
                         ("93.184.216.34", port))]
            return real_gai(host, port, *a, **k)

        with mock.patch.object(web_tools.socket, "getaddrinfo", fake_gai), \
             self._client_patch(lambda req: httpx.Response(200, text=body,
                                                             headers={"content-type": "text/plain"})):
            out = web_tools.web_fetch("http://public.example/text", mode="text",
                                      prompt="quantum physics entanglement", max_chars=500)
        self.assertIn("Quantum physics", out)
        self.assertNotIn("Cats are furry", out)
        self.assertNotIn("Gardening tips", out)

    def test_cache_spill_permissions_and_cleanup(self):
        os.environ["CERYS_WEB_FETCH_CACHE_TTL"] = "3600"
        os.environ["CERYS_WEB_MAX_CHARS"] = "200"
        calls = []
        body = "A" * 2000
        real_gai = web_tools.socket.getaddrinfo
        def fake_gai(host, port, *a, **k):
            if host == "public.example":
                return [(web_tools.socket.AF_INET, web_tools.socket.SOCK_STREAM, 6, "",
                         ("93.184.216.34", port))]
            return real_gai(host, port, *a, **k)

        def handler(request):
            calls.append(str(request.url))
            return httpx.Response(200, text=body, headers={"content-type": "text/plain"})

        with mock.patch.object(web_tools.socket, "getaddrinfo", fake_gai), \
             self._client_patch(handler), \
             mock.patch.object(web_tools.net_ledger, "record_url") as rec:
            first = web_tools.web_fetch("http://public.example/long")
            second = web_tools.web_fetch("http://public.example/long")
        self.assertEqual(len(calls), 1, "second fetch is served from the owner-only cache")
        self.assertEqual(len(rec.call_args_list), 1, "cache hits are not new egress")
        self.assertIn("[...truncated to 200 chars]", first)
        self.assertIn("[full text saved:", first)
        spill_line = [l for l in first.splitlines() if l.startswith("[full text saved:")][0]
        spill_path = Path(spill_line.split(": ", 1)[1].rstrip("]"))
        self.assertTrue(spill_path.is_file())
        self.assertEqual(stat.S_IMODE(spill_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(spill_path.parent.stat().st_mode), 0o700)
        self.assertEqual(spill_path.read_text(), body)
        cache_files = list((self.cache / "web" / "cache").iterdir())
        self.assertTrue(cache_files)
        self.assertEqual(stat.S_IMODE(cache_files[0].stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(cache_files[0].parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((self.cache / "web").stat().st_mode), 0o700)
        self.assertIn("URL: http://public.example/long", second)

        # TTL 0 disables the cache; a new URL fetch goes to the network again.
        os.environ["CERYS_WEB_FETCH_CACHE_TTL"] = "0"
        with mock.patch.object(web_tools.socket, "getaddrinfo", fake_gai), \
             self._client_patch(handler):
            web_tools.web_fetch("http://public.example/long")
            web_tools.web_fetch("http://public.example/long")
        self.assertEqual(len(calls), 3)

    def test_egress_ledger_records_ok_and_error(self):
        real_gai = web_tools.socket.getaddrinfo
        def fake_gai(host, port, *a, **k):
            if host == "public.example":
                return [(web_tools.socket.AF_INET, web_tools.socket.SOCK_STREAM, 6, "",
                         ("93.184.216.34", port))]
            return real_gai(host, port, *a, **k)
        with mock.patch.object(web_tools.socket, "getaddrinfo", fake_gai), \
             self._client_patch(lambda req: httpx.Response(200, text="ok",
                                                            headers={"content-type": "text/plain"})), \
             mock.patch.object(web_tools.net_ledger, "record_url") as rec:
            web_tools.web_fetch("http://public.example/ok")
            ok_calls = [c for c in rec.call_args_list if c.kwargs.get("outcome") == "ok"]
            self.assertTrue(ok_calls)
            self.assertEqual(ok_calls[0].args[1], "cerys.web_fetch")
            rec.reset_mock()
            web_tools.web_fetch("http://127.0.0.1:1/")
            self.assertFalse(rec.called, "a refused address was never contacted: no row")
        with mock.patch.object(web_tools.socket, "getaddrinfo", fake_gai), \
             self._client_patch(lambda req: httpx.Response(500)), \
             mock.patch.object(web_tools.net_ledger, "record_url") as rec:
            web_tools.web_fetch("http://public.example/broken")
            self.assertEqual([c.kwargs["outcome"] for c in rec.call_args_list], ["error"])

    def test_egress_ledger_names_every_site_of_a_redirect(self):
        def fake_gai(host, port, *a, **k):
            return [(web_tools.socket.AF_INET, web_tools.socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

        def handler(request):
            if request.headers["host"] == "short.example":
                return httpx.Response(302, headers={"location": "http://real.example/page"})
            return httpx.Response(200, text="there", headers={"content-type": "text/plain"})
        with mock.patch.object(web_tools.socket, "getaddrinfo", fake_gai), self._client_patch(handler), \
             mock.patch.object(web_tools.net_ledger, "record_url") as rec:
            web_tools.web_fetch("http://short.example/x")
        self.assertEqual([(c.args[0], c.kwargs["outcome"]) for c in rec.call_args_list],
                         [("http://short.example/x", "ok"), ("http://real.example/page", "ok")])

    def test_schema_and_safety(self):
        schema = {t["function"]["name"]: t["function"] for t in tools.build_ollama_tools()}
        props = schema["web_fetch"]["parameters"]["properties"]
        self.assertEqual(props["mode"]["enum"], ["text", "markdown", "html"])
        self.assertEqual(props["max_chars"]["type"], "integer")
        self.assertIn("prompt", props)
        self.assertIn("web_fetch", safety.WEB_TOOLS)
        self.assertIn("web_search", safety.WEB_TOOLS)
        # wrapper exists and works through tools
        self.assertIs(tools.TOOLS["web_fetch"]["function"], tools.web_fetch)
        self.assertIn("Fetch error", tools.web_fetch("file:///etc/passwd"))


if __name__ == "__main__":
    unittest.main()
