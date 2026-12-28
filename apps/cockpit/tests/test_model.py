"""Hermetic tests for the read-only Model dashboard gateway side (model_control.py).

Uses a fake loopback Strata server and temporary XDG state directories. No real
Strata files, processes, or credentials are touched.
"""

from __future__ import annotations

import json
import os
import stat
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit
from unittest import mock

from apps.cockpit import model_control as mc
from apps.cockpit.gateway import (
    ALLOWED_COMMANDS,
    EventHub,
    FakeSession,
    SessionHost,
    UnknownCommand,
    build_host,
    dispatch_command,
)

GIB = 2 ** 30
SECRET = "telemetry-secret-test-value-9f3a"      # check_private: ok


class FakeStrataServer:
    """A tiny loopback HTTP server whose routes can be changed between snapshots."""

    def __init__(self):
        self.routes: dict[str, dict] = {}
        self.requests: list[tuple[str, dict]] = []
        self._server = None
        self._thread = None

    @property
    def url(self) -> str:
        host, port = self._server.server_address[:2]
        return f"http://{host}:{port}"

    def start(self):
        owner = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format, *args):  # noqa: A002
                pass

            def do_GET(self):
                path = urlsplit(self.path).path
                owner.requests.append((path, dict(self.headers)))
                route = owner.routes.get(path)
                if route is None:
                    body = json.dumps({"error": "not found"}).encode("utf-8")
                    self.send_response(404)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                delay = float(route.get("delay", 0) or 0)
                if delay:
                    time.sleep(delay)
                if "raw" in route:
                    body = route["raw"]
                elif "json" in route:
                    body = json.dumps(route["json"]).encode("utf-8")
                else:
                    body = b""
                status = int(route.get("status", 200))
                ctype = route.get("content_type", "application/json; charset=utf-8")
                try:
                    self.send_response(status)
                    if ctype is not None:
                        self.send_header("Content-Type", ctype)
                    for key, value in (route.get("headers") or {}).items():
                        self.send_header(key, value)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    if body:
                        self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

        class Server(ThreadingHTTPServer):
            daemon_threads = True
            allow_reuse_address = True

        self._server = Server(("127.0.0.1", 0), Handler)
        self._thread = threading.Thread(target=self._server.serve_forever,
                                        kwargs={"poll_interval": 0.05}, daemon=True)
        self._thread.start()
        return self

    def stop(self):
        if self._server is not None:
            self._server.shutdown()
            self._server.server_close()
            self._server = None
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def set(self, path: str, *, json_body=None, raw: bytes | None = None,
            status: int = 200, content_type: str | None = "application/json; charset=utf-8",
            headers: dict | None = None, delay: float = 0):
        route: dict = {"status": status, "content_type": content_type,
                       "headers": headers or {}, "delay": delay}
        if raw is not None:
            route["raw"] = raw
        elif json_body is not None:
            route["json"] = json_body
        self.routes[path] = route

    def last_auth(self, path: str) -> str:
        for request_path, headers in reversed(self.requests):
            if request_path == path:
                return headers.get("Authorization", "")
        return ""


def device(index=0, *, name="NVIDIA GeForce RTX 5070", util=80, mem_used=4 * GIB,
           mem_total=16 * GIB, temp=70, power=100, power_limit=200,
           pcie_gen=4, pcie_gen_max=5, pcie_width=8, pcie_width_max=16):
    return {"index": index, "name": name, "util": util, "mem_used": mem_used,
            "mem_total": mem_total, "temp": temp, "power": power,
            "power_limit": power_limit, "pcie_gen": pcie_gen,
            "pcie_gen_max": pcie_gen_max, "pcie_width": pcie_width,
            "pcie_width_max": pcie_width_max}


def telemetry_payload(**overrides):
    now = time.time()
    payload = {
        "schema_version": 1,
        "source": "server-v1",
        "sampled_at": now,
        "instance": {"id": "inst-1", "boot_time": 1700000000, "server": "strata", "state": "ready"},
        "model": {"id": "test-model", "loaded": True, "context": 32768, "vision": False},
        "work": {
            "slots_requested": 4, "slots_effective": 2, "active": 1, "queued": 0,
            "waiting": 0, "outside_slots": 0, "groups": 1, "requests_omitted": 0,
            "max_queue": 16, "admission_limit": 8, "admission_reserved": 0,
            "admission_rejected": 0, "oldest_queue_s": 0.0, "queue_timeout_s": 30.0,
            "queue_timeouts": 0, "client_disconnect_cancels": 1,
            "effective_rows_window": 1.5, "batch_active_rows_window": 1.0,
            "batch_sample_windows": 2, "batch_sample_rows": 3,
            "batch_sample_active_rows": 2, "batch_sample_span_s": 2.0,
            "batch_sample_age_s": 0.5, "stage_in_flight": [],
            "stage_sample_span_s": None, "stage_sample_age_s": None,
            "slots": [
                {"slot": 0, "group": 0, "replica": None, "request_id": "abcdef123456",
                 "state": "decoding", "held_tokens": 128, "prompt_tokens": 64,
                 "prompt_read": 64, "generated": 32, "elapsed_s": 1.2, "tok_s": 25.0},
                {"slot": 1, "group": 0, "replica": None, "request_id": None,
                 "state": "idle", "held_tokens": 0, "prompt_tokens": None,
                 "prompt_read": None, "generated": None, "elapsed_s": None, "tok_s": None},
            ],
            "requests": [
                {"id": "abcdef123456", "state": "decoding", "queued_at": now - 1.0,
                 "admitted_at": now - 0.5, "slot": 0, "group": 0, "replica": None,
                 "prompt_tokens": 64, "prompt_read": 64, "generated": 32,
                 "first_engine_token_s": 0.25},
            ],
            "replica_batches": [], "replica_stage_samples": [],
        },
        "rates": {"answer_tok_s": 25.0, "answer_window_s": 2.0, "prefill_tok_s": 100.0,
                  "aggregate_output_tok_s": 25.0, "aggregate_window_s": 2.0,
                  "output_tokens_server_counter": 132},
        "topology": {"mode": "single", "configured_split": "none", "selected_devices": [0],
                     "replica_devices": [], "replica_stages": [], "resolved": False,
                     "stages": [], "source": "engine"},
        "devices": [device()],
        "ram": {"used": 16 * GIB, "total": 64 * GIB},
        "recent": [
            {"id": "abcdef123456", "time": now - 1.0, "duration_s": 2.5, "finish": "stop",
             "prompt_tokens": 64, "reused": 16, "output_tokens": 32,
             "prompt_ms": 100.0, "decode_ms": 1280.0, "first_engine_token_s": 0.25},
        ],
        "totals": {"since": now - 3600, "requests": 1, "prompt_tokens": 64, "output_tokens": 32},
        "activity": {"last_seq": 3, "events": [
            {"seq": 1, "at": now - 1.0, "request_id": "abcdef123456",
             "event": "queued", "outcome": None},
            {"seq": 2, "at": now - 0.5, "request_id": "abcdef123456",
             "event": "admitted", "outcome": None},
            {"seq": 3, "at": now - 0.1, "request_id": "abcdef123456",
             "event": "finished", "outcome": "stop"},
        ]},
        "quality": {"request_correlation": "reported", "per_device": "measured",
                    "batch_window_rows": "measured", "batch_window_source": "engine_bstat",
                    "stage_in_flight": "unavailable", "placement": "unavailable"},
    }
    payload.update(overrides)
    return payload


def metrics_payload(**overrides):
    now = time.time()
    payload = {
        "time": now,
        "engine": {
            "model": "test-model", "max_context": 32768, "version": "0.1.8", "gen": 2,
            "expert_slots": 42, "experts": 64, "expert_cache_mib": 2048,
            "expert_cache_full_mib": 4096, "kv": "int8", "kv_resident": 32768,
            "vram_free_mib": 1024, "vram_elastic": True,
            "vram": {"expert_cache_mib": 2048, "vram_free_mib": 1024, "elastic": True},
            "ling32": {
                "tier": "B",
                "experts": {"vram_ranks": 12, "ram_ranks": 20, "ssd_ranks": 4, "dyn_slots": 2},
                "lookahead_k": 4, "prefetch": True, "turbo_ssd": False, "spec": "mtp",
                "h2d_gbps": 32.5,
                "mtp": {"on": True, "acceptance": 0.8, "tokens_per_verify": 3,
                        "k": 2, "drafts_accepted_total": 4, "drafts_offered_total": 5,
                        "acceptance_total": 0.8, "mode": "auto", "line": "MTP line"},
                "last_request": {
                    "lookahead_hit_rate": 0.42, "expert_hits": 30, "expert_lookups": 40,
                    "expert_hit_rate": 0.75, "h2d_mb_per_tok": 10.5, "ssd_mb_per_tok": 1.5,
                    "decode_tok_s": 22.1, "prefill_tok_s": 101.0, "spec_accept": 0.8,
                    "tokens_per_verify": 3,
                },
            },
        },
        "live": {"state": "generating", "queued": 0, "prompt_tokens": 64, "prompt_read": 64,
                 "prompt_total": 64, "generated": 32, "max_tokens": 512, "elapsed_s": 1.2,
                 "tok_s": 25.0, "tok_s_mean": 24.0, "prefill_tok_s_mean": 100.0,
                 "reused": 16, "tok_s_window_s": 2.0},
        "hardware": {
            "gpu_name": "NVIDIA GeForce RTX 5070", "gpu_util": 80,
            "gpu_mem_used": 4 * GIB, "gpu_mem_total": 16 * GIB, "gpu_temp": 70,
            "gpu_power": 100, "gpu_power_limit": 200, "gpu_pcie_gen": 4,
            "gpu_pcie_gen_max": 5, "gpu_pcie_width": 8, "gpu_pcie_width_max": 16,
            "gpu_pcie_rx_mb": 12.5, "cpu_pct": 22.0, "ram_used": 16 * GIB,
            "ram_total": 64 * GIB, "disk_read_mb": 5.5, "disk_write_mb": 2.0,
            "gpus": [device()],
        },
        "hardware_static": {
            "gpu_name": "NVIDIA GeForce RTX 5070", "gpu_count": 1,
            "gpu_vram_total_mib": 16384, "cpu_name": "Test CPU", "cores": 8,
            "threads": 16, "sockets": 1, "numa_nodes": 1, "psutil": True,
        },
        "history": {
            "tok_s": [20, 21, None, 25], "prefill_tok_s_mean": [90, 100],
            "gpu_util": [50, 60, 80], "gpu_mem_used": [2 * GIB, 3 * GIB, 4 * GIB],
            "gpu_temp": [55, 70], "gpu_power": [80, 100], "gpu_pcie_rx_mb": [1, 2, 3],
            "cpu": [10, 22], "disk_read_mb": [1, 5.5],
        },
        "requests": [
            {"id": "abcdef123456", "time": now - 1.0, "duration_s": 2.5, "finish": "stop",
             "prompt_tokens": 64, "reused": 16, "output_tokens": 32, "prompt_ms": 100.0,
             "decode_ms": 1280.0, "first_engine_token_s": 0.25, "decode_tok_s": 25.0,
             "hit_rate": 0.75, "pcie_share": 0.1},
        ],
        "totals": {"since": now - 3600, "requests": 1, "prompt_tokens": 64, "reused": 16,
                   "output_tokens": 32, "prompt_ms": 100.0, "decode_ms": 1280.0,
                   "drafts_offered": 4, "drafts_accepted": 3},
    }
    payload.update(overrides)
    return payload


def status_payload(**overrides):
    payload = {
        "service": "strata", "model": "test-model", "loaded": True,
        "started": int(time.time()) - 100, "cache_max_tokens": 32768,
        "concurrency": {"serving": 2, "requested": 4},
        "vision": {"enabled": False},
    }
    payload.update(overrides)
    return payload


class ModelControlBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.state = self.root / "state"
        self._saved_env = {}
        for name in ("XDG_STATE_HOME", "STRATA_TELEMETRY_KEY", "STRATA_API_KEY",
                     "CERYS_APP_MODEL_DISCOVERY"):
            self._saved_env[name] = os.environ.pop(name, None)
        os.environ["XDG_STATE_HOME"] = str(self.state)
        os.environ["CERYS_APP_MODEL_DISCOVERY"] = "0"
        self.server = FakeStrataServer().start()
        self.ctrl = mc.ModelController(timeout=1.0)
        self.ctrl.connection_set(url=self.server.url)

    def tearDown(self):
        self.server.stop()
        for name, value in self._saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self.tmp.cleanup()

    def set_basic_routes(self, telemetry=None, metrics=None, status=None):
        self.server.set("/v1/telemetry", json_body=telemetry if telemetry is not None else telemetry_payload())
        self.server.set("/metrics", json_body=metrics if metrics is not None else metrics_payload())
        self.server.set("/v1/status", json_body=status if status is not None else status_payload())


class ConfigAndKeysTest(ModelControlBase):
    def test_defaults_validation_and_file_modes(self):
        default = mc.ModelController(
            config_path=self.root / "fresh" / "model-connection.json",
            keys_path=self.root / "fresh" / "model-keys.json")
        info = default.connection()
        self.assertEqual(info["url"], "http://127.0.0.1:8080")
        self.assertEqual(info["prefix"], "")
        self.assertEqual(info["telemetry_credential_env"], "STRATA_TELEMETRY_KEY")
        self.assertEqual(info["metrics_credential_env"], "STRATA_API_KEY")
        self.assertTrue(info["telemetry_key_set"] is False and info["metrics_key_set"] is False)
        self.assertFalse(info["discovered"])
        self.assertIsNone(info["discovery_source"])

        for good, expected in (
            ("http://127.0.0.1:8080/", "http://127.0.0.1:8080"),
            ("http://localhost:9000", "http://localhost:9000"),
            ("https://[::1]:8443", "https://[::1]:8443"),
        ):
            self.assertEqual(mc.validate_url(good), expected)
        for bad in (
            "https://example.com:8080", "http://192.168.1.10:8080",
            "http://user:pass@127.0.0.1:8080", "http://127.0.0.1:8080/v1",      # check_private: ok
            "http://127.0.0.1:8080?x=1", "http://127.0.0.1:8080#frag",
            "ftp://127.0.0.1:8080", "http://0.0.0.0:8080",
            "http://127.0.0.1:99999", "http://127.0.0.1:notaport",
        ):
            with self.assertRaises(ValueError):
                mc.validate_url(bad)
        self.assertEqual(mc.validate_prefix("/strata/proxy"), "/strata/proxy")
        self.assertEqual(mc.validate_prefix("/"), "")
        for bad in ("relative", "/../x", "/a/../b", "/a?b", "/a#b", "//a", "/a/", "/a%2f"):
            with self.assertRaises(ValueError):
                mc.validate_prefix(bad)
        self.assertEqual(mc.validate_env_name("STRATA_KEY_2"), "STRATA_KEY_2")
        for bad in ("", "STRATA-KEY", "1KEY", "KEY WITH SPACE", "x" * 129):
            with self.assertRaises(ValueError):
                mc.validate_env_name(bad)

        updated = self.ctrl.connection_set(prefix="/proxy", telemetry_credential_env="MY_TELEMETRY_KEY")
        self.assertEqual(updated["prefix"], "/proxy")
        self.assertEqual(updated["telemetry_credential_env"], "MY_TELEMETRY_KEY")
        self.assertEqual(updated["metrics_credential_env"], "STRATA_API_KEY")
        self.assertEqual(updated["url"], self.server.url)

        config_path = self.state / "cerys-desktop" / "model-connection.json"
        self.assertEqual(stat.S_IMODE(config_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(config_path.parent.stat().st_mode), 0o700)
        saved = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertEqual(saved["schema"], 1)
        self.assertEqual(saved["prefix"], "/proxy")
        self.assertNotIn("key", " ".join(saved.keys()).lower())
        self.assertNotIn(SECRET, config_path.read_text(encoding="utf-8"))

    def test_keys_are_write_only_owner_only_and_never_returned(self):
        result = self.ctrl.key_set("telemetry", SECRET)
        self.assertTrue(result["telemetry_key_set"])
        self.assertEqual(result["telemetry_key_source"], "file")
        self.assertNotIn(SECRET, json.dumps(result))

        config_path = self.state / "cerys-desktop" / "model-connection.json"
        keys_path = self.state / "cerys-desktop" / "model-keys.json"
        self.assertEqual(stat.S_IMODE(keys_path.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(keys_path.parent.stat().st_mode), 0o700)
        self.assertNotIn(SECRET, config_path.read_text(encoding="utf-8"))

        self.server.set("/v1/telemetry", json_body=telemetry_payload())
        self.server.set("/metrics", json_body=metrics_payload())
        snap = self.ctrl.snapshot()
        self.assertEqual(self.server.last_auth("/v1/telemetry"), f"Bearer {SECRET}")
        self.assertNotIn(SECRET, json.dumps(snap))
        self.assertNotIn(SECRET, json.dumps(self.ctrl.connection()))

        cleared = self.ctrl.key_clear("telemetry")
        self.assertFalse(cleared["telemetry_key_set"])
        self.assertEqual(cleared["telemetry_key_source"], "none")
        self.assertFalse(keys_path.exists())

        with self.assertRaises(ValueError):
            self.ctrl.key_set("telemetry", "")
        with self.assertRaises(ValueError):
            self.ctrl.key_set("telemetry", "has space")
        with self.assertRaises(ValueError):
            self.ctrl.key_set("telemetry", "line\nbreak")
        with self.assertRaises(ValueError):
            self.ctrl.key_set("bogus", SECRET)
        with self.assertRaises(ValueError) as ctx:
            self.ctrl.key_set("telemetry", "bad\nsecret")
        self.assertNotIn("bad", str(ctx.exception))
        self.assertNotIn("secret", str(ctx.exception))

    def test_environment_credential_and_metrics_slot(self):
        os.environ["STRATA_TELEMETRY_KEY"] = "env-telemetry-value"
        os.environ["STRATA_API_KEY"] = "env-metrics-value"
        info = self.ctrl.connection()
        self.assertTrue(info["telemetry_key_set"])
        self.assertEqual(info["telemetry_key_source"], "env")
        self.assertTrue(info["metrics_key_set"])
        self.assertEqual(info["metrics_key_source"], "env")
        self.server.set("/v1/telemetry", json_body=telemetry_payload())
        self.server.set("/metrics", json_body=metrics_payload())
        snap = self.ctrl.snapshot()
        self.assertNotIn("env-telemetry-value", json.dumps(snap))
        self.assertNotIn("env-metrics-value", json.dumps(snap))
        self.assertEqual(self.server.last_auth("/v1/telemetry"), "Bearer env-telemetry-value")
        self.assertEqual(self.server.last_auth("/metrics"), "Bearer env-metrics-value")
        res = self.ctrl.key_set("metrics", "file-metrics-value")
        self.assertTrue(res["metrics_key_set"])
        self.assertEqual(res["metrics_key_source"], "file")
        self.assertNotIn("file-metrics-value", json.dumps(res))

    def test_symlink_refusal_and_unsupported_schema(self):
        state_dir = self.state / "cerys-desktop"
        state_dir.mkdir(parents=True, mode=0o700, exist_ok=True)
        os.chmod(state_dir, 0o700)
        target = self.root / "elsewhere.json"
        target.write_text('{"schema":1,"url":"http://127.0.0.1:8080"}', encoding="utf-8")
        config_link = state_dir / "model-connection.json"
        config_link.unlink(missing_ok=True)
        config_link.symlink_to(target)
        with self.assertRaises(ValueError):
            self.ctrl.connection()
        with self.assertRaises(ValueError):
            self.ctrl.connection_set(url="http://localhost:8080")
        config_link.unlink()

        keys_link = state_dir / "model-keys.json"
        keys_link.unlink(missing_ok=True)
        keys_link.symlink_to(target)
        with self.assertRaises(ValueError):
            self.ctrl.key_set("telemetry", SECRET)
        with self.assertRaises(ValueError):
            self.ctrl.key_clear("telemetry")
        self.assertNotIn(SECRET, target.read_text(encoding="utf-8"))
        keys_link.unlink()

        bad_schema = state_dir / "model-connection.json"
        bad_schema.unlink(missing_ok=True)
        bad_schema.write_text('{"schema":2,"url":"http://127.0.0.1:8080"}', encoding="utf-8")
        os.chmod(bad_schema, 0o600)
        with self.assertRaises(ValueError):
            self.ctrl.connection()

        # Symlinked state directory is refused as well.
        other = self.root / "linked-state"
        (other / "cerys-desktop").mkdir(parents=True)
        real_app = other / "cerys-desktop"
        real_app.rmdir()
        real_app.symlink_to(state_dir)
        os.environ["XDG_STATE_HOME"] = str(other)
        fresh = mc.ModelController()
        with self.assertRaises(ValueError):
            fresh.connection()


class FetchAndNormalizeTest(ModelControlBase):
    def test_telemetry_success_and_metrics_merge(self):
        self.set_basic_routes()
        snap = self.ctrl.snapshot()
        conn = snap["connection"]
        self.assertEqual(conn["state"], "connected")
        self.assertEqual(conn["metrics_status"], "available")
        self.assertTrue(conn["metrics_available"])
        self.assertEqual(snap["schema_version"], 1)
        self.assertEqual(snap["model"]["id"], "test-model")
        self.assertEqual(snap["model"]["context"], 32768)
        self.assertEqual(snap["work"]["occupied_slots"], 1)
        self.assertEqual(snap["rates"]["answer_tok_s"], 25.0)
        self.assertEqual(snap["totals"]["decode_ms"], 1280.0)
        self.assertEqual(len(snap["devices"]), 1)
        self.assertEqual(len(snap["recent"]), 1)
        forbidden = {"prompt", "messages", "output_text", "input", "content", "text", "reasoning"}
        self.assertFalse(forbidden & set(snap["recent"][0].keys()))

        # Extended /metrics facts land in the merged snapshot and overview.
        self.assertEqual(snap["engine"]["expert_slots"], 42)
        self.assertEqual(snap["engine"]["experts"], 64)
        self.assertEqual(snap["engine"]["expert_cache_mib"], 2048)
        self.assertEqual(snap["engine"]["expert_cache_full_mib"], 4096)
        self.assertEqual(snap["engine"]["ling32"]["tier"], "B")
        self.assertEqual(snap["engine"]["ling32"]["experts"]["vram_ranks"], 12)
        self.assertEqual(snap["engine"]["ling32"]["last_request"]["expert_hit_rate"], 0.75)
        self.assertEqual(snap["experts"]["slots"], 42)
        self.assertEqual(snap["experts"]["total"], 64)
        self.assertEqual(snap["experts"]["tiers"]["ssd_ranks"], 4)
        self.assertEqual(snap["experts"]["kv"]["format"], "int8")
        self.assertEqual(snap["memory"]["vram_free_mib"], 1024)
        self.assertEqual(snap["quality"]["metrics"], "available")
        self.assertEqual(snap["quality"]["details"], "available")

        overview = snap["overview"]
        self.assertEqual(overview["state"], "Generating")
        self.assertEqual(overview["speed"]["value"], 25.0)
        self.assertEqual(overview["speed"]["note"], "now")
        self.assertEqual(overview["context"]["used"], 64 + 32)
        self.assertEqual(overview["tiles"][0]["value"], 25.0)
        self.assertEqual(len(overview["tiles"]), 8)
        self.assertEqual([t["key"] for t in overview["tiles"]],
                         ["speed", "gpu_load", "vram", "gpu_temp", "power", "pcie", "cpu", "disk"])
        self.assertEqual(snap["live"]["prompt_read"], 64)
        # The key never enters returned JSON.
        self.assertNotIn(SECRET, json.dumps(snap, allow_nan=False))

    def test_metrics_401_keeps_telemetry_only(self):
        self.server.set("/v1/telemetry", json_body=telemetry_payload(
            devices=[device()], rates={"answer_tok_s": 25.0, "answer_window_s": 2.0,
                                       "prefill_tok_s": 100.0}))
        self.server.set("/metrics", status=401, json_body={"error": "no"})
        snap = self.ctrl.snapshot()
        self.assertEqual(snap["connection"]["state"], "connected")
        self.assertFalse(snap["connection"]["metrics_available"])
        self.assertEqual(snap["connection"]["metrics_status"], "auth_required")
        self.assertEqual(snap["quality"]["metrics"], "auth_required")
        self.assertEqual(snap["quality"]["details"], "unavailable")
        self.assertIn("authorization", snap["connection"]["metrics_error"].lower())
        self.assertEqual(snap["model"]["id"], "test-model")
        self.assertEqual(len(snap["devices"]), 1)
        self.assertEqual(snap["overview"]["tiles"][1]["value"], 80)
        self.assertEqual(snap["schema_version"], 1)

    def test_legacy_fallback_and_status_only(self):
        self.server.set("/v1/telemetry", status=404, json_body={"error": "not found"})
        self.server.set("/metrics", json_body=metrics_payload())
        self.server.set("/v1/status", json_body=status_payload())
        snap = self.ctrl.snapshot()
        self.assertEqual(snap["connection"]["state"], "connected")
        self.assertEqual(snap["source"], "legacy-adapter")
        self.assertTrue(snap["connection"]["metrics_available"])
        self.assertEqual(snap["model"]["id"], "test-model")
        self.assertEqual(snap["work"]["slots_effective"], 2)
        self.assertEqual(snap["rates"]["answer_tok_s"], 25.0)
        self.assertEqual(len(snap["devices"]), 1)
        self.assertEqual(snap["engine"]["expert_slots"], 42)
        self.assertEqual(snap["overview"]["state"], "Generating")
        self.assertTrue(snap["activity"]["available"] is False)

        self.server.set("/metrics", status=404, json_body={"error": "not found"})
        snaps = self.ctrl.snapshot()
        self.assertEqual(snaps["connection"]["state"], "connected")
        self.assertEqual(snaps["source"], "status-only")
        self.assertEqual(snaps["model"]["id"], "test-model")
        self.assertEqual(snaps["quality"]["telemetry"], "unavailable")
        self.assertFalse(snaps["connection"]["metrics_available"])
        self.assertIsNone(snaps["overview"]["tiles"][0]["value"])

    def test_auth_required_schema_refusal_and_secret_safety(self):
        self.ctrl.key_set("telemetry", SECRET)
        self.server.set("/v1/telemetry", status=401, json_body={"error": "no"})
        snap = self.ctrl.snapshot()
        self.assertEqual(snap["connection"]["state"], "auth_required")
        self.assertIn("authentication", snap["connection"]["error"].lower())
        self.assertEqual(self.server.last_auth("/v1/telemetry"), f"Bearer {SECRET}")
        self.assertNotIn(SECRET, json.dumps(snap))
        self.assertEqual(snap["overview"]["tiles"][0]["value"], None)

        self.server.set("/v1/telemetry", json_body={"schema_version": 2})
        incompatible = self.ctrl.snapshot()
        self.assertEqual(incompatible["connection"]["state"], "incompatible")
        self.assertIn("schema", incompatible["connection"]["error"].lower())
        self.assertNotIn(SECRET, json.dumps(incompatible))
        self.assertFalse(any(path == "/metrics" for path, _ in self.server.requests[-2:]))

        self.ctrl.key_clear("telemetry")
        self.server.set("/v1/telemetry", status=403, json_body={"error": "no"})
        denied = self.ctrl.snapshot()
        self.assertEqual(denied["connection"]["state"], "auth_required")

    def test_timeout_disconnect_and_redirect_content_limits(self):
        self.server.set("/v1/telemetry", json_body=telemetry_payload(), delay=0.5)
        fast = mc.ModelController(timeout=0.12)
        fast.connection_set(url=self.server.url)
        started = time.monotonic()
        timedout = fast.snapshot()
        self.assertLess(time.monotonic() - started, 0.45)
        self.assertEqual(timedout["connection"]["state"], "disconnected")
        self.assertIn("timed out", timedout["connection"]["error"].lower())

        self.server.set("/v1/telemetry", status=302, headers={"Location": "http://127.0.0.1:9/x"},
                        json_body={})
        redirect = self.ctrl.snapshot()
        self.assertEqual(redirect["connection"]["state"], "disconnected")
        self.assertIn("redirected", redirect["connection"]["error"].lower())

        self.server.set("/v1/telemetry", json_body=telemetry_payload(), content_type="text/html")
        wrong_type = self.ctrl.snapshot()
        self.assertEqual(wrong_type["connection"]["state"], "disconnected")
        self.assertIn("json", wrong_type["connection"]["error"].lower())

        self.server.set("/v1/telemetry", raw=b'{"schema_version":1,"pad":"' + b"a" * (mc.MAX_BODY) + b'"}')
        oversized = self.ctrl.snapshot()
        self.assertEqual(oversized["connection"]["state"], "disconnected")
        self.assertIn("2 mib", oversized["connection"]["error"].lower())

        self.server.set("/v1/telemetry", raw=b"{not json")
        malformed = self.ctrl.snapshot()
        self.assertEqual(malformed["connection"]["state"], "disconnected")
        self.assertIn("malformed", malformed["connection"]["error"].lower())

        self.server.stop()
        gone = self.ctrl.snapshot()
        self.assertEqual(gone["connection"]["state"], "disconnected")
        self.assertIn("cannot reach", gone["connection"]["error"].lower())

    def test_stale_state_and_sample_age(self):
        old = telemetry_payload(sampled_at=time.time() - 30)
        self.server.set("/v1/telemetry", json_body=old)
        self.server.set("/metrics", json_body=metrics_payload())
        snap = self.ctrl.snapshot()
        self.assertEqual(snap["connection"]["state"], "stale")
        self.assertGreaterEqual(snap["connection"]["sample_age_s"], 29)
        self.assertIn("stale", snap["connection"]["error"].lower())
        self.assertEqual(snap["model"]["id"], "test-model")

    def test_prefix_is_used_for_fetches(self):
        self.ctrl.connection_set(prefix="/strata")
        self.server.set("/strata/v1/telemetry", json_body=telemetry_payload())
        self.server.set("/strata/metrics", json_body=metrics_payload())
        snap = self.ctrl.snapshot()
        self.assertEqual(snap["connection"]["state"], "connected")
        self.assertEqual(snap["connection"]["base_url"], self.server.url + "/strata")
        self.assertFalse(any(path == "/v1/telemetry" for path, _ in self.server.requests))


class LiveUsageTest(ModelControlBase):
    def test_live_usage_reads_only_telemetry_and_leaves_dashboard_state(self):
        self.set_basic_routes()
        view = self.ctrl.live_usage()
        self.assertEqual(view["requests"][0]["id"], "abcdef123456")
        self.assertEqual(view["requests"][0]["prompt_read"], 64)
        self.assertEqual(view["requests"][0]["generated"], 32)
        self.assertEqual(view["rates"]["answer_tok_s"], 25.0)
        self.assertIsInstance(view["recent"], list)
        # A request is running, so the engine's prompt progress is read too.
        self.assertEqual([path for path, _ in self.server.requests], ["/v1/telemetry", "/metrics"])
        self.assertEqual(view["live"]["state"], "generating")
        self.assertEqual(view["live"]["prompt_read"], 64)
        # Polling during a turn must not feed the Model dashboard's history
        # or its cached last sample.
        self.assertIsNone(self.ctrl._last_snapshot)
        self.assertEqual(self.ctrl._device_history, {})

    def test_live_usage_skips_metrics_when_idle(self):
        payload = telemetry_payload()
        payload["work"]["requests"] = []
        self.set_basic_routes(telemetry=payload)
        view = self.ctrl.live_usage()
        self.assertEqual(view["requests"], [])
        self.assertEqual([path for path, _ in self.server.requests], ["/v1/telemetry"])

    def test_live_usage_is_none_when_strata_is_unusable(self):
        self.server.set("/v1/telemetry", status=404, json_body={"error": "nope"})
        self.assertIsNone(self.ctrl.live_usage())
        self.server.set("/v1/telemetry", json_body={**telemetry_payload(), "schema_version": 9})
        self.assertIsNone(self.ctrl.live_usage())
        self.server.set("/v1/telemetry", json_body=telemetry_payload(), delay=0.6)
        self.assertIsNone(self.ctrl.live_usage(timeout=0.2))


class SanitizationTest(ModelControlBase):
    def test_nan_inf_control_chars_bools_long_strings_and_bounds(self):
        now = time.time()
        raw_payload = telemetry_payload(
            source="bad\x1b[31m" + "x" * 300,
            model={"id": "\x1b[31m" + "M" * 300 + "\n", "loaded": True,
                   "context": True, "vision": "yes"},
            devices=[device(i, name="\x00" + "N" * 300, util=float("nan"), temp=float("inf"),
                            power=True, mem_used=-float("inf"))
                      for i in range(20)],
            recent=[{"id": f"id-{i}", "time": now, "duration_s": float("nan"),
                     "finish": "stop", "prompt_tokens": True, "output_tokens": 2,
                     "decode_ms": 10.0} for i in range(100)],
            activity={"last_seq": 50, "events": [
                {"seq": i, "at": now, "request_id": "abcdef123456",
                 "event": "finished", "outcome": "stop"} for i in range(1, 50)
            ]},
            totals={"since": now, "requests": float("inf"), "prompt_tokens": float("nan"),
                    "output_tokens": 10},
        )
        raw_payload["work"]["slots"] = [
            {"slot": i, "group": 0, "state": "idle", "held_tokens": 1}
            for i in range(100)
        ]
        raw_payload["work"]["slots"][0]["held_tokens"] = float("inf")
        raw_payload["work"]["slots_effective"] = 2
        self.server.set("/v1/telemetry", raw=json.dumps(raw_payload).encode("utf-8"))
        self.server.set("/metrics", json_body=metrics_payload(
            hardware={}, hardware_static={}, requests=[], totals={},
            history={"gpu_util": [float("nan"), float("inf"), 50] + [50] * 55,
                     "tok_s": [True, None, 25.0]},
            engine={"expert_slots": True, "experts": float("inf"), "ling32": {
                "tier": "\x07B\n", "experts": {"vram_ranks": True, "ram_ranks": 2},
                "last_request": {"expert_hit_rate": float("nan")}}},
        ))
        snap = self.ctrl.snapshot()
        self.assertEqual(snap["connection"]["state"], "connected")
        self.assertLessEqual(len(snap["devices"]), mc.MAX_DEVICES)
        self.assertLessEqual(len(snap["recent"]), mc.MAX_REQUESTS)
        self.assertLessEqual(len(snap["activity"]["events"]), mc.MAX_ACTIVITY)
        self.assertLessEqual(len(snap["work"]["slots"]), mc.MAX_SLOTS)
        self.assertLessEqual(len(snap["model"]["id"]), mc.MAX_STRING)
        self.assertNotIn("\x1b", snap["model"]["id"])
        self.assertNotIn("\n", snap["model"]["id"])
        self.assertIsNone(snap["model"]["context"])
        self.assertIsNone(snap["model"]["vision"])
        self.assertIsNone(snap["devices"][0]["util"])
        self.assertIsNone(snap["devices"][0]["temp"])
        self.assertIsNone(snap["devices"][0]["power"])
        self.assertIsNone(snap["devices"][0]["mem_used"])
        self.assertNotIn("\x00", snap["devices"][0]["name"])
        self.assertLessEqual(len(snap["devices"][0]["name"]), mc.MAX_STRING)
        self.assertIsNone(snap["totals"]["requests"])
        self.assertIsNone(snap["totals"]["prompt_tokens"])
        self.assertIsNone(snap["recent"][0]["duration_s"])
        self.assertIsNone(snap["recent"][0]["prompt_tokens"])
        self.assertIsNone(snap["engine"]["expert_slots"])
        self.assertIsNone(snap["engine"]["experts"])
        self.assertIsNone(snap["engine"]["ling32"]["experts"]["vram_ranks"])
        self.assertEqual(snap["engine"]["ling32"]["experts"]["ram_ranks"], 2)
        self.assertIsNone(snap["engine"]["ling32"]["last_request"]["expert_hit_rate"])
        self.assertEqual(snap["engine"]["ling32"]["tier"], "B")
        self.assertIsNone(snap["work"]["occupied_slots"])
        self.assertLessEqual(len(snap["history"]["gpu_util"]), mc.HISTORY_LIMIT)
        self.assertEqual(snap["history"]["gpu_util"][0], None)
        self.assertEqual(snap["history"]["gpu_util"][1], None)
        self.assertEqual(snap["history"]["tok_s"][0], None)
        # The whole payload is strict JSON: no NaN/Infinity escaped sanitization.
        encoded = json.dumps(snap, allow_nan=False)
        self.assertNotIn("NaN", encoded)
        self.assertNotIn("Infinity", encoded)

    def test_multi_gpu_aggregation_slowest_link_and_sparkline_bounds(self):
        card0 = device(0, util=80, mem_used=4 * GIB, mem_total=16 * GIB, temp=70,
                       power=100, power_limit=200, pcie_gen=5, pcie_gen_max=5,
                       pcie_width=16, pcie_width_max=16)
        card1 = device(1, name="AMD Radeon RX 9070", util=20, mem_used=2 * GIB,
                       mem_total=8 * GIB, temp=60, power=50, power_limit=150,
                       pcie_gen=4, pcie_gen_max=4, pcie_width=4, pcie_width_max=16)
        card2 = device(2, name="Bad Link Card", util=10, mem_used=1 * GIB,
                       mem_total=8 * GIB, temp=50, power=10, power_limit=100,
                       pcie_gen=None, pcie_gen_max=None, pcie_width=None, pcie_width_max=None)
        telemetry = telemetry_payload(devices=[card0, card1, card2],
                                      topology={"mode": "split", "configured_split": "3",
                                                "selected_devices": [0, 1, 2],
                                                "replica_devices": [], "replica_stages": [],
                                                "resolved": False, "stages": [],
                                                "source": "engine"})
        history_util = [50 + (i % 20) for i in range(70)]
        metrics = metrics_payload(
            hardware={**metrics_payload()["hardware"], "gpus": [card0, card1, card2],
                      "cpu_pct": 20.0},
            history={"gpu_util": history_util,
                     "gpu_mem_used": [4 * GIB] * 70,
                     "gpu_temp": [70] * 70,
                     "gpu_power": [150] * 70,
                     "gpu_pcie_rx_mb": [12] * 70,
                     "cpu": [20] * 70,
                     "disk_read_mb": [5] * 70},
        )
        self.server.set("/v1/telemetry", json_body=telemetry)
        self.server.set("/metrics", json_body=metrics)
        snap = self.ctrl.snapshot()
        self.assertEqual(snap["connection"]["state"], "connected")
        self.assertEqual(len(snap["devices"]), 3)
        tiles = {tile["key"]: tile for tile in snap["overview"]["tiles"]}
        self.assertEqual(tiles["gpu_load"]["value"], 80)
        self.assertIn("busiest of 3 cards", tiles["gpu_load"]["note"])
        self.assertAlmostEqual(tiles["vram"]["value"], 7.0)
        self.assertAlmostEqual(tiles["vram"]["hi"], 32.0)
        self.assertEqual(tiles["gpu_temp"]["value"], 70)
        self.assertEqual(tiles["power"]["value"], 160)
        self.assertEqual(tiles["power"]["hi"], 450)
        self.assertEqual(tiles["cpu"]["value"], 20)
        self.assertEqual(snap["overview"]["pcie"]["card_index"], 1)
        self.assertEqual(snap["overview"]["pcie"]["pcie_width"], 4)
        self.assertEqual(snap["overview"]["pcie"]["pcie_width_max"], 16)
        self.assertEqual(tiles["pcie"]["pcie"]["pcie_width"], 4)
        self.assertIn("slowest of 3 cards", snap["overview"]["pcie"]["note"])
        # History series are bounded to the last 60 samples and fixed bounds are kept.
        self.assertEqual(len(tiles["gpu_load"]["series"]), mc.HISTORY_LIMIT)
        self.assertEqual(tiles["gpu_load"]["series"][0], history_util[-60])
        self.assertEqual(len(snap["history"]["gpu_util"]), mc.HISTORY_LIMIT)
        self.assertEqual((tiles["gpu_load"]["lo"], tiles["gpu_load"]["hi"]), (0, 100))
        self.assertEqual((tiles["gpu_temp"]["lo"], tiles["gpu_temp"]["hi"]), (20, 100))
        self.assertEqual((tiles["cpu"]["lo"], tiles["cpu"]["hi"]), (0, 100))
        self.assertEqual(tiles["vram"]["lo"], 0)
        self.assertEqual(tiles["power"]["lo"], 0)
        self.assertEqual(snap["overview"]["vram"]["total_gib"], 32.0)
        self.assertEqual(snap["overview"]["ram"]["total_gib"], 64.0)
        self.assertEqual(tiles["speed"]["value"], 25.0)

    def test_null_values_stay_null_not_zero(self):
        minimal = {"schema_version": 1, "sampled_at": time.time()}
        self.server.set("/v1/telemetry", json_body=minimal)
        self.server.set("/metrics", json_body={})
        snap = self.ctrl.snapshot()
        self.assertEqual(snap["connection"]["state"], "connected")
        self.assertIsNone(snap["model"]["id"])
        self.assertIsNone(snap["model"]["loaded"])
        self.assertIsNone(snap["model"]["context"])
        self.assertIsNone(snap["work"]["active"])
        self.assertIsNone(snap["work"]["occupied_slots"])
        self.assertIsNone(snap["work"]["queued"])
        self.assertIsNone(snap["rates"]["answer_tok_s"])
        self.assertIsNone(snap["totals"]["requests"])
        self.assertIsNone(snap["ram"]["used"])
        self.assertIsNone(snap["ram"]["total"])
        self.assertEqual(snap["devices"], [])
        self.assertEqual(snap["recent"], [])
        self.assertEqual(snap["history"]["gpu_util"], [])
        for tile in snap["overview"]["tiles"]:
            self.assertIsNone(tile["value"], tile["key"])
            self.assertEqual(tile["series"], [])
        self.assertIsNone(snap["overview"]["context"]["used"])
        self.assertIsNone(snap["overview"]["context"]["max"])
        self.assertIsNone(snap["overview"]["vram"]["used_gib"])
        self.assertIsNone(snap["overview"]["ram"]["used_gib"])
        self.assertIsNone(snap["overview"]["progress"]["done"])
        self.assertIsNone(snap["overview"]["speed"]["value"])
        self.assertIsNone(snap["experts"]["slots"])
        self.assertIsNone(snap["experts"]["tiers"])
        encoded = json.dumps(snap, allow_nan=False, separators=(",", ":"))
        self.assertIn('"value":null', encoded)

    def test_device_history_is_bounded_and_cleared_on_clear(self):
        self.set_basic_routes()
        for _ in range(3):
            snap = self.ctrl.snapshot()
            dev_hist = snap["history"]["devices"]
            self.assertEqual(len(dev_hist), 1)
            self.assertEqual(dev_hist[0]["index"], 0)
            self.assertEqual(dev_hist[0]["util"][-1], 80)
        self.assertEqual(len(snap["history"]["devices"][0]["util"]), 3)
        self.ctrl.clear()
        self.assertTrue(self.ctrl._last_snapshot is None)
        snap = self.ctrl.snapshot()
        self.assertEqual(len(snap["history"]["devices"][0]["util"]), 1)


class DiscoveryTest(unittest.TestCase):
    """Auto-discovery of Cerys's local Strata door, key and three /model slots (read-only)."""

    DISCOVERY_SECRET = "discovered-telemetry-key-test"

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self._saved_env = {}
        names = ("XDG_STATE_HOME", "STRATA_TELEMETRY_KEY", "STRATA_API_KEY",
                 "CERYS_APP_MODEL_DISCOVERY", "CERYS_SETTINGS", "CERYS_CONFIG_DIR",
                 "CERYS_ENGINE_CONFIG", "CERYS_APP_DESK_DIR")
        for name in names:
            self._saved_env[name] = os.environ.pop(name, None)
        os.environ["XDG_STATE_HOME"] = str(self.root / "state")
        self.server = FakeStrataServer().start()
        self.cerys = self.root / "cerys"
        self.config_dir = self.root / "cerys-config"
        self.config_dir.mkdir(parents=True)
        self.engine_env = self.config_dir / "engine.env"
        self.engine_env.write_text(f"STRATA_API_KEY={self.DISCOVERY_SECRET}\n", encoding="utf-8")
        os.chmod(self.engine_env, 0o600)
        self.engine_json = self.config_dir / "engine.json"
        self.set_active("slot-one")
        self.pin_dir = self.root / "pin"
        install = self.pin_dir / "install"
        install.mkdir(parents=True)
        for filename, name, title in (
            ("strata-slot-one.json", "slot-one", "Q5 slot one"),
            ("strata-slot-two.json", "slot-two", "Flash slot two"),
            ("strata-slot-three.json", "slot-three", None),
        ):
            data = {"model_name": name, "args": ["--max-context", "131072"]}
            if title:
                data["display_name"] = title
            (install / filename).write_text(json.dumps(data), encoding="utf-8")
        newer = self.root / "strata-0.1.96" / "install"               # her copy of a newer Strata, beside the first
        newer.mkdir(parents=True)
        (newer / "strata-newer.json").write_text(json.dumps({"model_name": "newer", "shape_title": "Newer kind", "args": []}), encoding="utf-8")
        settings_dir = self.cerys / "config"
        settings_dir.mkdir(parents=True)
        self.settings = settings_dir / "settings.toml"
        self.settings.write_text(
            "[model]\n"
            f'base_url = "{self.server.url}/v1"\n'
            'name = "slot-one"\n'
            f'key_file = "{self.engine_env}"\n'
            "[engine]\n"
            f'pin_dir = "{self.pin_dir}"\n'
            'slots = ["slot-one", "slot-two", "slot-three"]\n'
            f"port = {urlsplit(self.server.url).port}\n",
            encoding="utf-8")
        os.environ["CERYS_SETTINGS"] = str(self.settings)
        os.environ["CERYS_CONFIG_DIR"] = str(self.config_dir)
        os.environ["CERYS_ENGINE_CONFIG"] = str(self.engine_json)
        self.ctrl = mc.ModelController(timeout=1.0)
        self.set_server_model("slot-one")

    def tearDown(self):
        self.server.stop()
        for name, value in self._saved_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        self.tmp.cleanup()

    def set_active(self, name: str) -> None:
        self.engine_json.write_text(json.dumps({"model_name": name}), encoding="utf-8")
        os.chmod(self.engine_json, 0o600)

    def set_server_model(self, name: str) -> None:
        telemetry = telemetry_payload(model={"id": name, "loaded": True,
                                             "context": 131072, "vision": True})
        metrics = metrics_payload()
        metrics["engine"] = {**metrics["engine"], "model": name}
        self.server.set("/v1/telemetry", json_body=telemetry)
        self.server.set("/metrics", json_body=metrics)
        self.server.set("/v1/status", json_body=status_payload(model=name))

    def test_a_window_that_is_only_a_placeholder_is_not_shown(self):
        for loaded, window in ((False, None), (True, 4096)):
            self.server.set("/v1/telemetry", json_body=telemetry_payload(model={"id": "slot-one", "loaded": loaded, "context": 4096, "vision": True}))
            metrics = metrics_payload()
            metrics["engine"] = {**metrics["engine"], "model": "slot-one", "max_context": 4096}
            self.server.set("/metrics", json_body=metrics)
            self.server.set("/v1/status", json_body=status_payload(model="slot-one", loaded=loaded, cache_max_tokens=4096))
            shown = self.ctrl.snapshot()
            self.assertEqual((shown["model"]["context"], shown["engine"]["max_context"]), (window, window), f"loaded: {loaded}")

    def test_every_copy_of_her_engine_names_its_models(self):
        labels = mc._slot_labels({"pin_dir": str(self.pin_dir)})
        self.assertEqual((labels["slot-one"], labels["newer"]), ("Q5 slot one", "Newer kind"))

    def test_discovers_engine_door_key_slots_and_follows_switches(self):
        conn = self.ctrl.connection()
        self.assertEqual(conn["url"], self.server.url)
        self.assertEqual(conn["base_url"], self.server.url)
        self.assertFalse(conn["config_exists"])
        self.assertTrue(conn["discovered"])
        self.assertEqual(conn["discovery_source"], "cerys")
        self.assertTrue(conn["telemetry_key_set"] and conn["metrics_key_set"])
        self.assertEqual(conn["telemetry_key_source"], "cerys")
        self.assertEqual(conn["metrics_key_source"], "cerys")
        self.assertNotIn(self.DISCOVERY_SECRET, json.dumps(conn))

        snap = self.ctrl.snapshot()
        self.assertEqual(snap["connection"]["state"], "connected")
        self.assertEqual(snap["connection"]["url"], self.server.url)
        self.assertEqual(snap["model"]["id"], "slot-one")
        self.assertEqual(self.server.last_auth("/v1/telemetry"),
                         f"Bearer {self.DISCOVERY_SECRET}")
        self.assertEqual(self.server.last_auth("/metrics"), f"Bearer {self.DISCOVERY_SECRET}")
        slots = snap["model_slots"]
        self.assertEqual(slots["source"], "cerys")
        self.assertEqual(slots["active"], 1)
        self.assertEqual(slots["running_model"], "slot-one")
        self.assertEqual(slots["target_model"], "slot-one")
        self.assertFalse(slots["switching"])
        self.assertEqual([item["number"] for item in slots["items"]], [1, 2, 3])
        self.assertEqual([item["label"] for item in slots["items"]],
                         ["Q5 slot one", "Flash slot two", "slot-three"])
        self.assertEqual([item["active"] for item in slots["items"]], [True, False, False])
        self.assertNotIn(self.DISCOVERY_SECRET, json.dumps(snap))

        # /model 2 updates engine.json and the engine restarts on the same door.
        self.set_active("slot-two")
        self.set_server_model("slot-two")
        snap2 = self.ctrl.snapshot()
        self.assertEqual(snap2["connection"]["state"], "connected")
        self.assertEqual(snap2["model"]["id"], "slot-two")
        slots2 = snap2["model_slots"]
        self.assertEqual(slots2["active"], 2)
        self.assertEqual([item["active"] for item in slots2["items"]], [False, True, False])
        self.assertFalse(slots2["switching"])

        # During a switch the config already names model 3 while the old engine answers.
        self.set_active("slot-three")
        transient = self.ctrl.snapshot()
        slots3 = transient["model_slots"]
        self.assertEqual(slots3["active"], 3)
        self.assertEqual(slots3["running_model"], "slot-two")
        self.assertEqual(slots3["target_model"], "slot-three")
        self.assertTrue(slots3["switching"])
        self.assertEqual([item["active"] for item in slots3["items"]], [False, False, True])

        self.set_server_model("slot-three")
        snap3 = self.ctrl.snapshot()
        self.assertEqual(snap3["model"]["id"], "slot-three")
        self.assertEqual(snap3["model_slots"]["active"], 3)
        self.assertFalse(snap3["model_slots"]["switching"])

    def test_slots_chosen_in_settings_win_over_the_settings_file(self):
        saved = self.config_dir / "slots.json"
        rows = [{"kind": "strata", "name": "slot-three"}, None, {"kind": "strata", "name": "slot-one"}]
        saved.write_text(json.dumps({"version": 1, "slots": rows}), encoding="utf-8")
        items = self.ctrl.snapshot()["model_slots"]
        self.assertEqual([(i["number"], i["id"], i["active"]) for i in items["items"]],
                         [(1, "slot-three", False), (3, "slot-one", True)], "an empty slot keeps the others' numbers")
        self.assertEqual(items["active"], 3)
        for damaged in ("no json", "[]", '{"slots": 1}', '{"slots": [null]}'):
            saved.write_text(damaged, encoding="utf-8")
            self.assertEqual(self.ctrl.snapshot()["model_slots"]["active"], 1, damaged)

    def test_an_active_api_model_is_the_active_slot(self):
        (self.config_dir / "slots.json").write_text(json.dumps({"slots": [
            {"kind": "strata", "name": "slot-one"}, {"kind": "api", "name": "api-far"}, None]}), encoding="utf-8")
        (self.config_dir / "api-models.json").write_text(json.dumps({"models": [{"id": "api-far", "title": "Far"}]}), encoding="utf-8")
        self.assertEqual(self.ctrl.snapshot()["model_slots"]["active"], 1)
        (self.config_dir / "active.json").write_text('{"kind": "api", "name": "api-far"}', encoding="utf-8")
        slots = self.ctrl.snapshot()["model_slots"]
        self.assertEqual((slots["active"], slots["items"][1]["label"]), (2, "Far"))
        self.assertFalse(slots["switching"], "her engine keeps its own model; nothing is switching")
        (self.config_dir / "active.json").write_text('{"kind": "api", "name": "api-gone"}', encoding="utf-8")
        self.assertEqual(self.ctrl.snapshot()["model_slots"]["active"], 1)

    def test_a_model_that_ollama_runs_is_shown_with_what_is_known(self):
        scripts = self.cerys / "scripts"
        scripts.mkdir()
        (scripts / "runners.py").write_text("def state(entry):\n    if entry['title'] == 'off':\n        return {'running': False}\n"
                                            "    return {'running': True, 'loaded': True, 'vram': 9 << 30, 'size': 9 << 30, 'context': 65536, 'busy': False}\n")
        (scripts / "model_fit.py").write_text("def hardware():\n    return {'cards': [{'name': 'Card', 'total': 16 << 30, 'used': 10 << 30}], 'vram': 16 << 30,"
                                              " 'ram': 64 << 30, 'ram_used': 8 << 30}\n")
        (scripts / "model_live.py").write_text("def rows_of(ident):\n    return [{'at': 1000.0, 'read': 21000, 'reused': 20000, 'written': 100, 'read_ms': 300,"
                                               " 'write_ms': 2000, 'first_ms': 350, 'total_ms': 2400}, {'at': 1010.0, 'read': 500, 'written': None, 'total_ms': 900}]\n")
        row = {"id": "api-ollama-x", "title": "qwen3:14b", "base_url": "http://127.0.0.1:11434/v1", "model": "cerys-qwen3-14b:64k", "runner": "ollama",
               "ref": "qwen3:14b", "on_this_computer": True, "context": 65536}

        def use(**change):
            (self.config_dir / "api-models.json").write_text(json.dumps({"models": [{**row, **change}]}))
            (self.config_dir / "active.json").write_text(json.dumps({"kind": "api", "name": "api-ollama-x"}))
        use()
        snap = self.ctrl.snapshot()
        self.assertEqual((snap["connection"]["state"], snap["model"]["id"], snap["model"]["loaded"], snap["instance"]["server"]),
                         ("connected", "qwen3:14b", True, "Ollama"))
        self.assertEqual(snap["model"]["context"], 65536)
        self.assertEqual([r["decode_tok_s"] for r in snap["recent"]], [None, 50.0], "newest first; what wasn't counted stays empty")
        self.assertEqual((snap["totals"]["requests"], snap["totals"]["output_tokens"]), (2, 100))
        self.assertEqual(snap["devices"][0]["mem_used"], 10 << 30)
        self.assertIsNone(snap["devices"][0]["util"])
        self.assertIsNone(self.ctrl.live_usage())
        self.assertFalse(snap["model_slots"]["switching"])
        for request in self.server.requests:
            self.fail(f"her engine was asked: {request}")
        use(title="off")
        self.assertEqual(self.ctrl.snapshot()["connection"]["error"], "Ollama isn't running")
        # an entry that points at another computer is never a runner's
        use(base_url="https://api.example.com/v1")
        self.assertIsNone(mc._runner_entry(self.config_dir, "api-ollama-x"))
        # without an engine and without slots, a model that Ollama runs is enough for the page
        use()
        self.engine_json.unlink()
        self.settings.write_text(self.settings.read_text().replace('slots = ["slot-one", "slot-two", "slot-three"]', "slots = []"))
        self.assertEqual(self.ctrl.snapshot()["connection"]["state"], "connected")

    def test_explicit_connection_config_wins_over_discovery(self):
        self.ctrl.connection_set(url="http://localhost:8080", prefix="/custom")
        conn = self.ctrl.connection()
        self.assertTrue(conn["config_exists"])
        self.assertFalse(conn["discovered"])
        self.assertEqual(conn["base_url"], "http://localhost:8080/custom")
        self.assertFalse(conn["telemetry_key_set"])
        self.assertEqual(conn["telemetry_key_source"], "none")
        # Keys are still never returned.
        self.assertNotIn(self.DISCOVERY_SECRET, json.dumps(self.ctrl.connection()))


class StubModel:
    def __init__(self):
        self.calls = []

    def connection(self):
        self.calls.append(("connection",))
        return {"available": True, "url": "http://127.0.0.1:8080"}

    def connection_set(self, **kwargs):
        self.calls.append(("connection_set", kwargs))
        return {"available": True, "url": kwargs.get("url", "http://127.0.0.1:8080")}

    def key_set(self, which="telemetry", value=None):
        self.calls.append(("key_set", which))
        return {"saved": True, "telemetry_key_set": True}

    def key_clear(self, which="telemetry"):
        self.calls.append(("key_clear", which))
        return {"cleared": which}

    def snapshot(self):
        self.calls.append(("snapshot",))
        return {"connection": {"state": "connected"}, "model": {"id": "stub"}}

    def clear(self):
        self.calls.append(("clear",))


class GatewayWiringTest(unittest.TestCase):
    def test_commands_are_allowlisted(self):
        for name in ("model_connection", "model_connection_set", "model_key_set",
                     "model_key_clear", "model_snapshot"):
            self.assertIn(name, ALLOWED_COMMANDS)

    def test_dispatch_and_lock_cleanup(self):
        stub = StubModel()
        host = SessionHost(FakeSession(), EventHub(), model=stub)
        try:
            self.assertTrue(dispatch_command(host, {"type": "model_connection"})["available"])
            dispatch_command(host, {"type": "model_connection_set",
                                          "url": "http://localhost:8080", "prefix": "/p"})
            dispatch_command(host, {"type": "model_key_set", "which": "metrics",
                                          "value": "not-returned"})
            dispatch_command(host, {"type": "model_key_clear", "which": "telemetry"})
            snap = dispatch_command(host, {"type": "model_snapshot"})
            self.assertEqual(snap["model"]["id"], "stub")
            with self.assertRaises(UnknownCommand):
                dispatch_command(host, {"type": "model_tune"})
            self.assertEqual(stub.calls[0], ("connection",))
            self.assertEqual(stub.calls[1], ("connection_set",
                                             {"url": "http://localhost:8080", "prefix": "/p"}))
            self.assertEqual(stub.calls[2], ("key_set", "metrics"))
            self.assertEqual(stub.calls[3], ("key_clear", "telemetry"))
            self.assertEqual(stub.calls[4], ("snapshot",))
            self.assertNotIn("clear", [c[0] for c in stub.calls])
            host.lock()
            self.assertIn(("clear",), stub.calls)
        finally:
            host.close()
        self.assertGreaterEqual([c[0] for c in stub.calls].count("clear"), 2)

    def test_build_host_and_server_allow_demo_safe_injection(self):
        with tempfile.TemporaryDirectory() as tmp:
            with mock.patch.dict(os.environ, {"XDG_STATE_HOME": tmp}, clear=False):
                stub = StubModel()
                gate, host, adapter = build_host(demo=True, model=stub)
                try:
                    self.assertIs(host.model, stub)
                    result = dispatch_command(host, {"type": "model_snapshot"})
                    self.assertEqual(result["model"]["id"], "stub")
                finally:
                    host.close()
                self.assertIsNone(adapter)
                self.assertIsNotNone(gate)


if __name__ == "__main__":
    unittest.main()
