"""Starting a coding job by asking for it in the chat: "start a coding job called weather-app in ~/Projects: a page that shows the
forecast". With a name and a place it goes; no visit to Settings, no list to be on first.

scripts/job_words.py reads the message. This finds the folder, and starts the job through the same tools her model has (start_job,
start_new_project), so the ask mode's card, the logs and the notifications are as always. Used by the phone's chat (server/llm.py) and by
both Repls (POST /api/jobs/ask).

What a place can be: a path under the home folder, or a folder by its spoken name ("my projects folder", "the desktop"). Then:
- <place>/<name> exists, or the place itself is a git repository or has that name: the job works on that project, in a copy of its own
  (a git worktree and branch), as always. A folder without git gets a first commit so that there is something to copy; files that look
  like secrets are left out of it.
- otherwise a new folder <place>/<name>.
Why this is safe without the list: only the owner's own typed or spoken words name the folder. Her model still can't: its own calls
stay limited to the projects on the list. Hidden folders, everything outside the home folder, and Cerys's and Cerys Desktop's own data stay out.

Without an agent named, `default_agent` in [jobs] does the work: Cerys herself, on this computer. Claude Code sends the project's code to
Anthropic, so it is only used when asked for.
"""
from __future__ import annotations

import importlib.util
import logging
import os
import re
import subprocess
import time
from pathlib import Path

from . import jobs, tools
from .config import ROOT

log = logging.getLogger("assistant.jobs")
DRAFT_S = 600                                    # how long "what should it be called?" waits for its answer
MAX_FILES, MAX_BYTES = 5000, 300 * 2 ** 20       # a folder without git: up to here it gets a first commit
SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "__pycache__", "target", "dist", "build", ".cache"}
SECRETS = (".env", ".env.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.kdbx", "id_rsa*", "id_ed25519*", "id_ecdsa*", ".netrc", "*secret*", "*credential*",
           "*password*", "*token*")
AGENTS = {"claude": "Claude Code", "opencode": "OpenCode", "cerys": "me"}
_drafts: dict[str, dict] = {}


def _load_words():
    spec = importlib.util.spec_from_file_location("server_job_words", ROOT / "scripts" / "job_words.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


words = _load_words()


# ---------- finding the place ----------

def _plain(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _folder(parent: Path, name: str) -> Path | None:
    """`name` in `parent`, as written or in other letters: a phone writes "projects" or "Desktop" as it likes."""
    if (parent / name).is_dir():
        return parent / name
    try:
        same = [p for p in parent.iterdir() if p.is_dir() and not p.name.startswith(".") and _plain(p.name) == _plain(name)]
    except OSError:
        return None
    return same[0] if len(same) == 1 else None


def find(place: str) -> Path | None:
    """The folder that a place given in words means: the home folder, one in it, one in ~/Projects, or a project on the list."""
    if _plain(place) in ("home", "homefolder", "homedirectory"):
        return jobs.HOME
    if not _plain(place) or place.startswith("."):
        return None
    listed = {_plain(n): Path(p) for n, p in jobs.load_projects().items()}
    home = _folder(jobs.HOME, place)
    if home is None and (projects := _folder(jobs.HOME, "projects")):
        home = _folder(projects, place)
    return home or listed.get(_plain(place))


def _path(text: str) -> Path:
    """A written path, under the home folder. Every part that exists is matched as `_folder` does; the rest is new. An unquoted path with
    spaces counts as far as it exists."""
    text = re.sub(r"^\./", "", text.strip())
    tries = [text]
    parts = text.split(" ")
    tries += [" ".join(parts[:n]) for n in range(len(parts) - 1, 0, -1)]
    home = jobs.HOME

    def walk(t: str) -> tuple[Path, bool]:
        t = str(home) + t[1:] if t == "~" or t.startswith("~/") else t
        p = Path(t) if t.startswith("/") else home / t
        if ".." in p.parts:
            raise ValueError("say the folder without '..'")
        if not p.is_relative_to(home):
            raise ValueError("the folder has to be inside your home folder")
        at, whole = home, True
        for part in p.relative_to(home).parts:
            there = _folder(at, part) if whole else None
            whole = whole and there is not None
            at = there or at / part
        return at, whole
    for t in tries:
        found, whole = walk(t)
        if whole:
            return found
    return walk(tries[-1])[0]


def _where(ask: dict) -> tuple[Path, bool]:
    """(the project's folder, whether it exists)."""
    if ask["place_kind"] == "path":
        base = _path(ask["place"])
    else:
        base = find(ask["place"])
        if base is None:
            raise LookupError(ask["place"])
    name = words.slug(ask["name"])
    inside = _folder(base, name)
    if inside is not None:
        return inside, True
    if base != jobs.HOME and base.is_dir() and ((base / ".git").exists() or _plain(base.name) == _plain(name)):
        return base, True
    if not base.exists() and _plain(base.name) == _plain(name):
        return base, False
    return base / name, False


def _allowed(p: Path) -> Path:
    home, real = jobs.HOME.resolve(), p.resolve()
    if real == home or not real.is_relative_to(home):
        raise ValueError("the folder has to be inside your home folder")
    if any(part.startswith(".") for part in real.relative_to(home).parts):
        raise ValueError("I don't start jobs in hidden folders")
    return real


# ---------- making it ready ----------

def _git(folder: Path, *args: str, timeout: float = 60) -> str:
    r = jobs._gitsafe().run(["-C", str(folder), "-c", "commit.gpgsign=false", *args], cwd=folder, timeout=timeout,
                            roots=[folder], env_extra={"GIT_AUTHOR_NAME": "Cerys", "GIT_AUTHOR_EMAIL": "cerys@localhost",
                                                       "GIT_COMMITTER_NAME": "Cerys", "GIT_COMMITTER_EMAIL": "cerys@localhost"})
    if r.returncode != 0:
        raise ValueError(f"git said no: {(r.stderr or r.stdout).strip()[:200]}")
    return r.stdout.strip()


def _has_commit(folder: Path) -> bool:
    return jobs._gitsafe().run(["-C", str(folder), "rev-parse", "--verify", "-q", "HEAD"], cwd=folder, timeout=10,
                               roots=[folder]).returncode == 0


def _first_commit(folder: Path) -> None:
    """A folder with files but no git history: give it one, without what looks like a secret. Its files aren't touched."""
    for root in jobs.PROTECTED_DIRS:
        if folder == root.resolve() or folder.is_relative_to(root.resolve()):
            raise ValueError("that folder belongs to me or to Cerys Desktop; choose another one")
    count = size = 0
    for at, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
        if ".git" in files or Path(at) != folder and (Path(at) / ".git").exists():
            raise ValueError("there are other git repositories inside that folder; name one of those")
        for f in files:
            count += 1
            size += (Path(at) / f).lstat().st_size
        if count > MAX_FILES or size > MAX_BYTES:
            raise ValueError("that folder is big and has no git history, so I can't give the job a copy of it; run git init there first, or name a folder inside it")
    _git(folder, "init", "-q")
    exclude = folder / ".git" / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    with open(exclude, "a", encoding="utf-8") as f:
        f.write("\n# added by Cerys: never in the history\n" + "\n".join([*SECRETS, *(d + "/" for d in sorted(SKIP_DIRS - {".git"}))]) + "\n")
    _git(folder, "add", "-A")
    _git(folder, "commit", "-q", "--allow-empty", "-m", "As it was before Cerys's first job here")


def _listed(folder: Path, name: str) -> str:
    """The name this folder has on the list of projects; put on it when it isn't there."""
    projects = jobs.load_projects()
    for n, p in projects.items():
        if Path(p) == folder:
            return n
    base, n = words.slug(name) or words.slug(folder.name) or "project", 1
    while (key := base if n == 1 else f"{base[:36]}-{n}") in projects:
        n += 1
    return jobs.add_project(key, str(folder))["name"]


def _agent(ask: dict) -> str:
    names = jobs.agent_names()
    default = str(jobs.J.get("default_agent") or "cerys")
    agent = ask["agent"] or (default if default in names else names[0] if names else "")
    if agent not in names:
        raise ValueError(f"{AGENTS.get(agent, agent)} isn't set up for coding jobs")
    return agent


def _prepare(ask: dict, folder: Path, there: bool, agent: str) -> tuple[str, dict]:
    """(tool, its arguments)"""
    name, task = words.slug(ask["name"]), ask["task"]
    folder = _allowed(folder)
    if there and not any(folder.iterdir()):
        folder.rmdir()                                    # an empty folder is a new project
        there = False
    if there:
        if not (folder / ".git").exists():
            _first_commit(folder)
        elif not _has_commit(folder):
            _git(folder, "commit", "-q", "--allow-empty", "-m", "Before Cerys's first job here")
        return "start_job", {"project": _listed(folder, ask["name"] if _plain(ask["name"]) == _plain(folder.name) else folder.name), "agent": agent,
                             "prompt": f"{task}\n\n(This job is called \"{ask['name']}\".)"}
    taken = jobs.load_projects()
    n, key = 1, name
    while key in taken:
        n += 1
        key = f"{name[:36]}-{n}"
    build = task or f"Make a sensible, small first version of what the name \"{ask['name']}\" suggests, and say in README.md what you assumed."
    return "start_new_project", {"name": key, "path": str(folder), "description": (task or f"A new project called {ask['name']}")[:480],
                                 "files": ["README.md"], "agent": agent, "prompt": build[:7000]}


# ---------- the conversation about it ----------

def _missing(ask: dict, there: bool | None = None) -> list[str]:
    return [k for k in ("name", "place") if not ask[k]] or (["task"] if there and not ask["task"] else [])


def _question(missing: list[str], folder: Path | None = None) -> str:
    return {("name", "place"): "Sure. What should it be called, and which folder should it go in?", ("name",): "Sure. What should it be called?",
            ("place",): "Sure. Which folder should it go in?"}.get(tuple(missing)) or f"{folder.name if folder else 'That project'} is already there. What should the job do in it?"


def _short(folder: Path) -> str:
    try:
        return "~/" + str(folder.relative_to(jobs.HOME))
    except ValueError:
        return folder.name


async def handle(text: str, key: str, conversation_id: int | None = None, turn: dict | None = None) -> dict | None:
    """None: the message isn't about starting a job. Else {"say", "waiting", "tool"?, "args"?, "ok"?, "result"?, "summary"?, "pending"?}."""
    if not jobs.enabled():
        return None
    for k in [k for k, d in _drafts.items() if time.monotonic() - d["at"] > DRAFT_S]:
        del _drafts[k]
    known = lambda place: find(place) is not None  # noqa: E731
    ask, draft = words.read(text, known), _drafts.pop(key, None)
    if ask is None:
        if draft is None:
            return None
        if words.CANCEL.match(text):
            return {"say": "Okay, no job then.", "waiting": False}
        ask = words.answer(text, draft["ask"], draft["missing"], known)
        if ask is None:
            return None                                    # they moved on; it is hers to answer

    def wait(missing: list[str], say: str) -> dict:
        _drafts[key] = {"ask": ask, "missing": missing, "at": time.monotonic()}
        return {"say": say, "waiting": True}
    if missing := _missing(ask):
        return wait(missing, _question(missing))
    try:
        agent = _agent(ask)
        folder, there = _where(ask)
        folder = _allowed(folder)
        if there and any(folder.iterdir()) and not ask["task"]:
            return wait(["task"], _question(["task"], folder))
        import asyncio
        tool, args = await asyncio.to_thread(_prepare, ask, folder, there, agent)
    except LookupError as err:
        ask["place"] = ask["place_kind"] = ""
        return wait(["place"], f"I can't find a folder called \"{err.args[0]}\" in your home folder. Where should it go? A path like ~/Projects works too.")
    except (ValueError, OSError, subprocess.SubprocessError) as err:
        why = str(err) if isinstance(err, ValueError) else "that folder can't be used right now"
        return {"say": f"I couldn't start it: {why}.", "waiting": False}
    ok, result, summary, pending = await tools.run(tool, args, conversation_id, turn)
    log.info("coding job asked for in the chat: %s", "started" if ok else "waits" if pending else "refused")
    who = "I'm working on it" if agent == "cerys" else f"{AGENTS[agent]} is working on it"
    if ok:
        say = f"Started \"{ask['name']}\" in {_short(folder)}. {who}" + (", in a copy, so your own files stay as they are" if tool == "start_job" else "") \
            + ". I'll let you know when it's done."
    elif pending:
        say = f"\"{ask['name']}\" in {_short(folder)} is ready to go. Tap the card to start it."
    else:
        say = f"I couldn't start it: {result.removeprefix('Error: ').rstrip('.')}."
    return {"say": say, "waiting": False, "tool": tool, "args": args, "ok": ok, "result": result, "summary": summary, "pending": pending}
