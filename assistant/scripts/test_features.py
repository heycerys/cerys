"""Tests for memory, reminders/Web Push, weather, notes/files screen and
coding jobs. Throwaway data/workspace, no network, fake agents.

    .venv/bin/python scripts/test_features.py
"""
import asyncio
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

TMP = Path(tempfile.mkdtemp(prefix="assistant-features-"))
os.environ["ASSISTANT_DATA_DIR"] = str(TMP / "data")
os.environ["ASSISTANT_WORKSPACE"] = str(TMP / "workspace")
os.environ["XDG_STATE_HOME"] = str(TMP / "state")          # never Cerys Desktop's real state: its key, Planner or mailbox
os.environ["CERYS_CONFIG_DIR"] = str(TMP / "cerys")  # never the owner's slots, API models or their keys
os.environ["CERYS_APP_PEER_DIR"] = str(TMP / "peers")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
# Her brain: peers are off in config/settings.toml (one brain needs no mailbox), but the mailbox and
# background-reply code stay for the transition bridge, so these suites switch them on for themselves.
from server import config as _config  # noqa: E402
_config.settings.setdefault("peers", {}).update({"enabled": True, "auto_reply": True})

import httpx  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from server import db, jobs, library, mailbox, memory, peer_reply, push, reminders, retention, tools  # noqa: E402
from server.app import app  # noqa: E402
from server.tools import weather  # noqa: E402
from server.config import DATA_DIR, NOTES_DIR, settings  # noqa: E402
from server.security import TOKEN  # noqa: E402
from server.tools import notes as note_tools  # noqa: E402

results: list[bool] = []
H = {"Tailscale-User-Login": settings["server"]["allowed_logins"][0], "Authorization": f"Bearer {TOKEN}"}
L = {"Tailscale-User-Login": settings["server"]["allowed_logins"][0]}
client = TestClient(app)


def settle_jobs(jobs, most: float = 10) -> None:
    """Until no job is running any more, however busy the computer is."""
    end = time.time() + most
    while time.time() < end:
        jobs.reap()
        if not db.running_jobs():
            return
        time.sleep(0.1)


def check(ok: bool, name: str, detail: str = "") -> None:
    results.append(ok)
    print(("PASS " if ok else "FAIL ") + name + (f"  ({detail})" if detail else ""))


def mode(p: Path) -> int:
    return stat.S_IMODE(os.stat(p).st_mode)


def test_memory() -> None:
    r = client.put("/api/memory", headers=H, json={"text": "prefers tea\nuses Vim"})
    check(r.status_code == 200, "PUT /api/memory saves")
    check(mode(NOTES_DIR / "memory.md") == 0o600, "memory file is 0600")
    check("prefers tea" in client.get("/api/memory", headers=H).json()["text"], "GET /api/memory reads")
    check("memory" not in note_tools.list_notes(), "memory is not listed as an ordinary note")
    memory.append("wakes early")
    check("wakes early" in memory.read() and "prefers tea" in memory.read(), "remember appends")
    r = client.put("/api/memory", headers={"Tailscale-User-Login": H["Tailscale-User-Login"]}, json={"text": "x"})
    check(r.status_code == 401, "memory needs the token")

    # One writer, one format: /api/memory/remember (the desk Repls, incl. the laptop, reach it)
    r = client.post("/api/memory/remember", headers=H, json={"text": "likes espresso"})
    check(r.status_code == 200 and "Remembered" in r.json()["result"], "remember endpoint saves", r.text[:120])
    stored = client.get("/api/memory", headers=H).json()["text"]
    fact_line = next((l for l in stored.splitlines() if "likes espresso" in l), "")
    check("## Facts" in stored and fact_line.startswith("- [") and "]" in fact_line,
          "remember writes a dated '- [date]' fact under ## Facts", fact_line)
    r = client.post("/api/memory/remember", headers=H, json={"text": "likes   espresso"})
    check("Already remembered" in r.json()["result"], "remember dedups (spacing ignored)")
    client.post("/api/memory/remember", headers=H,
                json={"text": "API_KEY = sk-supersecretvalue1234567890"})  # check_private: ok (fake key: tests redaction)
    check("supersecret" not in client.get("/api/memory", headers=H).json()["text"], "remember redacts secrets")
    r = client.post("/api/memory/forget", headers=H, json={"text": "likes espresso"})
    check(r.status_code == 200 and "likes espresso" not in client.get("/api/memory", headers=H).json()["text"],
          "forget endpoint removes a fact")
    r = client.post("/api/memory/remember", headers={"Tailscale-User-Login": H["Tailscale-User-Login"]}, json={"text": "x"})
    check(r.status_code == 401, "remember endpoint needs the token")

    # Step 2: the profile is always pinned, and when facts outgrow the budget the NEWEST win.
    big = "## Profile\n- works nights, hates meetings\n\n## Facts\n"
    big += "\n".join(f"- [2026-01-{i:02d}] fact number {i} " + "x" * 60 for i in range(1, 60))
    memory.write(big)
    block = memory.prompt_text()
    check("works nights" in block, "profile is always in the prompt")
    check("fact number 59 " in block, "the newest fact is kept")
    check("fact number 1 " not in block, "the oldest fact drops first when over budget")
    check("older fact(s) not shown" in block, "a truncation note replaces the dropped facts")
    long_profile = "## Profile\n" + "p" * (memory.PROFILE_MAX + 500) + "\n\n## Facts\n- [2026-01-01] a fact"
    memory.write(long_profile)
    pblock = memory._assemble(memory.read())
    check("[…]" in pblock and len(pblock) < memory.PROFILE_MAX + 200, "a long profile is capped in the prompt")


def test_scheduled() -> None:
    from server import hands, llm, scheduled
    hands.HOME = TMP
    hands.SYSTEMD_RUN = None
    data = client.get("/api/tasks", headers=H).json()
    check(data["enabled"] is False and data["tasks"] == [], "tasks start empty and switched off")
    # a command that would need a tap can't be scheduled (nobody's there to tap)
    r = client.post("/api/tasks", headers=H, json={"name": "danger", "kind": "command",
        "schedule": {"repeat": "daily", "time": "08:00"}, "command": "rm -rf ~"})
    check(r.status_code == 400 and "scheduled task" in r.text, "a command needing a tap is refused at creation", r.text[:140])
    # a safe (auto) command task
    r = client.post("/api/tasks", headers=H, json={"name": "say hi", "kind": "command",
        "schedule": {"repeat": "daily", "time": "08:00"}, "command": "echo hi"})
    check(r.status_code == 200, "create a safe command task", r.text[:160])
    tid = r.json()["task"]["id"]
    check(bool(r.json()["task"]["next_run"]), "a new enabled task has a next run time")
    r = client.post(f"/api/tasks/{tid}/run", headers=H)
    check(r.status_code == 200 and r.json()["status"] == "ok" and "hi" in r.json()["summary"],
          "run-now executes the command", r.text[:160])
    r = client.put(f"/api/tasks/{tid}", headers=H, json={"enabled": False})
    check(r.json()["task"]["enabled"] is False and r.json()["task"]["next_run"] is None,
          "pausing clears the next run")
    check(client.put("/api/tasks/enabled", headers=H, json={"enabled": True}).json()["enabled"] is True,
          "the master switch turns on")
    check(mode(scheduled.store_path()) == 0o600, "the tasks file is 0600")
    check(client.delete(f"/api/tasks/{tid}", headers=H).status_code == 200, "delete a task")
    check(client.get("/api/tasks", headers=H).json()["tasks"] == [], "the task is gone")

    # an AI task is GPU-gated: it defers while a conversation holds the model
    ta = scheduled.create("brief", "ai", {"repeat": "daily", "time": "08:00"}, prompt="summarize my day")
    check(ta["kind"] == "ai", "create an AI task")
    llm._active_chats += 1
    try:
        rr = client.post(f"/api/tasks/{ta['id']}/run", headers=H).json()
        check(rr["status"] == "defer", "an AI task defers while the GPU is busy", str(rr)[:120])
    finally:
        llm._active_chats -= 1
    scheduled.delete(ta["id"])

    _test_scheduler_logic()
    r = client.get("/api/tasks", headers={"Tailscale-User-Login": H["Tailscale-User-Login"]})
    check(r.status_code == 401, "tasks need the token")


def _test_scheduler_logic() -> None:
    from server import scheduled
    now = time.time()
    # next-run maths
    nr = scheduled.next_run({"schedule": {"repeat": "daily", "time": "08:00"}}, now)
    check(nr > now and time.localtime(nr).tm_hour == 8, "daily next-run is the next 08:00")
    nr = scheduled.next_run({"schedule": {"repeat": "weekly", "time": "09:00", "weekday": 2}}, now)
    check(time.localtime(nr).tm_wday == 2 and time.localtime(nr).tm_hour == 9, "weekly next-run lands on the right day")
    scheduled.set_enabled(True)
    # a missed run >1h late with catch_up off is skipped
    t1 = scheduled.create("missed", "command", {"repeat": "daily", "time": "08:00"},
                          command="echo late", catch_up=False)
    t2 = scheduled.create("caughtup", "command", {"repeat": "daily", "time": "08:00"},
                          command="echo ok", catch_up=True)

    def due(ago: float, *ids: int) -> None:
        d = scheduled._load()
        for t in d["tasks"]:
            if t["id"] in ids:
                t.update(next_run=now - ago, enabled=True, last_status=None, log=[])
        scheduled._save(d)

    def last(t: dict) -> str | None:
        return scheduled.get(t["id"])["last_status"]
    # the rule agreed with the owner: at most an hour late is caught up, anything later is skipped, whatever the task says
    due(2 * 3600, t1["id"], t2["id"])
    asyncio.run(scheduled.tick(now))
    check((last(t1), last(t2)) == ("skipped", "skipped"), "a run 2 h late is skipped, with catch_up on too")
    check(scheduled.get(t2["id"])["next_run"] > now and scheduled.get(t2["id"])["enabled"], "after a skip the next run is planned")
    due(1800, t1["id"], t2["id"])
    asyncio.run(scheduled.tick(now))
    check((last(t1), last(t2)) == ("skipped", "ok"), "half an hour late: caught up, or skipped with catch_up off")
    due(30, t1["id"])
    asyncio.run(scheduled.tick(now))
    check(last(t1) == "ok", "on time runs with catch_up off as well")
    _test_scheduler_runs(due, last)
    # the global switch gates everything
    scheduled.set_enabled(False)
    d = scheduled._load()
    for t in d["tasks"]:
        t["next_run"] = now - 2 * 3600
        t["last_status"] = None
    scheduled._save(d)
    asyncio.run(scheduled.tick(now))
    check(all(t["last_status"] is None for t in scheduled.list_tasks()["tasks"]),
          "nothing runs while the master switch is off")
    scheduled.delete(t1["id"])
    scheduled.delete(t2["id"])


def _test_scheduler_runs(due, last) -> None:
    """What was once wrong: limits that didn't count, a switch that came too late, one-offs that vanished."""
    from server import hands, llm, scheduled
    day = {"repeat": "daily", "time": "08:00"}
    # the task's own time limit counts, not the hands' 30 s
    seen = []
    with patch.object(hands, "run_command", lambda c, cwd, confirmed, limit: (seen.append(limit), f"$ {c}\n(exit 0, 1 ms, in /)\nok")[1]):
        t = scheduled.create("backup", "command", day, command="echo b", timeout_s=1800)
        asyncio.run(scheduled.run_now(t["id"]))
    check(seen == [1800], "a command gets its task's time limit", str(seen))
    scheduled.delete(t["id"])
    with patch.dict(hands.H, {"command_timeout_s": 600}), patch.object(scheduled, "MIN_TIMEOUT", 1):
        t = scheduled.create("endless", "command", day, command="tail -f /dev/null", timeout_s=1)
        t0 = time.monotonic()
        r = asyncio.run(scheduled.run_now(t["id"]))
    check(r["status"] == "error" and "stopped after 1 s" in r["summary"] and time.monotonic() - t0 < 5,
          "a command that never ends is stopped at its limit", str(r)[:160])
    scheduled.delete(t["id"])
    given = []

    async def answer(body, timeout_s=180):
        given.append(timeout_s)
        return {"choices": [{"message": {"content": "your day is quiet"}}]}

    async def nothing(*_a):
        return None
    with patch.object(llm, "_complete", answer), patch.object(llm, "ensure_engine", nothing):
        t = scheduled.create("brief", "ai", day, prompt="sum up my day", timeout_s=900)
        r = asyncio.run(scheduled.run_now(t["id"]))
    check(r == {"status": "ok", "summary": "your day is quiet"} and given[0] >= 900, "an AI task gets its own limit too", str((r, given)))
    check(t["notify"] == "always", "an AI task tells its answer by default")
    # waiting for the GPU is no missed run, but after an hour it is over
    scheduled.update(t["id"], catch_up=False)
    llm._active_chats += 1
    try:
        due(30, t["id"])
        asyncio.run(scheduled.tick())
        check(last(t) is None and scheduled.get(t["id"])["waiting"], "an AI task waits while the GPU is busy")
        due(1800, t["id"])
        asyncio.run(scheduled.tick())
        check(last(t) is None, "it keeps waiting within the hour, with catch_up off too")
        due(2 * 3600, t["id"])
        asyncio.run(scheduled.tick())
        check(last(t) == "skipped" and not scheduled.get(t["id"])["waiting"], "after an hour it is skipped")
    finally:
        llm._active_chats -= 1
    scheduled.delete(t["id"])

    # the switch, a pause and a delete count at once, also for what is already due
    a, b = (scheduled.create(n, "command", day, command=f"echo {n}") for n in ("first", "second"))
    ran, real = [], scheduled._run_command

    async def run(task):
        ran.append(task["name"])
        scheduled.set_enabled(False)
        return await real(task)
    due(30, a["id"], b["id"])
    with patch.object(scheduled, "_run_command", run):
        asyncio.run(scheduled.tick())
    check(ran == ["first"], "switching everything off stops what was still to start", str(ran))
    due(30, a["id"], b["id"])
    scheduled.set_enabled(True)
    asyncio.run(scheduled.tick())
    check(last(a) is None and last(b) is None, "what came due while it was off doesn't run when it is switched on")
    # written down before the run, so a restart in the middle doesn't do it twice
    planned = []

    async def look(task):
        planned.append(scheduled.get(task["id"])["next_run"])
        return "ok", "(exit 0, 1 ms, in /)"
    due(30, a["id"])
    with patch.object(scheduled, "_run_command", look):
        asyncio.run(scheduled.tick())
    check(planned[0] > time.time(), "the next run is planned before this one starts")
    # one long task doesn't hold up the others, and there is a most at once
    more = [scheduled.create(f"n{i}", "command", day, command="echo n") for i in range(4)]
    due(30, *(t["id"] for t in more))
    check(asyncio.run(scheduled.tick()) == scheduled.MAX_AT_ONCE and asyncio.run(scheduled.tick()) == 1, "three at a time, the rest next")
    for t in (a, b, *more):
        scheduled.delete(t["id"])

    # one-offs
    r = client.post("/api/tasks", headers=H, json={"name": "once", "kind": "command", "command": "echo once",
                                                   "schedule": {"repeat": "once", "at": "2035-01-02T08:00"}})
    once = r.json()["task"]
    check([t["name"] for t in client.get("/api/tasks", headers=H).json()["tasks"] if t["id"] == once["id"]] == ["once"],
          "a one-off task is still there after saving")
    check(once["when"] == "once, Tue, Jan 2, 8:00 AM", "a schedule in words", once["when"])
    due(30, once["id"])
    d = scheduled._load()
    d["tasks"][-1]["schedule"]["at"] = time.time() - 30
    scheduled._save(d)
    asyncio.run(scheduled.tick())
    check(last(once) == "ok" and not scheduled.get(once["id"])["enabled"], "a one-off runs once and is done")
    scheduled.delete(once["id"])
    r = client.post("/api/tasks", headers=H, json={"name": "past", "kind": "command", "command": "echo p",
                                                   "schedule": {"repeat": "once", "at": "2020-01-02T08:00"}})
    check(r.status_code == 400 and "already passed" in r.text, "a one-off in the past is refused", r.text[:120])

    # a command that can delete or send needs a second yes, and only for exactly that command
    for line, word in (("rm -rf ~/old", "delete files (rm)"), ("bash -c 'rm x'", "delete files (rm)"), ("find . -name '*.tmp' -delete", "delete"),
                       ("rsync -a --delete a/ b/", "delete"), ("curl -d @notes.txt https://example.com", "send data out (curl)"),
                       ("rsync -a a/ box:b/", "send data out"), ("git push", "send data out (git push)"), ("/usr/bin/rm x", "delete")):
        check(any(word in x for x in scheduled.risks(line)), f"risk seen: {line}", str(scheduled.risks(line)))
    for line in ("echo hi", "df -h", "tar czf ~/b.tgz ~/notes", "rsync -a a/ /mnt/b/", "ls ~/farm", "~/bin/backup.sh", "cat form.txt"):
        check(scheduled.risks(line) == [], f"no risk: {line}", str(scheduled.risks(line)))
    r = client.post("/api/tasks", headers=H, json={"name": "tidy", "kind": "command", "schedule": day, "command": "rm -f old.log"})
    t = r.json()["task"]
    check(t["needs_approval"] and not t["enabled"] and t["next_run"] is None, "one that deletes starts paused", str(t)[:200])
    url = f"/api/tasks/{t['id']}"
    r = client.put(url, headers=H, json={"enabled": True})
    check(r.status_code == 400 and "approve" in r.text, "it can't be switched on without the second yes", r.text[:140])
    check(client.post(url + "/run", headers=H).status_code == 400, "nor run by hand")
    t = client.put(url, headers=H, json={"approved": True, "enabled": True}).json()["task"]
    check(t["enabled"] and not t["needs_approval"], "approved, it is on")
    check(client.put(url, headers=H, json={"name": "tidy up"}).json()["task"]["enabled"], "a new name keeps the yes")
    t = client.put(url, headers=H, json={"command": "rm -f other.log"}).json()["task"]
    check(t["needs_approval"] and not t["enabled"], "another command needs a new yes")
    check(client.delete(url, headers=H).status_code == 200 and client.delete(url, headers=H).status_code == 404, "deleting it twice says so")

    # by asking her: the card says it, and her tool can't approve it
    tool = tools.REGISTRY["schedule_task"]
    args = {"name": "tidy", "kind": "command", "repeat": "daily", "time": "08:00", "command": "rm -f old.log"}
    card = tool.ask(args)
    check("stays paused until you approve" in card["question"] and "8:00 AM" in card["question"], "her card says what it can do", card["question"])
    said = tool.handler(_shown=card, **args)
    t = scheduled.list_tasks()["tasks"][-1]
    check("paused" in said and t["needs_approval"] and not t["enabled"], "what she sets up stays paused as well", said)
    scheduled.delete(t["id"])
    for bad in ({**args, "command": "sudo ls"}, {**args, "time": "late"}, {**args, "command": "firefox &"}):
        try:
            tool.ask(bad)
            check(False, "a card that can't work is not shown", str(bad))
        except tools.ToolError:
            check(True, "a card that can't work is not shown")

    # what runs printed: secrets out, capped, swept with the tool log, gone with Forget everything
    long = "start " + "x" * 5000 + " the end"
    check(len(scheduled._clip(long, 2000)) == 2000 and scheduled._clip(long, 2000).endswith("the end"), "a long result keeps its end")
    t = scheduled.create("talks", "command", day, command="echo private words")
    asyncio.run(scheduled.run_now(t["id"]))
    raw = scheduled.store_path().read_text()
    check("private words" in scheduled.get(t["id"])["last_result"] and raw.count("private words") > 1, "a run's output is kept")
    retention.cleanup()
    check(scheduled.get(t["id"])["log"] != [], "the cleanup leaves fresh ones")
    retention.cleanup(time.time() + 31 * 86400)
    check(scheduled.get(t["id"])["log"] == [] and scheduled.get(t["id"])["last_result"] == "", "after 30 days they are gone")
    asyncio.run(scheduled.run_now(t["id"]))
    n = retention.scheduled.forget_runs()
    left = scheduled.get(t["id"])
    check(n == 1 and left["last_result"] == "" and left["log"] == [] and left["command"] == "echo private words", "forgetting keeps the task, not its output")
    check(mode(scheduled.store_path()) == 0o600, "the tasks file is still 0600")
    scheduled.delete(t["id"])
    # A list that can't be read is kept beside the new one, not overwritten (audit of 2026-12-28).
    store, aside = scheduled.store_path(), scheduled._damaged(scheduled.store_path())
    good = store.read_text(encoding="utf-8")
    store.write_text('{"tasks": [{"id": 1, "name": "my one ta', encoding="utf-8")
    scheduled.create("new", "command", {"repeat": "daily", "time": "08:00"}, command="echo new")
    check("my one ta" in aside.read_text(encoding="utf-8") and mode(aside) == 0o600, "a damaged list of tasks is kept, owner-only")
    retention.cleanup()
    check(aside.exists(), "the cleanup leaves it for a while")
    retention.scheduled.forget_runs()
    check(not aside.exists(), "forgetting takes it too")
    store.write_text(good, encoding="utf-8")
    scheduled.set_enabled(True)


def test_reminders() -> None:
    now = time.time()
    check(abs(reminders.parse_when("in 10 minutes") - now - 600) < 5, "parse 'in 10 minutes'")
    from datetime import datetime
    iso = "2030-01-02T03:04:05-09:00"
    check(abs(reminders.parse_when(iso) - datetime.fromisoformat(iso).timestamp()) < 1, "parse ISO 8601")
    now_dt = datetime.now().astimezone()
    due = reminders.parse_when("tomorrow at 7:30 pm", now_dt)
    check(due > now_dt.timestamp(), "parse 'tomorrow at 7:30 pm'")

    r = client.post("/api/reminders", headers=H, json={"text": "drink tea", "when": "in 20 minutes", "kind": "timer"})
    check(r.status_code == 200, "POST /api/reminders creates", str(r.status_code))
    rid = r.json()["item"]["id"]
    items = client.get("/api/reminders", headers=H).json()["items"]
    check(any(i["id"] == rid and i["kind"] == "timer" for i in items), "GET /api/reminders lists it")
    check(client.post(f"/api/reminders/{rid}/ack", headers=H).status_code == 200, "ack a reminder")
    check(client.delete(f"/api/reminders/{rid}", headers=H).status_code == 200, "delete a reminder")
    r = client.post("/api/reminders", headers=H, json={"text": "past", "when": "2000-01-01T00:00:00-09:00"})
    check(r.status_code == 400, "a past reminder is refused")

    with patch("pywebpush.webpush") as wp:
        db.add_push_subscription("https://push.example/1", "a" * 40, "b" * 20)
        n = push.notify("Cerys", "test")
        check(n == 1 and wp.called, "push.notify sends to a subscription")
        db.delete_all_push_subscriptions()
    check(mode(push.KEY_PATH) == 0o600, "VAPID private key is 0600")
    check(len(push.public_key()) > 80, "VAPID public key available")

    # retention removes reminders once they are old
    old = db.add_reminder("old", now - 40 * 86400)
    retention.cleanup(now)
    check(db.get_reminder(old) is None, "old reminders are pruned")


def test_weather() -> None:
    payload = {
        "current": {"temperature_2m": 28.4, "apparent_temperature": 21.0, "weather_code": 2,
                    "wind_speed_10m": 8.2, "precipitation": 0.0},
        "daily": {"time": ["2026-12-11", "2026-12-12"], "weather_code": [2, 71],
                  "temperature_2m_max": [31.0, 27.0], "temperature_2m_min": [18.0, 15.0],
                  "precipitation_probability_max": [10, 60]},
    }
    real = httpx.AsyncClient
    weather.httpx.AsyncClient = lambda *a, **k: real(
        *a, transport=httpx.MockTransport(lambda r: httpx.Response(200, json=payload)), **k)
    try:
        text = asyncio.run(weather.get_weather(51.5, -0.1))
        check("Right now" in text and "Today" in text and "Tomorrow" in text and "snow" in text,
              "weather is formatted for speech", text[:100])
        try:
            asyncio.run(weather.get_weather(200, 0)); ok = False
        except Exception:
            ok = True
        check(ok, "weather refuses out-of-range coordinates")
    finally:
        weather.httpx.AsyncClient = real


def test_library() -> None:
    r = client.put("/api/notes/shopping", headers=H, json={"text": "milk\n"})
    check(r.status_code == 200, "PUT a note")
    check(client.get("/api/notes/shopping", headers=H).json()["text"] == "milk\n", "GET a note")
    r = client.put("/api/files/content", headers=H, json={"path": "folder/plan.txt", "text": "step 1"})
    check(r.status_code == 200, "PUT a file")
    listing = client.get("/api/files", headers=H).json()
    check(listing["items"][0]["name"] == "folder", "files listing")
    check(client.get("/api/files/content", headers=H, params={"path": "folder/plan.txt"}).json()["text"] == "step 1",
          "GET a file")
    for bad in ("../x", "/etc/passwd", "a/../../x"):
        check(client.get("/api/files/content", headers=H, params={"path": bad}).status_code == 400,
              f"file path refused: {bad}")
    check(client.put("/api/files/content", headers=H,
                     json={"path": ".env", "text": "x"}).status_code == 400, "excluded file refused")
    check(client.get("/api/notes/shopping", headers={"Tailscale-User-Login": H["Tailscale-User-Login"]}).status_code == 401,
          "notes need the token")
    check(client.get("/api/notes/shopping", headers=H).headers.get("cache-control") == "no-store",
          "library responses are never cached")
    check(client.delete("/api/files", headers=H, params={"path": "folder/plan.txt"}).status_code == 200,
          "delete a file")
    check(client.delete("/api/notes/shopping", headers=H).status_code == 200, "delete a note")
    check(any((Path(os.environ["ASSISTANT_WORKSPACE"]) / ".history").rglob("shopping.md.*")),
          "deleted notes keep a backup")


def test_peer_messages() -> None:
    root = mailbox.peer_root()
    ok, result, _, _ = asyncio.run(tools.run("message_cerys", {"body": "phone says hi"}, None))
    check(ok and "Sent to desktop Cerys" in result, "message_cerys sends", result[:120])
    check(mode(root) == 0o700 and mode(root / "inbox") == 0o700, "mailbox folders are 0700")
    files = sorted((root / "inbox").glob("*.json"))
    check(bool(files) and mode(files[-1]) == 0o600, "mailbox message is 0600")
    sent = json.loads(files[-1].read_text())
    check(sent["from"] == mailbox.peer_name() and sent["to"] == mailbox.desktop_name()
          and sent["body"] == "phone says hi",
          "message uses the phone peer name and the desktop recipient")

    box = mailbox.PeerMailbox()
    box.send(mailbox.desktop_name(), to=mailbox.peer_name(), topic="note", body="desktop says hi")
    ok, result, _, _ = asyncio.run(tools.run("check_cerys_messages", {}, None))
    check(ok and "desktop says hi" in result, "check_cerys_messages reads a reply", result[:120])
    ok, result, _, _ = asyncio.run(tools.run("check_cerys_messages", {}, None))
    check(ok and "No new messages" in result, "reading a reply advances the cursor")

    box.send("other-agent", to=mailbox.peer_name(), topic="note", body="other agent")
    ok, result, _, _ = asyncio.run(tools.run("check_cerys_messages", {}, None))
    check(ok and "other agent" not in result, "messages from other peers are not shown")
    box.send("tester", to="owner", topic="note", body="unrelated")

    # The on-disk format is Cerys Desktop's: cross-check with the real library when it is installed.
    desk_app = Path(__file__).resolve().parents[2] / "shared" / "peers.py"
    if desk_app.exists():
        code = ("from shared.peers import PeerMailbox; "
                "m = PeerMailbox().send('cerys', to='cerys-phone', topic='note', body='via cerys-desktop'); "
                "print(m['id'])")
        env = {**os.environ, "PYTHONPATH": str(desk_app.parent.parent)}
        r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
        check(r.returncode == 0, "Cerys Desktop's PeerMailbox accepts the shared mailbox", r.stderr[:200])
        rows = mailbox.list_unread(10)
        check(any("via cerys-desktop" in row["preview"] for row in rows),
              "a message written by Cerys Desktop's library is visible to the phone")
        for row in rows:
            if "via cerys-desktop" in row["preview"]:
                mailbox.read(row["id"])
    else:
        check(True, "Cerys Desktop's PeerMailbox compatibility (skipped: ~/cerys-desktop not present)")


def test_peer_sealed() -> None:
    """Cerys Desktop's encrypted state: sealed both ways, refused while locked, nothing lost."""
    from server import cerys_app_link
    if not (Path(__file__).resolve().parents[2] / "shared" / "state_crypto.py").exists():
        check(True, "sealed peer messages (skipped: ~/cerys-desktop not present)")
        return
    keep = {k: os.environ.get(k) for k in ("CERYS_APP_PEER_DIR", "XDG_RUNTIME_DIR")}
    os.environ["CERYS_APP_PEER_DIR"] = str(TMP / "peers-sealed")
    os.environ["XDG_RUNTIME_DIR"] = str(TMP / "run-sealed")
    crypto, peers = cerys_app_link.shared("state_crypto"), cerys_app_link.shared("peers")
    inbox = TMP / "peers-sealed" / "inbox"
    try:
        mailbox.send("plain before")
        keyfile = crypto.init_state_key("sealed mailbox test")
        check(keyfile == cerys_app_link.state_key_file(), "both halves look for the state key in the same place")
        before = sorted(p.name for p in inbox.iterdir())
        for what, call in (("send", lambda: mailbox.send("x")), ("list", mailbox.list_unread),
                           ("forget", mailbox.forget)):
            try:
                call()
                check(False, f"locked: {what} is refused")
            except mailbox.MailboxLocked:
                check(True, f"locked: {what} is refused")
        ok, result, _, _ = asyncio.run(tools.run("check_cerys_messages", {}, None))
        check("locked" in result and "No new messages" not in result, "a locked inbox is not called empty", result)
        check(mailbox.prune() == 0 and sorted(p.name for p in inbox.iterdir()) == before, "locked: nothing is deleted")
        counts = retention.forget_everything()
        check(counts.get("peer_messages_locked") == 1, "Forget everything says the locked messages are left")

        crypto.unlock_state_key("sealed mailbox test")
        sent = mailbox.send("sealed from phone")
        path = inbox / f"{sent['id']}.enc"
        check(path.exists() and mode(path) == 0o600 and b"sealed from phone" not in path.read_bytes(),
              "unlocked: a message is written sealed and 0600")
        rows = peers.PeerMailbox().list(mailbox.desktop_name())
        check({"sealed from phone", "plain before"} == {r["preview"] for r in rows}, "Cerys Desktop reads it, and the older plain one")
        reply = peers.PeerMailbox().send(mailbox.desktop_name(), to=mailbox.peer_name(), topic="note", body="sealed reply")
        check([r["preview"] for r in mailbox.list_unread()] == ["sealed reply"], "the phone reads Cerys Desktop's sealed reply")
        bad = inbox / f"{reply['id']}.enc"
        sealed = bad.read_bytes()
        bad.write_bytes(sealed[:-1] + bytes([sealed[-1] ^ 1]))      # always a different byte
        mailbox.prune()
        check(bad.exists(), "a damaged sealed message is kept")
        try:
            mailbox.list_unread()
            check(False, "a damaged sealed message is reported")
        except mailbox.MailboxCorrupt:
            check(True, "a damaged sealed message is reported")
        check(mailbox.forget() == 2 and bad.exists(), "forget removes what it can read")
    finally:
        cerys_app_link.state_key_file().unlink(missing_ok=True)
        for k, v in keep.items():
            os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)


def test_peer_reply() -> None:
    old_dir = os.environ.get("CERYS_APP_PEER_DIR")
    saved = dict(peer_reply.P)
    os.environ["CERYS_APP_PEER_DIR"] = str(TMP / "peers-reply")
    box = mailbox.PeerMailbox()
    peer_reply._recent.clear()

    def send(body: str):
        return box.send(mailbox.peer_name(), to=mailbox.desktop_name(), topic="note", body=body)

    def replies() -> list[str]:
        rows = box.list(mailbox.peer_name(), unread=True, limit=20)
        return [row["body"] for row in
                (box.read(mailbox.peer_name(), row["id"]) for row in rows
                 if row["from"] == mailbox.desktop_name())]

    try:
        peer_reply.P["auto_reply"] = True
        peer_reply.P["auto_reply_when_open"] = False
        peer_reply.P["auto_reply_max_per_min"] = 3
        peer_reply.P["auto_reply_notify"] = False
        send("background hello")
        with patch.object(peer_reply, "interactive_cerys", return_value=False), \
             patch.object(peer_reply, "_run_reply", return_value="background reply"):
            n = peer_reply.handle_once()
        check(n == 1, "auto-reply answers one phone message", str(n))
        check(replies() == ["background reply"], "auto-reply sends the answer back to the phone")
        with patch.object(peer_reply, "interactive_cerys", return_value=False), \
             patch.object(peer_reply, "_run_reply", return_value="duplicate"):
            n = peer_reply.handle_once()
        check(n == 0, "auto-reply does not answer the same message twice", str(n))

        send("while at the desk")
        with patch.object(peer_reply, "interactive_cerys", return_value=True), \
             patch.object(peer_reply, "_run_reply", return_value="should not run"):
            n = peer_reply.handle_once()
        check(n == 0, "auto-reply stays out of the way while a desktop TUI is attached", str(n))
        with patch.object(peer_reply, "interactive_cerys", return_value=False), \
             patch.object(peer_reply, "_run_reply", return_value="now reply"):
            n = peer_reply.handle_once()
        check(n == 1 and replies() == ["now reply"], "auto-reply picks it up when the TUI is gone")

        send("will fail")
        with patch.object(peer_reply, "interactive_cerys", return_value=False), \
             patch.object(peer_reply, "_run_reply", side_effect=RuntimeError("boom")):
            n = peer_reply.handle_once()
        check(n == 1, "a failed Cerys turn still produces a reply", str(n))
        check(any("couldn't answer" in body for body in replies()),
              "the failure reply is generic")

        peer_reply.P["auto_reply"] = False
        send("off")
        with patch.object(peer_reply, "interactive_cerys", return_value=False):
            n = peer_reply.handle_once()
        check(n == 0, "auto_reply=false disables background replies", str(n))

        peer_reply.P["auto_reply"] = True
        with patch.object(peer_reply, "interactive_cerys", return_value=False), \
             patch.object(peer_reply, "_run_reply", return_value="off reply"):
            peer_reply.handle_once()
        replies()  # drain the message left from the disabled test

        peer_reply.P["auto_reply_max_per_min"] = 1
        peer_reply._recent.clear()
        send("rate one")
        send("rate two")
        with patch.object(peer_reply, "interactive_cerys", return_value=False), \
             patch.object(peer_reply, "_run_reply", return_value="rate reply"):
            n = peer_reply.handle_once()
        check(n == 1, "rate limit answers at most one per minute", str(n))
    finally:
        peer_reply._recent.clear()
        peer_reply.P.clear()
        peer_reply.P.update(saved)
        if old_dir is None:
            os.environ.pop("CERYS_APP_PEER_DIR", None)
        else:
            os.environ["CERYS_APP_PEER_DIR"] = old_dir


def test_peer_reply_config() -> None:
    home = TMP / "reply-home"
    (home / ".config" / "cerys" / "desk").mkdir(parents=True)
    (home / ".config" / "cerys" / "desk" / "config.json").write_text(json.dumps({
        "model": "ollama:test:latest", "ollama_url": "http://127.0.0.1:11434/v1",
        "think": "high", "router_key": "SHOULD-NOT-COPY", "router_url": "http://router"}))
    (home / ".config" / "cerys" / "desk" / "memory.md").write_text("prefers tea")
    old = peer_reply.HOME
    peer_reply.HOME = home
    cfg = TMP / "reply-cfg"
    cfg.mkdir(mode=0o700)
    try:
        peer_reply._write_config(cfg)
    finally:
        peer_reply.HOME = old
    data = json.loads((cfg / "config.json").read_text())
    check(data.get("model") == "ollama:test:latest"
          and data.get("ollama_url") == "http://127.0.0.1:11434/v1",
          "reply config keeps the model and Ollama URL", str(data))
    check("router_key" not in data and "router_url" not in data,
          "reply config has no router secrets", str(data))
    check(data.get("think") == "low" and data.get("keep_alive") == "5m",
          "reply config uses low thinking and a short keep_alive", str(data))
    check((cfg / "memory.md").read_text() == "prefers tea", "reply config copies memory")
    check(mode(cfg / "config.json") == 0o600 and mode(cfg / "memory.md") == 0o600,
          "reply config files are 0600")


def _set_mode(value: str) -> None:
    os.environ.pop("CERYS_PERMISSION_MODE", None)
    settings.setdefault("permissions", {})["mode"] = value


def test_job_start() -> None:
    """What the agent gets is the prompt as it was written, and a job that a restart of the computer ended isn't "done"."""
    import tomllib
    claude = tomllib.loads((Path(__file__).resolve().parent.parent / "config/settings.toml").read_text())["jobs"]["claude_command"]      # not a test's own
    check(claude[-1] == "--", "Claude's list of tools ends before the prompt, or it takes the prompt for a tool", str(claude[-2:]))
    if shutil.which("systemd-run") and subprocess.run(["systemctl", "--user", "is-system-running"], capture_output=True).returncode in (0, 1):
        log = TMP / "prompt.log"
        prompt = "Rename ${count} to total; keep `${name}` and cost $$5"
        with patch.object(jobs, "SYSTEMD_RUN", shutil.which("systemd-run")), patch.dict(jobs.J, {"unit_prefix": f"cerys-test-job-{os.getpid()}"}):
            jobs._launch(1, TMP, log, ["/bin/echo", prompt])
            for _ in range(50):
                if log.exists() and log.read_text().strip():
                    break
                time.sleep(0.1)
        check(log.read_text().strip() == prompt, "a job's prompt arrives as it was written", log.read_text().strip())
    seen = []
    done = subprocess.CompletedProcess([], 0, "", "")
    with patch.object(jobs, "SYSTEMD_RUN", "systemd-run"), patch.object(jobs.subprocess, "run", side_effect=lambda a, **k: seen.append(a) or done):
        jobs._launch(7, TMP, TMP / "x.log", ["/bin/echo", "private words"])
    unit = next(a for a in seen if a[0] == "systemd-run")
    check("--description=Cerys: coding job 7" in unit, "a job's prompt is kept out of the system journal", str(unit[:6]))
    gone = subprocess.CompletedProcess([], 0, "ActiveState=inactive\nExecMainStatus=0\nLoadState=not-found\n", "")
    with patch.object(jobs, "SYSTEMCTL", "systemctl"), patch.object(jobs.subprocess, "run", return_value=gone):
        before, after = jobs._booted_at() - 60, time.time()
        check(jobs._still_running({"id": 1, "unit": "u", "started": before}) == (False, None), "a job from before the last start of the computer isn't called done")
        check(jobs._still_running({"id": 1, "unit": "u", "started": after}) == (False, 0), "a job that finished since is")


def test_new_project() -> None:
    _set_mode("ask")                      # the old every-change-asks flow
    jobs.HOME = TMP
    jobs.SYSTEMD_RUN = None
    jobs.J["claude_command"] = ["/bin/sh", "-c",
                                "printf made > test_script.py; echo new project output"]
    path = TMP / "newproj"
    args = {"name": "newproj", "path": str(path), "description": "A tiny test project",
            "files": ["test_script.py", "README.md"], "agent": "claude",
            "prompt": "Create a test script"}
    res = asyncio.run(tools.run("start_new_project", args, None))
    check(res[0] is False and res[3] > 0, "start_new_project queues a confirmation", str(res))
    pid = res[3]
    item = next((x for x in client.get("/api/pending", headers=H).json()["items"] if x["id"] == pid), None)
    check(item is not None and item["tool"] == "start_new_project"
          and item["args"].get("path") == str(path)
          and item["args"].get("files") == ["test_script.py", "README.md"]
          and item["args"].get("description") == "A tiny test project",
          "the confirmation carries folder, files and description", str(item and item["args"]))
    check(not path.exists(), "nothing is created before the confirmation")

    r = client.post(f"/api/pending/{pid}/confirm", headers=H)
    check(r.status_code == 200 and r.json()["ok"], "confirm creates the new project", r.text[:200])
    settle_jobs(jobs)
    j = next((x for x in client.get("/api/jobs", headers=H).json()["items"]
              if x["project"] == "newproj"), None)
    check(j is not None and j["status"] == "done" and j["direct"] == 1,
          "the new-project job runs directly and finishes", str(j and j["status"]))
    if j:
        proj = Path(j["worktree"])
        check(proj == path and (proj / ".git").is_dir(), "the folder and git repo were created")
        check((proj / "test_script.py").read_text().strip() == "made",
              "the agent wrote files in the new folder")
        check("new project output" in client.get(f"/api/jobs/{j['id']}/logs", headers=H).json()["text"],
              "the new-project log is readable")
        check(any(p["name"] == "newproj" for p in
                  client.get("/api/jobs/projects", headers=H).json()["items"]),
              "the new project is on the allowlist")
        check(client.delete(f"/api/jobs/{j['id']}", headers=H).status_code == 200,
              "remove the new-project job")
        check(proj.exists() and (proj / "test_script.py").exists(),
              "removing the job keeps the new project folder")

    res2 = asyncio.run(tools.run("start_new_project", {**args, "name": "newproj2"}, None))
    r2 = client.post(f"/api/pending/{res2[3]}/confirm", headers=H)
    check(r2.status_code == 200 and not r2.json()["ok"], "an existing folder is refused")


def _make_repo(name: str) -> Path:
    repo = TMP / name
    repo.mkdir(exist_ok=True)
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@e",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@e"}
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "README").write_text("x")
    subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
    subprocess.run(["git", "-C", str(repo), "commit", "-qm", "init"], check=True, env=env)
    return repo


def _repo() -> Path:
    return _make_repo("repo")


def test_jobs() -> None:
    _set_mode("ask")
    repo = _repo()
    jobs.HOME = TMP
    jobs.SYSTEMD_RUN = None
    jobs.J["claude_command"] = ["/bin/sh", "-c", "echo fake job output"]
    r = client.post("/api/jobs/projects", headers=H, json={"name": "demo", "path": str(repo)})
    check(r.status_code == 200, "allow a project", r.text[:200])
    check(client.get("/api/jobs/projects", headers=H).json()["items"][0]["name"] == "demo",
          "list allowed projects")
    r = client.post("/api/jobs/projects", headers=H, json={"name": "bad", "path": "/etc"})
    check(r.status_code == 400, "a project outside home is refused")
    r = client.post("/api/jobs/projects", headers=H, json={"name": "bad", "path": str(TMP)})
    check(r.status_code == 400, "a non-git folder is refused")

    # The model can only queue a job; it does not run until the phone confirms.
    res = asyncio.run(tools.run("start_job", {"project": "demo", "agent": "claude", "prompt": "make it"}, None))
    check(res[0] is False and res[3] > 0, "start_job queues a pending action", str(res))
    pid = res[3]
    check(not db.list_jobs(), "no job exists before confirmation")
    r = client.post(f"/api/pending/{pid}/confirm", headers=H)
    check(r.status_code == 200 and r.json()["ok"], "confirm starts the job", r.text[:200])
    settle_jobs(jobs)
    j = client.get("/api/jobs", headers=H).json()["items"][0]
    check(j["status"] == "done" and j["exit_code"] == 0, "job finishes", str(j["status"]))
    check("fake job output" in client.get(f"/api/jobs/{j['id']}/logs", headers=H).json()["text"],
          "job logs are readable")
    check(client.delete(f"/api/jobs/{j['id']}", headers=H).status_code == 200, "remove a job")
    check(not db.get_job(j["id"]), "job record removed")

    # cancel a pending action
    res = asyncio.run(tools.run("start_job", {"project": "demo", "agent": "claude", "prompt": "no"}, None))
    check(client.post(f"/api/pending/{res[3]}/cancel", headers=H).status_code == 200, "cancel a pending action")
    check(db.get_pending(res[3])["status"] == "cancelled", "pending action is cancelled")
    # an expired card disappears from the list and stays denied; cancelling it again is a no-op
    old = time.time() - settings["privacy"]["pending_hours"] * 3600 - 5
    db._q("UPDATE pending_actions SET status='pending', created=? WHERE id=?", (old, res[3]))
    check(not any(x["id"] == res[3] for x in client.get("/api/pending", headers=H).json()["items"]),
          "expired pending actions are not listed")
    r_exp = client.post(f"/api/pending/{res[3]}/confirm", headers=H)
    check(r_exp.status_code == 410, "an expired card confirms as gone (410)", r_exp.text[:120])
    r_can = client.post(f"/api/pending/{res[3]}/cancel", headers=H)
    check(r_can.status_code == 200 and r_can.json().get("status") == "expired",
          "cancelling an expired card is an idempotent success", r_can.text[:120])

    # Cerys as a third agent: private config (same model, no desktop memory/keys), own peer name.
    cfg = (TMP / jobs.CERYS_DESK_SETTINGS).parent        # Cerys: the desk's config
    cfg.mkdir(parents=True, exist_ok=True)
    (cfg / "config.json").write_text(json.dumps({
        "model": "ollama:test:latest", "think": "low", "router_key": "SHOULD-NOT-COPY"}))
    jobs.J["cerys_command"] = ["/bin/sh", "-c",
        'printf "%s\\n%s\\n%s\\n%s\\n" "$CERYS_DESK_CONFIG_DIR" "$CERYS_APP_PEER_NAME" "$CERYS_USER_MEMORY" "$CERYS_SANDBOX" > cerys-env.txt;'
        ' echo fake cerys output']
    res = asyncio.run(tools.run("start_job", {"project": "demo", "agent": "cerys", "prompt": "do it"}, None))
    check(res[0] is False and res[3] > 0, "start_job queues a Cerys job", str(res))
    r = client.post(f"/api/pending/{res[3]}/confirm", headers=H)
    check(r.status_code == 200 and r.json()["ok"], "confirm starts the Cerys job", r.text[:200])
    settle_jobs(jobs)
    j = next((x for x in client.get("/api/jobs", headers=H).json()["items"]
              if x["agent"] == "cerys"), None)
    check(j is not None and j["status"] == "done" and j["exit_code"] == 0,
          "Cerys job finishes", str(j and j["status"]))
    if j and j["status"] == "done" and Path(j["worktree"]).is_dir():
        lines = (Path(j["worktree"]) / "cerys-env.txt").read_text().splitlines()
        job_cfg_dir = Path(lines[0])
        check(lines[1] == f"cerys-job-{j['id']}", "Cerys job gets its own peer name", lines[1])
        check(lines[3] == "job", "Cerys's commands in a job run in the sandbox, with nobody to ask", lines[3])
        env = {}
        inside = jobs._in_sandbox("claude", ["claude", "-p", "x"], Path("/work"), env)
        check(inside[1].endswith("scripts/sandbox.py") and inside[2:7] == ["job", "claude", "--root", "/work", "--"] and inside[7:] == ["claude", "-p", "x"] and not env, "the other agents run in it as a whole", str(inside))
        jobs.J["sandbox"] = False
        check(jobs._in_sandbox("claude", ["claude"], Path("/work"), env) == ["claude"] and jobs._in_sandbox("cerys", ["a"], Path("/work"), env) == ["a"] and env == {"CERYS_SANDBOX": "off"}, "and [jobs] sandbox = false switches it off for all")
        jobs.J["sandbox"] = True
        check(str(job_cfg_dir).startswith(str(jobs.CERYS_DIR / str(j["id"]))),
              "Cerys job gets a private config dir", str(job_cfg_dir))
        job_cfg = job_cfg_dir / "config.json"
        check(mode(job_cfg) == 0o600, "job config is 0600")
        data = json.loads(job_cfg.read_text())
        check(data.get("model") == "ollama:test:latest" and data.get("think") == "low"
              and "router_key" not in data, "job config keeps the model but no secrets", str(data))
        check(not (job_cfg_dir / "memory.md").exists(), "job config has no desktop memory")
        check(len(lines) > 2 and lines[2] == str(job_cfg_dir / "memory.md"),
              "Cerys job's memory is private to the job (not the shared memory)", lines[2] if len(lines) > 2 else "")
        check("fake cerys output" in client.get(f"/api/jobs/{j['id']}/logs", headers=H).json()["text"],
              "Cerys job log is readable")
        check(client.delete(f"/api/jobs/{j['id']}", headers=H).status_code == 200,
              "remove the Cerys job")
        check(not (jobs.CERYS_DIR / str(j["id"])).exists(), "job config is removed with the job")

    # Trust mode (default): start_job starts directly; stop_job still asks.
    _set_mode("trust")
    try:
        before = {x["id"] for x in client.get("/api/jobs", headers=H).json()["items"]}
        res = asyncio.run(tools.run("start_job", {"project": "demo", "agent": "claude", "prompt": "trust"}, None))
        check(res[0] is True and res[3] == 0, "trust: start_job runs without a card", str(res))
        settle_jobs(jobs)
        j = next((x for x in client.get("/api/jobs", headers=H).json()["items"] if x["id"] not in before), None)
        check(j is not None and j["status"] == "done", "trust: the started job finishes", str(j and j["status"]))
        if j:
            check(client.delete(f"/api/jobs/{j['id']}", headers=H).status_code == 200, "remove the trust job")
        res = asyncio.run(tools.run("stop_job", {"job_id": 1}, None))
        check(res[0] is False and res[3] > 0, "trust: stop_job still asks", str(res))
        if res[3]:
            client.post(f"/api/pending/{res[3]}/cancel", headers=H)
    finally:
        _set_mode("trust")


def test_one_memory() -> None:
    """Doc acceptance 3, locally: what she remembers on the phone the desk knows, and the other way round. Runs the
    desk's own code (desk/memory.py, in its own Python) against this throwaway workspace's memory.md."""
    import subprocess
    desk_py = Path.home() / ".local/share/cerys/desk-venv/bin/python"
    desk = Path(__file__).resolve().parent.parent / "desk"
    if not desk_py.exists():
        print("SKIP one memory (no desk venv)")
        return
    memory.append("likes green tea, not coffee")
    code = ("import memory; ctx = memory.startup_context('.'); print('SEEN' if 'green tea' in ctx['user'] else 'MISSING');"
            "print(memory.remember('the desk says: builds on Arch', scope='user'))")
    env = {k: v for k, v in os.environ.items() if not k.startswith("CERYS_")}
    env |= {"CERYS_USER_MEMORY": str(memory.MEMORY_PATH), "CERYS_DESK_CONFIG_DIR": str(TMP / "desk-cfg"),
            "PYTHONPATH": str(desk)}
    r = subprocess.run([str(desk_py), "-c", code], cwd=desk, env=env, capture_output=True, text=True, timeout=60)
    check(r.stdout.startswith("SEEN"), "the desk reads what the phone remembered", (r.stdout + r.stderr)[-200:])
    check("builds on Arch" in memory.read(), "the phone reads what the desk remembered", memory.read()[-200:])
    check((memory.MEMORY_PATH.stat().st_mode & 0o777) == 0o600, "the shared memory file is 0600")


def test_job_stream_and_steer() -> None:
    repo = _make_repo("steer-repo")
    jobs.HOME = TMP
    jobs.SYSTEMD_RUN = None
    jobs.J["claude_command"] = ["/bin/sh", "-c", "echo start; sleep 2; echo done"]
    r = client.post("/api/jobs/projects", headers=H, json={"name": "steer", "path": str(repo)})
    check(r.status_code == 200, "allow the steer project", r.text[:200])

    j = jobs.create_job("steer", "claude", "write the first version")
    worktree = Path(j["worktree"])
    check(j["status"] == "running" and worktree.is_dir(), "a long job starts")

    # Live tail: new bytes plus a monotonic offset.
    text, off, job = jobs.log_chunk(j["id"], 0)
    deadline = time.time() + 30
    while "start" not in text and time.time() < deadline:
        time.sleep(0.1)
        text, off, job = jobs.log_chunk(j["id"], 0)
    check("start" in text and off > 0, "log_chunk returns new bytes and an offset", repr(text[:40]))
    text2, off2, _ = jobs.log_chunk(j["id"], off)
    check(text2 == "" or "done" in text2, "reading from an offset does not repeat text")

    # Steer: stop, hand over the worktree, run a fresh turn in the same folder.
    new = jobs.steer_job(j["id"], "make it print done twice")
    old = db.get_job(j["id"])
    check(old["status"] == "steered" and old["worktree"] == "",
          "the old job is steered and no longer owns the tree")
    check(new["id"] != j["id"] and new["worktree"] == str(worktree)
          and new["branch"] == j["branch"] and new["direct"] == 0,
          "the follow-up reuses the worktree and branch", f"{new['worktree']} {new['branch']}")
    prompt = db.get_job(new["id"])["prompt"]
    check("make it print done twice" in prompt and "fresh agent turn" in prompt,
          "the follow-up prompt carries the instruction and framing")
    check("start" in jobs.logs(j["id"]), "the old log is kept after steering")
    check(worktree.is_dir(), "the worktree survives a steer")

    # Cleanup of the old job must not remove the tree the follow-up is using.
    check(jobs.cleanup_job(j["id"]), "the steered job can be removed")
    check(worktree.is_dir() and not db.get_job(j["id"]),
          "removing the steered job keeps the shared tree")

    deadline = time.time() + 60
    fin = None
    while time.time() < deadline:
        jobs.reap()
        fin = db.get_job(new["id"])
        if fin and fin["status"] not in ("starting", "running"):
            break
        time.sleep(0.2)
    check(fin is not None and fin["status"] == "done", "the follow-up finishes", str(fin and fin["status"]))
    check("done" in jobs.logs(new["id"]), "the follow-up has its own log")
    check(jobs.cleanup_job(new["id"]) and not worktree.exists(),
          "cleaning up the follow-up removes the worktree")

    # A direct (new-project) job keeps its folder when steered and cleaned up.
    direct_repo = _make_repo("direct-repo")
    jobs.J["claude_command"] = ["/bin/sh", "-c", "echo direct-start; sleep 2; echo direct-done"]
    r = client.post("/api/jobs/projects", headers=H,
                    json={"name": "directsteer", "path": str(direct_repo)})
    check(r.status_code == 200, "allow the direct project", r.text[:200])
    d = jobs.create_job("directsteer", "claude", "direct first", direct=True)
    time.sleep(0.3)
    dn = jobs.steer_job(d["id"], "direct follow-up")
    check(dn["direct"] == 1 and dn["worktree"] == str(direct_repo),
          "a direct job steers in the same folder")
    deadline = time.time() + 60
    while time.time() < deadline:
        jobs.reap()
        df = db.get_job(dn["id"])
        if df and df["status"] not in ("starting", "running"):
            break
        time.sleep(0.2)
    check(jobs.cleanup_job(dn["id"]), "remove the direct follow-up")
    check(direct_repo.is_dir(), "a direct job's folder is kept after cleanup")

    # log_chunk handles a truncated and a missing log.
    jobs.J["claude_command"] = ["/bin/sh", "-c", "echo abc"]
    q = jobs.create_job("steer", "claude", "quick")
    deadline = time.time() + 60
    while time.time() < deadline:
        jobs.reap()
        if db.get_job(q["id"])["status"] not in ("starting", "running"):
            break
        time.sleep(0.1)
    qtext, qoff, _ = jobs.log_chunk(q["id"], 0)
    check("abc" in qtext, "log_chunk reads a finished job", repr(qtext))
    Path(q["log_path"]).write_text("z")
    ztext, zoff, _ = jobs.log_chunk(q["id"], qoff)
    check(ztext == "z" and zoff == 1, "log_chunk resets when the log shrinks", repr(ztext))
    Path(q["log_path"]).unlink()
    mtext, moff, _ = jobs.log_chunk(q["id"], zoff)
    check(mtext == "" and moff == zoff, "log_chunk is safe when the log is missing")

    # HTTP contract: finished streams end, auth and state errors are mapped.
    body = client.get(f"/api/jobs/{q['id']}/stream", headers=H).text
    check('"status": "done"' in body and "event: end" in body,
          "the stream returns the finished log and ends", body[:120])
    check(client.get("/api/jobs/99999/stream").status_code == 403,
          "the stream needs the tailnet login")
    check(client.get("/api/jobs/99999/stream", headers=L).status_code == 401,
          "the stream needs the token")
    check(client.get("/api/jobs/99999/stream", headers=H).status_code == 404,
          "an unknown job stream is 404")
    check(client.post("/api/jobs/99999/steer", headers=H,
                      json={"instruction": "x"}).status_code == 404, "steering an unknown job is 404")
    check(client.post("/api/jobs/99999/steer", headers=L,
                      json={"instruction": "x"}).status_code == 401, "steering needs the token")
    check(client.post(f"/api/jobs/{q['id']}/steer", headers=H,
                      json={"instruction": "x"}).status_code == 409,
          "steering a finished job is 409")
    check(client.post(f"/api/jobs/{q['id']}/steer", headers=H,
                      json={"instruction": ""}).status_code == 422,
          "an empty instruction is refused")
    check(client.post(f"/api/jobs/{q['id']}/steer", headers=H,
                      json={"instruction": "   "}).status_code == 400,
          "a whitespace instruction is refused")
    check(jobs.cleanup_job(q["id"]), "remove the quick job")


if __name__ == "__main__":
    try:
        test_memory()
        test_scheduled()
        test_reminders()
        test_weather()
        test_library()
        test_peer_messages()
        test_peer_sealed()
        test_peer_reply()
        test_peer_reply_config()
        test_jobs()
        test_job_start()
        test_new_project()
        test_one_memory()
        test_job_stream_and_steer()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    sys.exit(1 if failed else 0)
