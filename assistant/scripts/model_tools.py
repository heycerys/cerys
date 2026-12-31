#!/usr/bin/env python3
"""Look after her models: load and unload, a test with a scorecard, the library, settings per model, why she is slow, and the
speed history. Both Repls (/model ...) and Cerys Desktop's Model tab run this; what it remembers is in scripts/model_store.py.

    .venv/bin/python scripts/model_tools.py status                 # in memory or not, and when it unloads by itself
    .venv/bin/python scripts/model_tools.py load | unload          # unload gives the graphics card back at once
    .venv/bin/python scripts/model_tools.py test [--slots]         # test the model she runs, or every slot in turn
    .venv/bin/python scripts/model_tools.py scores | library | why
    .venv/bin/python scripts/model_tools.py card                   # the last test of the model she runs, to paste into an issue
    .venv/bin/python scripts/model_tools.py pref NAME [--think low|default] [--context 65536|default]
    .venv/bin/python scripts/model_tools.py history [on|off|clear]
    add --json first for programs: progress goes to stderr, one JSON result to stdout

The test sends fixed, made-up questions with her real system message and tool list, and runs none of the tools she asks for. It
only tests models on this computer. `--slots` switches her to each slot's model and back at the end, whatever happens; while it
runs, everybody who talks to her gets the model under test. Nothing here deletes a model.
"""
from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import urllib.error
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import api_models  # noqa: E402
import engine_models as em  # noqa: E402
import local_models  # noqa: E402
import model_store as store  # noqa: E402
import model_tasks  # noqa: E402
import reading  # noqa: E402
import runners  # noqa: E402

UNUSED_DAYS = 30
GIB = 2 ** 30

# Whether she uses her tools: a dozen everyday requests from the benchmark, by number.
PLAIN = (0, 1, 3, 5, 7, 8, 11, 12, 13, 15, 16, 19)
# The same with a conversation in which she only claimed to have done things. That is where her small models go wrong: they copy
# the claim and call nothing.
CLAIMED = [
    ([("Open Firefox on the desktop.", "Done, Firefox is open."), ("Now open the file manager.", "It's open.")],
     "Open the calculator on the desktop.", {"open_app"}, set()),
    ([("Save a note called ideas with: paint the fence.", "Saved to your notes."), ("Add one called books with: Dune.", "Saved.")],
     "Save a note called shopping with: rice, beans.", {"save_note"}, set()),
    ([("What's on my clipboard?", "There's a web link on it."), ("How much disk space is free?", "About 200 GB.")],
     "What windows are open on my desktop right now?", {"list_windows"}, set()),
    ([("Set a timer for 5 minutes.", "Your timer is running."), ("And remind me to stretch at 3pm.", "I'll remind you at 3.")],
     "Remind me to call the dentist tomorrow at 9am.", {"set_reminder"}, set()),
]


# ---------- in memory or not ----------

def _state(e: dict) -> dict:
    """What her engine says about itself; {} when it doesn't answer."""
    try:
        return em._engine_call(e, "/v1/status")
    except Exception:  # noqa: BLE001 - off, restarting, or busy loading
        return {}


def _title(e: dict, name: str | None) -> str:
    return next((en["title"] for en in em.catalog(e, all_models=True) if en["name"] == name), name or "")


def _runner_entry() -> dict | None:
    """The model she uses, when Ollama or llama.cpp runs it."""
    api = api_models.active()
    return api if api and api.get("runner") else None


def _runner_status(e: dict, api: dict) -> dict:
    import model_fit
    now, hw = runners.state(api), model_fit.hardware()
    return {"answering": now["running"], "loaded": now["loaded"], "busy": now["busy"], "model": api["id"], "title": api["title"],
            "idle_unload_s": int(e.get("idle_unload_s") or 0) if api["runner"] == "llamacpp" else 0, "unloads_in_s": None, "outside": "",
            "vram_used": sum(c["used"] for c in hw["cards"]), "vram_total": hw["vram"], "runner": api["runner"], "runs_on": runners.TITLES[api["runner"]]}


def status(e: dict) -> dict:
    """What runs her now. `unloads_in_s`: seconds until it gives the card back by itself (None: not loaded, busy, never, or not known)."""
    if (api := _runner_entry()):
        return _runner_status(e, api)
    st, api = _state(e), api_models.active()
    act, gpu = st.get("activity") or {}, (st.get("machine") or {}).get("gpu") or {}
    loaded, idle = st.get("loaded") is True, int(e.get("idle_unload_s") or 0)
    busy = int(act.get("in_flight") or 0) > 0
    last = act.get("last_request_at") or st.get("started")
    left = max(0, round(last + idle - time.time())) if loaded and idle and not busy and isinstance(last, (int, float)) else None
    return {"answering": bool(st), "loaded": loaded, "busy": busy, "model": em.engine_model() or "", "title": _title(e, em.engine_model()),
            "idle_unload_s": idle, "unloads_in_s": left, "outside": api["title"] if api else "", "runner": "strata", "runs_on": "Strata",
            "vram_used": int((gpu.get("used_mib") or 0) * 2 ** 20), "vram_total": int((gpu.get("total_mib") or 0) * 2 ** 20)}


def _control(e: dict, path: str, timeout: float) -> None:
    try:
        em._engine_call(e, path, {}, timeout)
    except urllib.error.HTTPError as err:
        if err.code == 409:
            raise em.ModelError("she is answering something right now; try again when she has finished") from None
        try:
            why = json.loads(err.read(65536))["error"]["message"]
        except (ValueError, KeyError, TypeError, OSError):
            why = f"error {err.code}"
        raise em.ModelError(f"her engine said no: {str(why)[:200]}") from None
    except OSError:
        raise em.ModelError("her engine isn't answering") from None


def load(e: dict, say=print) -> dict:
    if (api := _runner_entry()):
        if not status(e)["loaded"]:
            say("loading her model")
            t0 = time.monotonic()
            local_models.bring_up(e, api, say)
            if api["runner"] == "ollama":           # Ollama has nothing but a question to load a model with
                _first_word(api)
            say(f"loaded in {time.monotonic() - t0:.0f} seconds")
        return status(e)
    if not status(e)["loaded"]:
        import model_fit
        ok, why = model_fit.admission(reserve_mib=int(e.get("vram_reserve_mib") or 0))
        if not ok:
            raise em.ModelError(f"not loading her model: {why}")
        em.drop_ollama(e)
        runners.make_room(api_models.models(), None)
        say("loading her model")
        t0 = time.monotonic()
        _control(e, "/load", 1200)
        say(f"loaded in {time.monotonic() - t0:.0f} seconds")
    return status(e)


def _first_word(api: dict) -> None:
    try:
        api_models.call(api["base_url"], "/chat/completions", api_models.key(api["id"]), timeout=runners.LOAD_S, body={
            "model": api["model"], "messages": [{"role": "user", "content": "Reply with one word: ready"}], "max_tokens": 1, "stream": False,
            **runners.extras(api)})
    except api_models.ApiError as err:
        raise em.ModelError(f"{api['title']}: {err}") from None


def unload(e: dict, say=print) -> dict:
    if (api := _runner_entry()):
        if status(e)["loaded"]:
            if api["runner"] == "llamacpp" and not runners.of(api).hers(api):
                raise em.ModelError("you started this llama-server yourself, so stop it yourself")
            say("giving the graphics card back")
            runners.unload(api)
            for _ in range(40):
                if not status(e)["loaded"]:
                    break
                time.sleep(0.25)
        return status(e)
    if status(e)["loaded"]:
        say("giving the graphics card back")
        _control(e, "/unload", 120)
        for _ in range(40):                        # the driver takes a moment to say so
            if not status(e)["loaded"]:
                break
            time.sleep(0.25)
    return status(e)


# ---------- the test ----------

@contextlib.contextmanager
def _one_test():
    d = em.conf_dir()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(d / ".model_test.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise em.ModelError("another model test is running") from None
        yield
    finally:
        os.close(fd)


def _median(values) -> float | None:
    values = sorted(v for v in values if v is not None)
    return values[len(values) // 2] if values else None


def _bench():
    import bench_engine
    llm, tools, _images = bench_engine.load_brain()
    return bench_engine, llm, tools


def test_one(e: dict, name: str, bench, say=print) -> dict:
    """The scorecard for the model she runs now: on her engine, with Ollama or with llama.cpp."""
    module, llm, tools = bench
    api = _runner_entry()
    eng = module.Engine(api["base_url"], api["model"], api_models.key(api["id"]), llm, tools, api) if api else \
        module.Engine(f"http://127.0.0.1:{int(e.get('port') or 8191)}/v1", name, em._engine_key(e), llm, tools)
    system = {"role": "system", "content": llm._system_message()["content"]}
    stamp = "\n\n" + llm._stamp(time.time())
    user = lambda text: {"role": "user", "content": text + stamp}  # noqa: E731

    def ask(section: str, messages: list[dict], **more) -> dict:
        if em.current_model() != name:
            raise em.ModelError("she was switched to another model, so the test stopped")
        em._wait_until_idle(e, say)                # somebody is talking to her: they go first
        rec = eng.request(section, messages, **more)
        if rec["error"] and section == "load":
            raise em.ModelError("it didn't answer the first question")
        return rec

    was_loaded, t0 = status(e)["loaded"], time.monotonic()
    if not was_loaded:
        load(e, say)
    load_s = None if was_loaded else round(time.monotonic() - t0, 1)
    sampler = module.Sampler(*{"ollama": ("ollama.service", True), "llamacpp": ("cerys-llama.service", False)}[api["runner"]] if api else ("cerys-engine.service", False))
    sampler.start()
    try:
        say("reading and writing speed")
        fresh = {"role": "system", "content": f"[test {os.urandom(4).hex()}]\n" + system["content"]}      # nothing of it is cached
        cold = ask("load", [fresh, user("Write about 150 words about the sea, straight away and without tools.")], max_tokens=260)
        again = ask("speed", [fresh, user("Write about 150 words about a forest, straight away and without tools.")], max_tokens=260)
        say(f"does she use her tools: {len(PLAIN)} requests (none is carried out)")
        plain, claimed = [], []
        for n in PLAIN:
            text, right, fine = module.TOOL_CASES[n]
            plain.append(ask("tools", [system, user(text)], max_tokens=300, keep=text))
            module.grade_tool(eng, plain[-1], right, fine)
        say(f"the same after she only claimed to have done things: {len(CLAIMED)} requests")
        for past, text, right, fine in CLAIMED:
            history = [m for q, a in past for m in ({"role": "user", "content": q}, {"role": "assistant", "content": a})]
            claimed.append(ask("claimed", [system, *history, user(text)], max_tokens=300, keep=text))
            module.grade_tool(eng, claimed[-1], right, fine)
        say(f"does she read results, remember, and say when she doesn't know: {len(model_tasks.TASKS)} questions")
        sense = []
        for task in model_tasks.TASKS:
            sense.append(ask("sense", model_tasks.messages(task, system, user, llm._wrap_tool_output), max_tokens=300, keep=task[1]))
            model_tasks.grade(task, sense[-1])
    finally:
        used = sampler.finish()
    good = lambda recs: {"right": sum(r["grade"]["valid"] for r in recs), "of": len(recs)}  # noqa: E731
    row = {"title": _title(e, name), "at": int(time.time()), "set": model_tasks.VERSION, "tools": good(plain), "claimed": good(claimed), "sense": good(sense),
           "write_tps": _round(_median([cold["engine_gen_tps"] or cold["gen_tps"], again["engine_gen_tps"] or again["gen_tps"]])),
           "read_tps": _round(cold["engine_prompt_tps"]), "first_word_s": _round(_median(r["ttft"] for r in plain), 2),
           "load_s": load_s, "vram_bytes": used["vram_peak_mib"] * 2 ** 20,
           "ram_bytes": int(used["unit_mem_peak_during_bench_gib"] * GIB), "errors": sum(bool(r["error"]) for r in eng.records),
           # the made-up requests she got wrong, and how
           "with_help": bool(api and not api["tools"] and api["prompted"]),
           "misses": [{"ask": r["keep"], "why": r["error"] or r["grade"]["why"]} for r in plain + claimed + sense if not r["grade"]["valid"]]}
    store.save_score(name, row)
    say(f"{row['title']}: {verdict(row)}")
    return row


def _round(value, digits: int = 1):
    return round(value, digits) if isinstance(value, (int, float)) else None


PARTS = ("tools", "claimed", "sense")
GRADES = {"well": "Works well", "slips": "Works, with slips", "talks": "Talks, but bad with tools"}


def _count(row: dict, *parts: str) -> tuple[int, int]:
    """(right, of) over these parts of the test. A result from before a part existed doesn't have it."""
    return tuple(sum((row.get(k) or {}).get(w) or 0 for k in parts) for w in ("right", "of"))


def _share(row: dict, *parts: str) -> float | None:
    right, of = _count(row, *parts)
    return right / of if of else None


def grade(row: dict) -> str:
    """"well", "slips" or "talks". Her tools count first; "well" also needs answers that can be trusted, where that was tested."""
    tools, sense = _share(row, "tools", "claimed") or 0, _share(row, "sense")
    if tools < 0.75:
        return "talks"
    return "well" if tools >= 0.93 and (sense is None or sense >= 0.85) else "slips"


def verdict(row: dict) -> str:
    share, (right, of) = _share(row, "tools", "claimed") or 0, _count(row, "tools", "claimed")
    words = "uses her tools reliably" if share >= 0.93 else "usually uses her tools" if share >= 0.75 else "often skips her tools"
    sense, (good, all_) = _share(row, "sense"), _count(row, "sense")
    also = "" if sense is None else f", {'answers can be trusted' if sense >= 0.85 else 'sometimes makes things up' if sense >= 0.6 else 'often makes things up'} ({good} of {all_})"
    return f"{words} ({right} of {of}){also}" + (f", writes {row['write_tps']:.0f} tokens a second" if row.get("write_tps") else "")


def ranked(rows: dict[str, dict]) -> list[dict]:
    """Best first: the grade, the share of everything she got right, then writing speed. `old`: from a test with fewer questions."""
    order = list(GRADES)
    key = lambda row: (order.index(grade(row)), -(_share(row, *PARTS) or 0), -(row.get("write_tps") or 0))  # noqa: E731
    return [{"name": n, "verdict": verdict(r), "grade": grade(r), "grade_text": GRADES[grade(r)], "old": (r.get("set") or 1) < model_tasks.VERSION, **r}
            for n, r in sorted(rows.items(), key=lambda item: key(item[1]))]


def test(e: dict, slots: bool = False, say=print) -> list[str]:
    """Test the model she runs, or each ready slot in turn. Returns the names tested."""
    if api_models.active() and not _runner_entry():
        raise em.ModelError("she uses a model that doesn't run on this computer now; switch to one on this computer first")
    with _one_test():
        first = em.current_model()
        if not first:
            raise em.ModelError("her engine has no model yet")
        if em.engine_busy(e):
            raise em.ModelError("she is answering something right now; try again when she has finished")
        names = [first]
        if slots:
            ready = [en["name"] for en in em.catalog(e) if en["status"] == "ready" and (en.get("kind", "strata") == "strata" or en.get("runner"))]
            names = [n for n in ready if n != first] + [first]     # hers last: then she is back on it already
        bench = _bench()
        undo, done, current, stopped = em._read_text(em.conf_dir() / "engine.prev.json"), [], first, None
        try:
            for i, name in enumerate(names, 1):
                if len(names) > 1:
                    say(f"model {i} of {len(names)}: {_title(e, name)}")
                try:
                    if name != current:
                        em.switch(e, name, say)
                        current = name
                    test_one(e, name, bench, say)
                    done.append(name)
                except em.ModelError as err:
                    if em.current_model() != current:          # somebody else switched her: their choice stands
                        current = None
                        raise
                    if len(names) == 1:
                        raise
                    say(f"{_title(e, name)} couldn't be tested: {err}")
        except BaseException as err:
            stopped = err
            raise
        finally:
            shutil.rmtree(Path(os.environ["ASSISTANT_DATA_DIR"]).parent, ignore_errors=True)   # bench_engine.load_brain's folders
            if current and current != first:
                say(f"going back to {_title(e, first)}")
                try:
                    em.switch(e, first, say)
                except em.ModelError as err:
                    if stopped is None:
                        raise em.ModelError(f"the test is done, but she couldn't go back to {first}: {err}") from None
                    say(f"she couldn't go back to {first}: {err}")
            if len(names) > 1 and undo is not None:            # /model undo still means the owner's own last switch
                em.write_private(em.conf_dir() / "engine.prev.json", undo)
        if not done:
            raise em.ModelError("none of her models could be tested")
        return done


# ---------- the library ----------

def library(e: dict) -> list[dict]:
    """Every model file on this computer, biggest first, with its slot and whether it is still used."""
    slots = {s["name"]: i for i, s in enumerate(e.get("slots") or [], 1) if s}
    used, scores, rows = store.used(), store.scores(), []
    for m in local_models.everything(e):
        if m.get("kind") == "api" and not m.get("runner"):
            continue
        name, day = m["name"], used.get(m["name"])
        idle = (time.time() - time.mktime(time.strptime(day, "%Y-%m-%d"))) / 86400 if day else None
        now = name == em.current_model()
        rows.append({"name": name, "title": m["title"], "status": m["status"], "size_bytes": m["size_bytes"],
                     "where": m.get("where") or "Strata", "slot": slots.get(name), "current": now, "last_used": day, "note": m.get("note") or "",
                     # "not used": she could run it, it is in no slot, and as far as is known it wasn't used for a month
                     "unused": m["status"] == "ready" and not now and name not in slots and (idle is None or idle > UNUSED_DAYS),
                     "pref": store.pref(name), "tested": name in scores, "grade": grade(scores[name]) if name in scores else "",
                     "grade_text": GRADES[grade(scores[name])] if name in scores else "Not tested"})
    return sorted(rows, key=lambda r: (-(r["size_bytes"] or 0), r["name"]))


# ---------- why is she slow ----------

def _other_programs(e: dict) -> list[tuple[str, int]]:
    """Programs that compute on the graphics card and aren't her engine: (name, bytes)."""
    try:
        out = subprocess.run(["nvidia-smi", "--query-compute-apps=process_name,used_memory", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    rows = []
    for line in out.splitlines():
        name, _, mib = line.rpartition(",")
        if mib.strip().isdigit() and f"{e['pin_dir'].parent}/" not in name:          # any of her copies
            rows.append((Path(name.strip().split(" ")[0]).name or "a program", int(mib) * 2 ** 20))
    return sorted(rows, key=lambda r: -r[1])


def explain(st: dict, metrics: dict, others: list, score: dict | None, think: str | None, size: int) -> dict:
    """{"answer": the main reason in one sentence, "also": other reasons, "facts": what was measured}. All of it comes from her
    engine's own counters and the graphics driver."""
    if st["outside"]:
        return {"answer": f"She uses {st['outside']}, which doesn't run on her engine. Its speed depends on that service and the way to it.",
                "also": [], "facts": []}
    if not st["answering"]:
        return {"answer": "Her engine isn't answering. It may be restarting or loading a model.", "also": [], "facts": []}
    found: list[tuple[int, str]] = []
    if not st["loaded"]:
        took = f" That took {score['load_s']:.0f} seconds last time." if score and score.get("load_s") else ""
        found.append((100, f"Her model isn't in memory, so her next answer has to load it first ({size / GIB:.0f} GB).{took}"))
    live, hw, eng = (metrics.get(k) or {} for k in ("live", "hardware", "engine"))
    last = (metrics.get("requests") or [{}])[0] or {}
    if live.get("queued"):
        found.append((90, f"She is busy: {live['queued']} more request(s) are waiting for the one she is answering."))
    elif st["busy"]:
        found.append((60, "She is answering something right now, and does one thing at a time."))
    for name, used in others[:1]:
        if used >= GIB:
            found.append((80, f"Another program ({name}) uses {used / GIB:.1f} GB of the graphics card, so less of her model fits on it."))
    if (last.get("file_mb") or 0) >= 50:
        found.append((85, f"Part of the model was read from the SSD for the last answer ({last['file_mb'] / 1024:.1f} GB): it doesn't fit "
                          "in the graphics card and memory together."))
    if hw.get("ram_total") and (hw.get("ram_used") or 0) / hw["ram_total"] > 0.93:
        found.append((75, "The computer's memory is nearly full, so parts of the model may have to come from the SSD."))
    if (hw.get("gpu_temp") or 0) >= 84:
        found.append((70, f"The graphics card is hot ({hw['gpu_temp']} °C) and slows itself down."))
    read, write = (last.get("prompt_ms") or 0) / 1000, (last.get("decode_ms") or 0) / 1000
    fresh = (last.get("prompt_total") or 0) - (last.get("reused") or 0)
    if read > 3 and read > write:
        found.append((65, f"Most of the last answer's wait was reading: {fresh:,} new tokens took {read:.0f} seconds. A shorter "
                          "conversation (/compact) or a smaller context helps."))
    tps = last.get("decode_tok_s")
    if tps and score and score.get("write_tps") and (last.get("output_tokens") or 0) >= 20 and tps < 0.6 * score["write_tps"]:
        found.append((55, f"She wrote {tps:.0f} tokens a second, against {score['write_tps']:.0f} in her last test."))
    if eng.get("experts") and eng.get("expert_slots") and (last.get("hit_rate") or 1) < 0.6:
        found.append((50, f"Only {last['hit_rate']:.0%} of the model parts she needed were already on the graphics card; the rest came "
                          "from memory. A smaller model fits better."))
    if think == "high":
        found.append((30, "She thinks at length before she answers (thinking: high). /think low is quicker."))
    facts = []
    if tps:
        facts.append(f"last answer: {tps:.0f} tokens a second")
    if last.get("first_engine_token_s") is not None:
        facts.append(f"first word after {last['first_engine_token_s']:.1f} s")
    if eng.get("experts") and eng.get("expert_slots"):
        facts.append(f"{min(1, eng['expert_slots'] / eng['experts']):.0%} of the model's parts fit on the graphics card")
    if hw.get("gpu_temp"):
        facts.append(f"graphics card {hw['gpu_temp']} °C")
    if think:
        facts.append(f"thinking: {think}")
    lines = [text for _, text in sorted(found, key=lambda f: -f[0])]
    return {"answer": lines[0] if lines else "Nothing looks wrong: her model is loaded, and nothing else is in its way.", "also": lines[1:],
            "facts": facts}


def _why_runner(st: dict, api: dict, default=False) -> dict:
    """The same for a model that Ollama or llama.cpp runs: from the last answers counted here, and what the runner says about memory."""
    import model_live
    now, title = runners.state(api), st["runs_on"]
    if not st["answering"]:
        return {"answer": f"{title} isn't running.", "also": [], "facts": []}
    found: list[tuple[int, str]] = []
    if not now["loaded"]:
        found.append((100, f"Her model isn't in memory, so her next answer has to load it first ({api['size_bytes'] / GIB:.0f} GB)."))
    if api["runner"] == "ollama" and now["loaded"] and now["size"]:
        share = now["vram"] / now["size"]
        if share < 0.05:
            found.append((90, "It runs on the processor, without the graphics card."))
        elif share < 0.97:
            found.append((85, f"Only {share:.0%} of the model is on the graphics card. The rest runs on the processor, which is much slower. A smaller model fits better."))
        others = [m["model"] for m in runners.of(api).loaded() if m["vram"] >= GIB and m["model"] != api["model"]]
        if others:
            found.append((80, f"Ollama also holds {others[0]} on the graphics card, for another program."))
    last = (model_live.rows_of(api["id"]) or [{}])[-1]
    read, write = (last.get("read_ms") or 0) / 1000, (last.get("write_ms") or 0) / 1000
    if read > 3 and read > write:
        fresh = (last.get("read") or 0) - (last.get("reused") or 0)
        found.append((65, f"Most of the last answer's wait was reading: {fresh:,} new tokens took {read:.0f} seconds. A shorter conversation helps."))
    slow = reading.offer(api.get("read_tps"))
    if slow and not store.pref(api["id"])["light"]:
        found.append((88, f"This computer reads slowly: her first answer in a conversation takes {reading.about(slow['full_s'])}. With light mode it is {reading.about(slow['light_s'])}: /model light on."))
    think = store.effective_think(api["id"], default)
    if think == "high" and api.get("thinking"):
        found.append((30, "She thinks at length before she answers (thinking: high). /think low is quicker."))
    facts = [f"runs on {title}", f"thinking: {think if api.get('thinking') else 'off'}"]
    if last.get("written") and last.get("write_ms"):
        facts.append(f"last answer: {last['written'] * 1000 / last['write_ms']:.0f} tokens a second")
    if last.get("first_ms") is not None:
        facts.append(f"first word after {last['first_ms'] / 1000:.1f} s")
    if api["runner"] == "ollama":
        b = runners.budgets(api.get("context") or now["context"] or 0, think, bool(api.get("thinking")))
        facts.append(f"a window of {b['num_ctx']:,} tokens, a reply budget of {b['num_predict']:,} tokens (thinking + answer)")
    elif now["context"]:
        facts.append(f"a window of {now['context']:,} tokens, reply budget the model's own")
    lines = [text for _, text in sorted(found, key=lambda f: -f[0])]
    return {"answer": lines[0] if lines else "Nothing looks wrong: her model is loaded, and nothing else is in its way.", "also": lines[1:], "facts": facts}


def why(e: dict) -> dict:
    default = e.get("thinking", False)
    if (api := _runner_entry()):
        return _why_runner(status(e), api, default)
    st, name = status(e), em.engine_model() or ""
    metrics = {}
    if st["answering"]:
        with contextlib.suppress(Exception):
            metrics = em._engine_call(e, "/metrics")
    size = next((en["size_bytes"] for en in em.catalog(e, all_models=True) if en["name"] == name), 0)
    return explain(st, metrics, _other_programs(e), store.scores().get(name), store.effective_think(name, default), size)


# ---------- settings per model ----------

def longest_context(e: dict, name: str) -> int | None:
    """The window the model was set up with; the owner's setting can only be smaller."""
    if (api := api_models.get(name) if name.startswith("api-") else None):
        return api["context"]
    found = em.her_configs(e).get(name)
    return em.window_of(found[1]) if found else None


def set_pref(e: dict, name: str, **change) -> dict:
    if name not in {en["name"] for en in em.catalog(e, all_models=True)}:
        name = em.resolve(name, em.catalog(e))["name"]
    top = longest_context(e, name)
    if change.get("context") and top and change["context"] > top:
        raise em.ModelError(f"this model was set up for at most {top:,} tokens")
    try:
        return {"name": name, "longest": top, **store.set_pref(name, **change)}
    except ValueError as err:
        raise em.ModelError(str(err)) from None


def _tokens(text: str) -> int | None:
    """"64k", "65536", or "default"."""
    t = text.strip().lower().replace(",", "").replace("_", "")
    if t == "default":
        return None
    n = t.removesuffix("k")
    if not n.isdigit():
        raise em.ModelError("a context is a number of tokens, such as 64k or 65536, or default")
    return int(n) * (1024 if t.endswith("k") else 1)


# ---------- the list of models worth trying (scripts/known_models.py) ----------

def suggestion() -> dict | None:
    import known_models
    import model_fit
    return known_models.suggest(model_fit.hardware())


def card(e: dict) -> str:
    """The last test of the model she runs, as text to paste. Nothing is sent."""
    import known_models
    import model_fit
    name = em.current_model()
    row = store.scores().get(name or "")
    if not row:
        raise em.ModelError("this model isn't tested yet: /model test first")
    return known_models.share(name, row, model_fit.hardware())


# ---------- the command line ----------

def everything(e: dict) -> dict:
    """All of it at once, for Cerys Desktop's Model tab."""
    rows = library(e)
    for r in rows:
        r["longest"] = longest_context(e, r["name"]) if r["status"] == "ready" else None
    return {"status": status(e), "scores": ranked(store.scores()), "library": rows, "history": store.history(), "suggest": suggestion()}


def _stopped(*_a) -> None:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)      # one way out: through the `finally` that puts her model back
    raise SystemExit(143)


def _human(what: str, r: dict) -> str:
    gb = lambda n: f"{n / GIB:.0f} GB"  # noqa: E731
    if what in ("status", "load", "unload"):
        s = r["status"]
        left = f", unloads in {s['unloads_in_s'] // 60} min" if s["unloads_in_s"] is not None else ""
        return f"{s['title']}: {'in memory' + left if s['loaded'] else 'not in memory' if s['answering'] else s['runs_on'] + ' is off'}"
    if what in ("test", "scores"):
        return "\n".join(f"{i}. {s['title']}: {s['verdict']}" for i, s in enumerate(r["scores"], 1)) or "nothing tested yet"
    if what == "card":
        return r["card"]
    if what == "library":
        return "\n".join(f"{gb(m['size_bytes']):>6}  {m['title']}" + (f"  (slot {m['slot']})" if m["slot"] else "  (in no slot)" if m["unused"] else "")
                         for m in r["library"])
    if what == "why":
        return "\n".join([r["answer"], *("Also: " + x for x in r["also"]), "; ".join(r["facts"])]).strip()
    return json.dumps(r, indent=1)


def main() -> int:
    signal.signal(signal.SIGTERM, _stopped)
    ap = argparse.ArgumentParser(description="Look after her models.")
    ap.add_argument("--json", action="store_true")
    sub = ap.add_subparsers(dest="what", required=True)
    for name in ("status", "load", "unload", "scores", "card", "library", "why", "all"):
        sub.add_parser(name)
    sub.add_parser("test").add_argument("--slots", action="store_true")
    p = sub.add_parser("pref")
    p.add_argument("name")
    p.add_argument("--think")
    p.add_argument("--context")
    p.add_argument("--light", choices=("on", "off"))
    sub.add_parser("history").add_argument("do", nargs="?", choices=("on", "off", "clear"))
    a = ap.parse_args()
    say = (lambda msg: print(msg, file=sys.stderr, flush=True)) if a.json else lambda msg: print(msg, flush=True)
    try:
        e = em.load_settings()
        if a.what == "status":
            r = {"status": status(e)}
        elif a.what == "load":
            r = {"status": load(e, say)}
        elif a.what == "unload":
            r = {"status": unload(e, say)}
        elif a.what == "test":
            r = {"tested": test(e, a.slots, say), "scores": ranked(store.scores())}
        elif a.what == "scores":
            r = {"scores": ranked(store.scores()), "suggest": suggestion()}
        elif a.what == "card":
            r = {"card": card(e)}
        elif a.what == "library":
            r = {"library": library(e)}
        elif a.what == "why":
            r = why(e)
        elif a.what == "pref":
            change = {}
            if a.think is not None:
                change["think"] = None if a.think == "default" else a.think
            if a.context is not None:
                change["context"] = _tokens(a.context)
            if a.light is not None:
                change["light"] = a.light == "on"
            r = {"pref": set_pref(e, a.name, **change)}
        elif a.what == "history":
            if a.do == "clear":
                store.clear_history()
            elif a.do:
                store.set_history(a.do == "on")
            r = {"history": store.history()}
        else:
            r = everything(e)
    except em.ModelError as err:
        print(json.dumps({"ok": False, "error": str(err)}) if a.json else f"can't do that: {err}", file=sys.stdout if a.json else sys.stderr)
        return 1
    print(json.dumps({"ok": True, **r}) if a.json else _human(a.what, r))
    return 0


if __name__ == "__main__":
    sys.exit(main())
