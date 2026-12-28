"""Tests for her live activity feed (the Brain visualizer in Cerys Desktop) and her one shared voice.

- server/activity.py: the whitelist (kinds and tool names only, never words), watchers, bounded queues, threads.
- The chat loop reports turn/tool/tokens/pending/error with who asked (X-Cerys-Client), and never the text.
- /api/activity: auth, the status line (engine awake/asleep), desk reports (forced to src "desk"), live delivery,
  and the watcher is gone when the stream closes.
- The voice socket reports hear/stt; /api/tts reports speak; /api/stt reports stt.
- The phone's home-screen brain: at most two phone watchers (a newer one replaces the oldest), and web/brain.js is
  Cerys Desktop's brain node for node.
- One shared voice (data/voice.json, 0600): /api/voices shows it, PUT /api/voices/current sets it (known voices only),
  and a TTS request that names no voice uses it.

Runs in-process against throwaway folders (nothing sent to the network, the running brain is not touched):
    .venv/bin/python scripts/test_activity.py
"""
import asyncio
import io
import json
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="assistant-activity-"))
os.environ["ASSISTANT_DATA_DIR"] = str(TMP / "data")
os.environ["ASSISTANT_WORKSPACE"] = str(TMP / "workspace")
os.environ["XDG_STATE_HOME"] = str(TMP / "state")          # never Cerys Desktop's real state: its key, Planner or mailbox
os.environ["CERYS_CONFIG_DIR"] = str(TMP / "cerys")  # never the owner's slots, API models or their keys
os.environ.setdefault("CERYS_APP_PEER_DIR", str(TMP / "peers"))

import httpx  # noqa: E402
import numpy as np  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fastapi.testclient import TestClient  # noqa: E402

from server import activity, db, llm, tools, tts, voice  # noqa: E402
from server.config import DATA_DIR, MODELS_DIR, settings  # noqa: E402
from server.security import TOKEN  # noqa: E402

results: list[tuple[bool, str]] = []
FORBIDDEN_KEYS = {"text", "args", "summary", "query", "result", "message", "path", "url", "command", "arguments"}
SECRET_WORDS = ("marmalade", "zanzibar", "q-secret-term")


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append((ok, name))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


class Spy:
    """Records every event that passes the whitelist (what a watcher would get)."""

    def __init__(self):
        self.events: list[dict] = []
        self._real = activity.publish

    def __enter__(self):
        def spy(ev, origin=None):
            cleaned = activity.clean(ev)
            if cleaned is not None:
                self.events.append(cleaned)
            return self._real(ev)
        activity.publish = spy
        return self

    def __exit__(self, *exc):
        activity.publish = self._real

    def kinds(self):
        return [e["kind"] for e in self.events]


def leaks(events) -> list[str]:
    bad = []
    for e in events:
        if FORBIDDEN_KEYS & set(e):
            bad.append(f"key {sorted(FORBIDDEN_KEYS & set(e))}")
        blob = json.dumps(e).lower()
        bad.extend(w for w in SECRET_WORDS if w in blob)
    return bad


# ---------------------------------------------------------------- the whitelist
def whitelist():
    c = activity.clean
    check(c({"kind": "nope"}) is None, "unknown kinds are dropped")
    check(c("turn") is None and c(None) is None, "non-dict events are dropped")
    e = c({"kind": "tool", "phase": "start", "name": "web_search", "args": {"query": "zanzibar"},
           "text": "marmalade", "summary": "x", "src": "phone"})
    check(e == {"type": "activity", "kind": "tool", "phase": "start", "name": "web_search", "src": "app"},
          "a tool event keeps only its kind, phase, name and source", str(e))
    check("name" not in c({"kind": "tool", "name": "rm -rf /home"}), "a tool name that isn't a name is dropped")
    check("name" not in c({"kind": "tool", "name": "x" * 80}), "an overlong tool name is dropped")
    check(c({"kind": "tool", "phase": "done", "ok": "yes"}).get("ok") is None, "ok must be a boolean")
    check(c({"kind": "tokens", "n": 10**9})["n"] == 10_000 and c({"kind": "tokens", "n": "5"})["n"] == 1
          and c({"kind": "tokens", "n": True})["n"] == 1, "token counts are bounded integers")
    check(c({"kind": "engine", "state": "melting"}) is None and c({"kind": "engine"}) is None,
          "engine events need a known state")
    check(c({"kind": "engine", "state": "waking"})["state"] == "waking", "engine waking passes")
    check(c({"kind": "voice", "voice": "../../etc"}) is None and c({"kind": "voice", "voice": "af_heart"}) is not None,
          "voice events carry only a voice name")
    check(c({"kind": "turn", "phase": "start", "src": "cerys-desktop-voice"})["src"] == "cerys-desktop-voice"
          and c({"kind": "turn", "src": "evil"})["src"] == "app", "sources are a fixed set (unknown = app)")
    check(c({"kind": "turn", "phase": "sideways"}) == {"type": "activity", "kind": "turn", "src": "app"},
          "unknown phases are dropped")
    check(activity.source(" Cerys-Desktop-Voice ") == "cerys-desktop-voice" and activity.source(None) == "app", "source() normalises")
    # her shapes: a known form, and for "word" a short clean word; anything else is dropped
    check(c({"kind": "form", "form": "galaxy", "text": "secret"}) == {"type": "activity", "kind": "form",
          "form": "galaxy", "src": "app"}, "a form event keeps only its form")
    check(c({"kind": "form", "form": "rm -rf"}) is None and c({"kind": "form"}) is None, "unknown forms are dropped")
    check(c({"kind": "form", "form": "word", "word": "Hi there!"})["word"] == "Hi there!", "a short word passes")
    check(c({"kind": "form", "form": "word", "word": "x" * 17}) is None
          and c({"kind": "form", "form": "word", "word": "<script>"}) is None
          and c({"kind": "form", "form": "word", "word": "a_b"}) is None
          and c({"kind": "form", "form": "word"}) is None, "a long, odd or missing word drops the event")
    check("word" not in c({"kind": "form", "form": "globe", "word": "hello"}), "only 'word' carries a word")
    check(c({"kind": "form", "form": "globe", "asked": True})["asked"] is True
          and "asked" not in c({"kind": "form", "form": "globe", "asked": "yes please"}),
          "'asked' passes only as a boolean")


# ---------------------------------------------------------------- watchers
def watchers():
    async def run():
        q = activity.subscribe()
        try:
            check(activity.watching() == 1, "a watcher is counted")
            t = threading.Thread(target=activity.publish, args=({"kind": "think", "src": "desk"},))
            t.start()
            t.join()
            ev = await asyncio.wait_for(q.get(), 2)
            check(ev["kind"] == "think" and ev["src"] == "desk", "an event published from another thread arrives")
            for i in range(activity.QUEUE_MAX + 50):
                activity.publish({"kind": "tokens", "n": i + 1})
            await asyncio.sleep(0.05)
            check(q.qsize() == activity.QUEUE_MAX, "a slow watcher's queue stays bounded", str(q.qsize()))
            first = q.get_nowait()
            check(first["n"] == 51, "the oldest events are the ones dropped", str(first))
            extra = []
            try:
                for _ in range(activity.MAX_WATCHERS):
                    extra.append(activity.subscribe())
                check(False, "watchers are capped")
            except activity.TooManyWatchers:
                check(len(extra) == activity.MAX_WATCHERS - 1, "watchers are capped", str(len(extra) + 1))
            for w in extra:
                activity.unsubscribe(w)
        finally:
            activity.unsubscribe(q)
        check(activity.watching() == 0, "unsubscribe removes the watcher")
        check(activity.publish({"kind": "turn", "phase": "start"}) is True, "publishing with nobody watching is fine")
    asyncio.run(run())


# ---------------------------------------------------------------- the chat loop
class FakeModel:
    def __init__(self, policy):
        self.policy = policy

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.url.path.endswith("/health"):
            return httpx.Response(200, json={"loaded": True})
        kind, what = self.policy(body)
        if kind == "text":
            chunks = [{"choices": [{"delta": {"content": w}}]} for w in what.split(" ")]
        else:
            chunks = [{"choices": [{"delta": {"tool_calls": [{"index": i, "id": f"c{i}",
                       "function": {"name": name, "arguments": json.dumps(args)}}]}}]}
                      for i, (name, args) in enumerate(what)]
        sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})


_RealAsyncClient = httpx.AsyncClient


def use(fake: FakeModel):
    llm.httpx.AsyncClient = lambda *a, **k: _RealAsyncClient(*a, transport=httpx.MockTransport(fake.handler), **k)


def chat_loop():
    tools.REGISTRY["web_search"].handler = lambda query, category="general": f"result about {query}"

    def policy(body):
        if body.get("tools") and not any(m.get("role") == "tool" for m in body["messages"]):
            return "calls", [("web_search", {"query": "q-secret-term zanzibar"})]
        return "text", "Marmalade is made from oranges and it is lovely"
    use(FakeModel(policy))
    llm._engine["checked"] = time.monotonic()      # no engine check in this test

    async def turn(src):
        cid = db.new_conversation()
        return [ev async for ev in llm.chat(cid, "tell me about marmalade in zanzibar", src=src)]

    with Spy() as spy:
        evs = asyncio.run(turn("cerys-desktop-voice"))
    kinds = spy.kinds()
    check(any(e["type"] == "done" for e in evs), "the turn itself still runs normally")
    check(kinds[0] == "turn" and spy.events[0]["phase"] == "start" and kinds[-1] == "turn"
          and spy.events[-1]["phase"] == "end", "a turn starts and ends", str(kinds))
    tool_evs = [e for e in spy.events if e["kind"] == "tool"]
    check([(e.get("phase"), e.get("name")) for e in tool_evs] == [("start", "web_search"), ("done", "web_search")],
          "tool start and done carry the tool's name", str(tool_evs))
    check(tool_evs[-1].get("ok") is True, "a finished tool says whether it worked")
    toks = [e for e in spy.events if e["kind"] == "tokens"]
    check(toks and sum(e["n"] for e in toks) >= 5, "the words are counted", str(toks))
    check(len(toks) <= 3, "word counts are coalesced, not one event per word", str(len(toks)))
    check(all(e["src"] == "cerys-desktop-voice" for e in spy.events), "every event says who asked")
    bad = leaks(spy.events)
    check(not bad, "no words, queries or results in any event", ", ".join(bad))

    def broken(*a, **k):
        raise RuntimeError("boom zanzibar")
    real = llm._stream_round
    llm._stream_round = broken
    try:
        with Spy() as spy:
            asyncio.run(turn("app"))
    finally:
        llm._stream_round = real
    check("error" in spy.kinds() and spy.kinds()[-1] == "turn", "a failed turn reports an error and still ends",
          str(spy.kinds()))
    check(not leaks(spy.events), "the error event carries no message")

    with Spy() as spy:
        activity.chat_event({"type": "pending", "id": 7, "tool": "run_command", "summary": "rm marmalade",
                             "args": {"command": "rm -rf zanzibar"}}, "app", activity.Tokens())
    check(spy.events == [{"type": "activity", "kind": "pending", "src": "app", "name": "run_command"}],
          "a waiting card reports only the tool's name", str(spy.events))


def engine_state():
    def health(loaded=None, fail=False):
        def handler(request):
            if fail:
                raise httpx.ConnectError("down")
            return httpx.Response(200, json={"loaded": loaded})
        llm.httpx.AsyncClient = lambda *a, **k: _RealAsyncClient(*a, transport=httpx.MockTransport(handler), **k)
    health(True)
    a = asyncio.run(llm.engine_state())
    health(False)
    b = asyncio.run(llm.engine_state())
    health(fail=True)
    c = asyncio.run(llm.engine_state())
    llm.httpx.AsyncClient = _RealAsyncClient
    check((a, b, c) == ("awake", "asleep", "off"), "engine state: awake / asleep / off", str((a, b, c)))

    def handler(request):
        if request.url.path.endswith("/health"):
            return httpx.Response(200, json={"loaded": False})
        return httpx.Response(200, json={})
    llm.httpx.AsyncClient = lambda *a, **k: _RealAsyncClient(*a, transport=httpx.MockTransport(handler), **k)
    llm._engine["checked"] = 0.0
    with Spy() as spy:
        asyncio.run(llm.ensure_engine())
    llm.httpx.AsyncClient = _RealAsyncClient
    check({"type": "activity", "kind": "engine", "src": "app", "state": "waking"} in spy.events,
          "waking an unloaded engine says so", str(spy.events))


# ---------------------------------------------------------------- HTTP routes
def routes():
    from server.app import app
    import server.app as app_mod
    db.add_timing = lambda *a, **k: None
    login = settings["server"]["allowed_logins"][0]
    h = {"tailscale-user-login": login, "authorization": f"Bearer {TOKEN}"}

    async def fake_state():
        return "asleep"
    llm.engine_state = fake_state

    with TestClient(app) as client:
        check(client.get("/api/activity", headers={"tailscale-user-login": login}).status_code == 401,
              "the activity feed needs the token")
        check(client.get("/api/activity", headers={**h, "tailscale-user-login": "someone@else"}).status_code == 403,
              "the activity feed needs an allowed login")
        check(client.post("/api/activity", json={"events": [{"kind": "turn"}]},
                          headers={"tailscale-user-login": login}).status_code == 401, "desk reports need the token")

        with Spy() as spy:
            r = client.post("/api/activity", headers=h, json={"events": [
                {"kind": "turn", "phase": "start", "src": "app"},
                {"kind": "tool", "phase": "start", "name": "read_file", "args": {"path": "/home/marmalade"}},
                {"kind": "bogus"}, {"kind": "tokens", "n": 12},
            ]})
        check(r.status_code == 200 and r.json()["accepted"] == 3, "desk reports: valid events are accepted",
              f"{r.status_code} {r.text[:80]}")
        check(client.post("/api/activity", headers=h, json={"events": [{"kind": "turn"}, "zanzibar"]}).status_code
              == 422, "a desk report with a malformed event is refused whole")
        check(all(e["src"] == "desk" for e in spy.events), "a desk report is always src desk (it can't claim the phone)")
        check(not leaks(spy.events), "desk reports lose their arguments")
        check(client.post("/api/activity", headers=h, json={"events": [{"kind": "turn"}] * 65}).status_code == 422,
              "a desk report is capped at 64 events")
        check(client.post("/api/activity", headers=h, json={"events": []}).status_code == 422,
              "an empty desk report is refused")

        # live delivery over the real SSE route
        app_mod.ACTIVITY_BEAT_S = 0.3
        got: list[dict] = []
        with client.stream("GET", "/api/activity", headers=h) as r:
            check(r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream"),
                  "the feed is a server-sent event stream")
            lines = r.iter_lines()
            for line in lines:
                if line.startswith("data:"):
                    got.append(json.loads(line[5:]))
                    break
            check(got and got[0]["kind"] == "status" and got[0]["engine"] == "asleep"
                  and set(got[0]) == {"type", "kind", "engine", "busy", "voice"},
                  "it opens with a status line: engine, busy, voice", str(got[:1]))
            threading.Timer(0.05, activity.publish, args=({"kind": "tool", "phase": "start", "name": "web_search",
                                                           "src": "desk"},)).start()
            deadline = time.monotonic() + 5
            for line in lines:
                if line.startswith("data:"):
                    ev = json.loads(line[5:])
                    got.append(ev)
                    if ev["kind"] == "tool" or time.monotonic() > deadline:
                        break
            check(any(e["kind"] == "tool" and e.get("name") == "web_search" for e in got),
                  "a published event reaches the watcher live")
            beats = 0
            deadline = time.monotonic() + 3
            for line in lines:
                if line.startswith("data:") and json.loads(line[5:])["kind"] == "status":
                    beats += 1
                    break
                if time.monotonic() > deadline:
                    break
            check(beats == 1, "a status line repeats every few seconds")
        time.sleep(0.6)
        check(activity.watching() == 0, "closing the stream removes the watcher", str(activity.watching()))

        if not (MODELS_DIR / "kokoro-v1.0.onnx").exists():
            print("skip her voice: the voice model isn't here (scripts/setup_server.sh gets it)")
            return

        # sources on the voice routes
        with Spy() as spy:
            r = client.post("/api/tts", headers={**h, "x-cerys-client": "cerys-desktop-voice"},
                            json={"text": "Hello there.", "format": "wav"})
        check(r.status_code == 200 and {"type": "activity", "kind": "speak", "src": "cerys-desktop-voice"} in spy.events,
              "/api/tts reports speak with its source", str(spy.events))
        buf = io.BytesIO()
        with wave.open(buf, "wb") as w:
            w.setnchannels(1)
            w.setsampwidth(2)
            w.setframerate(16000)
            w.writeframes((np.zeros(8000)).astype("<i2").tobytes())
        with Spy() as spy:
            client.post("/api/stt", headers=h, files={"audio": ("a.wav", buf.getvalue(), "audio/wav")})
        check([e.get("phase") for e in spy.events if e["kind"] == "stt"] == ["start", "done"],
              "/api/stt reports start and done", str(spy.events))

        # one shared voice
        j = client.get("/api/voices", headers=h).json()
        default = settings["tts"]["voice"]
        check(j["current"] == default and j["chosen"] is False, "no choice yet: her voice is the default", str(j)[:120])
        others = [v for v in j["voices"] if v != default]
        pick = others[0]
        with Spy() as spy:
            r = client.put("/api/voices/current", headers=h, json={"voice": pick})
        check(r.status_code == 200 and r.json()["current"] == pick, "PUT /api/voices/current sets her voice")
        check({"type": "activity", "kind": "voice", "src": "app", "voice": pick} in spy.events,
              "a voice change is announced to watchers (Cerys Desktop's dropdown follows the phone)")
        p = DATA_DIR / "voice.json"
        check(p.exists() and stat.S_IMODE(p.stat().st_mode) == 0o600, "the choice is stored owner-only (0600)")
        j = client.get("/api/voices", headers=h).json()
        check(j["current"] == pick and j["chosen"] is True, "/api/voices shows the shared choice")
        check(client.put("/api/voices/current", headers=h, json={"voice": "zz_nobody"}).status_code == 400
              and client.put("/api/voices/current", headers=h, json={"voice": "../../etc/passwd"}).status_code == 400,
              "only voices she has can be chosen")
        check(tts.current_voice() == pick, "a refused choice leaves the voice as it was")
        used = []
        real = tts._kokoro_parts
        tts._kokoro_parts = lambda text, v, speed, vol: (used.append(v), real(text, v, speed, vol))[1]
        try:
            client.post("/api/tts", headers=h, json={"text": "Testing.", "format": "wav"})
            client.post("/api/tts", headers=h, json={"text": "Testing.", "format": "wav", "voice": default})
        finally:
            tts._kokoro_parts = real
        check(used == [pick, default], "a request without a voice uses the shared one; a named voice still wins",
              str(used))
        p.write_text("{not json", encoding="utf-8")
        check(tts.current_voice() == default, "a broken choice file falls back to the default voice")


# ---------------------------------------------------------------- the voice socket
def voice_socket():
    from server.app import app
    if not (MODELS_DIR / "kokoro-v1.0.onnx").exists():
        print("skip the voice socket: the voice model isn't here (scripts/setup_server.sh gets it)")
        return
    voice._connects.clear()
    login = settings["server"]["allowed_logins"][0]

    def speech(text):
        wav, _ = tts.synthesize(text, "af_heart", 1.0)
        with wave.open(io.BytesIO(wav)) as w:
            sr = w.getframerate()
            pcm = np.frombuffer(w.readframes(w.getnframes()), dtype="<i2").astype(np.float32) / 32768
        t = np.arange(int(len(pcm) * 16000 / sr)) / 16000
        return np.interp(t, np.arange(len(pcm)) / sr, pcm).astype(np.float32)

    audio = np.concatenate([np.zeros(8000, np.float32), speech("What is the weather like today?"),
                            np.zeros(32000, np.float32)])
    pcm = (np.clip(audio, -1, 1) * 32767).astype("<i2")
    with TestClient(app, base_url="https://workstation.example:8443") as client, Spy() as spy:
        with client.websocket_connect("/api/voice", headers={"tailscale-user-login": login,
                                                             "x-cerys-client": "cerys-desktop-voice"}) as ws:
            ws.send_json({"type": "auth", "token": TOKEN})
            check(ws.receive_json()["type"] == "ready", "voice socket ready")
            ws.send_json({"type": "resume"})
            for i in range(0, len(pcm), 1600):
                ws.send_bytes(pcm[i:i + 1600].tobytes())
            seen = []
            while True:
                m = ws.receive_json()
                seen.append(m["type"])
                if m["type"] in ("transcript", "ignored"):
                    break
    kinds = [(e["kind"], e.get("phase")) for e in spy.events]
    check(("hear", None) in kinds and ("stt", "start") in kinds and ("stt", "done") in kinds,
          "the voice socket reports hearing and transcribing", str(kinds))
    check(all(e["src"] == "cerys-desktop-voice" for e in spy.events), "with the source from X-Cerys-Client")
    check(not leaks(spy.events) and "weather" not in json.dumps(spy.events), "and never the words")


def shape_tool():
    """The `shape` tool (her form in Cerys Desktop's Brain): validates, publishes one whitelisted event, stores nothing."""
    tool = tools.REGISTRY.get("shape")
    check(tool is not None and not tool.confirmable(), "the shape tool is registered and needs no tap")
    check(set(tool.parameters["properties"]["form"]["enum"]) == set(activity.FORMS), "its forms are the whitelist")
    with Spy() as spy:
        out = tool.handler(form="helix")
        check(spy.events[-1:] == [{"type": "activity", "kind": "form", "form": "helix", "asked": False, "src": "app"}],
              "shape publishes one form event", str(spy.events[-1:]))
        tool.handler(form="galaxy", asked=True)
        tool.handler(form="heart", asked="true")
        check([e.get("asked") for e in spy.events[-2:]] == [True, True], "asked (true or 'true') marks their request")
        check("nobody" in out.lower(), "with nobody watching she is told nobody saw it")
        tool.handler(form="word", word="  hey  you ")
        check(spy.events[-1].get("word") == "hey you", "a word is tidied before it is shown")
    for bad in ({"form": "tesseract"}, {"form": "word"}, {"form": "word", "word": "x" * 30}):
        try:
            tool.handler(**bad)
            check(False, f"shape refuses {bad}")
        except tools.ToolError:
            check(True, f"shape refuses {bad}")
    desk_app = Path(__file__).resolve().parents[2] / "apps" / "cockpit" / "ui" / "src" / "lib" / "brain" / "forms.js"
    if desk_app.exists():
        import re as _re
        ids = _re.findall(r'\{ id: "([a-z]+)", label: "[^"]*", family:', desk_app.read_text())
        check(tuple(ids) == activity.FORMS, "the brain's forms match Cerys Desktop's Brain list", str(ids))
    prompt = (Path(__file__).resolve().parent.parent / "config" / "system_prompt.md").read_text()
    check("shape" in prompt and "asked=true" in prompt and "never just say you did" in prompt,
          "her prompt's tool list tells her to call shape when asked (the voice fix)")
    check("asked" in tool.parameters["properties"] and tool.parameters["properties"]["asked"]["type"] == "boolean",
          "the tool takes asked as a boolean")
    desk = Path(__file__).resolve().parent.parent / "desk" / "brain_link.py"
    check(str(activity.FORMS) in desk.read_text().replace("\n", " ").replace("  ", " ") or
          all(f'"{f}"' in desk.read_text() for f in activity.FORMS), "the desk knows the same forms")


def asked_shape():
    """A plain ask ("turn into a galaxy") is done before she answers, even when her model wouldn't call the tool
    (the voice fix), and kept as her call and its result. Anything vaguer is left to her."""
    from server.tools import shape
    cases = {
        "Turn into a galaxy.": "galaxy", "Hey Cerys, can you turn into a heart for me?": "heart",
        "Okay now become a DNA helix": "helix", "Show me the ocean.": "ocean", "Go back to your brain.": "brain",
        "Change back.": "brain", "That's so cool. Now turn into a heart.": "heart", "Turn into a black hole": "wormhole",
        "Cerys, turn yourself into a planet": "globe", "Spell hello.": "word:hello",
        "Can you spell Rock & Roll for me?": "word:Rock & Roll", "Become my drawing": "sketch",
        "Never mind, go back to normal": "brain", "Could you switch your form to the lattice cube?": "lattice",
        "Turn into a galaxy, please, Cerys.": "galaxy",
        "Why did you turn into a galaxy?": None, "Don't turn into a galaxy.": None, "You turned into a heart.": None,
        "Show me what the ocean looks like": None, "Be quiet.": None, "Can you show me the weather?": None,
        "What can you turn into?": None, "Show me the stars tonight": None, "Spell it": None,
        "How do you spell necessary?": None, "Spell supercalifragilisticexpialidocious": None,
        "Tell me about galaxies": None, "Go back": None, "What if you became a heart": None, "": None,
    }
    wrong = []
    for text, want in cases.items():
        got = shape.asked_for(text)
        got = None if got is None else (got["form"] if got["form"] != "word" else "word:" + got["word"])
        if got != want:
            wrong.append(f"{text!r}: {got} (want {want})")
    check(not wrong, f"plain asks are read, everything else is left to her ({len(cases)} phrases)", "; ".join(wrong))
    check(all(shape.asked_for(t) is None or shape.asked_for(t)["asked"] is True for t in cases), "an ask is asked=true")
    check(set(shape.ALIASES) == set(activity.FORMS) - {"word"}, "every form but word has names they might say")

    seen = []

    def stubborn(body):                     # her model at its worst: never calls the tool, claims anyway
        seen.append(body["messages"])
        return "text", "Galaxy coming up"
    use(FakeModel(stubborn))
    llm._engine["checked"] = time.monotonic()

    async def turn(text):
        cid = db.new_conversation()
        return cid, [ev async for ev in llm.chat(cid, text, src="cerys-desktop-voice")]

    with Spy() as spy:
        cid, evs = asyncio.run(turn("Hey Cerys, turn into a galaxy"))
    forms = [e for e in spy.events if e["kind"] == "form"]
    check(forms == [{"type": "activity", "kind": "form", "form": "galaxy", "asked": True, "src": "app"}],
          "the ask changes her shape even though her model called nothing", str(forms))
    check([(e["type"], e.get("phase"), e.get("name")) for e in evs if e["type"] == "tool"] ==
          [("tool", "start", "shape"), ("tool", "done", "shape")], "the turn shows the shape tool running")
    rows = db.get_messages(cid)
    check([r["role"] for r in rows] == ["user", "assistant", "tool", "assistant"] and
          json.loads(json.dumps(rows[1]["tool_calls"]))[0]["function"]["name"] == "shape" and
          rows[1]["tool_calls"][0]["id"] == rows[2]["tool_call_id"],
          "it is kept as her own call and its result, before her answer", str([r["role"] for r in rows]))
    last = seen[-1][-2:]
    check(last[0].get("tool_calls") and last[1]["role"] == "tool" and "galaxy" in last[1]["content"]
          and llm.ASKED_NOTE in last[1]["content"], "her model answers knowing it was done", str(last)[:200])

    seen.clear()
    with Spy() as spy:
        cid, _ = asyncio.run(turn("Why did you turn into a galaxy earlier?"))
    check(not [e for e in spy.events if e["kind"] == "form"] and
          [r["role"] for r in db.get_messages(cid)] == ["user", "assistant"], "a question about it changes nothing")


# ---------------------------------------------------------------- the phone's home-screen brain
def phone_watchers():
    """The phone's brain watches the same feed as Cerys Desktop's: at most PHONE_WATCHERS at a time, a newer one replaces the
    oldest (its stream is told to end), so a phone that slept with its stream open never blocks Cerys Desktop's Brain."""
    async def run():
        desk_app = activity.subscribe("cerys-desktop")
        p1 = activity.subscribe("phone")
        p2 = activity.subscribe("phone")
        try:
            check(activity.watching() == 3, "Cerys Desktop's Brain and two phone brains watch together", str(activity.watching()))
            p3 = activity.subscribe("phone")
            await asyncio.sleep(0.02)
            check(activity.watching() == 3, "a third phone watcher replaces the oldest", str(activity.watching()))
            check(p1.qsize() == 1 and p1.get_nowait() is activity.CLOSED, "the replaced phone stream is told to end")
            activity.publish({"kind": "think", "src": "desk"})
            await asyncio.sleep(0.02)
            got = [q.get_nowait()["kind"] if q.qsize() else None for q in (desk_app, p2, p3)]
            check(got == ["think"] * 3 and p1.empty(), "events reach Cerys Desktop and the phones, not the replaced one", str(got))
            other = activity.subscribe()
            p4 = activity.subscribe("phone")             # the cap is full: a phone still gets in by replacing its own
            await asyncio.sleep(0.02)
            check(activity.watching() == activity.MAX_WATCHERS and p2.get_nowait() is activity.CLOSED,
                  "with the feed full, a new phone stream replaces the phone's oldest, never someone else's")
            try:
                activity.subscribe()
                check(False, "the feed stays capped for everyone else")
            except activity.TooManyWatchers:
                check(True, "the feed stays capped for everyone else")
            for q in (other, p3, p4):
                activity.unsubscribe(q)
        finally:
            for q in (desk_app, p1, p2):
                activity.unsubscribe(q)
        check(activity.watching() == 0, "every watcher is gone afterwards", str(activity.watching()))
    asyncio.run(run())

    # the route hands the client's name to the feed (only "phone" means anything)
    from server import app as app_mod
    seen = []
    real = activity.subscribe
    activity.subscribe = lambda owner="": (seen.append(owner), real(owner))[1]
    try:
        client = TestClient(app_mod.app)
        h = {"Authorization": f"Bearer {TOKEN}", "tailscale-user-login": settings["server"]["allowed_logins"][0],
             "x-cerys-client": "phone"}
        with client.stream("GET", "/api/activity", headers=h) as r:
            for line in r.iter_lines():
                if line.startswith("data:"):
                    break
        check(r.status_code == 200 and seen == ["phone"], "GET /api/activity passes X-Cerys-Client to the feed",
              str(seen))
    finally:
        activity.subscribe = real
    time.sleep(0.3)
    check(activity.watching() == 0, "the phone's stream is gone when it closes", str(activity.watching()))


PHONE_BRAIN_JS = r"""
const fs = require('fs'); const vm = require('vm'); const { pathToFileURL } = require('url');
const [phone, desk_app] = [process.argv[1], process.argv[2]];
const ctx = { window: {} };
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(phone, 'utf8'), ctx);
const p = ctx.window.CerysBrain.buildBrain();
const eq = (a, b) => a.length === b.length && Array.prototype.every.call(a, (v, i) => v === b[i]);
import(pathToFileURL(desk_app).href).then((m) => {
  const a = m.buildBrain();
  console.log(JSON.stringify({ count: [a.count, p.count], positions: eq(a.positions, p.positions),
    lines: eq(a.lines, p.lines), regions: eq(a.region, p.region), sizes: eq(a.size, p.size),
    phases: eq(a.phase, p.phase) }));
});
"""


def phone_brain():
    """web/brain.js is Cerys Desktop's brain node for node (same nodes, threads, regions), and keeps and sends nothing; the
    phone watches the feed only while her brain is on screen."""
    import re
    import subprocess
    root = Path(__file__).resolve().parent.parent
    src = (root / "web/brain.js").read_text()
    check(not re.search(r"localStorage|sessionStorage|indexedDB|fetch\(|XMLHttpRequest|WebSocket|sendBeacon", src),
          "the phone's brain stores nothing and sends nothing")
    app_js = (root / "web/app.js").read_text()
    check("'X-Cerys-Client': 'phone'" in app_js
          and "function feedWanted() { return S.view === 'brain' && !document.hidden && !!S.token; }" in app_js,
          "the phone watches the feed only while her brain is on screen and the app is in front")
    check("ev.kind !== 'form'" in app_js, "the phone's brain stays a brain (no shapes)")
    desk_app = Path(__file__).resolve().parents[2] / "apps/cockpit/ui/src/lib/brain/geometry.js"
    if not shutil.which("node") or not desk_app.exists():
        print("skip: node or Cerys Desktop's geometry.js missing (the same-brain check)")
        return
    r = subprocess.run(["node", "-e", PHONE_BRAIN_JS, str(root / "web/brain.js"), str(desk_app)],
                       capture_output=True, text=True, timeout=60)
    got = json.loads(r.stdout or "{}")
    check(got.get("count", [0, 1])[0] == got.get("count", [0, 1])[1] and all(
        got.get(k) for k in ("positions", "lines", "regions", "sizes", "phases")),
        "the phone's brain is Cerys Desktop's brain, node for node", str(got) or r.stderr[-300:])


def main():
    whitelist()
    shape_tool()
    asked_shape()
    watchers()
    chat_loop()
    engine_state()
    routes()
    voice_socket()
    phone_watchers()
    phone_brain()
    failed = [n for ok, n in results if not ok]
    print(f"\n{len(results) - len(failed)}/{len(results)} passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
