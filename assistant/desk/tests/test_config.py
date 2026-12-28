import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests

# Isolate config before importing the cerys modules under test.
_TMP = tempfile.mkdtemp(prefix="cerys-test-cfg-")
os.environ["CERYS_DESK_CONFIG_DIR"] = str(Path(_TMP) / "cfg")
os.environ.pop("CERYS_MODEL", None)
os.environ.pop("CERYS_THINK", None)

import config


class ConfigTest(unittest.TestCase):
    def setUp(self):
        for f in Path(_TMP, "cfg").glob("*.json"):
            f.unlink()

    def test_defaults(self):
        cfg = config.load()
        self.assertEqual(cfg["model"], config.DEFAULT_MODEL)
        self.assertEqual(cfg["think"], "high")
        self.assertNotIn("router_url", cfg)                 # 9router is gone
        self.assertNotIn("router_key", cfg)
        self.assertEqual(cfg["num_ctx"], 65536)          # no engine.json to read: the saved/default value
        self.assertEqual(config.DEFAULT_MODEL_ID, config._brain_model()["name"])     # one brain, one model: from its settings

    def test_num_ctx_on_ollama(self):
        import gpu
        cfg = dict(config.DEFAULTS, cerys_url="http://127.0.0.1:11434", model="cerys:qwen3:14b", num_ctx=65536)
        told = {"models": [{"name": "other", "context_length": 9000}, {"name": "qwen3:14b", "model": "qwen3:14b", "context_length": 40960}]}
        self.assertEqual(gpu.ollama_window("http://127.0.0.1:11434", "qwen3:14b", fetch=lambda u: told), 40960)
        self.assertIsNone(gpu.ollama_window("http://127.0.0.1:11434", "absent", fetch=lambda u: told))
        self.assertIsNone(gpu.ollama_window("http://127.0.0.1:11434", "qwen3:14b", fetch=lambda u: ["not", "ollama"]))
        clean = mock.patch.dict(config._ollama_ctx, {"key": None, "at": 0.0, "n": None})
        with clean, mock.patch.object(gpu, "ollama_window", return_value=None) as asked:
            self.assertEqual(config.num_ctx(cfg), 32768, "not loaded yet: what the guide sets, not 65,536")
            config.num_ctx(cfg)
            self.assertEqual(asked.call_count, 1, "not asked again for every look at the toolbar")
        with clean, mock.patch.object(gpu, "ollama_window", return_value=4096):
            self.assertEqual(config.num_ctx(cfg), 4096, "a window that is too small shows")
        with clean, mock.patch.object(gpu, "ollama_window") as asked:
            config.num_ctx(dict(cfg, cerys_url="http://127.0.0.1:8191"))
            asked.assert_not_called()

    def test_num_ctx_follows_her_engine(self):
        eng = Path(os.environ["CERYS_ENGINE_CONFIG"])
        eng.parent.mkdir(parents=True, exist_ok=True)

        def write(args, t):
            eng.write_text(json.dumps({"model_name": "m", "args": args}))
            os.utime(eng, ns=(t, t))                      # a new mtime, as a real /model switch gives

        try:
            write(["--pack", "/p", "--max-context", "131072", "--kv", "int8"], 1_000_000_000)
            cfg = config.load()
            self.assertEqual(cfg["num_ctx"], 131072, "the REPL plans for the window her engine really has")
            self.assertEqual(config.num_ctx(cfg), 131072)
            write(["--max-context", "262144"], 2_000_000_000)
            self.assertEqual(config.num_ctx(cfg), 262144, "a switch made elsewhere is followed without a reload")
            write(["--model", "/m", "--ctx", "98304"], 2_500_000_000)
            self.assertEqual(config.num_ctx(cfg), 98304, "newer kinds of models name their window --ctx")
            os.environ["CERYS_NUM_CTX"] = "32768"
            try:
                self.assertEqual(config.num_ctx(cfg), 32768, "CERYS_NUM_CTX still overrides")
                self.assertEqual(config.load()["num_ctx"], 32768)
            finally:
                del os.environ["CERYS_NUM_CTX"]
            os.environ["CERYS_MODEL"] = "ollama:oracle-model"
            try:
                self.assertEqual(config.load()["num_ctx"], 65536, "Ollama keeps the saved num_ctx")
            finally:
                del os.environ["CERYS_MODEL"]
            write(["--max-context"], 3_000_000_000)          # broken: no value
            self.assertEqual(config.load()["num_ctx"], 65536, "an unreadable window falls back to the saved value")
            eng.write_text("not json")
            os.utime(eng, ns=(4_000_000_000, 4_000_000_000))
            self.assertEqual(config.load()["num_ctx"], 65536)
        finally:
            eng.unlink(missing_ok=True)

    def test_env_overrides(self):
        os.environ["CERYS_MODEL"] = "ollama:testmodel"
        os.environ["CERYS_THINK"] = "low"
        try:
            cfg = config.load()
            self.assertEqual(cfg["model"], "ollama:testmodel")
            self.assertEqual(cfg["think"], "low")
        finally:
            del os.environ["CERYS_MODEL"]
            del os.environ["CERYS_THINK"]

    def test_compaction_env_overrides(self):
        os.environ["CERYS_AUTO_COMPACT"] = "off"
        os.environ["CERYS_COMPACT_AT"] = "0.4"
        os.environ["CERYS_MAX_TOOL_ROUNDS"] = "150"
        try:
            cfg = config.load()
            self.assertFalse(cfg["auto_compact"])
            self.assertEqual(cfg["compact_at"], 0.4)
            self.assertEqual(cfg["max_tool_rounds"], 150)
        finally:
            del os.environ["CERYS_AUTO_COMPACT"]
            del os.environ["CERYS_COMPACT_AT"]
            del os.environ["CERYS_MAX_TOOL_ROUNDS"]

    def test_save_is_owner_only_and_roundtrips(self):
        cfg = config.load()
        cfg["model"] = "cerys:other"
        path = config.save(cfg)
        self.assertEqual(path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(config.load()["model"], "cerys:other")

    def test_own_address_collapses_to_localhost(self):
        # Shared config: the Tailscale/LAN address of the Ollama host should
        # become a plain localhost call when Cerys runs on that host.
        old = config._own_hosts
        os.environ.pop("CERYS_OLLAMA_URL", None)
        config._own_hosts = {"localhost", "127.0.0.1", "::1", "0.0.0.0",
                             "workstation", "100.1.2.3"}
        try:
            config.save(dict(config.DEFAULTS, ollama_url="http://100.1.2.3:11434"))
            self.assertEqual(config.load()["ollama_url"], "http://localhost:11434")
            config.save(dict(config.DEFAULTS, ollama_url="http://workstation:11434"))
            self.assertEqual(config.load()["ollama_url"], "http://localhost:11434")
            # A genuinely remote box is left alone.
            config.save(dict(config.DEFAULTS, ollama_url="http://100.9.9.9:11434"))
            self.assertEqual(config.load()["ollama_url"], "http://100.9.9.9:11434")
            # An explicit env override naming this host resolves locally too...
            os.environ["CERYS_OLLAMA_URL"] = "http://100.1.2.3:11434"
            self.assertEqual(config.load()["ollama_url"], "http://localhost:11434")
            # ...but a remote env override is still honored.
            os.environ["CERYS_OLLAMA_URL"] = "http://100.9.9.9:11434"
            self.assertEqual(config.load()["ollama_url"], "http://100.9.9.9:11434")
        finally:
            os.environ.pop("CERYS_OLLAMA_URL", None)
            config._own_hosts = old

    def test_parse_model(self):
        self.assertEqual(config.parse_model("ollama:qwen3:14b"), ("ollama", "qwen3:14b"))
        self.assertEqual(config.parse_model("cerys:m"), ("cerys", "m"))
        self.assertEqual(config.parse_model("qwen3:14b"), ("ollama", "qwen3:14b"))
        self.assertTrue(config.is_local("cerys") and config.is_local("ollama"))
        self.assertFalse(config.is_local("9router"))

    def test_only_her_engine_models_are_saved(self):
        """One brain, one model: an old saved Ollama or 9router choice goes back to her engine; Ollama's env stays."""
        for old in ("ollama:qwen3:14b", "9router:cloud-x"):
            config.save({**config.load(), "model": old})
            self.assertEqual(config.load()["model"], config.DEFAULT_MODEL)
        os.environ["CERYS_MODEL"] = "ollama:cerys-oracle:9b"
        try:
            self.assertEqual(config.load()["model"], "ollama:cerys-oracle:9b")
        finally:
            os.environ.pop("CERYS_MODEL", None)


if __name__ == "__main__":
    unittest.main()
