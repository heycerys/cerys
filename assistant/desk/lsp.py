"""Lazy LSP client for the desk: code intelligence + post-edit diagnostics.

No language server starts at import or startup. A server is spawned only when the `lsp` tool asks for
a query; configured in the desk config (`lsp` map in ~/.config/cerys/desk/config.json) or a
small built-in candidate list checked with shutil.which at call time. Stdio JSON-RPC 2.0 with
Content-Length framing, one daemon reader thread per running server, short request timeouts, capped
results/stderr, idle shutdown (no background timer), and process-group cleanup on session close/exit.
Edits only get post-edit diagnostics when a server for that language is already running (max ~1 s,
never blocks or breaks the edit, never starts a server).
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
import time
import urllib.parse
from pathlib import Path

import config

INIT_TIMEOUT_S = 8.0
REQUEST_TIMEOUT_S = 5.0
DIAGNOSTIC_TIMEOUT_S = 2.5
AUTO_DIAGNOSTICS_TIMEOUT_S = 1.0
SHUTDOWN_TIMEOUT_S = 0.4
IDLE_SHUTDOWN_S = 900.0
MAX_DOCUMENT_BYTES = 2 * 1024 * 1024
MAX_MESSAGE_BYTES = 8 * 1024 * 1024
MAX_STDERR_LINES = 20
MAX_RESULTS = 60
MAX_SYMBOLS = 200
MAX_TEXT_CHARS = 3000
MAX_AUTO_DIAG_CHARS = 1200
AUTO_DIAGNOSTICS = True

DEFAULT_ROOT_MARKERS = (".git", "pyproject.toml", "setup.py", "setup.cfg", "requirements.txt",
                        "package.json", "Cargo.toml", "go.mod", "Makefile", "CMakeLists.txt")

SUFFIX_LANGUAGE = {
    ".py": "python", ".pyi": "python",
    ".rs": "rust",
    ".ts": "typescript", ".tsx": "typescript", ".mts": "typescript", ".cts": "typescript",
    ".js": "javascript", ".jsx": "javascript", ".mjs": "javascript", ".cjs": "javascript",
    ".go": "go",
    ".c": "c", ".h": "c",
    ".cc": "cpp", ".cpp": "cpp", ".cxx": "cpp", ".hpp": "cpp", ".hh": "cpp",
    ".java": "java",
    ".lua": "lua",
    ".rb": "ruby",
    ".sh": "shellscript", ".bash": "shellscript",
}

DEFAULT_SERVERS = {
    "python": [["pyright-langserver", "--stdio"], ["pylsp"], ["basedpyright-langserver", "--stdio"]],
    "rust": [["rust-analyzer"]],
    "typescript": [["typescript-language-server", "--stdio"]],
    "javascript": [["typescript-language-server", "--stdio"]],
    "go": [["gopls"]],
    "c": [["clangd"]],
    "cpp": [["clangd"]],
    "java": [["jdtls"]],
    "lua": [["lua-language-server"]],
    "ruby": [["solargraph", "stdio"]],
    "shellscript": [["bash-language-server", "start"]],
}

SYMBOL_KINDS = {
    1: "File", 2: "Module", 3: "Namespace", 4: "Package", 5: "Class", 6: "Method",
    7: "Property", 8: "Field", 9: "Constructor", 10: "Enum", 11: "Interface", 12: "Function",
    13: "Variable", 14: "Constant", 15: "String", 16: "Number", 17: "Boolean", 18: "Array",
    19: "Object", 20: "Key", 21: "Null", 22: "EnumMember", 23: "Struct", 24: "Event",
    25: "Operator", 26: "TypeParameter",
}
SEVERITY = {1: "Error", 2: "Warning", 3: "Info", 4: "Hint"}
ACTIONS = ("definition", "references", "hover", "symbols", "workspace_symbols",
           "implementations", "call_hierarchy", "diagnostics")


class LspError(RuntimeError):
    """A safe-to-show LSP failure."""


# ---------------------------------------------------------------------------
# Config / server resolution
# ---------------------------------------------------------------------------

def _parse_command(spec) -> list[str] | None:
    if isinstance(spec, str):
        argv = shlex.split(spec)
    elif isinstance(spec, list):
        argv = [str(x) for x in spec]
    elif isinstance(spec, dict):
        if spec.get("enabled") is False:
            return None
        cmd = spec.get("command")
        args = spec.get("args") or []
        if isinstance(cmd, str):
            argv = shlex.split(cmd) + [str(a) for a in args]
        elif isinstance(cmd, list):
            argv = [str(x) for x in cmd] + [str(a) for a in args]
        else:
            return None
    else:
        return None
    argv = [str(x) for x in argv if str(x)]
    return argv or None


def _configured(cfg: dict) -> dict[str, object]:
    raw = cfg.get("lsp") if isinstance(cfg, dict) else {}
    if not isinstance(raw, dict):
        return {}
    out = {}
    for key, spec in raw.items():
        if isinstance(key, str) and re.match(r"^[A-Za-z0-9_+#.-]{1,40}$", key):
            out[key.lower()] = spec
    return out


def _which(exe: str) -> str | None:
    return shutil.which(str(exe))


def _spec_opts(spec) -> dict:
    return spec if isinstance(spec, dict) else {}


def resolve_server(language: str, cfg: dict) -> tuple[list[str], dict]:
    lang = str(language or "").strip().lower()
    if not lang:
        raise LspError("no language given and the file extension is unknown")
    entries = _configured(cfg)
    if lang in entries:
        spec = entries[lang]
        if isinstance(spec, dict) and spec.get("enabled") is False:
            raise LspError(f"language server for {lang} is disabled in config")
        argv = _parse_command(spec)
        if not argv:
            raise LspError(f"lsp config for {lang} has no valid command")
        if not _which(argv[0]):
            raise LspError(f"language server {argv[0]!r} for {lang} is not installed")
        return argv, _spec_opts(spec)
    for cand in DEFAULT_SERVERS.get(lang, []):
        if _which(cand[0]):
            return list(cand), {}
    tried = ", ".join(c[0] for c in DEFAULT_SERVERS.get(lang, [])) or "none"
    raise LspError(f"no language server configured or installed for {lang} (looked for: {tried}); "
                   f"set config.json lsp.{lang}.command")


def language_for_path(path: Path) -> str:
    return SUFFIX_LANGUAGE.get(Path(path).suffix.lower(), "")


def _root_markers(spec: dict) -> list[str]:
    markers = spec.get("root_markers") if isinstance(spec, dict) else None
    if isinstance(markers, list) and markers:
        return [str(m) for m in markers if str(m)]
    return list(DEFAULT_ROOT_MARKERS)


def _find_root(start: Path, project_root: Path, markers: list[str]) -> Path:
    start = Path(start).resolve()
    project_root = Path(project_root).resolve()
    try:
        inside = start == project_root or project_root in start.parents
    except ValueError:
        inside = False
    if not inside:
        return project_root
    cur = start
    while True:
        for m in markers:
            if (cur / m).exists():
                return cur
        if cur == project_root or cur.parent == cur:
            return project_root
        cur = cur.parent


# ---------------------------------------------------------------------------
# Position helpers (tool: 1-based line / 1-based character; LSP: 0-based / UTF-16)
# ---------------------------------------------------------------------------

def to_lsp_position(text: str, line: int, character: int) -> dict:
    try:
        line = int(line)
        character = int(character)
    except (TypeError, ValueError):
        raise LspError("line and character must be numbers")
    if line <= 0:
        raise LspError("line is 1-based and must be >= 1")
    if character <= 0:
        character = 1
    lines = text.split("\n")
    if line > len(lines):
        raise LspError(f"line {line} is outside the file ({len(lines)} lines)")
    src = lines[line - 1].rstrip("\r")
    chars = list(src)
    idx = min(len(chars), character - 1)
    prefix = "".join(chars[:idx])
    units = len(prefix.encode("utf-16-le")) // 2
    return {"line": line - 1, "character": units}


def from_lsp_position(text: str | None, line0: int, char0: int) -> tuple[int, int]:
    """LSP 0-based line / UTF-16 code units → 1-based line / Unicode character column."""
    try:
        line0 = max(0, int(line0))
        char0 = max(0, int(char0))
    except (TypeError, ValueError):
        return 1, 1
    col = char0 + 1
    if text:
        lines = text.split("\n")
        if 0 <= line0 < len(lines):
            src = lines[line0].rstrip("\r")
            units = 0
            idx = len(src)
            for i, ch in enumerate(src):
                if units >= char0:
                    idx = i
                    break
                units += 2 if ord(ch) > 0xFFFF else 1
            col = idx + 1
    return line0 + 1, col


def _pos_of_range(text: str | None, rng) -> tuple[int, int]:
    if not isinstance(rng, dict):
        return 1, 1
    start = rng.get("start") if isinstance(rng.get("start"), dict) else {}
    return from_lsp_position(text, start.get("line", 0), start.get("character", 0))


# ---------------------------------------------------------------------------
# JSON-RPC stdio client
# ---------------------------------------------------------------------------

class LspClient:
    def __init__(self, root: Path, language: str, argv: list[str], spec: dict):
        self.root = Path(root)
        self.language = language
        self.argv = list(argv)
        self.spec = spec
        self.proc: subprocess.Popen | None = None
        self.server_capabilities: dict = {}
        self.server_info: dict = {}
        self.last_used = time.monotonic()
        self._dead = True
        self._stdin = None
        self._write_lock = threading.Lock()
        self._lock = threading.Lock()
        self._cond = threading.Condition()
        self._pending: dict[int, tuple[threading.Event, dict]] = {}
        self._next_id = 0
        self._docs: dict[str, int] = {}
        self._doc_state: dict[str, tuple[int, int]] = {}
        self._diags: dict[str, list] = {}
        self._diag_ver: dict[str, int] = {}
        self._stderr_tail: list[str] = []
        self._reader: threading.Thread | None = None
        self._err_reader: threading.Thread | None = None
        self._init_timeout = _num(spec.get("initialize_timeout_s"), INIT_TIMEOUT_S, 0.2, 60.0)
        self._req_timeout = _num(spec.get("request_timeout_s"), REQUEST_TIMEOUT_S, 0.05, 120.0)
        self._diag_timeout = _num(spec.get("diagnostic_timeout_s"), DIAGNOSTIC_TIMEOUT_S, 0.1, 30.0)
        self.root_markers = _root_markers(spec)

    # -- process lifecycle -------------------------------------------------
    def start(self) -> None:
        if not _which(self.argv[0]):
            raise LspError(f"language server {self.argv[0]!r} is not installed")
        try:
            import confined                                # a language server runs what the project brings (plugins, build scripts)
            self.proc = confined.popen(
                self.argv, self.root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                start_new_session=True, close_fds=True,
            )
        except (OSError, RuntimeError) as e:
            raise LspError(f"couldn't start language server {self.argv[0]!r} ({type(e).__name__})") from e
        self._stdin = self.proc.stdin
        self._dead = False
        self._reader = threading.Thread(target=self._read_loop, name=f"lsp-{self.language}-out", daemon=True)
        self._err_reader = threading.Thread(target=self._err_loop, name=f"lsp-{self.language}-err", daemon=True)
        self._reader.start()
        self._err_reader.start()
        try:
            res = self.request("initialize", {
                "processId": os.getpid(),
                "rootUri": self.root.as_uri(),
                "rootPath": str(self.root),
                "capabilities": {
                    "textDocument": {
                        "synchronization": {"didSave": True, "willSave": False},
                        "definition": {}, "references": {}, "hover": {"contentFormat": ["markdown", "plaintext"]},
                        "documentSymbol": {"hierarchicalDocumentSymbolSupport": True},
                        "implementation": {}, "callHierarchy": {}, "diagnostic": {},
                    },
                    "workspace": {"workspaceFolders": True, "symbol": {}, "configuration": True},
                },
                "workspaceFolders": [{"uri": self.root.as_uri(), "name": self.root.name or "root"}],
                "clientInfo": {"name": "cerys-desk", "version": "1.0"},
            }, timeout=self._init_timeout)
            self.server_capabilities = res.get("capabilities") if isinstance(res, dict) else {}
            self.server_info = res.get("serverInfo") if isinstance(res, dict) and isinstance(res.get("serverInfo"), dict) else {}
            self.notify("initialized", {})
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        proc, self.proc = self.proc, None
        self._dead = True
        with self._lock:
            for ev, box in self._pending.values():
                box["error"] = LspError("language server closed")
                ev.set()
            self._pending.clear()
        with self._cond:
            self._cond.notify_all()
        if proc is None:
            return
        try:
            if proc.poll() is None:
                try:
                    self._send({"jsonrpc": "2.0", "id": self._next_id + 1, "method": "shutdown", "params": {}})
                    time.sleep(0.01)
                except Exception:
                    pass
                try:
                    self._send({"jsonrpc": "2.0", "method": "exit", "params": {}})
                except Exception:
                    pass
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            if proc.poll() is None:
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except OSError:
                    try:
                        proc.terminate()
                    except OSError:
                        pass
                try:
                    proc.wait(timeout=SHUTDOWN_TIMEOUT_S)
                except subprocess.TimeoutExpired:
                    try:
                        os.killpg(proc.pid, signal.SIGKILL)
                    except OSError:
                        try:
                            proc.kill()
                        except OSError:
                            pass
                    try:
                        proc.wait(timeout=0.5)
                    except Exception:
                        pass
            for th in (self._reader, self._err_reader):
                if th is not None and th.is_alive() and th is not threading.current_thread():
                    th.join(timeout=0.6)
            try:
                if proc.stdout:
                    proc.stdout.close()
                if proc.stderr:
                    proc.stderr.close()
            except Exception:
                pass
        except Exception:
            pass

    def alive(self) -> bool:
        return (not self._dead) and self.proc is not None and self.proc.poll() is None

    # -- transport ---------------------------------------------------------
    def _send(self, payload: dict) -> None:
        body = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        head = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
        with self._write_lock:
            if self._stdin is None:
                raise LspError("language server is not running")
            try:
                self._stdin.write(head + body)
                self._stdin.flush()
            except (OSError, ValueError) as e:
                self._dead = True
                raise LspError("language server closed its input") from e

    def notify(self, method: str, params: dict | None = None) -> None:
        self._send({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def request(self, method: str, params: dict | None = None, timeout: float | None = None):
        if self._dead or self.proc is None:
            raise LspError("language server is not running")
        timeout = self._req_timeout if timeout is None else timeout
        with self._lock:
            self._next_id += 1
            rid = self._next_id
            ev, box = threading.Event(), {}
            self._pending[rid] = (ev, box)
        try:
            self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params or {}})
        except Exception:
            with self._lock:
                self._pending.pop(rid, None)
            raise
        if not ev.wait(max(0.05, timeout)):
            with self._lock:
                self._pending.pop(rid, None)
            raise LspError(f"{method} timed out after {timeout:g}s")
        if "error" in box:
            raise box["error"]
        msg = box.get("msg") or {}
        err = msg.get("error") if isinstance(msg, dict) else None
        if isinstance(err, dict):
            raise LspError(f"LSP error {err.get('code', '')}: {str(err.get('message', 'failed'))[:300]}")
        return msg.get("result") if isinstance(msg, dict) else None

    def _read_exact(self, stream, n: int) -> bytes:
        chunks = []
        left = n
        while left > 0:
            chunk = stream.read(left)
            if not chunk:
                raise EOFError
            chunks.append(chunk)
            left -= len(chunk)
        return b"".join(chunks)

    def _read_loop(self) -> None:
        stream = self.proc.stdout if self.proc else None
        try:
            while stream is not None:
                content_length = None
                while True:
                    line = stream.readline()
                    if not line:
                        return
                    if line in (b"\r\n", b"\n"):
                        break
                    key, _, value = line.partition(b":")
                    if key.strip().lower() == b"content-length":
                        try:
                            content_length = int(value.strip())
                        except ValueError:
                            content_length = None
                if content_length is None or content_length <= 0 or content_length > MAX_MESSAGE_BYTES:
                    continue
                body = self._read_exact(stream, content_length)
                try:
                    msg = json.loads(body.decode("utf-8", "replace"))
                except ValueError:
                    continue
                if isinstance(msg, dict):
                    self._dispatch(msg)
        except Exception:
            pass
        finally:
            self._dead = True
            with self._cond:
                self._cond.notify_all()
            with self._lock:
                for ev, box in self._pending.values():
                    box["error"] = LspError("language server closed the connection")
                    ev.set()
                self._pending.clear()

    def _err_loop(self) -> None:
        stream = self.proc.stderr if self.proc else None
        try:
            while stream is not None:
                line = stream.readline()
                if not line:
                    return
                self._stderr_tail.append(line.decode("utf-8", "replace").rstrip()[:300])
                del self._stderr_tail[:-MAX_STDERR_LINES]
        except Exception:
            pass

    def _dispatch(self, msg: dict) -> None:
        if "id" in msg and ("result" in msg or "error" in msg) and "method" not in msg:
            with self._lock:
                waiter = self._pending.pop(msg["id"], None)
            if waiter is not None:
                ev, box = waiter
                box["msg"] = msg
                ev.set()
            return
        method = msg.get("method")
        if not isinstance(method, str):
            return
        if "id" in msg:
            # Server -> client request: answer something neutral so it never hangs.
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            if method == "workspace/configuration":
                items = params.get("items") if isinstance(params.get("items"), list) else []
                result = [None for _ in items]
            elif method == "workspace/workspaceFolders":
                result = [{"uri": self.root.as_uri(), "name": self.root.name or "root"}]
            else:
                result = None
            try:
                self._send({"jsonrpc": "2.0", "id": msg["id"], "result": result})
            except Exception:
                pass
            return
        if method == "textDocument/publishDiagnostics":
            params = msg.get("params") if isinstance(msg.get("params"), dict) else {}
            uri = str(params.get("uri") or "")
            if uri:
                with self._cond:
                    self._diags[uri] = params.get("diagnostics") if isinstance(params.get("diagnostics"), list) else []
                    self._diag_ver[uri] = self._diag_ver.get(uri, 0) + 1
                    self._cond.notify_all()

    # -- document sync -----------------------------------------------------
    def _document_text(self, path: Path) -> str:
        try:
            size = path.stat().st_size
        except OSError as e:
            raise LspError(f"cannot read file: {e}") from e
        if size > MAX_DOCUMENT_BYTES:
            raise LspError(f"file is too large for LSP ({size / (1024 * 1024):.1f} MB > "
                           f"{MAX_DOCUMENT_BYTES // (1024 * 1024)} MB)")
        try:
            return path.read_text(encoding="utf-8", errors="replace")
        except OSError as e:
            raise LspError(f"cannot read file: {e}") from e

    def language_id(self, path: Path) -> str:
        return self.language if self.language != "typescript" or path.suffix.lower() != ".tsx" else "typescriptreact"

    def sync(self, path: Path, *, force: bool = False) -> tuple[str, str]:
        path = Path(path)
        uri = path.as_uri()
        text = self._document_text(path)
        try:
            st = path.stat()
            state = (st.st_mtime_ns, st.st_size)
        except OSError:
            state = (0, len(text))
        version = self._docs.get(uri)
        if version is None:
            self.notify("textDocument/didOpen", {
                "textDocument": {"uri": uri, "languageId": self.language_id(path),
                                 "version": 1, "text": text},
            })
            self._docs[uri] = 1
            self._doc_state[uri] = state
        elif force or self._doc_state.get(uri) != state:
            version += 1
            self.notify("textDocument/didChange", {
                "textDocument": {"uri": uri, "version": version},
                "contentChanges": [{"text": text}],
            })
            self._docs[uri] = version
            self._doc_state[uri] = state
        return uri, text

    def diagnostics_for(self, path: Path, timeout: float, *, force: bool = True,
                        require_fresh: bool = True) -> tuple[list | None, bool]:
        path = Path(path)
        uri = path.as_uri()
        with self._cond:
            before = self._diag_ver.get(uri, 0)
        self.sync(path, force=force)
        deadline = time.monotonic() + max(0.05, timeout)
        with self._cond:
            while self._diag_ver.get(uri, 0) <= before and not self._dead:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    break
                self._cond.wait(rem)
            if self._diag_ver.get(uri, 0) > before:
                return list(self._diags.get(uri) or []), True
            if not require_fresh and uri in self._diags:
                return list(self._diags.get(uri) or []), False
            return None, False


def _num(value, default: float, lo: float, hi: float) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


# ---------------------------------------------------------------------------
# Client registry (lazy, bounded, cleaned up on close/exit)
# ---------------------------------------------------------------------------

_CLIENTS: dict[tuple, LspClient] = {}
_LOCK = threading.RLock()


def _idle_seconds(cfg: dict | None = None) -> float:
    cfg = cfg if isinstance(cfg, dict) else {}
    return _num(cfg.get("lsp_idle_s"), IDLE_SHUTDOWN_S, 0.0, 86400.0)


def prune_idle(max_age_s: float | None = None, cfg: dict | None = None) -> int:
    if max_age_s is None:
        max_age_s = _idle_seconds(config.load() if cfg is None else cfg)
    now = time.monotonic()
    closed = 0
    with _LOCK:
        for key, client in list(_CLIENTS.items()):
            if not client.alive() or now - client.last_used > max_age_s:
                _CLIENTS.pop(key, None)
                client.close()
                closed += 1
    return closed


def _get_client(root: Path, language: str, argv: list[str], spec: dict) -> LspClient:
    key = (str(Path(root).resolve()), language, tuple(argv))
    with _LOCK:
        existing = _CLIENTS.get(key)
        if existing is not None and existing.alive():
            existing.last_used = time.monotonic()
            return existing
        if existing is not None:
            _CLIENTS.pop(key, None)
            existing.close()
        client = LspClient(root, language, argv, spec)
        client.start()
        _CLIENTS[key] = client
        return client


def shutdown() -> None:
    with _LOCK:
        clients = list(_CLIENTS.values())
        _CLIENTS.clear()
    for client in clients:
        try:
            client.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Result formatting
# ---------------------------------------------------------------------------

def _uri_to_path(uri: str) -> Path | None:
    if not isinstance(uri, str) or not uri:
        return None
    if uri.startswith("file:"):
        parsed = urllib.parse.urlparse(uri)
        path = urllib.parse.unquote(parsed.path)
        if parsed.netloc and parsed.netloc not in ("", "localhost"):
            path = f"//{parsed.netloc}{path}"
        return Path(path)
    if uri.startswith("/") or re.match(r"^[A-Za-z]:[\\/]", uri):
        return Path(uri)
    return None


def _display_path(path: Path | None, base: Path) -> str:
    if path is None:
        return "?"
    try:
        resolved = Path(path).resolve()
        base = Path(base).resolve()
        if resolved == base or base in resolved.parents:
            return str(resolved.relative_to(base))
        return str(path)
    except (OSError, ValueError):
        return str(path)


class _TextCache:
    def __init__(self):
        self._d: dict[Path, str | None] = {}

    def get(self, path: Path | None) -> str | None:
        if path is None:
            return None
        if path in self._d:
            return self._d[path]
        try:
            if path.stat().st_size > MAX_DOCUMENT_BYTES:
                text = None
            else:
                text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = None
        self._d[path] = text
        return text


def _format_location(item: dict, base: Path, cache: _TextCache) -> str | None:
    if not isinstance(item, dict):
        return None
    path = _uri_to_path(str(item.get("uri") or item.get("targetUri") or ""))
    rng = item.get("range")
    if rng is None:
        rng = item.get("targetSelectionRange") or item.get("targetRange")
    line, col = _pos_of_range(cache.get(path), rng)
    return f"  {_display_path(path, base)}:{line}:{col}"


def _fmt_locations(result, base: Path, cache: _TextCache, header: str, none_msg: str) -> str:
    items = result if isinstance(result, list) else ([result] if isinstance(result, dict) else [])
    lines = []
    seen = set()
    for item in items:
        line = _format_location(item, base, cache)
        if line and line not in seen:
            seen.add(line)
            lines.append(line)
        if len(lines) >= MAX_RESULTS:
            break
    if not lines:
        return none_msg
    out = header + f" ({len(lines)}):\n" + "\n".join(lines)
    if len(items) > len(lines):
        out += f"\n  ...and {len(items) - len(lines)} more"
    return out[:MAX_TEXT_CHARS]


def _hover_text(contents) -> str:
    if isinstance(contents, str):
        return contents
    if isinstance(contents, dict):
        if isinstance(contents.get("value"), str):
            return contents["value"]
        if isinstance(contents.get("contents"), (str, dict, list)):
            return _hover_text(contents["contents"])
        return ""
    if isinstance(contents, list):
        parts = [_hover_text(x) for x in contents]
        return "\n".join(p for p in parts if p)
    return str(contents or "")


def _format_symbols(result, base: Path, cache: _TextCache, display_path: Path | None,
                    header: str, hierarchical: bool) -> str:
    lines: list[str] = []

    def add_symbol(sym: dict, indent: int, path: Path | None):
        if len(lines) >= MAX_SYMBOLS:
            return
        name = str(sym.get("name") or "?")
        kind = SYMBOL_KINDS.get(int(sym.get("kind") or 0), "Symbol") if str(sym.get("kind") or "").isdigit() else "Symbol"
        if isinstance(sym.get("location"), dict):
            loc = sym["location"]
            path = _uri_to_path(str(loc.get("uri") or ""))
            rng = loc.get("range")
        else:
            rng = sym.get("selectionRange") or sym.get("range")
        text = cache.get(path)
        line, col = _pos_of_range(text, rng)
        shown = _display_path(path, base) if path is not None else _display_path(display_path, base)
        container = f" ({sym.get('containerName')})" if sym.get("containerName") and not hierarchical else ""
        lines.append(f"{'  ' * (indent + 1)}{shown}:{line}:{col} {kind} {name}{container}")
        children = sym.get("children") if hierarchical else None
        if isinstance(children, list):
            for child in children:
                if isinstance(child, dict):
                    add_symbol(child, indent + 1, path)

    items = result if isinstance(result, list) else []
    for item in items:
        if isinstance(item, dict):
            add_symbol(item, 0, display_path)
    if not lines:
        return "No symbols found."
    out = header + f" ({len(lines)}):\n" + "\n".join(lines)
    if len(items) > len(lines):
        out += f"\n  ...more symbols omitted"
    return out[:MAX_TEXT_CHARS]


def _format_diagnostics(diags: list, base: Path, path: Path | None = None) -> str:
    if not diags:
        return "No diagnostics (0 issues)."
    cache = _TextCache()
    rows = []
    for d in diags:
        if not isinstance(d, dict):
            continue
        rng = d.get("range") if isinstance(d.get("range"), dict) else {}
        start = rng.get("start") if isinstance(rng.get("start"), dict) else {}
        line, col = from_lsp_position(cache.get(path) if path else None,
                                      start.get("line", 0), start.get("character", 0))
        sev = SEVERITY.get(int(d.get("severity") or 1), "Error")
        code = d.get("code")
        code_txt = f" [{code}]" if code not in (None, "") else ""
        source = d.get("source")
        src = f" ({source})" if source else ""
        msg = " ".join(str(d.get("message") or "").split())[:500]
        rows.append((line, col, f"  {line}:{col} {sev}{code_txt}: {msg}{src}"))
    rows.sort(key=lambda r: (r[0], r[1]))
    out_lines = [r[2] for r in rows[:MAX_RESULTS]]
    out = f"LSP diagnostics ({len(rows)}):\n" + "\n".join(out_lines)
    if len(rows) > len(out_lines):
        out += f"\n  ...and {len(rows) - len(out_lines)} more"
    return out[:MAX_TEXT_CHARS]


# ---------------------------------------------------------------------------
# One tool action
# ---------------------------------------------------------------------------

def _redact(text: str) -> str:
    try:
        from safety import redact
        return redact(text)
    except Exception:
        return text


def run_action(action: str, path: Path | None = None, *, line: int = 0, character: int = 0,
               query: str = "", language: str = "", direction: str = "incoming",
               project_root: Path | None = None) -> str:
    try:
        return _run_action(action, path, line=line, character=character, query=query,
                           language=language, direction=direction, project_root=project_root)
    except LspError as e:
        return "Error: " + _redact(str(e))
    except Exception as e:
        return "Error: LSP failed (" + _redact(type(e).__name__ + ": " + str(e)[:300]) + ")"


def _run_action(action, path, *, line, character, query, language, direction, project_root) -> str:
    act = str(action or "").strip().lower()
    if act not in ACTIONS:
        return f"Error: unknown lsp action {action!r}; use one of {', '.join(ACTIONS)}"
    base = Path(project_root or Path.cwd()).resolve()
    cfg = config.load()
    prune_idle(cfg=cfg)
    lang = str(language or "").strip().lower()
    root = base
    if path is not None:
        path = Path(path).resolve()
        if path.is_dir():
            if act != "workspace_symbols":
                return "Error: path must be a file for lsp " + act
            root = path
        else:
            lang = lang or language_for_path(path)
            if not lang:
                return (f"Error: don't know the language for {path.name}; pass language= "
                        "(e.g. python) or configure lsp in config.json")
    elif act != "workspace_symbols":
        return f"Error: path is required for lsp {act}"
    if act == "workspace_symbols" and not lang:
        entries = _configured(cfg)
        if len(entries) == 1:
            lang = next(iter(entries))
        else:
            return "Error: pass path= or language= for workspace_symbols"
    argv, spec = resolve_server(lang, cfg)
    if path is not None and path.is_file():
        root = _find_root(path.parent, base, _root_markers(spec))
    client = _get_client(root, lang, argv, spec)
    client.last_used = time.monotonic()
    cache = _TextCache()

    if act == "workspace_symbols":
        res = client.request("workspace/symbol", {"query": str(query or "")})
        items = res if isinstance(res, list) else []
        lines = []
        for item in items:
            if not isinstance(item, dict):
                continue
            loc = item.get("location") if isinstance(item.get("location"), dict) else {}
            p = _uri_to_path(str(loc.get("uri") or ""))
            got_line, got_col = _pos_of_range(cache.get(p), loc.get("range"))
            kind = SYMBOL_KINDS.get(int(item.get("kind") or 0), "Symbol") if str(item.get("kind") or "").isdigit() else "Symbol"
            container = f" ({item.get('containerName')})" if item.get("containerName") else ""
            lines.append(f"  {_display_path(p, base)}:{got_line}:{got_col} {kind} "
                         f"{item.get('name', '?')}{container}")
            if len(lines) >= MAX_RESULTS:
                break
        if not lines:
            return f"No workspace symbols found for {query!r}."
        out = f"Workspace symbols for {query!r} ({len(lines)}):\n" + "\n".join(lines)
        if len(items) > len(lines):
            out += f"\n  ...and {len(items) - len(lines)} more"
        return out[:MAX_TEXT_CHARS]

    if not path.exists():
        return f"Error: File not found: {path}"
    if not path.is_file():
        return f"Error: Not a file: {path}"

    if act == "diagnostics":
        diags, fresh = client.diagnostics_for(path, client._diag_timeout, force=True, require_fresh=False)
        if diags is None:
            return (f"No diagnostics reported within {client._diag_timeout:g}s "
                    f"(the server may not publish diagnostics for this file).")
        out = _format_diagnostics(diags, base, path)
        if not fresh:
            out += "\n  (last diagnostics the server reported for this file)"
        return out

    if act == "symbols":
        uri, _text = client.sync(path)
        res = client.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}})
        return _format_symbols(res, base, cache, path, f"Symbols in {_display_path(path, base)}",
                               hierarchical=True)

    text = path.read_text(encoding="utf-8", errors="replace")
    pos = to_lsp_position(text, line, character)
    uri, _ = client.sync(path)
    where = f"{_display_path(path, base)}:{int(line)}:{max(1, int(character or 1))}"
    td = {"uri": uri}
    if act == "definition":
        res = client.request("textDocument/definition", {"textDocument": td, "position": pos})
        return _fmt_locations(res, base, cache, f"Definition at {where}", f"No definition found at {where}.")
    if act == "references":
        res = client.request("textDocument/references", {
            "textDocument": td, "position": pos, "context": {"includeDeclaration": True}})
        return _fmt_locations(res, base, cache, f"References at {where}", f"No references found at {where}.")
    if act == "implementations":
        res = client.request("textDocument/implementation", {"textDocument": td, "position": pos})
        return _fmt_locations(res, base, cache, f"Implementations at {where}",
                              f"No implementations found at {where}.")
    if act == "hover":
        res = client.request("textDocument/hover", {"textDocument": td, "position": pos})
        txt = _hover_text(res.get("contents") if isinstance(res, dict) else res).strip()
        if not txt:
            return f"No hover information at {where}."
        txt = re.sub(r"\n{3,}", "\n\n", txt)[:MAX_TEXT_CHARS]
        out = f"Hover at {where}:\n{txt}"
        if len(_hover_text(res.get("contents") if isinstance(res, dict) else res)) > MAX_TEXT_CHARS:
            out += "\n[...truncated]"
        return out
    if act == "call_hierarchy":
        dirn = str(direction or "incoming").strip().lower()
        if dirn not in ("incoming", "outgoing"):
            return "Error: direction must be 'incoming' or 'outgoing'"
        prepared = client.request("textDocument/prepareCallHierarchy", {"textDocument": td, "position": pos})
        items = prepared if isinstance(prepared, list) else []
        item = next((x for x in items if isinstance(x, dict)), None)
        if item is None:
            return f"No call hierarchy item at {where}."
        method = "callHierarchy/incomingCalls" if dirn == "incoming" else "callHierarchy/outgoingCalls"
        res = client.request(method, {"item": item})
        calls = res if isinstance(res, list) else []
        lines = []
        for call in calls:
            if not isinstance(call, dict):
                continue
            target = call.get("from") if dirn == "incoming" else call.get("to")
            if not isinstance(target, dict):
                continue
            p = _uri_to_path(str(target.get("uri") or ""))
            rng = target.get("selectionRange") or target.get("range")
            got_line, got_col = _pos_of_range(cache.get(p), rng)
            name = str(target.get("name") or "?")
            kind = SYMBOL_KINDS.get(int(target.get("kind") or 0), "Symbol") if str(target.get("kind") or "").isdigit() else "Symbol"
            n_ranges = len(call.get("fromRanges") or [])
            lines.append(f"  {_display_path(p, base)}:{got_line}:{got_col} {kind} {name}"
                         f" ({n_ranges} call site{'s' if n_ranges != 1 else ''})")
            if len(lines) >= MAX_RESULTS:
                break
        label = "Callers of" if dirn == "incoming" else "Callees of"
        if not lines:
            return f"No {dirn} calls found for {item.get('name', '?')} at {where}."
        out = f"{label} {item.get('name', '?')} at {where} ({len(lines)}):\n" + "\n".join(lines)
        if len(calls) > len(lines):
            out += f"\n  ...and {len(calls) - len(lines)} more"
        return out[:MAX_TEXT_CHARS]
    return f"Error: unknown lsp action {action!r}"


# ---------------------------------------------------------------------------
# Post-edit diagnostics (only for already-running servers; short timeout; never fatal)
# ---------------------------------------------------------------------------

def post_edit_diagnostics(path: Path, result: str, project_root: Path | None = None) -> str:
    if not AUTO_DIAGNOSTICS or not _CLIENTS:
        return result
    with _LOCK:
        if not _CLIENTS:
            return result
    try:
        cfg = config.load()
        if cfg.get("lsp_auto_diagnostics", True) is False:
            return result
        path = Path(path).resolve()
        base = Path(project_root or Path.cwd()).resolve()
        lang = language_for_path(path)
        if not lang:
            return result
        candidates = []
        with _LOCK:
            clients = list(_CLIENTS.values())
        for client in clients:
            if client.language != lang or not client.alive():
                continue
            root = _find_root(path.parent, base, client.root_markers)
            if Path(client.root).resolve() != Path(root).resolve():
                continue
            candidates.append(client)
        if not candidates:
            return result
        client = max(candidates, key=lambda c: c.last_used)
        timeout = min(client._diag_timeout, AUTO_DIAGNOSTICS_TIMEOUT_S)
        diags, fresh = client.diagnostics_for(path, timeout, force=True, require_fresh=True)
        if not fresh or not diags:
            return result
        client.last_used = time.monotonic()
        summary = _format_diagnostics(diags, base, path)
        # Keep only the issue lines, compacted for the edit result.
        lines = summary.splitlines()
        body = "\n".join(lines[1:]) if len(lines) > 1 else summary
        head = lines[0] if lines else "LSP diagnostics"
        block = f"{head}\n{body}"
        if len(block) > MAX_AUTO_DIAG_CHARS:
            block = block[:MAX_AUTO_DIAG_CHARS] + "\n[...diagnostics truncated]"
        return result + "\n" + _redact(block)
    except Exception:
        return result
