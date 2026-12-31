"""Every model on this computer, what can run it, and one click to use it.

`look()` puts together the files (scripts/model_files.py) and what the runners say (scripts/runners.py): for each model which
programs here can run it, which of them is best and why, and whether it fits (scripts/model_fit.py). The same file in Ollama and in a
folder is one model with two runners.

`adopt()` is the one click: it gives the model a window that is big enough, loads it, tests it with a few fixed questions (does it
answer, does it use tools, does it see pictures, how fast), and only then makes an entry for it (scripts/api_models.py). The switch
itself is engine_models.switch, as for every other model. If anything fails, she keeps the model she had.

Nothing is downloaded, and nothing of the owner's is in the questions. Standard library only.
"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import re
import time
from pathlib import Path

import api_models
import engine_models as em
import model_files as mf
import model_fit
import model_store
import reading
import runners

USABLE = ("ollama", "llamacpp")         # a click is enough; Strata has to set a model up first
NOTES = {
    "not_running": "Ollama has it, but isn't running. Start it with: sudo systemctl start ollama",
    "no_runner": "It needs a program that runs models: Ollama or llama.cpp.",
    "no_llamacpp": "Ollama doesn't have it. llama.cpp may be able to run it, but isn't installed here.",
    "unsupported": "Nothing that is installed here can run this kind of model.",
}


def _load_parsing():
    """The Repls' own reader of written tool calls (desk/parsing.py), so that the test and the use agree."""
    spec = importlib.util.spec_from_file_location("local_models_parsing", em.ROOT / "desk" / "parsing.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


parsing = _load_parsing()


# ---------- looking ----------

def ref_id(ref: str) -> str:
    return "ollama-" + hashlib.sha256(ref.encode()).hexdigest()[:16]


def entry_id(runner: str, ref: str) -> str:
    """The same model always gets the same entry, so its slot, its settings and its scorecard stay."""
    return f"api-{runner}-{hashlib.sha256(ref.encode()).hexdigest()[:12]}"


def short_title(ref: str) -> str:
    return ref.rsplit("/", 1)[-1].removesuffix(":latest")


def look(e: dict, hw: dict | None = None) -> list[dict]:
    """Every model that isn't set up in Strata. Besides what model_files.found() says:
    "status"  can_use (one click), not_set_up (Strata, once), too_big, small_window, not_running, no_runner, unsupported, missing, unknown
    "runs_on" [{"runner", "title", "ok": it can right now, "ref"}], "best" and "best_why"
    "fit"     model_fit.fit(), "setup": the id for Strata's setup, or "\""""
    hw = hw or model_fit.hardware()
    ollama, llama = runners.get("ollama", str(e.get("ollama_url") or "")), runners.get("llamacpp")
    up = ollama.info()
    has = {m["ref"].removesuffix(":latest"): m for m in ollama.models()} if up["running"] else {}
    place = {"hw": hw, "ollama": ollama, "up": up, "llama": bool(llama.exe)}
    out, told = [], set()
    for row in mf.found(e):
        refs = [r for r in dict.fromkeys(x.removesuffix(":latest") for x in row.pop("refs", []))
                if (r in has or not up["running"]) and not runners.OWN_MODEL.match(r)]
        told.update(refs)
        if row["where"] != "Ollama":
            out.append(_judge(row, has.get(refs[0]) or {"ref": refs[0]} if refs else None, place))
            refs = refs[1:]
        elif not refs and not up["running"]:
            refs = [row["title"]]
        # two names in Ollama can have instructions and settings of their own: they stay two models
        out += [_judge({**row, "name": ref_id(r), "title": short_title(r), "where": "Ollama", "file_id": row["name"]}, has.get(r) or {"ref": r}, place)
                for r in refs]
    for ref, m in has.items():                 # its files can't be read from here, or lie somewhere else
        if ref not in told:
            out.append(_judge({"name": ref_id(ref), "title": short_title(ref), "size_bytes": m["size"], "path": "", "where": "Ollama", "arch": "",
                               "shape": {"context_length": m["context"]} if m["context"] else {}, "status": "unknown", "note": ""}, m, place))
    for s in llama.own_servers() if place["llama"] or not has else []:
        if s["model"] or s["locked"]:
            out.append(_own_server(s))
    return sorted(out, key=lambda r: (r["status"] != "can_use", r["title"].lower()))


def _own_server(s: dict) -> dict:
    """A llama-server the owner started: it runs already, so there is nothing to judge."""
    port = s["base_url"].split(":")[2].split("/")[0]
    title = Path(s["model"]).name.removesuffix(".gguf") or "A llama-server of yours"
    window = s["context"] or 0
    small = 0 < window < model_fit.NEED_WINDOW
    note = ("It wants a key: add it by its address, under API models." if s["locked"] else
            f"You started it with a window of {window:,} tokens, and she needs {model_fit.NEED_WINDOW:,} (llama-server -c {model_fit.NEED_WINDOW})."
            if small else "Runs already: you started it.")
    fits = {"word": "small_window" if small else "unknown", "text": "", "window": window or model_fit.NEED_WINDOW, "need": 0}
    return {"name": f"server-{port}", "title": title, "size_bytes": s["size"], "path": "", "where": f"llama-server, port {port}", "arch": "", "shape": {},
            "status": "small_window" if small else "unknown" if s["locked"] else "can_use", "note": note, "fit": fits, "setup": "",
            "runs_on": [{"runner": "llamacpp", "title": "llama.cpp", "ok": not small and not s["locked"], "ref": s["base_url"]}],
            "best": "llamacpp", "best_why": "It runs already."}


def _judge(row: dict, held: dict | None, place: dict) -> dict:
    """`held`: what Ollama says about it, or None when Ollama doesn't have it."""
    base = row["status"]
    file_id = row.pop("file_id", row["name"])
    row = {"runs_on": [], "best": "", "best_why": "", "setup": file_id if base == "not_set_up" else "", **row}
    if base == "missing":
        return {**row, "fit": model_fit.fit(0, {}, place["hw"])}
    shape = dict(row["shape"])
    if held and held.get("context"):
        shape.setdefault("context_length", held["context"])
    fits = row["fit"] = model_fit.fit(row["size_bytes"], shape, place["hw"])
    on = row["runs_on"]
    if held:
        on.append({"runner": "ollama", "title": "Ollama", "ok": place["up"]["running"], "ref": held["ref"]})
    if place["llama"] and row["arch"] and row["path"] and mf.llamacpp_runs(row["arch"]):
        on.append({"runner": "llamacpp", "title": "llama.cpp", "ok": True, "ref": row["path"]})
    if row["setup"]:
        on.append({"runner": "strata", "title": "Strata", "ok": False, "ref": file_id})
    now = [r["runner"] for r in on if r["ok"]]
    if not on:
        if base == "unknown":
            return row
        return {**row, "status": "unsupported", "note": NOTES["unsupported" if place["llama"] else "no_llamacpp" if place["up"]["here"] else "no_runner"]}
    if fits["word"] == "small_window":
        return {**row, "status": "small_window", "note": f"Its window is {fits['window']:,} tokens at most. Her instructions and tools need {model_fit.NEED_WINDOW:,}."}
    if row["setup"] and (not now or fits["word"] in ("partly", "too_big")):
        why = "Strata is made for models that are bigger than the graphics card." if fits["word"] in ("partly", "too_big") else "Strata should run it."
        row.update(best="strata", best_why=why + " It has to be set up once.")
    elif "ollama" in now:
        row.update(best="ollama", best_why="Ollama has it already.")
    elif now:
        row.update(best="llamacpp", best_why="llama.cpp runs the file where it is.")
    if fits["word"] == "too_big" and now:
        return {**row, "status": "not_set_up" if row["setup"] else "too_big", "note": row["best_why"] if row["setup"] else fits["text"]}
    if now:
        return {**row, "status": "can_use", "note": fits["text"]}
    if row["setup"]:
        return {**row, "status": "not_set_up", "note": mf.NOTES["not_set_up"]}
    return {**row, "status": "not_running", "note": NOTES["not_running"]}


def everything(e: dict) -> list[dict]:
    """All of them in one list: set up in Strata, by address, used before with a runner, and the rest. A model that has an entry is
    listed once, as that entry."""
    known = [{"kind": "strata", **en} for en in em.catalog(e, all_models=True) if en["status"] != "not_set_up"]
    entries = {(en["runner"], en["ref"]): en for en in known if en.get("runner")}
    rest = []
    for row in look(e):
        used = [entries[k] for r in row["runs_on"] if (k := (r["runner"], r["ref"])) in entries]
        for en in used:
            en.update(runs_on=row["runs_on"], fit=row["fit"], best=row["best"], best_why=row["best_why"], setup=row["setup"])
        if not used:
            rest.append({"current": False, "default": False, "pinned": False, "kind": "found", **row})
    return known + rest


# ---------- the first start ----------

def first_start(e: dict, models: list[dict]) -> dict:
    """{"chosen": she has a model, "offer": the one to suggest, or None, "hint": how to get one}. It only suggests: nothing is
    chosen, loaded or downloaded by itself."""
    named = _named_in_settings(e)
    if em.current_model() or named["fine"]:
        return {"chosen": True, "offer": None, "hint": ""}
    ready = [m for m in models if m["status"] == "ready"]
    rank = {"card": 0, "unknown": 1, "partly": 2, "memory": 3}
    is_named = lambda m: any(r["ref"].removesuffix(":latest") == named["ref"] for r in m["runs_on"] if r["runner"] == "ollama")  # noqa: E731
    usable = sorted((m for m in models if m["status"] == "can_use"), key=lambda m: (not is_named(m), rank.get(m["fit"]["word"], 4), -m["size_bytes"]))
    if ready or usable:
        m = (ready or usable)[0]
        return {"chosen": False, "hint": "", "offer": {k: m.get(k) for k in ("name", "title", "best", "best_why", "size_bytes", "fit", "where")}}
    hw = model_fit.hardware()
    most = model_fit.biggest_on_card(hw)
    size = (f"The graphics card has {hw['vram'] / model_fit.GIB:.0f} GB, so a model of up to about {most / model_fit.GIB:.0f} GB is quick here." if most else
            f"There is no graphics card she can use, so take a small one: this computer has {hw['ram'] / model_fit.GIB:.0f} GB of memory.")
    idle = any(m["status"] == "not_running" for m in models)
    get = NOTES["not_running"] + "." if idle else "Get Ollama (ollama.com) and a model that is good with tools. It shows up here by itself."
    import known_models
    found = None if idle else known_models.suggest(hw)
    named = f" {known_models.sentence(found)}" if found else ""
    return {"chosen": False, "offer": None, "hint": f"{get} {size}{named} Nothing is downloaded for you."}


def _named_in_settings(e: dict) -> dict:
    """{"ref": the model that [model] of config/settings.toml names, when Ollama has it, "fine": and Ollama gives it a window that is big
    enough}. If it doesn't, or doesn't say, she would lose her tools without a word: then this model is offered, and "Use" repairs it."""
    base, name = str(e.get("base_url") or "").rstrip("/").removesuffix("/v1"), e["default_model"].removesuffix(":latest")
    ollama = runners.get("ollama", base) if base.endswith(":11434") else None
    ref = next((m["ref"] for m in ollama.models() if m["ref"].removesuffix(":latest") == name), "") if ollama else ""
    if not ref:
        return {"ref": "", "fine": False}
    try:
        window = next((m["context"] for m in ollama.loaded() if runners._same(m["model"], ref)), None) or ollama.show(ref)["serving"]
    except runners.RunnerError:
        window = None
    return {"ref": name, "fine": bool(window and window >= runners.NEED_WINDOW)}


# ---------- one click ----------

def find(e: dict, target: str) -> dict:
    """A model of look() by its id, its name in Ollama, or a unique part of its name."""
    t, rows = target.strip(), look(e)
    refs = lambda r: [x["ref"].removesuffix(":latest").lower() for x in r["runs_on"] if x["runner"] == "ollama"]  # noqa: E731
    for row in rows:
        if t == row["name"] or t.removesuffix(":latest").lower() in refs(row):
            return row
    low = t.lower()
    hits = [r for r in rows if low in r["title"].lower() or any(low in x for x in refs(r))]
    usable = [r for r in hits if r["status"] == "can_use"]
    if len(hits) == 1 or len(usable) == 1:
        return hits[0] if len(hits) == 1 else usable[0]
    if not hits:
        raise em.ModelError(f"no model matching '{t}'; /model lists them")
    raise em.ModelError(f"'{t}' matches {len(hits)} models: " + ", ".join(r["title"] for r in hits[:6]))


def free_the_card(e: dict, keep: str | None, say=print) -> None:
    """Before a runner loads a model: her engine, and what she loaded with a runner before, let go of the card."""
    if (em.conf_dir() / "engine.json").exists():
        status = {}
        try:
            status = em._engine_call(e, "/v1/status")
        except Exception:  # noqa: BLE001 - off, or no engine at all: then it holds nothing
            pass
        if status.get("loaded") is True:
            say("giving the graphics card back")
            try:
                em._engine_call(e, "/unload", {}, 120)
            except Exception:  # noqa: BLE001 - a 409: she is answering for somebody
                raise em.ModelError("her engine is answering something right now; try again when it has finished") from None
    runners.make_room(api_models.models(), keep)


def same_model(e: dict, entry: dict) -> str:
    """The id in look() of the model that an entry of the catalog stands for."""
    for row in look(e):
        if any((r["runner"], r["ref"]) == (entry["runner"], entry["ref"]) for r in row["runs_on"]):
            return row["name"]
    raise em.ModelError(f"{entry['title']} isn't on this computer any more")


def bring_up(e: dict, api: dict, say=print) -> dict:
    """An entry that was tested before is used again: free the card for it, and repair a window that got too small since."""
    free_the_card(e, api["id"], say)
    runner = runners.of(api)
    try:
        if api["runner"] == "ollama":
            real = runner.state(api)["context"] or runner.show(api["model"])["serving"]
            if real and real < runners.NEED_WINDOW:
                say(f"Ollama gives it a window of only {real:,} tokens now")
                return adopt(e, find(e, same_model(e, {"title": api["title"], "runner": api["runner"], "ref": api["ref"]})), "ollama", say)[0]
        runner.ready(api, api_models.key(api["id"]), say)
    except runners.RunnerError as err:
        raise em.ModelError(f"{api['title']}: {err}") from None
    return api


def adopt(e: dict, row: dict, on: str = "", say=print) -> tuple[dict, str]:
    """Test the model and make an entry for it: (entry, what it can). Raises ModelError saying what went wrong; then nothing has changed."""
    can = [r for r in row["runs_on"] if r["ok"] and r["runner"] in USABLE]
    if row["status"] != "can_use" or not can:
        raise em.ModelError(f"{row['title']}: {row['note'] or 'nothing here can run it now'}")
    if on and on not in [r["runner"] for r in can]:
        raise em.ModelError(f"{runners.TITLES.get(on, on)} can't run {row['title']} here")
    choice = next((r for r in can if r["runner"] == (on or row["best"])), can[0])
    title = runners.TITLES[choice["runner"]]
    free_the_card(e, None, say)
    undo = None
    try:
        entry, key, undo = (_with_ollama if choice["runner"] == "ollama" else _with_llamacpp)(e, row, choice["ref"], say)
        say(f"testing it with {title}: does it answer, does it use tools")
        entry.update(try_out(entry, key, say))
        if choice["runner"] == "ollama":
            entry = _check_window(entry, say)
        tested = what_it_can(entry)
        entry, _gone = api_models.put_local(entry, key, keep=tuple(s["name"] for s in e.get("slots") or [] if s))
        for old in _gone:
            forget(old)
    except (runners.RunnerError, api_models.ApiError, em.ModelError) as err:
        if undo:
            undo()
        raise em.ModelError(f"{row['title']} doesn't work with {title}: {err}") from None
    except BaseException:                       # stopped half-way: nothing of it stays
        if undo:
            undo()
        raise
    say(f"it {tested}")
    return entry, tested


def _with_ollama(e: dict, row: dict, ref: str, say) -> tuple[dict, str, object]:
    ollama = runners.get("ollama", str(e.get("ollama_url") or ""))
    said = ollama.show(ref)
    if "completion" not in (said["can"] or ["completion"]):
        raise em.ModelError("it isn't a model that talks")
    ident = entry_id("ollama", ref)
    # Ollama says nothing when its window is too small: it cuts off the beginning, and she loses her tools
    model, window, made = ref, said["serving"], ""
    longest = said["shape"].get("context_length")
    if not window or window < runners.NEED_WINDOW:
        window = row["fit"]["window"]
        say(f"giving it a window of {window:,} tokens in Ollama (a second name for the same files)")
        model = made = ollama.widen(ref, window)
    window = min(window, longest) if longest else window

    def undo() -> None:
        ollama.unload(model)
        if made and not any(m["model"] == made for m in api_models.models()):
            ollama.forget(made)
    return {"id": ident, "title": row["title"], "base_url": ollama.base_url, "model": model, "context": window, "runner": "ollama", "ref": ref,
            "on_this_computer": True, "thinking": "thinking" in said["can"], "size_bytes": row["size_bytes"],
            "_vision": "vision" in said["can"]}, "", undo


def _check_window(entry: dict, say) -> dict:
    """What it was promised isn't what counts: Ollama says now which window it really gave the model."""
    ollama = runners.of(entry)
    real = ollama.state(entry)["context"]
    if not real:
        return entry
    if real < runners.NEED_WINDOW and entry["model"] == entry["ref"]:
        say(f"Ollama gave it a window of only {real:,} tokens; making it {runners.NEED_WINDOW:,}")
        ollama.unload(entry["model"])
        entry = {**entry, "model": ollama.widen(entry["ref"], runners.NEED_WINDOW), "context": runners.NEED_WINDOW}
        api_models.test(entry["base_url"], entry["model"], "", more=runners.extras(_plain(entry), _think_for(entry)), timeout=runners.LOAD_S)
        real = ollama.state(entry)["context"] or 0
    if real < runners.NEED_WINDOW:
        made = entry["model"]
        ollama.unload(made)
        ollama.forget(made)
        raise em.ModelError(f"Ollama gives it a window of only {real:,} tokens, and she needs {runners.NEED_WINDOW:,}")
    return {**entry, "context": min(entry["context"], real)}


_THINK_TEMPLATE_MARKERS = ("enable_thinking", "reasoning_effort", "reasoning_content", "thinking_mode")


def _template_thinks(props: dict | None) -> bool:
    """Whether the llama.cpp chat template exposes a switch or level for thinking (enable_thinking, reasoning_effort,
    reasoning_content or thinking_mode). A plain template is not called thinking-capable."""
    text = str((props or {}).get("chat_template") or "").lower()
    return any(marker in text for marker in _THINK_TEMPLATE_MARKERS)


def _with_llamacpp(e: dict, row: dict, ref: str, say) -> tuple[dict, str, object]:
    llama = runners.get("llamacpp")
    if row["name"].startswith("server-"):       # it runs already, and isn't hers to stop
        model = next((s["model"] for s in llama.own_servers() if s["base_url"] == ref), "")
        if not model:
            raise em.ModelError("it isn't running any more")
        props = llama.props(ref, "")
        return {"id": entry_id("llamacpp", ref), "title": row["title"], "base_url": ref, "model": model, "context": row["fit"]["window"],
                "runner": "llamacpp", "ref": ref, "on_this_computer": True, "thinking": _template_thinks(props),
                "size_bytes": row["size_bytes"], "_vision": (props.get("modalities") or {}).get("vision") is True}, "", None
    slug = re.sub(r"[^a-z0-9.-]+", "-", row["title"].lower()).strip("-.")[:80] or "model"
    before = llama.env_file.read_text(encoding="utf-8") if llama.env_file.is_file() else None

    def undo() -> None:
        llama.stop()
        if before is None:
            llama.env_file.unlink(missing_ok=True)
        else:
            em.write_private(llama.env_file, before)
    try:
        key = llama.configure(ref, slug, row["fit"]["window"], reader=runners.reader_beside(ref), idle_s=int(e.get("idle_unload_s") or 0))
        say(f"loading it with llama.cpp, with a window of {row['fit']['window']:,} tokens")
        llama.restart()
        llama.wait(llama.base_url, key)
    except BaseException:
        undo()
        raise
    props = llama.props(llama.base_url, key)
    return {"id": entry_id("llamacpp", ref), "title": row["title"], "base_url": llama.base_url, "model": slug, "context": row["fit"]["window"],
            "runner": "llamacpp", "ref": ref, "on_this_computer": True, "thinking": _template_thinks(props),
            "size_bytes": row["size_bytes"], "_vision": (props.get("modalities") or {}).get("vision") is True}, key, undo


def _plain(entry: dict) -> dict:
    return {"runner": entry["runner"], "thinking": entry.get("thinking") is True}


def _think_for(entry: dict) -> str:
    """The level the first-use test asks with: the model's own setting, else a real level for a thinking model."""
    return model_store.effective_think(entry.get("id"), "medium" if entry.get("thinking") else "off")


def try_out(entry: dict, key: str, say=print) -> dict:
    """{"tools", "prompted", "pictures", "usage", "read_tps", "write_tps"} by fixed questions."""
    base, model, more = entry["base_url"], entry["model"], runners.extras(_plain(entry), _think_for(entry))
    can = api_models.test(base, model, key, more=more, timeout=runners.LOAD_S)
    can["pictures"] = can["pictures"] and entry.pop("_vision", False)        # it may answer without having seen anything
    can["prompted"] = False

    def ask(messages: list[dict], **extra) -> dict:
        body = {"model": model, "messages": messages, "stream": True, **more, **extra}
        if can["usage"]:
            body["stream_options"] = {"include_usage": True}
        return api_models.call(base, "/chat/completions", key, body, timeout=300)
    if not can["tools"]:
        say("it has no tool calls of its own; trying the written ones")
        rules = f"{parsing.PROTOCOL}\n\nAvailable tools:\n{parsing.describe_tools([api_models._TOOL])}"
        text, _ = api_models._delta(ask([{"role": "system", "content": rules}, {"role": "user", "content": "What time is it in Lisbon? Use the tool."}],
                                        max_tokens=400)["events"])
        can["prompted"] = any(c["tool"] == "get_time" and c["args"].get("city") for c in parsing.extract_tool_calls(text, {"get_time"}))
    t0 = time.monotonic()
    events = ask([{"role": "user", "content": "Write about 80 words about the sea."}], max_tokens=140)["events"]
    can["write_tps"] = _speed(events, time.monotonic() - t0)
    say("how fast does it read")
    t0 = time.monotonic()
    events = ask([{"role": "user", "content": reading.filler(int(time.time()) % 100_000) + "\n\nReply with one word: read"}], max_tokens=1)["events"]
    can["read_tps"] = _read_speed(events, time.monotonic() - t0)
    return can


def _read_speed(events: list[dict], seconds: float) -> float | None:
    """The same for reading. One word was written, so nearly all of the time was reading."""
    for ev in reversed(events):
        said = (ev.get("timings") or {}).get("prompt_per_second") if isinstance(ev, dict) else None
        if isinstance(said, (int, float)) and said > 0:
            return round(said, 1)
    count = next((ev["usage"].get("prompt_tokens") for ev in reversed(events) if isinstance(ev, dict) and isinstance(ev.get("usage"), dict)), None)
    return round((count if type(count) is int and count > 100 else reading.SAMPLE_TOKENS) / seconds, 1) if seconds > 0 else None


def _speed(events: list[dict], seconds: float) -> float | None:
    """Tokens a second: the runner's own number, or what it wrote in the time it took."""
    for ev in reversed(events):
        said = (ev.get("timings") or {}).get("predicted_per_second") if isinstance(ev, dict) else None
        if isinstance(said, (int, float)) and said > 0:
            return round(said, 1)
    count = next((ev["usage"].get("completion_tokens") for ev in reversed(events) if isinstance(ev, dict) and isinstance(ev.get("usage"), dict)), None)
    return round(count / seconds, 1) if type(count) is int and count > 4 and seconds > 0 else None


def what_it_can(entry: dict) -> str:
    tools = "uses tools" if entry["tools"] else "uses tools with help" if entry["prompted"] else "only talks: it can't use tools"
    return tools + (", sees pictures" if entry["pictures"] else "") + (f", writes about {entry['write_tps']:.0f} tokens a second" if entry.get("write_tps") else "")


def forget(entry: dict) -> None:
    """After an entry is gone: what was made for it goes too. The owner's own models are never touched."""
    if entry["runner"] == "ollama":
        ollama = runners.of(entry)
        if entry["model"] != entry["ref"] and not any(m["model"] == entry["model"] for m in api_models.models()):
            ollama.unload(entry["model"])
            ollama.forget(entry["model"])
    elif entry["runner"] == "llamacpp":
        llama = runners.of(entry)
        if llama.hers(entry) and llama.configured()["file"] == entry["ref"]:
            llama.stop()
            llama.env_file.unlink(missing_ok=True)


def drop(e: dict, name: str, on: str = "") -> dict:
    """Take a model that a runner has off her list. The model itself stays where it is; only what was made for her goes."""
    mine = [m for m in api_models.models() if m["runner"]]
    hits = [m for m in mine if m["id"] == name] or [m for m in mine if name.strip() and name.strip().lower() in m["title"].lower()]
    hits = [m for m in hits if on in ("", m["runner"])]
    if len(hits) != 1:
        raise em.ModelError(f"'{name}' matches {len(hits)} models: " + ", ".join(f"{m['title']} with {runners.TITLES[m['runner']]}" for m in hits[:6]) if hits else "that isn't a model of Ollama or llama.cpp that she has used")
    entry = hits[0]
    name = entry["id"]
    if em.current_model() == name:
        raise em.ModelError("she uses it now; switch to another model first")
    with em.switch_lock():
        slots = em.load_settings()["slots"]
        if any(s and s["name"] == name for s in slots):
            em.save_slots(([None if s and s["name"] == name else s for s in slots] + [None] * em.SLOTS)[:em.SLOTS])
        api_models.remove(name)
        forget(entry)
    return {"model": name, "title": entry["title"]}


def main() -> int:
    """scripts/local_models.py: the list as JSON, to look at by hand. use_model.py is what the Repls and Desktop run."""
    print(json.dumps(look(em.load_settings()), indent=1))
    return 0


if __name__ == "__main__":
    main()
