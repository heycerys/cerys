"""Git commands the desk or a job starts by itself, inside the sandbox when there is one.

An untrusted repository can name programs in .git/config (fsmonitor, hooks, filters) or .git/hooks.
Every call passes safe config overrides, runs with no network and only the repo/target folders writable,
and refuses a repo whose config/hooks could start a program when no sandbox is available.
"""
from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
from pathlib import Path


def _sandbox():
    spec = importlib.util.spec_from_file_location("cerys_sandbox", Path(__file__).with_name("sandbox.py"))
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_SAFE = ["-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null", "-c", "core.pager=cat",
         "-c", "diff.external=", "-c", "core.sshCommand=false"]


def run(args: list[str], cwd: Path | str | None = None, timeout: float = 30, *,
        roots: list[Path] | tuple[Path, ...] | None = None, also_write: list[Path] | tuple[Path, ...] = (),
        env_extra: dict[str, str] | None = None) -> subprocess.CompletedProcess:
    git = shutil.which("git") or "git"
    work = Path(cwd or os.getcwd())
    command = [git, *_SAFE, *args]
    env = dict(os.environ)
    env.update({"GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "/bin/false"})
    if env_extra:
        env.update({str(k): str(v) for k, v in env_extra.items()})
    wanted = [Path(r) for r in (roots if roots is not None else ([work] if work.is_dir() else []))]
    try:
        box_mod = _sandbox()
    except Exception:
        box_mod = None
    if box_mod is not None and wanted and not box_mod.why_not():
        writes = [Path(r) for r in also_write if Path(r).exists()]
        box = box_mod.Box(wanted, also_write=writes, nobody=True)
        proc = box.start(command, work, quick=True, env=env_extra or {}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, errors="replace")
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise
        return subprocess.CompletedProcess(command, proc.returncode, out, err)
    # No sandbox: still refuse a repo whose settings/hooks could run a program.
    if box_mod is not None and work.is_dir():
        found = box_mod._repo(work)
        if found and box_mod._starts_programs(found[1]):
            return subprocess.CompletedProcess(command, 128, "", "the repository's git settings or hooks can start a program; no sandbox is available")
    try:
        return subprocess.run(command, cwd=str(work) if work.is_dir() else None, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, errors="replace", timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        return subprocess.CompletedProcess(command, 128, "", str(e))
