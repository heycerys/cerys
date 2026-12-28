"""Cerys Desktop's pages in the phone app: routes under /api/cerys-desktop.

These show the owner their own data. They never go through a model, and nothing they return is logged or kept here. The app's
two checks (security.py: the Tailscale login and the token) come before every one of them.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import time
from datetime import date, datetime, timedelta
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.concurrency import run_in_threadpool

from . import cerys_app_link, db, llm
from .config import ROOT
from .cerys_app_unlock import UnlockError, phone
from .security import rate_limit

log = logging.getLogger("assistant.cerys-desktop")
router = APIRouter(prefix="/api/cerys-desktop")
MAX_BODY = 8192


async def _body(request: Request, limit: int = MAX_BODY) -> dict:
    """The JSON body. Read by hand: the framework's own error for a wrong field repeats what was sent, a password too."""
    raw = b""
    async for chunk in request.stream():
        raw += chunk
        if len(raw) > limit:
            raise HTTPException(413, "that is too long")
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError):
        data = None
    if not isinstance(data, dict):
        raise HTTPException(400, "that request makes no sense")
    return data


@router.get("/state")
def state():
    return phone.state()


@router.post("/unlock", dependencies=[Depends(rate_limit("cerys_app_unlock", 10))])
async def unlock(request: Request):
    data = await _body(request)
    try:
        return await run_in_threadpool(phone.unlock, data.get("password"))
    except UnlockError as err:                 # never 401: to the app that means a wrong token
        text = f"{err}; try again in {err.wait} s" if err.wait else str(err)
        raise HTTPException(429 if err.wait else 403, text) from None


@router.post("/lock")
def lock():
    phone.lock()
    return phone.state()


# ---------- the Planner ----------
# What the owner typed is always in the body, never in the address: addresses end up in the access log.

MAX_ITEM = 4_000_000                       # the store's biggest note is 512 KB; this leaves room for how JSON writes it
READ, WRITE = [Depends(rate_limit("cerys_app_read", 120))], [Depends(rate_limit("cerys_app_write", 60))]


async def _planner(work):
    """Run `work(store)` in a thread. Errors keep the store's own words, unless they name a place on the computer."""
    def run():
        try:
            planner = cerys_app_link.shared("planner")
        except ImportError:
            raise HTTPException(503, "Cerys Desktop isn't installed on your computer") from None
        try:
            return work(planner.PlannerStore(key=phone.key))
        except planner.PlannerLocked:
            raise HTTPException(423, "the Planner is locked") from None
        except planner.PlannerConflict as err:
            raise HTTPException(409, str(err)) from None
        except (ValueError, OSError) as err:
            text = str(err)
            raise HTTPException(400, "the Planner on your computer can't do that right now" if "/" in text or isinstance(err, OSError)
                                else text) from None
    return await run_in_threadpool(run)


def _confirmed(data: dict) -> None:
    if data.get("confirm") is not True:
        raise HTTPException(400, "deleting needs a confirmation")


@router.post("/planner/events", dependencies=READ)
async def events(request: Request):
    data = await _body(request)
    found = await _planner(lambda store: store.events(data.get("start"), data.get("end")))
    return {"events": found["events"], "unreadable": len(found["problems"]), "truncated": found["truncated"]}


@router.post("/planner/event", dependencies=READ)
async def event(request: Request):
    data = await _body(request)
    return {"event": await _planner(lambda store: store.event(data.get("id")))}


@router.post("/planner/event/save", dependencies=WRITE)
async def event_save(request: Request):
    data = await _body(request, MAX_ITEM)
    # `updated` is what this phone last saw. Missing counts as "never saw it", so nothing is overwritten unseen.
    return {"event": await _planner(lambda store: store.save_event(data.get("event"), data.get("id") or "",
                                                                   updated=data.get("updated") or ""))}


@router.post("/planner/event/skip", dependencies=WRITE)
async def event_skip(request: Request):
    data = await _body(request)
    return await _planner(lambda store: store.skip_event(data.get("id"), data.get("day"), updated=data.get("updated") or ""))


@router.post("/planner/event/delete", dependencies=WRITE)
async def event_delete(request: Request):
    data = await _body(request)
    _confirmed(data)
    return await _planner(lambda store: store.delete_event(data.get("id"), updated=data.get("updated") or ""))


@router.post("/planner/notes", dependencies=READ)
async def notes(request: Request):
    data = await _body(request)
    found = await _planner(lambda store: store.notes(data.get("query")))
    return {"notes": found["notes"], "unreadable": len(found["problems"])}


@router.post("/planner/note", dependencies=READ)
async def note(request: Request):
    data = await _body(request)
    return {"note": await _planner(lambda store: store.note(data.get("id")))}


@router.post("/planner/note/save", dependencies=WRITE)
async def note_save(request: Request):
    data = await _body(request, MAX_ITEM)
    return {"note": await _planner(lambda store: store.save_note(
        data.get("id") or "", title=data.get("title"), body=data.get("body"), tags=data.get("tags"),
        pinned=data.get("pinned"), rev=data.get("rev")))}


@router.post("/planner/note/delete", dependencies=WRITE)
async def note_delete(request: Request):
    data = await _body(request)
    _confirmed(data)
    return await _planner(lambda store: store.delete_note(data.get("id"), rev=data.get("rev") or ""))


# ---------- the Overview ----------
# Each part stands alone: one that fails says "unknown" and never hides the others. States and counts only, no targets.

STALE_S = 70                               # the cockpit writes running.json every 20 s (Cerys Desktop apps/cockpit/running.py)
_gpu = {"at": -1e9, "value": None}


async def _gpu_memory() -> dict | None:
    """Used and total memory of the graphics card in bytes, at most every 10 seconds; None without an NVIDIA card."""
    if time.monotonic() - _gpu["at"] < 10:
        return _gpu["value"]
    value = None
    try:
        proc = await asyncio.create_subprocess_exec(
            "nvidia-smi", "--query-gpu=memory.used,memory.total", "--format=csv,noheader,nounits",
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), 5)
            used, total = (int(x) * 2**20 for x in out.decode().splitlines()[0].split(","))
            value = {"used": used, "total": total}
        finally:
            if proc.returncode is None:
                proc.kill()
    except (OSError, ValueError, IndexError, asyncio.TimeoutError):
        pass
    _gpu.update(at=time.monotonic(), value=value)
    return value


async def _model() -> dict:
    status = await llm.model_status()
    return {"name": str(status.get("name") or llm.model_name()), "leaves": str(status.get("leaves") or ""),
            "state": "ready" if status.get("loaded") else "off" if status.get("error") else "asleep"}


def _next_events() -> dict:
    today = date.today()
    planner = cerys_app_link.shared("planner")
    try:
        found = planner.PlannerStore(key=phone.peek)
        rows = found.events(today.isoformat(), (today + timedelta(days=14)).isoformat())["events"]
    except planner.PlannerLocked:
        return {"locked": True, "events": []}
    now = datetime.now().isoformat(timespec="minutes")
    ahead = [e for e in rows if e["all_day"] and e["end"] >= now[:10] or not e["all_day"] and e["end"] > now]
    return {"locked": False, "events": [{k: e[k] for k in ("title", "start", "end", "all_day", "color")} for e in ahead[:4]]}


def _held(file: str) -> dict | None:
    """What a think-tank lock file says is running. It is read, never locked: a lock taken here for a moment could make a
    start fail."""
    root = Path(os.environ.get("CERYS_APP_THINKTANK_ROOT") or ROOT.parent / "think-tank").expanduser()
    root = Path(os.environ.get("THINKTANK_DATA_DIR") or root / "data")
    try:
        held = json.loads((root / file).read_text(encoding="utf-8")[:4096])
        os.kill(int(held["pid"]), 0)               # emptied at the end of a run; a crash leaves the text, but no process
    except (OSError, ValueError, KeyError, TypeError):
        return None                                # not allowed to ask: the number is somebody else's process by now
    return held


def _think_tank() -> list[dict]:
    return [{"kind": kind, "state": "running", "started_at": str(held.get("started_at") or "")[:40]}
            for file, kind in (("run.lock", "thinktank"), ("council.lock", "council")) if (held := _held(file))]


def _cockpit() -> list[dict]:
    """What the cockpit's add-ons run, from what it says about itself. No file: it is closed, and nothing of it runs."""
    try:
        data = json.loads((cerys_app_link.shared("state_crypto").runtime_root() / "running.json").read_text(encoding="utf-8")[:65536])
    except FileNotFoundError:
        return []
    fresh = 0 <= time.time() - float(data["at"]) < STALE_S
    label = {a["name"]: a["label"] for a in cerys_app_link.addons()}
    return [{"kind": r["kind"], "name": label[r["kind"]], "state": r["state"] if fresh and r.get("state") in ("running", "paused", "stopping") else "unknown",
             "progress": r["progress"] if fresh and type(r.get("progress")) is int else None,
             "started_at": str(r.get("started_at") or "")[:40]} for r in data["running"] if r.get("kind") in label]


def _jobs() -> list[dict]:
    return [{"kind": "job", "state": "running", "name": f"{j['project'] or 'a project'}, {j['agent'] or 'agent'}"[:80],
             "started_at": datetime.fromtimestamp(j["started"] or j["created"]).astimezone().isoformat(timespec="seconds")}
            for j in db.running_jobs()]


def _disk() -> dict:
    use = shutil.disk_usage(Path.home())
    return {"free": use.free, "total": use.total}


def _sent_today() -> dict:
    """How many times something left this computer today (Cerys Desktop's network log). No places here: the log itself has them."""
    egress, crypto = cerys_app_link.shared("egress"), cerys_app_link.shared("state_crypto")
    if crypto.key_path().exists() and crypto.load_runtime_key() is None:
        return {"locked": True, "count": 0}
    today = date.today()
    rows = egress.read_events(days=2, limit=5000)      # the log's days are in UTC, the owner's are not
    return {"locked": False, "count": sum(datetime.fromisoformat(r["ts"].replace("Z", "+00:00")).astimezone().date() == today
                                          for r in rows)}


@router.get("/overview", dependencies=READ)
async def overview():
    async def part(name: str, work):
        try:
            return await (work() if asyncio.iscoroutinefunction(work) else run_in_threadpool(work))
        except Exception as err:  # noqa: BLE001 - see above
            log.info("overview: %s is unknown (%s)", name, type(err).__name__)
            return None
    names = {"model": _model, "next": _next_events, "thinktank": _think_tank, "cockpit": _cockpit, "jobs": _jobs, "disk": _disk,
             "gpu": _gpu_memory, "sent": _sent_today}
    got = dict(zip(names, await asyncio.gather(*(part(n, w) for n, w in names.items()))))
    running = [r for n in ("jobs", "thinktank", "cockpit") for r in got[n] or []]
    return {"model": got["model"], "next": got["next"], "running": running,
            "running_unknown": any(got[n] is None for n in ("jobs", "thinktank", "cockpit")),
            "computer": {"disk": got["disk"], "gpu": got["gpu"], "sent": got["sent"]}}


# ---------- Activity: the Think Tank, and what Cerys Desktop's add-ons found ----------
# Reading only, through the cockpit's own readers. Every field that leaves here is named here, so a new one in a reader stays
# home until somebody decides otherwise. No links, credentials, targets, tool output or file names.

LOCKED = "Cerys Desktop is locked"
_tank_data: dict = {}


def _need_open(used: bool = False) -> None:
    """The desktop shows these pages only after its login, so a locked Cerys Desktop closes them here too."""
    if used:
        phone.key()                                # the owner tapped something; the page's own refresh doesn't count
    state = phone.state()
    if not state["app"]:
        raise HTTPException(503, "Cerys Desktop isn't installed on your computer")
    if state["encryption"] == "locked":
        raise HTTPException(423, LOCKED)


def _line(value: object, cap: int = 600) -> str:
    return " ".join("".join(c if c.isprintable() else " " for c in str(value or "")).split())[:cap]


def _number(value: object) -> float | None:
    return value if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def _tank():
    """The think-tank's reader; kept, because it loads the think-tank's own modules."""
    module = cerys_app_link.cockpit("thinktank_control")
    root = module.thinktank_root()
    if _tank_data.get("root") != root:
        _tank_data.update(root=root, data=module.ThinkTankData(root))
    return module, _tank_data["data"]


def _run_row(run: dict, module) -> dict:
    status, held = _line(run.get("status"), 24), _held("run.lock")
    if status == "running" and (held or {}).get("run_id") != run.get("id"):
        status = "stopped"                         # its process is gone: it never wrote its end
    s = run.get("summary") or {}
    stage = next((x["label"] for x in module.STAGES if x["key"] == run.get("stage")), "")
    return {"id": _line(run.get("id"), 64), "industry": _line(run.get("industry"), 100), "status": status,
            "stage": stage if status == "running" else "", "progress": _number(run.get("progress")) if status == "running" else None,
            "started_at": _line(run.get("started_at"), 40), "predictions": _number(s.get("predictions")),
            "kept": _number(s.get("survivors")), "cut": _number(s.get("cut")),
            "top": [{"title": _line(t.get("title"), 200), "score": _number(t.get("score"))} for t in (s.get("top_ideas") or [])[:3]]}


def _council_row(row: dict, module) -> dict:
    status, held = _line(row.get("status"), 24), _held("council.lock")
    if status == "running" and (held or {}).get("run_id") != row.get("id"):
        status = "stopped"
    v = module._verdict(row.get("verdict_detail")) or {}
    point = lambda p: _line((p or {}).get("point"), 400)  # noqa: E731
    return {"id": _line(row.get("id"), 40), "about": _line(row.get("idea_title") or row.get("motion"), 300), "status": status,
            "started_at": _line(row.get("started_at"), 40), "verdict": _line(v.get("label") or v.get("verdict"), 40),
            "headline": _line(v.get("headline"), 240), "reasoning": _line(v.get("reasoning"), 900),
            "changes": [_line(c, 240) for c in v.get("changes") or []], "for": point(v.get("strongest_for")),
            "against": point(v.get("strongest_against")), "pragmatist": _line(v.get("pragmatist"), 300)}


def _tank_part() -> dict:
    module, data = _tank()
    try:
        data.mods()
    except ValueError:
        return {"there": False, "runs": [], "councils": []}
    return {"there": True, "runs": [_run_row(r, module) for r in data.runs(12)],
            "councils": [_council_row(c, module) for c in data.councils(8)]}


def _tank_run(run_id: str) -> dict | None:
    module, data = _tank()
    run = data.run(run_id)
    if run is None:
        return None
    ideas = [{"title": _line(i.get("title"), 200), "status": _line(i.get("status"), 24), "rank": _number(i.get("rank")),
              "score": _number(i.get("total_score")),
              "scores": {k: _number((i.get("scores") or {}).get(k)) for k in module.SCORE_KEYS if k in (i.get("scores") or {})},
              **{k: _line(i.get(k), 1500) for k in ("problem", "who_has_it", "solution", "software_angle", "why_now", "rationale")},
              "critic": _line((i.get("critic") or {}).get("notes"), 1000),
              "problems": [_line(x, 300) for x in ((i.get("critic") or {}).get("failure_reasons") or [])[:8]]}
             for i in (run.get("ideas") or [])[:60]]
    predictions = [{**{k: _line(p.get(k), 1000) for k in ("what_breaks", "who_it_hits", "horizon", "check_back_date", "outcome", "reasoning")},
                    "confidence": _number(p.get("confidence"))} for p in (run.get("predictions") or [])[:60]]
    return {**_run_row(run, module), "error": _line(run.get("error"), 300), "notes": [_line(n, 300) for n in (run.get("notes") or [])[:10]],
            "ideas": ideas, "all_predictions": predictions}


def _day(stamp: object) -> str:
    try:
        d = datetime.fromisoformat(str(stamp).replace("Z", "+00:00")).astimezone()
    except ValueError:
        return ""
    return f"{d:%b} {d.day}, {d.hour % 12 or 12}:{d:%M} {'AM' if d.hour < 12 else 'PM'}"


def _addon_part(row: dict) -> dict | None:
    """One add-on's page, as it wants it drawn (its phone.py): ["note" | "head", text], ["row", name, number], ["item", title, [[line, red?], ...]].
    What may leave the computer is decided there. None: it has no page."""
    module = cerys_app_link.addon(row["name"], "phone")
    if module is None:
        return None
    part = {"name": row["name"], "label": row["label"], "doing": "", "blocks": None}
    try:
        part.update(doing=_line(module.DOING, 80), blocks=module.activity(_line, _day)[:200])
    except Exception as err:  # noqa: BLE001 - one part never hides the others, and its text can name folders
        log.info("activity: %s is unknown (%s)", row["name"], type(err).__name__)
    return part


def _addon_parts() -> list[dict]:
    parts = []
    for row in cerys_app_link.addons():
        try:
            parts.append(_addon_part(row))
        except Exception as err:  # noqa: BLE001 - it can't even be loaded
            log.info("activity: %s is unknown (%s)", row["name"], type(err).__name__)
            parts.append({"name": row["name"], "label": row["label"], "doing": "", "blocks": None})
    return [p for p in parts if p]


@router.get("/activity", dependencies=READ)
async def activity_page():
    await run_in_threadpool(_need_open)

    async def part(name: str, work):
        try:
            return await run_in_threadpool(work)
        except Exception as err:  # noqa: BLE001 - one part never hides the others
            log.info("activity: %s is unknown (%s)", name, type(err).__name__)
            return None
    names = {"tank": _tank_part, "addons": _addon_parts, "running": lambda: _think_tank() + _cockpit()}
    return dict(zip(names, await asyncio.gather(*(part(n, w) for n, w in names.items()))))


@router.post("/activity/run", dependencies=READ)
async def activity_run(request: Request):
    run_id = (await _body(request)).get("id")
    if not isinstance(run_id, str) or not run_id or len(run_id) > 64:
        raise HTTPException(400, "which run?")
    await run_in_threadpool(_need_open, True)
    try:
        run = await run_in_threadpool(_tank_run, run_id)
    except Exception as err:  # noqa: BLE001 - its text can name folders
        log.info("activity: a run can't be read (%s)", type(err).__name__)
        raise HTTPException(500, "that run can't be read right now") from None
    if run is None:
        raise HTTPException(404, "that run isn't there any more")
    return run
