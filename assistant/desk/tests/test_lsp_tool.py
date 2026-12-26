"""P0.4 — LSP code intelligence + post-edit diagnostics (fake stdio server, temp dirs)."""

import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import config
import lsp
import tools
from safety import READ_TOOLS, Safety

DESK = Path(__file__).resolve().parent.parent

FAKE_SERVER = r'''
import sys, json, os, time

def send(obj):
    body = json.dumps(obj).encode()
    sys.stdout.buffer.write(f"Content-Length: {len(body)}\r\n\r\n".encode() + body)
    sys.stdout.buffer.flush()

def read():
    headers = {}
    while True:
        line = sys.stdin.buffer.readline()
        if not line:
            return None
        if line in (b"\r\n", b"\n"):
            break
        key, _, val = line.decode("utf-8", "replace").partition(":")
        headers[key.strip().lower()] = val.strip()
    try:
        n = int(headers.get("content-length", "0"))
    except ValueError:
        n = 0
    body = sys.stdin.buffer.read(n) if n else b""
    try:
        return json.loads(body.decode("utf-8"))
    except Exception:
        return None

SLOW = "--slow" in sys.argv
FAIL_INIT = "--fail-init" in sys.argv
NO_DIAG = "--no-diag" in sys.argv
docs = {}

def diagnostics_for(uri, text):
    out = []
    for i, line in enumerate(text.split("\n")):
        if "BAD" in line:
            out.append({"range": {"start": {"line": i, "character": 0},
                                  "end": {"line": i, "character": 3}},
                        "severity": 1, "code": "E001", "source": "fake-lsp",
                        "message": "bad token"})
    return out

while True:
    msg = read()
    if msg is None:
        break
    method = msg.get("method")
    mid = msg.get("id")
    params = msg.get("params") or {}
    if method == "initialize":
        if FAIL_INIT:
            send({"jsonrpc": "2.0", "id": mid,
                  "error": {"code": -32000, "message": "init exploded"}})
            continue
        send({"jsonrpc": "2.0", "id": mid,
              "result": {"capabilities": {"definitionProvider": True},
                         "serverInfo": {"name": "fake-lsp"}}})
        continue
    if method == "initialized":
        continue
    if method == "shutdown":
        if mid is not None:
            send({"jsonrpc": "2.0", "id": mid, "result": None})
        continue
    if method == "exit":
        break
    if method == "textDocument/didOpen":
        td = params.get("textDocument") or {}
        uri = td.get("uri")
        text = td.get("text", "")
        docs[uri] = text
        if not NO_DIAG:
            send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
                  "params": {"uri": uri, "diagnostics": diagnostics_for(uri, text)}})
        continue
    if method == "textDocument/didChange":
        td = params.get("textDocument") or {}
        uri = td.get("uri")
        changes = params.get("contentChanges") or []
        text = changes[-1].get("text", "") if changes else docs.get(uri, "")
        docs[uri] = text
        if not NO_DIAG:
            send({"jsonrpc": "2.0", "method": "textDocument/publishDiagnostics",
                  "params": {"uri": uri, "diagnostics": diagnostics_for(uri, text)}})
        continue
    if mid is None:
        continue
    uri = (params.get("textDocument") or {}).get("uri", "")
    if method == "textDocument/definition":
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"uri": uri, "range": {"start": {"line": 2, "character": 4},
                                   "end": {"line": 2, "character": 8}}}]})
    elif method == "textDocument/references":
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"uri": uri, "range": {"start": {"line": 0, "character": 0},
                                   "end": {"line": 0, "character": 3}}},
            {"uri": uri, "range": {"start": {"line": 1, "character": 4},
                                   "end": {"line": 1, "character": 7}}}]})
    elif method == "textDocument/implementation":
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"uri": uri, "range": {"start": {"line": 1, "character": 0},
                                   "end": {"line": 1, "character": 1}}}]})
    elif method == "textDocument/hover":
        if SLOW:
            time.sleep(2.0)
        pos = params.get("position") or {}
        send({"jsonrpc": "2.0", "id": mid, "result": {
            "contents": {"kind": "markdown",
                         "value": f"hover at {pos.get('line')}:{pos.get('character')}"}}})
    elif method == "textDocument/documentSymbol":
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"name": "Example", "kind": 5,
             "range": {"start": {"line": 0, "character": 0}, "end": {"line": 2, "character": 0}},
             "selectionRange": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 7}},
             "children": [
                 {"name": "method", "kind": 6,
                  "range": {"start": {"line": 1, "character": 0}, "end": {"line": 1, "character": 5}},
                  "selectionRange": {"start": {"line": 1, "character": 4},
                                     "end": {"line": 1, "character": 10}}}]}]})
    elif method == "workspace/symbol":
        target = next(iter(docs), "file://" + os.path.join(os.getcwd(), "a.py"))
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"name": "sym_" + str(params.get("query", "")), "kind": 12,
             "containerName": "Example",
             "location": {"uri": target,
                          "range": {"start": {"line": 0, "character": 4},
                                    "end": {"line": 0, "character": 8}}}}]})
    elif method == "textDocument/prepareCallHierarchy":
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {"name": "caller", "kind": 12, "uri": uri,
             "range": {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 4}},
             "selectionRange": {"start": {"line": 0, "character": 0},
                                "end": {"line": 0, "character": 4}}}]})
    elif method in ("callHierarchy/incomingCalls", "callHierarchy/outgoingCalls"):
        item = params.get("item") or {}
        peer = {"name": "other", "kind": 12, "uri": item.get("uri", ""),
                "range": {"start": {"line": 1, "character": 2},
                          "end": {"line": 1, "character": 6}},
                "selectionRange": {"start": {"line": 1, "character": 2},
                                   "end": {"line": 1, "character": 6}}}
        key = "from" if method.endswith("incomingCalls") else "to"
        send({"jsonrpc": "2.0", "id": mid, "result": [
            {key: peer, "fromRanges": [{"start": {"line": 1, "character": 2},
                                        "end": {"line": 1, "character": 6}}]}]})
    else:
        send({"jsonrpc": "2.0", "id": mid,
              "error": {"code": -32601, "message": "method not found: " + str(method)}})
'''


class LspBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve() / "proj"
        self.root.mkdir()
        self.server = Path(self.tmp.name) / "fake_lsp.py"
        self.server.write_text(FAKE_SERVER)
        self._old_cfg = os.environ.get("CERYS_DESK_CONFIG_DIR")
        os.environ["CERYS_DESK_CONFIG_DIR"] = str(Path(self.tmp.name) / "cfg")
        self._old_project = tools.PROJECT_DIR
        tools.PROJECT_DIR = str(self.root)
        (self.root / "a.py").write_text("def foo():\n    return 1\n# tail\n")
        lsp.shutdown()

    def tearDown(self):
        tools.close_auxiliary()
        lsp.shutdown()
        tools.PROJECT_DIR = self._old_project
        if self._old_cfg is None:
            os.environ.pop("CERYS_DESK_CONFIG_DIR", None)
        else:
            os.environ["CERYS_DESK_CONFIG_DIR"] = self._old_cfg
        self.tmp.cleanup()

    def configure(self, py_spec=None, extra=None):
        spec = {"command": [sys.executable, str(self.server)]}
        if py_spec:
            spec.update(py_spec)
        cfg = {"lsp": {"python": spec}}
        if extra:
            cfg.update(extra)
        config.save(cfg)


class LspActionsTest(LspBase):
    def test_no_config_no_server_started(self):
        with mock.patch.object(lsp.shutil, "which", return_value=None):
            out = tools.lsp("hover", path="a.py", line=1, character=1)
        self.assertIn("Error:", out)
        self.assertIn("no language server", out.lower())
        self.assertEqual(lsp._CLIENTS, {})

    def test_unknown_action_and_missing_path(self):
        self.assertIn("unknown lsp action", tools.lsp("explode", path="a.py"))
        self.assertIn("path is required", tools.lsp("definition"))
        self.assertIn("File not found", tools.lsp("hover", path="missing.py", line=1))

    def test_definition_references_hover_symbols(self):
        self.configure()
        self.assertEqual(lsp._CLIENTS, {})           # lazy: nothing started yet
        out = tools.lsp("definition", path="a.py", line=1, character=1)
        self.assertIn("Definition at a.py:1:1", out)
        self.assertIn("a.py:3:5", out)
        refs = tools.lsp("references", path="a.py", line=1, character=1)
        self.assertIn("a.py:1:1", refs)
        self.assertIn("a.py:2:5", refs)
        self.assertTrue(lsp._CLIENTS)                # started on first call
        hover = tools.lsp("hover", path="a.py", line=1, character=1)
        self.assertIn("hover at 0:0", hover)
        impl = tools.lsp("implementations", path="a.py", line=1, character=1)
        self.assertIn("a.py:2:1", impl)
        syms = tools.lsp("symbols", path="a.py")
        self.assertIn("Class Example", syms)
        self.assertIn("Method method", syms)
        self.assertIn("a.py:2:5", syms)
        ws = tools.lsp("workspace_symbols", path="a.py", query="foo")
        self.assertIn("sym_foo", ws)
        self.assertIn("Function", ws)

    def test_call_hierarchy_both_directions(self):
        self.configure()
        inc = tools.lsp("call_hierarchy", path="a.py", line=1, character=1, direction="incoming")
        self.assertIn("Callers of caller", inc)
        self.assertIn("Function other", inc)
        self.assertIn("1 call site", inc)
        outg = tools.lsp("call_hierarchy", path="a.py", line=1, character=1, direction="outgoing")
        self.assertIn("Callees of caller", outg)
        bad = tools.lsp("call_hierarchy", path="a.py", line=1, direction="sideways")
        self.assertIn("direction must be", bad)

    def test_utf16_position_conversion(self):
        line = 'x = "\U0001f600" + y'
        self.assertEqual(lsp.to_lsp_position(line, 1, 11), {"line": 0, "character": 11})
        self.assertEqual(lsp.from_lsp_position(line, 0, 11), (1, 11))
        self.assertEqual(lsp.from_lsp_position(line, 0, 4), (1, 5))   # after the quote, before the emoji
        self.assertEqual(lsp.from_lsp_position(line, 0, 5), (1, 6))   # start of the emoji
        self.assertEqual(lsp.to_lsp_position(line, 1, 6), {"line": 0, "character": 5})
        with self.assertRaises(lsp.LspError):
            lsp.to_lsp_position("one line", 5, 1)
        p = self.root / "uni.py"
        p.write_text(line + "\n")
        self.configure()
        out = tools.lsp("hover", path="uni.py", line=1, character=11)
        self.assertIn("hover at 0:11", out)

    def test_diagnostics_and_auto_diagnostics_after_edit(self):
        path = self.root / "a.py"
        path.write_text("def ok():\n    BAD = 1\n")
        tools.read_file("a.py")
        self.configure()
        out = tools.lsp("diagnostics", path="a.py")
        self.assertIn("LSP diagnostics (1):", out)
        self.assertIn("2:1 Error [E001]: bad token (fake-lsp)", out)

        # clean edit while server is running: diagnostics come back empty -> nothing appended
        fixed = tools.edit_file("a.py", old_text="BAD = 1", new_text="GOOD = 1")
        self.assertIn("Edited a.py", fixed)
        self.assertNotIn("LSP diagnostics", fixed)

        # edit introducing an error while server runs -> compact diagnostics appended
        broken = tools.edit_file("a.py", old_text="GOOD = 1", new_text="BAD = 2")
        self.assertIn("Edited a.py", broken)
        self.assertIn("LSP diagnostics (1):", broken)
        self.assertIn("bad token", broken)
        self.assertLess(len(broken), 4000)

        # write_file also gets diagnostics
        written = tools.write_file("new.py", "BAD = 3\n")
        self.assertIn("Written", written)
        self.assertIn("LSP diagnostics", written)

    def test_edit_never_starts_a_server_and_stays_fast(self):
        path = self.root / "c.py"
        path.write_text("x = 1\n")
        tools.read_file("c.py")
        self.configure()
        res = tools.edit_file("c.py", old_text="x = 1", new_text="BAD = 2")
        self.assertIn("Edited c.py", res)
        self.assertNotIn("LSP diagnostics", res)
        self.assertEqual(lsp._CLIENTS, {})

    def test_root_markers_pick_nested_root(self):
        sub = self.root / "pkg"
        sub.mkdir()
        (sub / "marker.txt").write_text("m")
        (sub / "m.py").write_text("def x():\n    return 2\n")
        self.configure({"root_markers": ["marker.txt"]})
        tools.lsp("hover", path="pkg/m.py", line=1, character=1)
        client = next(iter(lsp._CLIENTS.values()))
        self.assertEqual(Path(client.root).resolve(), sub.resolve())

    def test_idle_prune_shuts_server_down(self):
        self.configure()
        tools.lsp("hover", path="a.py", line=1, character=1)
        client = next(iter(lsp._CLIENTS.values()))
        pid = client.proc.pid
        with mock.patch.object(lsp, "_idle_seconds", return_value=-1.0):
            out = tools.lsp("hover", path="a.py", line=1, character=1)
        self.assertIn("hover at", out)
        self.assertTrue(_wait_dead(pid))

    def test_schema_and_safety(self):
        self.assertIn("lsp", READ_TOOLS)
        self.assertIn("lsp", tools.TOOLS)
        params = {t["function"]["name"]: t["function"]["parameters"]
                  for t in tools.build_ollama_tools()}["lsp"]
        self.assertEqual(params["properties"]["action"]["type"], "string")
        self.assertEqual(params["properties"]["line"]["type"], "integer")
        self.assertIn("action", params["required"])
        safety = Safety([self.root], trust=False)
        self.assertEqual(safety.check("plan", "lsp", {"action": "hover", "path": str(self.root / "a.py")})[0],
                         "allow")
        outside = safety.check("chat", "lsp", {"action": "hover", "path": "/etc/hostname"})
        self.assertEqual(outside[0], "confirm")
        sensitive = Safety([self.root], trust=True).check(
            "chat", "lsp", {"action": "hover", "path": str(Path.home() / ".ssh" / "id_rsa")})
        self.assertEqual(sensitive[0], "confirm")


def _wait_dead(pid, timeout=3.0):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        try:
            state = Path(f"/proc/{pid}/stat").read_text().split(") ", 1)[1][0]
            if state == "Z":
                return True
        except OSError:
            return True
        time.sleep(0.02)
    return False


class LspFailureTest(LspBase):
    def test_missing_binary_and_bad_config_are_graceful(self):
        config.save({"lsp": {"python": {"command": ["definitely-not-an-lsp-binary-xyz"]}}})
        out = tools.lsp("hover", path="a.py", line=1, character=1)
        self.assertIn("Error:", out)
        self.assertIn("not installed", out)
        config.save({"lsp": {"python": {"command": ""}}})
        self.assertIn("no valid command", tools.lsp("hover", path="a.py", line=1))
        config.save({"lsp": ["not", "a", "map"]})
        with mock.patch.object(lsp.shutil, "which", return_value=None):
            self.assertIn("Error:", tools.lsp("hover", path="a.py", line=1))
        # unknown extension
        (self.root / "file.zzz").write_text("x")
        self.assertIn("language", tools.lsp("hover", path="file.zzz", line=1))

    def test_init_failure_is_clean(self):
        spec = {"command": [sys.executable, str(self.server), "--fail-init"]}
        config.save({"lsp": {"python": spec}})
        out = tools.lsp("hover", path="a.py", line=1, character=1)
        self.assertIn("Error:", out)
        self.assertEqual(lsp._CLIENTS, {})

    def test_request_timeout_and_cleanup_kills_server(self):
        spec = {"command": [sys.executable, str(self.server), "--slow"], "request_timeout_s": 0.2}
        config.save({"lsp": {"python": spec}})
        t0 = time.monotonic()
        out = tools.lsp("hover", path="a.py", line=1, character=1)
        self.assertLess(time.monotonic() - t0, 1.5)
        self.assertIn("timed out", out)
        client = next(iter(lsp._CLIENTS.values()))
        pid = client.proc.pid
        tools.close_auxiliary()
        self.assertTrue(_wait_dead(pid))
        self.assertEqual(lsp._CLIENTS, {})

    def test_auto_diagnostics_timeout_never_blocks_edit(self):
        spec = {"command": [sys.executable, str(self.server), "--no-diag"],
                "diagnostic_timeout_s": 0.2}
        config.save({"lsp": {"python": spec}})
        path = self.root / "a.py"
        # explicit diagnostics reports no reply within timeout briefly
        path.write_text("x = 1\n")
        tools.read_file("a.py")
        self.assertIn("No diagnostics reported", tools.lsp("diagnostics", path="a.py"))
        client = next(iter(lsp._CLIENTS.values()))
        self.assertTrue(client.alive())
        # edit still succeeds quickly with no diagnostics text
        t0 = time.monotonic()
        res = tools.edit_file("a.py", old_text="x = 1", new_text="BAD = 1")
        self.assertIn("Edited a.py", res)
        self.assertNotIn("LSP diagnostics", res)
        self.assertLess(time.monotonic() - t0, 1.5)

    def test_no_startup_import_of_lsp_from_tools(self):
        # tools.lsp imports the module lazily; just importing tools must not load lsp
        script = ("import sys; sys.path.insert(0, %r); import tools; "
                  "print('lsp' in sys.modules, 'media' in sys.modules, 'PIL' in sys.modules)") % str(DESK)
        import subprocess
        env = dict(os.environ)
        env["CERYS_DESK_CONFIG_DIR"] = str(Path(self.tmp.name) / "cfg2")
        env["CERYS_ENGINE_CONFIG"] = str(Path(self.tmp.name) / "engine.json")
        r = subprocess.run([sys.executable, "-c", script], env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "False False False")


if __name__ == "__main__":
    unittest.main()
