#!/usr/bin/env python3
"""Set up a model she has never used, with Strata's own setup (Cerys Desktop's Settings, "Set up").

    scripts/setup_model.py --json plan <id>                what it is, what would be chosen, and what stands in the way
    scripts/setup_model.py --json run <id> [--name NAME] [--download]
<id> is a model's name in `use_model.py --slots` (file-...). Progress goes to stderr, one JSON result to stdout.

This is the one place that writes to the Strata Terminal's folder, by running Strata's setup.py the way its own CLI does:
  - without a network (dead proxies and offline switches), unless --download: then it may fetch what is missing;
  - with every choice passed, so `--yes` picks nothing by itself, and never starting the model;
  - paused while she answers, one at a time, and only when Strata's version matches her pinned copy;
  - if it fails or is cancelled (SIGTERM), what it had made is removed: only new packs, prepared folders and run configs.
The owner's model files are never moved, changed or deleted. Nothing here touches her engine or her slots.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import engine_models as em
import model_files as mf

CONTEXT, KV = 131072, "int8"                     # as every model she uses was set up
SPARE = 10 * 2**30                               # room to leave on the disk
LINKS = Path(os.environ.get("CERYS_MODEL_LINKS") or Path.home() / ".local" / "share" / "cerys" / "model-links")


class Cancelled(Exception):
    pass


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40].strip("-") or "model"


def strata_env(state: Path, download: bool) -> dict:
    env = {k: v for k, v in os.environ.items() if not k.upper().endswith("_PROXY") and not k.startswith(("STRATA_", "PYTHON"))}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONNOUSERSITE="1", PYTHONUNBUFFERED="1", PYTHONUTF8="1",
               XDG_STATE_HOME=str(state), STRATA_CONTROL_INSTALL="1")
    if not download:
        env.update({k: "http://127.0.0.1:9" for k in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy",
                                                      "all_proxy")})
        env.update(NO_PROXY="127.0.0.1,localhost", no_proxy="127.0.0.1,localhost", HF_HUB_OFFLINE="1", PIP_NO_INDEX="1")
    return env


def _python(control: Path) -> str:
    own = control / "python" / "bin" / "python3.12"
    return str(own if own.exists() else sys.executable)


def _source(model: dict, make: bool = False) -> Path:
    """The path to hand to Strata. Ollama's files have no name Strata accepts, so they get a link of their own."""
    path = Path(model["path"])
    if path.suffix.lower() == ".gguf":
        return path
    folder = LINKS / slug(model["title"])
    link = folder / f"{slug(model['title'])}.gguf"
    if make:
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        reader = next((r for n, p, r in mf._ollama() if n == model["title"]), None)
        for name, target in ((link, path), (folder / f"mmproj-{slug(model['title'])}.gguf", reader)):
            if target is not None:
                name.unlink(missing_ok=True)
                name.symlink_to(target)
    return link


def _unlink(link: Path) -> None:
    shutil.rmtree(link.parent, ignore_errors=True)      # links only; the files they point at stay
    with contextlib.suppress(OSError):
        LINKS.rmdir()                                   # when it was the last one


def find(e: dict, ident: str) -> dict:
    if ident.startswith("ollama-"):                # the list names a model of Ollama's by its name there, not by its file
        import local_models
        ident = next((m["setup"] for m in local_models.look(e) if m["name"] == ident), ident)
    model = next((m for m in mf.found(e) if m["name"] == ident), None)
    if model is None:
        raise em.ModelError("that model isn't on the list any more")
    return model


def other_setup_running(control: Path) -> bool:
    """The Strata Terminal's own setup, or one started by hand."""
    for p in Path("/proc").glob("[0-9]*/cmdline"):
        with contextlib.suppress(OSError):
            args = p.read_bytes().split(b"\0")
            if any(a.endswith(b"/setup.py") and str(control.parent).encode() in a for a in args) and int(p.parent.name) != os.getpid():
                return True
    return False


def plan(e: dict, ident: str) -> dict:
    """What setup would do. Strata looks at the files (`models import --plan`), which changes nothing; its state folder is
    a throwaway one."""
    model = find(e, ident)
    if model["status"] != "not_set_up":
        raise em.ModelError(model["note"])
    control = mf.control_dir(e)
    if control is None:
        raise em.ModelError("the Strata Terminal isn't installed here")
    out = {"model": {k: model[k] for k in ("name", "title", "size_bytes", "where", "arch")}, "blocked": "", "notes": [],
           "context": CONTEXT, "kv": KV, "label": model["title"]}
    theirs, hers = em._terminal_version(control), em._terminal_version(e["pin_dir"] / "terminal")
    if theirs != hers:
        out["blocked"] = (f"Strata was updated to {theirs}, and Cerys's own copy is {hers}. Her copy has to be updated first: "
                          "scripts/new_pin.py in ~/cerys, in a terminal.")
        return out
    made = not _source(model).exists()
    source = _source(model, make=True)
    try:
        with tempfile.TemporaryDirectory(prefix="cerys-strata-") as state:
            r = subprocess.run([_python(control), "strata.py", "models", "import", str(source), "--plan", "--output", "json"],
                               cwd=control, env=strata_env(Path(state), False), capture_output=True, text=True, timeout=120)
        data = json.loads(r.stdout)["plan"]
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        raise em.ModelError("Strata couldn't look at these files") from None
    finally:
        if made and source != Path(model["path"]):
            _unlink(source)
    pick = data.get("candidate_selection") or {}
    if not pick.get("family") or not pick.get("model"):
        out["blocked"] = " ".join(dict.fromkeys(str(x) for x in data.get("plain_issues") or [])) or "Strata doesn't know this model."
        return out
    if data.get("issues"):
        out["blocked"] = " ".join(dict.fromkeys(str(x) for x in data.get("plain_issues") or data["issues"]))
    out.update(family=str(pick["family"]), size=str(pick["model"]), custom=pick.get("custom") is True,
               runs_as=f"{pick.get('family_title') or pick['family']} {pick['model']}", pictures=data.get("reads_pictures") is True)
    if out["custom"]:
        out["notes"].append(f"Strata hasn't tested exactly these files. They have the layout of {out['runs_as']}, so it runs them as that.")
    # Strata keeps one prepared copy per size of this family; another fine-tune of the same size would replace it.
    users = {name for name, (_, cfg) in em.terminal_configs(e).items()
             if any(f"/{out['family']}/prepared/{out['size']}/" in str(a) for a in cfg.get("args") or [])}
    if users and not out["blocked"]:
        out["blocked"] = (f"Strata keeps one prepared copy per size, and {', '.join(sorted(users))} uses the one for {out['size']}. "
                          "Setting this up would break that model in Strata.")
    free = shutil.disk_usage(e["strata_data"] if e["strata_data"].exists() else e["strata_root"]).free
    out.update(need_bytes=model["size_bytes"] + SPARE, free_bytes=free)
    if free < out["need_bytes"] and not out["blocked"]:
        out["blocked"] = (f"There is {free / 2**30:.0f} GB free, and setup can need {out['need_bytes'] / 2**30:.0f} GB: "
                          "its prepared files can be as big as the model.")
    return out


def _places(e: dict) -> list[Path]:
    """What a setup makes: run configs and start scripts, packs, and prepared folders."""
    data = e["strata_data"]
    return [*(e["strata_root"] / "install").glob("*"), *(data / "packs").glob("*"),
            *(p for d in (data / "models").glob("*/prepared") for p in [d, *d.glob("*")])]


def clean_up(e: dict, before: set[Path], link: Path | None) -> None:
    for p in sorted(set(_places(e)) - before, key=lambda p: len(p.parts)):
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p, ignore_errors=True)
        else:
            p.unlink(missing_ok=True)
    if link is not None:
        _unlink(link)


def missing_files(control: Path, source: Path) -> list[dict]:
    """After an offline run stopped: what Strata would fetch, with sizes and where from (its own scan). Best effort."""
    try:
        with tempfile.TemporaryDirectory(prefix="cerys-strata-") as state:
            r = subprocess.run([_python(control), "strata.py", "scan", str(source), "--output", "json"], cwd=control,
                               env=strata_env(Path(state), False), capture_output=True, text=True, timeout=120)
        builds = json.loads(r.stdout).get("builds") or []
        return [{"name": str(m.get("name") or "")[:120], "size_bytes": int(m.get("bytes") or 0), "source": str(m.get("source") or "")[:200]}
                for b in builds for m in b.get("missing") or []][:20]
    except (OSError, ValueError, AttributeError, TypeError, subprocess.TimeoutExpired):
        return []


OFFLINE = re.compile(r"download|fetch|offline|connect|network|could not get|proxy|resolve|reach", re.I)


def run(e: dict, ident: str, name: str = "", download: bool = False, say=print) -> dict:
    chosen = plan(e, ident)
    if chosen["blocked"]:
        raise em.ModelError(chosen["blocked"])
    model, control = find(e, ident), mf.control_dir(e)
    label = " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", name or chosen["label"]).split())[:60]
    d = em.conf_dir()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = os.open(d / ".setup_model.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise em.ModelError("another model is being set up") from None
        if other_setup_running(control):
            raise em.ModelError("Strata is setting something up itself; wait until it is done")
        if em.engine_busy(e):
            raise em.ModelError("she is answering something right now; try again when she has finished")
        before = set(_places(e))
        source = _source(model, make=True)
        link = source if source != Path(model["path"]) else None
        cmd = [_python(control), "setup.py", "--setup", "--yes", "--no-start", "--output", "jsonl", "--gguf-dir", str(source),
               "--family", chosen["family"], "--model", chosen["size"], "--context", str(CONTEXT), "--kv", KV,
               "--vision", "yes" if chosen["pictures"] else "no"]
        if chosen["custom"]:
            cmd += ["--custom-label", label]
        done = False
        try:
            result = _run_setup(e, control, cmd, download, say)
            if result["error"]:
                if not download and OFFLINE.search(result["error"]):
                    return {"done": False, "needs_download": True, "why": result["error"], "files": missing_files(control, source)}
                raise em.ModelError(result["error"])
            config = Path(result["config"] or "/nonexistent")
            made = next((n for n, (p, _) in em.terminal_configs(e).items() if p.name == config.name), None)
            entry = next((en for en in em.catalog(e, all_models=True) if en["name"] == made), None)
            if entry is None:
                raise em.ModelError("Strata's setup ended without a run config")
            if entry["status"] != "ready":
                raise em.ModelError(f"Strata set it up, but her engine can't use it: {entry['note']}")
            done = True
            em.save_trial(entry["name"], None)              # tested on the first switch, whatever an earlier one said
            return {"done": True, "model": entry["name"], "title": entry["title"], "warnings": result["warnings"]}
        finally:
            if not done:
                say("removing what setup had made")
                clean_up(e, before, link)
    finally:
        os.close(lock)


def _run_setup(e: dict, control: Path, cmd: list[str], download: bool, say) -> dict:
    out = {"error": "", "config": None, "warnings": []}
    with tempfile.TemporaryDirectory(prefix="cerys-strata-") as state:
        env = strata_env(Path(state), download)
        env["STRATA_INSTALL_DIR"] = str(e["strata_root"] / "install")
        proc = subprocess.Popen(cmd, cwd=control, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, text=True, start_new_session=True)
        over = threading.Event()

        def make_way() -> None:
            """Setup waits while she answers: it reads whole models from the disk and works the processor."""
            paused = False
            while not over.wait(2):
                busy = em.engine_busy(e)
                if busy != paused:
                    with contextlib.suppress(OSError):
                        os.killpg(proc.pid, signal.SIGSTOP if busy else signal.SIGCONT)
                    paused = busy
                    say("paused while she answers" if busy else "going on")
        watcher = threading.Thread(target=make_way, daemon=True)
        watcher.start()
        try:
            for line in proc.stdout:
                try:
                    ev = json.loads(line)
                    kind = ev.get("event")
                except (ValueError, AttributeError):
                    continue
                if kind == "step":
                    say(f"step {ev.get('n')}: {ev.get('title')}")
                elif kind == "progress" and ev.get("total_bytes"):
                    say(f"{ev.get('label')}: {100 * int(ev.get('done_bytes') or 0) // int(ev['total_bytes'])}%")
                elif kind == "warning":
                    out["warnings"] = [*out["warnings"], str(ev.get("message") or "")[:300]][-8:]
                elif kind == "error":
                    out["error"] = out["error"] or " ".join(str(x) for x in (ev.get("message"), ev.get("hint")) if x)[:500]
                elif kind == "done":
                    out["config"] = ev.get("run_config")
            if proc.wait() != 0 and not out["error"]:
                out["error"] = f"Strata's setup stopped (exit {proc.returncode})"
        finally:
            over.set()
            watcher.join(timeout=5)
            _stop(proc)
    return out


def _stop(proc: subprocess.Popen) -> None:
    for sig in (signal.SIGCONT, signal.SIGTERM, signal.SIGKILL):
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, sig)                   # the whole group: setup runs tools of its own
        if sig == signal.SIGTERM:
            deadline = time.monotonic() + 10
            while proc.poll() is None and time.monotonic() < deadline:
                time.sleep(0.1)
    proc.wait()


def main() -> int:
    ap = argparse.ArgumentParser(description="Set up a model with Strata's own setup.")
    ap.add_argument("--json", action="store_true", help="machine-readable output (Cerys Desktop)")
    ap.add_argument("action", choices=("plan", "run"))
    ap.add_argument("model", help="the model's id, from use_model.py --json --slots")
    ap.add_argument("--name", default="", help="what to call it")
    ap.add_argument("--download", action="store_true", help="allow downloads (after asking the owner)")
    a = ap.parse_args()

    def cancel(*_args):
        raise Cancelled
    signal.signal(signal.SIGTERM, cancel)
    signal.signal(signal.SIGINT, cancel)

    def say(line: str) -> None:
        with contextlib.suppress(OSError):              # whoever watched may be gone; cleaning up goes on
            print(line, file=sys.stderr, flush=True)
    try:
        e = em.load_settings()
        result = plan(e, a.model) if a.action == "plan" else run(e, a.model, a.name, a.download, say)
        print(json.dumps({"ok": True, **result}) if a.json else json.dumps(result, indent=1))
        return 0
    except Cancelled:
        print(json.dumps({"ok": False, "cancelled": True, "error": "setup was cancelled"}) if a.json else "cancelled")
        return 1
    except em.ModelError as err:
        print(json.dumps({"ok": False, "error": str(err)}) if a.json else f"can't set it up: {err}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
