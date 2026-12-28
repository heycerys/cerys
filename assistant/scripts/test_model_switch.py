"""Switching her model from the phone (server/model_switch.py), through the real scripts/use_model.py with stand-ins for
systemctl and her engine (fake_engine.py). Never her real engine:
    .venv/bin/python scripts/test_model_switch.py
"""
import json
import logging
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import fake_engine
import test_models as tm

results: list[bool] = []


def check(ok, what: str, detail: object = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({detail})"))


def main(fake) -> None:
    from fastapi.testclient import TestClient

    from server import app as app_module
    from server import db, llm, model_switch, security
    from server import stt, tts, vad
    for m in (stt, tts, vad):                           # starting the app loads the voice models, or would download them
        m.preload = lambda *_a, **_k: None
    security.TOKEN, security.ALLOWED = "t" * 40, {"me@x"}
    heads = {"Authorization": f"Bearer {'t' * 40}", "Tailscale-User-Login": "me@x"}
    log = tm.TMP / "all.log"
    logging.basicConfig(filename=log, level=logging.INFO, force=True)
    em, api = tm.em, llm.api_models

    with TestClient(app_module.app) as client:          # one event loop for all of it, like the service
        def get() -> dict:
            security._hits.clear()
            return client.get("/api/models", headers=heads).json()

        def go(slot=2, name="big", **more):
            security._hits.clear()
            return client.post("/api/models/activate", headers=heads, json={"slot": slot, "name": name, **more})

        def done() -> dict:
            end = time.time() + 20
            while time.time() < end:
                if not (data := get())["job"]["running"]:
                    return data
                time.sleep(0.05)
            raise AssertionError("the switch never ended")

        def active() -> list:
            return [s["name"] for s in get()["slots"] if s["active"]]

        only_login = {"Tailscale-User-Login": "me@x"}
        check(client.get("/api/models", headers=only_login).status_code == 401
              and client.post("/api/models/activate", headers=only_login, json={}).status_code == 401, "both need the token")
        rows = get()["slots"]
        check([(r["slot"], r["name"], r["active"], r["status"]) for r in rows] ==
              [(1, "m35", True, "ready"), (2, "big", False, "ready"), (3, "gone", False, "missing")], "the three slots, the active one marked", rows)

        for body in ({"slot": True}, {"slot": 0}, {"slot": 13}, {"name": ""}, {"name": ["big"]}, {"slot": "2"}):
            check(go(**body).status_code == 400, f"a wrong request is refused: {body}")
        check(go(2, "m35").status_code == 409 and go(3, "gone").status_code == 409, "so is a slot that holds something else now, or a model that is gone")
        check(go(1, "m35").json()["job"]["running"] is False and fake.restarts == [], "the active one again does nothing")

        for busy in ("_active_chats", "door"):
            if busy == "door":
                app_module.door._state["active"] = 1
            else:
                llm._active_chats = 1
            r = go()
            check(r.status_code == 409 and "answering" in r.text and fake.restarts == [], f"not while she answers ({busy})", r.text)
            llm._active_chats, app_module.door._state["active"] = 0, 0
        fake.in_flight = 1
        go()
        check("answering" in done()["job"]["error"] and active() == ["m35"], "nor while her engine answers somebody else")
        fake.in_flight = 0

        fake.mark("slow", "big")
        r = go()
        check(r.json()["job"]["running"] and r.json()["job"]["title"] == "Big Flash", "a switch starts", r.text)
        again = go(1, "m35")
        check(again.status_code == 409 and "already" in again.text, "one at a time", again.text)
        before = len(db._q("SELECT id FROM messages").fetchall())
        r = client.post("/api/chat", headers=heads, json={"text": "a held message"})
        check(r.status_code == 409 and r.json()["detail"] == "she is changing models"
              and len(db._q("SELECT id FROM messages").fetchall()) == before, "a message meanwhile is refused and not saved", r.text)
        check(client.get("/api/health", headers=heads).json()["switching"] is True, "and the app can see why")
        check(client.post("/api/warm", headers=heads, json={}).json()["status"] == "busy", "no warm-up either")
        lines = {get()["job"]["line"] for _ in range(5)}
        check(any("restarting" in x for x in lines), "its progress shows", lines)
        data = done()
        check(data["job"]["error"] == "" and active() == ["big"] and em.current_model() == "big" and fake.restarts == ["big"], "she runs it, for everyone", data)
        check(client.get("/api/health", headers=heads).json()["switching"] is False, "and messages go through again")
        # the list is read while a switch still runs, and the switch ends before the answer goes out: the phone has to ask again
        real_script = model_switch._script

        async def ends_meanwhile(*args, **kwargs):
            out = await real_script(*args, **kwargs)
            model_switch._job["running"] = False
            return out
        model_switch._job["running"], model_switch._script = True, ends_meanwhile
        try:
            first, then = get(), get()
        finally:
            model_switch._script = real_script
        check(first["job"]["running"] and not then["job"]["running"], "a switch that ends while the list is read isn't told as finished with the old model", first["job"])
        em.switch(em.load_settings(), "m35", restart=False)
        check(active() == ["m35"], "a switch made on the desktop shows on the phone")

        files = {n: (tm.CONF / n).read_bytes() for n in ("engine.json", "engine.prev.json")}
        same = lambda: all((tm.CONF / n).read_bytes() == b for n, b in files.items())  # noqa: E731
        fake.mark("slow")
        fake.mark("fail", "big")
        go()
        data = done()
        check("back on m35" in data["job"]["error"] and same() and active() == ["m35"], "a failed switch leaves her on the old model", data["job"])
        check(get()["job"]["error"], "and the page can still say so later")
        fake.mark("fail")

        fake.mark("slow", "big")
        proc = subprocess.Popen([sys.executable, str(model_switch.SCRIPT), "--json", "big"], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        while em.engine_model() != "big" and proc.poll() is None:
            time.sleep(0.02)
        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=20)
        check(proc.returncode == 143 and same() and fake.restarts[-1] == "m35", "a switch that is told to stop puts the old model back", proc.returncode)
        fake.mark("slow")

        # The same at the two moments that a fast computer hardly ever hits: right after the new settings are written, and right before.
        write, private = em.write_engine_config, em.write_private
        link = tm.link()

        def stopped_after(cfg):
            write(cfg)
            raise SystemExit(143)

        def stopped_before(path, text):
            if Path(path).name == "engine.json" and '"big"' in text:
                raise SystemExit(143)
            private(path, text)
        for what, name, stand_in, more in (("after", "write_engine_config", stopped_after, ["m35"]), ("before", "write_private", stopped_before, [])):
            count = len(fake.restarts)
            setattr(em, name, stand_in)
            try:
                em.switch(em.load_settings(), "big", lambda _line: None)
                code = 0
            except SystemExit as err:
                code = err.code
            finally:
                em.write_engine_config, em.write_private = write, private
            check(code == 143 and same() and tm.link() == link and fake.restarts[count:] == more, f"stopped right {what} the new settings are written, she has the old ones", (code, fake.restarts[count:], tm.link()))

        api.add("Far One", "https://api.example.com/v1", "far-1", "sk-secret-123", tools=True)
        far = api.models()[0]["id"]
        em.set_slot(em.load_settings(), 3, far)
        row = get()["slots"][2]
        check(row["remote"] and row["where"] == "api.example.com" and "sk-secret" not in json.dumps(get()), "an API model says where it runs, never its key", row)
        restarts = len(fake.restarts)
        for agreed in ({}, {"agreed": False}, {"agreed": "true"}, {"agreed": 1}):
            r = go(3, far, **agreed)
            check("everything you say" in r.json()["needs_consent"] and not get()["job"]["running"] and active() == ["m35"], f"without a clear yes nothing changes: {agreed}", r.text)
        go(3, far, agreed=True)
        done()
        check(active() == [far] and len(fake.restarts) == restarts, "with it she uses that model, and her engine is left alone")
        go(1, "m35")
        done()
        check(active() == ["m35"], "and back")
        check("needs_consent" in go(3, far).json() and active() == ["m35"], "it asks again the next time")

        # a warm-up is not an answer: it is stopped, and her engine may take a moment to notice
        import asyncio

        async def forever(_cid):
            fake.in_flight = 1
            try:
                await asyncio.sleep(60)
            finally:
                asyncio.get_running_loop().call_later(1, lambda: setattr(fake, "in_flight", 0))
        real, llm._do_warm = llm._do_warm, forever
        try:
            check(client.post("/api/warm", headers=heads, json={}).json()["status"] == "started", "a warm-up runs")
            go()
            data = done()
            check(data["job"]["error"] == "" and active() == ["big"] and llm._warm["key"] is None, "a warm-up doesn't stand in the way", data["job"])
        finally:
            llm._do_warm = real
        # ---- the /model commands of a Repl on another computer ----
        def run(script, *args) -> tuple:
            """(status, progress lines, result)"""
            security._hits.clear()
            r = client.post("/api/models/run", headers=heads, json={"script": script, "args": list(args)})
            events = [json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:")] if r.status_code == 200 else []
            return r.status_code, [e["line"] for e in events if "line" in e], (events[-1].get("result") if events else r.json()["detail"])

        check(client.post("/api/models/run", headers=only_login, json={}).status_code == 401, "far: it needs the token")
        for script, args in (("use_model", ["--set-slot", "1", "big"]), ("use_model", ["--agreed", far]), ("use_model", ["--add-place", "/"]), ("use_model", ["big", "--agreed"]),
                             ("setup_model", ["plan", "x"]), ("../x", []), ("model_tools", []), ("model_tools", ["all"]), ("model_tools", ["pref", "m35", "--x", "1"]),
                             ("model_tools", ["pref", "-m", "--think", "low"]), ("use_model", "big"), ("use_model", [1]), ("use_model", ["--no-restart"]), ("use_model", ["a\nb"])):
            check(run(script, *args)[:1] == (400,) if isinstance(args, list) else client.post(
                "/api/models/run", headers=heads, json={"script": script, "args": args}).status_code == 400, f"far: refused: {script} {args}")
        em.switch(em.load_settings(), "m35", restart=False)
        code, _, out = run("use_model")
        check(code == 200 and out["ok"] and out["current"] == "m35" and len(out["models"]) == 3, "far: her models are listed", out)
        code, lines, out = run("use_model", "big")
        check(out.get("model") == "big" and out["changed"] and any("restarting" in x for x in lines) and active() == ["big"] and not get()["job"]["running"],
              "far: a switch goes through, with its progress", (lines, out))
        check(run("use_model", "--undo")[2]["model"] == "m35" and active() == ["m35"], "far: and back")
        out = run("use_model", far)[2]
        check(out["ok"] is False and "main computer" in out["error"] and active() == ["m35"], "far: a model that runs elsewhere is never chosen from there", out)
        out = run("model_tools", "status")[2]
        check(out["ok"] and out["status"]["model"] == "m35", "far: her engine's state", out)
        llm._active_chats = 1
        codes = [run("use_model", "big")[0], run("model_tools", "unload")[0], run("model_tools", "status")[0]]
        llm._active_chats = 0
        check(codes == [409, 409, 200], "far: not while she answers, but looking is fine", codes)

        # ---- one tap on a model that Strata has set up, and that is in no slot ----
        tm.new_family("glim")
        row = next((m for m in get()["others"] if m["name"] == "glim"), {})
        check(row.get("runs_on") == f"Strata {tm.NEW}" and "tested" in row["note"] and not row["tested"], "a model of a newer Strata is offered", get()["others"])
        security._hits.clear()
        client.post("/api/models/use", headers=heads, json={"name": "glim"})
        data = done()
        check(data["job"]["error"] == "" and em.current_model() == "glim" and tm.link() == f"strata-{tm.NEW}" and data["now"] == "New Glim 30B",
              "one tap, and she runs it in its own copy", (data["job"], data["now"], tm.link()))
        go(1, "m35")
        done()
        check(active() == ["m35"] and tm.link() == "pin", "and back to the older one")
        (tm.ROOT / "install" / "strata-glim.json").unlink()

        # ---- one tap on a model that Ollama has ----
        import test_runners as tr
        ollama = tr.Ollama()
        ollama.add("shared:8b", 5 * 2 ** 30)
        ollama.add("broken:8b", 5 * 2 ** 30)
        ollama.broken.add("broken:8b")
        os.environ["CERYS_RUNNER_OLLAMA_URL"] = ollama.url
        data = get()
        found = {m["title"]: m for m in data["others"] if m["runs_on"] == "Ollama"}
        check(set(found) == {"shared:8b", "broken:8b"} and found["shared:8b"]["runs_on"] == "Ollama" and data["start"]["chosen"], "what Ollama has is offered", data["others"])
        check("path" not in json.dumps(data) and str(tm.TMP) not in json.dumps(data), "without a path")

        def tap(name):
            security._hits.clear()
            return client.post("/api/models/use", headers=heads, json={"name": name})
        check(client.post("/api/models/use", headers=only_login, json={}).status_code == 401 and tap("").status_code == 400 and tap("nope").status_code == 409
              and tap(far).status_code == 409 and tap("big").status_code == 409, "a tap needs the token, and only takes what is on that list")
        llm._active_chats = 1
        check(tap(found["shared:8b"]["name"]).status_code == 409, "not while she answers")
        llm._active_chats = 0
        tap(found["broken:8b"]["name"])
        data = done()
        check("doesn't work with Ollama" in data["job"]["error"] and active() == ["m35"], "one that doesn't work changes nothing, and she says so", data["job"])
        r = tap(found["shared:8b"]["name"])
        check(r.json()["job"]["running"] and r.json()["job"]["title"] == "shared:8b", "a tap starts the test", r.text)
        data = done()
        entry = api.active()
        check(not data["job"]["error"] and entry and entry["runner"] == "ollama" and data["now"] == "shared:8b", "then she uses it, on the phone and everywhere", data)
        check([m["title"] for m in data["others"]] == ["New Glim 30B", "broken:8b"] and data["others"][0]["tested"],
              "and it isn't offered twice; what she has from Strata stays on the list, although Strata's own setup of it is gone", data["others"])
        out = run("use_model", "--undo")[2]
        check(out["ok"] and active() == ["m35"], "far: and back to her engine", out)
        out = run("use_model", "shared:8b", "--on", "ollama")[2]
        check(out["ok"] and api.active()["title"] == "shared:8b" and run("use_model", "shared:8b", "--on", "rm")[0] == 400, "far: a Repl elsewhere can choose it too", out)
        em.switch(em.load_settings(), "m35", restart=False)
        ollama.shutdown()

        async def leaves_half_way() -> tuple:
            class Asked:
                async def stream(self):
                    yield json.dumps({"script": "use_model", "args": ["big"]}).encode()
            fake.mark("slow", "big")
            body = (await model_switch.run(Asked())).body_iterator
            async for chunk in body:
                if "restarting" in chunk:
                    break
            held = model_switch.running()
            await body.aclose()
            for _ in range(400):
                if not model_switch.running():
                    break
                await asyncio.sleep(0.05)
            fake.mark("slow")
            return held, model_switch.running(), em.current_model(), model_switch._tasks
        held, still, model, left = client.portal.call(leaves_half_way)
        check(held and not still and model == "m35" and not left, "far: stopped half-way, the old model comes back before messages go through", (held, still, model))
        logging.shutdown()
        text = log.read_text()
        check("sk-secret" not in text and "held message" not in text and "Far One" not in text, "no key, message or name in the log")
        from server import mailbox
        check(mailbox.peer_root().is_relative_to(tm.TMP), "the app's own loops had a test mailbox")
        check(os.environ["PATH"].startswith(str(fake.dir)), "only the stand-ins were used")
    security._hits.clear()


if __name__ == "__main__":
    with fake_engine.running() as stand_in:
        main(stand_in)
    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    sys.exit(1 if failed else 0)
