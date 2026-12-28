"""API models: the only way her conversations can leave this computer (scripts/api_models.py; the switch; the phone and voice
brain). A stand-in API server on this computer records everything it is sent; nothing real is called:
    .venv/bin/python scripts/test_api_models.py
"""
import asyncio
import http.server
import json
import logging
import os
import shutil
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import patch

TMP = Path(tempfile.mkdtemp(prefix="cerys-api-"))
CERYS = TMP / "cerys"
os.environ.update({
    "ASSISTANT_DATA_DIR": str(TMP / "data"), "ASSISTANT_WORKSPACE": str(TMP / "workspace"), "XDG_STATE_HOME": str(TMP / "state"),
    "CERYS_CONFIG_DIR": str(CERYS), "CERYS_SETTINGS": str(TMP / "settings.toml"), "CERYS_NO_RESTART": "1",
    "CERYS_REFLINK": "auto", "CERYS_OLLAMA_DIR": str(TMP / "none"), "CERYS_RUNNER_OLLAMA_URL": "http://127.0.0.1:9", "CERYS_RUNNER_OWN_PORTS": "",
})
HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE), str(HERE.parent)]

import api_models as am  # noqa: E402
import engine_models as em  # noqa: E402
import fake_elf  # noqa: E402

KEY = "sk-test-THE-SECRET-KEY-123456"                # made up; check_private: ok
SECRET = "my dentist is called Zebulon"            # said to the model on this computer, before
results: list[bool] = []


def check(ok: bool, what: str, detail: object = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({str(detail)[:400]})"))


def refused(what: str, needle: str, fn, *a, **k) -> None:
    try:
        r = fn(*a, **k)
        check(False, what, r)
    except (am.ApiError, em.ModelError) as err:
        check(needle in str(err) and KEY not in str(err), what, err)


class Api:
    """An OpenAI-compatible server that keeps what it was sent. `mode` makes it misbehave."""

    def __init__(self):
        self.seen: list[dict] = []
        self.mode, self.reply, self.calls = "", "Hello from far away.", []
        outer = self

        class H(http.server.BaseHTTPRequestHandler):
            def _send(self, code, data, kind="application/json", **heads):
                self.send_response(code)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(data)))
                for k, v in heads.items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

            def _note(self, body=None):
                outer.seen.append({"path": self.path, "auth": self.headers.get("Authorization"), "body": body or {}})

            def do_GET(self):
                self._note()
                if outer.mode == "redirect":
                    return self._send(302, b"", Location=f"http://127.0.0.1:{outer.port}/elsewhere")
                if self.headers.get("Authorization") != f"Bearer {KEY}":
                    return self._send(401, json.dumps({"error": {"message": f"Incorrect API key: {KEY}"}}).encode())
                self._send(200, json.dumps({"data": [{"id": "big"}, {"id": "small"}, {"id": 5}, "x"]}).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                self._note(body)
                if outer.mode == "redirect":
                    return self._send(307, b"", Location=f"http://127.0.0.1:{outer.port}/elsewhere")
                if outer.mode == "error":
                    return self._send(500, json.dumps({"error": {"message": f"boom with {KEY} inside"}}).encode())
                if outer.mode == "plain" and ("stream_options" in body or "tools" in body):
                    return self._send(400, b'{"error": {"message": "unknown field"}}')
                delta: dict = {"content": outer.reply}
                if body.get("tools") and "Use the tool" in str(body["messages"][-1]["content"]):
                    delta = {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "get_time", "arguments": '{"city":"Lisbon"}'}}]}
                elif outer.calls:
                    name, args = outer.calls.pop(0)
                    delta = {"tool_calls": [{"index": 0, "id": f"c{len(outer.seen)}", "function": {"name": name, "arguments": args}}]}
                rows = [{"choices": [{"delta": delta}]}, {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3}}]
                self._send(200, "".join(f"data: {json.dumps(r)}\n\n" for r in rows).encode() + b"data: [DONE]\n\n", "text/event-stream")

            def log_message(self, *a):
                pass
        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.port = self.srv.server_port
        self.url = f"http://127.0.0.1:{self.port}/v1"
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def text(self) -> str:
        return json.dumps([s["body"] for s in self.seen])


api = Api()


def everything_on_disk(*skip: Path) -> str:
    return "\n".join(p.read_bytes().decode("utf-8", "replace") for p in TMP.rglob("*") if p.is_file() and p not in skip)


def the_list() -> str:
    for bad, needle in (("http://api.example.com/v1", "https://"), ("http://192.168.1.9:8080/v1", "https://"), ("https://a:b@x.com", "name and password"),  # check_private: ok
                        ("https://x.com/v1?key=1", "after ?"), ("file:///etc/passwd", "whole address"), ("", "whole address"),
                        ("https://x.com/a b", "whole address"), ("https://x.com:99999/", "web address")):
        refused(f"a bad address is refused: {bad[:28]}", needle, am.clean_address, bad)
    check(am.clean_address(" https://API.example.com:8443/v1/chat/completions ") == "https://api.example.com:8443/v1", "a pasted address is tidied")
    refused("a key with a line break is refused", "character", am.clean_key, "abc\nX-Evil: 1")
    check(am.models() == [] and am.active() is None, "there is none until the owner adds one")
    check(am.available(api.url, KEY) == ["big", "small"], "the models of an address can be listed")
    refused("a wrong key is said without repeating it", "refused the key", am.available, api.url, "sk-wrong-key-abcdef")
    check(am.test(api.url, "big", KEY) == {"tools": True, "pictures": True, "usage": True}, "the test finds what a model can do")
    api.mode = "plain"
    check(am.test(api.url, "big", KEY) == {"tools": False, "pictures": True, "usage": False}, "and what it can't")
    api.mode = "redirect"
    n = len(api.seen)
    refused("a redirect is not followed", "somewhere else", am.test, api.url, "big", KEY)
    refused("nor when listing models", "somewhere else", am.available, api.url, KEY)
    check([s["path"] for s in api.seen[n:]] == ["/v1/chat/completions", "/v1/models"], "so the key goes to one address only")
    check(am.redact("no such key PLAINKEY99 here", "PLAINKEY99") == "no such key [key] here", "a key of any shape is taken out of errors")
    api.mode = "error"
    refused("a server that repeats the key can't make her show it", "boom with [key] inside", am.test, api.url, "big", KEY)
    api.mode = ""
    refused("nobody there", "can't be reached", am.available, "http://127.0.0.1:9/v1", KEY)

    far = am.add("Far One", api.url, "big", KEY, context=32000, tools=True, usage=True)
    check(far["id"] == "api-far-one" and am.remote(far), "an address on this computer still counts as leaving, unless the owner says it doesn't")
    near = am.add("Far One", api.url, "small", "", on_this_computer=True)
    check(near["id"] == "api-far-one-2" and not am.remote(near), "a model that really runs here is local")
    refused("only an address on this computer can be local", "isn't on this computer", am.add, "x", "https://10.0.0.5/v1", "m", KEY, on_this_computer=True)
    kf = CERYS / "api-keys" / "api-far-one.key"
    check(kf.stat().st_mode & 0o777 == 0o600 and kf.parent.stat().st_mode & 0o777 == 0o700, "the key is its own owner-only file")
    check((CERYS / "api-models.json").stat().st_mode & 0o777 == 0o600 and KEY not in everything_on_disk(kf), "and is nowhere else")
    rows = json.loads((CERYS / "api-models.json").read_text())
    rows["models"].append({**rows["models"][0], "id": "api-bad", "base_url": "http://evil.example/v1"})
    rows["models"].append({**rows["models"][0], "id": "../../x"})
    (CERYS / "api-models.json").write_text(json.dumps(rows))
    check([m["id"] for m in am.models()] == ["api-far-one", "api-far-one-2"], "a damaged or edited entry is ignored")
    return far["id"]


def switching(far: str) -> None:
    (TMP / "settings.toml").write_text(f'[model]\nname = "here"\nkey_file = "{CERYS}/engine.env"\n[engine]\npin_dir = "{TMP}/pin"\n'
                                       f'strata_root = "{TMP}/strata"\nport = 9\nslots = ["here", "other"]\n')
    for name in ("here", "other"):                    # two set-up models on this computer
        for p, text in ((TMP / "strata/install" / f"strata-{name}.json", json.dumps({
                "exe": "component:eng", "args": ["--max-context", "8192"], "cwd": str(TMP / "strata/terminal/1"), "model_name": name})),
                (TMP / "strata/components/engine/1/engine-component.json", '{"id": "eng", "version": "1", "entrypoint": "strata"}'),
                (TMP / "strata/components/engine/1/strata", fake_elf.elf()), (TMP / "strata/terminal/1/VERSION", "1"), (TMP / "pin/terminal/VERSION", "1")):
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(text if isinstance(text, bytes) else text.encode())
    e = em.load_settings
    em.switch(e(), "here", say=lambda _l: None)
    em.set_slot(e(), 3, far)
    check(em.load_settings()["slots"][2] == {"kind": "api", "name": far}, "an API model goes in a slot, with its kind")
    entry = em.catalog(e())[2]
    check(entry["remote"] and entry["where"] == "127.0.0.1" and KEY not in json.dumps(entry), "the list marks it, without its key", entry)
    for again in range(2):
        try:
            em.switch(e(), "3")
            check(False, "making it active needs consent")
        except em.NeedsConsent as err:
            check("The Planner stays closed" in str(err) and "remembers about you" in str(err) and am.active() is None, "making it active needs consent, saying what leaves", err)
        r = em.switch(e(), "3", agreed=True)
        check(r["changed"] and em.current_model() == far and em.engine_model() == "here", "then it is active, and her engine keeps its model", r)
        r = em.switch(e(), em.previous_model())
        check(r["model"] == "here" and r["previous"] == far and am.active() is None, "undo goes back to the model on this computer", r)
        check(em.previous_model() == far, "and undo again would go to the API model, which asks again")
    em.switch(e(), "3", agreed=True)
    em.switch(e(), "2", say=lambda _l: None)
    check(am.active() is None and em.current_model() == em.engine_model() == "other", "switching to another model here ends it")
    em.switch(e(), "1", say=lambda _l: None)
    check(em.previous_model() == "other", "a switch between two models here undoes as before")
    am.set_key(far, "")
    try:
        em.switch(e(), "3", agreed=True)
        check(False, "without its key it can't be used")
    except em.ModelError as err:
        check("key is missing" in str(err), "without its key it can't be used", err)
    am.set_key(far, KEY)
    am.set_active(far)
    for damage in ("{", "[]", '{"kind": "api"}', '{"kind": "api", "name": "api-gone"}', '{"kind": "api", "name": "../x"}'):
        (CERYS / "active.json").write_text(damage)
        check(em.current_model() == "here", f"a damaged record means the model on this computer: {damage}")
    am.set_active(None)


def the_phone(far: str) -> None:
    """The brain behind the phone and voice, over its real HTTP API."""
    from fastapi.testclient import TestClient

    from server import app as app_module, cerys_app_link, db, llm, tools
    from server.config import settings
    from server import security
    security.TOKEN = "t" * 40
    security.ALLOWED = ["me@x"] if isinstance(security.ALLOWED, list) else {"me@x"}
    client = TestClient(app_module.app)
    heads = {"Authorization": f"Bearer {'t' * 40}", "Tailscale-User-Login": "me@x"}
    here_got: list[str] = []
    real_round = llm._stream_round

    async def rounds(client_, messages, use_tools=True, api=None):
        if api is not None:
            async for ev in real_round(client_, messages, use_tools, api):
                yield ev
            return
        here_got.append(json.dumps(messages))
        yield "token", "Noted."
        yield "round", "Noted.", []

    async def awake(_entry=None):
        return None

    def say(text: str, cid: int | None = None, **more) -> list[dict]:
        r = client.post("/api/chat", headers=heads, json={"text": text, "conversation_id": cid, **more})
        return [json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:")]
    llm.M.update(base_url="http://127.0.0.1:9/v1", key_file=str(CERYS / "engine.env"))
    with patch.object(llm, "_stream_round", rounds), patch.object(llm, "ensure_engine", awake):
        first = say(SECRET)
        cid = first[0]["conversation_id"]
        check(SECRET in here_got[-1], "before: she answers on this computer")
        am.set_active(far)
        api.seen.clear()
        check(client.post("/api/warm", headers=heads, json={"conversation_id": cid}).json()["status"] == "not needed" and not api.seen,
              "opening the app sends nothing: there is no warm-up to an API")
        evs = say("what is the capital of Peru?", cid)
        new = evs[0]["conversation_id"]
        said = "".join(ev.get("text", "") for ev in evs if ev["type"] == "token")
        check(new != cid and said == "Hello from far away.", "a message starts a new conversation, and she answers through the API", evs)
        check(len(api.seen) == 1 and "capital of Peru" in api.text() and "Zebulon" not in api.text(), "nothing said before is sent", api.text())
        check(api.seen[0]["auth"] == f"Bearer {KEY}" and api.seen[0]["body"]["model"] == "big" and "temperature" not in api.seen[0]["body"],
              "with its own key and model name, and only fields every API knows", list(api.seen[0]["body"]))
        check([m["content"] for m in db.get_messages(cid)] == [SECRET, "Noted."], "the earlier conversation is kept as it was")
        say("and of Chile?", new)
        check(evs and say("thanks", new)[0]["conversation_id"] == new and "capital of Peru" in json.dumps(api.seen[-1]["body"]), "that conversation goes on normally")

        async def direct(c):
            return [ev async for ev in llm.chat(c, "hi there")]
        n = len(api.seen)
        out = asyncio.run(direct(cid))
        check(out[-1]["type"] == "error" and len(api.seen) == n, "the loop itself refuses an older conversation too", out)

        store = cerys_app_link.shared("planner").PlannerStore()
        store.save_event({"title": "Dentist Zebulon", "start": "2027-01-05T15:00", "end": "2027-01-05T16:00"})
        api.calls = [("planner_agenda", '{"start": "2027-01-05"}'), ("planner_add", '{"kind": "note", "title": "x", "text": "y"}')]
        say("what is in my calendar?", new)
        check("stays on this computer" in api.text() and "Zebulon" not in api.text() and not store.notes()["notes"], "the Planner is closed on the phone", api.text()[-600:])
        api.calls = [("planner_agenda", "{}")]
        say("read me my day", new, voice=True)
        check("Zebulon" not in api.text(), "and by voice")

        # A switch back in the middle of an answer: the Planner opens for the model here, not for this answer.
        api.calls = [("planner_agenda", '{"start": "2027-01-05"}')]
        real_run = tools.run

        async def switched(*a, **k):
            am.set_active(None)
            return await real_run(*a, **k)
        with patch.object(tools, "run", switched):
            say("and now?", new)
        check("Zebulon" not in api.text() and api.seen[-1]["body"]["messages"][-1]["role"] == "tool", "a switch in the middle of an answer leaks nothing")
        n = len(api.seen)
        say("the code is 4711, tell no one", new)
        check(len(api.seen) == n and "4711" in here_got[-1], "after switching back she answers on this computer")
        am.set_active(far)
        evs = say("hello again", new)
        check(evs[0]["conversation_id"] not in (cid, new) and "4711" not in api.text(), "and what was said here since isn't sent out either")

        for mode, needle in (("error", "[key]"), ("redirect", "somewhere else")):
            api.mode = mode
            here = len(here_got)
            evs = say("x" + mode)
            check(evs[-1]["type"] == "error" and needle in evs[-1]["message"] and KEY not in json.dumps(evs) and len(here_got) == here,
                  f"an API error is shown, without the key ({mode})", evs[-1])
        api.mode = ""
        status = client.get("/api/model", headers=heads).json()
        check(status["api"] and status["leaves"] == "127.0.0.1" and KEY not in json.dumps(status), "the phone's Settings say where it runs", status)
        photo = [{"role": "user", "content": [{"type": "text", "text": "look"}, {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]}]
        check("QUJD" not in json.dumps(llm._without_pictures(photo)), "a model that can't see gets no picture")
        am.set_active(None)
        evs = say("back home", cid)
        check(evs[0]["conversation_id"] == cid, "with the model on this computer, old conversations go on")
        am.set_active(far)
        am.remove(far)
        check(am.active() is None and not am.key_set(far) and not (CERYS / "api-keys" / f"{far}.key").exists(), "removing it deletes the key, and she is back on this computer")
        n = len(api.seen)
        say("anyone there?", cid)
        check(len(api.seen) == n and "anyone there" in here_got[-1], "for real")

    # The door for other programs never follows an API model.
    near = am.models()[0]["id"]
    am.set_active(near)
    from server import door
    body = door.clean_request({"model": "cerys", "messages": [{"role": "user", "content": "hi"}]})
    check(body["model"] == "here" and door.M["base_url"].startswith("http://127.0.0.1:9"), "programs keep the model on this computer", body["model"])
    am.set_active(None)


def the_network_log() -> None:
    from server import cerys_app_link
    egress = cerys_app_link.shared("egress")
    entry = {"base_url": "https://api.example.com/v1"}
    am.log(entry, 1234, True)
    am.log(entry, 10, False)
    am.log({"base_url": "http://127.0.0.1:5/v1"}, 10, True)
    rows = egress.read_events()
    check([(r["destination"], r["bytes"], r["outcome"], r["purpose"]) for r in rows] ==
          [("api.example.com:443", 10, "error", "cerys.llm.api"), ("api.example.com:443", 1234, "ok", "cerys.llm.api")],
          "every request that leaves gets a row; one to this computer doesn't", rows)
    with patch.object(am, "log") as log:
        far = am.add("Logged", api.url, "big", KEY)

        async def one():
            import httpx

            from server import llm
            async with httpx.AsyncClient() as c:
                return [ev async for ev in llm._stream_round(c, [{"role": "user", "content": "hi"}], False, far)]
        from server import llm
        with patch.object(llm.api_models, "log") as brain_log:
            asyncio.run(one())
        check(brain_log.call_count == 1 and brain_log.call_args.args[2] is True, "the brain writes one for each request")
        am.available(api.url, KEY)
        check(log.call_count == 1, "and so does the Test button")


if __name__ == "__main__":
    logs = TMP / "all.log"
    logging.basicConfig(filename=str(logs), level=logging.DEBUG, force=True)
    try:
        far = the_list()
        switching(far)
        the_phone(far)
        the_network_log()
        logging.shutdown()
        text = logs.read_text()
        check(len(text) > 200 and KEY not in text and "Zebulon" not in text and "4711" not in text, "no key and nothing said is in any log")
        keys = set((CERYS / "api-keys").glob("*"))
        check(KEY not in everything_on_disk(*keys), "and the key is in no other file")
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    sys.exit(1 if failed else 0)
