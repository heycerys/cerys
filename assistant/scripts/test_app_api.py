"""Cerys Desktop's pages in the phone app (server/cerys_app_api.py, cerys_app_unlock.py; Cerys Desktop P97), over the real HTTP API with throwaway Cerys Desktop
state. Never the owner's real one:
    .venv/bin/python scripts/test_app_api.py
"""
import asyncio
import json
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="cerys-cerys-desktop-"))
(TMP / "run").mkdir(mode=0o700)
os.environ.update({
    "ASSISTANT_DATA_DIR": str(TMP / "data"), "ASSISTANT_WORKSPACE": str(TMP / "workspace"), "XDG_STATE_HOME": str(TMP / "state"),
    "XDG_RUNTIME_DIR": str(TMP / "run"), "CERYS_CONFIG_DIR": str(TMP / "cerys"),
})
for name in ("CERYS_APP_STATE_KEY_FILE", "CERYS_APP_STATE_RUNTIME_KEY", "CERYS_APP_PLANNER_DIR"):
    os.environ.pop(name, None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
logging.basicConfig(filename=str(TMP / "all.log"), level=logging.DEBUG, force=True)

from fastapi.testclient import TestClient  # noqa: E402

from server import app as app_module, cerys_app_link, cerys_app_unlock, security, tools  # noqa: E402

PASSWORD, WRONG = "the real desk_app password", "a wrong guess entirely"
results: list[bool] = []


def check(ok: bool, what: str, detail: object = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({str(detail)[:300]})"))


def main() -> None:
    security.TOKEN = "t" * 40
    security.ALLOWED = {"me@x"}
    client = TestClient(app_module.app)
    heads = {"Authorization": f"Bearer {'t' * 40}", "Tailscale-User-Login": "me@x"}
    crypto = cerys_app_link.shared("state_crypto")
    gate = cerys_app_link.shared("auth.entry_gate").EntryGate()
    phone = cerys_app_unlock.phone
    now = [1000.0]
    phone._clock = lambda: now[0]
    said: list[str] = []

    def call(method: str, path: str, body=None, headers=heads):
        security._hits.clear()                      # the rate limit has its own check
        r = client.request(method, "/api/cerys-desktop" + path, headers=headers, json=body)
        said.append(r.text)
        return r

    def forget_backoff():
        gate._clear_attempts()

    def agenda() -> tuple[bool, str]:
        ok, out, *_ = asyncio.run(tools.run("planner_agenda", {"start": "2027-01-05"}, None, {}))
        return ok, out

    check(call("GET", "/state", headers={"Tailscale-User-Login": "me@x"}).status_code == 401, "no token, no answer")
    check(call("POST", "/unlock", {"password": PASSWORD}, {**heads, "Tailscale-User-Login": "you@x"}).status_code == 403, "nor for another login")
    store = cerys_app_link.shared("planner").PlannerStore()
    store.save_event({"title": "Dentist", "start": "2027-01-05T15:00", "end": "2027-01-05T16:00"})
    check(call("GET", "/state").json() == {"app": True, "encryption": "none", "minutes_left": 0, "by": ""}, "without encryption there is nothing to unlock")
    check(agenda()[0], "and her Planner works as before")
    r = call("POST", "/unlock", {"password": PASSWORD})
    check(r.status_code == 403 and "isn't encrypted" in r.text, "an unlock says so", r.text)

    crypto.init_state_key(PASSWORD)
    crypto.unlock_state_key(PASSWORD)
    sealed = store.save_event({"title": "Sealed visit", "start": "2027-01-05T17:00", "end": "2027-01-05T18:00"})
    check(call("GET", "/state").json()["by"] == "computer", "while Cerys Desktop is unlocked on the computer, it is open here too")
    crypto.lock_state()
    check(call("GET", "/state").json()["encryption"] == "locked", "locked on the computer: locked here")
    ok, out = agenda()
    check(not ok and "locked" in out and "Cerys Desktop's data" in out, "she says where to open it", out)

    for bad in (None, 5, "", "x" * 2000, ["a"]):
        r = call("POST", "/unlock", {"password": bad})
        check(r.status_code == 403 and "enter your Cerys Desktop password" in r.text, f"not a password: {str(bad)[:10]}", r.text)
    for raw, code in ((b"not json", 400), (b"[1]", 400), (b'"' + b"x" * 9000 + b'"', 413)):
        security._hits.clear()
        r = client.post("/api/cerys-desktop/unlock", headers=heads, content=raw)
        check(r.status_code == code and b"xxxx" not in r.content, "a broken request is refused without repeating it", r.text)
    check(gate.retry_after() == 0, "none of that counted as a guess")
    r = call("POST", "/unlock", {"password": WRONG})
    check(r.status_code == 429 and "password is wrong; try again in 1 s" in r.text, "a wrong password waits", r.text)
    check(gate.retry_after() > 0, "and the desktop's login waits with it")
    r = call("POST", "/unlock", {"password": PASSWORD})
    check(r.status_code == 429 and "too many" in r.text and phone.key() is None, "even the right one, until the wait is over", r.text)
    forget_backoff()
    gate._record_failure()
    check(call("POST", "/unlock", {"password": PASSWORD}).status_code == 429, "a wrong login on the desktop makes the phone wait")
    forget_backoff()

    r = call("POST", "/unlock", {"password": PASSWORD})
    check(r.status_code == 200 and r.json() == {"app": True, "encryption": "open", "minutes_left": 15, "by": "phone"}, "the right password opens it", r.text)
    ok, out = agenda()
    check(ok and "Sealed visit" in out, "her Planner tools work on the phone", out)
    check(not crypto.runtime_key_path().exists() and crypto.load_runtime_key() is None, "the computer stays locked")
    try:
        store.events("2027-01-05", "2027-01-05")
        check(False, "for every other program too")
    except ValueError:
        check(True, "for every other program too")
    key = phone.key()
    check(key is not None and not [p for p in TMP.rglob("*") if p.is_file() and key in p.read_bytes()], "the key is in no file")
    mine = cerys_app_link.shared("planner").PlannerStore(key=phone.key)
    changed = mine.save_event({**mine.event(sealed["id"]), "title": "Moved visit"}, sealed["id"])
    raw = b"".join(p.read_bytes() for p in (TMP / "state").rglob("*") if p.is_file())
    check(changed["title"] == "Moved visit" and b"Moved visit" not in raw, "what the phone writes is sealed as well")

    now[0] += 14 * 60
    for _ in range(3):
        check(call("GET", "/state").json()["minutes_left"] == 1, "looking at the state isn't use")
    phone.key()
    check(call("GET", "/state").json()["minutes_left"] == 15, "use starts the 15 minutes again")
    now[0] += 15 * 60
    check(phone.key() is None and call("GET", "/state").json()["encryption"] == "locked", "15 minutes without use lock it")
    call("POST", "/unlock", {"password": PASSWORD})
    for _ in range(12 * 5):
        now[0] += 12 * 60
        if phone.key() is None:
            break
    check(phone._key is None and _ == 59, "12 hours lock it, however much it is used", _)

    call("POST", "/unlock", {"password": PASSWORD})
    held = phone._key
    now[0] += 16 * 60
    phone._tick()
    check(phone._key is None and not any(held), "it is dropped and overwritten without anybody asking")
    call("POST", "/unlock", {"password": PASSWORD})
    check(phone._timer is not None and phone._timer.daemon, "a timer watches for that")
    check(call("POST", "/lock").json()["encryption"] == "locked" and phone.key() is None, "lock now")

    real, slow = crypto.unwrap_key, threading.Event()

    def slowly(*a):
        slow.wait(5)
        return real(*a)
    crypto.unwrap_key = slowly
    answer: list = []
    t = threading.Thread(target=lambda: answer.append(_try(phone)))
    t.start()
    time.sleep(0.1)
    check("already running" in str(_try(phone)), "one unlock at a time")
    phone.lock()
    slow.set()
    t.join()
    crypto.unwrap_key = real
    check("locked again" in str(answer[0]) and phone.key() is None, "a lock during an unlock wins", answer)

    whole = crypto.key_path().read_bytes()
    crypto._write_private(crypto.key_path(), b"damaged")
    r = call("POST", "/unlock", {"password": PASSWORD})
    check(r.status_code == 403 and "can't be read" in r.text and gate.retry_after() == 0, "a damaged key file is not a wrong password", r.text)
    crypto._write_private(crypto.key_path(), whole)
    security._hits.clear()
    codes = [client.post("/api/cerys-desktop/unlock", headers=heads, json={"password": ""}).status_code for _ in range(12)]
    check(codes[-1] == 429, "tries are limited per minute as well", codes)

    with TestClient(app_module.app) as live:              # with startup and shutdown
        security._hits.clear()
        live.post("/api/cerys-desktop/unlock", headers=heads, json={"password": PASSWORD})
        check(phone.key() is not None, "open before a restart")
    check(phone._key is None, "a restart locks it")
    check(time.monotonic() <= cerys_app_unlock._clock(), "the clock counts sleep")

    planner()
    overview(now)
    activity()
    logging.shutdown()
    logs = (TMP / "all.log").read_text()
    text = logs + json.dumps(said)
    check("open for the phone" in logs and not any(s in text for s in (PASSWORD, WRONG, key.hex())), "no password or key in a log or an answer")


def planner() -> None:
    """The Planner page's routes, with the desktop's own store beside them."""
    security._hits.clear()
    client = TestClient(app_module.app)
    heads = {"Authorization": f"Bearer {'t' * 40}", "Tailscale-User-Login": "me@x"}
    crypto = cerys_app_link.shared("state_crypto")
    desktop = cerys_app_link.shared("planner").PlannerStore()
    cerys_app_unlock.phone.lock()

    def call(path, body, headers=heads):
        security._hits.clear()
        return client.post("/api/cerys-desktop/planner/" + path, headers=headers, json=body)
    routes = ("events", "event", "event/save", "event/skip", "event/delete", "notes", "note", "note/save", "note/delete")
    check(all(call(x, {}, {"Tailscale-User-Login": "me@x"}).status_code == 401 for x in routes), "every route needs the token")
    crypto.lock_state()
    fits = {"start": "2027-01-01", "end": "2027-01-31", "confirm": True, "id": "x", "event": {}}
    codes = {x: call(x, fits).status_code for x in ("events", "notes", "note/save", "event")}
    check(set(codes.values()) == {423}, "locked is said, not shown as empty", codes)
    crypto.unlock_state_key(PASSWORD)

    made = {"title": "Zahnarzt visit", "start": "2027-01-05T15:00", "end": "2027-01-05T16:00", "location": "Main street"}
    ev = call("event/save", {"event": made}).json()["event"]
    check(desktop.event(ev["id"])["title"] == "Zahnarzt visit", "an event made on the phone is on the desktop")
    got = call("events", {"start": "2027-01-01", "end": "2027-01-31"}).json()
    check("Zahnarzt visit" in [e["title"] for e in got["events"]] and got["unreadable"] == 0 and "root" not in got, "and in the phone's list")
    newer = desktop.save_event({**made, "title": "Moved on the desktop"}, ev["id"], updated=ev["updated"])
    r = call("event/save", {"id": ev["id"], "event": {**made, "title": "Stale"}, "updated": ev["updated"]})
    check(r.status_code == 409 and "changed somewhere else" in r.text and desktop.event(ev["id"])["title"] == "Moved on the desktop", "a stale edit is refused", r.text)
    for path, body in (("event/save", {"id": ev["id"], "event": made}), ("event/skip", {"id": ev["id"], "day": "2027-01-05"}),
                       ("event/delete", {"id": ev["id"], "confirm": True})):
        r = call(path, body)
        check(r.status_code == 409, f"so is one that doesn't say what it saw: {path}", r.text)
    check(call("event/delete", {"id": ev["id"], "updated": newer["updated"]}).status_code == 400, "a delete needs its confirmation")
    check(call("event/delete", {"id": ev["id"], "updated": newer["updated"], "confirm": True}).json()["deleted"], "and works with it")
    weekly = call("event/save", {"event": {**made, "title": "Choir", "repeat": "weekly"}}).json()["event"]
    call("event/skip", {"id": weekly["id"], "day": "2027-01-12", "updated": weekly["updated"]})
    left = [e["day"] for e in call("events", {"start": "2027-01-01", "end": "2027-01-31"}).json()["events"] if e["title"] == "Choir"]
    check(left == ["2027-01-05", "2027-01-19", "2027-01-26"], "one day of a repeat can be taken out", left)

    note = call("note/save", {"title": "Gift ideas", "body": "for <b>Quilliam</b>", "tags": ["home"], "pinned": True}).json()["note"]
    check(desktop.note(note["id"])["body"] == "for <b>Quilliam</b>", "a note made on the phone is on the desktop, as typed")
    check(len(call("notes", {"query": "quilliam"}).json()["notes"]) == 1 == len(call("notes", {"query": "#home"}).json()["notes"]), "search finds it, by word and tag")
    desktop.save_note(note["id"], title="Gift ideas", body="newer", tags=[], pinned=False, rev=note["rev"])
    for body in ({"rev": note["rev"]}, {}):
        r = call("note/save", {"id": note["id"], "title": "x", "body": "stale", **body})
        check(r.status_code == 409 and desktop.note(note["id"])["body"] == "newer", "a stale note is refused", r.text)
    check(call("note/delete", {"id": note["id"], "rev": note["rev"], "confirm": True}).status_code == 409, "and a stale delete")
    big = call("note/save", {"title": "Long", "body": "\u00e9\"" * 170_000})
    check(big.status_code == 200, "the biggest note the desktop takes fits", big.text[:200])
    check(call("note/save", {"title": "Long", "body": "x" * 600_000}).status_code == 400, "a bigger one is refused by the store")
    check(call("note/save", {"title": "Long", "body": "x" * 4_100_000}).status_code == 413, "and a huge request before that")
    for path, body in (("event/save", {"event": {"title": ""}}), ("events", {"start": "x", "end": "y"}), ("note", {"id": "../../etc/passwd"}),
                       ("events", {"start": "2020-01-01", "end": "2030-01-01"}), ("event/save", {"event": [1]}), ("note/save", {"body": 5})):
        r = call(path, body)
        check(r.status_code == 400 and "/" not in r.json()["detail"], f"a wrong value is explained: {path}", r.text)
    real = os.environ["XDG_STATE_HOME"]
    os.environ["CERYS_APP_PLANNER_DIR"] = "/proc/nowhere"
    r = call("note/save", {"title": "x"})
    check(r.status_code == 400 and "/proc" not in r.text, "an error never names a folder", r.text)
    del os.environ["CERYS_APP_PLANNER_DIR"]
    assert os.environ["XDG_STATE_HOME"] == real
    codes = [client.post("/api/cerys-desktop/planner/note/delete", headers=heads, json={}).status_code for _ in range(62)]
    check(codes[-1] == 429, "changes are limited per minute")

    crypto.lock_state()
    call("../unlock", {"password": PASSWORD})
    check(call("events", {"start": "2027-01-01", "end": "2027-01-31"}).status_code == 200 and not crypto.runtime_key_path().exists(),
          "with the phone's unlock the page works while the computer is locked")
    sealed = b"".join(p.read_bytes() for p in (TMP / "state").rglob("*") if p.is_file() and p.suffix == ".enc")
    check(b"Quilliam" not in sealed and b"Choir" not in sealed, "and the files stay sealed")
    logs = (TMP / "all.log").read_text() + json.dumps([dict(r) for r in db_rows()])
    check(not any(w in logs.lower() for w in ("zahnarzt", "quilliam", "choir", "gift ideas")), "nothing typed is in a log or the chat database")
    desk_app = Path(os.environ.get("CERYS_APP_ROOT") or Path(__file__).resolve().parents[2]) / "apps/cockpit/ui/src/lib/planner.js"
    web = Path(app_module.WEB)
    check(not desk_app.exists() or desk_app.read_bytes() == (web / "planner-dates.js").read_bytes(), "the date logic is Cerys Desktop's own file")
    words = desk_app.with_name("tasks.js")
    check(not words.exists() or words.read_bytes() == (web / "planner-tasks.js").read_bytes(), "the words of the tasks are Cerys Desktop's own file")
    shell = (web / "sw.js").read_text()
    page = (web / "index.html").read_text()
    version = shell.split("cerys-shell-")[1].split("'")[0]
    check(all(f"/{f}?v={version}" in shell for f in ("app.js", "app-data.js", "planner.js", "overview.js", "models.js", "activity.js", "planner-dates.js", "tasks.js", "planner-tasks.js", "styles.css"))
          and f"/planner.js?v={version}" in page and f"planner-dates.js?v={version}" in (web / "planner.js").read_text()
          and f"/tasks.js?v={version}" in (web / "planner.js").read_text() and f"planner-tasks.js?v={version}" in (web / "tasks.js").read_text(), "one version everywhere")
    code = "".join((web / f).read_text() for f in ("planner.js", "tasks.js", "planner-tasks.js", "overview.js", "models.js", "activity.js", "app-data.js"))
    check(not any(x in code for x in ("innerHTML", "localStorage", "sessionStorage", "indexedDB", "insertAdjacentHTML")), "the page stores nothing and writes no HTML")


def overview(now: list) -> None:
    from server import cerys_app_api, db, llm
    client = TestClient(app_module.app)
    heads = {"Authorization": f"Bearer {'t' * 40}", "Tailscale-User-Login": "me@x"}
    crypto, egress = cerys_app_link.shared("state_crypto"), cerys_app_link.shared("egress")
    os.environ.pop("CERYS_APP_THINKTANK_ROOT", None)
    from unittest import mock
    (TMP / "beside/think-tank/data").mkdir(parents=True)
    (TMP / "beside/think-tank/data/run.lock").write_text(json.dumps({"pid": os.getpid()}))
    with mock.patch.object(cerys_app_api, "ROOT", TMP / "beside/assistant"):
        check(cerys_app_api._held("run.lock") == {"pid": os.getpid()}, "the Think Tank is found beside her own folder when nothing says where it is")
    os.environ["CERYS_APP_THINKTANK_ROOT"] = str(TMP / "tank")
    status = {"loaded": False, "name": "local-model"}

    async def model():
        if isinstance(status, Exception):
            raise status
        return status
    real_status, llm.model_status = llm.model_status, model

    async def no_card():
        return None
    real_gpu, cerys_app_api._gpu_memory = cerys_app_api._gpu_memory, no_card

    def get() -> dict:
        security._hits.clear()
        r = client.get("/api/cerys-desktop/overview", headers=heads)
        assert r.status_code == 200, r.text
        return r.json()
    try:
        check(client.get("/api/cerys-desktop/overview", headers={"Tailscale-User-Login": "me@x"}).status_code == 401, "the overview needs the token")
        cerys_app_unlock.phone.lock()
        crypto.lock_state()
        data = get()
        check(data["next"] == {"locked": True, "events": []} and data["computer"]["sent"]["locked"], "locked parts say so")
        check(data["running"] == [] and not data["running_unknown"] and data["model"] == {"name": "local-model", "leaves": "", "state": "asleep"}, "the rest is there", data)
        check(data["computer"]["disk"]["total"] > 0 and data["computer"]["gpu"] is None, "a computer without that card has no line for it")

        cerys_app_unlock.phone.unlock(PASSWORD)
        desk = cerys_app_link.shared("planner").PlannerStore(key=cerys_app_unlock.phone.key)
        from datetime import datetime, timedelta
        soon, past = datetime.now() + timedelta(hours=30), datetime.now() - timedelta(hours=30)
        for title, at in (("Coming up", soon), ("Long over", past)):
            desk.save_event({"title": title, "start": f"{at:%Y-%m-%dT%H:%M}", "end": f"{at + timedelta(minutes=30):%Y-%m-%dT%H:%M}", "details": "private details"})
        today = f"{datetime.now():%Y-%m-%d}"
        desk.save_event({"title": "Over since midnight", "start": f"{today}T00:00", "end": f"{today}T00:01"})
        titles = [e["title"] for e in get()["next"]["events"]]
        check("Coming up" in titles and not any("ver" in t for t in titles) and "private details" not in json.dumps(get()), "the next events, titles and times only", titles)
        for _ in range(4):
            now[0] += 5 * 60
            state = get()["next"]["locked"]
        check(state is True, "a page that refreshes by itself doesn't keep the data open")

        status.update(loaded=True, api=True, name="Far One", leaves="api.example.com")
        check(get()["model"] == {"name": "Far One", "leaves": "api.example.com", "state": "ready"}, "a model elsewhere says where")

        run = TMP / "run" / "cerys-desktop" / "running.json"
        run.parent.mkdir(mode=0o700, exist_ok=True)

        def cockpit(at: float, *rows):
            run.write_text(json.dumps({"at": at, "running": rows}))
            return get()
        rows = [{"name": "garden", "label": "Garden", "tab": "garden"}, {"name": "shed", "label": "Shed", "tab": "shed"}]
        real_addons, cerys_app_link.addons = cerys_app_link.addons, lambda: rows              # not what this computer's Cerys Desktop happens to have
        scan = {"kind": "garden", "state": "running", "progress": 40, "started_at": "2026-12-21T10:00:00Z", "target": "secret.example"}
        got = cockpit(time.time(), scan, {"kind": "shed", "state": "paused"}, {"kind": "evil", "state": "running"})["running"]
        check([(r["kind"], r["state"]) for r in got] == [("garden", "running"), ("shed", "paused")] and got[0]["name"] == "Garden" and "secret" not in json.dumps(got), "what the cockpit's add-ons run", got)
        got = cockpit(time.time() - 120, scan)["running"]
        check(got[0]["state"] == "unknown" and got[0]["progress"] is None, "an old report is unknown, not running", got)
        run.write_text("{broken")
        data = get()
        check(data["running_unknown"] and data["model"]["name"] == "Far One" and data["computer"]["disk"], "a broken one hides nothing else")
        run.unlink()
        cerys_app_link.addons = real_addons

        locks = TMP / "tank" / "data"
        locks.mkdir(parents=True)
        held = {"run_id": "r1", "industry": "secret industry", "where": "here", "started_at": "2026-12-21T09:00:00+00:00"}
        (locks / "run.lock").write_text(json.dumps({**held, "pid": os.getpid()}))
        (locks / "council.lock").write_text(json.dumps({**held, "pid": 2**22 - 7}))
        got = get()["running"]
        check([r["kind"] for r in got] == ["thinktank"] and "secret" not in json.dumps(got), "a Think Tank run; one that crashed isn't running", got)
        (locks / "run.lock").write_text("")
        db._q("INSERT INTO jobs(created, started, project, agent, prompt, status) VALUES (?,?,?,?,?,?)", (time.time(), time.time(), "garden", "claude", "secret prompt", "running"))
        got = get()["running"]
        check([(r["kind"], r["name"]) for r in got] == [("job", "garden, claude")] and "secret" not in json.dumps(got), "a coding job, without its prompt", got)

        crypto.unlock_state_key(PASSWORD)
        before = get()["computer"]["sent"]["count"]
        egress.record(destination="api.example.com:443", purpose="test.call", data_class="private")
        egress.record(destination="api.example.com:443", purpose="test.call", data_class="private",
                      at=datetime.now().astimezone() - timedelta(hours=25))
        data = get()
        check(data["computer"]["sent"] == {"locked": False, "count": before + 1} and "example" not in json.dumps(data["computer"]), "what left today is counted", data["computer"])
        status = RuntimeError("boom with details")
        data = get()
        check(data["model"] is None and data["running"] and "boom" not in json.dumps(data), "a part that fails is unknown, and says nothing more")
    finally:
        llm.model_status, cerys_app_api._gpu_memory = real_status, real_gpu
        crypto.lock_state()


def activity() -> None:
    """The Activity page: what the Think Tank and Cerys Desktop's add-ons found, and what must stay home."""
    from types import SimpleNamespace

    import fake_activity as fake

    from server import cerys_app_api

    def broken(line, day):
        raise RuntimeError("boom /home/someone")
    made_up = {"garden": SimpleNamespace(DOING="The garden grows.", activity=lambda line, day: [["item", line(fake.HOSTILE), [[day("2026-12-20T10:00:00Z"), False]]], ["row", "Beds", 3]]),
               "shed": SimpleNamespace(DOING="", activity=broken), "attic": None}
    real = cerys_app_link.addons, cerys_app_link.addon
    cerys_app_link.addons = lambda: [{"name": n, "label": n.title(), "tab": n} for n in made_up]
    cerys_app_link.addon = lambda name, module: made_up[name]
    path_before = list(sys.path)
    fake.fill(TMP / "activity")
    check(sys.path[:len(path_before)] == path_before, "Cerys Desktop's readers come last on the path, so they shadow nothing")
    client = TestClient(app_module.app)
    heads = {"Authorization": f"Bearer {'t' * 40}", "Tailscale-User-Login": "me@x"}
    crypto = cerys_app_link.shared("state_crypto")

    def get(status: int = 200) -> dict:
        security._hits.clear()
        r = client.get("/api/cerys-desktop/activity", headers=heads)
        assert r.status_code == status, r.text
        return r.json()

    def run(run_id, status: int = 200) -> dict:
        security._hits.clear()
        r = client.post("/api/cerys-desktop/activity/run", headers=heads, json={"id": run_id})
        assert r.status_code == status, r.text
        return r.json()
    only_login = {"Tailscale-User-Login": "me@x"}
    check(client.get("/api/cerys-desktop/activity", headers=only_login).status_code == 401
          and client.post("/api/cerys-desktop/activity/run", headers=only_login, json={"id": fake.RUN}).status_code == 401, "activity needs the token")
    cerys_app_unlock.phone.lock()
    crypto.lock_state()
    check("locked" in get(423)["detail"] and "locked" in run(fake.RUN, 423)["detail"], "a locked Cerys Desktop closes all of it")
    cerys_app_unlock.phone.unlock(PASSWORD)
    data = get()
    dead, done = data["tank"]["runs"]
    check(done["status"] == "completed" and done["top"][0] == {"title": fake.HOSTILE, "score": 7.9} and (done["kept"], done["cut"]) == (3, 1), "a run with its best ideas", done)
    check(dead["status"] == "stopped" and dead["progress"] is None, "a run whose process died isn't running", dead)
    (TMP / "activity/tank/data/run.lock").write_text(json.dumps({"run_id": fake.DEAD, "pid": os.getpid(), "industry": "harbours"}))
    live = get()
    check(live["tank"]["runs"][0]["status"] == "running" and live["tank"]["runs"][0]["stage"] == "Critic"
          and [r["kind"] for r in live["running"]] == ["thinktank"], "one that lives is", live["tank"]["runs"][0])
    council = data["tank"]["councils"][0]
    check(council["verdict"] == "Adopt with changes" and council["against"] == "Meters differ" and council["changes"] == ["Ask ten farms first"], "a council's verdict", council)
    detail = run(fake.RUN)
    check([i["status"] for i in detail["ideas"]] == ["top", "top", "survivor", "cut"] and detail["ideas"][0]["score"] == 7.9
          and detail["all_predictions"][0]["confidence"] == 0.62, "one run: ideas and predictions")
    garden, shed = data["addons"]
    check((garden["label"], garden["doing"]) == ("Garden", "The garden grows.") and garden["blocks"][0][:2] == ["item", fake.HOSTILE] and garden["blocks"][1] == ["row", "Beds", 3],
          "an add-on's page is what it says itself; one without a page has none", data["addons"])
    check("Dec 20" in garden["blocks"][0][2][0][0], "and it is given the day in the owner's time", garden["blocks"])
    check(shed["blocks"] is None and data["tank"]["runs"] and "boom" not in json.dumps(data), "a part that fails hides nothing else")
    cerys_app_link.addons = lambda: []
    check(get()["addons"] == [], "a copy without add-ons has only the Think Tank")
    everything = json.dumps([data, live, detail])
    check(not [s for s in fake.SECRETS if s in everything] and "target-person" not in everything, "no secret, file or competitor's address comes out",
          [s for s in fake.SECRETS if s in everything])
    for bad, code in ((None, 400), ("", 400), ("x" * 65, 400), ([1], 400), ("../../etc", 404)):
        check(run(bad, code)["detail"], f"a wrong run is refused: {str(bad)[:12]}")

    cerys_app_link.addons, cerys_app_link.addon = real
    ends = cerys_app_unlock.phone._ends_idle
    now_before = ends
    cerys_app_unlock.phone._ends_idle = ends - 5
    get()
    check(cerys_app_unlock.phone._ends_idle == ends - 5, "the page's own refresh doesn't keep the data open")
    run(fake.RUN)
    check(cerys_app_unlock.phone._ends_idle >= now_before, "opening a run does count as use")
    cerys_app_unlock.phone.lock()
    logs = (TMP / "all.log").read_text()
    check(not any(w in logs for w in ("small farms", "harbours", "Lab check", "target-person")), "nothing from it is in the log")


def db_rows():
    from server import db
    return [*db._q("SELECT * FROM messages").fetchall(), *db._q("SELECT * FROM tool_log").fetchall()]


def _try(phone):
    try:
        return phone.unlock(PASSWORD)
    except cerys_app_unlock.UnlockError as err:
        return err


if __name__ == "__main__":
    try:
        main()
    finally:
        shutil.rmtree(TMP, ignore_errors=True)
    failed = results.count(False)
    print(f"\n{len(results) - failed}/{len(results)} passed")
    sys.stdout.flush()
    os._exit(1 if failed else 0)                          # past the speech library's crash at exit
