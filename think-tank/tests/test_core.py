"""Unit tests for the think tank core. No network or model calls are made."""

from __future__ import annotations

import copy
import json
import os
import stat
import tempfile
import unittest
from pathlib import Path

from thinktank import config as cfgmod
from thinktank import store
from thinktank.llm import Budget, BudgetExceeded, LLMClient, parse_json_text
from thinktank.pipeline import (
    Pipeline, extract_ids, validate_critic, validate_list, validate_queries,
    _validate_wildcard,
)
from thinktank.report import render_html, render_markdown
from thinktank.utils import (
    canonical_url, clamp_number, default_check_back, is_duplicate, parse_confidence,
    parse_date, safe_http_url, slugify, text_similarity,
)


class TempProjectMixin:
    """Redirect config/store paths to a temporary directory."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._orig = {
            "DATA_DIR": cfgmod.DATA_DIR, "RUNS_DIR": cfgmod.RUNS_DIR,
            "REPORTS_DIR": cfgmod.REPORTS_DIR, "PROMPTS_DIR": cfgmod.PROMPTS_DIR,
            "STATIC_DIR": cfgmod.STATIC_DIR, "DIALOG_DIR": cfgmod.DIALOG_DIR,
            "DB_PATH": cfgmod.DB_PATH, "CONFIG_PATH": cfgmod.CONFIG_PATH,
            "SECRETS_PATH": cfgmod.SECRETS_PATH, "store_DB": store.DB_PATH,
            "initialized": store._INITIALIZED,
        }
        cfgmod.DATA_DIR = self.root / "data"
        cfgmod.RUNS_DIR = self.root / "data" / "runs"
        cfgmod.REPORTS_DIR = self.root / "reports"
        cfgmod.PROMPTS_DIR = self.root / "prompts"
        cfgmod.STATIC_DIR = self.root / "static"
        cfgmod.DIALOG_DIR = self.root / "docs"
        cfgmod.DB_PATH = self.root / "data" / "thinktank.db"
        cfgmod.CONFIG_PATH = self.root / "data" / "config.json"
        cfgmod.SECRETS_PATH = self.root / "data" / "secrets.json"
        store.DB_PATH = cfgmod.DB_PATH
        store._INITIALIZED = False

    def tearDown(self) -> None:
        for key, value in self._orig.items():
            if key == "store_DB":
                store.DB_PATH = value
            elif key == "initialized":
                store._INITIALIZED = value
            else:
                setattr(cfgmod, key, value)
        self.tmp.cleanup()


class JsonParsingTests(unittest.TestCase):
    def test_plain(self):
        self.assertEqual(parse_json_text('{"a": 1}'), {"a": 1})

    def test_fenced(self):
        self.assertEqual(parse_json_text('```json\n{"a": [1, 2]}\n```'), {"a": [1, 2]})

    def test_prose_wrapped(self):
        self.assertEqual(parse_json_text('Here is the answer:\n{"ok": true}\nHope that helps.'), {"ok": True})

    def test_trailing_comma(self):
        self.assertEqual(parse_json_text('{"a": 1, "b": [1, 2,],}'), {"a": 1, "b": [1, 2]})

    def test_single_quotes_fallback(self):
        self.assertEqual(parse_json_text("{'a': 'b'}"), {"a": "b"})

    def test_invalid_raises(self):
        with self.assertRaises(ValueError):
            parse_json_text("not json at all")


class UtilsTests(unittest.TestCase):
    def test_canonical_url(self):
        url = "https://www.Example.com/path/?utm_source=x&b=2&a=1#frag"
        self.assertEqual(canonical_url(url), "https://example.com/path?a=1&b=2")
        self.assertEqual(canonical_url("not a url"), "")
        self.assertEqual(canonical_url("javascript:alert(1)"), "")

    def test_safe_url_and_slug(self):
        self.assertEqual(safe_http_url("https://example.com/x"), "https://example.com/x")
        self.assertEqual(safe_http_url("javascript:alert(1)"), "")
        self.assertEqual(slugify("Small Business Logistics!"), "small-business-logistics")

    def test_dedupe(self):
        self.assertTrue(is_duplicate("AI code review assistant", "AI code review assistant!"))
        self.assertFalse(is_duplicate("AI code review assistant", "Warehouse inventory forecasting"))
        self.assertGreater(text_similarity("AI code review assistant", "AI code review assistant"), 0.8)

    def test_confidence(self):
        self.assertEqual(parse_confidence(0.6), 0.6)
        self.assertEqual(parse_confidence("high"), 0.8)
        self.assertEqual(parse_confidence("low"), 0.3)
        self.assertEqual(parse_confidence("80%"), 0.8)
        self.assertEqual(parse_confidence(75), 0.75)
        self.assertEqual(parse_confidence(None), 0.5)

    def test_numbers_and_dates(self):
        self.assertEqual(clamp_number("12/10", 0, 10, 0), 10.0)
        self.assertEqual(clamp_number("abc", 0, 10, 3), 3.0)
        self.assertEqual(parse_date("Published 2026-03-05"), "2026-03-05")
        self.assertIsNone(parse_date("soon"))
        self.assertRegex(default_check_back("6-12 months"), r"^\d{4}-\d{2}-\d{2}$")

    def test_extract_ids(self):
        self.assertEqual(extract_ids(["g1", "G2, G1", "nope"], "G"), ["G1", "G2"])
        self.assertEqual(extract_ids("C3 and c1", "C"), ["C3", "C1"])


class ConfigStoreTests(TempProjectMixin, unittest.TestCase):
    def test_config_roundtrip(self):
        cfg = cfgmod.load_config()
        self.assertEqual(cfg["provider"], "cerys")  # Cerys's brain is the default
        self.assertIn("scoring_weights", cfg["run"])
        saved = cfgmod.save_config({**cfg, "provider": "api", "run": {**cfg["run"], "ideas_per_report": "3", "max_llm_calls": 12}})
        self.assertEqual(saved["provider"], "api")
        self.assertEqual(saved["run"]["ideas_per_report"], 3)
        loaded = cfgmod.load_config()
        self.assertEqual(loaded["run"]["ideas_per_report"], 3)
        # Missing keys are filled from defaults.
        raw = json.loads(cfgmod.CONFIG_PATH.read_text())
        del raw["search"]
        cfgmod.CONFIG_PATH.write_text(json.dumps(raw))
        self.assertIn("max_pages", cfgmod.load_config()["search"])

    def test_secrets_private_and_sanitized(self):
        cfg = cfgmod.load_config()
        cfgmod.save_secrets({"api_key": "sk-secret-test", "tavily_api_key": "tv-secret"})
        mode = stat.S_IMODE(os.stat(cfgmod.SECRETS_PATH).st_mode)
        self.assertEqual(mode, 0o600)
        loaded = cfgmod.load_secrets()
        self.assertEqual(loaded["api_key"], "sk-secret-test")
        sanitized = cfgmod.sanitize_config(cfg, loaded)
        blob = json.dumps(sanitized)
        self.assertNotIn("sk-secret-test", blob)
        self.assertNotIn("tv-secret", blob)
        self.assertTrue(sanitized["secrets_status"]["api_key_set"])
        # Saving only new config must not leak secrets_status into the config file.
        cfgmod.save_config({**sanitized})
        raw_cfg = cfgmod.CONFIG_PATH.read_text()
        self.assertNotIn("secrets_status", raw_cfg)

    def test_save_secrets_strips_blank_values(self):
        cfgmod.save_secrets({"api_key": "  abc  ", "tavily_api_key": ""})
        self.assertEqual(cfgmod.load_secrets(), {"api_key": "abc", "tavily_api_key": ""})

    def test_role_routes(self):
        cfg = cfgmod.load_config()
        cfg["provider"] = "ollama"
        cfg["role_models"]["scout"] = "llama3.2:latest"
        cfg["role_providers"]["critic"] = "api"
        cfg["api"]["default_model"] = "big-model"
        self.assertEqual(cfgmod.role_route(cfg, "scout"), ("ollama", "llama3.2:latest"))
        self.assertEqual(cfgmod.role_route(cfg, "critic"), ("api", "big-model"))
        self.assertEqual(cfgmod.role_route(cfg, "judge"), ("ollama", "qwen3:8b"))

    def test_store_roundtrip(self):
        store.init_db()
        store.create_run("r1", "developer tooling", "ollama", {"scout": {"provider": "ollama", "model": "m"}})
        store.add_sources("r1", [{"id": "S1", "title": "T", "url": "https://example.com", "domain": "example.com",
                                  "snippet": "snip", "fetched": True, "text_chars": 10, "error": ""}])
        store.add_signal("r1", {"id": "G1", "title": "Sig", "summary": "Sum", "kind": "leading",
                                "category": "research", "source_ids": ["S1"], "source_url": "https://example.com"})
        store.add_prediction("r1", {"id": "P1", "what_breaks": "X", "who_it_hits": "Y", "horizon": "6 months",
                                   "check_back_date": "2027-01-01", "confidence": 0.7,
                                   "evidence_sids": ["G1"], "evidence": [{"title": "T", "url": "https://example.com"}]})
        idea_id = store.add_idea("r1", {"id": "I1", "title": "Idea", "problem": "P", "who_has_it": "W",
                                        "persona": "engineer", "evidence_sids": ["G1"],
                                        "critic": {"verdict": "keep", "competitors": []},
                                        "verdict": "keep", "scores": {"buildability": 7}, "status": "survivor"})
        store.update_idea(idea_id, rank=1, status="top", total_score=7.5, scores={"buildability": 7.5})
        fb = store.add_feedback(idea_id, 5, "great")
        self.assertEqual(fb["rating"], 5)
        detail = store.get_run_detail("r1")
        self.assertEqual(detail["signals"][0]["source_ids"], ["S1"])
        self.assertEqual(detail["predictions"][0]["evidence_sids"], ["G1"])
        self.assertEqual(detail["ideas"][0]["status"], "top")
        self.assertEqual(detail["ideas"][0]["scores"]["buildability"], 7.5)
        self.assertEqual(len(detail["ideas"][0]["feedback"]), 1)
        stats = store.stats()
        self.assertEqual(stats["runs"], 1)
        self.assertEqual(stats["signals"], 1)
        self.assertEqual(stats["feedback"], 1)
        self.assertEqual(len(store.list_ideas()), 1)
        # stale running runs marked failed
        store.create_run("r2", "fintech", "ollama", {})
        store.mark_stale_runs()
        self.assertEqual(store.get_run("r2")["status"], "failed")

    def _run_with_everything(self, run_id: str) -> int:
        store.create_run(run_id, "farming", "ollama", {})
        store.add_sources(run_id, [{"id": "S1", "title": "T", "url": "https://example.com", "domain": "example.com",
                                    "snippet": "s", "fetched": True, "text_chars": 1, "error": ""}])
        store.add_signal(run_id, {"id": "G1", "title": "Sig", "summary": "Sum", "kind": "leading"})
        store.add_prediction(run_id, {"id": "P1", "what_breaks": "X", "who_it_hits": "Y", "horizon": "soon"})
        idea_id = store.add_idea(run_id, {"id": "I1", "title": "Idea", "status": "survivor"})
        store.add_feedback(idea_id, 4, "ok")
        return idea_id

    def test_delete_run_takes_everything_it_made(self):
        store.init_db()
        cfgmod.REPORTS_DIR.mkdir(parents=True, exist_ok=True)
        cfgmod.RUNS_DIR.mkdir(parents=True, exist_ok=True)
        self._run_with_everything("keep")
        self._run_with_everything("gone")
        (cfgmod.REPORTS_DIR / "gone.html").write_text("x")
        (cfgmod.RUNS_DIR / "gone.json").write_text("{}")
        outside = self.root / "outside.md"
        outside.write_text("keep me")
        store.update_run("gone", status="completed", report_html="gone.html", report_md="../outside.md",
                         raw_json="data/runs/gone.json")
        # a running run is refused
        with self.assertRaises(ValueError):
            store.delete_run("keep")
        out = store.delete_run("gone")
        self.assertTrue(out["deleted"])
        self.assertEqual(out["removed"], {"feedback": 1, "ideas": 1, "signals": 1, "predictions": 1, "sources": 1})
        self.assertIsNone(store.get_run("gone"))
        self.assertFalse((cfgmod.REPORTS_DIR / "gone.html").exists())
        self.assertFalse((cfgmod.RUNS_DIR / "gone.json").exists())
        self.assertTrue(outside.exists(), "a report name never reaches outside the reports folder")
        stats = store.stats()
        self.assertEqual((stats["runs"], stats["ideas"], stats["feedback"]), (1, 1, 1))
        self.assertFalse(store.delete_run("gone")["deleted"])

    def test_delete_one_idea_signal_prediction(self):
        store.init_db()
        idea_id = self._run_with_everything("r1")
        detail = store.get_run_detail("r1")
        self.assertTrue(store.delete_idea(idea_id))
        self.assertTrue(store.delete_signal(detail["signals"][0]["id"]))
        self.assertTrue(store.delete_prediction(detail["predictions"][0]["id"]))
        self.assertFalse(store.delete_idea(idea_id))
        stats = store.stats()
        self.assertEqual((stats["ideas"], stats["feedback"], stats["signals"], stats["predictions"]), (0, 0, 0, 0))
        self.assertEqual(stats["runs"], 1)


class ValidationTests(unittest.TestCase):
    def test_validate_queries(self):
        self.assertEqual(validate_queries({"queries": ["a", "b"]})["queries"], ["a", "b"])
        self.assertEqual(validate_queries(["a"])["queries"], ["a"])
        with self.assertRaises(ValueError):
            validate_queries({"queries": []})
        with self.assertRaises(ValueError):
            validate_queries("nope")

    def test_validate_list(self):
        self.assertEqual(validate_list("signals")({"signals": [{"t": 1}, "junk"]})["signals"], [{"t": 1}])
        with self.assertRaises(ValueError):
            validate_list("scores", require_nonempty=True)({"scores": []})

    def test_validate_critic(self):
        self.assertEqual(validate_critic({"verdict": "keep"})["verdict"], "keep")
        with self.assertRaises(ValueError):
            validate_critic({"unrelated": 1})

    def test_validate_wildcard(self):
        data = _validate_wildcard({"outside_trend": "t", "ideas": [{"x": 1}, "bad"]})
        self.assertEqual(data["outside_trend"], "t")
        self.assertEqual(data["ideas"], [{"x": 1}])


class BudgetAndClientTests(unittest.TestCase):
    def test_budget_caps(self):
        b = Budget(max_calls=2, max_tokens=1000)
        b.check()
        b.record(50, 50)
        b.check()
        b.record(10, 0)
        with self.assertRaises(BudgetExceeded):
            b.check()  # call cap reached
        t = Budget(max_calls=10, max_tokens=100)
        t.record(60, 40)
        with self.assertRaises(BudgetExceeded):
            t.check()  # token cap reached

    def test_client_route_overrides(self):
        cfg = copy.deepcopy(cfgmod.DEFAULT_CONFIG)
        cfg["provider"] = "ollama"
        client = LLMClient(cfg, {})
        self.assertEqual(client.route("scout"), ("ollama", "qwen3:8b"))
        client.close()
        cfg["role_models"]["judge"] = "big"
        cfg["role_providers"]["judge"] = "api"
        client = LLMClient(cfg, {}, model_overrides={"critic": {"provider": "api", "model": "crit"}})
        self.assertEqual(client.route("judge"), ("api", "big"))
        self.assertEqual(client.route("critic"), ("api", "crit"))
        self.assertEqual(client.usage_summary()["by_provider"], {})
        client.close()


class PipelineHelperTests(unittest.TestCase):
    def setUp(self):
        self.cfg = copy.deepcopy(cfgmod.DEFAULT_CONFIG)
        self.pipe = Pipeline("test-run", "developer tooling", self.cfg, {}, verbose=False)
        self.pipe.source_by_id = {
            "S1": {"id": "S1", "title": "Source One", "url": "https://example.com/a"},
            "S2": {"id": "S2", "title": "Source Two", "url": "https://example.com/b"},
        }
        self.pipe.signals = [
            {"id": "G1", "title": "Signal 1", "summary": "S1", "kind": "leading", "category": "research",
             "source_ids": ["S1"], "source_url": "https://example.com/a"},
        ]

    def tearDown(self):
        self.pipe.client.close()
        self.pipe.search.close()

    def test_normalize_signal_rejects_bad_source(self):
        good = self.pipe._normalize_signal({"title": "T", "summary": "S", "source_ids": ["S1"], "kind": "leading", "category": "research"})
        self.assertIsNotNone(good)
        self.assertEqual(good["source_ids"], ["S1"])
        bad = self.pipe._normalize_signal({"title": "T", "summary": "S", "source_ids": ["S99"]})
        self.assertIsNone(bad)
        lagging = self.pipe._normalize_signal({"title": "Complaint", "summary": "S", "source_ids": ["S1"], "category": "complaints"})
        self.assertEqual(lagging["kind"], "lagging")
        self.assertEqual(lagging["category"], "complaints")

    def test_resolve_signal_ids(self):
        self.assertEqual(self.pipe._resolve_signal_ids(["G1", "G9"]), ["G1"])
        self.assertEqual(self.pipe._resolve_signal_ids(["S1"]), ["G1"])
        self.assertEqual(self.pipe._resolve_signal_ids(["S2"]), [])

    def test_normalize_idea_requires_evidence_and_who(self):
        base = {"title": "Idea", "problem": "A problem", "who_has_it": "Devs", "solution": "Tool", "evidence_sids": ["G1"]}
        idea, reason = self.pipe._normalize_idea(base, "engineer")
        self.assertIsNotNone(idea)
        self.assertEqual(idea["evidence"][0]["url"], "https://example.com/a")
        no_evidence = {**base, "evidence_sids": ["S2"]}
        self.assertIsNone(self.pipe._normalize_idea(no_evidence, "engineer")[0])
        no_who = {**base, "who_has_it": ""}
        self.assertIsNone(self.pipe._normalize_idea(no_who, "engineer")[0])

    def test_duplicate_idea_detection(self):
        idea, _ = self.pipe._normalize_idea({"title": "AI code review bot", "problem": "Slow code reviews", "who_has_it": "Teams", "evidence_sids": ["G1"]}, "engineer")
        other, _ = self.pipe._normalize_idea({"title": "AI code review bot!", "problem": "Slow code reviews", "who_has_it": "Teams", "evidence_sids": ["G1"]}, "investor")
        self.assertTrue(self.pipe._is_duplicate_idea(other, [idea]))

    def test_critic_normalization_uses_only_real_candidates(self):
        candidates = [{"id": "C1", "title": "Competitor One", "url": "https://comp.example", "snippet": ""}]
        data = {
            "verdict": "Drop",
            "competition_level": "High",
            "failure_reasons": ["Already solved", 123],
            "competitors": [
                {"candidate_id": "C1", "name": "Comp One", "note": "Direct competitor"},
                {"candidate_id": "C9", "name": "Hallucinated Inc", "note": "made up"},
            ],
            "notes": "Too late",
        }
        critic = self.pipe._normalize_critic(data, candidates)
        self.assertEqual(critic["verdict"], "drop")
        self.assertEqual(critic["competition_level"], "high")
        self.assertEqual(len(critic["competitors"]), 1)
        self.assertEqual(critic["competitors"][0]["url"], "https://comp.example")
        self.assertEqual(critic["competitors"][0]["candidate_id"], "C1")
        self.assertNotIn("Hallucinated", json.dumps(critic))
        # unknown severity defaults to unknown/keep
        relaxed = self.pipe._normalize_critic({"verdict": "maybe", "competition_level": "??"}, [])
        self.assertEqual(relaxed["verdict"], "keep")
        self.assertEqual(relaxed["competition_level"], "unknown")


class ReportTests(unittest.TestCase):
    def _ctx(self):
        return {
            "run_id": "20261215-120000-abcd",
            "industry": "developer tooling",
            "started_at": "2026-12-15T12:00:00Z",
            "finished_at": "2026-12-15T12:05:00Z",
            "status": "completed",
            "notes": ["One batch failed"],
            "wildcard_trend": "Gaming live-ops comes to dev tools",
            "sources": [{"id": "S1", "title": "Source One", "url": "https://example.com/a", "fetched": True, "error": ""}],
            "signals": [{"id": "G1", "title": "Signal", "summary": "A <b>summary</b>", "kind": "leading",
                         "category": "research", "quote": "q", "date": "2026-01-01",
                         "source_url": "https://example.com/a", "source_title": "Source One"}],
            "predictions": [{"id": "P1", "what_breaks": "Things break", "who_it_hits": "Devs",
                             "horizon": "6-12 months", "check_back_date": "2027-06-01", "confidence": 0.7,
                             "evidence": [{"title": "Source One", "url": "https://example.com/a"}], "reasoning": "Why"}],
            "ideas": [
                {
                    "id": "I1", "rank": 1, "title": "Top idea <script>alert(1)</script>",
                    "problem": "Problem", "who_has_it": "Devs", "solution": "Solution",
                    "software_angle": "Web app", "why_now": "Now", "persona": "engineer",
                    "evidence_sids": ["G1"], "evidence": [{"title": "Source One", "url": "https://example.com/a"}],
                    "verdict": "keep",
                    "critic": {"verdict": "keep", "competition_level": "medium",
                               "failure_reasons": ["Risk"], "competitors": [{"name": "Comp", "url": "https://comp.example", "note": "Direct"}],
                               "notes": "Decent"},
                    "scores": {"buildability": 8, "timing": 7, "newness": 6, "competition": 5, "market_size": 7, "helps_people": 8},
                    "total_score": 6.95, "rationale": "Good", "status": "top",
                },
                {
                    "id": "I2", "title": "Cut idea", "problem": "P", "who_has_it": "W", "persona": "investor",
                    "critic": {"verdict": "drop", "competition_level": "high", "failure_reasons": ["Crowded"],
                               "competitors": [], "notes": "Too crowded"},
                    "verdict": "drop", "scores": {}, "status": "cut",
                },
            ],
            "models": {"scout": {"provider": "ollama", "model": "qwen3:8b"}},
            "usage": {"calls": 5, "tokens": 1234, "cost_estimate": 0.0},
        }

    def test_markdown(self):
        md = render_markdown(self._ctx())
        self.assertIn("# AI Think Tank — developer tooling", md)
        self.assertIn("Top 1 ideas", md)
        self.assertIn("Problem:", md)
        self.assertIn("Critic notes", md)
        self.assertIn("Comp", md)
        self.assertIn("https://example.com/a", md)
        self.assertIn("Ideas cut by the critic", md)
        self.assertIn("Check back", md)

    def test_html_escapes_untrusted_and_safe_links(self):
        ctx = self._ctx()
        ctx["ideas"][0]["critic"]["competitors"][0]["url"] = "javascript:alert(1)"
        html = render_html(ctx)
        self.assertIn("<!DOCTYPE html>", html)
        self.assertNotIn("<script>alert(1)</script>", html)
        self.assertIn("&lt;script&gt;", html)
        self.assertNotIn('href="javascript:', html)
        self.assertIn("Top idea", html)
        self.assertIn("viewport", html)
        self.assertIn("https://comp.example", render_html(self._ctx()))

    def test_partial_report_unranked_and_pending(self):
        ctx = self._ctx()
        ctx["status"] = "partial"
        ctx["ideas"] = [
            {"id": "I1", "title": "Unranked survivor", "problem": "P", "who_has_it": "W",
             "verdict": "keep", "critic": {"verdict": "keep"}, "scores": {}, "status": "survivor"},
            {"id": "I2", "title": "Pending idea", "problem": "P", "who_has_it": "W",
             "verdict": "", "critic": {}, "scores": {}, "status": "pending"},
        ]
        md = render_markdown(ctx)
        html = render_html(ctx)
        self.assertIn("not ranked", md)
        self.assertIn("Ideas not yet reviewed", md)
        self.assertIn("Pending idea", html)
        self.assertNotIn("Ideas cut by the critic", md)


if __name__ == "__main__":
    unittest.main()
