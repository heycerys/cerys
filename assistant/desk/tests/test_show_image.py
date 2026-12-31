"""show_image on the desk: a picture from the web in both Repls (../scripts/web_picture.py). No network: the search and the sites are made up here."""
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import cerys  # noqa: E402,F401
import tools  # noqa: E402
import web_tools  # noqa: E402
from safety import Safety  # noqa: E402


def photo(colour, size=(1500, 1000)) -> bytes:
    from PIL import Image
    out = io.BytesIO()
    Image.new("RGB", size, colour).save(out, "JPEG")
    return out.getvalue()


LIST = [{"img_src": "https://busy.example/1.jpg", "url": "https://busy.example/", "title": "Busy"},
        {"img_src": "https://birds.example/red.jpg", "url": "https://birds.example/cardinal", "title": "Northern Cardinal"},
        {"img_src": "https://birds.example/blue.jpg", "url": "https://birds.example/jay", "title": "Blue Jay"}]


class ShowImage(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="cerys-show-")
        self.addCleanup(tmp.cleanup)
        env = mock.patch.dict(os.environ, {"CERYS_CACHE_DIR": str(Path(tmp.name) / "cache"), "CERYS_DESK_CONFIG_DIR": str(Path(tmp.name) / "cfg")})
        env.start()
        self.addCleanup(env.stop)
        tools._web_picture = None
        self.searches, self.asked = [], []
        outer = self

        class Client:
            def __init__(self, **kw):
                outer.client = kw

            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def get(self, url, params=None):
                outer.searches.append((url, params))
                return mock.Mock(json=lambda: json.loads(json.dumps({"results": LIST})), raise_for_status=lambda: None)

        def get(url, **kw):
            self.asked.append(url)
            if "busy" in url:
                raise web_tools.WebError("page returned HTTP 429")
            return url, "image/jpeg", photo("red" if "red" in url else "blue"), False
        for target, new in (("httpx.Client", Client), ("_guarded_get", get)):
            p = mock.patch.object(web_tools.httpx, "Client", new) if "." in target else mock.patch.object(web_tools, target, new)
            p.start()
            self.addCleanup(p.stop)

    def test_the_first_real_picture_is_shown_and_kept_owner_only(self):
        got = tools.execute_tool("show_image", {"query": "cardinal bird"})
        self.assertIn('Showing "Northern Cardinal" from birds.example (1280x853)', got)
        self.assertEqual(self.asked, ["https://busy.example/1.jpg", "https://birds.example/red.jpg"])
        self.assertEqual((self.searches[0][1]["categories"], self.searches[0][1]["safesearch"], self.client["trust_env"]), ("images", 1, False))
        self.assertEqual(len(got.images), 1)
        path = Path(got.images[0]["path"])
        self.assertEqual((path.stat().st_mode & 0o777, got.images[0]["name"]), (0o600, "Northern Cardinal, birds.example"))
        import pictures
        self.assertEqual(pictures.add(got.images[0])["width"], 1280)          # both Repls show it from this

    def test_another_one_is_another_one(self):
        tools.execute_tool("show_image", {"query": "cardinal bird"})
        got = tools.execute_tool("show_image", {"query": "cardinal bird", "number": 3})
        self.assertIn("Blue Jay", got)
        self.assertEqual(len(self.searches), 1)
        self.assertTrue(tools.execute_tool("show_image", {"query": "cardinal bird", "number": 4}).startswith("Error"))

    def test_without_a_search_of_its_own(self):
        """The laptop: DuckDuckGo only when explicitly allowed, as web_search does; none stays local."""
        went = []

        class DDGS:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def images(self, q, **kw):
                went.append((q, kw["safesearch"]))
                return [{"image": r["img_src"], "url": r["url"], "title": r["title"]} for r in LIST]

        def gone(*_a, **_k):
            raise OSError("nothing there")
        with mock.patch.object(web_tools.httpx, "Client", gone), mock.patch.dict(sys.modules, {"ddgs": mock.Mock(DDGS=DDGS)}):
            self.assertTrue(tools.execute_tool("show_image", {"query": "blue jay"}).startswith("Error"))
            self.assertEqual(went, [])
            with mock.patch.dict(os.environ, {"CERYS_WEB_SEARCH_FALLBACK": "ddg"}):
                got = tools.execute_tool("show_image", {"query": "cardinal bird"})
                self.assertIn("Northern Cardinal", got)
                self.assertIn("DuckDuckGo", got)
                self.assertEqual(went, [("cardinal bird", "moderate")])
        self.assertNotIn("DuckDuckGo", tools.execute_tool("show_image", {"query": "robin"}))

    def test_the_laptop_asks_her_brain(self):
        import brain_link
        sent = []

        def request(_self, method, path, body=None, timeout=0):
            sent.append((method, path, body))
            return {"answers": [], "results": LIST if body["category"] == "images" else [{"title": "Docs", "url": "https://docs.example/", "content": "words"}]}

        def gone(*_a, **_k):
            raise OSError("nothing there")
        no_duck = {"ddgs": mock.Mock(DDGS=mock.Mock(side_effect=AssertionError("went to DuckDuckGo")))}
        with mock.patch.object(web_tools.httpx, "Client", gone), mock.patch.dict(sys.modules, no_duck), mock.patch.object(brain_link.BrainClient, "request", request), \
                mock.patch.dict(os.environ, {"CERYS_BRAIN_URL": "https://workstation.example:8443"}):
            got = tools.execute_tool("show_image", {"query": "cardinal bird"})
            self.assertIn("Northern Cardinal", got)
            self.assertNotIn("DuckDuckGo", got)
            self.assertIn("https://docs.example/", tools.execute_tool("web_search", {"query": "some docs"}))
        self.assertEqual(sent, [("POST", "/api/search", {"query": "cardinal bird", "category": "images"}), ("POST", "/api/search", {"query": "some docs", "category": "general"})])
        with mock.patch.dict(os.environ, {"CERYS_BRAIN_URL": "http://127.0.0.1:8190"}):
            self.assertEqual(web_tools._brain_elsewhere(), "")          # here it would only ask the same search again

    def test_nothing_private_goes_into_the_search(self):
        for query in ("/home/someone/taxes/2026.pdf", "a\nb", ""):
            self.assertTrue(tools.execute_tool("show_image", {"query": query}).startswith("Error"), query)
        self.assertEqual(self.searches, [])

    def test_the_rules_know_it(self):
        s = Safety([Path(tempfile.gettempdir())])
        for mode in ("chat", "plan", "auto"):
            self.assertEqual(s.check(mode, "show_image", {"query": "a bird"})[0], s.check(mode, "web_search", {"query": "a bird"})[0], mode)


if __name__ == "__main__":
    unittest.main()
