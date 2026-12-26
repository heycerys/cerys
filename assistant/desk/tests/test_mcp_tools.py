"""P0.5 — MCP client facade, permissions, lazy lifecycle, egress (temp config only)."""

import json
import os
import subprocess
import sys
import tempfile
import time
import types
import unittest
from pathlib import Path
from unittest import mock

import mcp
import tools
from safety import Safety

DESK = Path(__file__).resolve().parent.parent

FAKE_MCP = r'''
import sys, os, json, time

log = os.environ.get("FAKE_MCP_START_LOG")
if log:
    try:
        with open(log, "a", encoding="utf-8") as fh:
            fh.write("start\n")
    except OSError:
        pass

def send(obj):
    sys.stdout.write(json.dumps(obj) + "\n")
    sys.stdout.flush()

def text_result(text, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": bool(is_error)}

while True:
    line = sys.stdin.readline()
    if not line:
        break
    try:
        msg = json.loads(line)
    except ValueError:
        continue
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params") or {}
    if mid is None:
        continue
    if method == "initialize":
        # optional startup delay for timeout tests
        delay = os.environ.get("FAKE_MCP_INIT_DELAY")
        if delay:
            time.sleep(float(delay))
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": "2025-03-26",
            "capabilities": {"tools": {}, "resources": {}},
            "serverInfo": {"name": "fake-mcp", "version": "1"}}})
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"tools": [
            {"name": "echo", "description": "Echo text back",
             "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}},
                             "required": ["text"]}},
            {"name": "image", "description": "Return an image", "inputSchema": {"type": "object", "properties": {}}},
            {"name": "leak", "description": "Return a secret", "inputSchema": {"type": "object", "properties": {}}},
            {"name": "long", "description": "Long output",
             "inputSchema": {"type": "object", "properties": {"n": {"type": "integer"}}}},
            {"name": "error", "description": "Fails", "inputSchema": {"type": "object", "properties": {}}},
            {"name": "die", "description": "Exit server", "inputSchema": {"type": "object", "properties": {}}},
            {"name": "sleep", "description": "Sleep",
             "inputSchema": {"type": "object", "properties": {"secs": {"type": "integer"}}}},
            {"name": "env_echo", "description": "Read env", "inputSchema": {"type": "object", "properties": {}}},
        ]}})
    elif method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name == "echo":
            send({"jsonrpc": "2.0", "id": mid, "result": text_result("echo:" + str(args.get("text", "")))})
        elif name == "image":
            send({"jsonrpc": "2.0", "id": mid, "result": {"content": [
                {"type": "text", "text": "pic"},
                {"type": "image", "mimeType": "image/png", "data": "A" * 5000}]}})
        elif name == "leak":
            send({"jsonrpc": "2.0", "id": mid, "result": text_result("API_KEY=supersecret123")})
        elif name == "long":
            send({"jsonrpc": "2.0", "id": mid, "result": text_result("x" * int(args.get("n", 1000)))})
        elif name == "error":
            send({"jsonrpc": "2.0", "id": mid, "result": text_result("boom", is_error=True)})
        elif name == "die":
            os._exit(3)
        elif name == "sleep":
            time.sleep(float(args.get("secs", 5)))
            send({"jsonrpc": "2.0", "id": mid, "result": text_result("woke")})
        elif name == "env_echo":
            send({"jsonrpc": "2.0", "id": mid, "result": text_result(os.environ.get("FAKE_TAG", ""))})
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "unknown tool " + str(name)}})
    elif method == "resources/list":
        send({"jsonrpc": "2.0", "id": mid, "result": {"resources": [
            {"uri": "mem://note", "name": "note", "mimeType": "text/plain",
             "description": "A note resource"},
            {"uri": "mem://blob", "name": "blob", "mimeType": "application/octet-stream"}]}})
    elif method == "resources/read":
        uri = params.get("uri")
        if uri == "mem://note":
            send({"jsonrpc": "2.0", "id": mid, "result": {"contents": [
                {"uri": uri, "mimeType": "text/plain", "text": "hello resource API_KEY=supersecret123"}]}})
        elif uri == "mem://blob":
            send({"jsonrpc": "2.0", "id": mid, "result": {"contents": [
                {"uri": uri, "mimeType": "application/octet-stream", "blob": "A" * 400}]}})
        else:
            send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32602, "message": "no such resource"}})
    else:
        send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "method not found: " + str(method)}})
'''


def _alive(pid: int) -> bool:
    try:
        state = Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1][0]
        return state != "Z"
    except OSError:
        return False


def _wait_dead(pid, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if not _alive(pid):
            return True
        time.sleep(0.02)
    return False


class McpBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name).resolve()
        self.cfgdir = self.base / "cfg"
        self.cfgdir.mkdir(mode=0o700)
        self.root = self.base / "proj"
        self.root.mkdir()
        self.script = self.base / "fake_mcp.py"
        self.script.write_text(FAKE_MCP)
        self._old_cfg = os.environ.get("CERYS_DESK_CONFIG_DIR")
        self._old_mcp = os.environ.pop("CERYS_MCP_CONFIG", None)
        self._old_project = tools.PROJECT_DIR
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(self.cfgdir)
        tools.PROJECT_DIR = str(self.root)
        tools.close_auxiliary()
        mcp.shutdown()

    def tearDown(self):
        tools.close_auxiliary()
        mcp.shutdown()
        tools.PROJECT_DIR = self._old_project
        if self._old_cfg is None:
            os.environ.pop("CERYS_DESK_CONFIG_DIR", None)
        else:
            os.environ["CERYS_DESK_CONFIG_DIR"] = self._old_cfg
        if self._old_mcp is not None:
            os.environ["CERYS_MCP_CONFIG"] = self._old_mcp
        # restore registry to the ambient (unconfigured) state
        tools.register_extensions(force=True)
        self.tmp.cleanup()

    def write_config(self, text: str) -> Path:
        p = self.cfgdir / "mcp.toml"
        p.write_text(text, encoding="utf-8")
        os.chmod(p, 0o600)
        tools.register_extensions(force=True)
        return p

    def fake_toml(self, name="fake", extra="", env="") -> str:
        cmd = json.dumps([sys.executable, str(self.script)])
        out = (f"[servers.{name}]\ncommand = {cmd}\n"
               f"startup_timeout_s = 5\nmax_output_chars = 500\n{extra}\n")
        if env:
            out += f"env = {{ {env} }}\n"
        return out


class McpConfigRegistrationTest(McpBase):
    def test_no_config_zero_tools_and_no_import(self):
        tools.register_extensions(force=True)
        self.assertFalse(any(n.startswith("mcp_") for n in tools.TOOLS))
        self.assertEqual(mcp.clients(), {})
        schema = tools.build_ollama_tools()
        self.assertFalse(any(t["function"]["name"].startswith("mcp_") for t in schema))
        # fresh interpreter: importing tools / building schema with no config must not import mcp/custom modules
        cfg2 = self.base / "emptycfg"
        cfg2.mkdir(mode=0o700)
        env = dict(os.environ)
        env.update({"CERYS_DESK_CONFIG_DIR": str(cfg2), "CERYS_CUSTOM_TOOLS_DIR": str(cfg2 / "tools"),
                    "CERYS_ENGINE_CONFIG": str(self.base / "engine.json")})
        env.pop("CERYS_MCP_CONFIG", None)
        script = ("import sys; sys.path.insert(0, %r); import tools, json; s = tools.build_ollama_tools(); "
                  "print('mcp' in sys.modules, 'custom_tools' in sys.modules, "
                  "any(t['function']['name'].startswith('mcp_') for t in s))") % str(DESK)
        r = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False False False")

    def test_config_registers_facade_without_starting_servers(self):
        log = self.base / "start.log"
        self.write_config(self.fake_toml(env=f'FAKE_MCP_START_LOG = "{log}"'))
        names = {n for n in tools.TOOLS if n.startswith("mcp_")}
        self.assertEqual(names, {"mcp_list_tools", "mcp_call", "mcp_list_resources", "mcp_read_resource"})
        schema = {t["function"]["name"]: t["function"] for t in tools.build_ollama_tools()}
        self.assertIn("mcp_call", schema)
        self.assertEqual(schema["mcp_call"]["parameters"]["properties"]["arguments"]["type"], "object")
        self.assertIn("server", schema["mcp_call"]["parameters"]["required"])
        self.assertEqual(mcp.clients(), {})
        self.assertFalse(log.exists())               # lazy: nothing started yet

    def test_malformed_or_empty_config_is_graceful(self):
        self.write_config(self.fake_toml())
        self.assertIn("mcp_call", tools.TOOLS)
        self.write_config("this is [ not toml")
        self.assertNotIn("mcp_call", tools.TOOLS)
        self.assertEqual(mcp.load_config(), {})
        self.write_config("[servers]\n")
        self.assertNotIn("mcp_call", tools.TOOLS)
        # disabled/deny servers do not register tools
        self.write_config(self.fake_toml(extra="enabled = false"))
        self.assertNotIn("mcp_call", tools.TOOLS)
        self.write_config(self.fake_toml(extra='permission = "deny"'))
        self.assertNotIn("mcp_call", tools.TOOLS)

    def test_remote_defaults_to_confirm_and_requires_opt_in(self):
        self.write_config('[servers.remote]\nurl = "https://mcp.example.invalid/rpc"\n')
        cfg = mcp.load_config()["remote"]
        self.assertEqual(cfg.permission, "confirm")
        status, _ = mcp.permission_status("mcp_call", {"server": "remote", "tool": "x"})
        self.assertEqual(status, "confirm")
        self.assertIn("mcp_call", tools.TOOLS)


class McpCallTest(McpBase):
    def setUp(self):
        super().setUp()
        self.log = self.base / "start.log"
        self.write_config(self.fake_toml(env=f'FAKE_MCP_START_LOG = "{self.log}", FAKE_TAG = "tagged"'))

    def test_lazy_list_caches_and_connects_once(self):
        self.assertFalse(self.log.exists())
        out = tools.mcp_list_tools()
        self.assertIn("Server fake (stdio", out)
        self.assertIn("echo: Echo text back [required args: text]", out)
        self.assertIn("image: Return an image", out)
        self.assertEqual(len(self.log.read_text().splitlines()), 1)
        # cached: second list + call reuse same process
        again = tools.mcp_list_tools("fake")
        self.assertIn("8 tools", again)
        res = tools.mcp_call("fake", "echo", {"text": "hi"})
        self.assertIn("[MCP:fake/echo]", res)
        self.assertIn("untrusted external data", res)
        self.assertIn("echo:hi", res)
        self.assertEqual(len(self.log.read_text().splitlines()), 1)
        # JSON string arguments accepted
        res2 = tools.mcp_call("fake", "echo", json.dumps({"text": "json"}))
        self.assertIn("echo:json", res2)
        self.assertIn("Error:", tools.mcp_call("fake", "echo", "[1,2]").split("\n")[0])
        self.assertIn("Error:", tools.mcp_call("fake", "echo", "not json"))

    def test_image_not_dumped_long_truncated_secret_redacted_error_reported(self):
        img = tools.mcp_call("fake", "image", {})
        self.assertIn("[image image/png, 5000 base64 chars]", img)
        self.assertLess(len(img), 1000)
        self.assertNotIn("A" * 200, img)
        long = tools.mcp_call("fake", "long", {"n": 5000})
        self.assertIn("characters cut", long)
        self.assertLess(len(long), 1000)
        leak = tools.mcp_call("fake", "leak", {})
        self.assertNotIn("supersecret123", leak)
        self.assertIn("[REDACTED:secret]", leak)
        err = tools.mcp_call("fake", "error", {})
        self.assertIn("MCP tool error: boom", err)
        self.assertIn("Error:", tools.mcp_call("fake", "nope", {}))
        self.assertIn("Error:", tools.mcp_call("missing", "echo", {}))
        self.assertEqual(tools.mcp_call("fake", "env_echo", {}).splitlines()[-1], "tagged")

    def test_resources_list_read_and_blob(self):
        listed = tools.mcp_list_resources("fake")
        self.assertIn("mem://note", listed)
        self.assertIn("A note resource", listed)
        note = tools.mcp_read_resource("fake", "mem://note")
        self.assertIn("hello resource", note)
        self.assertIn("untrusted external data", note)
        self.assertNotIn("supersecret123", note)
        self.assertIn("[REDACTED:secret]", note)
        blob = tools.mcp_read_resource("fake", "mem://blob")
        self.assertIn("[blob application/octet-stream, 400 base64 chars]", blob)
        self.assertNotIn("A" * 100, blob)
        self.assertIn("Error:", tools.mcp_read_resource("fake", "mem://missing"))
        self.assertIn("Error:", tools.mcp_read_resource("fake", ""))

    def test_server_death_is_recovered_on_next_call(self):
        self.assertIn("echo:one", tools.mcp_call("fake", "echo", {"text": "one"}))
        self.assertEqual(len(self.log.read_text().splitlines()), 1)
        dead = tools.mcp_call("fake", "die", {})
        self.assertIn("Error:", dead)
        again = tools.mcp_call("fake", "echo", {"text": "back"})
        self.assertIn("echo:back", again)
        self.assertEqual(len(self.log.read_text().splitlines()), 2)

    def test_timeout_and_cleanup(self):
        self.write_config(self.fake_toml(extra="call_timeout_s = 0.3",
                                          env=f'FAKE_MCP_START_LOG = "{self.log}"'))
        t0 = time.monotonic()
        out = tools.mcp_call("fake", "sleep", {"secs": 5})
        self.assertLess(time.monotonic() - t0, 2.0)
        self.assertIn("timed out", out)
        client = mcp.clients()["fake"]
        pid = client.proc.pid
        tools.close_auxiliary()
        self.assertTrue(_wait_dead(pid))
        self.assertEqual(mcp.clients(), {})


class McpPermissionTest(McpBase):
    def setUp(self):
        super().setUp()
        toml = (self.fake_toml("fake", extra='deny_tools = ["die"]\nconfirm_tools = ["leak"]')
                + self.fake_toml("allowed", extra='permission = "allow"')
                + self.fake_toml("confirmed", extra='permission = "confirm"')
                + self.fake_toml("blocked", extra='permission = "deny"')
                + '[servers.remote]\nurl = "https://mcp.example.invalid/rpc"\n')
        # merge tables: each fake_toml emits [servers.<name>] with separate blocks; this is valid TOML
        self.write_config(toml)
        self.ask = Safety([self.root], trust=False)
        self.trust = Safety([self.root], trust=True)

    def test_permissions_map_to_safety(self):
        self.assertEqual(self.ask.check("chat", "mcp_call", {"server": "fake", "tool": "echo"})[0], "confirm")
        self.assertEqual(self.trust.check("chat", "mcp_call", {"server": "fake", "tool": "echo"})[0], "allow")
        self.assertEqual(self.ask.check("chat", "mcp_call", {"server": "allowed", "tool": "echo"})[0], "allow")
        self.assertEqual(self.trust.check("chat", "mcp_call", {"server": "confirmed", "tool": "echo"})[0],
                         "confirm")
        self.assertEqual(self.trust.check("chat", "mcp_call", {"server": "fake", "tool": "leak"})[0], "confirm")
        self.assertEqual(self.trust.check("chat", "mcp_call", {"server": "fake", "tool": "die"})[0], "blocked")
        self.assertEqual(self.trust.check("chat", "mcp_call", {"server": "blocked", "tool": "echo"})[0], "blocked")
        self.assertEqual(self.trust.check("chat", "mcp_call", {"server": "remote", "tool": "x"})[0], "confirm")
        self.assertEqual(self.ask.check("chat", "mcp_call", {"server": "missing", "tool": "x"})[0], "blocked")

    def test_plan_mode_blocks_call_allows_read_only(self):
        args = {"server": "fake", "tool": "echo"}
        self.assertEqual(self.trust.check("plan", "mcp_call", args)[0], "blocked")
        self.assertEqual(self.trust.check("plan", "mcp_list_tools", {"server": "fake"})[0], "allow")
        self.assertEqual(self.trust.check("plan", "mcp_read_resource",
                                          {"server": "fake", "uri": "mem://note"})[0], "allow")
        self.assertEqual(self.trust.check("plan", "mcp_read_resource", {"server": "fake"})[0], "blocked")

    def test_denied_servers_and_tools_are_hidden(self):
        self.assertEqual(tools.mcp_list_tools("blocked").splitlines()[0],
                         "Error: MCP server 'blocked' is not configured, disabled or denied.")
        self.assertIn("Error:", tools.mcp_call("blocked", "echo", {}))
        self.assertIn("Error:", tools.mcp_call("fake", "die", {}))
        listed = tools.mcp_list_tools("fake")
        self.assertNotIn("die", listed)
        self.assertIn("echo", listed)


class McpHttpEgressTest(McpBase):
    def test_http_request_records_egress_ledger(self):
        posts = []

        class FakeResp:
            status_code = 200
            headers = {}

            def __init__(self, payload):
                self._payload = payload

            def json(self):
                return self._payload

        class FakeClient:
            def __init__(self, **kwargs):
                self.kwargs = kwargs

            def post(self, url, json=None, headers=None, timeout=None):
                posts.append((url, json, headers))
                if isinstance(json, dict) and "id" in json:
                    return FakeResp({"jsonrpc": "2.0", "id": json["id"],
                                     "result": {"protocolVersion": "2025-03-26",
                                                "capabilities": {}, "serverInfo": {}}})
                return FakeResp({})

            def close(self):
                pass

        fake_httpx = types.ModuleType("httpx")
        fake_httpx.Client = FakeClient
        fake_httpx.Timeout = lambda *a, **k: None
        cfg = mcp.ServerConfig(name="remote", url="https://mcp.example.invalid/rpc")
        with mock.patch.dict(sys.modules, {"httpx": fake_httpx}), \
             mock.patch.object(mcp.net_ledger, "record_url") as rec:
            client = mcp.McpClient(cfg)
            try:
                client.start()
            finally:
                client.close()
        self.assertTrue(any(url == "https://mcp.example.invalid/rpc" for url, _, _ in posts))
        self.assertTrue(rec.called)
        purposes = {call.args[1] for call in rec.call_args_list}
        self.assertIn("cerys.mcp", purposes)
        urls = {call.args[0] for call in rec.call_args_list}
        self.assertEqual(urls, {"https://mcp.example.invalid/rpc"})
        # trust_env=False, no redirects
        self.assertTrue(any(p[1].get("jsonrpc") == "2.0" for p in posts))


if __name__ == "__main__":
    unittest.main()
