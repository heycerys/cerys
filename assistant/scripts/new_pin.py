#!/usr/bin/env python3
"""Make her copy of a Strata version ahead of time. Nobody has to: the first switch to a model that was set up with a newer Strata
makes the copy by itself (scripts/engine_models.py). This does the same without a switch, and says what it finds.

    .venv/bin/python scripts/new_pin.py                    # what it would do; nothing changes
    .venv/bin/python scripts/new_pin.py --apply            # do it (the newest Strata here)
    .venv/bin/python scripts/new_pin.py --version 0.1.84 --apply

  1. checks every ELF program and library in each engine component folder that a model of this Strata version uses for network code
     (scripts/engine_check.py; it is ELF-only, and the unit's PrivateNetwork=yes is the primary guard for the Python server too). An
     engine has a version of its own, often an older one than the Strata Terminal's. Any finding stops it before anything changes;
  2. copies the Terminal into engines/strata-<version>/terminal, owner-only, with a private home/ and state/, and records every file in
     MANIFEST.sha256 (scripts/setup_engine.py --verify checks it).
Her other copies stay, her model stays, and nothing points at the new copy until a switch does.
"""
import argparse
import sys
from pathlib import Path

import engine_check
import engine_models as em


def engines_of(e: dict, version: str) -> list[Path]:
    """The engines of the models that were set up with this Strata version."""
    out = []
    for name, (_, cfg) in sorted(em.terminal_configs(e).items()):
        ref = str(cfg.get("exe") or "")
        if em._version_of(Path(str(cfg.get("cwd") or ""))) != version or not ref.startswith("component:"):
            continue
        vision = (cfg.get("vision") or {}).get("exe")
        folder = em.find_component(e, ref.split(":", 1)[1], Path(str(vision)).expanduser().parent if vision else None)
        if folder not in out:
            out.append(folder)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Make her copy of a Strata version ahead of time.")
    ap.add_argument("--version", help="the Strata version (default: the newest one installed)")
    ap.add_argument("--apply", action="store_true", help="do it (without this, only say what would happen)")
    a = ap.parse_args()
    e = em.load_settings()
    terms, mine = em.terminals(e), em.her_copies(e)
    if not terms:
        print("no Strata found under", e["strata_root"], file=sys.stderr)
        return 1
    ver = a.version or max(terms, key=em._version_key)
    if ver not in terms:
        print(f"no Strata {ver} here; installed: {', '.join(sorted(terms, key=em._version_key))}", file=sys.stderr)
        return 1
    print("her copies:", ", ".join(sorted(mine, key=em._version_key)) or "none")
    if ver in mine:
        print(f"she has a copy of Strata {ver} already: {mine[ver]}")
        return 0
    new = e["pin_dir"].parent / f"strata-{ver}"
    copies = {terms[ver]: new / "terminal"}
    print(f"new copy: {new}, from {terms[ver]}")
    bad = False
    try:
        for folder in engines_of(e, ver):
            found = engine_check.findings(folder)
            bad = bad or bool(found)
            print(f"  engine {em._component_id(folder)} {folder.name}: {'; '.join(found) or 'no network code'}")
    except em.ModelError as err:
        print(f"  {err}", file=sys.stderr)
        return 1
    if bad:
        print("stopped: an engine could use the network; nothing was changed", file=sys.stderr)
        return 1
    if more := em.full_copy(copies):
        print(f"this disk can't share files between copies: it takes {more / 2**30:.0f} GB")
    if not a.apply:
        print("dry run: nothing changed. Add --apply to do it.")
        return 0
    try:
        em.make_copy(e, new, copies, say=lambda m: print("  " + m))
    except em.ModelError as err:
        print(f"can't: {err}", file=sys.stderr)
        return 1
    print(f"done. A model of Strata {ver} runs in it once she is switched to one (/model).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
