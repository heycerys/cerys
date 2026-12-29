"""Light mode and the first reading, on a computer that reads slowly (scripts/reading.py, model_store.py, local_models.py; server/llm.py,
model_switch.py): the measurement in the one-click test, the question that follows it, what she is told then, the wait that is shown, and
a newer message while she still reads. A stand-in for Ollama that takes its time; no model is loaded:
    .venv/bin/python scripts/test_light.py
"""
import asyncio
import json
import os
import re
import time

import test_runners as tr                    # its stand-ins; importing it points every setting at a temp folder
from test_runners import am, check, em, quiet, runners, tm

import engine_models  # noqa: F401
import model_store as store
import reading

TMP = tr.TMP


def shared() -> None:
    check([round(reading.seconds(n, 46.5)) for n in (1024, 2048, 3072, 4096)] == [22, 49, 81, 118], "the estimate is what was measured on the laptop")
    check(reading.offer(None) is None and reading.offer(2500) is None, "a quick computer is asked nothing")
    ask = reading.offer(46.5)
    check("about 17 minutes" in ask["text"] and "about a minute" in ask["text"] and ask["light_s"] < 70 < ask["full_s"], "a slow one is told both times", ask)
    check(800 < len(reading.filler()) / 4 < 1200 and reading.filler(1) != reading.filler(2), "the text it is measured with is fixed, and never the same twice")

    check(store.pref("x")["light"] is False, "light mode is off to begin with")
    store.set_pref("x", think="low", light=True)
    check(store.pref("x") == {"think": "low", "context": None, "light": True}, "it is kept for each model")
    store.set_pref("x", light=False)
    check(store.pref("x") == {"think": "low", "context": None, "light": False}, "and goes off again")
    try:
        store.set_pref("x", light="yes")
        check(False, "nonsense is refused")
    except ValueError:
        check(True, "nonsense is refused")


def keeping(ollama) -> None:
    said: list = []
    until = ["2026-12-28T17:52:24.123456789+01:00"]
    real, tr.runners._call = tr.runners._call, lambda url, body=None, **_k: said.append((url, body)) or {"models": [{"name": "small:latest", "expires_at": until[0]}]}
    try:
        o = runners.Ollama("http://127.0.0.1:11434")
        o.hold("small")
        check(said[-1][1] == {"model": "small", "keep_alive": "1800s"}, "a model is kept for half an hour", said)
        until[0] = "2318-01-01T00:00:00Z"
        said.clear()
        o.hold("small")
        check(len(said) == 1, "if the owner told Ollama to keep it longer, that stays", said)
        said.clear()
        o.hold("other")
        check(len(said) == 1, "one that isn't in memory isn't loaded for it", said)
    finally:
        tr.runners._call = real


def the_click(ollama) -> str:
    ollama.add("small", 2 * tr.GIB)
    e = em.load_settings()
    ollama.timings = {"timings": {"prompt_per_second": 46.5, "predicted_per_second": 13.0}}
    done = em.switch(e, "small", quiet)
    asked = [b["messages"][-1]["content"] for _m, p, b, _a in ollama.seen if p.endswith("/chat/completions")]
    check(any(isinstance(a, str) and "comes in over the sand" in a for a in asked), "the test lets it read a longer text")
    check(am.get(done["model"])["read_tps"] == 46.5, "and keeps the speed", am.get(done["model"]))
    check((done.get("light") or {}).get("full_s", 0) > 900, "the switch comes back with the question", done)
    check(store.pref(done["model"])["light"] is False, "nothing is switched on by itself")
    again = em.switch(em.load_settings(), "m35", quiet), em.switch(em.load_settings(), done["model"], quiet)
    check(not again[1].get("light"), "it is asked after the test, not at every switch", again[1])
    ollama.add("quick", 2 * tr.GIB)
    ollama.timings = {"timings": {"prompt_per_second": 3000.0, "predicted_per_second": 90.0}}
    check(em.switch(em.load_settings(), "quick", quiet)["light"] is None, "a quick model comes without it")
    em.switch(em.load_settings(), done["model"], quiet)
    return done["model"]


def brain(ollama, ident: str) -> None:
    os.environ.update(ASSISTANT_DATA_DIR=str(TMP / "data"), ASSISTANT_WORKSPACE=str(TMP / "workspace"))
    from server import config, db, llm, model_switch, tools
    llm.M["key_file"] = str(tm.CONF / "engine.env")
    chats = lambda: [b for _m, p, b, _a in ollama.seen if p.endswith("/chat/completions")]  # noqa: E731

    async def say(text, cid=None, **more):
        llm._last_user.clear()
        return [ev async for ev in llm.chat(cid or db.new_conversation(), text, **more)]

    full = llm._system_message()["content"]
    full_tools = llm._schemas()
    llm.model_store.set_pref(ident, light=True)
    ollama.seen.clear()
    asyncio.run(say("what is the capital of Portugal?"))
    body = chats()[0]
    told, given = body["messages"][0]["content"], {t["function"]["name"] for t in body["tools"]}
    check(given == llm.LIGHT_TOOLS and len(given) == 10 and given <= set(tools.REGISTRY), "she is told about ten tools", given)
    tokens = (len(json.dumps(body["tools"])) + len(told)) / reading.CHARS_PER_TOKEN
    check(tokens < 3300 and tokens * 4 < (len(full) + len(json.dumps(full_tools))) / reading.CHARS_PER_TOKEN, "and reads a small part of it", round(tokens))
    check(llm.SAFETY_RULES in told and llm.TIME_NOTE in told, "the rules about tool results are all there")
    line = re.search(r"disk wipes, .*?key/secret files.*?If it needs sudo[^.]*[.]", full)       # Cerys-Public says it in words of its own, so it is taken from the full text
    check(line is not None and line[0] in told, "and what waits for their tap, in the same words", line)
    check(all(x in llm._system_message("telegram")["content"] for x in (llm.TELEGRAM_NOTE, llm.SAFETY_RULES)) and "Long-term memory" not in llm._system_message("telegram")["content"],
          "Telegram's rules too, and their memory stays out of it")
    ollama.seen.clear()
    cid = db.new_conversation()
    asyncio.run(say("hi", cid))
    asyncio.run(say("and what is the time?", cid))
    asyncio.run(llm._do_warm(cid))
    check(len({json.dumps([b["messages"][0], b["tools"]]) for b in chats()}) == 1, "the beginning is the same every time, and in the warm-up")
    llm.model_store.set_pref(ident, light=False)
    check(llm._system_message()["content"] == full and llm._schemas() == full_tools, "without light mode nothing has changed")
    check(config.read_light()[0].startswith("# Cerys"), "its texts are in config/")

    # while she reads, nothing arrives
    real = ollama.answer

    def slowly(h, b):
        if b.get("stream"):
            deadline = time.monotonic() + slow[0]
            while time.monotonic() < deadline:
                time.sleep(0.05)
        real(h, b)
    ollama.answer, slow = slowly, [2.6]
    llm.READING.forget()
    llm.READING._speed.clear()
    events = asyncio.run(say("tell me about otters"))
    kinds = [ev["type"] for ev in events]
    shown = [ev["text"] for ev in events if ev["type"] == "reading"]
    check(len(shown) >= 2 and "reading her instructions, about" in shown[0] and "minutes left" in shown[0], "the wait is shown from the first seconds", events[:3])
    check(kinds.index("token") > max(i for i, k in enumerate(kinds) if k == "reading"), "and is over with the first word", kinds)

    slow[0] = 30
    stopped: dict = {}

    async def newer():
        cid2 = db.new_conversation()
        first = asyncio.create_task(say("a long question", cid2))
        await asyncio.sleep(1.5)
        for state in llm._running[cid2]:
            state.stop = True
        t0 = time.monotonic()
        stopped["events"] = await asyncio.wait_for(first, 8)
        stopped["took"] = time.monotonic() - t0
    asyncio.run(newer())
    check(stopped["took"] < 3 and stopped["events"][-1]["type"] == "done", "a newer message doesn't wait until she has read for the one before", stopped)

    # the same in a later step: nothing empty is left in the conversation
    async def later():
        cid3 = db.new_conversation()

        async def ran(name, args, cid=None, turn=None):
            slow[0] = 30
            return True, "Three notes.", "done", None
        slow[0], real_run, tools.run = 0, tools.run, ran
        ollama.replies[:] = [{"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "remember", "arguments": '{"text": "x"}'}}]}]
        try:
            first = asyncio.create_task(say("remember x", cid3))
            await asyncio.sleep(2)
            for state in llm._running[cid3]:
                state.stop = True
            await asyncio.wait_for(first, 8)
        finally:
            tools.run = real_run
        return [(m["role"], bool(m["content"] or m["tool_calls"])) for m in db.get_messages(cid3)]
    rows = asyncio.run(later())
    check(rows == [("user", True), ("assistant", True), ("tool", True)], "and in a later step no empty answer is kept", rows)
    slow[0] = 0

    # the question on the phone
    offer = model_switch._light({"model": ident, "title": "small", "light": {"text": "This computer reads slowly."}})
    check(offer == {"name": ident, "title": "small", "text": "This computer reads slowly."} and model_switch._light({"model": ident, "light": None}) is None, "the phone gets the question")
    check(model_switch._allowed("model_tools", ["pref", ident, "--light", "on"]) is not None and model_switch._allowed("model_tools", ["pref", ident, "--key", "on"]) is None,
          "the laptop's Repl may set it")

    class Request:
        def __init__(self, data):
            self.data = data
    keep = model_switch._body

    async def told_body(request):
        return request.data
    model_switch._body = told_body
    try:
        model_switch._job["light"] = offer
        asyncio.run(model_switch.light(Request({"name": ident, "on": True})))
        check(llm.model_store.pref(ident)["light"] is True and model_switch._job["light"] is None, "yes on the phone switches it on, and it isn't asked again")
        try:
            asyncio.run(model_switch.light(Request({"name": "another", "on": True})))
            check(False, "only for the model that was asked about")
        except Exception as err:  # noqa: BLE001
            check(getattr(err, "status_code", 0) == 409 and not llm.model_store.pref("another")["light"], "only for the model that was asked about", err)
    finally:
        model_switch._body = keep


def main() -> int:
    ollama, _llama, _strata = tr.world()
    shared()
    keeping(ollama)
    ident = the_click(ollama)
    brain(ollama, ident)
    done = tr.results
    print(f"\n{sum(done)}/{len(done)} passed")
    return 0 if all(done) else 1


if __name__ == "__main__":
    raise SystemExit(main())
