"""Her models: which Strata models she can run, and the one switch (docs/ENGINE.md).

The library behind scripts/use_model.py (list, switch, undo) and scripts/setup_engine.py (write engine.json). Standard
library only, so the desk can run it from any Python 3.11+.

One brain, one model. Her engine runs one model at a time (one big model fits on the GPU), and the phone, Cerys Desktop and the
REPL all talk to that engine, so a switch from any of them switches her everywhere. ~/.config/cerys/engine.json is
the record of which model that is: the brain (server/llm.py model_name) and the desk (desk/llm.py cerys_model_id) read
its model_name and follow it, with no restart.

Where the models come from: the owner's Strata Terminal, which this file reads and never changes or starts. (One thing
does write there: scripts/setup_model.py runs Strata's own setup for a new model, only when the owner taps "Set up" in Cerys Desktop's
Settings. A switch still only reads.) Every model the
Terminal has set up (run once: it fetched the model's engine and prepared the model) has a run config,
<strata_root>/install/strata-<model>.json, naming its engine, its files and the flags the Terminal tuned for this PC. A
switch:
  1. copies the model's files, its pack and its engine into her pinned copy as reflinks (instant, no extra disk on btrfs; on a
     disk that can't share files it is a full copy, and says so), owner-only, and adds them to MANIFEST.sha256;
  2. keeps a copy of the Terminal's run config in <pin>/install/, so her setup never depends on the Terminal again;
  3. translates the run config into hers: the same model flags, her paths, 127.0.0.1 inside her private network, lazy
     load, idle unload, a strict model name, no prompt monitor;
  4. writes engine.json (0600; the one before it is kept as engine.prev.json for undo) and restarts her engine.

She has one copy for each Strata version, side by side: engines/strata-0.1.84, engines/strata-0.1.96, ... A model runs in the copy of
the version it was set up with, because its engine and its settings belong to that version. A copy that is missing is made by the
switch that needs it. engines/current is a link to the copy she runs now: the service's paths go through it, and it always follows
engine.json (_point_at). An engine that could use the network is never copied (scripts/engine_check.py).
A path the run config names outside the Terminal's models, packs and engines is refused: her engine reads nothing else. The one
exception is a model set up from the owner's own .gguf files where they are: those files, and only from that folder, are copied too.

The first switch to a model she has never run is a test (try_model): it has to load, answer, and call a tool. If it can't, she
goes back to the model she had and tried.json marks it "didn't work".

A switch that fails puts engine.json back and restarts the model she had. It waits for an answer she is giving, and never
starts in the middle of one.

Her three slots ("Model 1", "Model 2", "Model 3") are ~/.config/cerys/slots.json, chosen in Cerys Desktop's Settings; without
that file, [engine] slots in config/settings.toml. A slot holds a kind and a name ({"kind": "strata", "name": ...}), or
nothing. load_settings() gives every reader the same slots, so /model, Cerys Desktop and this file can't disagree.

A model downloaded in the Terminal but never run there has no run config and no prepared pack; it is listed as "set it
up in the Strata Terminal first".

Ollama and llama.cpp can run her too (scripts/runners.py). Such a model is an entry in scripts/api_models.py with the runner's name in
it; switch() makes it with one click (scripts/local_models.py: find, test, then the entry) and frees the card on the way, both ways.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import time
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

import api_models
import engine_check
import model_store
import runners

ROOT = Path(__file__).resolve().parent.parent


class ModelError(Exception):
    """A model can't be listed, pinned or switched to; the message is meant for the owner."""


class BadEngine(ModelError):
    """The model's engine could use the network, so she doesn't get it."""


class NeedsConsent(ModelError):
    """The model runs somewhere else. The text says what would leave this computer; the owner has to agree each time."""


# ---------- settings and places ----------

def conf_dir() -> Path:
    """~/.config/cerys: engine.json, engine.env, engine.prev.json (CERYS_CONFIG_DIR in tests)."""
    return Path(os.environ.get("CERYS_CONFIG_DIR") or Path.home() / ".config" / "cerys")


def load_settings(path: Path | None = None) -> dict:
    """[engine] from config/settings.toml (CERYS_SETTINGS in tests), with the default model from [model] name."""
    path = Path(path or os.environ.get("CERYS_SETTINGS") or ROOT / "config" / "settings.toml")
    with open(path, "rb") as f:
        s = tomllib.load(f)
    e = dict(s.get("engine", {}))
    e["default_model"] = str((s.get("model") or {}).get("name") or "")
    e["pin_dir"] = Path(str(e["pin_dir"])).expanduser()
    e["strata_root"] = Path(str(e.get("strata_root") or "~/.local/share/strata")).expanduser()
    e["strata_data"] = Path(str(e.get("strata_data") or e["strata_root"] / "Strata-data")).expanduser()
    e["key_file"] = str((s.get("model") or {}).get("key_file") or "")
    e["base_url"] = str((s.get("model") or {}).get("base_url") or "")
    e["thinking"] = (s.get("model") or {}).get("thinking", False)
    e["slots"] = load_slots(e.get("slots") or [])
    return e


# ---------- her slots ----------

SLOTS = 3
SLOT_KINDS = ("strata", "api")      # what a slot can hold; another engine is one more kind
_SLOT_NAME = re.compile(r"^[^\x00-\x1f\x7f]{1,160}$")


def _slot(kind: object, name: object) -> dict | None:
    if kind in SLOT_KINDS and isinstance(name, str) and _SLOT_NAME.match(name):
        return {"kind": kind, "name": name}
    return None


def load_slots(default: list) -> list[dict | None]:
    """The slots, in order: slots.json when it is there and sound, else the names in config/settings.toml. A slot that
    can't be read is empty; [] means no slots are set at all (then /model lists every model)."""
    try:
        path = conf_dir() / "slots.json"
        raw = json.loads(path.read_text(encoding="utf-8")) if path.stat().st_size < 65536 else None
        rows = raw["slots"]
        if isinstance(rows, list) and len(rows) == SLOTS:
            return [_slot(r.get("kind"), r.get("name")) if isinstance(r, dict) else None for r in rows]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return [_slot("strata", str(n)) for n in default]


def save_slots(slots: list[dict | None]) -> None:
    d = conf_dir()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private(d / "slots.json", json.dumps({"version": 1, "slots": slots}, indent=1) + "\n")


def current_model() -> str | None:
    """The model she uses now: an API model when one is active (api_models.active), else her engine's."""
    api = api_models.active()
    return api["id"] if api else engine_model()


def engine_model() -> str | None:
    """The model her engine on this computer runs: engine.json's model_name (None before setup_engine.py has run). It
    stays chosen while an API model is active, and programs behind the model door keep using it."""
    try:
        name = json.loads((conf_dir() / "engine.json").read_text(encoding="utf-8")).get("model_name")
    except (OSError, ValueError, AttributeError):
        return None
    return name if isinstance(name, str) and name else None


def write_private(path: Path, text: str) -> None:
    """Owner-only from the first byte (no window where the file is readable by others)."""
    import secrets
    tmp = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        os.chmod(path, 0o600)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


@contextlib.contextmanager
def switch_lock():
    """One switch at a time (the REPL and the Cockpit could both ask)."""
    d = conf_dir()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(d / ".use_model.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ModelError("another model switch is running; try again when it has finished") from None
        yield
    finally:
        os.close(fd)


# ---------- run configs: the Terminal's, and her pinned copies ----------

def _read_configs(folder: Path) -> dict[str, tuple[Path, dict]]:
    out: dict[str, tuple[Path, dict]] = {}
    for p in sorted(folder.glob("strata-*.json")):
        try:
            cfg = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        name = cfg.get("model_name") if isinstance(cfg, dict) else None
        if isinstance(name, str) and name and isinstance(cfg.get("args"), list) and cfg.get("exe"):
            out.setdefault(name, (p, cfg))
    return out


def terminal_configs(e: dict) -> dict[str, tuple[Path, dict]]:
    """model_name -> (path, run config) for every model the owner's Strata Terminal has set up."""
    return _read_configs(e["strata_root"] / "install")


def pinned_configs(e: dict) -> dict[str, tuple[Path, dict]]:
    """The same, for the run configs already copied into one of her copies (the newest copy that has the model)."""
    out: dict[str, tuple[Path, dict]] = {}
    for _, copy in sorted(her_copies(e).items(), key=lambda vc: _version_key(vc[0])) or [("", e["pin_dir"])]:
        out.update(_read_configs(copy / "install"))
    return out


def her_configs(e: dict) -> dict[str, tuple[Path, dict]]:
    """model_name -> the run config she uses for it. What is in her copy stays as it is, whatever Strata does later; only a model that
    didn't work for her is taken from Strata again, where it may have been set up anew since."""
    out, tried = terminal_configs(e), load_trials()
    for name, found in pinned_configs(e).items():
        if name not in out or tried.get(name, {"ok": True})["ok"] is True:
            out[name] = found
    return out


def _version_key(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.\-]", v or "0"))


def _terminal_version(folder: Path) -> str:
    try:
        return (folder / "VERSION").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def _version_of(folder: Path) -> str:
    """The version of a Terminal's folder, also of one that Strata has cleaned away since: its name says it."""
    return _terminal_version(folder) or (folder.name if re.fullmatch(r"\d+(\.\d+)+", folder.name) else "")


def terminals(e: dict) -> dict[str, Path]:
    """version -> folder of every Strata Terminal installed here. Strata 0.1.84 moved it from terminal/<version> to
    components/control/<version>; the new place wins when both have a version."""
    out: dict[str, Path] = {}
    for base in (e["strata_root"] / "terminal", e["strata_root"] / "components" / "control"):
        for d in sorted(base.iterdir()) if base.is_dir() else []:
            if d.is_dir() and not d.is_symlink() and not d.name.startswith(".") and (ver := _terminal_version(d)):
                out[ver] = d
    return out


# ---------- her copies, one for each Strata version ----------

CURRENT = "current"


def her_copies(e: dict) -> dict[str, Path]:
    """Strata version -> her copy of it: [engine] pin_dir, and every strata-<version> beside it."""
    out = {}
    for d in [*sorted(e["pin_dir"].parent.glob("strata-*")), e["pin_dir"]]:
        if not d.is_symlink() and (ver := _terminal_version(d / "terminal")):
            out[ver] = d
    return out


def _copy_for(e: dict, tcfg: dict) -> tuple[Path, str, Path | None]:
    """(her copy that this model runs in, its Strata version, the Terminal to copy into it when there is no such copy yet)."""
    ver = _version_of(Path(str(tcfg.get("cwd") or "")).expanduser())
    copies = her_copies(e)
    if not ver:
        return e["pin_dir"], _terminal_version(e["pin_dir"] / "terminal"), None
    if ver in copies:
        return copies[ver], ver, None
    source = terminals(e).get(ver)
    if source is None:
        raise ModelError(f"it was set up with Strata {ver}, which isn't on this computer any more; set it up again in Strata")
    return e["pin_dir"].parent / f"strata-{ver}", ver, source


def _point_at(engine_json: str | None) -> None:
    """engines/current -> the copy that this engine.json runs in. The service starts what the link points at."""
    try:
        copy = Path(json.loads(engine_json or "")["cwd"]).parent
    except (ValueError, KeyError, TypeError):
        return
    link = copy.parent / CURRENT
    if not copy.is_dir() or (link.is_symlink() and os.readlink(link) == copy.name):
        return
    if link.exists() and not link.is_symlink():
        raise ModelError(f"{link} is in the way: it has to be a link that Cerys sets herself")
    new = link.with_name(CURRENT + ".new")
    new.unlink(missing_ok=True)
    new.symlink_to(copy.name)
    os.replace(new, link)


# ---------- translating a Terminal run config into hers ----------

_SPLIT = re.compile(r"^(?P<stem>.+)-(?P<i>\d{5})-of-(?P<n>\d{5})\.gguf$")

# Flags whose value is "FILE:SCALE[,FILE:SCALE...]", not a bare path: Strata's --control-vector-scaled (the Coder's
# experimental speed projection, written by the Terminal's setup as "<vector>.gguf:1.0"). Only the FILE part is a path.
_SCALED_FILE_FLAGS = ("--control-vector-scaled",)
_SCALED = re.compile(r"^(?P<file>.+):(?P<scale>[-+]?\d+(?:\.\d+)?)$")


def _scaled_parts(value: str) -> list[tuple[str, str]]:
    """'a.gguf:1.0,b.gguf:0.5' -> [('a.gguf', ':1.0'), ('b.gguf', ':0.5')]; a part without a scale keeps ''."""
    out = []
    for part in value.split(","):
        m = _SCALED.match(part)
        out.append((m["file"], ":" + m["scale"]) if m else (part, ""))
    return out


class _Mapper:
    """Maps the Terminal's paths into her pinned copy, and remembers what has to be copied (source -> pinned)."""

    def __init__(self, e: dict, version: str):
        self.e = e                                 # with pin_dir: the copy that this model runs in
        self.version = version
        self.placed: dict[Path, Path] = {}         # an engine's folder in Strata -> in her copy, also when Strata has removed it
        self.own: tuple[Path, str] | None = None   # (folder, name): the owner's own model files, for a model made from them
        self.copies: dict[Path, Path] = {}
        self.weights: set[Path] = set()      # the pinned model files (for sizes)

    def _component_dir(self, p: Path) -> Path | None:
        comps = self.e["strata_root"] / "components"
        if comps not in p.parents and p != comps:
            return None
        for anc in [p, *p.parents]:
            if anc == comps:
                break
            if (anc / "engine-component.json").is_file():
                return anc
        return None

    def _pinned_engine(self, comp: Path) -> Path:
        """Where an engine component goes in the pin: engine/<version folder>, as the first engine was pinned; another
        component with the same version folder gets engine/<its id>-<version folder>."""
        cid = _component_id(comp)
        plain = self.e["pin_dir"] / "engine" / comp.name
        if not plain.exists() or _component_id(plain) == cid:
            return plain
        return self.e["pin_dir"] / "engine" / f"{cid}-{comp.name}"

    def path(self, raw: str) -> str:
        p = Path(raw).expanduser()
        data, pin = self.e["strata_data"], self.e["pin_dir"]
        if data in p.parents:
            rel = p.relative_to(data)
            if rel.parts[0] == "models":              # model files, with their other split parts and sidecars
                self._model_file(p, pin / rel)
            elif rel.parts[0] == "packs":             # a pack is pinned whole
                self.copies[data / "packs" / rel.parts[1]] = pin / "packs" / rel.parts[1]
            else:                                     # e.g. mtp/rt (the draft runtime): pinned as named
                self.copies[p] = pin / rel
            return str(pin / rel)
        # The Terminal's own data (an expert profile) maps to her pinned Terminal. Strata 0.1.84 moved the Terminal
        # from terminal/<version>/ to components/control/<version>/ (the same folder); both are read the same way.
        for term in (self.e["strata_root"] / "terminal", self.e["strata_root"] / "components" / "control"):
            if term not in p.parents:
                continue
            rel = p.relative_to(term)
            ver = _version_of(term / rel.parts[0])
            if not ver or ver != self.version:
                raise ModelError(f"it needs a file of Strata {ver or '?'} ({p.name}), but was set up with {self.version or '?'}; "
                                 "set it up again in Strata")
            dest = pin / "terminal" / Path(*rel.parts[1:])
            self.copies[p] = dest
            return str(dest)
        comp = self._component_dir(p)
        if comp is not None:
            dest = self._pinned_engine(comp)
            self.copies[comp] = dest
            return str(dest / p.relative_to(comp))
        for gone, dest in self.placed.items():
            if gone in p.parents:
                return str(dest / p.relative_to(gone))
        if self.own and p.parent == self.own[0] and p.suffix == ".gguf":
            self._model_file(p, pin / "models" / self.own[1] / p.name)
            return str(pin / "models" / self.own[1] / p.name)
        raise ModelError(f"its run config names {p}, outside the Strata Terminal's data, engines and own files; "
                         "her engine reads nothing else, so it can't be pinned")

    def _model_file(self, src: Path, dst: Path) -> None:
        files = [(src, dst)]
        m = _SPLIT.match(src.name)
        if m:                                         # a split GGUF: the engine opens the other parts by name
            for sib in sorted(src.parent.glob(f"{m['stem']}-*-of-{m['n']}.gguf")):
                files.append((sib, dst.with_name(sib.name)))
        for s, d in list(files):
            side = s.with_name(s.name + ".prepared.json")
            if side.exists():
                files.append((side, d.with_name(d.name + ".prepared.json")))
        for s, d in files:
            self.copies[s] = d
            if s.suffix == ".gguf":
                self.weights.add(d)

    def exe(self, ref: str, hint: Path | None, kept: str = "") -> str:
        """'component:<id>' (or a path) -> the engine binary in the pin. `kept`: the engine's folder in her copy that this model was
        copied with. It stays that one: a newer engine in Strata never changes her by surprise, and one that Strata removes isn't missed."""
        if not ref.startswith("component:"):
            return self.path(ref)
        cid = ref.split(":", 1)[1]
        dest = self._engine_she_has(cid, hint, kept)
        if dest is None:
            comp = find_component(self.e, cid, hint)
            dest = self._pinned_engine(comp)
            self.copies[comp] = dest
        else:
            comp = dest
            self.copies[dest] = dest
        self.engine = dest.name
        if hint is not None:
            self.placed[hint] = dest
        entry = str(_component_meta(comp).get("entrypoint") or "strata")
        if Path(entry).name != entry:
            raise ModelError(f"its engine '{cid}' names a program outside its own folder")
        return str(dest / entry)

    def _engine_she_has(self, cid: str, hint: Path | None, kept: str) -> Path | None:
        home = self.e["pin_dir"] / "engine"
        names = [kept] if kept and Path(kept).name == kept else [f"{cid}-{hint.name}", hint.name] if hint is not None and not hint.exists() else []
        return next((home / n for n in names if _component_id(home / n) == cid), None)


def _component_meta(folder: Path) -> dict:
    try:
        d = json.loads((folder / "engine-component.json").read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _component_id(folder: Path) -> str:
    d = _component_meta(folder)
    return str(d.get("id") or d.get("name") or "")


def find_component(e: dict, cid: str, hint: Path | None = None) -> Path:
    """The folder of engine component <cid> in the Terminal's install: the one at `hint` (where the run config's
    picture reader lives) when that is the same component, else its newest version."""
    comps = e["strata_root"] / "components"
    found = []
    for meta in comps.rglob("engine-component.json") if comps.is_dir() else []:
        rel = meta.relative_to(comps).parts
        if any(part.startswith(".") for part in rel):          # .updates/partial: half-downloaded
            continue
        d = _component_meta(meta.parent)
        if cid in (d.get("id"), d.get("name")):
            found.append((meta.parent, d))
    if hint is not None:
        for folder, _ in found:
            if folder == hint:
                return folder
    if not found:
        raise ModelError(f"the Strata Terminal has no engine '{cid}' installed: run the model once in the Terminal "
                         "(it fetches its engine), then switch")
    found.sort(key=lambda fd: _version_key(str(fd[1].get("version") or "")))
    return found[-1][0]


def build_run_config(e: dict, tcfg: dict) -> tuple[dict, dict[Path, Path], set[Path]]:
    """Her run config for the model in the Terminal's run config `tcfg`, plus what to copy into the pin (source ->
    pinned) and which pinned files are weights. Raises ModelError when it can't be pinned."""
    pin, version, terminal = _copy_for(e, tcfg)
    m = _Mapper(dict(e, pin_dir=pin), version)
    if terminal is not None:                      # her first model of this version: the copy starts with the Terminal itself
        m.copies[terminal] = pin / "terminal"
    if tcfg.get("custom") is True and tcfg.get("custom_source"):       # set up from the owner's own files, where they are
        source = Path(str(tcfg["custom_source"])).expanduser()
        folder = source.parent if source.suffix == ".gguf" else source
        m.own = (folder, "own-" + re.sub(r"[^a-z0-9.-]+", "-", str(tcfg["model_name"]).lower())[:80])
    tv = tcfg.get("vision")
    tv = tv if isinstance(tv, dict) else {}
    hint = Path(str(tv["exe"])).expanduser().parent if tv.get("exe") else None
    exe = m.exe(str(tcfg["exe"]), hint, str(tcfg.get(KEPT) or ""))
    args, prev = [], ""
    for a in tcfg["args"]:
        a = str(a)
        if prev == "--vram-reserve-mib" and e.get("vram_reserve_mib") is not None:
            out = str(int(e["vram_reserve_mib"]))     # her knob: room left on the card (the studio voice)
        elif prev in _SCALED_FILE_FLAGS:              # FILE:SCALE: map each file (refused outside Strata), keep the scale
            out = ",".join(m.path(f) + s for f, s in _scaled_parts(a))
        elif a.startswith(("/", "~")):
            out = m.path(a)
        else:
            out = a
        args.append(out)
        prev = a
    cfg = {
        "exe": exe,
        "args": args,
        "cwd": str(pin / "terminal"),
        "tokenizer": m.path(str(tcfg["tokenizer"])) if tcfg.get("tokenizer") else None,
        "model_name": str(tcfg["model_name"]),
        "arch": str(tcfg.get("arch") or ""),        # dropped below when the Terminal sets none (the server detects it)
        "log": str(pin / "state" / "engine.log"),
        "lib_dirs": [m.path(str(x)) for x in tcfg.get("lib_dirs") or []],
        "drafting": str(tcfg.get("drafting") or "off"),
        # Requests that don't say otherwise follow the model's own thinking setting, else the settings default.
        "reasoning_effort": model_store.engine_effort(model_store.effective_think(str(tcfg["model_name"]), e.get("thinking", False))),
    }
    if cfg["tokenizer"] is None:
        del cfg["tokenizer"]
    if not cfg["arch"]:
        del cfg["arch"]
    if tv:
        cfg["vision"] = {"exe": m.path(str(tv["exe"])), "mmproj": m.path(str(tv["mmproj"])),
                         "model": m.path(str(tv["model"])), "gpu": bool(tv.get("gpu", False)),
                         "max_tokens": int(tv.get("max_tokens") or 300),
                         "threads": int(e.get("vision_threads") or tv.get("threads") or 4)}
    cfg.update(_family_settings(e, tcfg, m))
    cfg.update({
        "gpu": int(tcfg.get("gpu") or 0),
        "host": "127.0.0.1",                # this PC only; the brain and the desk are the only clients
        "port": int(e.get("internal_port") or e["port"]),   # inside its own network namespace
        "api_monitor": False,               # never keep prompts/answers in memory for a monitor page
        "strict_model": True,
        "open_browser": False,
        "prevent_sleep": False,
    })
    if e.get("lazy", True):
        cfg["lazy_load"] = True             # no GPU until the first request
    if int(e.get("idle_unload_s") or 0) > 0:
        cfg["idle_unload_s"] = int(e["idle_unload_s"])
    return cfg, m.copies, m.weights


KEPT = "cerys_engine"                # in the run config kept in her copy: the engine's folder there
RAM_KEEP_GB = 6                      # left free for everything else on this computer ([engine] ram_keep_gb)


def _family_settings(e: dict, tcfg: dict, m: _Mapper) -> dict:
    """What a newer family of models has beside its flags: "family", and settings that begin with its name (nemochonk_dmtp5, the file it
    drafts with; nemochonk_plan, a dict the Terminal wrote). Its server goes by these and not by the flags, so without them it would
    start without its draft, its eyes or its plan. Paths inside scalars, lists and dicts are mapped like every other path. "sampling"
    is the maker's advice, for requests that don't say."""
    family = str(tcfg.get("family") or "")
    if not re.fullmatch(r"[a-z][a-z0-9_]{1,39}", family):
        return {}

    def mapped(value):
        if isinstance(value, str) and value.startswith(("/", "~")):
            return m.path(value)
        if isinstance(value, list):
            return [mapped(v) for v in value]
        if isinstance(value, dict):
            return {k: mapped(v) for k, v in value.items()}
        return value

    out: dict = {"family": family}
    for key, value in tcfg.items():
        if key.startswith(family + "_") and isinstance(value, (str, int, float, bool, list, dict)):
            out[key] = mapped(value)
    advice = tcfg.get("sampling")
    if isinstance(advice, dict):
        out["sampling"] = {k: v for k, v in advice.items() if k in ("temperature", "top_p", "top_k", "min_p") and type(v) in (int, float)}
    if int(e.get("vram_reserve_mib") or 0) > 512:        # these have no flag for it; 512 is what every engine leaves free by itself
        out["vram_reserve_mib"] = int(e["vram_reserve_mib"])
    if float(e.get("ram_keep_gb", RAM_KEEP_GB) or 0) > 0:        # a model bigger than the card takes all memory but 2 GB otherwise
        out["env"] = {"STRATA_RAM_KEEP_GIB": f"{float(e.get('ram_keep_gb', RAM_KEEP_GB)):g}"}
    return out


def window_of(cfg: dict) -> int | None:
    """The longest window of a run config. Newer families call the flag --ctx."""
    args = [str(a) for a in cfg.get("args") or []]
    for flag in ("--max-context", "--ctx"):
        with contextlib.suppress(ValueError, IndexError):
            return int(args[args.index(flag) + 1])
    return None


def _paths_in(value) -> list[Path]:
    """Every absolute path string in a scalar, list or dict of family settings."""
    if isinstance(value, str):
        return [Path(value)] if value.startswith("/") else []
    if isinstance(value, list):
        return [p for item in value for p in _paths_in(item)]
    if isinstance(value, dict):
        return [p for item in value.values() for p in _paths_in(item)]
    return []


def run_config_paths(cfg: dict) -> list[Path]:
    """Every file her run config names (all must exist before her engine is pointed at it)."""
    paths = [Path(cfg["exe"]), Path(cfg["cwd"])]
    if cfg.get("tokenizer"):
        paths.append(Path(cfg["tokenizer"]))
    prev = ""
    for a in cfg["args"]:
        if prev in _SCALED_FILE_FLAGS:
            paths += [Path(f) for f, _ in _scaled_parts(a)]
        elif a.startswith("/"):
            paths.append(Path(a))
        prev = a
    v = cfg.get("vision") or {}
    paths += [Path(v[k]) for k in ("exe", "mmproj", "model") if v.get(k)]
    if cfg.get("family"):
        for key, value in cfg.items():
            if key.startswith(cfg["family"] + "_"):
                paths += _paths_in(value)
    return paths


# ---------- the catalog ----------

def first_use(copy_bytes: int) -> str:
    """What one click on a model she has never used does besides switching: the same words in the app, on the phone and in the Repl."""
    if copy_bytes:
        return (f"The first time, {copy_bytes / 2**30:.0f} GB are copied for her, because this disk can't share files between copies, and it is "
                "tested with a few fixed questions.")
    return "The first time, it is tested with a few fixed questions."

def _size(p: Path) -> int:
    try:
        if p.is_dir():
            return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
        return p.stat().st_size
    except OSError:
        return 0


def catalog(e: dict, current: str | None = None, all_models: bool = False) -> list[dict]:
    """Every model she could run, in a fixed order (numbers in /model refer to it): the set-up ones (pinned or not, by
    run config name), then models downloaded in the Terminal but never set up. With [engine] slots, only the slotted
    models, in slot order (see _slotted); `all_models` lists everything anyway (use_model.py --all)."""
    current = current if current is not None else current_model()
    pinned, configs, trials = pinned_configs(e), her_configs(e), load_trials()
    out, used_dirs = [], set()
    # A stable order: by run config file name, the same before and after a model is pinned (numbers mean the same model).
    for name in sorted(configs, key=lambda n: (configs[n][0].name, n)):
        _, tcfg = configs[name]
        title = tcfg.get("display_name") or tcfg.get("shape_title") or name
        entry = {"name": name, "title": str(title), "current": name == current,
                 "default": name == e["default_model"], "status": "ready", "pinned": False, "note": "",
                 "size_bytes": 0, "strata": "", "tested": False, "first": ""}
        for a in tcfg.get("args") or []:
            p = Path(str(a)).expanduser()
            if e["strata_data"] / "models" in p.parents:
                used_dirs.add(p.relative_to(e["strata_data"] / "models").parts[0])
        try:
            _, copies, weights = build_run_config(e, tcfg)
            missing = [s for s, d in copies.items() if not d.exists() and not s.exists()]
            entry["pinned"] = all(d.exists() for d in copies.values()) and name in pinned
            entry["size_bytes"] = sum(_size(d if d.exists() else s) for s, d in copies.items() if d in weights)
            entry["strata"] = _copy_for(e, tcfg)[1]
            entry["tested"] = (trials.get(name) or {"ok": entry["pinned"]})["ok"] is True
            if missing:
                entry.update(status="missing", note=f"its files are gone from the Strata Terminal ({missing[0].name}); "
                                                    "set it up there again")
            elif not entry["tested"]:
                entry["first"] = first_use(full_copy(copies))
        except ModelError as err:
            entry.update(status="unusable", note=str(err))
        if entry["status"] == "ready" and (trial := trials.get(name)) and trial["ok"] is False:
            entry.update(status="failed", note=f"It didn't work when she tried it: {trial['why']}")
        out.append(entry)
    asked: dict = {}
    for m in api_models.models():
        if m["runner"]:
            out.append(_runner_row(m, current, asked))
            continue
        away = api_models.remote(m)
        locked_out = away and not api_models.key_set(m["id"])
        out.append({"name": m["id"], "title": m["title"], "current": m["id"] == current, "default": False, "pinned": True,
                    "size_bytes": 0, "kind": "api", "remote": away, "where": api_models.host_of(m),
                    "status": "no_key" if locked_out else "ready", "note": "Its key is missing." if locked_out else ""})
    slots = e.get("slots") or []
    if slots and not all_models:
        return _slotted(e, out, slots, current)
    models = e["strata_data"] / "models"
    for d in sorted(models.iterdir()) if models.is_dir() else []:
        if d.is_dir() and not d.name.startswith(".") and d.name not in used_dirs:
            out.append({"name": d.name, "title": d.name, "current": False, "default": False,
                        "status": "not_set_up", "pinned": False, "size_bytes": _size(d),
                        "note": "downloaded in the Strata Terminal but never run there: run it once in the Terminal "
                                "(it fetches its engine and prepares the model), then it can be switched to"})
    return out


def _runner_row(m: dict, current: str | None, asked: dict) -> dict:
    """A model that Ollama or llama.cpp runs for her, and whether it still can. `asked`: Ollama's answers, so it is asked once."""
    row = {"name": m["id"], "title": m["title"], "current": m["id"] == current, "default": False, "pinned": True, "size_bytes": m["size_bytes"],
           "kind": "api", "remote": False, "where": runners.TITLES[m["runner"]], "runner": m["runner"], "ref": m["ref"], "status": "ready", "note": "",
           "tools": "yes" if m["tools"] else "help" if m["prompted"] else "no"}
    runner = runners.of(m)
    if m["runner"] == "ollama":
        if runner.url not in asked:
            asked[runner.url] = {x["ref"].removesuffix(":latest") for x in runner.models()} if runner.info()["running"] else None
        has = asked[runner.url]
        if has is None:
            row.update(status="not_running", note="Ollama isn't running. Start it with: sudo systemctl start ollama")
        elif m["ref"].removesuffix(":latest") not in has:
            row.update(status="missing", note="Ollama doesn't have it any more.")
    elif not runner.hers(m):
        if runner._healthy(m["base_url"], "") is None:
            row.update(status="not_running", note="You started this llama-server yourself, and it isn't running now.")
    elif not Path(m["ref"]).is_file():
        row.update(status="missing", note="Its file is gone.")
    elif not runner.exe:
        row.update(status="unusable", note="llama.cpp isn't installed any more.")
    if row["status"] == "ready" and row["tools"] == "no":
        row["note"] = "It can't use tools, so she can only talk with it."
    return row


def _slotted(e: dict, entries: list[dict], slots: list[dict | None], current: str | None) -> list[dict]:
    """Her slots: /model shows exactly these, in this order (model 1, model 2, ...), so a number always means the same
    slot however many models the Terminal has set up. Cerys Desktop's Settings changes them (set_slot below)."""
    by = {en["name"]: en for en in entries}
    out = []
    for i, s in enumerate(slots, 1):
        if s is None:
            out.append({"name": "", "title": "Empty", "current": False, "default": False, "status": "empty",
                        "pinned": False, "size_bytes": 0, "kind": "",
                        "note": f"slot {i} is empty; choose a model for it in Cerys Desktop's Settings"})
            continue
        name = s["name"]
        out.append({**(by.get(name) or {
            "name": name, "title": name, "current": name == current, "default": name == e["default_model"],
            "status": "missing", "pinned": False, "size_bytes": 0,
            "note": "Strata has no setup for it any more: set it up again, or choose another model for this slot (Cerys Desktop's "
                    "Settings, or [engine] slots in config/settings.toml)"}), "kind": s["kind"]})
    return out


def set_slot(e: dict, number: int, name: str | None, activate: bool = False, say=print, agreed: bool = False) -> dict:
    """Put a model in slot `number` (None empties it). Only the slot of the model she runs now can touch her engine:
    that takes `activate`, and the slot changes only once the switch has worked."""
    slots = list(e["slots"])[:SLOTS]
    slots += [None] * (SLOTS - len(slots))
    if not 1 <= number <= SLOTS:
        raise ModelError(f"there are {SLOTS} slots")
    old, cur, kind = slots[number - 1], current_model(), "strata"
    active = bool(old and cur and old["name"] == cur)
    if name is None:
        if active:
            raise ModelError("she runs this model now; make another slot active first")
    else:
        entry = next((en for en in catalog(e, cur, all_models=True) if en["name"] == name), None)
        if entry is None:
            raise ModelError(f"no model named '{name}'")
        if entry["status"] != "ready":
            raise ModelError(f"{name}: {entry['note'] or 'it is not ready'}")
        kind = entry.get("kind", "strata")
        for i, s in enumerate(slots, 1):
            if s and s["name"] == name and i != number:
                raise ModelError(f"{name} is already in slot {i}")
        if active and name != cur:
            if not activate:
                raise ModelError("she runs this slot's model now, so changing it switches her")
            switch(e, name, say, agreed=agreed)
    with switch_lock():
        slots = list(load_settings()["slots"])[:SLOTS]            # as it is now, not as it was before a long switch
        slots += [None] * (SLOTS - len(slots))
        slots = [None if s and s["name"] == name else s for s in slots]          # its first test may have put it in an empty one
        slots[number - 1] = _slot(kind, name) if name is not None else None
        save_slots(slots)
    return {"changed": old != slots[number - 1], "slot": number, "model": name}


def resolve(target: str, entries: list[dict]) -> dict:
    """A catalog entry by number (as /model shows it), exact name, or a unique part of a name."""
    t = target.strip()
    if t.isdigit() and 1 <= int(t) <= len(entries):
        return entries[int(t) - 1]
    for en in entries:
        if en["name"] == t:
            return en
    low = t.lower()
    cands = [en for en in entries if low in en["name"].lower() or low in en["title"].lower()]
    ready = [en for en in cands if en["status"] == "ready"]
    if len(cands) == 1 or len(ready) == 1:
        return cands[0] if len(cands) == 1 else ready[0]
    if not cands:
        raise ModelError(f"no model matching '{t}'; /model lists them")
    raise ModelError(f"'{t}' matches {len(cands)} models: " + ", ".join(en["name"] for en in cands[:6]))


# ---------- the first switch to a model is a test ----------

def load_trials() -> dict[str, dict]:
    """tried.json: {name: {"ok": True | False | None, "why"}} for models tested on their first switch; None = test again."""
    try:
        rows = json.loads((conf_dir() / "tried.json").read_text(encoding="utf-8"))["models"]
        return {n: {"ok": r.get("ok"), "why": str(r.get("why") or "")[:300]} for n, r in rows.items() if isinstance(r, dict)}
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return {}


def save_trial(name: str, ok: bool | None, why: str = "") -> None:
    rows = load_trials()
    rows.pop(name, None)
    rows[name] = {"ok": ok, "why": why[:300]}
    conf_dir().mkdir(mode=0o700, parents=True, exist_ok=True)
    write_private(conf_dir() / "tried.json", json.dumps({"version": 1, "models": dict(list(rows.items())[-100:])}, indent=1) + "\n")


TRIAL_TOOL = {"type": "function", "function": {
    "name": "get_time", "description": "The current time in a city.",
    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}, "required": ["city"]}}}


def _engine_key(e: dict) -> str:
    try:
        for line in Path(e["key_file"]).expanduser().read_text(encoding="utf-8").splitlines():
            if line.startswith("STRATA_API_KEY="):
                return line.split("=", 1)[1].strip()
    except (OSError, KeyError):
        pass
    return ""


def _engine_call(e: dict, path: str, body: dict | None = None, timeout: float = 3) -> dict:
    """One request to her engine on this computer, with its key and no proxy."""
    req = urllib.request.Request(f"http://127.0.0.1:{int(e.get('port') or 8191)}{path}",
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {_engine_key(e)}", "Content-Type": "application/json"})
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=timeout) as r:
        data = json.loads(r.read(4 << 20).decode("utf-8") or "{}")
    return data if isinstance(data, dict) else {}


def drop_ollama(e: dict) -> None:
    """One big model fits on the card: ask Ollama to let go of its own before hers loads (as the brain does before waking her)."""
    if not e.get("unload_ollama_model"):
        return
    with contextlib.suppress(Exception):
        body = json.dumps({"model": e["unload_ollama_model"], "keep_alive": 0}).encode()
        url = str(e.get("ollama_url") or "http://127.0.0.1:11434").rstrip("/") + "/api/generate"
        urllib.request.build_opener(urllib.request.ProxyHandler({})).open(urllib.request.Request(url, data=body), timeout=20).close()


def try_model(e: dict, name: str, say=print) -> str:
    """Load the model, get one answer and one tool call from it. Raises ModelError saying what went wrong; returns a
    short line about its speed. The questions are fixed and hold nothing of the owner's."""
    def ask(question: str, timeout: float, **more) -> dict:
        try:
            data = _engine_call(e, "/v1/chat/completions", {
                "model": name, "stream": False, "temperature": 0, "max_tokens": 200,
                "messages": [{"role": "user", "content": question}], **more}, timeout)
            return data["choices"][0]["message"]
        except urllib.error.HTTPError as err:
            raise ModelError(f"her engine answered with an error ({err.code})") from None
        except (KeyError, IndexError, TypeError, ValueError):
            raise ModelError("her engine's answer made no sense") from None
        except OSError as err:
            raise ModelError(f"it didn't answer ({'too slow' if isinstance(err, TimeoutError) else 'the engine stopped'})") from None
    drop_ollama(e)
    say("first use: loading it for a short test")
    if not str(ask("Reply with one word: ready", 1200).get("content") or "").strip():
        raise ModelError("it loaded, but its answer was empty")
    say("testing whether it can use tools")
    calls = ask("What time is it in Lisbon? Use the tool.", 300, tools=[TRIAL_TOOL]).get("tool_calls") or []
    try:
        call = calls[0]["function"]
        fine = call["name"] == "get_time" and bool(json.loads(call["arguments"])["city"])
    except (KeyError, IndexError, TypeError, ValueError):
        fine = False
    if not fine:
        raise ModelError("it answers, but it can't use tools, and Cerys needs them")
    with contextlib.suppress(Exception):
        speed = float(_engine_call(e, "/v1/status")["last_timings"]["predicted_per_second"])
        return f"it works, at about {speed:.0f} tokens a second"
    return "it works"


# ---------- pinning ----------

def _mkdir_private(path: Path, top: Path) -> None:
    """mkdir -p where every folder created below `top` is 0700 (mkdir(parents=True) gives the parents 0755)."""
    missing = []
    p = path
    while not p.exists() and p != top and top in p.parents:
        missing.append(p)
        p = p.parent
    for d in reversed(missing):
        d.mkdir(mode=0o700)
        os.chmod(d, 0o700)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)


def _owner_only(path: Path) -> None:
    for p in [path, *(path.rglob("*") if path.is_dir() else [])]:
        if p.is_symlink():
            continue
        mode = p.stat().st_mode & 0o777
        os.chmod(p, mode & 0o700 if not p.is_dir() else 0o700)


FICLONE = 0x40049409
BIG, SPARE = 1 << 30, 10 << 30       # a full copy bigger than this is worth a word, and leaves this much free on the disk
_shares: dict[tuple[int, int], bool] = {}


def shares_files(src: Path, folder: Path) -> bool:
    """Whether a copy of `src` in `folder` can share its blocks with it (btrfs, some XFS): then it takes no room. Tried out with a file
    that has no name and is gone at once."""
    while not folder.exists():
        folder = folder.parent
    try:
        if src.is_dir():
            src = next(p for p in src.rglob("*") if p.is_file() and not p.is_symlink() and p.stat().st_size)
        key = (src.stat().st_dev, folder.stat().st_dev)
        if key not in _shares:
            _shares[key] = False
            with open(src, "rb") as f:
                fd = os.open(folder, os.O_TMPFILE | os.O_RDWR, 0o600)
                try:
                    fcntl.ioctl(fd, FICLONE, f.fileno())
                    _shares[key] = True
                finally:
                    os.close(fd)
        return _shares[key]
    except (OSError, StopIteration, AttributeError):
        return False


def full_copy(copies: dict[Path, Path]) -> int:
    """How many bytes of these copies take room of their own; 0 when the disk can share files, everything is there already, or it is little."""
    more = sum(_size(s) for s, d in copies.items() if not d.exists() and not shares_files(s, d.parent))
    return more if more > BIG else 0


def _discard(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, ignore_errors=True)
    else:
        path.unlink(missing_ok=True)


def pin_files(copies: dict[Path, Path], say=print, top: Path | None = None) -> list[Path]:
    """Copy what isn't in the pin yet. Each item lands under a temporary name and is renamed when complete, so a half-copied model never
    looks pinned. The engine comes first and is checked before anything else is copied. Returns the new files (for the manifest)."""
    new: list[Path] = []
    todo = [(s, d) for s, d in copies.items() if not d.exists()]
    for src, _ in todo:
        if not src.exists():
            raise ModelError(f"{src.name} is missing in the Strata Terminal; set the model up there again")
    if todo and (more := full_copy(dict(todo))):
        place = todo[0][1].parent
        while not place.exists():
            place = place.parent
        free = shutil.disk_usage(place).free
        if free < more + SPARE:
            raise ModelError(f"her own copy needs {more / 2**30:.0f} GB, because this disk can't share files between copies, and "
                             f"{free / 2**30:.0f} GB are free")
        say(f"this disk can't share files between copies, so her own copy takes {more / 2**30:.0f} GB more")
    for src, dst in sorted(todo, key=lambda c: not (c[0] / "engine-component.json").is_file()):
        _mkdir_private(dst.parent, top or dst.parent.parent)
        tmp = dst.with_name(dst.name + ".pinning")
        _discard(tmp)
        say(f"copying {src.name} into her pinned copy")
        real = src.resolve() if src.is_symlink() else src       # a linked model file: the file, not the link
        try:
            r = subprocess.run(["cp", "-a", f"--reflink={'always' if shares_files(real, dst.parent) else 'auto'}", "--", str(real), str(tmp)],
                               capture_output=True, text=True)
            if r.returncode != 0:
                raise ModelError(f"couldn't copy {src.name} into her pinned copy: {r.stderr.strip()[:200]}")
            if (tmp / "engine-component.json").is_file():
                say("checking the engine for network code")
                if found := engine_check.findings(tmp):
                    raise BadEngine(f"its engine ({_component_id(tmp)}) could use the network, and hers must not be able to: "
                                    + "; ".join(found[:3]) + (f"; and {len(found) - 3} more" if len(found) > 3 else ""))
            _owner_only(tmp)
            os.replace(tmp, dst)
        except BaseException:                       # also when it is stopped half-way: a big copy must not stay behind unseen
            _discard(tmp)
            raise
        new += [dst] if dst.is_file() else sorted(p for p in dst.rglob("*") if p.is_file() and not p.is_symlink())
    return new


def add_to_manifest(e: dict, files: list[Path], say=print) -> None:
    """Append sha256 lines for newly pinned files (scripts/setup_engine.py --verify checks them all)."""
    if not files:
        return
    pin = e["pin_dir"]
    manifest = pin / "MANIFEST.sha256"
    known = set()
    if manifest.exists():
        for line in manifest.read_text(encoding="utf-8").splitlines():
            if line.strip():
                known.add(line.split(None, 1)[1].strip().lstrip("*").removeprefix("./"))
    total = sum(f.stat().st_size for f in files)
    big = total > 2 << 30
    if big:
        say(f"recording checksums for {len(files)} files ({total / 2**30:.0f} GiB; about a minute per 50 GiB)")
    lines = []
    for f in files:
        rel = f.relative_to(pin).as_posix()
        if rel in known:
            continue
        h = hashlib.sha256()
        with open(f, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 22), b""):
                h.update(block)
        lines.append(f"{h.hexdigest()}  ./{rel}\n")
    if lines:
        fd = os.open(manifest, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a", encoding="utf-8") as fh:
            fh.writelines(lines)


def make_copy(e: dict, pin: Path, copies: dict[Path, Path], say=print) -> None:
    """Put these files in one of her copies, which is made if it isn't there yet, with their sums."""
    pin.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    new = pin_files(copies, say, top=pin.parent)
    for sub in ("home", "state"):             # Strata's own, inside her copy
        _mkdir_private(pin / sub, pin.parent)
    add_to_manifest(dict(e, pin_dir=pin), new, say)


def drop_from_manifest(pin: Path, file: Path) -> None:
    """Forget the sum of a file that is written anew."""
    text, line = _read_text(pin / "MANIFEST.sha256"), f"  ./{file.relative_to(pin).as_posix()}\n"
    if text and line in text:
        write_private(pin / "MANIFEST.sha256", "".join(x for x in text.splitlines(keepends=True) if not x.endswith(line)))


def pin_model(e: dict, name: str, say=print) -> dict:
    """Make sure model `name` is fully in her pinned copy; returns her run config for it."""
    if name not in (configs := her_configs(e)):
        raise ModelError(f"the Strata Terminal has no run config for '{name}'; run it once in the Terminal first")
    path, tcfg = configs[name]
    pin = _copy_for(e, tcfg)[0]
    e = dict(e, pin_dir=pin)
    cfg, copies, _ = build_run_config(e, tcfg)
    make_copy(e, pin, copies, say)
    dest = pin / "install" / path.name
    if path != dest:                          # keep the Terminal's run config, so her setup never needs it again
        _mkdir_private(dest.parent, pin.parent)
        was = _read_text(dest)
        kept = json.dumps({**tcfg, KEPT: Path(cfg["exe"]).parent.name}, indent=1, ensure_ascii=False) + "\n"
        if was != kept:
            write_private(dest, kept)
            drop_from_manifest(pin, dest)
            add_to_manifest(e, [dest], say)
    missing = [p for p in run_config_paths(cfg) if not p.exists()]
    if missing:
        raise ModelError(f"her pinned copy is missing {missing[0]} after pinning")
    return cfg


# ---------- writing engine.json, restarting, switching ----------

def write_engine_config(cfg: dict) -> bool:
    """Write engine.json (0600); the one it replaces is kept as engine.prev.json. Returns whether it changed."""
    d = conf_dir()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    path = d / "engine.json"
    text = json.dumps(cfg, indent=1) + "\n"
    old = path.read_text(encoding="utf-8") if path.exists() else None
    if old == text:
        _point_at(text)
        return False
    if old is not None:
        try:
            old_name = json.loads(old).get("model_name")
        except ValueError:
            old_name = None
        if old_name != cfg["model_name"]:
            write_private(d / "engine.prev.json", old)
    _point_at(text)                         # first: if it can't be set, nothing has changed
    write_private(path, text)
    return True


def _health(port: int, timeout: float = 3) -> dict:
    # No proxies: this is loopback, and an environment proxy must never see her engine's traffic.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(f"http://127.0.0.1:{port}/health", timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


def engine_busy(e: dict) -> bool:
    """Whether her engine is answering something right now, for anyone: the desk, the phone or a program. An engine that
    is off or doesn't say isn't answering."""
    if os.environ.get("CERYS_NO_RESTART") == "1":
        return False
    try:
        return int((_engine_call(e, "/v1/status").get("activity") or {}).get("in_flight") or 0) > 0
    except Exception:                          # noqa: BLE001 - a courtesy check, never a reason to fail
        return False


def _wait_until_idle(e: dict, say=print, limit: float = 120) -> None:
    """Pinning can take minutes, so she may have started an answer since the switch began: let her finish it."""
    if not engine_busy(e):
        return
    say("waiting for her to finish an answer")
    deadline = time.monotonic() + limit
    while engine_busy(e):
        if time.monotonic() > deadline:
            raise ModelError("she is still answering; try again when she has finished")
        time.sleep(1)


def _read_text(path: Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return None


def _put_back(e: dict, saved: dict[str, str | None], cur: str | None, say=print) -> str:
    """After a failed restart: the files as they were, and her engine on them. Says how that went."""
    for file, text in saved.items():
        if text is None:
            (conf_dir() / file).unlink(missing_ok=True)
        else:
            write_private(conf_dir() / file, text)
    _point_at(saved["engine.json"])
    if not cur:
        return "nothing was changed"
    say(f"going back to {cur}")
    try:
        restart_engine(e, cur, say)
    except ModelError as err:
        return f"{cur} is chosen again, but her engine didn't come back with it either ({err})"
    return f"she is back on {cur}"


def restart_engine(e: dict, name: str, say=print) -> None:
    """Restart cerys-engine so it reads the new engine.json, and wait until its door answers. The model itself
    loads on the first request (lazy). CERYS_NO_RESTART=1 (tests) skips this."""
    if os.environ.get("CERYS_NO_RESTART") == "1":
        return
    say("restarting her engine")
    subprocess.run(["systemctl", "--user", "reset-failed", "cerys-engine.service"], capture_output=True)
    r = subprocess.run(["systemctl", "--user", "restart", "cerys-engine.service"], capture_output=True, text=True)
    if r.returncode != 0:
        raise ModelError(f"her engine didn't restart: {r.stderr.strip()[:200]} "
                         "(systemctl --user status cerys-engine)")
    port = int(e.get("port") or 8191)
    deadline = time.monotonic() + 60
    while True:
        try:
            h = _health(port)
            if h.get("model") not in (None, "", name):
                raise ModelError(f"her engine came back with '{h.get('model')}', not '{name}'")
            return
        except ModelError:
            raise
        except Exception:                      # noqa: BLE001 - still starting
            if time.monotonic() > deadline:
                raise ModelError("her engine didn't answer within a minute after the restart "
                                 "(systemctl --user status cerys-engine)") from None
            time.sleep(0.5)


def _switch_to_api(e: dict, entry: dict, cur: str | None, agreed: bool, say=print) -> dict:
    """Use a model the owner added. Her engine isn't touched: it keeps its model, for programs and for going back. One that a runner
    on this computer has gets the graphics card first."""
    api = api_models.get(entry["name"])
    if api is None:
        raise ModelError("that API model isn't on the list any more")
    if api["runner"]:
        import local_models
        api = local_models.bring_up(e, api, say)
        if entry["name"] != cur:
            api_models.set_active(api["id"], previous=cur if api_models.get(cur or "") else None)
        return {"changed": entry["name"] != cur, "model": api["id"], "previous": cur, "title": api["title"], "tested": ""}
    if entry["name"] == cur:
        return {"changed": False, "model": cur, "previous": cur, "title": entry["title"], "tested": ""}
    if api_models.remote(api) and not agreed:
        raise NeedsConsent(api_models.consent(api))
    api_models.set_active(api["id"], previous=cur if api_models.get(cur or "") else None)
    return {"changed": True, "model": api["id"], "previous": cur, "title": entry["title"], "tested": ""}


def _use_found(e: dict, target: str, cur: str | None, on: str, say=print) -> dict:
    """A model on this computer that she never used: test it with the program that can run it, then use it everywhere. It goes in an
    empty slot, if she has slots and one is empty."""
    import local_models
    row = local_models.find(e, target)
    api, tested = local_models.adopt(e, row, on, say)
    if api["id"] != cur:
        api_models.set_active(api["id"], previous=cur if api_models.get(cur or "") else None)
    _fill_slot("api", api["id"])
    return {"changed": True, "model": api["id"], "previous": cur, "title": api["title"], "tested": tested, "light": light_offer(api)}


def light_offer(api: dict) -> dict | None:
    """The question whether she should run in light mode with this model: only when it reads slowly here, and it isn't on already."""
    import model_store
    import reading
    return None if model_store.pref(api["id"])["light"] else reading.offer(api.get("read_tps"))


def _fill_slot(kind: str, name: str) -> None:
    """A model that has just passed its first test goes in an empty slot, if she has slots and one is empty."""
    mine = load_settings()["slots"]
    slots = [*mine, None, None, None][:SLOTS] if any(mine) else []
    if slots and None in slots and not any(s and s["name"] == name for s in slots):
        slots[slots.index(None)] = _slot(kind, name)
        save_slots(slots)


def switch(e: dict, target: str, say=print, restart: bool = True, agreed: bool = False, on: str = "") -> dict:
    """Switch her (everywhere) to the model `target` names. Returns {"changed", "model", "previous", "title"}. If her
    engine doesn't come back with it, the model she had is put back and the error says so. A model that runs somewhere
    else needs `agreed`, each time (NeedsConsent says what to). `on`: the runner to use, when more than one can."""
    with switch_lock():
        if restart and engine_busy(e):
            raise ModelError("she is answering something right now; try again when she has finished")
        cur = current_model()
        everything = catalog(e, cur, all_models=True)
        # A full name is that model, in a slot or not (undo, Settings), even if part of a slot's title says the same.
        entry = next((en for en in everything if en["name"] == target.strip()), None)
        if entry is None:
            try:
                entry = resolve(target, catalog(e, cur))
            except ModelError:
                if target.strip().isdigit():
                    raise
                try:
                    entry = resolve(target, everything)
                except ModelError as err:
                    if "matches" in str(err):
                        raise
                    return _use_found(e, target, cur, on, say)
        if on and entry.get("runner") and on != entry["runner"]:
            import local_models
            return _use_found(e, local_models.same_model(e, entry), cur, on, say)
        if entry["status"] != "ready":
            raise ModelError(f"{entry['name']}: {entry['note']}")
        name = entry["name"]
        if entry.get("kind") == "api":
            return _switch_to_api(e, entry, cur, agreed, say)
        was, cur = cur, engine_model()              # below, `cur` is her engine's model: what a failed switch goes back to
        # A model she has never run is tested on its first switch; one she has been running was tested by use.
        trial = restart and name != cur and os.environ.get("CERYS_NO_RESTART") != "1" and not entry["tested"]
        tested = ""
        if trial:
            save_trial(name, None)                  # until the test has ended: a model that was only copied has not been tried
        try:
            cfg = pin_model(e, name, say)
        except BadEngine as err:
            save_trial(name, False, str(err))
            raise
        if restart and name != cur:
            _wait_until_idle(e, say)
        if restart:
            runners.make_room(api_models.models(), None)      # what Ollama or llama.cpp holds for her: one big model fits
        saved = {file: _read_text(conf_dir() / file) for file in ("engine.json", "engine.prev.json")}
        changed = False
        try:                                            # from the first write on: being told to stop can come between any two lines
            changed = write_engine_config(cfg)
            if changed and restart:
                restart_engine(e, name, say)
                if trial:
                    tested = try_model(e, name, say)
                    save_trial(name, True)
        except ModelError as err:
            if not changed:                             # it couldn't be written: she still has what she had
                raise
            if trial:
                save_trial(name, False, str(err))
            raise ModelError(f"{err}; {_put_back(e, saved, cur, say)}") from None
        except BaseException:                           # stopped half-way (Ctrl+C, the brain closing): never leave a half-made switch
            written = _read_text(conf_dir() / "engine.json") != saved["engine.json"]
            _put_back(e, saved, cur if written and restart else None, say)          # before that, her engine has no reason to restart
            raise
        if tested:
            _fill_slot("strata", name)
        model_store.mark_used(cur, name)            # for the library's "not used any more"
        if was != cur:                              # she used an API model until now
            api_models.set_active(None, previous=was)
        elif changed:
            api_models.set_active(None)
        return {"changed": changed or was != cur, "model": name, "previous": was, "title": entry["title"], "tested": tested}


def previous_model() -> str | None:
    """The model before the last switch, for undo."""
    if (api := api_models.previous()):
        return api
    if api_models.active():
        return engine_model()
    try:
        name = json.loads((conf_dir() / "engine.prev.json").read_text(encoding="utf-8")).get("model_name")
    except (OSError, ValueError, AttributeError):
        return None
    return name if isinstance(name, str) and name else None
