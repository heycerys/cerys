"""Finding models and setting up a new one (scripts/model_files.py, setup_model.py, engine_models.try_model). Stand-ins
for Strata's Terminal and her engine in a temp folder; never her real ones, no network:
    .venv/bin/python scripts/test_setup_model.py
"""
import http.server
import json
import os
import shutil
import signal
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="cerys-setup-"))
os.environ.update({
    "CERYS_SETTINGS": str(TMP / "settings.toml"), "CERYS_CONFIG_DIR": str(TMP / "conf"),
    "CERYS_REFLINK": "auto", "CERYS_NO_RESTART": "1", "CERYS_OLLAMA_DIR": str(TMP / "ollama"), "CERYS_RUNNER_OLLAMA_URL": "http://127.0.0.1:9", "CERYS_RUNNER_OWN_PORTS": "",
    "CERYS_LLAMA_SERVER": str(TMP / "llama" / "llama-server"), "CERYS_MODEL_LINKS": str(TMP / "links"),
    "PYTHONDONTWRITEBYTECODE": "1",
})
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import engine_models as em  # noqa: E402
import fake_elf  # noqa: E402
import local_models as lm  # noqa: E402
import model_files as mf  # noqa: E402
import setup_model as sm  # noqa: E402

results: list[bool] = []
ROOT, PIN, CONF, MINE = TMP / "strata", TMP / "pin", TMP / "conf", TMP / "mine"
DATA = ROOT / "Strata-data"
CONTROL = ROOT / "components" / "control" / "0.1.84"
ENGINE = ROOT / "components" / "engine" / "0.1.84-linux"


def check(ok: bool, what: str, detail: object = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({detail})"))


def refused(what: str, needle: str, fn, *a, **k) -> None:
    try:
        r = fn(*a, **k)
        check(False, what, r)
    except em.ModelError as err:
        check(needle in str(err), what, err)


def put(path: Path, data: str | bytes = "x", mode: int = 0o644) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode() if isinstance(data, str) else data)
    path.chmod(mode)
    return path


def gguf(arch: str | None, name: str = "", kind: str = "model", extra: bytes = b"") -> bytes:
    def s(t: str) -> bytes:
        return struct.pack("<Q", len(t)) + t.encode()
    rows = [s("general.file_type") + struct.pack("<II", 4, 7), s("some.list") + struct.pack("<IIQ", 9, 4, 3) + b"\0" * 12]
    rows += [s(k) + struct.pack("<I", 8) + s(v) for k, v in
             (("general.architecture", arch), ("general.type", kind), ("general.name", name)) if v]
    rows.append(s("tokenizer.ggml.tokens") + struct.pack("<IIQ", 9, 8, 10**9))     # must never be read through
    return b"GGUF" + struct.pack("<IQQ", 3, 1, len(rows)) + b"".join(rows) + extra


STRATA = '''
import json, sys
from pathlib import Path
path = Path(sys.argv[sys.argv.index("--plan") - 1] if "--plan" in sys.argv else sys.argv[2])
if sys.argv[1] == "scan":
    print(json.dumps({"builds": [{"missing": [{"name": "reader.gguf", "bytes": 900000000, "source": "huggingface.co/x"}]}]})); sys.exit()
ok = "strange" not in path.name
print(json.dumps({"ok": ok, "plan": {
    "candidate_selection": {"family": "qwen36", "model": "Q4", "custom": True, "family_title": "Qwen3.6"} if ok else None,
    "plain_issues": [] if ok else ["this is not a model size Strata knows"], "issues": [] if ok else ["unrecognized"],
    "reads_pictures": any(path.parent.glob("mmproj*"))}}))
'''
SETUP = '''
import json, os, sys, time, signal
from pathlib import Path
root = Path(__file__).resolve().parents[3]
mode = (Path(__file__).parent / "mode").read_text()
def ev(event, **f): print(json.dumps({"schema_version": 1, "event": event, **f}), flush=True)
a = dict(zip(sys.argv[1:], sys.argv[2:]))
(Path(__file__).parent / "seen.json").write_text(json.dumps({"argv": sys.argv[1:], "env": {k: v for k, v in os.environ.items()
    if "proxy" in k.lower() or k.startswith(("STRATA", "HF_", "XDG_STATE"))}}))
print("human words that are not JSON")
source, name = Path(a["--gguf-dir"]), "qwen36-custom-" + a["--custom-label"].lower().replace(" ", "-")
ev("step", n=1, title="checking the files")
data = root / "Strata-data"
pack = data / "packs" / name; pack.mkdir(parents=True); (pack / "index.txt").write_text("pack")
(data / "models" / "qwen36" / "prepared" / "Q4").mkdir(parents=True, exist_ok=True)
(data / "models" / "qwen36" / "prepared" / "Q4" / "half").write_text("x")
ev("progress", label="Preparing", done_bytes=45, total_bytes=100)
if mode == "fail": ev("error", message="the card has too little memory", hint="choose a smaller model"); sys.exit(1)
if mode == "offline" and os.environ.get("HTTPS_PROXY"): ev("error", message="could not download reader.gguf"); sys.exit(1)
if mode == "hang":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    (Path(__file__).parent / "pid").write_text(str(os.getpid())); time.sleep(60)
if mode == "slow": time.sleep(5)
if mode == "noconfig": ev("done", exit_code=0, run_config=None); sys.exit(0)
ev("warning", message="no draft layer: answers are a little slower")
cfg = root / "install" / f"strata-{name}.json"
native = "/etc/passwd" if mode == "sneaky" else str(source)
cfg.write_text(json.dumps({"exe": "component:strata-engine", "args": ["--pack", str(pack), "--native", native, "--max-context",
    a["--context"]], "cwd": str(Path(__file__).parent), "model_name": name, "custom": True, "display_name": a["--custom-label"],
    "custom_source": str(source), "lib_dirs": []}))
ev("done", exit_code=0, run_config=str(cfg))
'''


def world() -> dict:
    put(TMP / "settings.toml", f'''[model]
name = "old"
key_file = "{CONF}/engine.env"
[engine]
pin_dir = "{PIN}"
strata_root = "{ROOT}"
port = 9
slots = ["old"]
''')
    put(CONF / "engine.env", "STRATA_API_KEY=k123\n", 0o600)
    for base in (CONTROL, PIN / "terminal"):
        put(base / "VERSION", "0.1.84\n")
    put(CONTROL.parent / "active.json", json.dumps({"folder": "0.1.84"}))
    put(CONTROL / "strata_control" / "model_scan.py", 'raise SystemExit("never imported")\nKNOWN_ARCHS = {"qwen4exp", "qwen35moe"}\n')
    put(CONTROL / "strata.py", STRATA)
    put(CONTROL / "setup.py", SETUP)
    put(CONTROL / "mode", "ok")
    put(ENGINE / "engine-component.json", json.dumps({"id": "strata-engine", "version": "0.1.84", "entrypoint": "strata"}))
    put(ENGINE / "strata", fake_elf.elf(), 0o755)
    put(DATA / "packs" / "old" / "index.txt", "pack")
    old = put(DATA / "models" / "old" / "old-00001-of-00002.gguf", gguf("qwen4exp"))
    put(DATA / "models" / "old" / "old-00002-of-00002.gguf", gguf(None))
    os.makedirs(DATA / "models" / "same")
    os.link(old, DATA / "models" / "same" / "renamed.gguf")
    put(DATA / "models" / "old" / "mmproj-x.gguf", gguf("clip", kind="mmproj"))
    put(DATA / "models" / "old" / "draft.gguf", gguf("qwen4exp-mtp"))
    put(DATA / "models" / "table.gguf", gguf("strata-ple"))
    put(DATA / "models" / "fam" / "prepared" / "Q5" / "trunk.gguf", gguf("qwen4exp"))
    put(ROOT / "install" / "strata-old.json", json.dumps({
        "exe": "component:strata-engine", "cwd": str(CONTROL), "model_name": "old",
        "args": ["--pack", str(DATA / "packs" / "old"), "--native", str(old), "--max-context", "4096"]}))
    put(TMP / "llama" / "llama-server", b"\x7fELF")
    put(TMP / "llama" / "libllama.so.1", b"\0qwen35\0gemma\0")
    blob = "a" * 64
    reader = "b" * 64
    put(TMP / "ollama" / "blobs" / f"sha256-{blob}", gguf("qwen35moe", "Base_Model"))
    put(TMP / "ollama" / "blobs" / f"sha256-{reader}", gguf("clip", kind="mmproj"))
    layers = [{"mediaType": "application/vnd.ollama.image.model", "digest": f"sha256:{blob}"},
              {"mediaType": "application/vnd.ollama.image.projector", "digest": f"sha256:{reader}"}]
    put(TMP / "ollama" / "manifests-v2" / "ollama.com" / "library" / "tuned" / "latest", json.dumps({"layers": layers}))
    put(TMP / "ollama" / "manifests" / "registry.ollama.ai" / "library" / "tuned" / "latest", json.dumps({"layers": layers}))
    put(TMP / "ollama" / "manifests" / "registry.ollama.ai" / "library" / "evil" / "x", json.dumps({"layers": [
        {"mediaType": "application/vnd.ollama.image.model", "digest": "../../../etc/passwd"}]}))
    put(MINE / "nine.gguf", gguf("qwen35"))
    put(MINE / "mystery.gguf", b"not a model")
    put(MINE / "odd.gguf", gguf("martian"))
    put(MINE / "My Tune.gguf", gguf("qwen35moe", extra=b"weights"))
    put(MINE / "strange.gguf", gguf("qwen35moe"))
    put(MINE / "big-00001-of-00003.gguf", gguf("qwen4exp"))
    put(MINE / "big-00003-of-00003.gguf", gguf(None))
    put(MINE / ".hidden" / "secret.gguf", gguf("qwen4exp"))
    return em.load_settings()


def by_title(e: dict) -> dict:
    return {m["title"]: m for m in lm.everything(e)}


def finding() -> None:
    e = em.load_settings()
    check(set(by_title(e)) == {"old", "tuned"}, "only Strata's folder and Ollama's list are searched at first", sorted(by_title(e)))
    for bad, needle in (("~", "too big"), ("/", "too big"), (str(TMP / "none"), "nothing at"), ("models", "whole path"),
                        (str(TMP / "settings.toml"), ".gguf")):
        refused(f"a bad place is refused: {bad[-12:]}", needle, mf.add_place, bad)
    mf.add_place(str(MINE))
    refused("a place is listed once", "already", mf.add_place, str(MINE) + "/")
    check(mf.places_path().stat().st_mode & 0o777 == 0o600, "the owner's places are owner-only")
    got = by_title(e)
    states = {t: m["status"] for t, m in got.items()}
    want = {"old": "ready", "tuned": "not_set_up", "nine": "can_use", "mystery": "unknown", "odd": "unsupported",
            "My Tune": "not_set_up", "strange": "not_set_up", "big": "missing"}
    check(states == want, "every model gets its state; helpers, parts, prepared and hidden files are left out", states)
    check(got["big"]["note"] == "Part 2 of 3 is missing.", "a missing part is named", got["big"]["note"])
    mf.remove_place(str(MINE))
    mf.add_place(str(MINE / "nine.gguf"))
    check(set(by_title(e)) == {"old", "tuned", "nine"}, "one file can be listed too")
    mf.remove_place(str(MINE / "nine.gguf"))
    for bad in (b"GGUF", b"GGUF" + b"\xff" * 200, gguf("a" * 50)[:40], b""):
        try:
            mf.header(put(TMP / "bad.gguf", bad))
            check(False, "a broken header is refused")
        except ValueError:
            check(True, "a broken header is refused")
    mf.add_place(str(MINE))


def tree(*tops: Path) -> dict:
    return {str(p): p.read_bytes() for top in tops for p in top.rglob("*") if p.is_file() and not p.is_symlink()}


def setting_up() -> None:
    e = em.load_settings()
    ids = {t: m["name"] for t, m in by_title(e).items()}
    strata = (DATA, ROOT / "install")
    before, mine = tree(*strata), tree(MINE, TMP / "ollama")
    p = sm.plan(e, ids["My Tune"])
    check(p["runs_as"] == "Qwen3.6 Q4" and p["custom"] and not p["blocked"] and not p["pictures"], "the plan says how it would run", p)
    check(sm.plan(e, ids["tuned"])["pictures"] and not (TMP / "links").exists(), "an Ollama model brings its picture reader; planning leaves nothing")
    check("Strata knows" in sm.plan(e, ids["strange"])["blocked"], "a size Strata doesn't know is blocked, with the reason")
    refused("a llama.cpp model can't be set up", "llama.cpp", sm.plan, e, ids["nine"])
    refused("an unknown id is refused", "on the list", sm.plan, e, "file-nope")
    check(tree(*strata) == before, "planning changes nothing in Strata's folder")
    put(PIN / "terminal" / "VERSION", "0.1.83\n")
    check(not sm.plan(e, ids["My Tune"])["blocked"], "a newer Strata than her copy is no obstacle: its models get a copy of their own")
    put(PIN / "terminal" / "VERSION", "0.1.84\n")
    real, shutil.disk_usage = shutil.disk_usage, lambda _p: shutil._ntuple_diskusage(100, 99, 1)
    check("free" in sm.plan(e, ids["My Tune"])["blocked"], "too little disk space is said first")
    shutil.disk_usage = real
    other = json.loads((ROOT / "install" / "strata-old.json").read_text())
    other.update(model_name="other", args=[*other["args"], "--x", str(DATA / "models/qwen36/prepared/Q4/trunk.gguf")])
    put(ROOT / "install" / "strata-other.json", json.dumps(other))
    check("one prepared copy per size, and other uses" in sm.plan(e, ids["My Tune"])["blocked"], "a shared prepared copy is never replaced")
    (ROOT / "install" / "strata-other.json").unlink()

    for mode, needle in (("fail", "too little memory choose a smaller"), ("noconfig", "without a run config"), ("sneaky", "/etc/passwd")):
        put(CONTROL / "mode", mode)
        refused(f"a setup that goes wrong is an error ({mode})", needle, sm.run, e, ids["My Tune"], say=lambda _l: None)
        check(tree(*strata) == before, f"and leaves nothing behind ({mode})")
    put(CONTROL / "mode", "offline")
    r = sm.run(e, ids["tuned"], say=lambda _l: None)
    check(r["needs_download"] and r["files"] == [{"name": "reader.gguf", "size_bytes": 900000000, "source": "huggingface.co/x"}],
          "a missing file stops it, and says what it would download", r)
    check(tree(*strata) == before and not (TMP / "links").exists(), "nothing was downloaded or left behind")

    lines = []
    put(CONTROL / "mode", "ok")
    r = sm.run(e, ids["My Tune"], "My Tune!", say=lines.append)
    seen = json.loads((CONTROL / "seen.json").read_text())
    check(r["done"] and r["warnings"] == ["no draft layer: answers are a little slower"], "a model is set up", r)
    check(all(x in seen["argv"] for x in ("--yes", "--no-start", "--context", "131072", "--kv", "int8", "--vision", "no", "--custom-label")),
          "every choice is passed", seen["argv"])
    env = seen["env"]
    check(env["HTTPS_PROXY"] == env["http_proxy"] == "http://127.0.0.1:9" and env["STRATA_INSTALL_DIR"] == str(ROOT / "install")
          and not env["XDG_STATE_HOME"].startswith(str(Path.home() / ".local")), "it runs offline, with a throwaway state folder", env)
    check(lines[:2] == ["step 1: checking the files", "Preparing: 45%"], "progress is reported", lines)
    entry = next(m for m in em.catalog(e, all_models=True) if m["name"] == r["model"])
    check(entry["status"] == "ready" and "My Tune" not in {m["title"] for m in mf.found(e)}, "then it is ready, and listed once", entry)
    em.set_slot(em.load_settings(), 2, r["model"])
    s = em.switch(em.load_settings(), "2")
    cfg = json.loads((CONF / "engine.json").read_text())
    pinned = Path(cfg["args"][cfg["args"].index("--native") + 1])
    check(s["model"] == r["model"] and PIN in pinned.parents and pinned.read_bytes() == (MINE / "My Tune.gguf").read_bytes(),
          "the owner's own file is copied into her pinned folder", pinned)

    r = sm.run(e, ids["tuned"], download=True, say=lambda _l: None)
    env = json.loads((CONTROL / "seen.json").read_text())["env"]
    check(r["done"] and "HTTPS_PROXY" not in env and "HF_HUB_OFFLINE" not in env, "with the owner's OK it may download", env)
    em.switch(em.load_settings(), r["model"])
    cfg = json.loads((CONF / "engine.json").read_text())
    pinned = Path(cfg["args"][cfg["args"].index("--native") + 1])
    check(not pinned.is_symlink() and pinned.read_bytes() == gguf("qwen35moe", "Base_Model"), "an Ollama model is copied, not linked")
    check(tree(MINE, TMP / "ollama") == mine, "the owner's files are untouched")
    em.switch(em.load_settings(), "old")


def cancelling() -> None:
    e = em.load_settings()
    put(MINE / "Third.gguf", gguf("qwen35moe", extra=b"third"))
    ident = by_title(e)["Third"]["name"]
    before = tree(DATA, ROOT / "install")
    put(CONTROL / "mode", "hang")
    proc = subprocess.Popen([sys.executable, str(HERE / "setup_model.py"), "--json", "run", ident], stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=os.environ)
    pid = CONTROL / "pid"
    deadline = time.time() + 20
    while not pid.exists() and time.time() < deadline:
        time.sleep(0.05)
    refused("one setup at a time", "being set up", sm.run, e, ident, say=lambda _l: None)
    real_wait = time.time()
    proc.send_signal(signal.SIGTERM)
    out, _ = proc.communicate(timeout=40)
    check(json.loads(out).get("cancelled") is True, f"cancel ends it ({time.time() - real_wait:.0f} s, with a setup that ignores being asked)", out)
    try:
        os.kill(int(pid.read_text()), 0)
        check(False, "setup itself is stopped too")
    except ProcessLookupError:
        check(True, "setup itself is stopped too")
    check(tree(DATA, ROOT / "install") == before, "a cancelled setup leaves nothing half-done")
    put(CONTROL / "mode", "ok")
    real, em.engine_busy = em.engine_busy, lambda _e: True
    refused("no setup while she answers", "answering", sm.run, e, ident, say=lambda _l: None)
    answers = iter([False, True, False])                  # she starts an answer while it runs, and finishes it
    em.engine_busy = lambda _e: next(answers, False)
    put(CONTROL / "mode", "slow")
    lines = []
    r = sm.run(e, ident, "paused one", say=lines.append)
    check(r["done"] and lines.index("paused while she answers") < lines.index("going on"), "setup pauses while she answers", lines)
    em.engine_busy = real
    put(CONTROL / "mode", "ok")
    put(MINE / "Fourth.gguf", gguf("qwen35moe", extra=b"fourth"))


def first_switch() -> None:
    """The first switch to a model is a test: load, answer, one tool call. Otherwise she keeps the old one."""
    replies: dict = {}
    asked: list = []

    class H(http.server.BaseHTTPRequestHandler):
        def _send(self, code, obj):
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            self._send(200, {"activity": {"in_flight": 0}, "last_timings": {"predicted_per_second": 96.4}})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append((self.headers["Authorization"], body))
            r = replies["tool" if body.get("tools") else "answer"]
            self._send(*(r if isinstance(r, tuple) else (200, {"choices": [{"message": r}]})))

        def log_message(self, *a):
            pass
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    settings = TMP / "settings.toml"
    settings.write_text(settings.read_text().replace("port = 9\n", f"port = {srv.server_port}\n"))
    e = em.load_settings()
    ident = by_title(e)["Fourth"]["name"]
    name = sm.run(e, ident, say=lambda _l: None)["model"]
    good = {"tool_calls": [{"function": {"name": "get_time", "arguments": '{"city": "Lisbon"}'}}]}
    started: list = []
    real, em.restart_engine = em.restart_engine, lambda _e, n, say=print: started.append(n)
    del os.environ["CERYS_NO_RESTART"]
    try:
        for what, answer, tool, needle in (
                ("fails to load", (500, {}), good, "error (500)"), ("answers nothing", {"content": " "}, good, "empty"),
                ("can't call tools", {"content": "ready"}, {"content": "It is noon."}, "can't use tools"),
                ("calls a tool with nonsense", {"content": "ready"},
                 {"tool_calls": [{"function": {"name": "get_time", "arguments": "{"}}]}, "can't use tools")):
            replies.update(answer=answer, tool=tool)
            started.clear()
            try:
                em.switch(em.load_settings(), name, say=lambda _l: None)
                check(False, f"a model that {what} is refused")
            except em.ModelError as err:
                check(needle in str(err) and "back on old" in str(err) and started == [name, "old"] and em.current_model() == "old",
                      f"a model that {what} leaves her on the old one", err)
            entry = next(m for m in lm.everything(em.load_settings()) if m["name"] == name)
            check(entry["status"] == "failed" and needle in entry["note"], "and is marked, with the reason", entry["note"])
            refused("a model that didn't work can't be picked", "didn't work", em.set_slot, em.load_settings(), 3, name)
            em.save_trial(name, None)
        check((CONF / "tried.json").stat().st_mode & 0o777 == 0o600, "the record of tests is owner-only")
        replies.update(answer={"content": "ready"}, tool=good)
        asked.clear()
        r = em.switch(em.load_settings(), name, say=lambda _l: None)
        check(em.current_model() == name and "96 tokens" in r["tested"], "a model that works is used, and its speed is said", r)
        check(len(asked) == 2 and asked[0][0] == "Bearer k123" and asked[0][1]["model"] == name, "the test is two fixed questions")
        asked.clear()
        em.switch(em.load_settings(), "old", say=lambda _l: None)
        em.switch(em.load_settings(), name, say=lambda _l: None)
        check(not asked, "a model that passed, or was in use before, isn't tested again", asked)
    finally:
        os.environ["CERYS_NO_RESTART"] = "1"
        em.restart_engine = real
        srv.shutdown()


if __name__ == "__main__":
    try:
        world()
        finding()
        setting_up()
        cancelling()
        first_switch()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    sys.exit(1 if failed else 0)
