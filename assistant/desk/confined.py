"""Her commands in the sandbox (../scripts/sandbox.py): run_shell, run_python, run_file, shell_start, look_at_terminal, in both Repls and in her
coding jobs. On by default; /sandbox on|off for this session, `"sandbox": false` in her config for good.

What runs outside is decided in safety.py (they asked for it themselves, or said yes), never here and never by an argument of hers: a command that has no
yes on record is run inside. Programs that the desk starts by itself in the project (git for the file list, tsc, linters, language servers) go in too:
they run what the project says, and a command may have written that.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

# Her commands are written for bash, and so are most scripts. Where /bin/sh is dash (Debian, Ubuntu) it refuses some, and can lose a Ctrl+C while it starts a program.
SHELL = "/bin/bash" if os.path.exists("/bin/bash") else "/bin/sh"
INSIDE_FIRST = "[Sandbox] This ran inside, where most things work. If that is what stopped it, send exactly the same call once more with outside=true: then they are asked."
policy = None                      # callable: the session's Safety (cerys.py); without it the project is tools.PROJECT_DIR
_switch: bool | None = None        # /sandbox on|off, until they leave


def sandbox():
    from safety import Safety
    return Safety.shared_rule("sandbox")


def mode() -> str:
    """on | off | job. "job" (set by the brain, server/jobs.py): nobody is there, and the task's words may be hers, so nothing goes outside."""
    given = os.environ.get("CERYS_SANDBOX", "").strip().lower()
    if given == "job":
        return "job"
    if _switch is not None:
        return "on" if _switch else "off"
    if given:
        return "off" if given in ("0", "off", "false", "no") else "on"
    import config
    return "on" if config.load().get("sandbox", True) else "off"


def switch(on: bool) -> None:
    global _switch
    _switch = bool(on)


def missing() -> str:
    """Why there is no sandbox although it is switched on; empty when there is one, or when it is off."""
    return "" if mode() == "off" else sandbox().why_not()


def active() -> bool:
    return mode() != "off" and not sandbox().why_not()


def box():
    if policy is not None:
        made = policy().box()
    else:
        import tools
        made = sandbox().Box([Path(tools.PROJECT_DIR)], nobody=mode() == "job")
    made.path = _first_path
    return made


def warm() -> None:
    if mode() != "off":
        sandbox().warm()


def outside(tool: str, text: str, cwd: str) -> bool:
    """Is there a yes for exactly this command? Used up by asking."""
    return not active() or (policy is not None and policy().take_outside(tool, text, cwd))


def outside_env() -> dict[str, str]:
    """For what runs outside while the sandbox is on: programs of the project come last in PATH, so that a `git` which a command put into
    .venv/bin isn't the one that pushes."""
    env = dict(os.environ)
    if active():
        roots = box().roots
        rows = [d for d in env.get("PATH", "").split(os.pathsep) if d]
        late = [d for d in rows if not os.path.isabs(d) or any(r == Path(d).resolve() or r in Path(d).resolve().parents for r in [*roots, Path("/tmp"), Path("/var/tmp")])]
        env["PATH"] = os.pathsep.join([d for d in rows if d not in late] + [d for d in late if os.path.isabs(d)])
    return env


_first_path = ""


def settle_path() -> None:
    """Once, when she is started from a terminal: the same for the programs the desk itself starts (git, rg, node). Her commands keep their order."""
    global _first_path
    if active() and not _first_path:
        _first_path, os.environ["PATH"] = os.environ.get("PATH", ""), outside_env()["PATH"]


def popen(argv: list[str], cwd: str | Path, **kw) -> subprocess.Popen:
    """Like Popen, inside when there is a sandbox. For programs the desk starts itself and keeps (language servers)."""
    if not active():
        return subprocess.Popen(argv, cwd=str(cwd), **kw)
    return box().start(argv, cwd, **kw)


def quiet(argv: list[str], cwd: str | Path, timeout: float, text: bool = True) -> subprocess.CompletedProcess:
    """subprocess.run for the desk's own look at the project (git, tsc, a linter), inside when there is a sandbox, and there without a network."""
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.PIPE, "stderr": subprocess.PIPE, **({"text": True, "errors": "replace"} if text else {})}
    proc = box().start(argv, cwd, quick=True, **kw) if active() else subprocess.Popen(argv, cwd=str(cwd), **kw)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.communicate()
        raise
    return subprocess.CompletedProcess(argv, proc.returncode, out, err)


def status_text() -> str:
    """/sandbox"""
    now = mode()
    if now == "off":
        return "Off: her commands run with all your rights. /sandbox on"
    if why := missing():
        return f"There is no sandbox on this computer: {why}. Her commands run with all your rights."
    b = box()
    where = [str(r).replace(str(Path.home()), "~", 1) for r in b.roots] or ["no project: she was started in your home folder"]
    lines = ["On, for the commands she runs in this session.", "  write     " + ", ".join(where) + "; temp folders; build caches of her own",
             "  read      everything you can, except keys and secrets", "  network   on", "  not there Docker, systemd, your desktop, the graphics card, other programs",
             "  outside   what you ask for yourself (\"push it\", \"install this\", \"restart the service\"); for anything else she asks"]
    if policy is not None and (kinds := sorted(k.split(": ", 1)[1] for k in policy().yes_kinds if k.startswith("outside: "))):
        lines.append("  always    " + ", ".join(kinds) + " (until you leave)")
    return "\n".join([*lines, "/sandbox off switches it off until you leave. /grant <folder> adds a folder she may write in."])
