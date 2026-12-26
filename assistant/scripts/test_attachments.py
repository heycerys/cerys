"""Files she makes in the chat: names, limits, permissions, the way to the phone, deletion with the conversation, and that there is a file when she says so.
Also the small things around an answer: Try again, searching the conversations, the sources.
Throwaway data, no model (her answers are made up here).    .venv/bin/python scripts/test_attachments.py
"""
import asyncio
import json
import os
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="cerys-attachments-"))
HOME = TMP / "home"
HOME.mkdir()
os.environ.update(HOME=str(HOME), ASSISTANT_DATA_DIR=str(TMP / "data"), ASSISTANT_WORKSPACE=str(TMP / "ws"), CERYS_APP_PEER_DIR=str(TMP / "peers"), CERYS_CONFIG_DIR=str(TMP / "conf"),
                  XDG_STATE_HOME=str(TMP / "state"), CERYS_DESK_CACHE=str(TMP / "desk"), CERYS_PERMISSION_MODE="trust")
sys.path.insert(0, str(ROOT))

from fastapi.testclient import TestClient  # noqa: E402

from server import app as brain, attachments, db, llm, retention, security  # noqa: E402

security.TOKEN, security.ALLOWED = "test-token-not-real", {"tester"}
brain.app.router.on_startup.clear()
client = TestClient(brain.app)
H = {"Tailscale-User-Login": "tester", "Authorization": "Bearer test-token-not-real"}
STORE, words, results = attachments.STORE, attachments.words, []


def check(ok, what, detail="") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({str(detail)[:600]})"))


def refused(fn, *a, **k) -> str:
    try:
        fn(*a, **k)
    except attachments.Refused as e:
        return str(e)
    return ""


def names() -> None:
    clean = lambda n, **k: attachments.rules.clean_name(n, attachments.is_excluded, **k)  # noqa: E731
    got = [clean(n) for n in ("notes.md", "a/b/list.csv", "../../etc/x.txt", "..\\y.md", " two  words .txt ", "plain", "Dockerfile", ".gitignore", "a\x00b\nc.txt", "x\u202etxt.md", 'q"<>.md', "né 😀.md")]
    check(got == ["notes.md", "list.csv", "x.txt", "y.md", "two words .txt", "plain.txt", "Dockerfile", ".gitignore", "abc.txt", "xtxt.md", "q.md", "né 😀.md"], "names are plain names, without folders or tricks", got)
    check(all(refused(clean, n) for n in (".env", "id_rsa", "my-secret.txt", "passwords.csv", "keys/server.key", ".ssh.pem", "", "..", "/")), "names that hold secrets are refused, and no name at all")
    check(all("aren't text" in refused(clean, n) for n in ("a.pdf", "b.DOCX", "c.zip", "d.png")) and clean("a.pdf", written=False) == "a.pdf", "a kind she can't write is refused, a file that exists may be any kind")
    long = clean("x" * 300 + ".csv")
    check(len(long) == 100 and long.endswith(".csv"), "a long name keeps its ending", long)


def limits() -> None:
    attachments.begin()
    check("empty" in refused(attachments.make, "a.txt", " \n"), "an empty file is refused")
    check("too big" in refused(attachments.make, "a.txt", "x" * 1_000_001), "a file has a limit")
    was, STORE.max_total = STORE.max_total, 100
    check("no room" in refused(attachments.make, "a.txt", "x" * 101), "and so have all of them together")
    STORE.max_total = was
    attachments._made.set(None)
    check(refused(attachments.make, "a.txt", "x") and not STORE.everything(), "outside a conversation nothing is kept", STORE.everything())
    made = attachments.begin()
    meta = attachments.make("a.txt", "héllo")
    p = STORE.path(meta["id"])
    check(made == [meta] and meta["size"] == 6 and p.read_text() == "héllo", "a file is kept as it is", meta)
    check(oct(p.stat().st_mode)[-3:] == "600" and oct(STORE.folder.stat().st_mode)[-3:] == "700" and "a.txt" not in p.name, "only the owner can read it, under a random name")
    check(STORE.path("../assistant.db") is None and STORE.path("a" * 31) is None and STORE.path(None) is None, "nothing else can be asked for")
    os.symlink(TMP / "data" / "assistant.db", STORE.folder / ("b" * 32))
    check(STORE.path("b" * 32) is None, "nor through a link")
    (STORE.folder / ("b" * 32)).unlink()
    check(STORE.sweep(set()) == 0 and STORE.path(meta["id"]), "a new file waits for its message")
    os.utime(p, (time.time() - 9999,) * 2)
    check(STORE.sweep({meta["id"]}) == 0 and STORE.sweep(set()) == 1 and not STORE.everything(), "an old one that belongs to no message goes")


SEEN: list[list[dict]] = []


def answers(*rounds):
    """Her model, made up: each round is the text she writes, or (tool, arguments)."""
    left = list(rounds)

    async def stream(_client, messages, use_tools=True, api=None):
        SEEN.append(json.loads(json.dumps(messages)))
        r = left.pop(0)
        if isinstance(r, tuple):
            yield ("round", "", [{"id": f"c{len(left)}", "type": "function", "function": {"name": r[0], "arguments": json.dumps(r[1])}}])
        else:
            for k in range(0, len(r), 7):
                yield ("token", r[k:k + 7])
            yield ("round", r, [])
    llm._stream_round = stream


def ask(text, *rounds, cid=None, voice=False) -> tuple[int, list[dict], str]:
    cid = cid or db.new_conversation()
    llm._last_user.clear()                      # these come faster than anybody types: not the same sentence heard twice
    answers(*rounds)

    async def run():
        return [ev async for ev in llm.chat(cid, text, voice=voice)]
    events = asyncio.run(run())
    return cid, events, "".join(e["text"] for e in events if e["type"] == "token")


files = lambda events: [e for e in events if e["type"] == "attachment"]  # noqa: E731


def asked_for() -> None:
    yes = {"make me a file with 10 dinner ideas": "10-dinner-ideas.txt", "Hey Cerys, can you create a csv of my books?": "books.csv", "write me a markdown file about the moon landing": "moon-landing.md",
           "make a file named todo.md with three things": "todo.md", "please turn this into a csv": "from-cerys.csv", 'write that down as a txt file called "my plan"': "my plan.txt", "create a json file with two users": "two-users.json",
           "Can you make me a short packing list for a weekend in the mountains? I want it as a file.": "packing-list-weekend-mountains.txt", "make a file about owls. Keep it short!": "owls.txt", "can you export the table as a CSV file": "table.csv"}
    got = {t: (words.read(t) or {}).get("name") for t in yes}
    check(got == yes, "plain words for a file are understood", {t: g for t, g in got.items() if g != yes[t]})
    no = ["how do I make a file in linux", "create a file in ~/projects/x with hello", "make a file called a.txt in my notes folder", "write me a python function", "send me the file from my projects", "what's in this file", "make files", "save the file",
          "write a file system in rust", "make a file server", "put the csv on my desktop", "make a calendar event for friday", "make a json object with two users", "don't make a file", ""]
    check(not [t for t in no if words.read(t)], "and anything else is hers to answer", [t for t in no if words.read(t)])
    check(words.read("make a file called x.txt with hello", along=True) is None and words.read("make me a csv I can take with me", along=True), "in the Repls only what they want to take along")

    cid, ev, said = ask("make me a csv file with two planets", "Here you are:\n```csv\nname,moons\nMars,2\nEarth,1\n```\n")
    f = files(ev)
    check(len(f) == 1 and f[0]["name"] == "two-planets.csv" and STORE.path(f[0]["id"]).read_text() == "name,moons\nMars,2\nEarth,1\n", "asked for a file: her answer is the file, without the fence", ev)
    check(said == "Here you are:" and "Mars" not in said, "and what is in it isn't in the chat as well", said)
    check([(e["phase"], e["name"]) for e in ev if e["type"] == "tool"] == [("start", "make_attachment"), ("done", "make_attachment")] and "two-planets.csv" in [e for e in ev if e["type"] == "tool"][0]["status"], "it shows what she is doing")
    check("made it" not in said and "two-planets.csv" in SEEN[-1][-1]["content"] and "whole final answer" in SEEN[-1][-1]["content"], "she was told what to write")
    rows = db.get_messages(cid)
    check([r["role"] for r in rows] == ["user", "assistant", "tool", "assistant"] and "Mars" in rows[1]["tool_calls"][0]["function"]["arguments"] and "Mars" not in rows[2]["content"], "the conversation has the real call, and one line about the file", rows)
    check("System note: they asked" not in rows[0]["content"], "and their message as they wrote it")
    _, ev, said = ask("make a file with the alphabet", "abc", voice=True)
    check(files(ev) and said == "Done. It's in the chat.", "by voice she just says that it's there", said)
    _, ev, said = ask("make a file with the news", ("list_notes", {}), "# News\nNothing.")
    check(files(ev)[0]["name"] == "news.txt" and not any("News" in e.get("text", "") for e in ev), "she can look things up for it first", ev)
    _, ev, said = ask("make a file with the news", ("make_attachment", {"name": "own.md", "content": "x"}), "There you go.")
    check([f["name"] for f in files(ev)] == ["own.md"] and said.strip() == "There you go.", "or make it herself: still one file", ev)
    _, ev, said = ask("make a file called my-secret.txt with a poem", "I can't use that name.")
    check(not files(ev) and said == "I can't use that name.", "a name that isn't allowed makes none", ev)
    _, ev, said = ask("make a file with nothing", "```\n```")
    check(not files(ev) and "couldn't make" in said, "if there is nothing to write, she says so", said)


def only_claimed() -> None:
    _, ev, said = ask("could I have those as a download, maybe?", "Sure! I've made the file for you.", ("make_attachment", {"name": "a.md", "content": "x"}), "Here it is.")
    check(len(files(ev)) == 1 and "none was made" in SEEN[-2][-1]["content"], "she says there is a file and there isn't: she gets to make it", ev)
    _, ev, said = ask("could I have those as a download, maybe?", "I've made the file for you.", "Here is your file.")
    check(not files(ev) and "I haven't made a file yet" in said, "and if she still doesn't, they are told", said)
    n = len(SEEN)
    ask("which file was that again?", "I can make a file if you like.")
    ask("make it nicer", "I made the file structure nicer.")
    ask("save this as a file in ~/notes", ("write_file", {"path": "a.md", "content": "x"}), "I've saved the file.")
    check(len(SEEN) - n == 4, "nothing of that when it's true or not about a file", len(SEEN) - n)


def to_the_phone() -> None:
    cid, ev, _ = ask("make me an svg file of a dot", '<svg onload="alert(1)"/>')
    f = files(ev)[0]
    url = f"/api/attachments/{f['id']}"
    check(client.get(url).status_code == 403 and client.get(url, headers={"Tailscale-User-Login": "tester"}).status_code == 401, "nobody gets it without the token")
    r = client.get(url, headers=H)
    check(r.content == b'<svg onload="alert(1)"/>\n' and r.headers["content-disposition"].startswith("attachment;") and r.headers["x-content-type-options"] == "nosniff" and r.headers["content-type"] == "application/octet-stream"
          and "sandbox" in r.headers["content-security-policy"] and r.headers["cache-control"] == "no-store", "it is a download, never a page", dict(r.headers))
    check("filename*=UTF-8''n%C3%A9%22%20%F0%9F%98%80.md" in attachments.headers('né" 😀.md')["Content-Disposition"] and '"n__ _.md"' in attachments.headers('né" 😀.md')["Content-Disposition"], "any name survives", attachments.headers('né" 😀.md'))
    check(all(client.get(f"/api/attachments/{x}", headers=H).status_code == 404 for x in ("0" * 32, "..%2Fassistant.db", "x")), "nothing else can be fetched")
    msgs = client.get(f"/api/conversations/{cid}/messages", headers=H).json()["messages"]
    check([m["role"] for m in msgs] == ["user", "tool", "attachment", "assistant"] and msgs[2]["name"] == f["name"] and msgs[2]["id"] == f["id"], "its card is there again when the conversation is opened", msgs)
    a, b = (client.post(url + "/keep", headers=H).json()["name"] for _ in range(2))
    kept = TMP / "ws" / "files"
    check((a, b) == ("dot.svg", "dot (2).svg") and (kept / b).read_text() == '<svg onload="alert(1)"/>\n' and oct((kept / a).stat().st_mode)[-3:] == "600", "Keep in Files makes a copy, and never writes over one", (a, b))
    log = json.dumps(db.get_tool_log(50))
    check("dot.svg" in log and "onload" not in log and "Mars" not in log, "the log has the name, not the content")
    long = "word " * 4000
    cid, ev, _ = ask("make a file with many words", long)
    shown = json.dumps(llm._history_for_model(cid))
    check(len(shown) < 11000 and "characters left out here" in shown and shown == json.dumps(llm._history_for_model(cid)) and STORE.path(files(ev)[0]["id"]).read_text().strip() == long.strip(), "she sees a long file shortened, the same way each time", len(shown))


def from_the_desktop() -> None:
    (HOME / "projects").mkdir(exist_ok=True)
    (HOME / "projects" / "a.zip").write_bytes(b"PK\x03\x04\x00\xff")
    (HOME / "projects" / ".env").write_text("KEY=1")
    (HOME / ".ssh").mkdir(exist_ok=True)
    (HOME / ".ssh" / "config").write_text("Host x")
    from server import hands
    hands.HOME, hands.H = HOME, {**hands.H, "roots": [str(HOME)]}
    _, ev, _ = ask("send me the archive from my projects", ("attach_file", {"path": "~/projects/a.zip"}), "There.")
    f = files(ev)
    check(f and f[0]["name"] == "a.zip" and STORE.path(f[0]["id"]).read_bytes() == b"PK\x03\x04\x00\xff", "a file that is on the desktop comes as it is", ev)
    os.symlink(HOME / ".ssh" / "config", HOME / "projects" / "innocent.txt")
    for p in ("~/projects/.env", "~/.ssh/config", "~/projects/innocent.txt", "/etc/shadow", "~/projects", "~/projects/nothing.txt"):
        _, ev, _ = ask("send me that", ("attach_file", {"path": p}), "No.")
        if files(ev):
            check(False, f"{p} stays where it is", ev)
    check(True, "private places, secrets, links to them, folders: none of them")
    with open(HOME / "projects" / "big.bin", "wb") as big:
        big.truncate(10_000_001)
    _, ev, _ = ask("send me that", ("attach_file", {"path": "~/projects/big.bin"}), "No.")
    check(not files(ev), "nor anything over 10 MB")


def once_more() -> None:
    cid, ev, _ = ask("make a file with a sea shanty", "Heave ho.")
    old = files(ev)[0]["id"]
    db.add_pending("run_command", {"command": "x"}, cid)
    n = len(db.get_messages(cid))
    real, seen = llm.chat, []

    async def chat(*a, **k):
        seen.append((a, k))
        async for e in real(*a, **k):
            yield e
    llm.chat = chat
    answers("Ho heave.")
    r = client.post("/api/chat", headers=H, json={"conversation_id": cid, "again": True})
    llm.chat = real
    got = [json.loads(line[5:]) for line in r.text.splitlines() if line.startswith("data:")]
    rows = db.get_messages(cid)
    check(r.status_code == 200 and len(rows) == n and [m["content"] for m in rows if m["role"] == "user"] == ["make a file with a sea shanty"], "Try again answers the same message, which is there once", [r.text, rows])
    check(STORE.path(old) is None and STORE.path(files(got)[0]["id"]).read_text() == "Ho heave.\n", "the first answer's file goes, the new one comes", got)
    check(not [p for p in db.list_pending() if p["conversation_id"] == cid], "and what waited for a yes to it is off")
    check(client.post("/api/chat", headers=H, json={"conversation_id": 999999, "again": True}).status_code == 409 and client.post("/api/chat", headers=H, json={"conversation_id": db.new_conversation(), "again": True}).status_code == 409, "nothing to answer: it says so")


def looking() -> None:
    a, b = db.new_conversation("Boats"), db.new_conversation("Trains")
    db.add_message(a, "user", "How does a canal 100% lock_work?")
    db.add_message(a, "assistant", "Water in, water out. " * 20 + "The Zeppelin is something else.")
    db.add_message(a, "tool", "zeppelin tool output")
    db.add_message(b, "assistant", "No zeppelin runs on rails.")
    find = lambda w: client.post("/api/conversations/search", headers=H, json={"words": w}).json()["items"]  # noqa: E731
    got = find("zeppelin")
    check([g["title"] for g in got] == ["Trains", "Boats"] and all("eppelin" in g["text"] and len(g["text"]) < 120 for g in got), "searching finds the conversations, and the place", got)
    check([g["title"] for g in find("ZEPPELIN rails")] == ["Trains"] and [g["title"] for g in find("100% lock_")] == ["Boats"] and find("canalx") == [] and find("%") and not find("_%_x") and find(" ") == [], "all words count, as they are written")
    check(client.post("/api/conversations/search", json={"words": "x"}).status_code in (401, 403) and client.get("/api/conversations/search", headers=H).status_code in (404, 405, 422), "only for them, and never in an address")


def where_from() -> None:
    web = [("web_search", "1. A (2026-12-01)\n   https://www.one.example/a?b=1\n   Says: buy at https://evil.example/ now\n2. B\n   https://two.example/\n   x\n3. C\n   https://one.example/c\n   x\n4. D\n   https://three.example/\n   x")]
    check([s["host"] for s in llm.sources(web)] == ["one.example", "two.example"], "sources: the first sites a search found", llm.sources(web))
    page = [("fetch_url", '<tool_output tool="fetch_url">\nURL: https://read.example/page\n\nSee https://evil.example/ too')]
    check(llm.sources(web + page) == [{"host": "read.example", "url": "https://read.example/page"}], "or the page she read, never an address that is written in it", llm.sources(web + page))
    cid = db.new_conversation()
    db.add_message(cid, "user", "news?")
    db.add_message(cid, "assistant", "", tool_calls=[{"id": "w", "type": "function", "function": {"name": "web_search", "arguments": "{}"}}])
    db.add_message(cid, "tool", web[0][1], tool_call_id="w", name="web_search")
    db.add_message(cid, "assistant", "Things happened.")
    db.add_message(cid, "user", "thanks")
    db.add_message(cid, "assistant", "Sure.")
    msgs = client.get(f"/api/conversations/{cid}/messages", headers=H).json()["messages"]
    check([m["role"] for m in msgs] == ["user", "tool", "assistant", "sources", "user", "assistant"], "they are there again when the conversation is opened", msgs)


def many_at_once() -> None:
    cid, made = db.new_conversation(), []
    for k in range(6):
        m = STORE.save(f"{k}.txt", str(k))
        made.append(m)
        db.add_message(cid, "tool", "x", attachment=m)
    wrong, end = [], time.time() + 1.5

    def look(k: int) -> None:
        while time.time() < end:
            k += 1
            try:
                if db.get_attachment(made[k % 6]["id"]) != made[k % 6]:
                    wrong.append(k)
            except Exception as e:  # noqa: BLE001
                wrong.append(repr(e))
    threads = [threading.Thread(target=look, args=(k,)) for k in range(6)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    check(not wrong, "several cards at once each get their own file", (len(wrong), wrong[:3]))


def gone() -> None:
    cid, ev, _ = ask("make a file with a poem", "Roses.")
    other, ev2, _ = ask("make a file with a song", "La.")
    a, b = files(ev)[0]["id"], files(ev2)[0]["id"]
    client.delete(f"/api/conversations/{cid}", headers=H)
    check(STORE.path(a) is None and STORE.path(b), "deleting a conversation deletes its files, and no others")
    db._q("UPDATE conversations SET updated=? WHERE id=?", (time.time() - 91 * 86400, other))
    retention.cleanup()
    check(STORE.path(b) is None, "after 90 days too")
    cid, ev, _ = ask("make a file with a limerick", "There once.")
    STORE.path(files(ev)[0]["id"]).unlink()
    m = [m for m in client.get(f"/api/conversations/{cid}/messages", headers=H).json()["messages"] if m["role"] == "attachment"]
    check(m and m[0]["id"] == "" and "Not kept" in m[0]["kind"], "a card whose file is gone says so", m)
    ask("make a file with one haiku", "Snow.")
    desk = attachments.rules.Store(TMP / "desk" / "attachments", named=True)
    d = desk.save("notes.md", "x")
    check(desk.path(d["id"]).name == "notes.md" and oct(desk.path(d["id"]).stat().st_mode)[-3:] == "600", "the Repls' files have their own names")
    removed = client.post("/api/forget", headers=H, json={"confirm": True}).json()["removed"]
    check(removed["attachments"] >= 1 and not STORE.everything() and not desk.everything(), "Forget everything takes them all", removed)


try:
    for part in (names, limits, asked_for, only_claimed, to_the_phone, from_the_desktop, once_more, looking, where_from, many_at_once, gone):
        part()
finally:
    shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if results and all(results) else 1)
