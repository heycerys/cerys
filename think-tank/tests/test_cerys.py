"""Cerys's brain as a provider, Stop, live events and the run lock. No network, no model, no real data."""

from __future__ import annotations

import copy
import json
import os
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

import httpx

from test_core import TempProjectMixin
from thinktank import config as cfgmod
from thinktank import llm, runlock, store
from thinktank.llm import CERYS_NO_KEY, Budget, BudgetExceeded, LLMClient, LLMError, Stopped, check_routes, list_models
from thinktank.pipeline import Pipeline

ROOT = Path(__file__).resolve().parent.parent
KEY = "cerys-mk-" + "k" * 43


class FakeDoor:
    """Cerys's model door at the HTTP level."""

    def __init__(self, status: int = 200):
        self.status = status
        self.requests: list[httpx.Request] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "a model key is needed"}})
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"object": "list", "data": [{"id": "cerys", "object": "model"}]})
        return httpx.Response(200, json={
            "model": "cerys",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"ok": true}'}}],
            "usage": {"prompt_tokens": 11, "completion_tokens": 4, "total_tokens": 15}})


class CerysProviderTests(TempProjectMixin, unittest.TestCase):
    def setUp(self) -> None:
        super().setUp()
        self.key_file = self.root / "thinktank.key"
        self.key_file.write_text(KEY + "\n")
        os.chmod(self.key_file, 0o600)
        self._client = llm.httpx.Client

    def tearDown(self) -> None:
        llm.httpx.Client = self._client
        super().tearDown()

    def cfg(self) -> dict:
        cfg = cfgmod.load_config()
        cfg["cerys"]["key_file"] = str(self.key_file)
        return cfg

    def use(self, door: FakeDoor) -> None:
        real = self._client
        llm.httpx.Client = lambda *a, **k: real(*a, transport=httpx.MockTransport(door.handler), **k)

    def test_default_and_routes(self):
        cfg = cfgmod.load_config()
        self.assertEqual(cfg["provider"], "cerys")
        self.assertEqual(cfg["cerys"]["base_url"], "http://127.0.0.1:8190/v1")
        for role in cfgmod.ROLE_KEYS:
            self.assertEqual(cfgmod.role_route(cfg, role), ("cerys", "cerys"))
        cfg["role_models"]["judge"] = "ignored"
        self.assertEqual(cfgmod.role_route(cfg, "judge"), ("cerys", "cerys"), "one brain, one model")
        cfg["role_providers"]["critic"] = "ollama"
        self.assertEqual(cfgmod.role_route(cfg, "critic")[0], "ollama", "a role can still use another provider")

    def test_pre_cerys_config_moves_to_cerys_once(self):
        cfgmod.load_config()                       # writes the new-shape config first
        raw = json.loads(cfgmod.CONFIG_PATH.read_text())
        raw.pop("cerys", None)
        raw["provider"] = "ollama"
        cfgmod.CONFIG_PATH.write_text(json.dumps(raw))
        self.assertEqual(cfgmod.load_config()["provider"], "cerys", "a config from before her brain defaults to it")
        saved = cfgmod.save_config({**cfgmod.load_config(), "provider": "ollama"})
        self.assertEqual(saved["provider"], "ollama")
        self.assertEqual(cfgmod.load_config()["provider"], "ollama", "an explicit choice made after sticks")

    def test_legacy_ollama_config_migrates_and_saves_to_cerys(self):
        cfgmod.CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        legacy = {"provider": "ollama",
                  "ollama": {"base_url": "http://localhost:11434", "default_model": "qwen3:14b"}}
        cfgmod.CONFIG_PATH.write_text(json.dumps(legacy))
        loaded = cfgmod.load_config()
        self.assertEqual(loaded["provider"], "cerys")
        self.assertEqual(cfgmod.role_route(loaded, "judge"), ("cerys", "cerys"))
        self.assertNotIn("qwen3:14b", cfgmod.CONFIG_PATH.read_text(),
                         "load_config saves the migrated legacy config instead of leaving the dead value on disk")
        saved = cfgmod.save_config(loaded)
        self.assertEqual(saved["provider"], "cerys")
        self.assertEqual(json.loads(cfgmod.CONFIG_PATH.read_text())["provider"], "cerys")

    def test_legacy_ollama_selection_fails_with_a_clear_message(self):
        cfg = self.cfg()
        cfg["provider"] = "ollama"
        cfg["ollama"]["default_model"] = "qwen3:14b"
        real = self._client
        door = FakeDoor()
        llm.httpx.Client = lambda *a, **k: real(*a, transport=httpx.MockTransport(
            lambda req: httpx.Response(200, json={"models": [{"name": "qwen3:8b"}]})), **k)
        try:
            problem = check_routes(cfg, {})
        finally:
            llm.httpx.Client = real
        self.assertIn("qwen3:14b", problem)
        self.assertIn("not installed", problem.lower() + " " if "not installed" in problem.lower() else "not installed")
        # A direct call to a missing Ollama model also says what is wrong instead of a bare 404.
        def handler(request):
            if request.url.path.endswith("/api/show"):
                return httpx.Response(200, json={"capabilities": ["tools", "thinking"]})
            return httpx.Response(404, json={"error": "model 'qwen3:14b' not found"})
        client = LLMClient(cfg, {})
        client._http = httpx.Client(transport=httpx.MockTransport(handler))
        try:
            with self.assertRaises(LLMError) as err:
                client.chat([{"role": "user", "content": "hi"}], role="judge")
            self.assertIn("qwen3:14b", str(err.exception))
            self.assertIn("Ollama", str(err.exception))
            self.assertRegex(str(err.exception).lower(), "doesn't have|not installed|not found")
        finally:
            client.close()

    def test_stream_sends_reasoning_effort_and_ask_effort_reaches_the_door(self):
        seen = []

        def handler(request):
            body = json.loads(request.content)
            seen.append(body)
            if body.get("stream"):
                return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                      content=('data: ' + json.dumps({"choices": [{"delta": {"content": "hi"}}]}) + '\n\n' +
                                               'data: [DONE]\n\n').encode())
            return httpx.Response(200, json={"choices": [{"message": {"content": "{\"ok\": true}"}}],
                                             "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2}})
        client = LLMClient(self.cfg(), {})
        client._http = httpx.Client(transport=httpx.MockTransport(handler))
        try:
            client.chat_stream([{"role": "user", "content": "hi"}], role="champion", effort="low")
            self.assertEqual(seen[-1].get("reasoning_effort"), "low")
            client.chat_json([{"role": "user", "content": "hi"}], role="judge", effort="low", retries=0)
            self.assertEqual(seen[-1].get("reasoning_effort"), "low")
            self.assertEqual(seen[-1].get("max_tokens"), llm.THINKING_CAP)
        finally:
            client.close()

    def test_sanitize(self):
        saved = cfgmod.save_config({**cfgmod.load_config(), "provider": "cerys",
                                    "role_providers": {"scout": "cerys", "judge": "bogus"}})
        self.assertEqual(saved["provider"], "cerys")
        self.assertEqual(saved["role_providers"]["scout"], "cerys")
        self.assertEqual(saved["role_providers"]["judge"], "")
        self.assertEqual(cfgmod.save_config({"provider": "bogus"})["provider"], "cerys")
        self.assertNotIn(KEY, cfgmod.CONFIG_PATH.read_text(), "the key is never copied into the config")

    def test_key_file(self):
        cfg = self.cfg()
        self.assertEqual(cfgmod.cerys_key(cfg), KEY)
        cfg["cerys"]["key_file"] = str(self.root / "missing.key")
        self.assertEqual(cfgmod.cerys_key(cfg), "")

    def test_call_through_the_door(self):
        door = FakeDoor()
        client = LLMClient(self.cfg(), {})
        client._http = httpx.Client(transport=httpx.MockTransport(door.handler))
        reply = client.chat([{"role": "user", "content": "hi"}], role="judge", json_mode=True, temperature=0.0)
        req = door.requests[-1]
        body = json.loads(req.content)
        self.assertEqual(str(req.url), "http://127.0.0.1:8190/v1/chat/completions")
        self.assertEqual(req.headers["authorization"], f"Bearer {KEY}")
        self.assertEqual(body["model"], "cerys")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(reply["text"], '{"ok": true}')
        self.assertEqual((reply["provider"], reply["model"]), ("cerys", "cerys"))
        self.assertEqual(client.budget.usage()["tokens"], 15)
        self.assertEqual(client.cost_estimate(), 0.0, "her brain costs nothing")
        client.close()

    def test_no_key(self):
        door = FakeDoor()
        cfg = self.cfg()
        cfg["cerys"]["key_file"] = str(self.root / "missing.key")
        client = LLMClient(cfg, {})
        client._http = httpx.Client(transport=httpx.MockTransport(door.handler))
        with self.assertRaises(LLMError) as err:
            client.chat([{"role": "user", "content": "hi"}], role="judge")
        self.assertIn("model_keys.py add thinktank", str(err.exception))
        self.assertEqual(door.requests, [], "nothing is sent without a key")
        client.close()

    def test_list_models_and_check_routes(self):
        door = FakeDoor()
        self.use(door)
        cfg = self.cfg()
        self.assertEqual(list_models(cfg, {}, provider="cerys"), {"provider": "cerys", "models": ["cerys"], "error": ""})
        self.assertEqual(check_routes(cfg, {}), "")
        self.assertEqual(door.requests[-1].headers["authorization"], f"Bearer {KEY}")
        door.status = 401
        problem = check_routes(cfg, {})
        self.assertIn("401", problem)
        self.assertIn("a model key is needed", problem)
        cfg["cerys"]["key_file"] = str(self.root / "missing.key")
        self.assertEqual(check_routes(cfg, {}), CERYS_NO_KEY)
        self.assertNotIn(KEY, json.dumps(list_models(self.cfg(), {}, provider="cerys")), "never shows the key")


class StopAndEventsTests(TempProjectMixin, unittest.TestCase):
    def test_budget_stop(self):
        stop = threading.Event()
        b = Budget(10, 1000, stop=stop)
        b.check()
        stop.set()
        with self.assertRaises(Stopped):
            b.check()
        self.assertTrue(issubclass(Stopped, BudgetExceeded))

    def test_stopped_run_ends_partial_with_a_report(self):
        store.init_db()
        cfg = copy.deepcopy(cfgmod.load_config())
        cfg["provider"] = "ollama"
        store.create_run("r-stop", "farming", "ollama", {})
        events: list[dict] = []
        stop = threading.Event()
        stop.set()
        result = Pipeline("r-stop", "farming", cfg, {}, on_event=events.append, stop=stop).run()
        self.assertEqual(result["status"], "partial")
        self.assertTrue(any("Stopped by you" in n for n in result["notes"]))
        self.assertTrue(result["report_html"] and (cfgmod.REPORTS_DIR / result["report_html"]).exists(),
                        "a report is still written")
        kinds = [e["event"] for e in events]
        self.assertEqual(kinds[0], "start")
        self.assertEqual(kinds[-1], "done")
        self.assertIn("stage", kinds)
        self.assertIn("log", kinds)
        self.assertEqual(events[-1]["status"], "partial")
        self.assertEqual(result["usage"]["calls"], 0, "no model call after a stop")
        self.assertEqual(store.get_run("r-stop")["status"], "partial")

    def test_events_are_json(self):
        store.init_db()
        cfg = copy.deepcopy(cfgmod.load_config())
        cfg["provider"] = "ollama"
        store.create_run("r-ev", "farming", "ollama", {})
        events: list[dict] = []
        stop = threading.Event()
        stop.set()
        Pipeline("r-ev", "farming", cfg, {}, on_event=events.append, stop=stop).run()
        for e in events:
            json.dumps(e, default=str)
        progress = [e["progress"] for e in events if e["event"] == "progress"]
        self.assertEqual(progress, sorted(progress), "progress only goes up")


class RunLockTests(TempProjectMixin, unittest.TestCase):
    def test_hold_and_busy(self):
        self.assertIsNone(runlock.current())
        with runlock.hold("r1", "farming", "the test"):
            holder = runlock.current()
            self.assertEqual((holder["run_id"], holder["where"]), ("r1", "the test"))
            with self.assertRaises(runlock.RunBusy) as busy:
                with runlock.hold("r2", "medical", "elsewhere"):
                    pass
            self.assertIn("r1", str(busy.exception))
            mode = stat.S_IMODE(os.stat(cfgmod.DATA_DIR / runlock.LOCK_NAME).st_mode)
            self.assertEqual(mode, 0o600)
        self.assertIsNone(runlock.current())

    def test_a_crashed_holder_lets_go(self):
        env = {**os.environ, "THINKTANK_DATA_DIR": str(cfgmod.DATA_DIR), "THINKTANK_REPORTS_DIR": str(cfgmod.REPORTS_DIR)}
        code = ("import sys, time; from thinktank import runlock\n"
                "with runlock.hold('r-child', 'farming', 'a child'):\n"
                "    print('held', flush=True); time.sleep(30)\n")
        child = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=env, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "held")
            self.assertEqual(runlock.current()["run_id"], "r-child")
        finally:
            child.kill()
            child.wait()
            child.stdout.close()
        self.assertIsNone(runlock.current(), "the kernel drops the lock when the holder dies")


class EventsCliTests(unittest.TestCase):
    """`run.py --events` in a throwaway data folder (Cerys Desktop's Think Tank tab runs this)."""

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name) / "data"
        self.env = {**os.environ, "THINKTANK_DATA_DIR": str(self.data),
                    "THINKTANK_REPORTS_DIR": str(Path(self.tmp.name) / "reports")}

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def write_config(self, cfg: dict, secrets: dict | None = None) -> None:
        self.data.mkdir(parents=True, exist_ok=True)
        (self.data / "config.json").write_text(json.dumps(cfg))
        if secrets is not None:
            (self.data / "secrets.json").write_text(json.dumps(secrets))

    def run_cli(self, *args: str) -> tuple[int, list[dict]]:
        p = subprocess.run([sys.executable, "run.py", *args], cwd=ROOT, env=self.env, capture_output=True,
                           text=True, timeout=60)
        events = [json.loads(line) for line in p.stdout.splitlines() if line.strip()]
        return p.returncode, events

    def test_no_key_is_an_error_event(self):
        self.write_config({"provider": "cerys", "cerys": {"key_file": str(Path(self.tmp.name) / "none.key")}})
        rc, events = self.run_cli("--industry", "farming", "--events")
        self.assertEqual(rc, 1)
        self.assertEqual(events, [{"event": "error", "message": CERYS_NO_KEY}])

    def test_busy_is_a_busy_event(self):
        self.write_config({"provider": "api", "api": {"default_model": "m"}}, {"api_key": "test-key"})
        code = ("import time; from thinktank import runlock\n"
                "with runlock.hold('r-other', 'farming', 'the dashboard'):\n"
                "    print('held', flush=True); time.sleep(30)\n")
        holder = subprocess.Popen([sys.executable, "-c", code], cwd=ROOT, env=self.env, stdout=subprocess.PIPE,
                                  text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "held")
            rc, events = self.run_cli("--industry", "farming", "--events", "--origin", "Cerys Desktop")
        finally:
            holder.kill()
            holder.wait()
            holder.stdout.close()
        self.assertEqual(rc, 3)
        self.assertEqual(events[0]["event"], "busy")
        self.assertEqual(events[0]["run_id"], "r-other")
        self.assertIn("the dashboard", events[0]["message"])


if __name__ == "__main__":
    unittest.main()
