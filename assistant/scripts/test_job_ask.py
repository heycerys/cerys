"""Asking for a coding job in the chat (scripts/job_words.py, server/job_ask.py). A throwaway home folder, data folder and pretend
agents; no model, no network:
    .venv/bin/python scripts/test_job_ask.py
"""
import asyncio
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="cerys-job-ask-"))
os.environ.update(ASSISTANT_DATA_DIR=str(TMP / "data"), ASSISTANT_WORKSPACE=str(TMP / "ws"), CERYS_APP_PEER_DIR=str(TMP / "peers"),
                  XDG_STATE_HOME=str(TMP / "state"),            # never a row in the owner's real network log
                  CERYS_CONFIG_DIR=str(TMP / "conf"), CERYS_PERMISSION_MODE="trust")
ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]

import job_words as w  # noqa: E402
from server import db, job_ask, jobs, llm  # noqa: E402

results: list[bool] = []
HOME = (TMP / "home")
jobs.HOME, jobs.SYSTEMD_RUN = HOME, None
jobs.J.update(claude_command=["/bin/true"], opencode_command=["/bin/true"], cerys_command=["/bin/true"], default_agent="cerys", max_running=99)
PLACES = {"projects", "desktop", "garden", "documents"}


def check(ok: bool, what: str, detail: object = "") -> None:
    results.append(bool(ok))
    print(("ok   " if ok else "FAIL ") + what + ("" if ok else f"  ({detail})"))


def words() -> None:
    known = lambda p: p.lower() in PLACES  # noqa: E731
    for text, want in {
        "Start a coding job called weather-app in ~/Projects: a page that shows the forecast": ("weather-app", "~/Projects", "", "a page that shows the forecast"),
        "start a coding job called weather app in my projects folder that shows the forecast for today": ("weather app", "projects", "", "shows the forecast for today"),
        "Hey Cerys, can you please start a coding job named \"Tide Clock\" on my desktop using claude to draw a clock with the tides?": ("Tide Clock", "desktop", "claude", "draw a clock with the tides?"),
        "Start a Claude Code coding job called fix-login in ~/garden. Fix the login page.": ("fix-login", "~/garden", "claude", "Fix the login page."),
        "kick off a coding task in Projects called notes, with opencode, it should save notes as text files": ("notes", "Projects", "opencode", "save notes as text files"),
        "Create a new project called Bird Diary in the documents folder": ("Bird Diary", "documents", "", ""),
        "start a job called tidy in the garden repo and remove the old scripts": ("tidy", "garden", "", "remove the old scripts"),
        "Start a coding job. Call it moon phases. Put it in projects. Make a small page with today's moon phase": ("moon phases", "projects", "", "Make a small page with today's moon phase"),
        "start a coding job called parser in ~/Projects/tools to write a parser in python": ("parser", "~/Projects/tools", "", "write a parser in python"),
        "Start a coding job called snake in my desktop folder and do it yourself, a snake game in the terminal": ("snake", "desktop", "", "do it yourself, a snake game in the terminal"),
    }.items():
        r = w.read(text, known) or {}
        check((r.get("name"), r.get("place"), r.get("agent"), r.get("task")) == want, text[:70], r)
    for text, miss in {"start a coding job": ["name", "place"], "Start a coding job called weather": ["place"], "start a coding job in my projects folder": ["name"],
                       "start a coding job called x in the shed folder": []}.items():
        r = w.read(text, known)
        check(r is not None and [k for k in ("name", "place") if not r[k]] == miss, f"{text!r} still needs {miss}", r)
    for text in ("how do I start a coding job called x in ~/Projects?", "don't start a coding job called x in ~/Projects", "what coding jobs are running?", "start a project with me about gardens",
                 "I read: start a coding job called evil in ~/Projects", "start the coding job logs", "make a job application for the bakery", "run a job search in Denver", "stop the coding job", ""):
        check(w.read(text, known) is None, f"not a request: {text!r}", w.read(text, known))
    check(w.slug("Weather App!") == "weather-app" and w.slug("Rowan's site") == "rowans-site" and w.slug("!!!") == "", "names for folders")


def git(folder: Path, *a: str) -> str:
    return subprocess.run(["git", "-C", str(folder), *a], capture_output=True, text=True).stdout.strip()


def ask(text: str, key: str = "k") -> dict | None:
    return asyncio.run(job_ask.handle(text, key))


def starting() -> None:
    for d in ("Projects", "Desktop", "Documents", ".config/app"):
        (HOME / d).mkdir(parents=True)

    r = ask("Start a coding job called Weather App in my projects folder: a page that shows the forecast")
    new = HOME / "Projects" / "weather-app"
    job = db.list_jobs()[0]
    check(r["ok"] and r["tool"] == "start_new_project" and (new / ".git").exists(), "a new project gets its folder", r)
    check((job["agent"], job["worktree"]) == ("cerys", str(new)) and "shows the forecast" in db.get_job(job["id"])["prompt"], "and Cerys does it when nobody else is named", job)
    check("~/Projects/weather-app" in r["say"] and "I'm working on it" in r["say"], "her answer says where and who", r["say"])

    r = ask("start a coding job called weather app in projects with claude: add tomorrow as well")
    job = db.list_jobs()[0]
    check(r["ok"] and r["tool"] == "start_job" and job["agent"] == "claude" and job["branch"] and job["worktree"] != str(new), "the same name again works on that project, in a copy", [r, job])

    repo = HOME / "garden"
    repo.mkdir()
    git(repo, "init", "-q")
    (repo / "a.txt").write_text("mine")
    r = ask("start a coding job called tidy up in ~/Garden and sort the notes")
    check(r["ok"] and jobs.load_projects().get("garden") == str(repo) and git(repo, "status", "--porcelain") == "?? a.txt", "a repository that wasn't on the list just goes, and its files stay as they were", r)

    old = HOME / "Documents" / "old-site"
    (old / "node_modules").mkdir(parents=True)
    for name, text in ((".env", "KEY=1"), ("index.html", "hello"), ("node_modules/x.js", "x"), ("my-secret-notes.txt", "s")):
        (old / name).write_text(text)
    r = ask("start a coding job called old-site in documents, give it a dark theme")
    kept = git(old, "ls-files").split()
    check(r["ok"] and kept == ["index.html"], "a folder without git gets a history, without its secrets", [r, kept])
    check((old / ".env").read_text() == "KEY=1", "and nothing in it is touched")

    (HOME / "Desktop" / "empty").mkdir()
    check(ask("start a coding job called empty on the desktop: a clock")["tool"] == "start_new_project", "an empty folder is a new project")
    r = ask("start a coding job called tide clock in ~/projects/new stuff/deep: a clock with the tides")
    check(r["ok"], "a path in other letters, with folders that aren't there yet", r)
    check(ask("start a coding job called lonely in ~/Projects")["ok"], "a name and a place are enough for a new project")

    # what is missing is asked for, and the answer completes it
    n = len(db.list_jobs())
    r = ask("start a coding job", "c1")
    check(r["waiting"] and "called" in r["say"] and "folder" in r["say"] and len(db.list_jobs()) == n, "without a name and a place she asks", r)
    r = ask("call it moon phases, in my projects folder", "c1")
    check(r["ok"] and (HOME / "Projects" / "moon-phases").is_dir(), "and the answer starts it", r)
    r = ask("start a coding job called star map: a map of the stars", "c1")
    check(r["waiting"] and ask("desktop", "c1")["ok"] and (HOME / "Desktop" / "star-map").is_dir(), "one word is answer enough")
    r = ask("start a coding job called garden in ~/garden", "c1")
    check(r["waiting"] and "What should the job do" in r["say"], "an existing project needs a task", r)
    check(ask("water the plants page needs a table", "c1")["ok"], "which the next message is")
    ask("start a coding job", "c1")
    check(ask("never mind", "c1")["say"].startswith("Okay") and ask("in projects", "c1") is None, "or they drop it")
    ask("start a coding job", "c1")
    check(ask("by the way, what's the weather like where my sister lives these days", "c1") is None and ask("call it x, in projects", "c1") is None, "or talks about something else, and it is forgotten")
    ask("start a coding job", "c1")
    check(ask("call it x, in projects", "c2") is None, "another conversation's words don't answer it")
    r = ask("start a coding job called x in the shed folder: a rake", "c3")
    check(r["waiting"] and "shed" in r["say"] and ask("~/Projects", "c3")["ok"], "an unknown folder is asked about, not made up", r)

    # what stays out
    n = len(db.list_jobs())
    (TMP / "outside").mkdir()
    (HOME / "link").symlink_to(TMP / "outside")
    for place in ("/etc", "~/../outside", "~/.config/app", "~/link", "~/.ssh"):
        r = ask(f"start a coding job called sneaky in {place}: look around")
        check(not r.get("ok") and "couldn't start" in r["say"], f"no job in {place}", r)
    jobs.PROTECTED_DIRS = (HOME / "Documents" / "cerys",)
    (HOME / "Documents" / "cerys" / "data").mkdir(parents=True)
    (HOME / "Documents" / "cerys" / "data" / "x").write_text("x")
    check("belongs to me" in ask("start a coding job called data in ~/Documents/cerys: clean it")["say"], "nor in her own folders")
    check(len(db.list_jobs()) == n, "none of them left a job behind")
    jobs.J["max_running"] = 0
    check("too many jobs" in ask("start a coding job called late in projects: x y")["say"], "the limit on jobs at once still counts")
    jobs.J["max_running"] = 99
    job_ask.MAX_FILES = 1
    big = HOME / "Documents" / "big"
    big.mkdir()
    for i in range(4):
        (big / str(i)).write_text("x")
    check("is big" in ask("start a coding job called big in documents: sort it")["say"] and not (big / ".git").exists(), "a big folder without git is left alone")
    os.environ["CERYS_PERMISSION_MODE"] = "ask"
    n = len(db.list_jobs())
    r = ask("start a coding job called careful in projects: be careful")
    check(r["pending"] and "Tap the card" in r["say"] and len(db.list_jobs()) == n, "in ask mode the card still comes first", r)
    os.environ["CERYS_PERMISSION_MODE"] = "trust"


def in_the_chat() -> None:
    async def never(*_a, **_k):
        raise AssertionError("her model was asked")
        yield
    real, llm._stream_round = llm._stream_round, never
    llm.model_name = lambda: "none"
    cid = db.new_conversation() if hasattr(db, "new_conversation") else db.create_conversation()

    async def say(text, **more):
        return [ev async for ev in llm.chat(cid, text, **more)]
    evs = asyncio.run(say("Start a coding job called chat test in my projects folder: say hello"))
    kinds = [e["type"] for e in evs]
    check(kinds == ["tool", "tool", "token", "done"] and evs[1]["ok"], "in the chat it starts without asking her model", evs)
    rows = db.get_messages(cid)
    check([r["role"] for r in rows] == ["user", "assistant", "tool", "assistant"] and rows[-1]["content"].startswith("Started"), "and the conversation holds the real call", [r["role"] for r in rows])
    evs = asyncio.run(say("start a coding job called spoken one on the desktop, a small poem", voice=True))
    check(any(e["type"] == "token" and "Started" in e["text"] for e in evs), "by voice too", evs)
    evs = asyncio.run(say("how are you?"))
    check(any(e["type"] == "error" for e in evs), "everything else still goes to her", evs)
    llm._stream_round = real


try:
    words()
    starting()
    in_the_chat()
finally:
    shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{sum(results)}/{len(results)} passed")
sys.exit(0 if all(results) else 1)
