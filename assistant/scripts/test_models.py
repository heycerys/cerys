"""Her models (scripts/engine_models.py, scripts/use_model.py; /model): one brain, one model. A fake Strata Terminal and
a fake pinned copy in a temp folder; never her real config, pin or engine (no restart, no network):
    .venv/bin/python scripts/test_models.py
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="cerys-models-"))
os.environ.update({
    "CERYS_SETTINGS": str(TMP / "settings.toml"),
    "CERYS_CONFIG_DIR": str(TMP / "conf"),
    "CERYS_REFLINK": "auto",          # temp folders may not do reflinks; production pins require them
    "CERYS_NO_RESTART": "1",         # no restart, no request to an engine; and the port below is a dead one
    "CERYS_OLLAMA_DIR": str(TMP / "ollama"), "CERYS_RUNNER_OLLAMA_URL": "http://127.0.0.1:9", "CERYS_RUNNER_OWN_PORTS": "",
    "CERYS_LLAMA_SERVER": str(TMP / "llama" / "llama-server"),
    "ASSISTANT_DATA_DIR": str(TMP / "data"),
    "ASSISTANT_WORKSPACE": str(TMP / "workspace"),
})
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import engine_check  # noqa: E402
import engine_models as em  # noqa: E402
import fake_elf  # noqa: E402
import model_store  # noqa: E402
import setup_engine  # noqa: E402

results: list[bool] = []


def check(ok: bool, what: str, detail: str = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({detail})"))


ROOT = TMP / "strata"                    # the owner's Strata Terminal (fake)
DATA = ROOT / "Strata-data"
PIN = TMP / "pin"                        # her pinned copy (fake)
CONF = TMP / "conf"
ENG = "0.1.81-linux-x86_64-cuda-cuda13"
ENG2 = "0.1.83-linux-x86_64-cuda-cuda13"


def put(path: Path, text: str | bytes = "x", mode: int = 0o644) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode())
    path.chmod(mode)
    return path


def component(folder: Path, cid: str, version: str) -> None:
    put(folder / "engine-component.json", json.dumps({"id": cid, "name": cid, "version": version,
                                                      "entrypoint": "strata"}))
    put(folder / "strata", fake_elf.elf(), 0o755)
    put(folder / "strata-vision", fake_elf.elf(), 0o755)
    put(folder / "libcudart.so.13", fake_elf.elf(uses=("socket",)))          # NVIDIA's own, which talks to the driver


def run_config(name: str, comp_id: str, vision_dir: Path, args: list, **extra) -> dict:
    cfg = {"exe": f"component:{comp_id}", "args": [str(a) for a in args], "cwd": str(ROOT / "terminal" / "0.1.82"),
           "tokenizer": str(DATA / "packs" / name / "tokenizer"), "model_name": name, "log": str(ROOT / "x.log"),
           "lib_dirs": [], "port": 8080, "gpu": 0,
           "vision": {"exe": str(vision_dir / "strata-vision"), "mmproj": str(args[-1]), "model": str(args[3]),
                      "gpu": False, "max_tokens": 300, "threads": 14}}
    cfg.update(extra)
    return cfg


def build_fake_world() -> None:
    put(TMP / "settings.toml", f'''[model]
name = "m35"
key_file = "{CONF}/engine.env"

[engine]
pin_dir = "{PIN}"
strata_root = "{ROOT}"
port = 9
internal_port = 8192
idle_unload_s = 1800
lazy = true
vision_threads = 6
vram_reserve_mib = 4352
''')
    for base in (ROOT / "terminal" / "0.1.82", PIN / "terminal"):
        put(base / "VERSION", "0.1.82\n")
        put(base / "data" / "expert-profile.bin", "profile")
    put(PIN / "MANIFEST.sha256", "")
    q4 = ROOT / "components" / "shapes" / "q4_lite" / "engine"
    component(q4 / ENG, "strata-q4-lite", "0.1.81")
    component(q4 / ENG2, "strata-q4-lite", "0.1.83")          # same version folder name as the main engine below
    component(ROOT / "components" / "engine" / ENG2, "strata-engine", "0.1.83")
    component(ROOT / "components" / ".updates" / "partial" / ENG2, "strata-engine", "0.1.99")   # half-downloaded
    # The 35B (its layout as the Terminal really writes it)
    m = DATA / "models" / "m35-model"
    for f in ("trunk.gguf", "trunk.gguf.prepared.json", "M35-UD-00002-of-00002.gguf", "profile-40x256.bin",
              "mmproj.gguf", "mmproj.gguf.done", "M35-GSQ-00001-of-00002.gguf"):
        put(m / f, f)
    put(DATA / "packs" / "m35" / "index.txt", "pack")
    put(DATA / "packs" / "m35" / "tokenizer" / "tokenizer.json", "{}")
    args35 = ["--pack", DATA / "packs" / "m35", "--native", m / "trunk.gguf", "--ple-gguf",
              m / "M35-UD-00002-of-00002.gguf", "--expert-profile", m / "profile-40x256.bin",
              "--vram-reserve-mib", "512", "--spec", "2", "--vision", m / "mmproj.gguf"]
    # the vision model must be the trunk: put it where run_config() looks (args[3])
    put(ROOT / "install" / "strata-m35.json",
        json.dumps(run_config("m35", "strata-q4-lite", q4 / ENG, args35, arch="qwen4exp_q4_lite",
                              shape_title="Qwen M35")))
    # The big one: split weights, a draft runtime folder, the Terminal's own expert profile, no arch
    b = DATA / "models" / "big-download" / "IQ3"
    put(b / "Big-00001-of-00002.gguf", "w1")
    put(b / "Big-00002-of-00002.gguf", "w2")
    put(DATA / "models" / "mmproj-big.gguf", "mm")
    put(DATA / "packs" / "big" / "index.txt", "pack")
    put(DATA / "packs" / "big" / "tokenizer" / "tokenizer.json", "{}")
    put(DATA / "mtp" / "rt" / "draft.bin", "draft")
    put(DATA / "mtp" / "rt" / "sub" / "more.bin", "more")
    argsbig = ["--pack", DATA / "packs" / "big", "--native", b / "Big-00001-of-00002.gguf", "--expert-profile",
               ROOT / "terminal" / "0.1.82" / "data" / "expert-profile.bin", "--mtp", DATA / "mtp" / "rt",
               "--spec", "4", DATA / "models" / "mmproj-big.gguf"]
    put(ROOT / "install" / "strata-big.json",
        json.dumps(run_config("big", "strata-engine", ROOT / "components" / "engine" / ENG2, argsbig,
                              display_name="Big Flash")))
    put(DATA / "models" / "never-run" / "w.gguf", "downloaded only")


def catalog_and_switching() -> None:
    e = em.load_settings()
    entries = em.catalog(e)
    names = [en["name"] for en in entries]
    check(names == ["big", "m35", "never-run"], "the catalog lists both set-up models, then the download", str(names))
    by = {en["name"]: en for en in entries}
    check(by["m35"]["status"] == "ready" and by["big"]["status"] == "ready", "set-up models are ready")
    check(by["never-run"]["status"] == "not_set_up" and "Strata Terminal" in by["never-run"]["note"],
          "a model never run in the Terminal says to set it up there")
    check(by["big"]["title"] == "Big Flash" and by["m35"]["title"] == "Qwen M35", "titles come from the Terminal")
    check(by["m35"]["default"] and not by["big"]["default"], "the default is [model] name")
    check(by["m35"]["size_bytes"] > 0, "sizes count the weights")

    try:
        em.switch(e, "3")
        check(False, "switching to a model that isn't set up is refused")
    except em.ModelError as err:
        check("Strata Terminal" in str(err), "switching to a model that isn't set up is refused", str(err))

    r = em.switch(e, "m35")
    cfg = json.loads((CONF / "engine.json").read_text())
    check(r["changed"] and r["model"] == "m35" and em.current_model() == "m35", "a switch records the model", str(r))
    check((CONF / "engine.json").stat().st_mode & 0o777 == 0o600 and CONF.stat().st_mode & 0o777 == 0o700,
          "engine.json 0600 in a 0700 folder")
    paths = em.run_config_paths(cfg)
    check(all(str(p).startswith(str(PIN)) for p in paths), "her engine reads only her pinned copy",
          str([p for p in paths if not str(p).startswith(str(PIN))]))
    check(all(p.exists() for p in paths), "everything it names was pinned")
    check(cfg["exe"] == str(PIN / "engine" / ENG / "strata"), "the 35B keeps its own engine", cfg["exe"])
    check(cfg["host"] == "127.0.0.1" and cfg["port"] == 8192 and cfg["strict_model"] and not cfg["api_monitor"]
          and cfg["lazy_load"] and cfg["idle_unload_s"] == 1800 and cfg["reasoning_effort"] == "none",
          "her own settings: loopback in its private network, strict name, no monitor, lazy, idle unload")
    i = cfg["args"].index("--vram-reserve-mib")
    check(cfg["args"][i + 1] == "4352", "her vram_reserve_mib overrides the Terminal's", cfg["args"][i + 1])
    check(cfg["vision"]["threads"] == 6 and cfg["arch"] == "qwen4exp_q4_lite", "vision threads and arch")
    t = json.loads((ROOT / "install" / "strata-m35.json").read_text())
    t["vision"]["gpu"] = True
    check(em.build_run_config(e, t)[0]["vision"]["gpu"] is True, "the Terminal's vision gpu setting is kept, not forced off")
    models = PIN / "models" / "m35-model"
    check((models / "trunk.gguf.prepared.json").exists() and not (models / "mmproj.gguf.done").exists()
          and not (models / "M35-GSQ-00001-of-00002.gguf").exists(),
          "a model's prepared sidecar is pinned; markers and unrelated files are not")
    modes = {p.stat().st_mode & 0o077 for sub in ("models", "packs", "engine", "install")
             for p in [PIN / sub, *(PIN / sub).rglob("*")] if not p.is_symlink()}
    check(modes == {0}, "the pinned copy is owner-only", str(modes))
    check((PIN / "install" / "strata-m35.json").exists(), "the Terminal's run config is kept in the pin")

    r = em.switch(e, "1")                                    # by number, as /model shows it
    cfg = json.loads((CONF / "engine.json").read_text())
    check(r["model"] == "big" and r["previous"] == "m35", "switching by number", str(r))
    check(cfg["exe"] == str(PIN / "engine" / ENG2 / "strata"), "the big model gets its own engine", cfg["exe"])
    check((PIN / "models" / "big-download" / "IQ3" / "Big-00002-of-00002.gguf").exists(),
          "the other part of a split model is pinned too")
    check((PIN / "mtp" / "rt" / "sub" / "more.bin").exists(), "the draft runtime folder is pinned whole")
    i = cfg["args"].index("--expert-profile")
    check(cfg["args"][i + 1] == str(PIN / "terminal" / "data" / "expert-profile.bin"),
          "the Terminal's own data maps to her pinned Terminal", cfg["args"][i + 1])
    check("arch" not in cfg, "no arch key when the Terminal sets none")
    check(not (PIN / "engine" / ENG2 / ".." / "0.1.99").exists() and
          json.loads((PIN / "engine" / ENG2 / "engine-component.json").read_text())["version"] == "0.1.83",
          "a half-downloaded engine is never used")
    check(em.previous_model() == "m35", "the model before is kept for undo")

    r = em.switch(e, "big")
    check(not r["changed"], "switching to the current model changes nothing")
    r = em.switch(e, em.previous_model())
    check(r["model"] == "m35" and em.current_model() == "m35", "undo goes back")

    # Same version folder name, another component: it must not overwrite the pinned main engine
    q4 = ROOT / "components" / "shapes" / "q4_lite" / "engine" / ENG2
    t = json.loads((ROOT / "install" / "strata-m35.json").read_text())
    t["model_name"] = "m35-new"
    t["vision"]["exe"] = str(q4 / "strata-vision")
    put(ROOT / "install" / "strata-m35-new.json", json.dumps(t))
    em.switch(e, "m35-new")
    cfg = json.loads((CONF / "engine.json").read_text())
    check(cfg["exe"] == str(PIN / "engine" / f"strata-q4-lite-{ENG2}" / "strata"),
          "two engines with the same version folder are pinned side by side", cfg["exe"])
    check(json.loads((PIN / "engine" / ENG2 / "engine-component.json").read_text())["id"] == "strata-engine",
          "the main engine is untouched")

    # The manifest covers what was pinned, and catches a change
    check(setup_engine.verify(PIN), "the manifest matches the pinned copy")
    w = PIN / "models" / "big-download" / "IQ3" / "Big-00001-of-00002.gguf"
    w.write_text("tampered")
    check(not setup_engine.verify(PIN), "a changed pinned file is caught")
    w.write_text("w1")


def refusals() -> None:
    e = em.load_settings()
    t = json.loads((ROOT / "install" / "strata-m35.json").read_text())
    t.update(model_name="sneaky", args=t["args"] + ["--extra", "/etc/passwd"])
    put(ROOT / "install" / "strata-sneaky.json", json.dumps(t))
    t2 = json.loads((ROOT / "install" / "strata-m35.json").read_text())
    put(ROOT / "terminal" / "0.1.90" / "VERSION", "0.1.90\n")
    t2.update(model_name="newer", cwd=str(ROOT / "terminal" / "0.1.90"))
    put(ROOT / "install" / "strata-newer.json", json.dumps(t2))
    by = {en["name"]: en for en in em.catalog(e)}
    check(by["sneaky"]["status"] == "unusable" and "/etc/passwd" in by["sneaky"]["note"],
          "a run config naming a path outside Strata's files is refused", by["sneaky"]["note"])
    check(by["newer"]["status"] == "ready" and by["newer"]["strata"] == "0.1.90" and not by["newer"]["pinned"],
          "a model set up by a newer Strata than her copy can be used too", by["newer"])
    t3 = dict(t2, model_name="orphan", cwd=str(ROOT / "terminal" / "0.1.70"))
    put(ROOT / "install" / "strata-orphan.json", json.dumps(t3))
    row = {en["name"]: en for en in em.catalog(e)}["orphan"]
    check(row["status"] == "unusable" and "0.1.70" in row["note"] and "set it up again in Strata" in row["note"] and "/" not in row["note"],
          "one whose Strata is gone says so in plain words", row["note"])
    (ROOT / "install" / "strata-orphan.json").unlink()
    try:
        em.switch(e, "sneaky")
        check(False, "switching to a refused model fails")
    except em.ModelError:
        check(True, "switching to a refused model fails")
    with em.switch_lock():
        try:
            em.switch(e, "big")
            check(False, "one switch at a time")
        except em.ModelError as err:
            check("another model switch" in str(err), "one switch at a time", str(err))
    try:
        em.resolve("m3", em.catalog(e))
        check(False, "an ambiguous name is refused")
    except em.ModelError as err:
        check("matches" in str(err), "an ambiguous name is refused", str(err))


def cli_and_brain() -> None:
    py = sys.executable
    r = subprocess.run([py, str(HERE / "use_model.py"), "--json"], capture_output=True, text=True, env=os.environ)
    data = json.loads(r.stdout)
    check(r.returncode == 0 and data["ok"] and data["current"] == "m35-new" and data["default"] == "m35",
          "use_model.py --json lists for the desk", r.stderr[-200:])
    r = subprocess.run([py, str(HERE / "use_model.py"), "--json", "--default"], capture_output=True, text=True,
                       env=os.environ)
    data = json.loads(r.stdout)
    check(r.returncode == 0 and data["model"] == "m35" and data["changed"], "use_model.py --default", r.stdout)
    r = subprocess.run([py, str(HERE / "use_model.py"), "--json", "never-run"], capture_output=True, text=True,
                       env=os.environ)
    data = json.loads(r.stdout)
    check(r.returncode == 1 and not data["ok"] and "Strata Terminal" in data["error"],
          "use_model.py reports a refusal as JSON", r.stdout)

    from server import llm                                   # the brain follows engine.json, no restart
    old = dict(llm.M)
    try:
        llm.M["key_file"] = str(CONF / "engine.env")
        check(llm.model_name() == "m35", "the brain asks for the model her engine runs", llm.model_name())
        em.switch(em.load_settings(), "big")
        check(llm.model_name() == "big", "the brain follows a switch made elsewhere", llm.model_name())
        llm.M["base_url"] = "http://127.0.0.1:11434/v1"
        check(llm.model_name() == llm.M["name"], "on Ollama the brain uses [model] name")
    finally:
        llm.M.clear()
        llm.M.update(old)


def new_terminal_layout_and_slots() -> None:
    # Strata 0.1.84 moved the Terminal to components/control/<version>: its own data still maps to her pinned Terminal
    ctl = ROOT / "components" / "control" / "0.1.82"
    put(ctl / "VERSION", "0.1.82\n")
    put(ctl / "data" / "expert-profile.bin", "profile")
    t = json.loads((ROOT / "install" / "strata-big.json").read_text())
    t["args"] = [str(ctl / "data" / "expert-profile.bin") if a.endswith("expert-profile.bin") else a for a in t["args"]]
    t.update(model_name="big-ctl", cwd=str(ctl))
    put(ROOT / "install" / "strata-big-ctl.json", json.dumps(t))
    ctl2 = ROOT / "components" / "control" / "0.1.90"
    put(ctl2 / "VERSION", "0.1.90\n")
    put(ROOT / "install" / "strata-big-ctl-new.json", json.dumps(dict(t, model_name="big-ctl-new", cwd=str(ctl2))))
    e = em.load_settings()
    by = {en["name"]: en for en in em.catalog(e)}
    check(by["big-ctl"]["status"] == "ready", "a model set up by the moved Terminal is usable", by["big-ctl"]["note"])
    check(by["big-ctl-new"]["status"] == "unusable" and "0.1.82" in by["big-ctl-new"]["note"] and "0.1.90" in by["big-ctl-new"]["note"],
          "a run config that mixes two versions of Strata is refused", by["big-ctl-new"]["note"])
    cfg, _, _ = em.build_run_config(e, t)
    i = cfg["args"].index("--expert-profile")
    check(cfg["args"][i + 1] == str(PIN / "terminal" / "data" / "expert-profile.bin"),
          "components/control/<version> maps to her pinned Terminal", cfg["args"][i + 1])

    # Slots: /model shows exactly these, in this order, whatever else the Terminal has
    settings = TMP / "settings.toml"
    before = settings.read_text()
    settings.write_text(before.replace("[engine]\n", '[engine]\nslots = ["m35", "big", "gone"]\n'))
    try:
        e = em.load_settings()
        entries = em.catalog(e)
        check([en["name"] for en in entries] == ["m35", "big", "gone"], "slots fix the list and its order",
              str([en["name"] for en in entries]))
        check(entries[2]["status"] == "missing" and "slots" in entries[2]["note"],
              "a slot naming a model the Terminal lacks says so", entries[2]["note"])
        check(len(em.catalog(e, all_models=True)) > 3, "all_models lists every model anyway")
        r = em.switch(e, "2")
        check(r["model"] == "big", "a number is a slot", str(r))
        r = em.switch(e, "1")
        check(r["model"] == "m35", "slot 1", str(r))
        r = em.switch(e, "big-ctl")
        check(r["model"] == "big-ctl", "a model outside the slots can still be named (undo, a test)", str(r))
        try:
            em.switch(e, "4")
            check(False, "a number past the slots is refused")
        except em.ModelError:
            check(True, "a number past the slots is refused")
        try:
            em.switch(e, "3")
            check(False, "an empty slot can't be switched to")
        except em.ModelError as err:
            check("slots" in str(err), "an empty slot can't be switched to", str(err))
        r = subprocess.run([sys.executable, str(HERE / "use_model.py"), "--all"], capture_output=True, text=True,
                           env=os.environ)
        check(r.returncode == 0 and "big-ctl" in r.stdout and "never-run" in r.stdout,
              "use_model.py --all lists every model", r.stdout[-300:] + r.stderr[-200:])
    finally:
        settings.write_text(before)


def control_vector() -> None:
    # The Coder with the experimental speed projection: setup writes "--control-vector-scaled <vector>.gguf:1.0"
    ctl = ROOT / "components" / "control" / "0.1.82"
    vec = put(ctl / "data" / "experimental-speed-projection" / "v.gguf", "vector")
    t = json.loads((ROOT / "install" / "strata-big.json").read_text())
    t["args"] = t["args"] + ["--control-vector-scaled", f"{vec}:1.0", "--control-vector-layer-range", "4", "44",
                             "--cvec-mode", "project", "--cvec-dir", "per-layer"]
    put(ROOT / "install" / "strata-coder.json", json.dumps(dict(t, model_name="coder")))
    e = em.load_settings()
    by = {en["name"]: en for en in em.catalog(e)}
    check(by["coder"]["status"] == "ready", "a model with a scaled control vector is usable", by["coder"]["note"])
    r = em.switch(e, "coder")
    cfg = json.loads((CONF / "engine.json").read_text())
    i = cfg["args"].index("--control-vector-scaled")
    pinned = PIN / "terminal" / "data" / "experimental-speed-projection" / "v.gguf"
    check(r["model"] == "coder" and cfg["args"][i + 1] == f"{pinned}:1.0",
          "the vector maps to her pinned Terminal and keeps its scale", cfg["args"][i + 1])
    check(pinned.read_text() == "vector", "the vector file itself is pinned")
    check(pinned in em.run_config_paths(cfg) and not any(str(p).endswith(":1.0") for p in em.run_config_paths(cfg)),
          "the files a run config names count the vector, not 'FILE:SCALE'")
    check(cfg["args"][i + 2:i + 9] == ["--control-vector-layer-range", "4", "44", "--cvec-mode", "project",
                                       "--cvec-dir", "per-layer"], "the vector's other flags pass unchanged")
    check(setup_engine.verify(PIN), "the manifest covers the pinned vector")
    t2 = dict(t, model_name="coder-sneaky")
    t2["args"] = [a if not a.endswith(":1.0") else "/etc/passwd:1.0,/" + a.lstrip("/") for a in t["args"]]
    put(ROOT / "install" / "strata-coder-sneaky.json", json.dumps(t2))
    by = {en["name"]: en for en in em.catalog(em.load_settings())}
    check(by["coder-sneaky"]["status"] == "unusable" and "/etc/passwd" in by["coder-sneaky"]["note"],
          "a scaled vector outside Strata's files is refused", by["coder-sneaky"]["note"])


def saved_slots() -> None:
    """slots.json: the choices made in Cerys Desktop's Settings."""
    settings = TMP / "settings.toml"
    before = settings.read_text()
    settings.write_text(before.replace("[engine]\n", '[engine]\nslots = ["m35", "big", "gone"]\n'))
    path = CONF / "slots.json"

    def refused(what: str, needle: str, *a, **k) -> None:
        kept = path.read_bytes() if path.exists() else None
        engine = (CONF / "engine.json").read_bytes()
        try:
            em.set_slot(em.load_settings(), *a, **k)
            check(False, what)
        except em.ModelError as err:
            same = (path.read_bytes() if path.exists() else None) == kept and (CONF / "engine.json").read_bytes() == engine
            check(needle in str(err) and same, what, str(err))
    try:
        em.switch(em.load_settings(), "m35")
        engine = (CONF / "engine.json").read_bytes()
        check(not path.exists() and [s["name"] for s in em.load_settings()["slots"]] == ["m35", "big", "gone"],
              "without slots.json, settings.toml decides")
        r = em.set_slot(em.load_settings(), 3, "coder")
        check(r["changed"] and [en["name"] for en in em.catalog(em.load_settings())] == ["m35", "big", "coder"],
              "a slot is saved, and /model's list follows", str(r))
        check((CONF / "engine.json").read_bytes() == engine, "changing an inactive slot leaves her engine alone")
        check(path.stat().st_mode & 0o777 == 0o600 and "slots" not in before, "slots.json is owner-only, settings.toml untouched")
        check(json.loads(path.read_text())["slots"][2] == {"kind": "strata", "name": "coder"}, "a slot keeps its kind")
        refused("one model can't be in two slots", "already in slot 1", 2, "m35")
        refused("a model that isn't set up can't be in a slot", "Terminal", 2, "never-run")
        refused("an unknown model can't be in a slot", "no model named", 2, "nope")
        refused("a fourth slot is refused", "3 slots", 4, "big")
        refused("the active slot isn't changed without saying so", "switches her", 1, "big-ctl")
        refused("the active slot can't be emptied", "she runs this model", 1, None)
        em.set_slot(em.load_settings(), 2, None)
        entries = em.catalog(em.load_settings())
        check(entries[1]["status"] == "empty" and entries[2]["name"] == "coder", "an empty slot keeps the others' numbers")
        try:
            em.switch(em.load_settings(), "2")
            check(False, "an empty slot can't be made active")
        except em.ModelError as err:
            check("slot 2 is empty" in str(err), "an empty slot can't be made active", str(err))
        r = em.set_slot(em.load_settings(), 1, "big", activate=True)
        check(em.current_model() == "big" and em.catalog(em.load_settings())[0]["current"], "changing the active slot switches her")
        for bad in ("not json", '{"slots": 3}', '{"slots": [1, 2]}', "[]"):
            path.write_text(bad)
            check([s["name"] for s in em.load_settings()["slots"]] == ["m35", "big", "gone"], f"a damaged slots.json is ignored: {bad}")
        path.write_text(json.dumps({"slots": [{"kind": "magic", "name": "m35"}, {"kind": "strata", "name": "a\nb"},
                                              {"kind": "strata", "name": "big"}]}))
        check(em.load_settings()["slots"] == [None, None, {"kind": "strata", "name": "big"}], "a slot of an unknown kind is empty")
        r = subprocess.run([sys.executable, str(HERE / "use_model.py"), "--json", "--slots"], capture_output=True, text=True,
                           env=os.environ)
        d = json.loads(r.stdout)
        check(d["current"] == "big" and len(d["slots"]) == 3 and len(d["models"]) > 3, "use_model.py --slots", r.stderr[-200:])
        r = subprocess.run([sys.executable, str(HERE / "use_model.py"), "--json", "--set-slot", "1", "m35"],
                           capture_output=True, text=True, env=os.environ)
        check(json.loads(r.stdout)["ok"] and em.load_settings()["slots"][0]["name"] == "m35", "use_model.py --set-slot", r.stdout)
    finally:
        settings.write_text(before)
        path.unlink(missing_ok=True)


def failed_switches() -> None:
    """A switch that goes wrong leaves her on the model she had."""
    e = em.load_settings()
    em.switch(e, "big")
    em.switch(e, "m35")                                     # so there is an earlier model to go back to
    files = {n: (CONF / n).read_bytes() for n in ("engine.json", "engine.prev.json")}
    real, real_busy, started = em.restart_engine, em.engine_busy, []

    def same() -> bool:
        return all((CONF / n).read_bytes() == b for n, b in files.items())

    def restart(fail):
        def run(_e, name, say=print):
            started.append(name)
            if name in fail:
                raise em.ModelError("her engine didn't answer")
        return run
    try:
        em.restart_engine = restart({"big"})
        try:
            em.switch(e, "big")
            check(False, "a failed restart is an error")
        except em.ModelError as err:
            check(same() and started == ["big", "m35"] and "back on m35" in str(err), "a failed restart puts the old model back", str(err))
        check(em.previous_model() == "big" and em.current_model() == "m35", "undo still means the same after a failed switch")
        em.restart_engine = restart({"big", "m35"})
        try:
            em.switch(e, "big")
            check(False, "a failed way back is an error")
        except em.ModelError as err:
            check(same() and "either" in str(err), "if the way back fails too, it says so and the choice stays", str(err))

        def interrupted(_e, name, say=print):
            if name == "big":
                raise KeyboardInterrupt
        em.restart_engine = interrupted
        try:
            em.switch(e, "big")
            check(False, "an interrupted switch stops")
        except KeyboardInterrupt:
            check(same(), "an interrupted switch puts the old model back")
        settings = TMP / "settings.toml"
        before = settings.read_text()
        settings.write_text(before.replace("[engine]\n", '[engine]\nslots = ["m35", "coder"]\n'))
        em.restart_engine = restart({"big"})
        try:
            em.set_slot(em.load_settings(), 1, "big", activate=True)
            check(False, "a slot whose switch failed is an error")
        except em.ModelError:
            check(same() and not (CONF / "slots.json").exists(), "a slot whose switch failed isn't changed")
        finally:
            settings.write_text(before)

        em.engine_busy = lambda _e: True
        started.clear()
        try:
            em.switch(e, "big")
            check(False, "no switch while she answers")
        except em.ModelError as err:
            check(same() and not started and "answering" in str(err), "no switch while she answers", str(err))
        answers = iter([False, True, True, False])           # starts an answer while the model is being copied
        em.engine_busy = lambda _e: next(answers, False)
        em.restart_engine = restart(set())
        lines = []
        real_sleep, em.time.sleep = em.time.sleep, lambda s: None
        try:
            em.switch(e, "big", say=lines.append)
        finally:
            em.time.sleep = real_sleep
        check(started == ["big"] and any("waiting" in line for line in lines), "a switch waits for an answer that began meanwhile")
    finally:
        em.restart_engine, em.engine_busy = real, real_busy
        em.switch(e, "m35")


NEW = "0.1.96"                            # a newer Strata; its engine for the new family has a number of its own
GLIM = "0.1.94-linux-x86_64-cuda-cuda13"


def link() -> str:
    return os.readlink(TMP / "current") if (TMP / "current").is_symlink() else ""


def new_family(name: str = "glim", engine: bytes | None = None, version: str = NEW, comp: str = GLIM) -> dict:
    """A model of a newer kind, as Strata 0.1.96 writes it: --ctx, no "vision", and settings that begin with the family's name."""
    ctl = ROOT / "components" / "control" / version
    put(ctl / "VERSION", version + "\n")
    put(ctl / "serve" / "server.py", "server")
    put(ctl / "python" / "bin" / "python3.12", "python", 0o755)
    if not (ctl / "python" / "bin" / "python3").is_symlink():
        (ctl / "python" / "bin" / "python3").symlink_to("python3.12")
    folder = ROOT / "components" / "shapes" / name / "engine" / comp
    put(folder / "engine-component.json", json.dumps({"id": f"strata-{name}", "version": comp.split("-")[0], "entrypoint": f"strata-{name}"}))
    put(folder / f"strata-{name}", engine if engine is not None else fake_elf.elf(), 0o755)
    m = DATA / "models" / name
    for f in ("w.gguf", "draft.gguf", "eyes.strata", "plan.bin"):
        put(m / f, f"{name} {f}")
    put(DATA / "packs" / name / "tokenizer" / "tokenizer.json", "{}")
    cfg = {"exe": f"component:strata-{name}", "cwd": str(ctl), "model_name": name, "arch": f"muse-{name}", "family": name, "lib_dirs": [], "gpu": 0,
           "args": ["--model", str(m / "w.gguf"), "--ctx", "131072", "--vision", str(m / "eyes.strata")],
           "tokenizer": str(DATA / "packs" / name / "tokenizer"), "drafting": "off", "shape_title": f"New {name.title()} 30B",
           f"{name}_draft": str(m / "draft.gguf"), f"{name}_vision_device": "cpu", f"{name}_ram_gib": 1.62,
           f"{name}_plan": {"words": "x", "file": str(m / "plan.bin")},
           "sampling": {"temperature": 1.0, "top_k": 64, "note": "x"}, "user_secret": "/etc/passwd"}
    put(ROOT / "install" / f"strata-{name}.json", json.dumps(cfg))
    return cfg


class Tried:
    """A switch with its test, without an engine: restarts are noted, and the test ends as it is told."""

    def __init__(self, fail_restart=(), fail_test: str = ""):
        self.restarts, self.tests, self.fail_restart, self.fail_test = [], [], set(fail_restart), fail_test

    def __enter__(self):
        self.real = em.restart_engine, em.try_model, em.engine_busy, em.runners.make_room
        em.restart_engine, em.try_model = self._restart, self._test
        em.engine_busy, em.runners.make_room = lambda _e: False, lambda *_a: None
        del os.environ["CERYS_NO_RESTART"]
        return self

    def _restart(self, _e, name, say=print):
        self.restarts.append((name, link()))          # what the service would start
        if name in self.fail_restart:
            raise em.ModelError("her engine didn't answer")

    def _test(self, _e, name, say=print):
        self.tests.append(name)
        if self.fail_test:
            raise em.ModelError(self.fail_test)
        return "it works"

    def __exit__(self, *_a):
        em.restart_engine, em.try_model, em.engine_busy, em.runners.make_room = self.real
        os.environ["CERYS_NO_RESTART"] = "1"


def quiet(_line: str) -> None:
    pass


def side_by_side() -> None:
    """One copy for each Strata version; a model runs in the copy of its own."""
    HERS = TMP / f"strata-{NEW}"
    e = em.load_settings()
    em.switch(e, "big", say=quiet)
    em.switch(e, "m35", say=quiet)
    old = {str(p): p.read_bytes() for p in (PIN / "terminal").rglob("*") if p.is_file()}
    new_family()
    row = {en["name"]: en for en in em.catalog(e)}["glim"]
    check(row["status"] == "ready" and row["strata"] == NEW and not row["tested"] and "tested" in row["first"] and not row["note"],
          "a model of a newer Strata is ready for one click, and says what the first time does", row)
    check(not HERS.exists() and link() == "pin", "listing it copies nothing", link())

    lines: list = []
    with Tried() as t:
        r = em.switch(em.load_settings(), "glim", say=lines.append)
        check(r["model"] == "glim" and r["tested"] == "it works" and t.tests == ["glim"] and t.restarts == [("glim", f"strata-{NEW}")],
              "one click copies its Strata, sets the link before the restart, and tests it", (r, t.restarts))
        cfg = json.loads((CONF / "engine.json").read_text())
        paths = em.run_config_paths(cfg)
        check(all(HERS in p.parents and p.exists() for p in paths) and cfg["cwd"] == str(HERS / "terminal"), "everything it names is in the new copy", paths)
        check(cfg["exe"] == str(HERS / "engine" / GLIM / "strata-glim"), "with its own engine, whose number isn't Strata's", cfg["exe"])
        check(cfg["family"] == "glim" and cfg["glim_draft"] == str(HERS / "models" / "glim" / "draft.gguf") and cfg["glim_vision_device"] == "cpu"
              and cfg["glim_ram_gib"] == 1.62 and cfg["glim_plan"] == {"words": "x", "file": str(HERS / "models" / "glim" / "plan.bin")}
              and cfg["sampling"] == {"temperature": 1.0, "top_k": 64}, "the family's own settings come along, mapped, including dict plans", cfg)
        check("user_secret" not in cfg, "and nothing else does")
        check((HERS / "models" / "glim" / "plan.bin").exists(), "a path inside a family dict is pinned too")
        check(cfg["vram_reserve_mib"] == 4352, "her room on the card counts for it too")
        model_store.set_pref("glim", think="low")
        try:
            check(em.build_run_config(e, em.her_configs(e)["glim"][1])[0].get("reasoning_effort") == "low",
                  "the engine's default thinking level follows the model's own preference")
        finally:
            model_store.set_pref("glim", think=None)
        for label, tcfg in (("qwen4", em.her_configs(e)["m35"][1]),
                            ("glimmer", em.her_configs(e)["glim"][1]),
                            ("nemochonk", {**em.her_configs(e)["glim"][1], "model_name": "nemo", "family": "nemochonk"})):
            model_store.set_pref(tcfg["model_name"], think="medium")
            try:
                check(em.build_run_config(e, tcfg)[0].get("reasoning_effort") == "medium",
                      f"{label}: medium stays medium for the engine to map per family")
            finally:
                model_store.set_pref(tcfg["model_name"], think=None)
        env = lambda **more: em.build_run_config({**em.load_settings(), **more}, em.her_configs(e)["glim"][1])[0].get("env")  # noqa: E731
        check(env() == {"STRATA_RAM_KEEP_GIB": "6"} and env(ram_keep_gb=10) == {"STRATA_RAM_KEEP_GIB": "10"} and env(ram_keep_gb=0) is None,
              "some memory stays free for the rest of the computer", env())
        check("env" not in em.build_run_config(e, em.her_configs(e)["m35"][1])[0], "the older kinds are started exactly as before")
        check(em.window_of(cfg) == 131072, "its window is known, though the flag has another name")
        check((HERS / "terminal" / "python" / "bin" / "python3").is_symlink() and (HERS / "terminal" / "serve" / "server.py").exists(), "the copy has the Terminal in it")
        modes = {p.stat().st_mode & 0o077 for p in [HERS, *HERS.rglob("*")] if not p.is_symlink()}
        check(modes == {0} and (HERS / "home").is_dir() and (HERS / "state").is_dir(), "it is owner-only, with a home and a state of its own", modes)
        check(setup_engine.verify(HERS), "and has its list of sums")
        check({str(p): p.read_bytes() for p in (PIN / "terminal").rglob("*") if p.is_file()} == old, "her older copy is untouched")
        check(set(em.her_copies(e)) == {"0.1.82", NEW}, "she has two copies now", em.her_copies(e))

        t.restarts.clear()
        em.switch(em.load_settings(), "m35", say=quiet)
        em.switch(em.load_settings(), em.previous_model(), say=quiet)          # /model undo
        em.switch(em.load_settings(), "big", say=quiet)
        em.switch(em.load_settings(), em.previous_model(), say=quiet)
        check(t.restarts == [("m35", "pin"), ("glim", f"strata-{NEW}"), ("big", "pin"), ("glim", f"strata-{NEW}")] and t.tests == ["glim"],
              "there and back, and undo: each time the right copy, and no second test", t.restarts)
        em.switch(em.load_settings(), "m35", say=quiet)

    new_family("late")
    with Tried() as t:
        em.engine_busy = lambda _e: bool(list(HERS.glob("models/late/*")))          # she starts an answer while it is being copied
        real_wait, em._wait_until_idle = em._wait_until_idle, lambda *_a: (_ for _ in ()).throw(em.ModelError("she is still answering"))
        try:
            em.switch(em.load_settings(), "late", say=quiet)
        except em.ModelError:
            pass
        em._wait_until_idle, em.engine_busy = real_wait, lambda _e: False
        check((HERS / "models" / "late" / "w.gguf").exists() and em.current_model() == "m35" and not t.tests, "a switch that ends after the copying changes nothing")
        em.switch(em.load_settings(), "late", say=quiet)
        check(t.tests == ["late"], "and a model that was only copied is still tested on its first use", t.tests)
        em.switch(em.load_settings(), "big", say=quiet)
        em.switch(em.load_settings(), "m35", say=quiet)

    files = {n: (CONF / n).read_bytes() for n in ("engine.json", "engine.prev.json")}
    same = lambda: link() == "pin" and all((CONF / n).read_bytes() == b for n, b in files.items())  # noqa: E731
    with Tried(fail_restart={"glim"}) as t:
        try:
            em.switch(em.load_settings(), "glim", say=quiet)
            check(False, "a switch to the other copy that fails is an error")
        except em.ModelError as err:
            check(same() and t.restarts == [("glim", f"strata-{NEW}"), ("m35", "pin")] and "back on m35" in str(err), "a failed switch goes back to the older copy", t.restarts)

        def stopped(_e, name, say=print):
            if name == "glim":
                raise KeyboardInterrupt
        em.restart_engine = stopped
        try:
            em.switch(em.load_settings(), "glim", say=quiet)
            check(False, "an interrupted one stops")
        except KeyboardInterrupt:
            check(same(), "so does an interrupted one")
    (TMP / "current").unlink()
    (TMP / "current").mkdir()
    try:
        em.switch(em.load_settings(), "glim", say=quiet)
        check(False, "a folder where the link belongs is said")
    except em.ModelError as err:
        check("in the way" in str(err) and (CONF / "engine.json").read_bytes() == files["engine.json"], "a folder where the link belongs is said, and nothing changes", str(err))
    (TMP / "current").rmdir()
    em.switch(em.load_settings(), "m35", say=quiet)
    check(link() == "pin", "a link that is gone is set again, even without a switch")


def engines_with_network() -> None:
    """Every engine is checked when it is copied, whatever its number."""
    bad = {"loads": fake_elf.elf(libs=("libc.so.6", "libcurl.so.4")), "uses": fake_elf.elf(uses=("printf", "connect")),
           "contains": fake_elf.elf(inside=b"\0https://example.org/up\0"), "checked": b"\x7fELF broken", "no program": b"#!/bin/sh\n"}
    for word, data in bad.items():
        folder = TMP / "engines-to-check" / word
        put(folder / "strata", data, 0o755)
        found = engine_check.findings(folder)
        check(len(found) == 1 and word in found[0], f"an engine is refused: {found}", found)
    put(TMP / "engines-to-check" / "fine" / "strata", fake_elf.elf(inside=b"see http:// and the docs"), 0o755)
    put(TMP / "engines-to-check" / "fine" / "libcudart.so.13", fake_elf.elf(uses=("socket",)))
    check(engine_check.findings(TMP / "engines-to-check" / "fine") == [], "one without anything of the kind passes; NVIDIA's libraries are known")
    put(TMP / "engines-to-check" / "fine" / "serve" / "server.py", "import socket\nsocket.socket()\n")
    check(engine_check.findings(TMP / "engines-to-check" / "fine") == [],
          "the check is ELF-only: Python source is left to the unit's PrivateNetwork=yes")
    put(TMP / "engines-to-check" / "fine" / "libhelper.so", fake_elf.elf(uses=("socket",)))
    check(engine_check.findings(TMP / "engines-to-check" / "fine") == ["libhelper.so uses socket()"], "another library beside it isn't")

    new_family("spy", engine=fake_elf.elf(uses=("connect",)))
    before = (CONF / "engine.json").read_bytes(), link()
    with Tried() as t:
        try:
            em.switch(em.load_settings(), "spy", say=quiet)
            check(False, "a model whose engine could use the network is refused")
        except em.ModelError as err:
            check("could use the network" in str(err) and "connect()" in str(err) and not t.restarts, "a model whose engine could use the network is refused", str(err))
        copy = TMP / f"strata-{NEW}"
        check(((CONF / "engine.json").read_bytes(), link()) == before and not list(copy.glob("engine/*pinning*")) and not (copy / "models" / "spy").exists(),
              "she keeps her model, and nothing of it is copied")
        row = {en["name"]: en for en in em.catalog(em.load_settings())}["spy"]
        check(row["status"] == "failed" and "could use the network" in row["note"], "the list says why", row["note"])
        new_family("spy", version="0.1.98", comp="0.1.98-linux")             # Strata brings a better one, and the model is set up again
        em.save_trial("spy", None)
        em.switch(em.load_settings(), "spy", say=quiet)
        check(link() == "strata-0.1.98" and em.current_model() == "spy", "a repaired one works on the next try, in its own copy", link())

        with_test = Tried(fail_test="it answers, but it can't use tools, and Cerys needs them")
    new_family("mute")
    with with_test as t:
        try:
            em.switch(em.load_settings(), "mute", say=quiet)
            check(False, "a new model that can't use tools is refused")
        except em.ModelError as err:
            check("back on spy" in str(err) and link() == "strata-0.1.98" and em.current_model() == "spy", "a new model that can't use tools is refused, and the link goes back", str(err))
    new_family("mute", version="0.1.98", comp="0.1.98-linux")
    em.save_trial("mute", None)
    check({en["name"]: en for en in em.catalog(em.load_settings())}["mute"]["strata"] == "0.1.98", "set up anew after that, the new one counts")


def strata_moves_on() -> None:
    """Strata updates itself and clears away old versions: what she has keeps working as it is."""
    e = em.load_settings()
    em.switch(e, "glim", say=quiet)
    exe = json.loads((CONF / "engine.json").read_text())["exe"]
    component(ROOT / "components" / "shapes" / "glim" / "engine" / "0.1.99-linux", "strata-glim", "0.1.99")
    row = {en["name"]: en for en in em.catalog(e)}["glim"]
    em.switch(e, "m35", say=quiet)
    em.switch(e, "glim", say=quiet)
    check(row["pinned"] and json.loads((CONF / "engine.json").read_text())["exe"] == exe, "a newer engine in Strata doesn't change hers", exe)
    away = TMP / "cleared-away"
    away.mkdir()
    for n, gone in enumerate((ROOT / "components" / "control", ROOT / "components" / "shapes", ROOT / "components" / "engine", ROOT / "terminal", ROOT / "install")):
        os.rename(gone, away / str(n))
    try:
        by = {en["name"]: en for en in em.catalog(em.load_settings())}
        check(all(by[n]["status"] == "ready" and by[n]["pinned"] for n in ("m35", "m35-new", "big", "big-ctl", "coder", "glim")),
              "without any Strata, all she has used stays ready", {n: (r["status"], r["note"]) for n, r in by.items()})
        for name, copy in (("m35", "pin"), ("m35-new", "pin"), ("big-ctl", "pin"), ("coder", "pin"), ("glim", f"strata-{NEW}")):
            em.switch(em.load_settings(), name, say=quiet)
            check(em.current_model() == name and link() == copy, f"and she can switch to it: {name}", link())
    finally:
        for n, gone in enumerate((ROOT / "components" / "control", ROOT / "components" / "shapes", ROOT / "components" / "engine", ROOT / "terminal", ROOT / "install")):
            os.rename(away / str(n), gone)


def full_copies() -> None:
    """A disk that can't share files: the copy takes room, so it is said first, and must fit."""
    new_family("wide")
    real = em.shares_files, em.BIG, em.shutil.disk_usage
    em.shares_files, em.BIG = lambda *_a: False, 0
    try:
        check("GB are copied" in {en["name"]: en for en in em.catalog(em.load_settings())}["wide"]["first"], "what will be copied is said before the click")
        em.shutil.disk_usage = lambda _p: shutil._ntuple_diskusage(100, 99, 1)
        try:
            em.switch(em.load_settings(), "wide", say=quiet)
            check(False, "a copy that doesn't fit is refused")
        except em.ModelError as err:
            check("are free" in str(err) and not (TMP / f"strata-{NEW}" / "models" / "wide").exists(), "a copy that doesn't fit is refused before it starts", str(err))
        em.shutil.disk_usage = real[2]
        lines: list = []
        run, em.subprocess.run = em.subprocess.run, lambda cmd, **k: (_ for _ in ()).throw(KeyboardInterrupt) if "w.gguf" in cmd[-1] else run(cmd, **k)
        try:
            em.switch(em.load_settings(), "wide", say=lines.append)
            check(False, "a copy that is stopped stops")
        except KeyboardInterrupt:
            left = [str(p) for p in TMP.glob("strata-*/**/*.pinning*")]
            check(not left and any("can't share files" in x for x in lines), "a copy that is stopped half-way leaves nothing half-made", left)
        finally:
            em.subprocess.run = run
        em.switch(em.load_settings(), "wide", say=quiet)
        check(em.current_model() == "wide", "and the next try goes on from there")
    finally:
        em.shares_files, em.BIG, em.shutil.disk_usage = real
    em.switch(em.load_settings(), "m35", say=quiet)


def the_first_copy() -> None:
    """A computer where she has no copy yet, and settings that name a version nobody has."""
    settings = TMP / "settings.toml"
    before = settings.read_text()
    settings.write_text(before.replace(f'pin_dir = "{PIN}"', f'pin_dir = "{TMP}/new/engines/strata-0.1.1"'))
    try:
        row = {en["name"]: en for en in em.catalog(em.load_settings())}["m35"]
        check(row["status"] == "ready" and row["strata"] == "0.1.82", "without any copy, what Strata has set up can be used", row)
        em.pin_model(em.load_settings(), "m35", quiet)
        r = em.switch(em.load_settings(), "m35", say=quiet)
        home = TMP / "new" / "engines"
        check(r["model"] == "m35" and os.readlink(home / "current") == "strata-0.1.82" and not (home / "strata-0.1.1").exists(),
              "the first copy is made, with the version the model needs", sorted(p.name for p in home.iterdir()))
        check(home.stat().st_mode & 0o777 == 0o700 and setup_engine.verify(home / "strata-0.1.82"), "owner-only, with its sums")
    finally:
        settings.write_text(before)
        em.switch(em.load_settings(), "big", say=quiet)
        em.switch(em.load_settings(), "m35", say=quiet)


def one_click_lists() -> None:
    """Models that Strata set up and that are in no slot: the Repls and the phone offer them like the others."""
    settings = TMP / "settings.toml"
    before = settings.read_text()
    settings.write_text(before.replace("[engine]\n", '[engine]\nslots = ["m35", "big"]\n'))
    new_family("fresh")
    try:
        r = subprocess.run([sys.executable, str(HERE / "use_model.py"), "--json"], capture_output=True, text=True, env=os.environ)
        data = json.loads(r.stdout)
        rows = {m["name"]: m for m in data["others"]}
        check(rows["fresh"]["status"] == "can_use" and rows["fresh"]["runs_on"] == [{"runner": "strata", "title": f"Strata {NEW}", "ok": True}]
              and "tested" in rows["fresh"]["note"] and not {"m35", "big"} & set(rows), "they are listed beside the slots", rows.get("fresh"))
        check(rows["glim"]["tested"] and not rows["glim"]["note"], "one she has used needs no test")
        check(str(TMP) not in json.dumps(data["others"]) and data["current_title"] == "Qwen M35", "without paths, and with the title of what she uses", data["current_title"])
        r = subprocess.run([sys.executable, str(HERE / "use_model.py")], capture_output=True, text=True, env=os.environ)
        check(f"New Fresh 30B  (1 GB, Strata {NEW}" in r.stdout or "New Fresh 30B  (0 GB" in r.stdout, "also in words", r.stdout[-400:])
        with Tried():
            em.switch(em.load_settings(), "fresh", say=quiet)
            check([s and s["name"] for s in em.load_settings()["slots"]] == ["m35", "big", "fresh"], "after its first test it goes in the empty slot")
            em.set_slot(em.load_settings(), 3, None) if em.current_model() != "fresh" else em.switch(em.load_settings(), "m35", say=quiet)
            em.set_slot(em.load_settings(), 3, None)
            new_family("fresher")
            em.set_slot(em.load_settings(), 1, "fresher", activate=True, say=quiet)
            check([s and s["name"] for s in em.load_settings()["slots"]] == ["fresher", "big", None], "but never in two at once", em.load_settings()["slots"])
            em.switch(em.load_settings(), "big", say=quiet)
    finally:
        settings.write_text(before)
        (CONF / "slots.json").unlink(missing_ok=True)


def busy_engine() -> None:
    """engine_busy asks her engine with its key, on this computer only, and never fails."""
    import http.server
    import threading
    seen, body = [], {"activity": {"in_flight": 1}}

    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append((self.path, self.headers.get("Authorization")))
            data = json.dumps(body).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *a):
            pass
    srv = http.server.HTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    put(CONF / "engine.env", "STRATA_API_KEY=k123\n", 0o600)
    e = dict(em.load_settings(), port=srv.server_port)
    del os.environ["CERYS_NO_RESTART"]
    try:
        check(em.engine_busy(e) is True and seen == [("/v1/status", "Bearer k123")], "her engine says it is answering", str(seen))
        body["activity"]["in_flight"] = 0
        check(em.engine_busy(e) is False, "and when it isn't")
        srv.shutdown()
        srv.server_close()
        check(em.engine_busy(e) is False, "an engine that is off isn't answering")
    finally:
        os.environ["CERYS_NO_RESTART"] = "1"


if __name__ == "__main__":
    try:
        build_fake_world()
        catalog_and_switching()
        refusals()
        cli_and_brain()
        new_terminal_layout_and_slots()
        control_vector()
        saved_slots()
        failed_switches()
        side_by_side()
        engines_with_network()
        strata_moves_on()
        full_copies()
        the_first_copy()
        one_click_lists()
        busy_engine()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    sys.exit(1 if failed else 0)
