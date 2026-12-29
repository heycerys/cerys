"""Her models in the phone app: her slots, what else this computer can run, and one tap to switch (adr/0035, 0049).

There is one switch, scripts/use_model.py; the REPL and Cerys Desktop run it too. This starts it in the background, one at a time, and
says how it goes. What is in a slot, new models and keys are changed in Cerys Desktop's Settings, not here.

  GET  /api/models            the slots, the other models that Strata, Ollama or llama.cpp can run here, what to do when she has none yet
                              ("start"), and the switch in progress or the last one's error
  POST /api/models/light      {name, on}: the answer to the question about light mode, which follows the test of a model that reads slowly.
  POST /api/models/use        {name}: one of the others. It is tested first; if it doesn't work, she keeps the model she has.
  POST /api/models/run        {script, args}: the /model commands of a Repl on another computer (the laptop has no engine). Only what
                              _allowed() lists; progress and the result as server-sent events. Closing it stops the script.
  POST /api/models/activate   {slot, name, agreed?}. The name is the one the owner saw: if the slot holds another model by
                              now, nothing happens. A model that runs somewhere else answers ``needs_consent`` with what
                              would leave this computer, every time, until the request says ``agreed``.
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import sys

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse

from . import door, llm
from .cerys_app_api import _body
from .security import rate_limit

log = logging.getLogger("assistant.models")
router = APIRouter(prefix="/api/models")
SCRIPT = llm.ROOT / "scripts" / "use_model.py"
ROWS = 12                                  # her three slots; without slots, every model that is ready
LIST_S, SWITCH_S = 30, 3600                # a big model's first switch copies it, which takes minutes
ANSWERING = "she is answering now; try again when she has finished"
CHANGING = "she is changing models"        # app.js holds a message that is refused with this, and sends it afterwards

_job = {"running": False, "slot": None, "title": "", "line": "", "error": "", "light": None}
_task: asyncio.Task | None = None


class SwitchError(Exception):
    """Something the owner may read. `consent`: the model runs somewhere else, and they have to agree first."""

    def __init__(self, message: str, consent: bool = False):
        super().__init__(message)
        self.consent = consent


def running() -> bool:
    return _job["running"]


async def _script(*args: str, on_line=None, timeout: float = LIST_S, script=SCRIPT) -> dict:
    """use_model.py (or model_tools.py) --json: progress on stderr, one line of JSON on stdout."""
    proc = await asyncio.create_subprocess_exec(sys.executable, str(script), "--json", *args, cwd=str(llm.ROOT),
                                                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                                                stderr=asyncio.subprocess.PIPE)

    async def progress() -> None:
        while raw := await proc.stderr.readline():
            if on_line and (line := raw.decode(errors="replace").strip()):
                on_line(line)
    try:
        out, _, _ = await asyncio.wait_for(asyncio.gather(proc.stdout.read(), progress(), proc.wait()), timeout)
    except asyncio.TimeoutError:
        raise SwitchError("it took too long and was stopped") from None
    finally:
        if proc.returncode is None:
            proc.terminate()                       # the script puts the old model back by itself
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), 120)
    try:
        data = json.loads(out.decode().strip().splitlines()[-1])
    except (ValueError, IndexError):
        data = {}
    if not data.get("ok"):
        raise SwitchError(str(data.get("error") or "the switch didn't say what went wrong")[:600], bool(data.get("consent")))
    return data


async def _slots(data: dict | None = None) -> list[dict]:
    rows = (data or await _script())["models"][:ROWS]
    return [{"slot": n, "name": str(r.get("name") or ""), "title": str(r.get("title") or r.get("name") or "Empty"),
             "status": str(r.get("status") or ""), "note": str(r.get("note") or ""), "active": r.get("current") is True,
             "size_bytes": int(r.get("size_bytes") or 0), "remote": r.get("remote") is True,
             "where": str(r.get("where") or "") if r.get("remote") is True else "", "runs_on": str(r.get("where") or "") if r.get("runner") else "Strata",
             "tools": str(r.get("tools") or "yes")} for n, r in enumerate(rows, 1)]


def _others(data: dict) -> list[dict]:
    """What a tap can use: no path, and nothing about models that need work at the computer first."""
    return [{"name": str(m.get("name") or ""), "title": str(m.get("title") or ""), "size_bytes": int(m.get("size_bytes") or 0), "note": str(m.get("note") or ""), "tested": m.get("tested") is True,
             "runs_on": " or ".join(str(r.get("title")) for r in m.get("runs_on") or [] if r.get("ok"))}
            for m in data.get("others") or [] if m.get("status") == "can_use" and m.get("name")][:40]


@router.get("", dependencies=[Depends(rate_limit("models_read", 120))])
async def models():
    job = dict(_job)                               # as it was before the list was read: a switch that ends in between is told next time
    try:
        data = await _script()
        slots, start = await _slots(data), data.get("start") or {}
        now = "" if any(s["active"] for s in slots) else str(data.get("current") or "")
        entry = llm.api_models.get(now) if now.startswith("api-") else None
        offer = start.get("offer") or {}
        return {"slots": slots, "others": _others(data), "now": entry["title"] if entry else str(now and data.get("current_title") or now), "job": job,
                "start": {"chosen": start.get("chosen") is not False, "offer": str(offer.get("name") or ""), "hint": str(start.get("hint") or "")}}
    except (SwitchError, OSError) as err:
        log.warning("the slots can't be listed (%s)", type(err).__name__)
        raise HTTPException(500, "her models can't be listed right now") from None


async def _rest() -> bool:
    """Stop a warm-up: opening the app starts one, and it would look as if she were answering."""
    task = llm._warm["task"]
    llm._warm.update(key=None)                     # the next model has read nothing yet
    if task is None or task.done():
        return False
    task.cancel()
    await asyncio.gather(task, return_exceptions=True)
    return True


async def _change(*args: str, on_line, script=SCRIPT) -> dict:
    """A script that needs her engine to itself: a warm-up is stopped first."""
    tries = 6 if await _rest() else 1              # her engine needs a moment to let go of it
    while True:
        tries -= 1
        try:
            return await _script(*args, on_line=on_line, timeout=SWITCH_S, script=script)
        except SwitchError as err:
            if not tries or "answering something right now" not in str(err):
                raise
            await asyncio.sleep(1.5)


def _light(result: object) -> dict | None:
    """The question that comes with a model which reads slowly on that computer (scripts/reading.py): whether to use light mode."""
    ask = result.get("light") if isinstance(result, dict) else None
    if not isinstance(ask, dict) or not ask.get("text") or not result.get("model"):
        return None
    return {"name": str(result["model"]), "title": str(result.get("title") or result["model"])[:200], "text": str(ask["text"])[:600]}


@router.post("/light", dependencies=[Depends(rate_limit("models_switch", 10))])
async def light(request: Request):
    """The answer to that question: {name, on}. Either way it isn't asked again; /model light and Cerys Desktop change it later."""
    data = await _body(request)
    name, on = data.get("name"), data.get("on")
    if type(on) is not bool or not isinstance(name, str) or (_job.get("light") or {}).get("name") != name:
        raise HTTPException(409, "that was answered already")
    if on:
        await asyncio.to_thread(llm.model_store.set_pref, name, light=True)
    _job["light"] = None
    return {"job": dict(_job)}


async def _switch(name: str, agreed: bool) -> None:
    def say(line: str) -> None:
        _job["line"] = line[:300]
    error, light = "", None
    try:
        light = _light(await _change(*(["--agreed"] if agreed else []), "--", name, on_line=say))
    except SwitchError as err:
        error = str(err)
    except Exception as err:  # noqa: BLE001 - the page must never wait for ever
        error = f"the switch stopped ({type(err).__name__})"
    finally:
        _job.update(running=False, line="", error=error, light=light)
        log.info("model switch from the phone: %s", "failed" if error else "done")


@router.post("/activate", dependencies=[Depends(rate_limit("models_switch", 10))])
async def activate(request: Request):
    global _task
    data = await _body(request)
    slot, name, agreed = data.get("slot"), data.get("name"), data.get("agreed") is True
    if type(slot) is not int or not 1 <= slot <= ROWS or not isinstance(name, str) or not name:
        raise HTTPException(400, "which model?")
    try:
        row = next((r for r in await _slots() if r["slot"] == slot), None)
    except (SwitchError, OSError):
        raise HTTPException(500, "her models can't be listed right now") from None
    if row is None or row["name"] != name:
        raise HTTPException(409, f"Model {slot} was changed on your computer; look again")
    if row["status"] != "ready":
        raise HTTPException(409, row["note"] or "that model isn't ready")
    # No await from here to the start: nothing can slip in between the checks and the switch.
    if running():
        raise HTTPException(409, CHANGING + " already")
    if row["active"]:
        return {"job": dict(_job)}
    if llm._active_chats > 0 or door.active() > 0:
        raise HTTPException(409, ANSWERING)
    if row["remote"] and not agreed:
        entry = llm.api_models.get(name)
        if entry is None:
            raise HTTPException(409, "that API model isn't on the list any more")
        return {"needs_consent": llm.api_models.consent(entry), "job": dict(_job)}
    _job.update(running=True, light=None, slot=slot, title=row["title"], line="", error="")
    _task = asyncio.create_task(_switch(name, agreed and row["remote"]))
    return {"job": dict(_job)}


@router.post("/use", dependencies=[Depends(rate_limit("models_switch", 10))])
async def use(request: Request):
    """A model on this computer that she never used. It can't be one that runs somewhere else: those are never in this list."""
    global _task
    name = (await _body(request)).get("name")
    if not isinstance(name, str) or not name:
        raise HTTPException(400, "which model?")
    try:
        row = next((m for m in _others(await _script()) if m["name"] == name), None)
    except (SwitchError, OSError):
        raise HTTPException(500, "her models can't be listed right now") from None
    if row is None:
        raise HTTPException(409, "that model isn't on the list any more; look again")
    if running():
        raise HTTPException(409, CHANGING + " already")
    if llm._active_chats > 0 or door.active() > 0:
        raise HTTPException(409, ANSWERING)
    _job.update(running=True, light=None, slot=None, title=row["title"], line="", error="")
    _task = asyncio.create_task(_switch(name, False))
    return {"job": dict(_job)}


# ---------- the /model commands of a Repl on another computer ----------

TOOLS = llm.ROOT / "scripts" / "model_tools.py"
MAIN_ONLY = "that can only be done on the main computer"
FAR_MODEL = "that model doesn't run on your computers. Choose it on the main computer or the phone, where you are asked first"
_tasks: set[asyncio.Task] = set()


def _allowed(script, args) -> tuple[list[str], str, bool] | None:
    """(arguments, what it does to her, whether messages wait meanwhile) for a command a Repl may send, else None. What it does: "" nothing,
    "engine" needs her engine to itself. No slots, folders, files or keys, and never --agreed: a yes is given on the main computer."""
    if not isinstance(args, list) or len(args) > 4 or not all(isinstance(a, str) and a and len(a) <= 200 and a.isprintable() for a in args):
        return None
    name = lambda a: not a.startswith("-")  # noqa: E731
    if script == "use_model":
        if args in ([], ["--slots"]):
            return args, "", False
        if args in (["--default"], ["--undo"]):
            return args, "engine", True
        if len(args) == 3 and name(args[0]) and args[1] == "--on" and args[2] in llm.api_models.RUNNERS:
            return ["--on", args[2], "--", args[0]], "engine", True
        return (["--", args[0]], "engine", True) if len(args) == 1 and name(args[0]) else None
    if script == "model_tools" and args:
        if args in (["status"], ["scores"], ["card"], ["library"], ["why"], ["load"], ["history"], ["history", "on"], ["history", "off"], ["history", "clear"]):
            return args, "", False
        if args in (["unload"], ["test"], ["test", "--slots"]):
            return args, "engine", args == ["test", "--slots"]
        if args[0] == "pref" and len(args) == 4 and name(args[1]) and args[2] in ("--think", "--context", "--light") and name(args[3]):
            return args, "", False
    return None


async def _work(script, args: list[str], alone: bool, hold: bool, events: asyncio.Queue) -> None:
    """Runs on after the Repl has gone, until the script has cleaned up: that is when messages may go through again."""
    def say(line: str) -> None:
        if hold:
            _job["line"] = line[:300]
        events.put_nowait({"line": line[:600]})
    out: dict = {"ok": False, "error": "it was stopped"}
    try:
        out = {"ok": True, **await (_change(*args, on_line=say, script=script) if alone else _script(*args, on_line=say, timeout=SWITCH_S, script=script))}
    except SwitchError as err:
        out["error"] = FAR_MODEL if err.consent else str(err)
    except Exception as err:  # noqa: BLE001 - the Repl must never wait for ever
        out["error"] = f"it stopped ({type(err).__name__})"
    finally:
        if hold:
            _job.update(running=False, line="", error="" if out["ok"] else out["error"])
        events.put_nowait({"result": out})


@router.post("/run", dependencies=[Depends(rate_limit("models_run", 60))])
async def run(request: Request):
    data = await _body(request)
    found = _allowed(data.get("script"), data.get("args"))
    if found is None:
        raise HTTPException(400, MAIN_ONLY)
    args, needs, hold = found
    if needs:
        if running():
            raise HTTPException(409, CHANGING + " already")
        if llm._active_chats > 0 or door.active() > 0:
            raise HTTPException(409, ANSWERING)
    if hold:
        _job.update(running=True, light=None, slot=None, title="another model" if data["script"] == "use_model" else "each slot in turn, for a test", line="", error="")
    events: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(_work(SCRIPT if data["script"] == "use_model" else TOOLS, args, bool(needs), hold, events))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)

    async def told():
        try:
            while True:
                try:
                    event = await asyncio.wait_for(events.get(), 15)
                except asyncio.TimeoutError:
                    yield ": still at it\n\n"
                    continue
                yield f"data: {json.dumps(event)}\n\n"
                if "result" in event:
                    return
        finally:
            if not task.done():
                task.cancel()
    return StreamingResponse(told(), media_type="text/event-stream", headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})
