"""P3.3 — web privacy filter, per-turn budgets, search cache (fake network/temp cache)."""

import os
import stat
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import cerys
import web_tools


class WebPrivacyBase(unittest.TestCase):
    ENV_KEYS = ("CERYS_CACHE_DIR", "CERYS_DESK_CONFIG_DIR", "CERYS_WEB_PRIVACY_FILTER",
                "CERYS_WEB_SEARCH_MAX_PER_TURN", "CERYS_WEB_SEARCH_CACHE_TTL",
                "CERYS_WEB_FETCH_MAX_PER_TURN", "CERYS_WEB_FETCH_CACHE_TTL",
                "CERYS_WEB_SEARCH_PROVIDER", "CERYS_WEB_SEARCH_FALLBACK")

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.cfg = self.base / "cfg"
        self.cache = self.base / "cache"
        self.cfg.mkdir(mode=0o700)
        self._env = {k: os.environ.get(k) for k in self.ENV_KEYS}
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(self.cfg)
        os.environ["CERYS_CACHE_DIR"] = str(self.cache)
        for k in self.ENV_KEYS[2:]:
            os.environ.pop(k, None)
        web_tools.reset_turn_budget()
        self._cerys = (cerys.TURN_ID, cerys.TOOL_TURN_ACTIVE)

    def tearDown(self):
        web_tools.reset_turn_budget()
        cerys.TURN_ID, cerys.TOOL_TURN_ACTIVE = self._cerys
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def new_turn(self):
        cerys.TURN_ID += 1
        cerys.TOOL_TURN_ACTIVE = True


class PrivacyFilterTest(WebPrivacyBase):
    def test_privacy_filter_cases(self):
        bad = [
            "API_KEY = supersecret123456",          # check_private: ok (fake key: tests redaction)
            "show me /home/user/project/config.py",
            "read ~/Documents/taxes.txt",
            "open ./src/main.py",
            "see C:\\Users\\me\\notes.txt",
            "def foo():\n    return 1",
            "def foo(): return 1",
            "SELECT * FROM users WHERE id = 1",
            "code with {braces} in it",
            "x" * 501,
        ]
        for q in bad:
            problem = web_tools._privacy_error(q)
            self.assertIsNotNone(problem, q)
        for q in ("python asyncio docs", "weather tomorrow in Paris", "what is 42?",
                  "how to use dict.get in python", "example.com status", "rust release notes"):
            self.assertIsNone(web_tools._privacy_error(q), q)

    def test_filter_blocks_before_provider_and_can_be_disabled(self):
        with mock.patch.object(web_tools, "_searxng_search") as sx, \
             mock.patch.object(web_tools, "_ddg_search") as ddg:
            out = web_tools.web_search("read /home/user/secret.txt")
        self.assertIn("Search error: privacy filter", out)
        self.assertIn("local file path", out)
        sx.assert_not_called()
        ddg.assert_not_called()
        with mock.patch.object(web_tools, "_searxng_search", return_value="[1] ok") as sx, \
             mock.patch.object(web_tools, "_ddg_search", return_value="[1] ok"):
            out = web_tools.web_search("read /home/user/secret.txt")
        self.assertIn("Search error: privacy filter", out)
        os.environ["CERYS_WEB_PRIVACY_FILTER"] = "0"
        os.environ["CERYS_WEB_SEARCH_CACHE_TTL"] = "0"
        with mock.patch.object(web_tools, "_searxng_search", return_value="[1] ok") as sx:
            out = web_tools.web_search("read /home/user/secret.txt")
        self.assertEqual(out, "[1] ok")
        sx.assert_called_once()
        # config file can disable it too
        os.environ.pop("CERYS_WEB_PRIVACY_FILTER", None)
        (self.cfg / "config.json").write_text('{"web_search": {"privacy_filter": false}}')
        with mock.patch.object(web_tools, "_searxng_search", return_value="[1] ok2") as sx:
            out = web_tools.web_search("read /home/user/secret.txt")
        self.assertEqual(out, "[1] ok2")
        sx.assert_called_once()


class BudgetTest(WebPrivacyBase):
    def test_search_budget_per_turn_and_reset(self):
        os.environ["CERYS_WEB_SEARCH_CACHE_TTL"] = "0"
        calls = []

        def fake(query, max_results, cfg):
            calls.append(query)
            return f"[1] result for {query}"

        with mock.patch.object(web_tools, "_searxng_search", side_effect=fake), \
             mock.patch.object(web_tools, "_ddg_search", side_effect=AssertionError("fallback")):
            # inactive turn is unlimited
            for i in range(10):
                self.assertIn("result for", web_tools.web_search(f"q{i}"))
            self.assertEqual(len(calls), 10)
            # active turn: 6 searches allowed, 7th blocked
            self.new_turn()
            for i in range(6):
                self.assertIn("result for", web_tools.web_search(f"turn{i}"))
            out = web_tools.web_search("turn6")
            self.assertIn("per-turn search budget reached (6 searches)", out)
            self.assertEqual(len(calls), 16)
            # a new turn resets the budget
            cerys.TURN_ID += 1
            self.assertIn("result for", web_tools.web_search("fresh"))
            # env override and 0 = unlimited
            os.environ["CERYS_WEB_SEARCH_MAX_PER_TURN"] = "0"
            self.new_turn()
            for i in range(8):
                self.assertIn("result for", web_tools.web_search(f"unlimited{i}"))

    def test_fetch_budget_and_cache_hits_are_free(self):
        os.environ["CERYS_WEB_FETCH_CACHE_TTL"] = "0"
        seen = []

        def fake_get(url, *, timeout, max_bytes, max_redirects):
            seen.append(url)
            return url, "text/plain", b"hello body", False

        with mock.patch.object(web_tools, "_guarded_get", side_effect=fake_get), \
             mock.patch.object(web_tools.net_ledger, "record_url"):
            for _ in range(10):
                self.assertIn("hello body", web_tools.web_fetch("http://public.example/a"))
            self.assertEqual(len(seen), 10)
            self.new_turn()
            for i in range(8):
                self.assertIn("hello body", web_tools.web_fetch(f"http://public.example/p{i}"))
            out = web_tools.web_fetch("http://public.example/p9")
            self.assertIn("per-turn fetch budget reached (8 fetches)", out)
            self.assertEqual(len(seen), 18)
            self.assertEqual(web_tools.web_fetch("http://public.example/never"), out)

        # with cache on, a cached URL does not consume the new turn's budget
        os.environ["CERYS_WEB_FETCH_CACHE_TTL"] = "3600"
        os.environ["CERYS_WEB_FETCH_MAX_PER_TURN"] = "1"
        self.new_turn()
        seen.clear()
        with mock.patch.object(web_tools, "_guarded_get", side_effect=fake_get), \
             mock.patch.object(web_tools.net_ledger, "record_url"):
            self.assertIn("hello body", web_tools.web_fetch("http://public.example/cached"))
            self.assertEqual(len(seen), 1)
            # same URL from cache: allowed even though budget is used up
            self.assertIn("hello body", web_tools.web_fetch("http://public.example/cached"))
            self.assertEqual(len(seen), 1)
            self.assertIn("budget reached", web_tools.web_fetch("http://public.example/other"))
            self.assertEqual(len(seen), 1)

    def test_search_cache_hit_is_free_and_owner_only(self):
        os.environ["CERYS_WEB_SEARCH_CACHE_TTL"] = "3600"
        os.environ["CERYS_WEB_SEARCH_MAX_PER_TURN"] = "1"
        calls = []

        def fake(query, max_results, cfg):
            calls.append(query)
            return f"[1] cached answer for {query}"

        self.new_turn()
        with mock.patch.object(web_tools, "_searxng_search", side_effect=fake):
            first = web_tools.web_search("cache query")
            self.assertIn("cached answer", first)
            self.assertEqual(len(calls), 1)
            again = web_tools.web_search("cache query")
            self.assertEqual(again, first)
            self.assertEqual(len(calls), 1)          # cache hit: no provider, no budget
            blocked = web_tools.web_search("other query")
            self.assertIn("budget reached", blocked)
        d = self.cache / "web" / "search_cache"
        files = list(d.glob("*.json"))
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
        self.assertEqual(d.stat().st_mode & 0o777, 0o700)
        # fresh queries use the shorter TTL
        cfg = {"cache_ttl_s": 1000, "fresh_ttl_s": 100}
        self.assertEqual(web_tools._search_ttl(cfg, "latest python news"), 100)
        self.assertEqual(web_tools._search_ttl(cfg, "python docs"), 1000)
        # TTL 0 disables cache (fresh turn + unlimited budget for the two calls)
        os.environ["CERYS_WEB_SEARCH_CACHE_TTL"] = "0"
        os.environ["CERYS_WEB_SEARCH_MAX_PER_TURN"] = "0"
        self.new_turn()
        with mock.patch.object(web_tools, "_searxng_search", side_effect=fake):
            web_tools.web_search("cache query")
            web_tools.web_search("cache query")
        self.assertEqual(len(calls), 3)
        # expired/bad cache entries are ignored
        os.environ["CERYS_WEB_SEARCH_CACHE_TTL"] = "3600"
        f = files[0]
        f.write_text("not json")
        self.assertIsNone(web_tools._search_cache_get(f.stem, "cache query", 5, 3600))

    def test_errors_not_cached(self):
        os.environ["CERYS_WEB_SEARCH_CACHE_TTL"] = "3600"
        calls = []

        def fail(query, max_results, cfg):
            calls.append(query)
            raise web_tools.WebError("down")

        with mock.patch.object(web_tools, "_searxng_search", side_effect=fail), \
             mock.patch.object(web_tools, "_ddg_search", side_effect=web_tools.WebError("also down")):
            out = web_tools.web_search("broken service")
        self.assertIn("Search error:", out)
        with mock.patch.object(web_tools, "_searxng_search", return_value="[1] recovered"):
            self.assertEqual(web_tools.web_search("broken service"), "[1] recovered")


class TurnHookTest(WebPrivacyBase):
    def test_chat_wrapper_marks_active_turn(self):
        seen = {}
        old_chat_turn = cerys._chat_turn
        try:
            def fake_turn(message, ctx=""):
                seen["id"] = cerys.TURN_ID
                seen["active"] = cerys.TOOL_TURN_ACTIVE
                return "ok"
            cerys._chat_turn = fake_turn
            before = cerys.TURN_ID
            self.assertEqual(cerys.chat("hi", ""), "ok")
            self.assertEqual(seen["id"], before + 1)
            self.assertTrue(seen["active"])
            self.assertFalse(cerys.TOOL_TURN_ACTIVE)

            def crash(message, ctx=""):
                raise RuntimeError("boom")
            cerys._chat_turn = crash
            with self.assertRaises(RuntimeError):
                cerys.chat("hi", "")
            self.assertFalse(cerys.TOOL_TURN_ACTIVE)
        finally:
            cerys._chat_turn = old_chat_turn
            cerys.TOOL_TURN_ACTIVE = self._cerys[1]


if __name__ == "__main__":
    unittest.main()
