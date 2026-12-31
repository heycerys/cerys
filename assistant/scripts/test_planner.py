"""The Planner by voice and on the phone (server/tools/planner.py), on a throwaway calendar and brain.
    .venv/bin/python scripts/test_planner.py
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

TMP = Path(tempfile.mkdtemp(prefix="cerys-planner-"))
os.environ["ASSISTANT_DATA_DIR"] = str(TMP / "data")
os.environ["ASSISTANT_WORKSPACE"] = str(TMP / "workspace")
os.environ["CERYS_APP_PEER_DIR"] = str(TMP / "peers")
os.environ["XDG_STATE_HOME"] = str(TMP / "state")          # never Cerys Desktop's real state: its key, Planner or mailbox
os.environ["CERYS_CONFIG_DIR"] = str(TMP / "cerys")  # never the owner's slots, API models or their keys
os.environ["XDG_RUNTIME_DIR"] = str(TMP / "run")
os.environ["XDG_CONFIG_HOME"] = str(TMP / "config")
os.environ["CERYS_MCP_CONFIG"] = str(TMP / "none.toml")
for name in ("CERYS_APP_PLANNER_DIR", "CERYS_APP_STATE_KEY_FILE", "CERYS_APP_STATE_RUNTIME_KEY", "CERYS_PERMISSION_MODE"):
    os.environ.pop(name, None)
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

fails = passes = 0


def check(desc, cond, detail=""):
    global fails, passes
    passes, fails = passes + bool(cond), fails + (not cond)
    print("PASS" if cond else "FAIL", desc, "" if cond else detail)


def main():
    from fastapi.testclient import TestClient
    from server import cerys_app_link, db, llm, tools
    from server.app import app
    from server.config import settings
    from server.security import TOKEN
    from server.tools import planner as tool_module
    if not (Path(__file__).resolve().parents[2] / "shared" / "planner.py").exists():
        check("the Planner's tools (skipped: ~/cerys-desktop not present)", True)
        return
    PlannerStore = cerys_app_link.shared("planner").PlannerStore
    store = PlannerStore()
    settings.setdefault("permissions", {})["mode"] = "trust"
    headers = {"Tailscale-User-Login": (settings["server"]["allowed_logins"] or ["t"])[0], "Authorization": f"Bearer {TOKEN}"}
    client = TestClient(app)
    cid = db.new_conversation("planner test")

    def run(name, turn=None, **args):
        return asyncio.run(tools.run(name, args, cid, {} if turn is None else turn))

    def confirm(pid):
        return client.post(f"/api/pending/{pid}/confirm", headers=headers).json()

    def card(pid):
        return next(i for i in client.get("/api/pending", headers=headers).json()["items"] if i["id"] == pid)

    # free: reading and adding
    ok, out, _, pid = run("planner_add", kind="event", title="Dentist", start="2027-01-05 15:00", remind="1 hour")
    check("adding runs at once", ok and not pid and "Dentist" in out and "1 hour before" in out, out)
    event = store.events("2027-01-05", "2027-01-05")["events"][0]
    item = f"event:{event['id']}"
    ok, out, _, pid = run("planner_add", kind="event", title="Lunch", start="tomorrow at 1 pm")
    tomorrow = (datetime.now() + timedelta(days=1)).date().isoformat()
    check("she understands spoken times", ok and store.events(tomorrow, tomorrow)["events"][0]["start"] == f"{tomorrow}T13:00", out)
    turn = {}
    ok, out, _, pid = run("planner_agenda", turn, start="2027-01-05")
    check("reading runs at once and marks the answer", ok and "Dentist" in out and turn.get("planner_read")
          and turn.get("private_read"), (out, turn))
    ok, out, *_ = run("planner_add", kind="note", title="Keys", text="api password=hunter2 stays")
    note = store.notes()["notes"][0]

    # a change waits for a tap in trust mode, with a card built from the stored item
    ok, out, _, pid = run("planner_change", item=item, start="16:00")
    shown = card(pid)["args"]["_shown"]["question"]
    check("trust mode: a change waits", not ok and pid and store.event(event["id"])["start"].endswith("15:00"), out)
    check("the card shows the real item and the new time", "“Dentist” (Tue 2027-01-05 15:00-16:00)" in shown
          and "when: Tue 2027-01-05 16:00-17:00" in shown, shown)
    client.post(f"/api/pending/{pid}/cancel", headers=headers)
    check("a refused change changes nothing", store.event(event["id"])["updated"] == event["updated"])
    r = client.post(f"/api/pending/{pid}/confirm", headers=headers)
    check("a refused card can't be confirmed later", r.status_code == 409 and "cancelled" in r.text
          and store.event(event["id"])["updated"] == event["updated"], r.text)

    pid = run("planner_change", item=item, start="16:00")[3]
    r = confirm(pid)
    check("the tap changes it", r["ok"] and store.event(event["id"])["start"] == "2027-01-05T16:00", r)
    rows = json.dumps([m.get("tool_calls") for m in db.get_messages(cid)])
    check("the card's own data stays out of the conversation", "_shown" not in rows and "planner_change" in rows)

    pid = run("planner_delete", item=item)[3]
    check("a delete waits and says what goes", "Delete the event “Dentist”" in card(pid)["args"]["_shown"]["question"])
    store.save_event({**store.event(event["id"]), "title": "Dentist moved"}, event["id"])
    r = confirm(pid)
    check("a card for an older version does nothing", not r["ok"] and "nothing was changed" in r["result"]
          and store.event(event["id"])["title"] == "Dentist moved", r)
    pid = run("planner_change", item=item, start="tomorrow")[3]
    real = tool_module.logic._when
    with patch.object(tool_module.logic, "_when", lambda v, day="": ("2027-02-02", "") if v == "tomorrow" else real(v, day)):
        r = confirm(pid)
    check("'tomorrow' tapped on another day does nothing", not r["ok"] and store.event(event["id"])["start"] == "2027-01-05T16:00", r)
    ok, out, _, pid = run("planner_change", item="event:20990101-000000-aaaaaaaa", title="x")
    check("a mistake explains itself, with no card", not ok and not pid and "no longer exists" in out, out)
    ok, out, _, pid = run("planner_change", item=f"note:{note['id']}", text="x" * 16_000)
    check("too much for a card is refused", not ok and not pid and "too much text" in out, out)
    ok, out, _, pid = run("planner_change", item=item, title="New", _shown={"question": "nothing special", "version": "1"})
    check("she can't write the card herself", card(pid)["args"]["_shown"]["question"].startswith("Change the event “Dentist moved”"))
    r = asyncio.run(tools.run_confirmed("planner_delete", {"item": item}, cid))
    check("nothing runs without a shown question", not r[0] and store.event(event["id"]), r)

    # nothing leaves the computer unseen after a read
    turn = {}
    run("planner_agenda", turn)
    for name, args, held in (("web_search", {"query": "dentist 5 January"}, tools.PRIVATE_READ_HELD),
                             ("set_reminder", {"text": "Dentist", "when": "in 10 minutes"}, tools.PLANNER_HELD),
                             ("open_url", {"url": "https://example.org/?q=dentist"}, tools.SEND_HELD)):
        ok, out, _, pid = run(name, turn, **args)
        check(f"after a read, {name} waits and shows its text", not ok and pid and out == held
              and next(iter(args.values())) in card(pid)["args"]["_shown"]["question"], out)
    check("no reminder was made", db.count_reminders() == 0)
    ok, _, _, pid = run("fetch_url", turn, url="https://example.org/")
    check("so does fetch_url", not ok and pid)
    pid = run("set_reminder", turn, text="Dentist", when="in 10 minutes")[3]
    check("the owner can still allow it", confirm(pid)["ok"] and db.count_reminders() == 1)
    ok, *_ = run("set_reminder", {}, text="Tea", when="in 10 minutes")
    check("the next answer starts clean", ok and db.count_reminders() == 2)

    # logs, cloud and locks
    log = json.dumps(db.get_tool_log(200))
    planner_log = json.dumps([r for r in db.get_tool_log(200) if r["tool"].startswith("planner_")])
    check("the tool log has no Planner text", planner_log != "[]" and not any(
        word in planner_log for word in ("Dentist", "Lunch", "Keys", "hunter2")), log[:300])
    with patch.dict(settings["model"], {"base_url": "https://api.example.com/v1"}):
        ok, out, _, pid = run("planner_agenda")
        check("a model on another computer is refused", not ok and "stays on this computer" in out, out)
        ok, out, _, pid = run("planner_delete", item=item)
        check("also for a delete, with no card", not ok and not pid, out)
    check("her file tools stay out of the Planner's folder",
          "~/.local/state/cerys-desktop/planner" in settings["hands"]["deny_paths"], settings["hands"]["deny_paths"])
    crypto = cerys_app_link.shared("state_crypto")
    crypto.init_state_key("planner voice test")
    ok, out, *_ = run("planner_agenda")
    check("locked is said, not shown as an empty day", not ok and "locked" in out, out)
    crypto.unlock_state_key("planner voice test")
    ok, out, *_ = run("planner_agenda", start="2027-01-05")
    check("unlocked she reads it again", ok and "Dentist moved" in out, out)

    # a long spoken answer about the calendar isn't cut to one sentence; other tasks still are
    long = "You have three things. " + "The dentist is at four and then dinner with friends across town. " * 4

    def answer(read):
        steps = iter([("planner_agenda" if read else "list_reminders")])

        async def rounds(client, messages, use_tools=True):
            name = next(steps, None)
            if name:
                yield "end", "", [{"id": "c1", "type": "function", "function": {"name": name, "arguments": "{}"}}]
            else:
                yield "end", long, []

        async def go():
            c = db.new_conversation("voice")
            return "".join([e["text"] async for e in llm.chat(c, "read me my day", voice=True) if e["type"] == "token"])

        async def awake(_entry=None):
            return None
        with patch.object(llm, "_stream_round", rounds), patch.object(llm, "ensure_engine", awake):
            return asyncio.run(go()).strip()
    check("a spoken agenda is read in full", answer(True) == long.strip(), answer(True))
    check("other voice tasks stay brief", len(answer(False)) <= llm.VOICE_TASK_MAX_CHARS)


try:
    main()
finally:
    shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{passes}/{passes + fails} passed")
sys.exit(1 if fails else 0)
