"""Git worktree isolation + session working-directory switching.

Lazy stdlib-only module (imported only when a worktree/session tool is called): creates linked git
worktrees under an owner-only cache folder, lists/removes them safely, and switches the session's
working directory (updating Cerys's safety roots through cerys.set_workdir).

Worktrees of the repository that contains Cerys's own source are recorded in
safety.EXTRA_PROTECTED, so edits there still require the /selfedit grant (the copy is not a
back door around owner-source protection).
"""

from __future__ import annotations

import hashlib
import importlib.util
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

HOME = Path.home()
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
_PREVIOUS: list[str] = []


class WorktreeError(ValueError):
    """A refusal or git failure whose message is safe to show to the model and the owner."""


def _cache_root() -> Path:
    override = os.environ.get("CERYS_CACHE_DIR")
    return Path(override).expanduser() if override else HOME / ".cache" / "cerys"


def worktrees_root() -> Path:
    override = os.environ.get("CERYS_WORKTREES_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return _cache_root() / "worktrees"


def _owner_dir(path: Path) -> Path:
    if path.is_symlink():
        raise WorktreeError(f"refusing symlinked storage directory: {path}")
    path.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        os.chmod(path, 0o700)
    except OSError:
        pass
    return path


_gitsafe_cache = None


def _gitsafe():
    global _gitsafe_cache
    if _gitsafe_cache is None:
        spec = importlib.util.spec_from_file_location("cerys_gitsafe", Path(__file__).resolve().parent.parent / "scripts" / "gitsafe.py")
        assert spec and spec.loader
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _gitsafe_cache = mod
    return _gitsafe_cache


def _git(args: list[str], cwd: Path | None = None, timeout: float = 30, *, also_write: list[Path] | tuple[Path, ...] = ()) -> subprocess.CompletedProcess:
    try:
        return _gitsafe().run(args, cwd, timeout, also_write=also_write)
    except FileNotFoundError:
        raise WorktreeError("git isn't installed here")
    except subprocess.TimeoutExpired:
        raise WorktreeError(f"git {args[0]} timed out after {int(timeout)}s")


def _err(r: subprocess.CompletedProcess, fallback: str) -> str:
    text = (r.stderr or r.stdout or "").strip().splitlines()
    return (text[-1] if text else fallback)[:300]


def current_repo() -> Path:
    """Top-level folder of the git repository containing the current working directory."""
    r = _git(["rev-parse", "--show-toplevel"], cwd=Path(os.getcwd()))
    if r.returncode != 0:
        raise WorktreeError("not inside a git repository: " + _err(r, "git rev-parse failed"))
    return Path((r.stdout or "").strip()).resolve()


def _common_dir(repo: Path) -> Path:
    r = _git(["rev-parse", "--git-common-dir"], cwd=repo)
    if r.returncode != 0:
        return repo
    raw = Path((r.stdout or "").strip())
    if not raw.is_absolute():
        raw = (repo / raw)
    try:
        return raw.resolve()
    except OSError:
        return repo


def _repo_slug(repo: Path) -> str:
    common = _common_dir(repo)
    digest = hashlib.sha1(str(common).encode("utf-8")).hexdigest()[:8]
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", repo.name).strip("-") or "repo"
    return f"{name}-{digest}"


def _desk_repo(repo: Path) -> bool:
    """True when this repo contains Cerys's own desk source."""
    try:
        import safety
        desk = Path(safety.REPO).resolve()
        p = repo.resolve()
        return p == desk or p in desk.parents
    except Exception:
        return False


def _register_protected(path: Path, repo: Path) -> None:
    if not _desk_repo(repo):
        return
    try:
        import safety
        roots = getattr(safety, "EXTRA_PROTECTED", None)
        if roots is None:
            roots = set()
            safety.EXTRA_PROTECTED = roots
        roots.add(Path(path).resolve())
    except Exception:
        pass


def _unregister_protected(path: Path) -> None:
    try:
        import safety
        roots = getattr(safety, "EXTRA_PROTECTED", None)
        if roots is not None:
            roots.discard(Path(path).resolve())
    except Exception:
        pass


def parse_worktrees(porcelain: str) -> list[dict]:
    """Parse `git worktree list --porcelain` into dicts (first entry is the main worktree)."""
    out: list[dict] = []
    cur: dict = {}

    def flush():
        if cur.get("path"):
            out.append(dict(cur))
        cur.clear()

    for line in (porcelain or "").splitlines():
        if not line.strip():
            flush()
            continue
        key, _, value = line.partition(" ")
        if key == "worktree":
            cur["path"] = value.strip()
        elif key == "HEAD":
            cur["head"] = value.strip()
        elif key == "branch":
            cur["branch"] = value.strip()
        elif key in ("detached", "bare"):
            cur[key] = True
    flush()
    for i, rec in enumerate(out):
        rec["main"] = i == 0
        branch = rec.get("branch") or ""
        rec["branch_name"] = branch.rsplit("/", 1)[-1] if branch else ""
    return out


def list_worktrees(repo: Path | None = None) -> list[dict]:
    repo = repo or current_repo()
    r = _git(["-C", str(repo), "worktree", "list", "--porcelain"], cwd=repo)
    if r.returncode != 0:
        raise WorktreeError("could not list worktrees: " + _err(r, "git worktree list failed"))
    return parse_worktrees(r.stdout)


def _label(rec: dict) -> str:
    name = Path(rec["path"]).name
    branch = rec.get("branch_name") or ("detached" if rec.get("detached") else "?")
    return f"{name} (branch {branch})"


def create(name: str, base: str = "") -> str:
    name = str(name or "").strip()
    if not NAME_RE.match(name) or name in (".", ".."):
        raise WorktreeError("worktree name must be 1-64 letters, digits, dot, dash or underscore, "
                            "starting with a letter or digit")
    repo = current_repo()
    branch = f"cerys/{name}"
    exists = _git(["-C", str(repo), "show-ref", "--verify", "--quiet", f"refs/heads/{branch}"], cwd=repo)
    if exists.returncode == 0:
        raise WorktreeError(f"branch {branch} already exists; pick another name")
    parent = _owner_dir(_owner_dir(worktrees_root()) / _repo_slug(repo))
    target = parent / name
    if target.exists() or target.is_symlink():
        raise WorktreeError(f"a worktree folder already exists at {target}")
    args = ["-C", str(repo), "worktree", "add", "-b", branch, str(target)]
    base = str(base or "").strip()
    if base:
        args.append(base)
    r = _git(args, cwd=repo, timeout=60, also_write=[target.parent])
    if r.returncode != 0:
        raise WorktreeError("git worktree add failed: " + _err(r, "unknown git error"))
    _register_protected(target, repo)
    origin = base or "HEAD"
    return (f"Created git worktree '{name}' at {target} (branch {branch}, from {origin}). "
            "Use worktree_enter to work in it.")


def _resolve(ref: str, repo: Path | None = None) -> tuple[dict, list[dict]]:
    raw = str(ref or "").strip()
    if not raw:
        raise WorktreeError("say which worktree (its name, branch name or path; see worktree_list)")
    recs = list_worktrees(repo)
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = (Path(os.getcwd()) / candidate)
    try:
        cand_res = candidate.resolve()
    except OSError:
        cand_res = candidate
    for rec in recs:
        try:
            rp = Path(rec["path"]).resolve()
        except OSError:
            rp = Path(rec["path"])
        if raw == rec["path"] or cand_res == rp:
            return rec, recs
    q = raw.strip("/").lower()
    matches = []
    for rec in recs:
        p = Path(rec["path"])
        names = {p.name.lower(), rec.get("branch_name", "").lower(),
                 (rec.get("branch") or "").lower()}
        if q in names or (rec.get("branch") or "").lower().endswith("/" + q):
            matches.append(rec)
    if len(matches) == 1:
        return matches[0], recs
    if len(matches) > 1:
        raise WorktreeError(f"worktree name {ref!r} is ambiguous: "
                            + ", ".join(_label(m) for m in matches))
    available = ", ".join(_label(r) for r in recs) or "none"
    raise WorktreeError(f"no worktree matches {ref!r} (available: {available})")


def resolve(ref: str) -> dict:
    rec, _recs = _resolve(ref)
    return rec


def remove(ref: str, force: bool = False) -> str:
    rec, recs = _resolve(ref)
    path = Path(rec["path"])
    if rec.get("main"):
        raise WorktreeError("that is the main working tree; worktree_remove only removes linked "
                            "worktrees")
    try:
        current = Path(os.getcwd()).resolve()
    except OSError:
        current = Path(os.getcwd())
    try:
        target = path.resolve()
    except OSError:
        target = path
    if current == target or target in current.parents:
        raise WorktreeError("you're inside that worktree; run worktree_exit first, then remove it")
    main = next((Path(r["path"]) for r in recs if r.get("main")), None)
    if main is None:
        raise WorktreeError("could not find the main worktree for this repository")
    args = ["-C", str(main), "worktree", "remove"]
    if force:
        args.append("--force")
    args.append(str(path))
    r = _git(args, cwd=main, timeout=60, also_write=[path.parent])
    if r.returncode != 0:
        detail = _err(r, "git worktree remove failed")
        hint = "" if force else " (it may have uncommitted changes; commit them or use force=true)"
        raise WorktreeError("git worktree remove failed: " + detail + hint)
    _git(["-C", str(main), "worktree", "prune"], cwd=main, also_write=[path.parent])
    _unregister_protected(path)
    branch = rec.get("branch_name") or ""
    tail = f" (branch {rec.get('branch')} kept)" if rec.get("branch") else ""
    return f"Removed git worktree {_label(rec)} at {path}{tail}."


def _safe_root(path: Path, *, strict: bool = False) -> None:
    """Refuse a sensitive, own-settings, Planner or home folder as a working root."""
    try:
        import safety
        if strict and not safety.Safety([path], trust=True)._workable(path):
            raise WorktreeError(f"refusing {path}: keys, her own settings/source, the Planner or home are never working roots")
        if not strict and (safety.Safety.is_sensitive(path) or safety.own_settings(path)
                           or path == HOME or HOME in path.parents
                           or path.resolve() == safety.planner_dir() or safety.planner_dir() in path.resolve().parents
                           or not safety.Safety.shared_rule("sandbox").is_project(path.resolve())):
            raise WorktreeError(f"refusing {path}: a sensitive or protected folder cannot become the working root")
    except WorktreeError:
        raise
    except Exception:
        spec = importlib.util.spec_from_file_location("cerys_sensitive", Path(__file__).resolve().parent.parent / "scripts" / "sensitive.py")
        _sensitive = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(_sensitive)
        if _sensitive.reason(path) or path == HOME or HOME in path.parents:
            raise WorktreeError(f"refusing {path}: a sensitive or protected folder cannot become the working root")


def enter(ref: str, setter, current_dir: str = "") -> str:
    rec = resolve(ref)
    current_dir = current_dir or os.getcwd()
    path = Path(rec["path"])
    if not path.is_dir():
        raise WorktreeError(f"worktree folder is missing: {path}")
    _safe_root(path)
    _PREVIOUS.append(str(Path(current_dir).resolve()))
    setter(str(path))
    branch = rec.get("branch_name") or ("detached" if rec.get("detached") else "?")
    return (f"Entered worktree {path.name} (branch {branch}) at {path}. Working directory is now "
            f"{path}; safety roots cover this worktree. Use worktree_exit to return.")


def exit_worktree(setter) -> str:
    if not _PREVIOUS:
        raise WorktreeError("no previous working directory to return to (worktree_exit only "
                            "returns from a worktree entered with worktree_enter)")
    prev = Path(_PREVIOUS[-1])
    if not prev.is_dir():
        raise WorktreeError(f"previous working directory is gone: {prev}")
    _PREVIOUS.pop()
    setter(str(prev))
    return f"Left the worktree; working directory is now {prev}."


def session_move(path: str, setter, current_dir: str) -> str:
    raw = str(path or "").strip()
    if not raw:
        raise WorktreeError("a directory path is required")
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = Path(current_dir) / p
    try:
        p = p.resolve()
    except OSError as e:
        raise WorktreeError(f"invalid directory: {e}")
    if not p.exists():
        raise WorktreeError(f"directory not found: {p}")
    if not p.is_dir():
        raise WorktreeError(f"not a directory: {p}")
    _safe_root(p, strict=True)
    _PREVIOUS.clear()
    setter(str(p))
    return (f"Working directory changed to {p}. Safety roots now cover only this folder; file "
            "tools use paths relative to it.")


def reset_previous() -> None:
    """Test/session helper: forget the enter stack."""
    _PREVIOUS.clear()


def cleanup_protected() -> None:
    """Remove worktree-protected roots (tests / session close)."""
    try:
        import safety
        roots = getattr(safety, "EXTRA_PROTECTED", None)
        if roots is not None:
            roots.clear()
    except Exception:
        pass
