"""show_image (server/tools/pictures.py, scripts/web_picture.py): a picture from the web in the chat. No network: the search and the sites are made up here,
her steps are written here, nothing real is read.   .venv/bin/python scripts/test_pictures.py"""
import asyncio
import io
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="cerys-pictures-")).resolve()
os.environ.update(ASSISTANT_DATA_DIR=str(TMP / "data"), ASSISTANT_WORKSPACE=str(TMP / "ws"), CERYS_APP_PEER_DIR=str(TMP / "peers"), CERYS_CONFIG_DIR=str(TMP / "conf"),
                  XDG_STATE_HOME=str(TMP / "state"), XDG_RUNTIME_DIR=str(TMP / "run"), CERYS_PERMISSION_MODE="trust")
(TMP / "run").mkdir(mode=0o700)
sys.path.insert(0, str(ROOT))
from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from server import app as brain, attachments, db, images, llm, security, tools  # noqa: E402
from server.tools import ToolError, pictures, web  # noqa: E402

rules = pictures.rules
results: list[bool] = []
security.TOKEN, security.ALLOWED = "test-token-not-real", {""}
llm.M["base_url"] = "http://127.0.0.1:9/v1"                    # never her real engine
brain.app.router.on_startup.clear()
client = TestClient(brain.app, base_url="http://127.0.0.1")
H = {"Authorization": "Bearer test-token-not-real"}


def check(ok, what, detail: object = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({str(detail)[:400]})"))


def photo(colour="red", size=(1600, 1000), kind="JPEG") -> bytes:
    out, im = io.BytesIO(), Image.new("RGB", size, colour)
    exif = im.getexif()
    exif[0x010E] = "SECRET-PLACE"
    im.save(out, kind, **({"exif": exif} if kind == "JPEG" else {}))
    return out.getvalue()


# -- the search and the sites, made up --------------------------------------------
sites = {"https://busy.example/1.jpg": ToolError("page returned HTTP 429"), "https://page.example/2.jpg": b"<html>no picture</html>", "https://tiny.example/3.png": photo("grey", (40, 40), "PNG"),
         "https://birds.example/red.jpg": photo("red"), "https://birds.example/blue.jpg": photo("blue", (900, 1400), "WEBP"), "https://i.pinimg.com/copy.jpg": photo("green"),
         "https://evil.example/ps.jpg": b"%!PS-Adobe-3.0 EPSF-3.0\n%%BoundingBox: 0 0 500 500\n"}
LIST = [{"img_src": "https://i.pinimg.com/copy.jpg", "url": "https://www.pinterest.com/pin/1", "title": "Copy"},
        {"img_src": "https://busy.example/1.jpg", "url": "https://busy.example/", "title": "Busy"},
        {"img_src": "https://page.example/2.jpg", "url": "https://page.example/", "title": "Page"},
        {"img_src": "https://tiny.example/3.png", "url": "https://tiny.example/", "title": "Tiny"},
        {"img_src": "https://evil.example/ps.jpg", "url": "https://evil.example/", "title": "PostScript"},
        {"img_src": "//birds.example/red.jpg", "url": "https://www.birds.example/cardinal", "title": 'Northern "Cardinal"\n <b>male</b>'},
        {"img_src": "https://birds.example/red.jpg", "url": "https://birds.example/again", "title": "The same one"},
        {"img_src": "https://birds.example/logo.svg", "url": "https://birds.example/", "title": "Logo"},
        {"img_src": "file:///etc/passwd", "url": "x", "title": "File"}, {"img_src": "https://birds.example/blue.jpg", "url": "javascript:alert(1)", "title": ""}, "nonsense", {}]
searched, asked = [], []
answer = {"list": LIST}


def fake_search(query):
    searched.append(query)
    return answer["list"]


async def fake_get(url, max_bytes=0, purpose=""):
    assert purpose == "cerys.show_image", purpose          # what the network log calls it
    asked.append(url)
    got = sites[url]
    if isinstance(got, Exception):
        raise got
    return url, "image/jpeg", got[:max_bytes]


real_get = web._guarded_get
pictures._search, web._guarded_get = fake_search, fake_get


# -- which one ---------------------------------------------------------------------
c = rules.candidates(LIST)
check([x["image"].rsplit("/", 1)[1] for x in c] == ["1.jpg", "2.jpg", "3.png", "ps.jpg", "red.jpg", "blue.jpg", "copy.jpg"], "http pictures only, each once, no drawings, copies last", c)
check(c[4]["title"] == "Northern 'Cardinal' <b>male</b>" and c[4]["host"] == "birds.example", "its title on one line, its site", c[4])
check(c[5]["page"] == "" and c[5]["title"] == "A picture", "an address that isn't one is left out", c[5])

ok, text, summary, pending = asyncio.run(tools.run("show_image", {"query": "cardinal bird"}, None, {}))
check(ok and not pending and text.startswith("Showing \"Northern 'Cardinal' <b>male</b>\" from birds.example (1280x800)."), "the first one that is really a picture", text)
check(asked == ["https://busy.example/1.jpg", "https://page.example/2.jpg", "https://tiny.example/3.png", "https://evil.example/ps.jpg", "https://birds.example/red.jpg"], "one site after the other, and no more after it", asked)
check("number=6" in text and "Page:\nhttps://www.birds.example/cardinal\n" in text, "it says how to get another one, and where it is from", text)
shot = tools.tool_images("show_image", {}, text)
check(len(shot) == 1 and shot[0][:2] == b"\xff\xd8" and b"SECRET-PLACE" not in shot[0] and Image.open(io.BytesIO(shot[0])).size == (1280, 800), "a clean copy: smaller, without metadata")
check(not pictures._shots and tools.tool_images("show_image", {}, text) == [], "no copy stays in memory")
asked.clear()
ok, text, _, _ = asyncio.run(tools.run("show_image", {"query": "Cardinal  Bird", "number": 6}, None, {}))
check(ok and asked == ["https://birds.example/blue.jpg"] and len(searched) == 1 and "Page:" not in text, "another one is another one, without a second search", (asked, searched, text))
ok, text, _, _ = asyncio.run(tools.run("show_image", {"query": "cardinal bird", "number": 99}, None, {}))
check(not ok and "Tell them so" in text and "link" in text, "none left: she is told to say so, and to put nothing in its place", text)
answer["list"] = []
check(not asyncio.run(tools.run("show_image", {"query": "nothing"}, None, {}))[0] and "nothing" not in rules._lists, "nothing found")
check(not asyncio.run(tools.run("show_image", {"query": "  "}, None, {}))[0], "nothing asked")
answer["list"] = LIST
for n in range(9):
    asyncio.run(tools.run("show_image", {"query": f"bird {n}"}, None, {}))
check(len(rules._lists) <= rules.KEEP_LISTS and len(pictures._shots) <= 8, "what it remembers is capped", (len(rules._lists), len(pictures._shots)))
pictures.forget()
check(not rules._lists and not pictures._shots, "and can be forgotten")
web._guarded_get = real_get
check(not any(asyncio.run(tools.run("show_image", {"query": q}, None, {}))[0] for q in ("a",) if answer.update(list=[{"img_src": u, "url": "https://x.example/", "title": "x"} for u in ("http://127.0.0.1:8190/x.jpg", "http://192.168.1.1/x.png", "http://[::1]/x.webp")]) is None), "never from a private address")
answer["list"], web._guarded_get = LIST, fake_get
pictures.forget()

# -- the guard on sending, and Telegram ---------------------------------------------
ok, text, _, pending = asyncio.run(tools.run("show_image", {"query": "dentist 5 January"}, db.new_conversation("Test"), {"planner_read": True}))
check(not ok and pending and "Nothing was sent" in text, "after their calendar, a picture search waits for their tap", text)
ok, text, _, pending = asyncio.run(tools.run("show_image", {"query": "a cardinal"}, db.new_conversation("Test", "telegram"), {"channel": "telegram"}))
check(ok and not pending and "in the Cerys app" in text and len(tools.tool_images("show_image", {}, text)) == 1, "from Telegram it needs no tap, and she knows that the picture is in the app", text)
ok, _, _, pending = asyncio.run(tools.run("show_image", {"query": "a cardinal"}, db.new_conversation("Test", "telegram"), {"channel": "telegram", "private": True}))
check(not ok and pending, "but it does after their own things")
turn: dict = {}
asyncio.run(tools.run("show_image", {"query": "a cardinal"}, None, turn))
check("birds.example/cardinal" in turn["known"], "its page counts as an address from outside", turn)

# -- what once went wrong: a made-up link in a .md file ---------------------
try:
    attachments.make("cardinal.jpg", "https://pictures.example/x.jpg")
    check(False, "a picture can't be written as a file")
except attachments.Refused as e:
    check("show_image" in str(e) and ".md" not in str(e), "a picture can't be written as a file, and the refusal names the right tool", e)

# -- in the chat --------------------------------------------------------------------
steps, prompts = [], []


async def fake_round(_client, messages, *_a, **_k):
    prompts.append(json.loads(json.dumps(messages)))
    step = steps.pop(0)
    if isinstance(step, str):
        yield ("token", step)
        yield ("end", step, [])
    else:
        yield ("end", "", [{"id": f"c{len(steps)}", "type": "function", "function": {"name": step[0], "arguments": json.dumps(step[1])}}])


async def no_engine(_entry=None) -> None:
    return None


llm._stream_round, llm.ensure_engine = fake_round, no_engine
steps[:] = [("show_image", {"query": "cardinal bird"}), "A male northern cardinal."]
cid = db.new_conversation("Test")


async def go():
    return [ev async for ev in llm.chat(cid, "show me a photo of a cardinal bird")]
events = asyncio.run(go())
shown = [e for e in events if e["type"] == "picture"]
check(len(shown) == 1 and shown[0]["words"] == "Northern 'Cardinal' <b>male</b>, birds.example" and shown[0]["web"] is True, "they get the picture, with its title and site", events)
check(any(e["type"] == "sources" and e["items"] == [{"host": "birds.example", "url": "https://www.birds.example/cardinal"}] for e in events), "and its page as the source", events)
check(any(isinstance(m["content"], list) and m["content"][-1]["type"] == "image_url" for m in prompts[-1] if m["role"] == "tool"), "she sees it too")
path = images.path(shown[0]["image"]) if shown else None
check(path is not None and path.stat().st_mode & 0o777 == 0o600, "kept like their photos: owner-only")
again = [m for m in client.get(f"/api/conversations/{cid}/messages", headers=H).json()["messages"] if m["role"] == "picture"]
check([(m["image"], m["words"], m["web"]) for m in again] == [(shown[0]["image"], shown[0]["words"], True)], "it is there when the conversation is opened again", again)
db.delete_conversation(cid)
check(images.path(shown[0]["image"]) is None, "it goes with its conversation")

# -- the laptop's searches ------------------------------------------------------------
asked_for = []


async def raw(query, category):
    asked_for.append((query, category))
    if query == "down":
        raise ToolError("search service unavailable")
    return {"answers": ["42", "b", "c"], "results": [{"title": "A", "url": "https://a.example/", "img_src": "https://a.example/a.jpg", "engine": "x", "thumbnail_src": "y"}, "nonsense"] * 50}


real_raw, web.raw_search = web.raw_search, raw
check(client.post("/api/search", json={"query": "birds"}).status_code in (401, 403) and not asked_for, "the search needs the token")
got = client.post("/api/search", headers=H, json={"query": "birds", "category": "images"}).json()
check(asked_for == [("birds", "images")] and got["results"][0] == {"title": "A", "url": "https://a.example/", "img_src": "https://a.example/a.jpg"} and len(got["results"]) <= 60 and len(got["answers"]) == 2, "with it, only what is needed comes back", got["results"][:2])
check(client.post("/api/search", headers=H, json={"query": "down"}).status_code == 502 and client.post("/api/search", headers=H, json={"query": "x" * 501}).status_code == 422 and client.post("/api/search", headers=H, json={"query": "x", "category": "files"}).status_code == 422, "what can't be asked is refused")
check(db._conn.execute("SELECT COUNT(*) FROM tool_log WHERE args LIKE '%birds%' OR summary LIKE '%birds%'").fetchone()[0] == 0, "the words are not kept")
web.raw_search = real_raw
prompt = llm._system_message()["content"]
check("show_image" in prompt and "show_image" in {t["function"]["name"] for t in tools.schemas()}, "her prompt and her tools have it")
shutil.rmtree(TMP)
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
