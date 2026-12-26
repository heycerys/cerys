"""Opt-in post-edit quality hooks: auto-format and lint after successful file edits.

Lazy stdlib-only module (imported only after a successful edit when config/env enables it).
Zero cost when off: no config read at startup, no import, no subprocess.

Config (config.json owner-only, env overrides):
  "post_edit": {
    "format": false,        # CERYS_POST_EDIT_FORMAT=1 to opt in
    "lint": false,          # CERYS_POST_EDIT_LINT=1 to opt in
    "formatters": {},       # extension -> argv list (or string) with {path} and {root}
    "linters": {},          # extension -> argv list (or string) with {path} and {root}
    "timeout_s": 5,
    "max_output_chars": 1500
  }

Built-in auto-detection when the maps are empty (only if the binary is installed):
  format: .py ruff format -> black; .js/.ts/.json/.md/.css/.html prettier;
          .rs rustfmt; .go gofmt
  lint:   .py ruff check -> pyflakes
Owner commands run as argv (no shell), cwd=project root, timeout, captured output; output is
redacted and capped. Failures/timeouts never fail the edit; the edit result just gets a note.
Files outside the project root and non-regular files are skipped.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from pathlib import Path

DEFAULTS = {
    "format": False,
    "lint": False,
    "formatters": {},
    "linters": {},
    "timeout_s": 5,
    "max_output_chars": 1500,
}


def _config_dir() -> Path:
    base = os.environ.get("CERYS_DESK_CONFIG_DIR")
    return Path(base).expanduser() if base else Path.home() / ".config" / "cerys" / "desk"


def _truthy(v) -> bool:
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return bool(v)
    return str(v or "").strip().lower() in ("1", "true", "yes", "on")


_cache: dict = {"sig": None, "cfg": None}


def _raw_config() -> dict:
    path = _config_dir() / "config.json"
    try:
        st = path.stat()
        sig = (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return {}
    if _cache["sig"] == sig and _cache["cfg"] is not None:
        return dict(_cache["cfg"])
    data = {}
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(loaded, dict) and isinstance(loaded.get("post_edit"), dict):
            data = dict(loaded["post_edit"])
    except (OSError, ValueError):
        data = {}
    _cache.update(sig=sig, cfg=data)
    return dict(data)


def config() -> dict:
    cfg = dict(DEFAULTS)
    raw = _raw_config()
    for key in ("format", "lint"):
        if key in raw:
            cfg[key] = _truthy(raw[key])
    for key in ("formatters", "linters"):
        if isinstance(raw.get(key), dict):
            cfg[key] = dict(raw[key])
    for key in ("timeout_s", "max_output_chars"):
        try:
            n = int(raw.get(key, cfg[key]))
        except (TypeError, ValueError):
            n = cfg[key]
        if key == "timeout_s":
            cfg[key] = max(1, min(60, n))
        else:
            cfg[key] = max(200, min(20000, n))
    for env, key in (("CERYS_POST_EDIT_FORMAT", "format"), ("CERYS_POST_EDIT_LINT", "lint")):
        if env in os.environ:
            cfg[key] = _truthy(os.environ[env])
    return cfg


def enabled() -> bool:
    cfg = config()
    return bool(cfg.get("format") or cfg.get("lint"))


def _norm_ext(key: str) -> str:
    k = str(key or "").strip().lower()
    return k if k.startswith(".") else "." + k


def _argv(spec, path: Path, root: Path) -> list[str] | None:
    if isinstance(spec, str):
        try:
            parts = shlex.split(spec)
        except ValueError:
            return None
    elif isinstance(spec, (list, tuple)):
        parts = [str(x) for x in spec]
    else:
        return None
    if not parts:
        return None
    vals = {"{path}": str(path), "{root}": str(root)}
    out = []
    for part in parts:
        for k, v in vals.items():
            part = part.replace(k, v)
        out.append(part)
    if "{path}" not in " ".join(str(x) for x in (spec if isinstance(spec, (list, tuple)) else [spec])):
        out.append(str(path))
    return out


def _builtin(ext: str, kind: str, path: Path, root: Path) -> tuple[str, list[str]] | None:
    if kind == "format":
        if ext == ".py":
            if shutil.which("ruff"):
                return "ruff", ["ruff", "format", str(path)]
            if shutil.which("black"):
                return "black", ["black", "-q", str(path)]
        elif ext in (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".json", ".md", ".css",
                     ".scss", ".html", ".yaml", ".yml"):
            if shutil.which("prettier"):
                return "prettier", ["prettier", "--write", str(path)]
        elif ext == ".rs":
            if shutil.which("rustfmt"):
                return "rustfmt", ["rustfmt", str(path)]
        elif ext == ".go":
            if shutil.which("gofmt"):
                return "gofmt", ["gofmt", "-w", str(path)]
        return None
    if ext == ".py":
        if shutil.which("ruff"):
            return "ruff", ["ruff", "check", "--output-format", "concise", str(path)]
        if shutil.which("pyflakes"):
            return "pyflakes", ["pyflakes", str(path)]
    return None


def _select(cfg: dict, kind: str, ext: str, path: Path, root: Path):
    table = cfg.get("formatters" if kind == "format" else "linters") or {}
    for key, spec in table.items():
        if _norm_ext(key) == ext:
            argv = _argv(spec, path, root)
            if argv:
                return argv[0], argv
            return None
    return _builtin(ext, kind, path, root)


def _redact(text: str) -> str:
    try:
        import safety
        return safety.redact(str(text))
    except Exception:
        return str(text)


def _run(argv: list[str], root: Path, timeout: float) -> tuple[int | None, str, str]:
    """Run one owner-configured/builtin command; returns (rc|None timeout, output, error)."""
    if not shutil.which(argv[0]):
        return None, "", "command not found"
    try:
        import confined                                    # a formatter's or linter's settings in the project are programs too
        r = confined.quiet(argv, root, timeout)
        out = ((r.stderr or "") + ("\n" if r.stderr and r.stdout else "") + (r.stdout or "")).strip()
        return r.returncode, out, ""
    except subprocess.TimeoutExpired:
        return None, "", f"timed out after {timeout:g}s"
    except FileNotFoundError:
        return None, "", "command not found"
    except OSError as e:
        return None, "", str(e)[:200]


def apply(path: Path, result: str, project_root: Path | None = None) -> str:
    """Run enabled format/lint hooks on one edited file and return result with compact notes."""
    cfg = config()
    if not (cfg["format"] or cfg["lint"]):
        return result
    root = Path(project_root or os.getcwd()).resolve()
    try:
        p = Path(path).resolve()
    except OSError:
        return result
    if p.is_symlink() or not p.is_file():
        return result
    if p != root and root not in p.parents:
        return result
    ext = p.suffix.lower()
    timeout = float(cfg.get("timeout_s") or 5)
    max_out = int(cfg.get("max_output_chars") or 1500)
    notes: list[str] = []

    if cfg["format"]:
        picked = _select(cfg, "format", ext, p, root)
        if picked:
            name, argv = picked
            try:
                before = p.read_bytes()
            except OSError:
                before = None
            rc, out, err = _run(argv, root, timeout)
            if rc is None:
                notes.append(f"[format {name} failed: {err}; edit kept]")
            elif rc != 0:
                detail = _redact(out)[:max_out]
                notes.append(f"[format {name} failed (exit {rc})" + (f": {detail}" if detail else "")
                             + "; edit kept]")
            else:
                try:
                    after = p.read_bytes()
                except OSError:
                    after = None
                if before != after:
                    notes.append(f"[formatted with {name}]")

    if cfg["lint"]:
        picked = _select(cfg, "lint", ext, p, root)
        if picked:
            name, argv = picked
            rc, out, err = _run(argv, root, timeout)
            if rc is None:
                notes.append(f"[lint {name} failed: {err}]")
            elif out.strip():
                detail = _redact(out).strip()[:max_out]
                if len(out.strip()) > len(detail):
                    detail += "\n[...lint output capped]"
                notes.append(f"[lint {name}]\n{detail}")

    if not notes:
        return result
    return result + ("\n\n" if result else "") + "\n".join(notes)
