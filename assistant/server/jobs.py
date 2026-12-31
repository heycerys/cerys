"""Coding jobs: one git worktree per job, started only after a phone tap.

Safety model:
- the project must already be on the allowlist (Settings → Coding jobs; the model can only list it)
- the model can only *request* a job; `tools.run` queues it, and the app's confirm endpoint starts it
- each job gets a fresh `git worktree` and its own branch, so the user's checkout is never edited
- the service starts the job through a transient systemd user unit, so it survives an assistant restart
- logs are owner-only files; prompts/logs follow `[privacy]` retention and Forget everything

- a job runs in a sandbox (scripts/sandbox.py, `[jobs] sandbox`): it can write only in its folder, temp folders and build caches, doesn't see
  keys and secrets, and can't reach Docker, systemd or the desktop. For "cerys" that holds for every command and file of hers (CERYS_SANDBOX=job;
  she herself needs the key of her engine), the other agents run in it as a whole. Nobody can be asked: what doesn't fit is refused, with the reason

The network stays on, and an agent can still read most of the home directory. The allowlist + confirmation are the gate.
"""
import asyncio
import hashlib
import importlib.util
import json
import logging
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import db, net_log, permissions, push
from .config import CONFIG_DIR, DATA_DIR, PRIVACY, ROOT, WORKSPACE, settings

log = logging.getLogger("assistant.jobs")
J = settings.get("jobs", {})
HOME = Path.home()
JOBS_DIR = DATA_DIR / "jobs"
WORKTREE_DIR = JOBS_DIR / "worktrees"
LOG_DIR = JOBS_DIR / "logs"
CERYS_DIR = JOBS_DIR / "cerys"          # per-job CERYS_DESK_CONFIG_DIR (no desktop memory)
PROJECTS_PATH = DATA_DIR / "jobs_projects.json"
SYSTEMD_RUN = shutil.which("systemd-run")
SYSTEMCTL = shutil.which("systemctl")
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
AGENT_NAMES = ("claude", "opencode", "cerys")
PROTECTED_DIRS = (ROOT, DATA_DIR, WORKSPACE, CONFIG_DIR, ROOT.parent, HOME / ".ssh",
                  HOME / ".config", HOME / ".local", HOME / ".gnupg")
# Settings copied into a job's private Cerys config. router_key and the rest of
# the desktop config (history, memory, voice) stay out.
CERYS_CONFIG_KEYS = ("model", "think", "num_ctx", "keep_alive", "max_tool_rounds",
                     "auto_compact", "compact_at")
# Cerys: the agent "cerys" is the brain's desk (desk/cerys), so its settings come from the desk's config, and
# its task state lives in the desk's cache.
CERYS_DESK_SETTINGS = Path(".config") / "cerys" / "desk" / "config.json"    # relative to HOME
CERYS_CACHE = Path(".cache") / "cerys"
_procs: dict[int, subprocess.Popen] = {}


class JobConflict(RuntimeError):
    """The job is not in a state that allows the action (HTTP 409)."""

for _d in (JOBS_DIR, WORKTREE_DIR, LOG_DIR, CERYS_DIR):
    _d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(_d, 0o700)


def enabled() -> bool:
    return bool(J.get("enabled", True))


def agent_commands() -> dict[str, list[str]]:
    out = {}
    for name in AGENT_NAMES:
        cmd = J.get(f"{name}_command")
        if isinstance(cmd, list) and cmd and all(isinstance(x, str) for x in cmd):
            out[name] = [os.path.expanduser(cmd[0]), *cmd[1:]]   # settings may say ~/...
    return out


def _gitsafe():
    spec = importlib.util.spec_from_file_location("cerys_gitsafe", ROOT / "scripts" / "gitsafe.py")
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _sandbox_available() -> tuple[bool, str]:
    """Fail closed: a coding job needs a real sandbox unless [jobs] sandbox=false says otherwise."""
    try:
        r = subprocess.run([sys.executable, str(ROOT / "scripts" / "sandbox.py"), "check"],
                           capture_output=True, text=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as e:
        return False, f"could not check the sandbox ({type(e).__name__})"
    if r.returncode == 0:
        return True, ""
    return False, (r.stderr or r.stdout or "no sandbox on this computer").strip().splitlines()[-1][:240]


def _in_sandbox(agent: str, command: list[str], worktree: Path, env: dict) -> list[str]:
    """The command as it is started, and the switch for her own desk in `env`."""
    boxed = bool(J.get("sandbox", True))
    if agent == "cerys":
        env["CERYS_SANDBOX"] = "job" if boxed else "off"
        return command
    return [sys.executable, str(ROOT / "scripts" / "sandbox.py"), "job", agent, "--root", str(worktree), "--", *command] if boxed else command


def agent_names() -> list[str]:
    return sorted(agent_commands())


def _save_projects(projects: dict[str, str]) -> None:
    tmp = PROJECTS_PATH.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(projects, f, indent=2)
    tmp.replace(PROJECTS_PATH)


def load_projects() -> dict[str, str]:
    try:
        data = json.loads(PROJECTS_PATH.read_text())
        return data if isinstance(data, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        return {}


def list_projects() -> list[dict]:
    return [{"name": k, "path": v} for k, v in sorted(load_projects().items())]


def _validate_path(path: str) -> Path:
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = HOME / p
    try:
        p = p.resolve(strict=True)
    except OSError:
        raise ValueError("that folder does not exist")
    if p == HOME or not p.is_relative_to(HOME):
        raise ValueError("the project must be a folder inside your home folder")
    try:
        r = _gitsafe().run(["rev-parse", "--show-toplevel"], cwd=p, timeout=10, roots=[p])
    except (OSError, subprocess.TimeoutExpired):
        raise ValueError("could not check that git repository")
    if r.returncode != 0 or Path(r.stdout.strip()).resolve() != p:
        raise ValueError("the project must be the root of a git repository")
    return p


def add_project(name: str, path: str) -> dict:
    name = (name or "").strip().lower()
    if not NAME_RE.match(name):
        raise ValueError("project name must be 1-40 lowercase letters, digits or hyphens")
    projects = load_projects()
    if name in projects:
        raise ValueError("a project with that name already exists")
    p = _validate_path(path)
    projects[name] = str(p)
    _save_projects(projects)
    return {"name": name, "path": str(p)}


def remove_project(name: str) -> bool:
    projects = load_projects()
    if name not in projects:
        return False
    del projects[name]
    _save_projects(projects)
    return True


def resolve_project(name: str) -> Path:
    path = load_projects().get(name)
    if not path:
        raise ValueError(f"project '{name}' is not on the allowlist; add it in Settings → Coding jobs")
    p = Path(path)
    if not p.is_dir():
        raise ValueError(f"the project folder for '{name}' no longer exists")
    return p


def _booted_at() -> float:
    try:
        return float(next(line for line in Path("/proc/stat").read_text().splitlines() if line.startswith("btime")).split()[1])
    except (OSError, StopIteration, ValueError, IndexError):
        return 0.0


def _still_running(job: dict) -> tuple[bool, int | None]:
    """(running, exit code) for a job's systemd unit or local process."""
    unit = job.get("unit")
    if unit and SYSTEMCTL:
        try:
            r = subprocess.run([SYSTEMCTL, "--user", "show", "-p", "ActiveState",
                                "-p", "ExecMainStatus", "-p", "LoadState", unit],
                               capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.TimeoutExpired):
            return False, None
        info = dict(line.split("=", 1) for line in r.stdout.splitlines() if "=" in line)
        state = info.get("ActiveState", "")
        if state in ("active", "activating", "reloading"):
            return True, None
        if info.get("LoadState") == "not-found" and job.get("started") and job["started"] < _booted_at():
            return False, None                    # a restart of the computer ended it; systemd says 0 for a unit it doesn't know
        try:
            return False, int(info.get("ExecMainStatus", ""))
        except ValueError:
            return False, None
    pid = job.get("pid")
    if pid:
        proc = _procs.get(job["id"])
        if proc is not None:
            code = proc.poll()
            return (code is None), code
        try:
            os.kill(int(pid), 0)
            return True, None
        except OSError:
            return False, None
    return False, None


def reap() -> list[tuple[int, str, int | None]]:
    """Update starting/running jobs. Returns finished (id, status, exit_code)."""
    finished = []
    timeout_s = int(J.get("timeout_min", 60)) * 60
    now = time.time()
    for job in db.running_jobs():
        running, code = _still_running(job)
        if running and timeout_s > 0 and job.get("started") and now - job["started"] > timeout_s:
            stop_job(job["id"])
            db.update_job(job["id"], status="timeout", ended=now)
            finished.append((job["id"], "timeout", None))
            continue
        if running:
            if job["status"] == "starting":
                db.update_job(job["id"], status="running", started=job.get("started") or time.time())
            continue
        status = "done" if code == 0 else ("failed" if code is not None else "unknown")
        db.update_job(job["id"], status=status, ended=time.time(), exit_code=code)
        if job.get("unit") and SYSTEMCTL:
            subprocess.run([SYSTEMCTL, "--user", "reset-failed", job["unit"]],
                           capture_output=True, timeout=5)
        finished.append((job["id"], status, code))
    return finished


async def monitor_loop() -> None:
    while True:
        await asyncio.sleep(5)
        try:
            for jid, status, code in await asyncio.to_thread(reap):
                title = "Coding job finished" if status == "done" else f"Coding job {status}"
                await asyncio.to_thread(push.notify, title, f"Job #{jid} is {status}.", tag=f"job-{jid}")
                from . import telegram                  # it imports the tools, and they import this
                telegram.notice(f"Coding job #{jid} {'is finished' if status == 'done' else 'was stopped: it took too long' if status == 'timeout' else 'has failed' if status == 'failed' else 'has ended'}.")
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("job monitor failed")


def _launch(jid: int, worktree: Path, log_path: Path, command: list[str],
            env: dict[str, str] | None = None) -> dict:
    env = env or {}
    if SYSTEMD_RUN:
        unit = f"{J.get('unit_prefix') or 'assistant-job'}-{jid}"   # distinct per instance (old + new Cerys side by side)
        # A previous job with the same id (rowid reuse) may have left a unit behind.
        if SYSTEMCTL:
            subprocess.run([SYSTEMCTL, "--user", "stop", unit], capture_output=True, timeout=10)
            subprocess.run([SYSTEMCTL, "--user", "reset-failed", unit], capture_output=True, timeout=5)
        # The prompt is an argument: not to be changed (${x}, $$) and not to be written into the system journal.
        args = [SYSTEMD_RUN, "--user", f"--unit={unit}", "--no-block", "--expand-environment=no", f"--description=Cerys: coding job {jid}",
                "--property=UMask=0077", f"--property=StandardOutput=file:{log_path}",
                f"--property=StandardError=file:{log_path}",
                f"--working-directory={worktree}",
                f"--setenv=PATH={os.environ.get('PATH', '/usr/local/bin:/usr/bin:/bin')}",
                f"--setenv=HOME={HOME}", "--setenv=TERM=dumb", "--setenv=NO_COLOR=1"]
        args += [f"--setenv={k}={v}" for k, v in env.items()]
        args += ["--"] + command
        r = subprocess.run(args, capture_output=True, text=True, timeout=30)
        if r.returncode != 0:
            raise RuntimeError((r.stderr or r.stdout).strip()[:300] or "systemd-run failed")
        return {"unit": unit}
    # Fallback for systems without systemd (and tests): a detached process.
    f = open(log_path, "wb")
    try:
        proc = subprocess.Popen(command, cwd=worktree, stdout=f, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True,
                                env={**os.environ, **env})
    finally:
        f.close()
    _procs[jid] = proc
    return {"pid": proc.pid}


def _cerys_config(jid: int) -> str:
    """Private config dir for one Cerys job: same model/behaviour, no memory or keys."""
    base = CERYS_DIR / str(jid)
    cfg = base / "config"
    for d in (base, cfg):
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    data = {}
    try:
        raw = json.loads((HOME / CERYS_DESK_SETTINGS).read_text())
        if isinstance(raw, dict):
            data = {k: raw[k] for k in CERYS_CONFIG_KEYS if k in raw}
    except (OSError, ValueError):
        pass
    if data:
        path = cfg / "config.json"
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=2)
        os.chmod(path, 0o600)
    return str(cfg)


def _taskstate_path(worktree: str) -> Path:
    key = hashlib.sha1(str(Path(worktree).resolve()).encode()).hexdigest()[:12]
    return HOME / CERYS_CACHE / f"taskstate_{key}.json"


def _validate_new_path(path: str) -> Path:
    raw = (path or "").strip()
    if not raw:
        raise ValueError("a folder path is required")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = HOME / p
    try:
        p = p.resolve(strict=False)
        home = HOME.resolve()
    except OSError:
        raise ValueError("could not resolve that folder")
    if p == home or not p.is_relative_to(home):
        raise ValueError("the new project must be a folder inside your home folder")
    if any(part.startswith(".") for part in p.relative_to(home).parts):
        raise ValueError("choose a visible folder, not a hidden one like .config or .ssh")
    if not p.name:
        raise ValueError("choose a folder name")
    if p.exists() or p.is_symlink():
        raise ValueError("that folder already exists; add it in Settings → Coding jobs instead")
    for root in PROTECTED_DIRS:
        try:
            root = root.resolve()
        except OSError:
            continue
        if p == root or p.is_relative_to(root):
            raise ValueError("that folder is inside the assistant or a config area; choose another path")
    return p


def _git_init(path: Path, name: str) -> None:
    env = {"GIT_AUTHOR_NAME": "Cerys", "GIT_AUTHOR_EMAIL": "cerys@localhost",
           "GIT_COMMITTER_NAME": "Cerys", "GIT_COMMITTER_EMAIL": "cerys@localhost"}
    gs = _gitsafe()
    r = gs.run(["init", "-q"], cwd=path, timeout=30, roots=[path], env_extra=env)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:200] or "git init failed")
    r = gs.run(["-c", "commit.gpgsign=false", "commit", "-q", "--allow-empty",
                "-m", f"Start {name}"], cwd=path, timeout=30, roots=[path], env_extra=env)
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip()[:200] or "git commit failed")


def create_project_job(name: str, path: str, description: str, files: list[str],
                       agent: str, prompt: str, conversation_id: int | None = None) -> dict:
    """Create a new folder + git repo, allowlist it, and run the job directly in it."""
    if not enabled():
        raise ValueError("coding jobs are disabled in settings.toml")
    if J.get("sandbox", True):
        ok, why = _sandbox_available()
        if not ok:
            raise ValueError(f"coding jobs need the sandbox, and it isn't available here ({why}). Install bubblewrap/enable unprivileged user namespaces, or set [jobs] sandbox = false explicitly.")
    commands = agent_commands()
    if agent not in commands:
        raise ValueError(f"unknown agent; choose one of {', '.join(commands) or 'none configured'}")
    name = (name or "").strip().lower()
    if not NAME_RE.match(name):
        raise ValueError("project name must be 1-40 lowercase letters, digits or hyphens")
    if name in load_projects():
        raise ValueError("a project with that name already exists")
    description = (description or "").strip()
    if not description:
        raise ValueError("a brief description is required")
    if len(description) > 500:
        raise ValueError("the description is too long (max 500 characters)")
    prompt = (prompt or "").strip()
    if not prompt:
        raise ValueError("a job prompt is required")
    if len(prompt) > 7000:
        raise ValueError("the job prompt is too long (max 7000 characters)")
    if isinstance(files, str):
        files = [part.strip() for part in files.split(",") if part.strip()]
    if not isinstance(files, list):
        raise ValueError("files must be a list of planned file names")
    planned = []
    for item in files:
        text = str(item or "").strip()
        if text and text not in planned:
            planned.append(text[:200])
    if not planned:
        raise ValueError("list at least one file you plan to create")
    planned = planned[:30]
    p = _validate_new_path(path)
    if len(db.running_jobs()) >= int(J.get("max_running", 2)):
        raise ValueError("too many jobs are running; wait for one to finish")

    created = False
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.mkdir(mode=0o700)
        created = True
        os.chmod(p, 0o700)
        _git_init(p, name)
        projects = load_projects()
        projects[name] = str(p)
        _save_projects(projects)
    except Exception as e:
        if created:
            shutil.rmtree(p, ignore_errors=True)
        raise ValueError(f"could not create the project folder: {e}")

    task = (f"New project: {name}\nWhat it is: {description}\n"
            f"Planned files: {', '.join(planned)}\n\n{prompt}")
    if len(task) > 8000:
        task = task[:7990] + "\n[...truncated]"
    # If the job cannot start, the new folder and allowlist entry stay: they are the user's project.
    return create_job(name, agent, task, conversation_id, direct=True)


def create_job(project: str, agent: str, prompt: str, conversation_id: int | None = None,
               direct: bool = False, reuse_worktree: str | None = None,
               reuse_branch: str | None = None) -> dict:
    if not enabled():
        raise ValueError("coding jobs are disabled in settings.toml")
    if J.get("sandbox", True):
        ok, why = _sandbox_available()
        if not ok:
            raise ValueError(f"coding jobs need the sandbox, and it isn't available here ({why}). Install bubblewrap/enable unprivileged user namespaces, or set [jobs] sandbox = false explicitly.")
    commands = agent_commands()
    if agent not in commands:
        raise ValueError(f"unknown agent; choose one of {', '.join(commands) or 'none configured'}")
    prompt = (prompt or "").strip()
    if not prompt:
        raise ValueError("a job needs a prompt")
    if len(prompt) > 8000:
        raise ValueError("the job prompt is too long (max 8000 characters)")
    project_path = resolve_project(project)
    running = len([j for j in db.running_jobs()])
    if running >= int(J.get("max_running", 2)):
        raise ValueError("too many jobs are running; wait for one to finish")
    reuse = bool(reuse_worktree)
    if reuse:
        reuse_path = Path(reuse_worktree)
        if not reuse_path.is_dir():
            raise ValueError("that job's working folder no longer exists")
    jid = db.add_job(project, agent, prompt, conversation_id, direct=direct)
    if reuse:
        worktree = reuse_path
        branch = "" if direct else (reuse_branch or "")
    else:
        prefix = J.get("branch_prefix") or "assistant/job"
        branch = "" if direct else f"{prefix}-{jid}-{int(time.time())}-{secrets.token_hex(2)}"
        worktree = project_path if direct else WORKTREE_DIR / str(jid)
    log_path = LOG_DIR / f"{jid}.log"
    try:
        env = {}
        if agent == "cerys":
            job_cfg = _cerys_config(jid)
            # A job is a non-interactive coder in a worktree: no shared memory (it gets a private, empty one).
            env = {"CERYS_DESK_CONFIG_DIR": job_cfg, "CERYS_USER_MEMORY": str(Path(job_cfg) / "memory.md"),
                   "CERYS_APP_PEER_NAME": f"cerys-job-{jid}", "CERYS_FREEDOM_FILE": str(permissions.freedom.path())}      # their own list holds in a job too
        if not direct and not reuse:
            if worktree.exists():
                shutil.rmtree(worktree, ignore_errors=True)
            gs = _gitsafe()
            gs.run(["-C", str(project_path), "worktree", "prune"], cwd=project_path, timeout=20,
                   roots=[project_path], also_write=[WORKTREE_DIR])
            r = gs.run(["-C", str(project_path), "worktree", "add", "-b", branch,
                        str(worktree), "HEAD"], cwd=project_path, timeout=60,
                       roots=[project_path], also_write=[WORKTREE_DIR])
            if r.returncode != 0:
                raise RuntimeError((r.stderr or r.stdout).strip()[:300] or "git worktree add failed")
        command = _in_sandbox(agent, commands[agent] + [prompt], worktree, env)
        launched = _launch(jid, worktree, log_path, command, env=env)
        if agent != "cerys":                        # she writes her own rows; the others don't know the log
            net_log.program(agent, "cerys.job")
    except Exception as e:
        db.update_job(jid, status="failed", ended=time.time(), log_path=str(log_path),
                      branch=branch, worktree=str(worktree))
        if not direct and not reuse:
            shutil.rmtree(worktree, ignore_errors=True)
        shutil.rmtree(CERYS_DIR / str(jid), ignore_errors=True)
        raise ValueError(f"could not start the job: {e}")
    db.update_job(jid, status="running", started=time.time(), branch=branch, worktree=str(worktree),
                  log_path=str(log_path), **launched)
    return db.get_job(jid)


def status(jid: int) -> dict:
    job = db.get_job(jid)
    if not job:
        raise ValueError(f"there is no job #{jid}")
    running, code = _still_running(job)
    if running and job["status"] in ("starting", "running") and job["status"] != "running":
        db.update_job(jid, status="running", started=job.get("started") or time.time())
        job = db.get_job(jid)
    return job


def status_text(jid: int) -> str:
    j = status(jid)
    bits = [f"Job #{j['id']}: {j['status']}", f"project {j['project']}", f"agent {j['agent']}"]
    if j.get("branch"):
        bits.append(f"branch {j['branch']}")
    if j.get("log_path"):
        bits.append("logs available in Settings → Coding jobs")
    return "; ".join(bits)


def list_text() -> str:
    rows = db.list_jobs(20)
    if not rows:
        return "No coding jobs yet."
    return "\n".join(f"#{j['id']} {j['status']} {j['project']} ({j['agent']})" for j in rows)


def logs(jid: int, max_chars: int | None = None) -> str:
    j = db.get_job(jid)
    if not j:
        raise ValueError(f"there is no job #{jid}")
    path = Path(j.get("log_path") or "")
    try:
        data = path.read_text(errors="replace")
    except OSError:
        return "(no log yet)"
    cap = min(int(max_chars or J.get("max_log_chars", 8000)), 20000)
    return data[-cap:]


def log_chunk(jid: int, offset: int, max_bytes: int = 65536) -> tuple[str, int, dict]:
    """(new_text, new_offset, job) for the live log view. Missing/truncated files are safe."""
    job = status(jid)
    offset = max(0, int(offset))
    path = Path(job.get("log_path") or "")
    try:
        resolved = path.resolve()
        if not resolved.is_relative_to(LOG_DIR.resolve()):
            return "", offset, job
        size = resolved.stat().st_size
        if size < offset:
            offset = 0
        with resolved.open("rb") as f:
            f.seek(offset)
            data = f.read(max(1, min(int(max_bytes), 262144)))
    except OSError:
        return "", offset, job
    return data.decode("utf-8", errors="replace"), offset + len(data), job


def stop_job(jid: int) -> str:
    j = db.get_job(jid)
    if not j:
        raise ValueError(f"there is no job #{jid}")
    if j["status"] not in ("starting", "running"):
        return f"Job #{jid} is already {j['status']}."
    if j.get("unit") and SYSTEMCTL:
        subprocess.run([SYSTEMCTL, "--user", "stop", j["unit"]], capture_output=True, timeout=15)
    elif j.get("pid"):
        try:
            os.killpg(int(j["pid"]), 15)
        except OSError:
            pass
    db.update_job(jid, status="stopped", ended=time.time())
    return f"Job #{jid} stopped."


def _steer_prompt(jid: int, old_prompt: str, instruction: str) -> str:
    try:
        tail = logs(jid, 2000)
    except (ValueError, OSError):
        tail = "(no log)"
    prompt = (
        f"You are continuing coding job #{jid} in the same folder. This is a fresh agent turn.\n"
        f"Previous request:\n{(old_prompt or '(not recorded)')[:3000]}\n"
        f"Last log output:\n{tail}\n"
        f"New instruction from the user:\n{instruction[:2000]}\n"
        "Continue from the current files. Do not start over. Verify your work."
    )
    if len(prompt) > 8000:
        prompt = prompt[:7990] + "\n[...truncated]"
    return prompt


def steer_job(jid: int, instruction: str) -> dict:
    """Stop a running job and continue it with a new instruction in the same worktree."""
    job = db.get_job(jid)
    if not job:
        raise LookupError(f"there is no job #{jid}")
    instruction = (instruction or "").strip()
    if not instruction:
        raise ValueError("type an instruction for the follow-up job")
    if len(instruction) > 4000:
        raise ValueError("the instruction is too long (max 4000 characters)")
    if job["status"] not in ("starting", "running"):
        raise JobConflict(f"job #{jid} is {job['status']}; only a running job can be steered")
    worktree = job.get("worktree") or ""
    if not worktree or not Path(worktree).is_dir():
        raise JobConflict("the job's working folder no longer exists")
    prev_status = job["status"]
    prev_ended = job.get("ended")
    old_prompt = job.get("prompt") or ""
    old_branch = job.get("branch") or ""
    old_direct = bool(job.get("direct"))
    conversation_id = job.get("conversation_id")
    project = job.get("project") or ""
    agent = job.get("agent") or ""

    stop_job(jid)
    deadline = time.time() + 5
    while time.time() < deadline:
        running, _ = _still_running(job)
        if not running:
            break
        time.sleep(0.1)
    else:
        # The process outlived the stop request; don't start a second agent on a live tree.
        db.update_job(jid, status=prev_status, ended=prev_ended)
        raise RuntimeError("the job did not stop in time; the follow-up was not started")

    prompt = _steer_prompt(jid, old_prompt, instruction)
    # Hand the worktree to the follow-up before creating it, so cleanup of the old
    # job can never delete the tree the new job is working in.
    db.update_job(jid, status="steered", ended=time.time(), worktree="")
    try:
        new = create_job(project, agent, prompt, conversation_id, direct=old_direct,
                         reuse_worktree=worktree, reuse_branch=old_branch)
    except Exception:
        db.update_job(jid, status="stopped", ended=time.time(), worktree=worktree)
        raise
    log.info("job #%s steered into #%s", jid, new["id"])
    return new


def cleanup_job(jid: int) -> bool:
    j = db.get_job(jid)
    if not j:
        return False
    if j["status"] in ("starting", "running"):
        stop_job(jid)
    worktree = j.get("worktree") or ""
    project = load_projects().get(j.get("project") or "")
    if worktree and not j.get("direct") and Path(worktree).is_dir():
        if project:
            _gitsafe().run(["-C", project, "worktree", "remove", "--force", worktree], cwd=project,
                           timeout=60, roots=[Path(project)], also_write=[WORKTREE_DIR])
            _gitsafe().run(["-C", project, "worktree", "prune"], cwd=project,
                           timeout=20, roots=[Path(project)], also_write=[WORKTREE_DIR])
        shutil.rmtree(worktree, ignore_errors=True)
    log_path = j.get("log_path") or ""
    if log_path:
        try:
            Path(log_path).unlink()
        except OSError:
            pass
    if worktree:
        try:
            _taskstate_path(worktree).unlink()
        except OSError:
            pass
    shutil.rmtree(CERYS_DIR / str(jid), ignore_errors=True)
    if j.get("unit") and SYSTEMCTL:
        subprocess.run([SYSTEMCTL, "--user", "stop", j["unit"]], capture_output=True, timeout=10)
        subprocess.run([SYSTEMCTL, "--user", "reset-failed", j["unit"]], capture_output=True, timeout=5)
    return db.delete_job(jid)


def cleanup_old(now: float | None = None) -> int:
    now = time.time() if now is None else now
    days = int(PRIVACY.get("job_days", 30))
    cap = int(PRIVACY.get("max_jobs", 100))
    removed = 0
    jobs = db.list_jobs(10000)
    finished = [j for j in jobs if j["status"] not in ("starting", "running")]
    over = {j["id"] for j in finished[cap:]}   # newest first: the tail is oldest
    for j in finished:
        if (days > 0 and j.get("ended") and j["ended"] < now - days * 86400) or j["id"] in over:
            if cleanup_job(j["id"]):
                removed += 1
    return removed


def forget_all() -> int:
    removed = 0
    for j in db.list_jobs(10000):
        if cleanup_job(j["id"]):
            removed += 1
    shutil.rmtree(JOBS_DIR, ignore_errors=True)
    for d in (JOBS_DIR, WORKTREE_DIR, LOG_DIR, CERYS_DIR):
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(d, 0o700)
    return removed


def sweep_orphans() -> int:
    """Remove worktrees and logs whose job record is gone (e.g. after retention/forget)."""
    known = {str(j["id"]) for j in db.list_jobs(10000)}
    removed = 0
    for p in list(WORKTREE_DIR.iterdir()):
        if p.name not in known and p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
            removed += 1
    for p in list(LOG_DIR.iterdir()):
        if p.name.removesuffix(".log") not in known and p.is_file():
            p.unlink(missing_ok=True)
            removed += 1
    for p in list(CERYS_DIR.iterdir()):
        if p.name not in known and p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
            removed += 1
    return removed
