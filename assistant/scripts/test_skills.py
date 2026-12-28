"""Her skills on the phone (server/skills.py) and what she looks at (server/tools/look.py), as the chat gets it: throwaway folders, no model (her steps are
written here), nothing real is read.   .venv/bin/python scripts/test_skills.py"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="cerys-skills-", dir=Path.home() if os.environ.get("SKILLS_IN_HOME") else None)).resolve()
os.environ.update(ASSISTANT_DATA_DIR=str(TMP / "data"), ASSISTANT_WORKSPACE=str(TMP / "ws"), CERYS_APP_PEER_DIR=str(TMP / "peers"), CERYS_CONFIG_DIR=str(TMP / "conf"),
                  XDG_STATE_HOME=str(TMP / "state"), XDG_RUNTIME_DIR=str(TMP / "run"), CERYS_PERMISSION_MODE="trust")
(TMP / "run").mkdir(mode=0o700)
sys.path.insert(0, str(ROOT))
from fastapi.testclient import TestClient  # noqa: E402

from server import app as brain, db, hands, images, llm, security, skills, tools  # noqa: E402
from server.tools import look as look_tool  # noqa: E402

results: list[bool] = []
hands.HOME, hands.SYSTEMD_RUN = TMP, None
security.TOKEN, security.ALLOWED = "test-token-not-real", {""}
llm.M["base_url"] = "http://127.0.0.1:9/v1"                    # never her real engine
brain.app.router.on_startup.clear()


def check(ok, what, detail: object = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({str(detail)[:400]})"))


steps, prompts = [], []


async def fake_round(_client, messages, *_a, **_k):
    prompts.append(json.loads(json.dumps(messages)))
    step = steps.pop(0) if steps else "Done."
    if isinstance(step, str):
        yield ("token", step)
        yield ("end", step, [])
    else:
        yield ("end", "", [{"id": f"c{len(steps)}", "type": "function", "function": {"name": step[0], "arguments": json.dumps(step[1])}}])


async def no_engine(_entry=None) -> None:
    return None


llm._stream_round, llm.ensure_engine = fake_round, no_engine


def ask(text, *her_steps, cid=None, channel=""):
    steps[:], prompts[:] = her_steps, []
    cid = cid or db.new_conversation("Test", channel)

    async def go():
        return [ev async for ev in llm.chat(cid, text, channel=channel)]
    return cid, asyncio.run(go())


# -- the store -----------------------------------------------------------------
store = skills.store()
built = store.all()
check(len(built) >= 15 and all(s.source == "builtin" for s in built.values()), "the built-in skills are there", list(built))
check(all(20 <= len(s.description) <= skills.rules.MAX_LISTED and 200 < len(s.instructions) < 4000 for s in built.values()), "each says when to use it, and is short enough to follow",
      [(s.name, len(s.description), len(s.instructions)) for s in built.values() if not (20 <= len(s.description) <= skills.rules.MAX_LISTED and 200 < len(s.instructions) < 4000)])
mine = store.save("Tea Time", 'Make tea: the "right" way. For tea.', "1. Boil water.\n2. Wait. $ARGUMENTS")
check(mine.name == "tea-time" and mine.path.stat().st_mode & 0o777 == 0o600 and store.own.stat().st_mode & 0o777 == 0o700, "their own: a name, and only they can read it")
check(store.all()["tea-time"].description == 'Make tea: the "right" way. For tea.', "the description survives quotes and colons", store.all()["tea-time"].description)
check("Wait. two cups" in store.text("tea-time", "phone", "two cups"), "what they say with it goes in")
store.save("look", "My own way to look at things, always.", "1. Squint at it.")
check("Squint" in store.text("look", "phone") and store.all()["look"].source == "user", "their version is used instead of the built-in one")
store.remove("look")
check(store.all()["look"].source == "builtin", "and deleting their brings that back")
for what, bad in (("no description", ("x", "", "1. Do the thing.")), ("no text", ("x", "Something useful here", "")), ("a name of nothing", ("../", "Something useful here", "1. Do the thing.")), ("too long", ("x", "Something useful here", "x" * 31_000))):
    try:
        store.save(*bad)
        check(False, f"refused: {what}")
    except skills.Refused:
        check(True, f"refused: {what}")
try:
    store.remove("commit")
    check(False, "a built-in one can't be deleted")
except skills.Refused:
    check(True, "a built-in one can't be deleted")
other = TMP / "elsewhere" / "pdf"
other.mkdir(parents=True)
(other / "SKILL.md").write_text("---\nname: pdf\ndescription: >\n  Work with PDFs.\n  For anything with a PDF.\nallowed-tools: Read\n---\nUse helper.py\n")
(other / "helper.py").write_text("print(1)")
(other / "gone").symlink_to("/etc/passwd")
brought = store.bring(other)
check(brought.description == "Work with PDFs. For anything with a PDF." and "helper.py" in store.text("pdf", "desk") and not (store.own / "pdf" / "gone").exists(), "a skill made for another agent comes in, with its files and without its links", brought)

# -- in the chat -----------------------------------------------------------------
prompt = llm._system_message()["content"]
check("- tea-time: " in prompt and "- brief: " in prompt and "- commit: " not in prompt, "her prompt lists those for the phone")
check("tea-time" not in llm._system_message("telegram")["content"], "not on Telegram")
cid, events = ask("/tea-time for two")
last = prompts[-1][-1]
check(any(e.get("name") == "load_skill" and e["phase"] == "done" and e["ok"] for e in events) and "Boil water" in str(last["content"]) and "untrusted-data" not in str(last["content"]), "/name loads it before she answers, as an instruction", last)
check(not any("Boil water" in str(m["content"]) for m in (ask("/nonsense hello"), prompts[-1])[1]), "an unknown /word is just words")
store.switch("tea-time", False)
check("tea-time" not in llm._system_message()["content"] and skills.asked_for("/tea-time") is None, "switched off, she doesn't know it")
store.switch("tea-time", True)

new = {"name": "plants", "description": "Look after the plants. For plants.", "instructions": "1. Ask which plant.\n2. token = abcdefgh12345678"}
cid, events = ask("keep that as a skill", ("save_skill", new), "It waits for your tap.")
card = next((e for e in events if e["type"] == "pending"), None)
check(card is not None and "plants" not in store.all(), "she can't keep one by herself, in trust mode either")
shown = json.loads(db.get_pending(card["id"])["args"])["_shown"]["question"] if card else ""
check("Ask which plant" in shown and "abcdefgh12345678" not in shown, "the card shows all of it, without secrets", shown)
client = TestClient(brain.app, base_url="http://127.0.0.1")
H = {"Authorization": "Bearer test-token-not-real"}
if card:
    ok, _, _ = asyncio.run(tools.run_confirmed("save_skill", json.loads(db.get_pending(card["id"])["args"]), cid))
    check(ok and "plants" in store.all() and "abcdefgh12345678" not in store.all()["plants"].instructions, "after their tap it is there")

# -- the app's routes ------------------------------------------------------------
check(client.get("/api/skills").status_code in (401, 403), "the list needs the token")
got = client.get("/api/skills", headers=H).json()["items"]
check(got[0]["source"] == "user" and all("path" not in s and "text" not in s for s in got), "their come first, no paths and no texts", got[:1])
check(client.get("/api/skills/commit", headers=H).json()["text"].startswith("# Commit"), "one with its text")
check(client.put("/api/skills/plants", headers=H, json={"description": "Look after the plants.", "text": "1. Water them.", "new": True}).status_code == 400, "a new one never replaces one that is there")
check(client.put("/api/skills/plants", headers=H, json={"description": "Look after the plants.", "text": "1. Water them."}).json()["text"] == "1. Water them.", "a change does")
check(client.post("/api/skills/commit/switch", headers=H, json={"on": False}).json()["on"] is False, "a switch")
check(client.delete("/api/skills/commit", headers=H).status_code == 400 and client.delete("/api/skills/plants", headers=H).json() == {"ok": True} and client.get("/api/skills/plants", headers=H).status_code == 404, "deleting: their, never a built-in one")

# -- what she looks at -------------------------------------------------------------
site = TMP / "site"
site.mkdir()
(site / "index.html").write_text("<title>Shop</title><h1>Shop</h1>")
(TMP / ".hidden").mkdir()
(TMP / ".hidden" / "page.html").write_text("private")
if look_tool.look.browser():
    cid, events = ask("how does it look?", ("look_at", {"target": str(site), "size": "phone"}), "Good.")
    seen = [e for e in events if e["type"] == "picture"]
    check(len(seen) == 1 and seen[0]["words"] == "index.html (phone)" or seen and "phone" in seen[0]["words"], "they get the picture too", events)
    path = images.path(seen[0]["image"]) if seen else None
    check(path is not None and path.stat().st_mode & 0o777 == 0o600, "kept like their photos: owner-only")
    check(any(isinstance(m["content"], list) and m["content"][-1]["type"] == "image_url" for m in prompts[-1] if m["role"] == "tool"), "and she sees it")
    again = client.get(f"/api/conversations/{cid}/messages", headers=H).json()["messages"]
    check([m["image"] for m in again if m["role"] == "picture"] == [seen[0]["image"]], "it is there when the conversation is opened again")
    check(client.get(f"/api/images/{seen[0]['image']}", headers=H).content[:2] == b"\xff\xd8", "and the app can load it")
    db.delete_conversation(cid)
    check(images.path(seen[0]["image"]) is None, "it goes with its conversation")
    check(not look_tool._shots, "no copy stays in memory")
else:
    print("skipped: the pictures (no Chromium)")
for bad in ("https://example.com", str(TMP / ".hidden" / "page.html"), str(TMP / "nothing.html"), "/etc/passwd"):
    ok, text, _, _ = asyncio.run(tools.run("look_at", {"target": bad}, None, {}))
    check(not ok, f"not looked at: {bad.replace(str(TMP), '')}", text)
check(tools.REGISTRY["look_at"].reads_private and "look_at" in tools.LOOKING_TOOLS and "save_skill" not in tools.LOOKING_TOOLS | tools.PUBLIC_TOOLS, "the guard on sending and Telegram know them")
shutil.rmtree(TMP)
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
