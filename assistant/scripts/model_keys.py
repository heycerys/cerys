#!/usr/bin/env python3
"""Model keys for the model door (server/door.py): her model for this computer's own tools, one key per tool.

    scripts/model_keys.py add <tool>        make a key for a tool (e.g. thinktank); --replace makes a new one
    scripts/model_keys.py list              the tools that have a key, with the date each was made
    scripts/model_keys.py revoke <tool>     delete a tool's key: it can't use her any more

A key is a file, `<keys folder>/<tool>.key` (folder 0700, file 0600; default ~/.config/cerys/keys, or
CERYS_DOOR_KEYS). The tool reads it from there; the brain reads the same folder on every call, so a new or revoked
key works at once, without a restart. This script never prints a key.

A key opens /v1 only (a plain completion on her engine: no tools, no memory, nothing stored), and only from this
computer. Stdlib only.
"""
import argparse
import os
import re
import secrets
import sys
import time
import tomllib
from pathlib import Path

PREFIX = "cerys-mk-"
NAME = re.compile(r"^[a-z][a-z0-9-]{0,23}$")
SETTINGS_PATH = Path(__file__).resolve().parent.parent / "config" / "settings.toml"


def keys_dir() -> Path:
    raw = os.environ.get("CERYS_DOOR_KEYS")
    if not raw:
        raw = "~/.config/cerys/keys"
        try:
            with open(SETTINGS_PATH, "rb") as f:
                raw = tomllib.load(f).get("door", {}).get("keys_dir") or raw
        except (OSError, tomllib.TOMLDecodeError):
            pass
    return Path(raw).expanduser()


def _folder() -> Path:
    d = keys_dir()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    return d


def add(name: str, replace: bool = False) -> Path:
    path = _folder() / f"{name}.key"
    if path.exists() or path.is_symlink():
        if not replace:
            raise SystemExit(f"{name} already has a key ({path}); --replace makes a new one (the old one stops working)")
        path.unlink()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(PREFIX + secrets.token_urlsafe(32) + "\n")
    os.chmod(path, 0o600)
    return path


def listing() -> list[tuple[str, str]]:
    d = keys_dir()
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.key")):
        if NAME.match(p.stem) and p.is_file() and not p.is_symlink():
            out.append((p.stem, time.strftime("%Y-%m-%d %H:%M", time.localtime(p.stat().st_mtime))))
    return out


def revoke(name: str) -> bool:
    path = keys_dir() / f"{name}.key"
    if not (path.exists() or path.is_symlink()):
        return False
    path.unlink()
    return True


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Model keys for her model door (/v1).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="make a key for a tool")
    a.add_argument("name")
    a.add_argument("--replace", action="store_true", help="make a new key (the old one stops working)")
    sub.add_parser("list", help="the tools that have a key")
    r = sub.add_parser("revoke", help="delete a tool's key")
    r.add_argument("name")
    args = ap.parse_args(argv)
    if args.cmd in ("add", "revoke") and not NAME.match(args.name):
        print("a tool's name is lowercase letters, digits and dashes (up to 24), starting with a letter",
              file=sys.stderr)
        return 2
    if args.cmd == "add":
        path = add(args.name, args.replace)
        print(f"{args.name}: key made in {path} (0600). The tool reads it from there; it opens /v1 only, "
              f"from this computer.")
    elif args.cmd == "list":
        rows = listing()
        if not rows:
            print(f"no model keys ({keys_dir()})")
        for name, made in rows:
            print(f"{name:<24} made {made}")
    else:
        print(f"{args.name}: key deleted" if revoke(args.name) else f"{args.name} has no key")
    return 0


if __name__ == "__main__":
    sys.exit(main())
