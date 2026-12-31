"""Tests for the model door (server/door.py): her model for this computer's own tools, one model-only key per tool.

- Keys (scripts/model_keys.py): made 0600 in a 0700 folder, listed, replaced, revoked; never printed. A key file that is
  a symlink, someone else's, readable by others or malformed doesn't count. The guard blocks a key in a commit.
- Who gets in: a local tool with its key. No key, a wrong key or the phone's token: 401. Anything relayed by tailscale
  serve (Tailscale or forwarding headers) or from another address: 403, even with a good key. /api is unchanged.
- What goes to her engine: her model, the messages as text, the caller's own OpenAI tool schemas and tool results,
  the sampling settings (bounded), reasoning off by default. No images, no bad roles, no huge bodies. The door executes
  nothing: callers run their own tools, and tool output is still never stored or logged.
- What comes back: the model is "cerys", <think> is stripped, usage passes through; streaming too. Her engine's errors
  come back as OpenAI errors; it being down is a 503.
- The Brain sees kinds only (turn, tokens, error; src "door", via the tool's name), never words. Nothing is written
  or logged. One call at a time on her engine; too many waiting is a 429; busy shows in the status line.

Runs in-process against throwaway folders and a fake engine (the running brain and her engine are not touched):
    .venv/bin/python scripts/test_door.py
"""
import asyncio
import io
import json
import logging
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from contextlib import redirect_stdout
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="assistant-door-"))
os.environ["ASSISTANT_DATA_DIR"] = str(TMP / "data")
os.environ["ASSISTANT_WORKSPACE"] = str(TMP / "workspace")
os.environ["XDG_STATE_HOME"] = str(TMP / "state")          # never Cerys Desktop's real state: its key, Planner or mailbox
os.environ["CERYS_CONFIG_DIR"] = str(TMP / "cerys")  # never the owner's slots, API models or their keys
os.environ.setdefault("CERYS_APP_PEER_DIR", str(TMP / "peers"))
os.environ["CERYS_DOOR_KEYS"] = str(TMP / "keys")
os.environ["CERYS_VOICE"] = "off"                  # the door doesn't test voice; never load the real Kokoro/VAD models
os.environ["ASSISTANT_MODELS"] = str(TMP / "models")

import httpx  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from fastapi.testclient import TestClient  # noqa: E402

import model_keys  # noqa: E402
from server import activity, door, llm  # noqa: E402
from server.config import DATA_DIR, settings  # noqa: E402
from server.security import TOKEN  # noqa: E402

results: list[tuple[bool, str]] = []
SECRET_WORDS = ("marmalade", "zanzibar", "q-secret-term")
FORBIDDEN_KEYS = {"text", "content", "messages", "prompt", "result", "message", "delta"}
LOCAL = ("127.0.0.1", 50123)


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((ok, name))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


class Spy:
    """Every event that passes the whitelist (what the Brain would get)."""

    def __init__(self):
        self.events: list[dict] = []
        self._real = activity.publish

    def __enter__(self):
        def spy(ev):
            clean = activity.clean(ev)
            if clean is not None:
                self.events.append(clean)
            return clean is not None
        activity.publish = spy
        door.activity.publish = spy
        return self

    def __exit__(self, *exc):
        activity.publish = self._real
        door.activity.publish = self._real
        return False


def leaks(events) -> bool:
    blob = json.dumps(events).lower()
    return any(w in blob for w in SECRET_WORDS) or any(k in e for e in events for k in FORBIDDEN_KEYS)


class FakeEngine:
    """Her engine at the HTTP level: records each body, answers the way Strata does."""

    def __init__(self):
        self.bodies: list[dict] = []
        self.status = 200
        self.reply = "Ha. <think>marmalade plans</think>Here is zanzibar's answer."
        self.down = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        body = json.loads(request.content)
        self.bodies.append(body)
        if self.status != 200:
            return httpx.Response(self.status, json={"error": {"message": "prompt is too long (9000 > 8192)"}})
        if body.get("stream"):
            parts = ["Ha. <thi", "nk>marmalade</think>", "Here is ", "the answer."]
            chunks = [{"id": "c1", "object": "chat.completion.chunk", "model": body["model"],
                       "choices": [{"index": 0, "delta": {"content": p}, "finish_reason": None}]} for p in parts]
            chunks.append({"id": "c1", "object": "chat.completion.chunk", "model": body["model"], "choices": [],
                           "usage": {"prompt_tokens": 12, "completion_tokens": 4, "total_tokens": 16}})
            sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
            return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})
        message = {"role": "assistant", "content": self.reply}
        if body.get("tools"):
            message = {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call_1", "type": "function",
                 "function": {"name": "scan", "arguments": "{\"target\":\"10.0.0.1\"}"}}]}
        return httpx.Response(200, json={
            "id": "c1", "object": "chat.completion", "model": body["model"],
            "choices": [{"index": 0, "message": message, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 7, "total_tokens": 19}})


_RealAsyncClient = httpx.AsyncClient


def use(engine: FakeEngine):
    httpx.AsyncClient = lambda *a, **k: _RealAsyncClient(*a, transport=httpx.MockTransport(engine.handler), **k)


def make_key(name: str) -> str:
    with redirect_stdout(io.StringIO()):
        path = model_keys.add(name, replace=True)
    return path.read_text().strip()


# ---------------------------------------------------------------------------------------------------------------
def keys():
    out = io.StringIO()
    with redirect_stdout(out):
        rc = model_keys.main(["add", "thinktank"])
    path = TMP / "keys" / "thinktank.key"
    key = path.read_text().strip()
    check(rc == 0 and path.exists(), "model_keys add makes a key file")
    check(stat.S_IMODE(path.stat().st_mode) == 0o600 and stat.S_IMODE(path.parent.stat().st_mode) == 0o700,
          "the key is 0600 in a 0700 folder")
    check(key.startswith("cerys-mk-") and len(key) > 40, "the key has its prefix and length")
    check("cerys-mk-" not in out.getvalue() and key not in out.getvalue(), "and is never printed")
    check(door.key_owner(key) == "thinktank", "the brain knows whose key it is")
    try:
        with redirect_stdout(io.StringIO()):
            model_keys.main(["add", "thinktank"])
        check(False, "a second add without --replace is refused")
    except SystemExit:
        check(path.read_text().strip() == key, "a second add without --replace is refused (the key stays)")
    with redirect_stdout(io.StringIO()):
        model_keys.main(["add", "thinktank", "--replace"])
    new = path.read_text().strip()
    check(new != key and door.key_owner(key) is None and door.key_owner(new) == "thinktank",
          "--replace makes a new key and the old one stops working")
    out = io.StringIO()
    with redirect_stdout(out):
        model_keys.main(["list"])
    check("thinktank" in out.getvalue() and "cerys-mk-" not in out.getvalue(), "list shows names, not keys")
    with redirect_stdout(io.StringIO()):
        rc = model_keys.main(["add", "Bad Name"])
    check(rc == 2, "a bad tool name is refused")
    with redirect_stdout(io.StringIO()):
        model_keys.main(["revoke", "thinktank"])
    check(not path.exists() and door.key_owner(new) is None, "revoke deletes the key and it stops working at once")

    saved_env, saved_settings = os.environ.pop("CERYS_DOOR_KEYS"), model_keys.SETTINGS_PATH
    try:
        alt = TMP / "settings.toml"
        alt.write_text(f'[door]\nkeys_dir = "{TMP / "alt-keys"}"\n')
        model_keys.SETTINGS_PATH = alt
        check(model_keys.keys_dir() == TMP / "alt-keys", "model_keys follows [door] keys_dir in settings.toml")
    finally:
        model_keys.SETTINGS_PATH = saved_settings
        os.environ["CERYS_DOOR_KEYS"] = saved_env

    good = make_key("other-tool")
    p = TMP / "keys" / "other-tool.key"
    os.chmod(p, 0o640)
    check(door.key_owner(good) is None, "a key file others can read doesn't count")
    os.chmod(p, 0o600)
    check(door.key_owner(good) == "other-tool", "back to 0600, it counts again")
    target = TMP / "elsewhere.txt"
    target.write_text(good)
    os.chmod(target, 0o600)
    p.unlink()
    p.symlink_to(target)
    check(door.key_owner(good) is None, "a key file that is a symlink doesn't count")
    p.unlink()
    (TMP / "keys" / "short.key").write_text("cerys-mk-tooshort")
    os.chmod(TMP / "keys" / "short.key", 0o600)
    check(door.key_owner("cerys-mk-tooshort") is None, "a malformed key doesn't count")
    check(door.key_owner(TOKEN or "x") is None, "the phone's token isn't a model key")
    older = "oldname-mk-" + "Az_9-" * 9                                    # made before a change of name
    old_file = TMP / "keys" / "older.key"
    old_file.write_text(older + "\n")
    old_file.chmod(0o600)
    check(door.key_owner(older) == "older", "a key from before a change of name still opens the door")
    check(door.key_owner("cerys-mk-" + older.partition("-mk-")[2]) is None, "but only as it is in its file")
    for odd in (older + " x", older + "\n", "OLD-mk-" + "a" * 43, "-mk-" + "a" * 43, "oldname-mk-" + "a" * 31, "oldname-mk-" + "é" * 43):
        check(door.key_owner(odd) is None, f"not a key: {odd[:14]!r}")
    from desk import redact_rule  # noqa: PLC0415
    check(older not in redact_rule.redact(f"it is {older} ok"), "and is taken out of what is kept, like the new ones")
    old_file.unlink()

    guard = subprocess.run([sys.executable, "-c",
                            "import re,sys; sys.path.insert(0,'scripts'); import check_private as c; "
                            "print(any(re.search(p, sys.argv[1]) for p, _ in c.SECRET_PATTERNS))", new],
                           cwd=ROOT, capture_output=True, text=True)
    check(guard.stdout.strip() == "True", "the guard blocks a model key in a commit")


def gate(client: TestClient):
    key = make_key("thinktank")
    auth = {"Authorization": f"Bearer {key}"}
    r = client.get("/v1/models", headers=auth)
    data = r.json() if r.status_code == 200 else {}
    check(r.status_code == 200 and data["data"][0]["id"] == "cerys", "a local tool with its key sees her model",
          str(r.status_code))
    check(r.headers.get("cache-control") == "no-store", "door answers are never cached")
    check(client.get("/v1/models").status_code == 401, "no key: 401")
    check(client.get("/v1/models", headers={"Authorization": "Bearer cerys-mk-" + "x" * 43}).status_code == 401,
          "a wrong key: 401")
    r = client.get("/v1/models", headers={"Authorization": f"Bearer {TOKEN}"})
    check(r.status_code == 401, "the phone's token doesn't open the door")
    check(r.json().get("error", {}).get("message", "").startswith("a model key is needed"), "in the OpenAI error shape")
    login = (settings["server"]["allowed_logins"] or ["someone@example.com"])[0]
    for h, v in (("Tailscale-User-Login", login), ("X-Forwarded-For", "100.64.0.7"), ("Forwarded", "for=1.2.3.4"),
                 ("X-Forwarded-Host", "workstation.example.ts.net")):
        r = client.get("/v1/models", headers={**auth, h: v})
        check(r.status_code == 403, f"relayed ({h}): 403 even with a good key", str(r.status_code))
    far = TestClient(door_app(), client=("100.64.0.9", 40000))
    check(far.get("/v1/models", headers=auth).status_code == 403, "from another address: 403 even with a good key")
    r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "hi"}]},
                    headers={"Authorization": f"Bearer {TOKEN}", "Tailscale-User-Login": login})
    check(r.status_code == 403, "the phone's login and token together don't open it either")
    r = client.get("/api/health", headers={"Tailscale-User-Login": login})
    check(r.status_code == (200 if settings["server"]["allowed_logins"] else 403), "/api is unchanged",
          str(r.status_code))
    r = client.get("/api/conversations", headers={**auth, "Tailscale-User-Login": login})
    check(r.status_code in (401, 403), "and a model key doesn't open /api", str(r.status_code))


def door_app():
    from server.app import app
    return app


def requests(client: TestClient, engine: FakeEngine):
    key = make_key("thinktank")
    auth = {"Authorization": f"Bearer {key}"}
    woke = []

    async def fake_wake(_entry=None):
        woke.append(1)

    real_wake, llm.ensure_engine = llm.ensure_engine, fake_wake
    try:
        engine.bodies.clear()
        body = {"model": "gpt-4o", "messages": [
            {"role": "system", "content": "You are a judge."},
            {"role": "user", "content": [{"type": "text", "text": "Score "}, {"type": "text", "text": "marmalade."}]}],
            "temperature": 0, "max_tokens": 999_999, "response_format": {"type": "json_object"}, "stop": "END",
            "seed": 7, "user": "someone", "logit_bias": {"1": 5}}
        r = client.post("/v1/chat/completions", json=body, headers=auth)
        sent = engine.bodies[-1] if engine.bodies else {}
        check(r.status_code == 200, "a completion goes through", str(r.status_code))
        check(sent.get("model") == llm.model_name(), "her engine gets her model, whatever the tool asked for")
        check(sent.get("messages") == [{"role": "system", "content": "You are a judge."},
                                       {"role": "user", "content": "Score marmalade."}], "the messages as text")
        check(sent.get("temperature") == 0 and sent.get("max_tokens") == door.MAX_TOKENS and sent.get("stop") == ["END"]
              and sent.get("seed") == 7 and sent.get("response_format") == {"type": "json_object"},
              "the sampling settings a tool may choose, max_tokens capped", json.dumps({k: sent.get(k) for k in (
                  "temperature", "max_tokens", "stop", "seed", "response_format")}))
        check("user" not in sent and "logit_bias" not in sent and "tools" not in sent, "nothing else is passed on")
        check(sent.get("reasoning_effort") == ("none" if not llm.M.get("thinking") else "medium"),
              "reasoning off unless asked")
        check("top_p" not in sent and sent.get("temperature") == 0, "only the sampling the caller sent is passed on")
        check(woke == [1], "her engine is woken (with the GPU hand-off) first")
        data = r.json()
        content = data["choices"][0]["message"]["content"]
        check(data["model"] == "cerys", "the reply names her model as cerys")
        check("<think>" not in content and "marmalade" not in content and content.startswith("Ha."),
              "her thinking is stripped from the reply", content)
        check(data.get("usage", {}).get("completion_tokens") == 7, "usage passes through (tools count their budget)")

        r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "x"}],
                                                       "reasoning_effort": "high", "temperature": 0.4}, headers=auth)
        check(engine.bodies[-1].get("reasoning_effort") == "high" and engine.bodies[-1]["temperature"] == 0.4,
              "a tool may ask for reasoning")
        r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "x"}]}, headers=auth)
        check("temperature" not in engine.bodies[-1] and "top_p" not in engine.bodies[-1],
              "no sampling sent: the model/engine's own recipe applies", {k: engine.bodies[-1].get(k) for k in ("temperature", "top_p")})

        # The model's own thinking preference wins over the global default.
        model_name = llm.model_name()
        saved_thinking = llm.M.get("thinking", False)
        try:
            llm.M["thinking"] = False
            llm.model_store.set_pref(model_name, think="high")
            r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "x"}]}, headers=auth)
            check(engine.bodies[-1].get("reasoning_effort") == "high",
                  "the model's own thinking level is used when the caller names none", engine.bodies[-1].get("reasoning_effort"))
            llm.M["thinking"] = True
            llm.model_store.set_pref(model_name, think="off")
            r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "x"}]}, headers=auth)
            check(engine.bodies[-1].get("reasoning_effort") == "none",
                  "the model's own off wins over the global on", engine.bodies[-1].get("reasoning_effort"))
        finally:
            llm.model_store.set_pref(model_name, think=None)
            llm.M["thinking"] = saved_thinking

        tool_body = {
            "messages": [
                {"role": "user", "content": "scan it"},
                {"role": "assistant", "content": "", "tool_calls": [
                    {"id": "call_1", "type": "function",
                     "function": {"name": "scan", "arguments": "{}"}}]},
                {"role": "tool", "tool_call_id": "call_1", "content": "found one host"},
            ],
            "tools": [{"type": "function", "function": {
                "name": "scan", "description": "Scan a host",
                "parameters": {"type": "object", "properties": {"target": {"type": "string"}}}}}],
            "tool_choice": "auto",
        }
        r = client.post("/v1/chat/completions", json=tool_body, headers=auth)
        sent = engine.bodies[-1] if engine.bodies else {}
        check(r.status_code == 200, "a tool-calling completion goes through", str(r.status_code))
        check(sent.get("tools", [{}])[0].get("function", {}).get("name") == "scan"
              and sent.get("tool_choice") == "auto", "the caller's own tool schemas pass to her model")
        sent_msgs = sent.get("messages") or []
        check(any(m.get("role") == "assistant" and m.get("tool_calls", [{}])[0].get("id") == "call_1"
                  for m in sent_msgs)
              and any(m.get("role") == "tool" and m.get("tool_call_id") == "call_1" for m in sent_msgs),
              "assistant tool calls and tool results pass through with their ids")
        reply = r.json()["choices"][0]["message"]
        check(reply.get("tool_calls", [{}])[0].get("function", {}).get("name") == "scan"
              and reply.get("content") == "", "tool calls come back to the caller unchanged (nothing runs here)")

        bad = [
            ({"messages": [{"role": "user", "content": "x"}], "tools": [{"type": "function"}]}, "a tool needs a function"),
            ({"messages": [{"role": "user", "content": "x"}], "tools": []}, "tools must be a list"),
            ({"messages": [{"role": "user", "content": "x"}], "tool_choice": "auto"}, "tool_choice needs tools"),
            ({"messages": [{"role": "tool", "content": "x"}]}, "tool messages need an id"),
            ({"messages": [{"role": "user", "content": "x"}], "functions": []}, "legacy functions are refused"),
            ({"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:"}}]}]},
             "text only, no images"),
            ({"messages": []}, "at least one message"),
            ({"messages": [{"role": "user", "content": "x"}] * (door.MAX_MESSAGES + 1)}, "not too many messages"),
            ({"messages": [{"role": "user", "content": "x"}], "temperature": 9}, "temperature in range"),
            ({"messages": [{"role": "user", "content": "x"}], "max_tokens": 0}, "max_tokens above 0"),
            ({"messages": [{"role": "user", "content": "x"}], "response_format": {"type": "json_schema"}},
             "response_format json_object or text"),
            ({"messages": [{"role": "user", "content": "x"}], "reasoning_effort": "max"}, "known reasoning levels"),
            ([1, 2], "a JSON object"),
        ]
        n = len(engine.bodies)
        for b, why in bad:
            r = client.post("/v1/chat/completions", json=b, headers=auth)
            msg = r.json().get("error", {}).get("message", "") if r.status_code == 400 else ""
            check(r.status_code == 400 and msg and "x" * 3 not in msg, f"refused: {why}", f"{r.status_code} {msg}")
        r = client.post("/v1/chat/completions", content=b"{not json", headers={**auth, "content-type": "application/json"})
        check(r.status_code == 400, "refused: not JSON")
        big = {"messages": [{"role": "user", "content": "a" * (door.MAX_BODY + 10)}]}
        check(client.post("/v1/chat/completions", json=big, headers=auth).status_code == 413, "refused: a huge body")
        check(len(engine.bodies) == n, "nothing refused reaches her engine")

        r = client.post("/v1/chat/completions", headers=auth,
                        json={"messages": [{"role": "user", "content": "go"}], "stream": True})
        lines = [ln[5:].strip() for ln in r.text.splitlines() if ln.startswith("data:")]
        chunks = [json.loads(x) for x in lines if x != "[DONE]"]
        text = "".join((c.get("choices") or [{}])[0].get("delta", {}).get("content") or "" for c in chunks)
        check(r.status_code == 200 and lines and lines[-1] == "[DONE]", "streaming works and ends with [DONE]")
        check(all(c.get("model") == "cerys" for c in chunks), "every chunk names her model as cerys")
        check(text == "Ha. Here is the answer.", "her thinking is stripped from the stream too", text)
        check(engine.bodies[-1].get("stream_options") == {"include_usage": True}, "streamed usage is asked for")
        check(any(c.get("usage") for c in chunks), "and passed through")

        engine.status = 400
        r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "x"}]}, headers=auth)
        check(r.status_code == 400 and "too long" in r.json()["error"]["message"],
              "her engine's own complaint comes back (too long)", r.text[:120])
        engine.status = 500
        r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "x"}]}, headers=auth)
        check(r.status_code == 502, "her engine failing is a 502")
        engine.status = 200
        engine.down = True
        r = client.post("/v1/chat/completions", json={"messages": [{"role": "user", "content": "x"}]}, headers=auth)
        check(r.status_code == 503 and "isn't answering" in r.text, "her engine down is a 503")
        r = client.post("/v1/chat/completions", headers=auth,
                        json={"messages": [{"role": "user", "content": "x"}], "stream": True})
        check("isn't answering" in r.text and r.text.rstrip().endswith("data: [DONE]"),
              "a stream says so too and ends cleanly")
        engine.down = False
        check(door.active() == 0 and door._state["waiting"] == 0, "nothing is left marked busy or waiting")
    finally:
        llm.ensure_engine = real_wake


def brain_feed(client: TestClient, engine: FakeEngine):
    key = make_key("thinktank")
    auth = {"Authorization": f"Bearer {key}"}

    async def no_wake(_entry=None):
        return None

    real_wake, llm.ensure_engine = llm.ensure_engine, no_wake
    try:
        with Spy() as spy:
            client.post("/v1/chat/completions", headers=auth,
                        json={"messages": [{"role": "user", "content": "marmalade zanzibar"}]})
            client.post("/v1/chat/completions", headers=auth,
                        json={"messages": [{"role": "user", "content": "q-secret-term"}], "stream": True})
            engine.status = 500
            client.post("/v1/chat/completions", headers=auth, json={"messages": [{"role": "user", "content": "x"}]})
            engine.status = 200
        kinds = [(e["kind"], e.get("phase")) for e in spy.events]
        check(kinds.count(("turn", "start")) == 3 and kinds.count(("turn", "end")) == 3,
              "each call is a turn on the Brain (start and end)", str(kinds))
        check(("tokens", None) in kinds and ("error", None) in kinds, "with words being written, and errors")
        check(all(e["src"] == "door" and e.get("via") == "thinktank" for e in spy.events),
              "src door, via the tool's name")
        check(not leaks(spy.events), "never the words", json.dumps(spy.events)[:200])
        check(activity.clean({"kind": "turn", "src": "desk", "via": "thinktank"}).get("via") is None,
              "only door events carry a tool's name")
        check(activity.clean({"kind": "turn", "src": "door", "via": "Bad Name!"}).get("via") is None,
              "and only a well-formed one")
    finally:
        llm.ensure_engine = real_wake


def nothing_kept(client: TestClient, engine: FakeEngine):
    key = make_key("thinktank")
    auth = {"Authorization": f"Bearer {key}"}

    def snapshot():
        out = set()
        for root in (DATA_DIR, Path(os.environ["ASSISTANT_WORKSPACE"])):
            for dirpath, _, files in os.walk(root):
                out.update(os.path.join(dirpath, f) for f in files)
        return out

    records: list[str] = []
    h = logging.Handler()
    h.emit = lambda rec: records.append(rec.getMessage())
    logging.getLogger().addHandler(h)
    level = logging.getLogger().level
    logging.getLogger().setLevel(logging.DEBUG)

    async def no_wake(_entry=None):
        return None

    real_wake, llm.ensure_engine = llm.ensure_engine, no_wake
    try:
        before = snapshot()
        client.post("/v1/chat/completions", headers=auth,
                    json={"messages": [{"role": "user", "content": "marmalade"}]})
        client.post("/v1/chat/completions", headers=auth,
                    json={"messages": [{"role": "user", "content": "zanzibar"}], "stream": True})
        engine.status = 500
        client.post("/v1/chat/completions", headers=auth, json={"messages": [{"role": "user", "content": "q-secret-term"}]})
        engine.status = 200
        new = {f for f in snapshot() - before if not f.endswith(("-wal", "-shm", "-journal"))}
        check(not new, "a door call writes nothing", ", ".join(sorted(new))[:200])
        leaked = [r for r in records if any(w in r.lower() for w in SECRET_WORDS) or "cerys-mk-" in r]
        check(not leaked, "and logs neither words nor keys", leaked[0][:120] if leaked else "")
    finally:
        llm.ensure_engine = real_wake
        logging.getLogger().removeHandler(h)
        logging.getLogger().setLevel(level)


def one_at_a_time():
    async def run():
        order: list[str] = []

        async def call(name: str, hold: float):
            async with door._turn("thinktank"):
                order.append(f"{name}+")
                peak.append(door.active())
                await asyncio.sleep(hold)
                order.append(f"{name}-")

        peak: list[int] = []
        with Spy():
            await asyncio.gather(call("a", 0.05), call("b", 0.0), call("c", 0.0))
        check(max(peak) == 1, "one call at a time on her engine", str(peak))
        check(order[:2] == ["a+", "a-"], "the others wait their turn", str(order))
        check(door.active() == 0 and door._state["waiting"] == 0, "and the gate is free afterwards")

    asyncio.run(run())


def too_many_waiting(client: TestClient):
    key = make_key("thinktank")
    door._state["waiting"] = door.MAX_WAITING
    try:
        r = client.post("/v1/chat/completions", headers={"Authorization": f"Bearer {key}"},
                        json={"messages": [{"role": "user", "content": "x"}]})
        check(r.status_code == 429, "too many calls waiting: 429", str(r.status_code))
    finally:
        door._state["waiting"] = 0


def busy_status():
    from server import app as app_module

    async def run():
        async def engine_state():
            return "awake"
        real, llm.engine_state = llm.engine_state, engine_state
        try:
            idle = await app_module._activity_status()
            with Spy():
                async with door._turn("thinktank"):
                    busy = await app_module._activity_status()
            return idle["busy"], busy["busy"]
        finally:
            llm.engine_state = real

    idle, busy = asyncio.run(run())
    check(idle is False and busy is True, "a door call shows as busy in the Brain's status line", f"{idle} {busy}")


def main():
    saved = {"key_file": llm.M.get("key_file")}
    llm.M["key_file"] = ""                     # never read the real engine key in a test
    engine = FakeEngine()
    use(engine)
    try:
        keys()
        app = door_app()
        with TestClient(app, base_url="http://127.0.0.1:8190", client=LOCAL) as client:
            gate(client)
            requests(client, engine)
            brain_feed(client, engine)
            nothing_kept(client, engine)
            too_many_waiting(client)
        one_at_a_time()
        busy_status()
    finally:
        httpx.AsyncClient = _RealAsyncClient
        llm.M.update(saved)
    failed = [n for ok, n in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
