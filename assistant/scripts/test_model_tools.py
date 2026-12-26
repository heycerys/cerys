"""Looking after her models (scripts/model_tools.py, scripts/model_store.py): load and unload, the scorecard, the library, settings
per model, why she is slow, and the speed history. A fake engine and fake models in a temp folder; never her real ones:
    .venv/bin/python scripts/test_model_tools.py
"""
import datetime
import http.server
import json
import os
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path

import fake_engine
import test_models as tm

import bench_engine
import model_store as store
import model_tools as mt

em, results = tm.em, []


def check(ok: bool, what: str, detail: object = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({detail})"))


def refused(work) -> str:
    try:
        work()
    except (em.ModelError, ValueError) as err:
        return str(err)
    return ""


ANSWERS = {text: next(iter(right)) for text, right, _ in bench_engine.TOOL_CASES} | {t: next(iter(r)) for _, t, r, _ in mt.CLAIMED}


class Strata(http.server.ThreadingHTTPServer):
    """Loads, unloads, streams answers and calls the right tool, except models in `liars`: after a claim they only claim."""
    loaded, in_flight, last, liars, asked, on_ask = False, 0, 0.0, set(), 0, None

    class H(http.server.BaseHTTPRequestHandler):
        def send(self, body: dict | bytes, code: int = 200):
            data = body if isinstance(body, bytes) else json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            s = self.server
            if self.path == "/v1/status":
                return self.send({"loaded": s.loaded, "started": time.time(), "last_timings": {"predicted_per_second": 90},
                                  "activity": {"in_flight": s.in_flight, "last_request_at": s.last or None},
                                  "machine": {"gpu": {"used_mib": 15000 if s.loaded else 900, "total_mib": 16303}}})
            self.send({"model": em.engine_model(), "loaded": s.loaded} if self.path == "/health" else {})

        def do_POST(self):
            s, body = self.server, json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if self.path in ("/load", "/unload"):
                if s.in_flight:
                    return self.send({"status": "busy"}, 409)
                s.loaded = self.path == "/load"
                return self.send({"status": self.path[1:] + "ed"})
            s.loaded, s.last, s.asked = True, time.time(), s.asked + 1
            if s.on_ask:
                s.on_ask(s.asked)
            text = body["messages"][-1]["content"].split("\n\n")[0] if isinstance(body["messages"][-1]["content"], str) else ""
            tool, delta = ANSWERS.get(text), {"content": "Here is a little text about it. " * 12}
            if tool and not (len(body["messages"]) > 2 and body["model"] in s.liars):
                need = next(t["function"]["parameters"] for t in body["tools"] if t["function"]["name"] == tool)
                args = {k: 1 if need["properties"][k].get("type") == "integer" else "x" for k in need.get("required", [])}
                delta = {"tool_calls": [{"index": 0, "function": {"name": tool, "arguments": json.dumps(args)}}]}
            chunks = [{"choices": [{"delta": delta}]}, {"choices": [{"delta": {}, "finish_reason": "stop"}],
                      "usage": {"prompt_tokens": 1000, "completion_tokens": 90},
                      "timings": {"predicted_per_second": 80.0 if "big" in body["model"] else 150.0, "prompt_per_second": 5000.0}}]
            if not body.get("stream"):
                call = [{"function": {"name": "get_time", "arguments": '{"city": "Lisbon"}'}}] if body.get("tools") else None
                return self.send({"choices": [{"message": {"content": "ready", "tool_calls": call}}]})
            self.send(b"".join(b"data: " + json.dumps(c).encode() + b"\n\n" for c in chunks) + b"data: [DONE]\n\n")

        def log_message(self, *_a):
            pass


def engine(settings_port: str) -> Strata:
    srv = Strata(("127.0.0.1", 0), Strata.H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    path = tm.TMP / "settings.toml"
    path.write_text(path.read_text().replace(settings_port, f"port = {srv.server_port}\nidle_unload_s = 1800"))
    return srv


def main() -> None:
    quiet = lambda _line: None  # noqa: E731
    with fake_engine.running() as fake:
        text = (tm.TMP / "settings.toml").read_text()
        port = next(line for line in text.splitlines() if line.startswith("port = "))
        if "idle_unload_s" in text:
            (tm.TMP / "settings.toml").write_text("\n".join(x for x in text.splitlines() if not x.startswith("idle_unload_s")) + "\n")
        srv = engine(port)
        e = em.load_settings()
        mt._other_programs = lambda _e: []

        # in memory or not
        st = mt.status(e)
        check(st["answering"] and not st["loaded"] and st["unloads_in_s"] is None, "an unloaded engine has no countdown", st)
        srv.last = time.time() - 600
        st = mt.load(e, quiet)
        check(st["loaded"] and abs(st["unloads_in_s"] - 1200) <= 3, "loading loads, and the countdown is what is left of the idle time", st)
        srv.in_flight = 1
        check("answering something" in refused(lambda: mt.unload(e, quiet)) and srv.loaded, "unloading waits its turn")
        check(mt.status(e)["unloads_in_s"] is None, "no countdown while she answers")
        srv.in_flight = 0
        check(not mt.unload(e, quiet)["loaded"], "unloading gives the card back")
        mt.unload(e, quiet)
        check(not srv.loaded, "unloading twice is fine")

        # the test, on the model she runs
        before = [em.engine_model(), len(fake.restarts)]
        lines: list[str] = []
        check(mt.test(e, say=lines.append) == ["m35"], "testing covers the model she runs")
        card = store.scores()["m35"]
        check(card["tools"] == {"right": 12, "of": 12} and card["claimed"] == {"right": 4, "of": 4}, "a good model gets every tool right", card)
        check(card["write_tps"] == 150.0 and card["read_tps"] == 5000.0 and card["load_s"] is not None, "speeds come from the engine", card)
        check([em.engine_model(), len(fake.restarts)] == before, "a test of her own model switches nothing")
        check(card["misses"] == [], "nothing was missed", card["misses"])
        check(not list(Path("/tmp").glob("cerys-bench-*/ws")) or not Path(os.environ["ASSISTANT_DATA_DIR"]).parent.exists(),
              "the test's throwaway folders are gone")

        # every slot, then back
        srv.liars = {"big"}
        undo = (tm.CONF / "engine.prev.json").read_text() if (tm.CONF / "engine.prev.json").exists() else None
        done = mt.test(e, True, quiet)
        rows = mt.ranked(store.scores())
        check(done == ["big", "m35"] and em.engine_model() == "m35", "every ready slot is tested and she is back on her model", done)
        check([r["name"] for r in rows] == ["m35", "big"] and rows[1]["claimed"]["right"] == 0, "the model that only claims comes last", rows)
        check(len(rows[1]["misses"]) == 4 and rows[1]["misses"][0]["why"] == "no native tool call", "the scorecard says what she missed", rows[1]["misses"])
        check("reliably" in rows[0]["verdict"] and "usually" in rows[1]["verdict"], "and the verdict says so", [r["verdict"] for r in rows])
        if undo is not None:
            check((tm.CONF / "engine.prev.json").read_text() == undo, "undo still means the owner's own last switch")
        # stopped half-way (the owner pressed Stop): she goes back all the same
        real, calls = mt.test_one, []

        def stop_in_first(e_, name, bench, say):
            calls.append(name)
            raise SystemExit(143)
        mt.test_one = stop_in_first
        try:
            mt.test(e, True, quiet)
        except SystemExit:
            pass
        mt.test_one = real
        check(calls == ["big"] and em.engine_model() == "m35", "stopping half-way puts her model back", [calls, em.engine_model()])
        # a slot that doesn't start is skipped
        fake.mark("fail", "big")
        lines = []
        done = mt.test(e, True, lines.append)
        check(done == ["m35"] and any("couldn't be tested" in x for x in lines) and em.engine_model() == "m35", "a model that won't start is skipped", lines)
        fake.mark("fail")
        # somebody else switches her in the middle: their choice stands
        srv.on_ask = lambda _n: em.switch(e, "big", quiet, restart=False) if em.engine_model() == "m35" else None
        said = refused(lambda: mt.test(e, True, quiet))
        srv.on_ask = None
        check("switched to another model" in said and em.engine_model() == "big", "a switch by somebody else stops the test", said)
        em.switch(e, "m35", quiet)
        with mt._one_test():
            check("another model test" in refused(lambda: mt.test(e, say=quiet)), "one test at a time")
        srv.in_flight = 1
        check("answering something" in refused(lambda: mt.test(e, say=quiet)), "no test while she answers")
        srv.in_flight = 0
        em.api_models.active = lambda: {"id": "api-x", "title": "Far Away", "address": "https://api.example.com/v1"}
        check("switch to one on this computer" in refused(lambda: mt.test(e, say=quiet)), "an API model is never tested")
        check("Far Away" in mt.why(e)["answer"], "and is given as the reason for her speed")
        em.api_models.active = lambda: None

        # the library
        old = (datetime.date.today() - datetime.timedelta(days=40)).isoformat()
        with store._changing("model_used.json") as data:
            data.clear()
            data.update({"m35": old})
        rows = {r["name"]: r for r in mt.library(e)}
        check(rows["m35"]["current"] and not rows["m35"]["unused"], "the model in use is never 'not used'", rows["m35"])
        check(rows["big"]["slot"] == 2 and not rows["big"]["unused"], "nor is one in a slot", rows["big"])
        spare = [r for r in rows.values() if r["status"] == "ready" and not r["slot"]]
        check(all(r["unused"] for r in spare if not r["current"]), "a ready model in no slot is", spare)
        sizes = [r["size_bytes"] for r in mt.library(e)]
        check(sizes == sorted(sizes, reverse=True), "biggest first")

        # settings per model
        check(store.pref("m35") == {"think": None, "context": None}, "nothing is set to begin with")
        s0 = store.stamp()
        mt.set_pref(e, "m35", think="low", context=16384)
        mt.set_pref(e, "2", think="high")
        check(store.pref("m35") == {"think": "low", "context": 16384} and store.pref("big")["think"] == "high", "each model has its own")
        check(store.stamp() != s0, "a running Repl can tell that they changed")
        mt.set_pref(e, "m35", context=None)
        check(store.pref("m35") == {"think": "low", "context": None}, "one setting can go back to the default")
        check(refused(lambda: mt.set_pref(e, "m35", think="huge")) and refused(lambda: mt.set_pref(e, "m35", context=100)), "nonsense is refused")
        check(refused(lambda: mt.set_pref(e, "nobody", think="low")), "so is a model that doesn't exist")
        check(mt._tokens("64k") == 65536 and mt._tokens("65,536") == 65536 and mt._tokens("default") is None and refused(lambda: mt._tokens("lots")),
              "a context can be written as 64k")

        # why is she slow
        up = {"answering": True, "loaded": True, "busy": False, "outside": ""}
        ask = lambda st=up, m=None, o=(), score=None, think=None: mt.explain({**up, **st}, m or {}, list(o), score, think, 20 * mt.GIB)["answer"]  # noqa: E731
        check("has to load it first (20 GB)" in ask({"loaded": False}), "not in memory")
        check("read from the SSD" in ask(m={"requests": [{"file_mb": 900}]}), "reading from the SSD")
        check("Another program (blender)" in ask(o=[("blender", 5 * mt.GIB)]), "another program on the card")
        check("reading: 21,000 new tokens" in ask(m={"requests": [{"prompt_ms": 9000, "decode_ms": 1000, "prompt_total": 30000, "reused": 9000}]}), "a long read")
        check("30 tokens a second, against 100" in ask(m={"requests": [{"decode_tok_s": 30, "output_tokens": 90}]}, score={"write_tps": 100}), "slower than in its test")
        check("isn't answering" in ask({"answering": False}), "engine off")
        check("Nothing looks wrong" in ask(), "nothing wrong")
        check("nearly full" in ask(m={"hardware": {"ram_used": 95, "ram_total": 100}}), "memory nearly full")

        # the history
        row = {"requests": 1, "read": 1000, "reused": 400, "written": 50, "read_ms": 200, "write_ms": 500}
        check(not store.add_history("m35", row) and not (tm.CONF / "model_history.json").exists(), "nothing is written while it is off")
        store.set_history(True)
        store.add_history("m35", row)
        store.add_history("m35", row)
        got = store.history()["rows"]
        check(len(got) == 1 and got[0]["written"] == 100 and got[0]["write_tps"] == 100.0 and got[0]["read_tps"] == 3000.0, "a day adds up", got)
        with store._changing("model_history.json") as data:
            data["days"]["2001-01-01"] = {"m35": row}
        store.add_history("m35", row)
        check(all(r["day"] != "2001-01-01" for r in store.history()["rows"]), "old days are dropped")
        store.set_history(False)
        check(not store.add_history("m35", row) and len(store.history()["rows"]) == 1, "off again: kept, but nothing is added")
        store.clear_history()
        check(store.history()["rows"] == [], "and it can be cleared")
        for file in ("model_history.json", "model_prefs.json", "model_scores.json", "model_used.json"):
            mode = stat.S_IMODE((tm.CONF / file).stat().st_mode)
            check(mode == 0o600, f"{file} is owner-only", oct(mode))

        # the brain's recorder
        import asyncio
        from server import model_history as mh
        def metrics(since, requests, written, model="m35"):  # noqa: E306
            return {"engine": {"model": model}, "totals": {"since": since, "requests": requests, "prompt_tokens": requests * 100, "reused": 0,
                                                           "output_tokens": written, "prompt_ms": 10.0, "decode_ms": written * 10.0}}
        check(mh.new_since_last(metrics(1, 5, 50)) is None, "the first look only marks where to start")
        check(mh.new_since_last(metrics(1, 5, 50)) is None, "nothing new, nothing added")
        got = mh.new_since_last(metrics(1, 7, 90))
        check(got and got[0] == "m35" and got[1]["requests"] == 2 and got[1]["written"] == 40, "only what is new counts", got)
        got = mh.new_since_last(metrics(2, 1, 8, "big"))
        check(got and got[0] == "big" and got[1]["written"] == 8, "after a restart or a switch, all of it is new", got)
        check(mh.new_since_last({}) is None, "an engine that says nothing adds nothing")
        mh.httpx.AsyncClient, real_client = None, mh.httpx.AsyncClient
        asyncio.run(mh.sample())
        check(mh._last["key"] is None, "while the history is off, her engine isn't even asked")
        mh.httpx.AsyncClient = real_client

        # the script, as the Repls and the app run it
        run = lambda *a: subprocess.run([sys.executable, str(tm.HERE / "model_tools.py"), "--json", *a], capture_output=True, text=True)  # noqa: E731
        r = json.loads(run("all").stdout)
        check(r["ok"] and {"status", "scores", "library", "history"} <= set(r), "The app gets everything in one answer", list(r))
        r = run("pref", "m35", "--context", "9999k")
        check(r.returncode == 1 and json.loads(r.stdout)["ok"] is False, "a refusal is one line of JSON", r.stdout)
        srv.shutdown()


if __name__ == "__main__":
    main()
    print(f"\n{sum(results)}/{len(results)} passed")
    sys.exit(0 if all(results) else 1)
