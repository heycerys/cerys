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

import engine_models as em  # noqa: E402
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


def put(path: Path, text: str = "x", mode: int = 0o644) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    path.chmod(mode)
    return path


def component(folder: Path, cid: str, version: str) -> None:
    put(folder / "engine-component.json", json.dumps({"id": cid, "name": cid, "version": version,
                                                      "entrypoint": "strata"}))
    put(folder / "strata", "#!engine", 0o755)
    put(folder / "strata-vision", "#!vision", 0o755)
    put(folder / "libcudart.so.13", "lib")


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
          and cfg["lazy_load"] and cfg["idle_unload_s"] == 1800 and cfg["reasoning_effort"] == "off",
          "her own settings: loopback in its private network, strict name, no monitor, lazy, idle unload")
    i = cfg["args"].index("--vram-reserve-mib")
    check(cfg["args"][i + 1] == "4352", "her vram_reserve_mib overrides the Terminal's", cfg["args"][i + 1])
    check(cfg["vision"]["threads"] == 6 and cfg["arch"] == "qwen4exp_q4_lite", "vision threads and arch")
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
    check(by["newer"]["status"] == "unusable" and "0.1.90" in by["newer"]["note"],
          "a model set up by a newer Strata than her pinned copy is refused", by["newer"]["note"])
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
    check(by["big-ctl-new"]["status"] == "unusable" and "0.1.90" in by["big-ctl-new"]["note"],
          "the moved Terminal's version is still checked against her pinned copy", by["big-ctl-new"]["note"])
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
        busy_engine()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    sys.exit(1 if failed else 0)
