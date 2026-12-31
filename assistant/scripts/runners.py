"""The programs on this computer that can run a model for her: Ollama and llama.cpp (Strata has scripts/engine_models.py).

Each answers the same questions: is it here and does it run, which models does it have, what is in memory; and it can start, stop,
load and unload what is hers. What a runner has becomes a local entry in scripts/api_models.py with the runner's name in it, so her
brain and the Repls talk to every model in one way.

- **Ollama** runs as its own service. It is never started or stopped here, only asked to let go of a model she used.
- **llama.cpp** is `llama-server`, started for her as a user service (systemd/cerys-llama.service): only on 127.0.0.1, with a key, and
  in a network of its own that leads nowhere. A llama-server the owner started is found at its usual port, used, and left alone.

Only the ports below are looked at, and only on this computer: no scanning. Nothing here downloads anything. Standard library only,
and no import from the other scripts: the brain, the desk and the cockpit load this file by its path.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import secrets
import shutil
import subprocess
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent.parent
TITLES = {"ollama": "Ollama", "llamacpp": "llama.cpp", "strata": "Strata"}
NEED_WINDOW = 32768                    # as in model_fit.py
# Ollama generation budgets (desk/llm.py and model_tools' /model why share these):
# a share of the effective window for thinking + answer, never above what remains
# after the prompt may grow to compact_at. No model-specific hard caps.
MIN_PREDICT = 1024
PREDICT_SHARE = {"off": 0.0625, "low": 0.09375, "medium": 0.125, "high": 0.25}
DEFAULT_COMPACT_AT = 0.55
LLAMA_PORT, LLAMA_INNER_PORT = 8194, 8195
OWN_SERVERS = (8080, 9931)             # where a llama-server that the owner started listens, by default
LOAD_S = 1200                          # a big model from a slow disk
IDLE_S = 1800
UNIT = "cerys-llama"


class RunnerError(Exception):
    """Safe to show: what went wrong with a runner, in plain words."""


def budgets(configured_ctx: int, think: str = "medium", thinking: bool = True,
            compact_at: float = DEFAULT_COMPACT_AT, model_limit: int | None = None) -> dict:
    """{"num_ctx", "num_predict", "model_limit", "configured_ctx"} for an Ollama request.

    num_ctx is the configured window capped only by the model's own declared limit.
    num_predict covers chain-of-thought, tool calls and the answer, scaled from the
    effective window by /think level and capped so the prompt can still grow to the
    compaction trigger without overflowing the context window."""
    try:
        configured = int(configured_ctx or 0)
    except (TypeError, ValueError):
        configured = 0
    limit = int(model_limit) if isinstance(model_limit, int) and model_limit > 0 else None
    ctx = min(configured, limit) if configured and limit else (limit or configured or 20480)
    if ctx <= 0:
        ctx = 20480
    try:
        frac = float(compact_at)
    except (TypeError, ValueError):
        frac = DEFAULT_COMPACT_AT
    frac = min(max(frac, 0.30), 0.95)
    ceiling = max(MIN_PREDICT, ctx - int(ctx * frac) - 512)
    share = PREDICT_SHARE.get(str(think), PREDICT_SHARE["medium"]) if thinking else PREDICT_SHARE["medium"]
    budget = max(512, min(max(MIN_PREDICT, int(ctx * share)), ceiling))
    return {"num_ctx": ctx, "num_predict": budget, "model_limit": limit, "configured_ctx": configured}


def conf_dir() -> Path:
    return Path(os.environ.get("CERYS_CONFIG_DIR") or Path.home() / ".config" / "cerys")


def _loopback(url: str) -> bool:
    return (urlsplit(url).hostname or "") in ("127.0.0.1", "localhost", "::1")


PROC_NET = (Path("/proc/net/tcp"), Path("/proc/net/tcp6"))


def somebody_elses(port: int) -> bool:
    """Whether another person's program listens on this port. On a computer with several users, anybody can take a port and wait for what is
    sent there. A service of the system (a low user number; Docker's too) and the owner's own programs are fine."""
    for table in PROC_NET:
        try:
            rows = table.read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            cols = row.split()
            if len(cols) > 7 and cols[3] == "0A" and cols[1].rsplit(":", 1)[-1] == f"{port:04X}" and cols[7].isdigit():
                if int(cols[7]) not in (os.getuid(), *range(1000)):
                    return True
    return False


def _call(url: str, body: dict | None = None, *, key: str = "", timeout: float = 3, method: str | None = None) -> dict:
    """One request to a program on this computer, never through a proxy. HTTPError and OSError go to the caller."""
    if not _loopback(url):
        raise RunnerError("a runner has to be on this computer")
    heads = {"Content-Type": "application/json"} | ({"Authorization": f"Bearer {key}"} if key else {})
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body is not None else None, headers=heads, method=method)
    with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout) as r:
        data = json.loads(r.read(16 << 20).decode("utf-8", "replace") or "{}")
    return data if isinstance(data, dict) else {"data": data}


def _error_text(err: urllib.error.HTTPError) -> str:
    try:
        said = json.loads(err.read(65536)).get("error")
        said = said.get("message") if isinstance(said, dict) else said
    except (ValueError, AttributeError, OSError):
        said = ""
    return " ".join(str(said or f"error {err.code}").split())[:200]


def _write_private(path: Path, text: str) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


# ---------- Ollama ----------

OWN_MODEL = re.compile(r"^cerys-[a-z0-9._-]+:\d+k$")          # a model with a bigger window that was made here (Ollama.widen)


class Ollama:
    name = "ollama"

    def __init__(self, url: str = ""):
        url = os.environ.get("CERYS_RUNNER_OLLAMA_URL") or url or "http://127.0.0.1:11434"
        self.url = url.rstrip("/") if _loopback(url) else "http://127.0.0.1:11434"
        self.base_url = self.url + "/v1"

    def info(self) -> dict:
        """{"here": installed, "running", "version"}"""
        try:
            if somebody_elses(urlsplit(self.url).port or 80):
                raise OSError("another person's program")
            version = str(_call(self.url + "/api/version", timeout=1.5).get("version") or "")
            return {"here": True, "running": True, "version": version}
        except (OSError, ValueError):
            return {"here": bool(shutil.which("ollama")), "running": False, "version": ""}

    def models(self) -> list[dict]:
        """[{"ref", "size", "context", "can"}] of every model it has, without the ones made here. [] when it doesn't answer."""
        try:
            rows = _call(self.url + "/api/tags", timeout=5).get("models") or []
        except (OSError, ValueError):
            return []
        out = []
        for m in rows:
            if not isinstance(m, dict) or not isinstance(m.get("name"), str) or OWN_MODEL.match(m["name"]) or m.get("remote_host"):
                continue                           # remote_host: a cloud model, which doesn't run on this computer
            if m["name"].endswith((":cloud", "-cloud")):
                continue
            details = m.get("details") if isinstance(m.get("details"), dict) else {}
            context = details.get("context_length")
            can = m.get("capabilities")
            out.append({"ref": m["name"], "size": m["size"] if type(m.get("size")) is int else 0,
                        "context": context if type(context) is int and context > 0 else None,
                        "can": [c for c in can if isinstance(c, str)] if isinstance(can, list) else None})
        return out

    def show(self, ref: str) -> dict:
        """{"can", "shape": numbers of its header, "file": the weights, "serving": the window it would get now, when Ollama says so}"""
        try:
            d = _call(self.url + "/api/show", {"model": ref}, timeout=20)
        except urllib.error.HTTPError as err:
            raise RunnerError("Ollama doesn't have that model any more" if err.code == 404 else f"Ollama: {_error_text(err)}") from None
        except (OSError, ValueError):
            raise RunnerError("Ollama isn't answering") from None
        info = d.get("model_info") if isinstance(d.get("model_info"), dict) else {}
        arch = str(info.get("general.architecture") or "")
        shape = {k[len(arch) + 1:]: v for k, v in info.items() if arch and k.startswith(arch + ".") and type(v) is int}
        file = re.search(r"^FROM (/\S+)$", str(d.get("modelfile") or ""), re.M)
        serving = d.get("serving_context_length")
        can = d.get("capabilities")
        return {"can": [c for c in can if isinstance(c, str)] if isinstance(can, list) else [], "arch": arch, "shape": shape,
                "file": file[1] if file else "", "serving": serving if type(serving) is int and serving > 0 else None}

    def loaded(self) -> list[dict]:
        """[{"model", "context", "vram", "size"}] in memory now."""
        try:
            rows = _call(self.url + "/api/ps").get("models") or []
        except (OSError, ValueError):
            return []
        number = lambda v: v if type(v) is int else 0  # noqa: E731
        return [{"model": str(m.get("name") or m.get("model") or ""), "context": number(m.get("context_length")) or None,
                 "vram": number(m.get("size_vram")), "size": number(m.get("size")), "until": str(m.get("expires_at") or "")}
                for m in rows if isinstance(m, dict)]

    def widen(self, ref: str, window: int) -> str:
        """The same model with a window of its own: a second name in Ollama's list, which shares every file with the first. Without
        it Ollama uses its default window and cuts off the beginning of what she is told, without a word."""
        slug = re.sub(r"[^a-z0-9._-]+", "-", ref.rsplit("/", 1)[-1].lower()).strip("-._")[:60] or "model"
        name = f"cerys-{slug}:{window // 1024}k"
        try:
            _call(self.url + "/api/create", {"model": name, "from": ref, "parameters": {"num_ctx": window}, "stream": False}, timeout=120)
        except urllib.error.HTTPError as err:
            raise RunnerError(f"Ollama couldn't give it a bigger window: {_error_text(err)}") from None
        except (OSError, ValueError):
            raise RunnerError("Ollama isn't answering") from None
        return name

    def forget(self, name: str) -> None:
        """Take a name made by widen() off Ollama's list again. Never a model of the owner's."""
        if not OWN_MODEL.match(name):
            return
        try:
            _call(self.url + "/api/delete", {"model": name}, timeout=20, method="DELETE")
        except (OSError, ValueError):
            pass

    def unload(self, name: str) -> None:
        try:
            _call(self.url + "/api/generate", {"model": name, "keep_alive": 0}, timeout=30)
        except (OSError, ValueError):
            pass

    def hold(self, name: str, seconds: int = IDLE_S) -> None:
        """Keep it in memory this long after its last answer. Ollama lets go after 5 minutes by itself, and then she reads everything
        again. Its /v1 address has no word for this, its own address does, and what is set there stays for the answers that follow.
        If the owner told Ollama to keep models longer, that stays."""
        row = next((m for m in self.loaded() if _same(m["model"], name)), None)
        if row is None or _seconds_until(row["until"]) > seconds - 60:
            return
        try:
            _call(self.url + "/api/generate", {"model": name, "keep_alive": f"{seconds}s"}, timeout=10)
        except (OSError, ValueError):
            pass

    def state(self, entry: dict) -> dict:
        if not self.info()["running"]:
            return _state(False)
        row = next((m for m in self.loaded() if _same(m["model"], entry["model"])), None)
        return _state(True, loaded=row is not None, vram=(row or {}).get("vram") or 0, size=(row or {}).get("size") or 0,
                      context=(row or {}).get("context"))

    def ready(self, entry: dict, key: str = "", say=lambda _line: None, timeout: float = LOAD_S) -> None:
        """Ollama loads a model by itself with the first question, so there is only this to look at: is it there, and is its window
        big enough. A window can shrink later, when the owner changes Ollama's settings."""
        if not self.info()["running"]:
            raise RunnerError("Ollama isn't running. Start it with: sudo systemctl start ollama")
        now = self.state(entry)
        if now["context"] and now["context"] < NEED_WINDOW:
            raise RunnerError(f"Ollama gives this model a window of only {now['context']:,} tokens now, and she needs {NEED_WINDOW:,}. "
                              "Choose it again in the list of models: that repairs it")


def _seconds_until(moment: str) -> float:
    """From Ollama's "2026-12-28T17:52:24.123456789+01:00". Something else counts as no time left."""
    try:
        return datetime.datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", moment)).timestamp() - time.time()
    except (ValueError, OverflowError):
        return 0.0


def _same(a: str, b: str) -> bool:
    return a.removesuffix(":latest") == b.removesuffix(":latest")


def _state(running: bool, loaded: bool = False, vram: int = 0, size: int = 0, context: int | None = None, busy: bool = False) -> dict:
    return {"running": running, "loaded": loaded, "vram": vram, "size": size, "context": context, "busy": busy}


# ---------- llama.cpp ----------

def _systemctl(*args: str, timeout: float = 90) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["systemctl", "--user", *args], capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as err:
        return subprocess.CompletedProcess(args, 1, "", type(err).__name__)


class LlamaCpp:
    name = "llamacpp"

    def __init__(self):
        port = os.environ.get("CERYS_RUNNER_LLAMA_PORT", "")
        self.port = int(port) if port.isdigit() else LLAMA_PORT
        self.base_url = f"http://127.0.0.1:{self.port}/v1"
        self.env_file = conf_dir() / "llama.env"

    @property
    def exe(self) -> str:
        raw = os.environ.get("CERYS_LLAMA_SERVER") or shutil.which("llama-server") or ""
        return raw if raw and Path(raw).is_file() else ""

    def info(self) -> dict:
        return {"here": bool(self.exe), "running": self.active(), "version": ""}

    def active(self) -> bool:
        """Her service runs. Its door isn't asked for that: a knock would start it, and load the model."""
        return _systemctl("is-active", "--quiet", f"{UNIT}.service", timeout=10).returncode == 0

    # -- a server the owner started -----------------------------------------
    def own_servers(self) -> list[dict]:
        """[{"base_url", "model", "context", "locked"}] of llama-servers at the usual ports that aren't hers."""
        ports = os.environ.get("CERYS_RUNNER_OWN_PORTS")
        out = []
        for port in [int(p) for p in ports.split(",") if p.isdigit()] if ports is not None else OWN_SERVERS:
            base = f"http://127.0.0.1:{port}"
            if somebody_elses(port):
                continue
            try:
                rows = _call(base + "/v1/models", timeout=1).get("data")
                row = rows[0] if isinstance(rows, list) and rows else {}
                if row.get("owned_by") != "llamacpp":
                    continue                       # something else lives there
                meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
                props = _call(base + "/props", timeout=1)
            except urllib.error.HTTPError as err:
                if err.code == 401 and "llama.cpp" in str(err.headers.get("Server") or ""):
                    out.append({"base_url": base + "/v1", "model": "", "context": None, "locked": True, "size": 0})
                continue
            except (OSError, ValueError, AttributeError, RunnerError):
                continue
            context = (props.get("default_generation_settings") or {}).get("n_ctx")
            out.append({"base_url": base + "/v1", "model": str(row.get("id") or ""), "locked": False,
                        "context": context if type(context) is int else None, "size": meta["size"] if type(meta.get("size")) is int else 0})
        return out

    # -- her service --------------------------------------------------------
    def _knows(self, flag: str) -> bool:
        if not hasattr(self, "_help"):
            try:
                r = subprocess.run([self.exe, "--help"], capture_output=True, text=True, timeout=20)
                self._help = r.stdout + r.stderr
            except (OSError, subprocess.TimeoutExpired):
                self._help = ""
        return re.search(rf"(?<![\w-]){re.escape(flag)}(?![\w-])", self._help) is not None

    def configured(self) -> dict:
        """What her service is set to run: {"file", "context", "key"}."""
        out = {"file": "", "context": 0, "key": ""}
        try:
            for line in self.env_file.read_text(encoding="utf-8").splitlines():
                name, _, value = line.partition("=")
                value = value.strip().strip('"')
                if name == "LLAMA_ARG_MODEL":
                    out["file"] = value.replace('\\"', '"').replace("\\\\", "\\")
                elif name == "LLAMA_ARG_CTX_SIZE" and value.isdigit():
                    out["context"] = int(value)
                elif name == "LLAMA_API_KEY":
                    out["key"] = value
        except OSError:
            pass
        return out

    def configure(self, file: str, model: str, context: int, *, reader: str = "", idle_s: int = IDLE_S) -> str:
        """Write what her service runs from now on, and its key. Returns the key. The file is owner-only."""
        exe = self.exe
        if not exe:
            raise RunnerError("llama.cpp isn't installed (its program is called llama-server)")
        for path in (file, reader, exe):
            if any(ord(c) < 32 for c in path):
                raise RunnerError("that file's name has characters in it that can't be passed on")
        key = self.configured()["key"] or "cerys-llama-" + secrets.token_urlsafe(32)
        flags = [f for f in ("--jinja", "--offline", "--no-webui") if self._knows(f)]
        if self._knows("--reasoning-preserve"):
            flags += ["--reasoning-preserve"]                         # keep the model's thinking with its reply in history
        if idle_s > 0 and self._knows("--sleep-idle-seconds"):
            flags += ["--sleep-idle-seconds", str(int(idle_s))]           # gives the card back, as her engine does
        quoted = lambda v: '"' + v.replace("\\", "\\\\").replace('"', '\\"') + '"'  # noqa: E731
        lines = [f"CERYS_LLAMA_SERVER={quoted(exe)}", f"CERYS_LLAMA_FLAGS={' '.join(flags)}", f"CERYS_INNER_PORT={LLAMA_INNER_PORT}",
                 f"LLAMA_ARG_MODEL={quoted(file)}", f"LLAMA_ARG_ALIAS={quoted(model)}", f"LLAMA_ARG_CTX_SIZE={int(context)}",
                 "LLAMA_ARG_N_PARALLEL=1", f"LLAMA_API_KEY={key}"]
        if reader:
            lines.append(f"LLAMA_ARG_MMPROJ={quoted(reader)}")
        _write_private(self.env_file, "\n".join(lines) + "\n")
        return key

    def install(self) -> None:
        """Put her two units where systemd finds them. Nothing is enabled: she starts them when she needs them."""
        folder = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"
        changed = False
        for file in (f"{UNIT}.service", f"{UNIT}.socket"):
            text = (ROOT / "systemd" / file).read_text(encoding="utf-8").replace("%h/cerys/assistant/", f"{ROOT}/").replace("127.0.0.1:8194", f"127.0.0.1:{self.port}")
            path = folder / file
            if not path.is_file() or path.read_text(encoding="utf-8") != text:
                folder.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8")
                changed = True
        if changed:
            _systemctl("daemon-reload")

    def _why_not(self) -> str:
        """Why her service didn't come up, in plain words, from what systemd and the server's own last lines say."""
        shown = dict(line.partition("=")[::2] for line in
                     _systemctl("show", f"{UNIT}.service", "-p", "ExecMainStatus", "-p", "Result", timeout=10).stdout.splitlines())
        if shown.get("ExecMainStatus") in ("217", "225", "226"):
            return ("this system doesn't let a program have a network of its own, which is how she keeps llama.cpp off the internet. "
                    "On Ubuntu, docs/INSTALL.md says what to allow. Or start llama-server yourself: she finds it at port 8080")
        try:
            tail = subprocess.run(["journalctl", "--user", "-u", f"{UNIT}.service", "-n", "40", "-o", "cat", "--no-pager"],
                                  capture_output=True, text=True, timeout=10).stdout.lower()
        except (OSError, subprocess.TimeoutExpired):
            tail = ""
        if "out of memory" in tail or "failed to allocate" in tail or "unable to allocate" in tail:
            return "there wasn't enough memory for it"
        if "unknown model architecture" in tail:
            return "the installed llama.cpp is too old for this kind of model"
        return f"llama.cpp couldn't load it (journalctl --user -u {UNIT})"

    def restart(self) -> None:
        self.install()
        _systemctl("reset-failed", f"{UNIT}.service", f"{UNIT}.socket")
        _systemctl("stop", f"{UNIT}.service")
        r = _systemctl("start", f"{UNIT}.service")
        if r.returncode != 0:
            raise RunnerError(self._why_not())

    def stop(self) -> None:
        """Her service and its door: the card is free, and nothing starts it but her."""
        _systemctl("stop", f"{UNIT}.socket", f"{UNIT}.service")

    def unload(self, _name: str = "") -> None:
        self.stop()

    def _healthy(self, base: str, key: str) -> bool | None:
        """True: ready. None: still loading, or not listening yet."""
        try:
            return _call(base.removesuffix("/v1") + "/health", key=key, timeout=5).get("status") == "ok"
        except (OSError, ValueError):
            return None

    def hers(self, entry: dict) -> bool:
        return entry["base_url"] == self.base_url

    def ready(self, entry: dict, key: str = "", say=lambda _line: None, timeout: float = LOAD_S) -> None:
        """Make sure it runs with this entry's model, and wait until the model is loaded."""
        if not self.hers(entry):
            if self._healthy(entry["base_url"], key) is None or somebody_elses(urlsplit(entry["base_url"]).port or 80):
                raise RunnerError("the llama-server you started isn't running. Start it again, or choose another model")
            return
        now = self.configured()
        if now["file"] != entry["ref"] or now["context"] != entry["context"] or not now["key"]:
            if not Path(entry["ref"]).is_file():
                raise RunnerError("its file is gone")
            self.configure(entry["ref"], entry["model"], entry["context"], reader=reader_beside(entry["ref"]) if entry["pictures"] else "")
            self.stop()
        if not self.active():
            say("loading it with llama.cpp")
            self.restart()
        self.wait(entry["base_url"], key or self.configured()["key"], timeout)

    def wait(self, base: str, key: str, timeout: float = LOAD_S) -> None:
        deadline = time.monotonic() + timeout
        while not self._healthy(base, key):
            if not self.active():
                raise RunnerError(self._why_not())
            if time.monotonic() > deadline:
                self.stop()
                raise RunnerError("it took too long to load")
            time.sleep(0.4)

    def props(self, base: str, key: str) -> dict:
        try:
            return _call(base.removesuffix("/v1") + "/props", key=key, timeout=5)
        except (OSError, ValueError):
            return {}

    def state(self, entry: dict) -> dict:
        if self.hers(entry):
            if not self.exe:
                return _state(False)
            if not self.active() or self.configured()["file"] != entry["ref"]:
                return _state(True)                # nothing in memory; it starts with her next answer
        key = self.configured()["key"] if self.hers(entry) else ""
        if self._healthy(entry["base_url"], key) is None:
            return _state(self.hers(entry))
        props = self.props(entry["base_url"], key)
        context = (props.get("default_generation_settings") or {}).get("n_ctx")
        return _state(True, loaded=props.get("is_sleeping") is not True, context=context if type(context) is int else None,
                      vram=self._vram() if self.hers(entry) else 0)

    def _vram(self) -> int:
        """What its process holds on an NVIDIA card. 0 when nothing says."""
        pid = _systemctl("show", f"{UNIT}.service", "-p", "MainPID", "--value", timeout=10).stdout.strip()
        try:
            out = subprocess.run(["nvidia-smi", "--query-compute-apps=pid,used_memory", "--format=csv,noheader,nounits"],
                                 capture_output=True, text=True, timeout=5).stdout
        except (OSError, subprocess.TimeoutExpired):
            return 0
        rows = [line.split(",") for line in out.splitlines() if line.count(",") == 1]
        return sum(int(m.strip()) << 20 for p, m in rows if p.strip() == pid and m.strip().isdigit())


def reader_beside(file: str) -> str:
    """The picture reader (mmproj) that lies beside a model file, when there is exactly one."""
    try:
        found = [p for p in sorted(Path(file).parent.glob("*.gguf"))[:200] if p.name.lower().startswith("mmproj") or "-mmproj" in p.name.lower()]
    except OSError:
        return ""
    return str(found[0]) if len(found) == 1 else ""


# ---------- one interface ----------

def get(name: str, ollama_url: str = "") -> Ollama | LlamaCpp:
    if name == "ollama":
        return Ollama(ollama_url)
    if name == "llamacpp":
        return LlamaCpp()
    raise RunnerError("unknown runner")


def of(entry: dict) -> Ollama | LlamaCpp:
    """The runner that has this entry (scripts/api_models.py)."""
    return get(entry["runner"], entry["base_url"].removesuffix("/v1"))


def state(entry: dict) -> dict:
    """{"running", "loaded", "vram", "size", "context", "busy"} of a model that a runner has. Loads nothing."""
    return of(entry).state(entry)


def ready(entry: dict, key: str = "", say=lambda _line: None) -> None:
    of(entry).ready(entry, key, say)


def extras(entry: dict, think: str = "off") -> dict:
    """What goes along with a question to a runner: how long the model thinks. Both know OpenAI's word for it; a level is only sent to a
    model that can think, "none" to every one of them."""
    level = str(think or "off").strip().lower()
    if level == "off" or not entry.get("thinking"):
        return {"reasoning_effort": "none"}
    return {"reasoning_effort": {"xhigh": "high", "max": "high"}.get(level, level)}


def hold(entry: dict) -> None:
    """After an answer: the model stays in memory for IDLE_S. llama.cpp's own service does that by itself."""
    if entry["runner"] == "ollama":
        of(entry).hold(entry["model"])


def patience(expected_s: float | None) -> float:
    """How long to wait for the first word: LOAD_S, or three times what the reading should take (reading.py), when that is longer."""
    return max(LOAD_S, 3 * (expected_s or 0))


def unload(entry: dict) -> None:
    """Give the memory back. A server the owner started is left alone."""
    runner = of(entry)
    if entry["runner"] == "llamacpp" and not runner.hers(entry):
        return
    runner.unload(entry["model"])


def make_room(entries: list[dict], keep: str | None) -> list[str]:
    """One big model fits on the card: unload what she loaded with a runner, except the entry `keep`. Models that other programs
    loaded are theirs. Returns the titles of what was unloaded."""
    gone, stopped = [], False
    for entry in entries:
        if entry["id"] == keep or not entry["runner"]:
            continue
        runner = of(entry)
        if entry["runner"] == "llamacpp":
            kept = next((m for m in entries if m["id"] == keep), None)
            if stopped or not runner.hers(entry) or runner.configured()["file"] != entry["ref"] or not runner.active():
                continue
            if kept and kept["runner"] == "llamacpp" and kept["ref"] == entry["ref"]:
                continue
            stopped = True
            runner.stop()
            gone.append(entry["title"])
        elif any(_same(m["model"], entry["model"]) for m in runner.loaded()):
            runner.unload(entry["model"])
            gone.append(entry["title"])
    return gone
