"""Thinking and sampling across her brain, scheduled tasks, warm-up and local runner models (P0-1, P0-2, P0-3).

The model's own thinking setting (scripts/model_store.py) wins over the global default; every request carries an explicit
reasoning_effort; sampling is left to the model/engine when the caller did not ask for any; and a local runner's reasoning
is kept with its reply and sent back on the next request. Fake HTTP only: nothing loads, no model is asked:
    .venv/bin/python scripts/test_thinking.py
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

TMP = Path(tempfile.mkdtemp(prefix="assistant-thinking-"))
os.environ["ASSISTANT_DATA_DIR"] = str(TMP / "data")
os.environ["ASSISTANT_WORKSPACE"] = str(TMP / "workspace")
os.environ["XDG_STATE_HOME"] = str(TMP / "state")
os.environ["CERYS_CONFIG_DIR"] = str(TMP / "cerys")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import httpx  # noqa: E402

from server import db, llm, scheduled  # noqa: E402

results: list[bool] = []
_RealAsyncClient = httpx.AsyncClient


def check(ok: bool, name: str, detail: object = "") -> None:
    results.append(bool(ok))
    print(("PASS " if ok else "FAIL ") + name + (f"  ({str(detail)[:500]})" if not ok else ""))


class Fake:
    """A model on this computer: records every streamed or one-shot request body."""

    def __init__(self, reasoning: str = ""):
        self.bodies: list[dict] = []
        self.reasoning = reasoning

    def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        self.bodies.append(body)
        if request.url.path.endswith("/health"):
            return httpx.Response(200, json={"loaded": True, "model": body.get("model", "m")})
        if not body.get("stream"):
            message = {"role": "assistant", "content": "ok"}
            if self.reasoning:
                message["reasoning_content"] = self.reasoning
            return httpx.Response(200, json={"choices": [{"message": message}],
                                             "usage": {"prompt_tokens": 10, "completion_tokens": 2}})
        chunks = []
        if self.reasoning:
            chunks.append({"choices": [{"delta": {"reasoning_content": self.reasoning}}]})
        chunks.append({"choices": [{"delta": {"content": "ok"}}]})
        chunks.append({"choices": [], "usage": {"prompt_tokens": 10, "completion_tokens": 2}})
        sse = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, content=sse.encode(), headers={"content-type": "text/event-stream"})

    @property
    def chats(self) -> list[dict]:
        return [b for b in self.bodies if "messages" in b]

    def __enter__(self):
        self._real = llm.httpx.AsyncClient
        llm.httpx.AsyncClient = lambda *a, **k: _RealAsyncClient(*a, transport=httpx.MockTransport(self.handler), **k)
        return self

    def __exit__(self, *_a):
        llm.httpx.AsyncClient = self._real


async def _no_engine(_entry=None):
    return None


async def say(text: str) -> list[dict]:
    cid = db.new_conversation()
    return [ev async for ev in llm.chat(cid, text)]


def setting(name: str, think: str | None) -> None:
    llm.model_store.set_pref(name, think=think)


def engine_pref_and_sampling() -> None:
    name = llm.model_name()
    saved_think = llm.M.get("thinking", False)
    try:
        with patch.object(llm, "ensure_engine", _no_engine):
            # 1. A model's own setting beats the global default.
            llm.M["thinking"] = False
            setting(name, "high")
            with Fake() as fake:
                asyncio.run(say("hello"))
            body = fake.chats[0]
            check(body.get("reasoning_effort") == "high", "brain: the model's own thinking level is sent (not stale global off)", body.get("reasoning_effort"))
            check("temperature" not in body and "top_p" not in body, "brain: sampling is left to the engine/model card", {k: body.get(k) for k in ("temperature", "top_p")})

            # 2. The model's own off wins over a global on.
            llm.M["thinking"] = True
            setting(name, "off")
            with Fake() as fake:
                asyncio.run(say("hello"))
            check(fake.chats[0].get("reasoning_effort") == "none", "brain: the model's own off is sent as none", fake.chats[0].get("reasoning_effort"))

            # 3. Without its own setting: the global default, as a level.
            setting(name, None)
            llm.M["thinking"] = True
            with Fake() as fake:
                asyncio.run(say("hello"))
            check(fake.chats[0].get("reasoning_effort") == "medium", "brain: the global default is sent as a level", fake.chats[0].get("reasoning_effort"))
            llm.M["thinking"] = False
            with Fake() as fake:
                asyncio.run(say("hello"))
            check(fake.chats[0].get("reasoning_effort") == "none", "brain: global off is sent explicitly as none", fake.chats[0].get("reasoning_effort"))

            # 4. Screenshot aiming still asks for greedy, and nothing else.
            setting(name, "high")
            with Fake() as fake, patch.object(llm, "_aiming", return_value=True):
                asyncio.run(say("point at it"))
            body = fake.chats[0]
            check(body.get("temperature") == 0.0 and "top_p" not in body, "brain: aiming sends only temperature 0", {k: body.get(k) for k in ("temperature", "top_p")})

            # 5. Warm-up and scheduled tasks go through the same resolver and send no sampling recipe.
            cid = db.new_conversation()
            db.add_message(cid, "user", "hello")
            with Fake() as fake:
                asyncio.run(llm._do_warm(cid))
            body = fake.chats[0]
            check(body.get("reasoning_effort") == "high" and "temperature" not in body and "top_p" not in body,
                  "warm-up: explicit thinking, no Qwen sampling recipe", {k: body.get(k) for k in ("reasoning_effort", "temperature", "top_p")})
            with Fake() as fake:
                asyncio.run(scheduled._run_ai({"prompt": "summarize", "timeout_s": 10}))
            body = fake.chats[0]
            check(body.get("reasoning_effort") == "high" and "temperature" not in body and "top_p" not in body,
                  "scheduled task: explicit thinking, no Qwen sampling recipe", {k: body.get(k) for k in ("reasoning_effort", "temperature", "top_p")})
    finally:
        setting(name, None)
        llm.M["thinking"] = saved_think


def runner_pref_sampling_reasoning() -> None:
    saved_think = llm.M.get("thinking", False)
    entry = None
    try:
        llm.M["thinking"] = False
        entry, _gone = llm.api_models.put_local({
            "id": "api-ollama-think", "title": "think:8b", "base_url": "http://127.0.0.1:11434/v1", "model": "think:8b",
            "runner": "ollama", "ref": "think:8b", "context": 32768, "tools": True, "usage": True, "thinking": True})
        llm.api_models.set_active(entry["id"])
        setting(entry["id"], "high")
        with patch.object(llm, "ensure_engine", _no_engine):
            with Fake(reasoning="reason one") as fake:
                events = asyncio.run(say("hello"))
            body = fake.chats[0]
            check(body.get("reasoning_effort") == "high", "runner brain: its own thinking level is sent", body.get("reasoning_effort"))
            check("temperature" not in body and "top_p" not in body, "runner brain: sampling is left to the runner/model", {k: body.get(k) for k in ("temperature", "top_p", "options")})
            # The reply's reasoning is kept and sent back on the next turn.
            cid = db.new_conversation()

            async def two_turns():
                out1 = [ev async for ev in llm.chat(cid, "first")]
                out2 = [ev async for ev in llm.chat(cid, "second")]
                return out1, out2
            with Fake(reasoning="reason one") as fake:
                asyncio.run(two_turns())
            second = fake.chats[-1]
            hist = [m for m in second["messages"] if m.get("role") == "assistant"]
            check(any(m.get("reasoning_content") == "reason one" for m in hist), "runner brain: reasoning_content is kept in history and sent back", hist)
            check(second.get("reasoning_effort") == "high", "runner brain: the next request still carries its level")
            # A capable runner gets an explicit level; with its own pref off, none.
            setting(entry["id"], "off")
            with Fake() as fake:
                asyncio.run(say("hello"))
            check(fake.chats[0].get("reasoning_effort") == "none", "runner brain: its own off is none", fake.chats[0].get("reasoning_effort"))
    finally:
        setting(entry["id"] if entry else "api-ollama-think", None)
        if entry:
            llm.api_models.set_active(None)
            llm.api_models.remove(entry["id"])
        llm.M["thinking"] = saved_think


def main() -> int:
    engine_pref_and_sampling()
    runner_pref_sampling_reasoning()
    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    try:
        code = main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(code)
