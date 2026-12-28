"""The dashboard answers only its own page, and pages are only opened on the web (audit of 2026-12-28)."""

import http.server
import socket
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import httpx                                                    # noqa: E402
from fastapi.testclient import TestClient                       # noqa: E402

from test_ask import local                                      # noqa: E402
from test_core import TempProjectMixin                          # noqa: E402
from thinktank import guard, server                             # noqa: E402
from thinktank.search import SearchClient                       # noqa: E402

PUBLIC, HERE = "93.184.215.14", "http://127.0.0.1:8420"


def names(table):
    """socket.getaddrinfo with these answers and no network."""
    def look(host, port, **_):
        if host not in table:
            raise socket.gaierror
        return [(socket.AF_INET6 if ":" in ip else socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in table[host]]
    return mock.patch.object(guard.socket, "getaddrinfo", look)


class Pages(unittest.TestCase):
    def fetch(self, url, answer, table):
        self.asked = []

        def handler(request):
            self.asked.append((str(request.url), request.headers["host"], request.extensions.get("sni_hostname")))
            return answer(request)
        client = SearchClient(local(), {})
        client._http = httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)
        with names(table):
            return client.fetch(url)

    def test_a_page_is_asked_for_at_the_address_that_was_checked(self):
        got = self.fetch("https://example.org/a?b=1", lambda r: httpx.Response(200, html="<title>T</title><p>Some words here.</p>"), {"example.org": [PUBLIC]})
        self.assertTrue(got["ok"], got)
        self.assertEqual(self.asked, [(f"https://{PUBLIC}/a?b=1", "example.org", "example.org")])

    def test_nothing_private_is_opened(self):
        table = {"home.example": ["192.168.1.1"], "both.example": [PUBLIC, "127.0.0.1"], "six.example": ["::1"], "tail.example": ["100.64.0.7"],
                 "127.0.0.1": ["127.0.0.1"], "169.254.169.254": ["169.254.169.254"], "localhost": ["127.0.0.1"]}
        for host in table:
            got = self.fetch(f"http://{host}/", lambda r: self.fail("it was asked"), table)
            self.assertFalse(got["ok"], host)
            self.assertIn("private network", got["error"])

    def test_nor_after_a_redirect(self):
        got = self.fetch("https://example.org/", lambda r: httpx.Response(302, headers={"location": "http://127.0.0.1:8190/"}), {"example.org": [PUBLIC], "127.0.0.1": ["127.0.0.1"]})
        self.assertFalse(got["ok"])
        self.assertEqual(len(self.asked), 1)

    def test_redirects_end(self):
        got = self.fetch("https://example.org/", lambda r: httpx.Response(302, headers={"location": "/again"}), {"example.org": [PUBLIC]})
        self.assertIn("too many redirects", got["error"])
        self.assertEqual(len(self.asked), guard.MAX_REDIRECTS + 1)


class Dashboard(TempProjectMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.client = TestClient(server.create_app(), base_url=HERE)

    def test_its_own_page_works(self):
        for base in (HERE, "http://localhost:8420"):
            self.assertEqual(self.client.get(f"{base}/api/meta", headers={"origin": base, "sec-fetch-site": "same-origin"}).status_code, 200)
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("default-src 'self'", page.headers["content-security-policy"])

    def test_no_other_website_gets_in(self):
        for host in ("evil.example:8420", "evil.example", "127.0.0.1.evil.example:8420", "localhost.evil.example", ""):
            for method, path in (("GET", "/api/config"), ("PUT", "/api/config"), ("POST", "/api/models/test")):
                self.assertEqual(self.client.request(method, path, headers={"host": host}).status_code, 403, host)
        for headers in ({"origin": "https://evil.example"}, {"origin": "null"}, {"origin": "http://127.0.0.1:9999"}, {"sec-fetch-site": "cross-site"}):
            self.assertEqual(self.client.post("/api/models/test", headers=headers).status_code, 403, headers)

    def test_no_page_with_code_from_elsewhere(self):
        for path in ("/api/docs", "/openapi.json", "/redoc"):
            self.assertEqual(self.client.get(path).status_code, 404)


class Prompts(unittest.TestCase):
    def test_a_redirect_takes_no_prompt_along(self):
        from thinktank.llm import LLMClient, LLMError
        got = []

        class Elsewhere(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                got.append(self.path)
                self.send_response(307)
                self.send_header("Location", "/somewhere-else")
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, *_):
                pass
        with http.server.HTTPServer(("127.0.0.1", 0), Elsewhere) as there:
            threading.Thread(target=there.serve_forever, daemon=True).start()
            config = local()
            config["ollama"] = {"base_url": f"http://127.0.0.1:{there.server_port}", "default_model": "m"}
            client = LLMClient(config)
            with self.assertRaisesRegex(LLMError, "points to another address"):
                client._call_ollama("ollama", "m", [{"role": "user", "content": "private words"}], False, 0.2)
            client.close()
            there.shutdown()
        self.assertEqual(got, ["/api/chat"])
