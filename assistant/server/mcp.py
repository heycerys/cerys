"""Minimal MCP (Model Context Protocol) client for the brain.

Configured in config/mcp.toml (owner-only; override with CERYS_MCP_CONFIG). Servers are connected at
startup (deterministic order, fixed tool list so the prompt prefix stays cacheable) and their tools are
registered in the normal tool registry as `mcp__<server>__<tool>`. Stdio servers are the default
(newline-delimited JSON-RPC 2.0, no extra dependency); a remote `url` uses basic JSON-RPC over HTTP(S).

Permissions (per server, or via deny_tools / confirm_tools):
  trust    default: follows [permissions] mode = trust/ask
  allow    always runs without a tap
  confirm  always asks for a confirmation tap
  deny     server/tool is not exposed at all

Nothing is stored or logged from MCP results beyond the normal tool log (which already records the
tool name and a short summary). Server output is passed back to the model wrapped as untrusted data.
"""
from __future__ import annotations

import atexit
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path

from . import net_log

log = logging.getLogger(__name__)

ROOT = Path(__file__).resolve().parent.parent
PROTOCOL_VERSION = "2025-03-26"
DEFAULT_TIMEOUT = 25.0
CALL_TIMEOUT = 120.0
MAX_RESULT_CHARS = 12000


class McpError(RuntimeError):
    """A safe-to-show MCP failure."""


@dataclass
class ServerConfig:
    name: str
    command: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""
    enabled: bool = True
    permission: str = "trust"
    deny_tools: list[str] = field(default_factory=list)
    confirm_tools: list[str] = field(default_factory=list)


def config_path() -> Path:
    env = os.environ.get("CERYS_MCP_CONFIG")
    return Path(env).expanduser() if env else ROOT / "config" / "mcp.toml"


def _home(text: str) -> str:
    """Expand a leading `~` or `~/`, so the config needs no home path (or username) in it."""
    return os.path.expanduser(text) if text == "~" or text.startswith("~/") else text


def load_config(path: Path | None = None) -> dict[str, ServerConfig]:
    path = path or config_path()
    if not path.exists():
        return {}
    try:
        import tomllib
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except Exception as e:  # noqa: BLE001 - a bad config must not stop the brain
        log.warning("MCP config %s couldn't be read: %s", path, type(e).__name__)
        return {}
    servers: dict[str, ServerConfig] = {}
    raw = data.get("servers") or {}
    if not isinstance(raw, dict):
        return {}
    for name, spec in raw.items():
        if not isinstance(spec, dict) or not re.match(r"^[A-Za-z0-9_-]{1,32}$", str(name)):
            log.warning("MCP server %r: bad name, skipped", name)
            continue
        cmd = spec.get("command") or []
        if isinstance(cmd, str):
            cmd = cmd.split()
        if not isinstance(cmd, list):
            cmd = []
        env = spec.get("env") if isinstance(spec.get("env"), dict) else {}
        servers[str(name)] = ServerConfig(
            name=str(name),
            command=[_home(str(x)) for x in cmd],
            env={str(k): ":".join(_home(p) for p in str(v).split(":")) for k, v in env.items()},
            url=str(spec.get("url") or ""),
            enabled=bool(spec.get("enabled", True)),
            permission=str(spec.get("permission") or "trust").strip().lower(),
            deny_tools=[str(x) for x in (spec.get("deny_tools") or [])],
            confirm_tools=[str(x) for x in (spec.get("confirm_tools") or [])],
        )
        if servers[str(name)].permission not in ("trust", "allow", "confirm", "deny"):
            log.warning("MCP server %s: permission is trust, allow, confirm or deny; asking every time until it is one of them", name)
            servers[str(name)].permission = "confirm"
    return servers


class McpClient:
    """One MCP server connection (stdio or HTTP)."""

    def __init__(self, cfg: ServerConfig):
        self.cfg = cfg
        self.proc: subprocess.Popen | None = None
        self._stdin = None
        self._lock = threading.Lock()
        self._pending: dict[int, tuple[threading.Event, dict]] = {}
        self._next_id = 0
        self._dead = False
        self._stderr_tail: list[str] = []
        self._session_id = ""
        self.server_info: dict = {}
        self._http = None

    # -- transport startup -------------------------------------------------
    def start(self) -> None:
        if self.cfg.url:
            self._start_http()
        elif self.cfg.command:
            self._start_stdio()
        else:
            raise McpError(f"server {self.cfg.name!r} has no command or url")
        self._initialize()

    def _start_stdio(self) -> None:
        argv = list(self.cfg.command)
        env = dict(os.environ)
        env.update(self.cfg.env)
        if argv and not shutil.which(argv[0], path=env.get("PATH")):
            raise McpError(f"server {self.cfg.name!r}: {argv[0]} is not installed")
        try:
            self.proc = subprocess.Popen(
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace", bufsize=1, env=env,
                start_new_session=True,
            )
        except OSError as e:
            raise McpError(f"server {self.cfg.name!r} couldn't start ({type(e).__name__})")
        self._stdin = self.proc.stdin
        threading.Thread(target=self._read_stdout, name=f"mcp-{self.cfg.name}-out", daemon=True).start()
        threading.Thread(target=self._read_stderr, name=f"mcp-{self.cfg.name}-err", daemon=True).start()

    def _start_http(self) -> None:
        try:
            import httpx
        except ImportError:
            raise McpError("HTTP MCP servers need httpx installed")
        self._http = httpx.Client(timeout=httpx.Timeout(30, connect=8), trust_env=False,
                                  headers={"Accept": "application/json, text/event-stream",
                                           "MCP-Protocol-Version": PROTOCOL_VERSION})

    def _read_stdout(self) -> None:
        assert self.proc and self.proc.stdout
        try:
            for line in self.proc.stdout:
                line = line.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if isinstance(msg, dict) and "id" in msg:
                    with self._lock:
                        waiter = self._pending.pop(msg["id"], None)
                    if waiter is not None:
                        ev, box = waiter
                        box["msg"] = msg
                        ev.set()
        except Exception:  # noqa: BLE001 - pipe closed
            pass
        finally:
            self._mark_dead("server closed its output")

    def _read_stderr(self) -> None:
        assert self.proc and self.proc.stderr
        try:
            for line in self.proc.stderr:
                self._stderr_tail.append(line.rstrip()[:300])
                del self._stderr_tail[:-20]
        except Exception:  # noqa: BLE001
            pass

    def _mark_dead(self, why: str) -> None:
        self._dead = True
        with self._lock:
            for ev, box in self._pending.values():
                box["error"] = why
                ev.set()
            self._pending.clear()

    # -- JSON-RPC ----------------------------------------------------------
    def _post(self, payload: dict, headers: dict, timeout: float):
        """To a server by address. One that isn't on this computer is a row in the network log."""
        ok = False
        try:
            r = self._http.post(self.cfg.url, json=payload, headers=headers, timeout=timeout)
            ok = r.status_code < 400
            return r
        finally:
            net_log.request(self.cfg.url, "cerys.mcp", len(json.dumps(payload).encode()), ok)

    def _raw_request(self, payload: dict, timeout: float) -> dict:
        if self.proc is not None:
            if self._dead or self.proc.poll() is not None:
                raise McpError(f"server {self.cfg.name!r} is not running")
            assert self._stdin
            try:
                with self._lock:
                    self._stdin.write(json.dumps(payload) + "\n")
                    self._stdin.flush()
                    waiter = self._pending.get(payload["id"])
            except (OSError, ValueError):
                raise McpError(f"server {self.cfg.name!r} closed its input")
            if waiter is None:
                raise McpError(f"server {self.cfg.name!r} is not running")
            ev, box = waiter
            if not ev.wait(timeout):
                with self._lock:
                    self._pending.pop(payload["id"], None)
                raise McpError(f"server {self.cfg.name!r} timed out")
            if "error" in box:
                raise McpError(box["error"])
            return box["msg"]
        if self._http is not None:
            assert self._http is not None
            headers = {}
            if self._session_id:
                headers["Mcp-Session-Id"] = self._session_id
            try:
                r = self._post(payload, headers, timeout)
            except Exception as e:  # noqa: BLE001
                raise McpError(f"server {self.cfg.name!r} unreachable ({type(e).__name__})")
            if r.headers.get("mcp-session-id"):
                self._session_id = r.headers["mcp-session-id"]
            if r.status_code >= 400:
                raise McpError(f"server {self.cfg.name!r} answered {r.status_code}")
            ctype = r.headers.get("content-type", "")
            try:
                if "text/event-stream" in ctype:
                    for line in r.text.splitlines():
                        if line.startswith("data:"):
                            try:
                                msg = json.loads(line[5:].strip())
                            except ValueError:
                                continue
                            if isinstance(msg, dict) and msg.get("id") == payload.get("id"):
                                return msg
                    raise McpError(f"server {self.cfg.name!r} sent no answer")
                return r.json()
            except ValueError:
                raise McpError(f"server {self.cfg.name!r} sent invalid JSON")
        raise McpError(f"server {self.cfg.name!r} is not connected")

    def request(self, method: str, params: dict | None = None, timeout: float = DEFAULT_TIMEOUT) -> dict:
        with self._lock:
            self._next_id += 1
            rid = self._next_id
        payload = {"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}}
        if self.proc is not None:
            ev, box = threading.Event(), {}
            with self._lock:
                self._pending[rid] = (ev, box)
        msg = self._raw_request(payload, timeout)
        if isinstance(msg, dict) and "error" in msg and isinstance(msg["error"], dict):
            err = msg["error"]
            raise McpError(f"MCP error {err.get('code', '')}: {str(err.get('message', 'failed'))[:300]}")
        result = msg.get("result") if isinstance(msg, dict) else None
        return result if isinstance(result, dict) else {}

    def notify(self, method: str, params: dict | None = None) -> None:
        payload = {"jsonrpc": "2.0", "method": method}
        if params:
            payload["params"] = params
        if self.proc is not None:
            try:
                with self._lock:
                    assert self._stdin
                    self._stdin.write(json.dumps(payload) + "\n")
                    self._stdin.flush()
            except (OSError, ValueError):
                raise McpError(f"server {self.cfg.name!r} closed its input")
        elif self._http is not None:
            try:
                headers = {"Mcp-Session-Id": self._session_id} if self._session_id else {}
                self._post(payload, headers, 5)
            except Exception:  # noqa: BLE001
                pass

    def _initialize(self) -> None:
        res = self.request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "cerys", "version": "1.0"},
        })
        self.server_info = res.get("serverInfo") if isinstance(res.get("serverInfo"), dict) else {}
        self.notify("notifications/initialized")

    def list_tools(self) -> list[dict]:
        out: list[dict] = []
        cursor = None
        for _ in range(20):
            res = self.request("tools/list", {"cursor": cursor} if cursor else {})
            tools = res.get("tools")
            if isinstance(tools, list):
                out += [t for t in tools if isinstance(t, dict) and isinstance(t.get("name"), str)]
            cursor = res.get("nextCursor")
            if not cursor:
                break
        return out

    def call_tool(self, name: str, arguments: dict) -> str:
        res = self.request("tools/call", {"name": name, "arguments": arguments or {}}, timeout=CALL_TIMEOUT)
        parts: list[str] = []
        content = res.get("content")
        if isinstance(content, list):
            for item in content:
                if not isinstance(item, dict):
                    parts.append(str(item))
                elif item.get("type") == "text":
                    parts.append(str(item.get("text", "")))
                elif item.get("type") == "image":
                    data = str(item.get("data", ""))
                    parts.append(f"[image {item.get('mimeType', 'image')}, {len(data)} base64 chars]")
                elif item.get("type") == "resource":
                    r = item.get("resource") if isinstance(item.get("resource"), dict) else {}
                    parts.append(str(r.get("text") or r.get("uri") or "[resource]"))
                else:
                    parts.append(json.dumps(item)[:1000])
        elif content is not None:
            parts.append(str(content))
        elif "structuredContent" in res:
            parts.append(json.dumps(res["structuredContent"]))
        text = "\n".join(p for p in parts if p != "")
        if res.get("isError"):
            text = "MCP tool error: " + (text or "failed")
        if len(text) > MAX_RESULT_CHARS:
            text = text[:MAX_RESULT_CHARS] + f"\n... [{len(text) - MAX_RESULT_CHARS} characters cut]"
        return text or "(no output)"

    def close(self) -> None:
        self._dead = True
        try:
            if self._stdin:
                self._stdin.close()
        except Exception:  # noqa: BLE001
            pass
        if self.proc is not None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=3)
            except Exception:  # noqa: BLE001
                try:
                    self.proc.kill()
                except Exception:  # noqa: BLE001
                    pass
        if self._http is not None:
            try:
                self._http.close()
            except Exception:  # noqa: BLE001
                pass


_clients: dict[str, McpClient] = {}
_loaded = False
_lock = threading.Lock()


def _clean_schema(schema) -> dict:
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    out = json.loads(json.dumps(schema))
    out.pop("$schema", None)
    if out.get("type") != "object":
        out["type"] = "object"
    if not isinstance(out.get("properties"), dict):
        out["properties"] = {}
    if "required" in out and not isinstance(out["required"], list):
        out.pop("required", None)
    return out


def _name_part(text: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_]", "_", str(text))
    return cleaned.strip("_") or "x"


def _tool_name(server: str, tool: str) -> str:
    name = f"mcp__{_name_part(server)}__{_name_part(tool)}"
    if len(name) <= 60:
        return name
    digest = hashlib.sha1(name.encode()).hexdigest()[:8]
    return name[:51] + "_" + digest


def load_tools() -> list[dict]:
    """Connect every enabled configured MCP server and return tool specs (deterministic order)."""
    global _loaded
    with _lock:
        if _loaded:
            return []
        _loaded = True
    specs: list[dict] = []
    cfg_map = load_config()
    for name in sorted(cfg_map):
        cfg = cfg_map[name]
        if not cfg.enabled or cfg.permission == "deny":
            continue
        client = McpClient(cfg)
        try:
            client.start()
            tools = client.list_tools()
        except Exception as e:  # noqa: BLE001 - one bad server shouldn't break the brain
            log.warning("MCP server %s unavailable: %s", name, str(e)[:200])
            client.close()
            continue
        _clients[name] = client
        deny = set(cfg.deny_tools)
        confirm = set(cfg.confirm_tools)
        for t in tools:
            tname = t.get("name")
            if not isinstance(tname, str) or tname in deny:
                continue
            perm = cfg.permission
            if tname in confirm:
                perm = "confirm"
            specs.append({
                "server": name,
                "tool": tname,
                "name": _tool_name(name, tname),
                "description": str(t.get("description") or f"{tname} (from {name})")[:1000],
                "input_schema": _clean_schema(t.get("inputSchema") or t.get("input_schema")),
                "permission": perm,
                "client": client,
            })
    if _clients:
        log.info("MCP: %d server(s), %d tool(s)", len(_clients), len(specs))
    return specs


def clients() -> dict[str, McpClient]:
    return dict(_clients)


def shutdown() -> None:
    for client in list(_clients.values()):
        try:
            client.close()
        except Exception:  # noqa: BLE001
            pass
    _clients.clear()


atexit.register(shutdown)
