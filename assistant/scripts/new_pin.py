#!/usr/bin/env python3
"""A new pinned copy of the Strata Terminal for her engine, when the owner's Terminal has moved to a newer version
(docs/ENGINE.md). /model refuses a model set up by a Terminal other than her pinned copy's
version; this makes the copy for the newer one. Pinning a new engine is the owner's call: run it when they ask.

    .venv/bin/python scripts/new_pin.py                    # what it would do; nothing changes
    .venv/bin/python scripts/new_pin.py --apply            # do it (newest Terminal)
    .venv/bin/python scripts/new_pin.py --version 0.1.84 --apply

What --apply does:
  1. checks the Terminal's engines of that version for network code, as the first pin was checked: no network
     libraries, no socket calls, no URLs (docs/ENGINE.md). Any finding stops it before anything changes;
  2. copies the Terminal (<strata_root>/components/control/<version>, or terminal/<version> before 0.1.84) into
     engines/strata-<version>/terminal as reflinks (no extra disk on btrfs), owner-only, with private home/ and state/;
  3. records every file in MANIFEST.sha256 (scripts/setup_engine.py --verify checks it);
  4. points [engine] pin_dir in config/settings.toml and the systemd units in systemd/ at the new copy, and reloads
     systemd. The old copy stays as it was: going back is the same edit the other way.
It doesn't switch her model or restart her engine. Models are pinned into the new copy by the next switch
(scripts/use_model.py <n>), which also restarts her engine; models still set up by the old Terminal must be run once
in the new one first.
"""
import argparse
import re
import subprocess
import sys
from pathlib import Path

import engine_models as em

ROOT = Path(__file__).resolve().parent.parent

# What the first pin was checked for (docs/ENGINE.md)
NET_LIBS = ("libcurl", "libssl", "libcrypto", "libgnutls", "libnghttp", "libresolv", "libzmq", "libwebsockets",
            "libsoup", "libnss_dns")
NET_SYMS = {"socket", "connect", "bind", "listen", "accept", "accept4", "getaddrinfo", "gethostbyname",
            "gethostbyname_r", "getnameinfo", "sendto", "recvfrom", "sendmsg", "recvmsg", "inet_pton", "inet_aton",
            "res_query", "res_search"}
URL = re.compile(rb"\b(?:https?|wss?|ftp)://[\x21-\x7e]{3,}")


def terminals(e: dict) -> dict[str, Path]:
    """version -> the Terminal folder (the moved layout wins when both have a version)."""
    out: dict[str, Path] = {}
    for base in (e["strata_root"] / "terminal", e["strata_root"] / "components" / "control"):
        for d in sorted(base.iterdir()) if base.is_dir() else []:
            if d.is_dir() and not d.is_symlink() and not d.name.startswith(".") and (d / "VERSION").is_file():
                ver = em._terminal_version(d)
                if ver:
                    out[ver] = d
    return out


def engines_of(e: dict, version: str) -> list[Path]:
    comps = e["strata_root"] / "components"
    found = []
    for meta in sorted(comps.rglob("engine-component.json")) if comps.is_dir() else []:
        if any(part.startswith(".") for part in meta.relative_to(comps).parts):
            continue
        if str(em._component_meta(meta.parent).get("version") or "") == version:
            found.append(meta.parent)
    return found


def _is_elf_program(p: Path) -> bool:
    if not p.is_file() or p.is_symlink() or ".so" in p.name:
        return False
    with open(p, "rb") as f:
        return f.read(4) == b"\x7fELF"


def check_engine(folder: Path) -> list[str]:
    """Findings for one engine component (empty = clean). Its programs, not its CUDA libraries."""
    findings = []
    for prog in sorted(p for p in folder.iterdir() if _is_elf_program(p)):
        dyn = subprocess.run(["readelf", "-d", str(prog)], capture_output=True, text=True).stdout
        for lib in re.findall(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]", dyn):
            if lib.startswith(NET_LIBS):
                findings.append(f"{prog.name} links {lib}")
        syms = subprocess.run(["nm", "-D", "--undefined-only", str(prog)], capture_output=True, text=True).stdout
        names = {line.split()[-1].split("@")[0] for line in syms.splitlines() if line.strip()}
        for s in sorted(names & NET_SYMS):
            findings.append(f"{prog.name} imports {s}")
        urls = sorted({m.group(0).decode("ascii", "replace")[:80] for m in URL.finditer(prog.read_bytes())})
        findings += [f"{prog.name} contains the URL {u}" for u in urls[:5]]
        print(f"  {folder.name}/{prog.name}: {len(names)} imported symbols checked")
    return findings


def retarget(old: Path, new: Path, apply: bool) -> list[Path]:
    """settings.toml's pin_dir and the units' paths: old copy -> new copy. Returns the files that change."""
    home = Path.home()
    old_t, new_t = "~/" + old.relative_to(home).as_posix(), "~/" + new.relative_to(home).as_posix()
    old_h, new_h = "%h/" + old.relative_to(home).as_posix(), "%h/" + new.relative_to(home).as_posix()
    changed = []
    for f in [ROOT / "config" / "settings.toml", *sorted((ROOT / "systemd").glob("*.service"))]:
        text = f.read_text(encoding="utf-8")
        if f.suffix == ".toml":
            new_text = re.sub(r'(?m)^(pin_dir\s*=\s*)"[^"]*"', lambda m: f'{m.group(1)}"{new_t}"', text, count=1)
        else:
            new_text = text.replace(old_h, new_h).replace(old_t, new_t)
        if new_text != text:
            changed.append(f)
            if apply:
                f.write_text(new_text, encoding="utf-8")
    return changed


def main() -> int:
    ap = argparse.ArgumentParser(description="Pin a newer Strata Terminal for her engine (the owner's call).")
    ap.add_argument("--version", help="the Terminal version to pin (default: the newest installed)")
    ap.add_argument("--apply", action="store_true", help="do it (without this, only say what would happen)")
    a = ap.parse_args()
    e = em.load_settings()
    old = e["pin_dir"]
    terms = terminals(e)
    if not terms:
        print("no Strata Terminal found under", e["strata_root"], file=sys.stderr)
        return 1
    ver = a.version or max(terms, key=em._version_key)
    if ver not in terms:
        print(f"no Strata Terminal {ver}; installed: {', '.join(sorted(terms, key=em._version_key))}", file=sys.stderr)
        return 1
    src, new = terms[ver], old.parent / f"strata-{ver}"
    pver = em._terminal_version(old / "terminal")
    print(f"her pinned copy: {old} (Terminal {pver or '?'})")
    print(f"new pinned copy: {new} (Terminal {ver}, from {src})")
    if new == old or pver == ver:
        print("her pinned copy is already this version; nothing to do")
        return 0
    if new.exists():
        print(f"{new} already exists; remove it or pick another version", file=sys.stderr)
        return 1

    print("checking the engines for network code:")
    engines = engines_of(e, ver)
    if not engines:
        print(f"  no engine {ver} is installed yet: run a model once in the Terminal {ver} (it fetches its engine)",
              file=sys.stderr)
        return 1
    findings = [f"{eng.name}: {f}" for eng in engines for f in check_engine(eng)]
    if findings:
        print("stopped: the engine has network code; nothing was changed. Findings:", file=sys.stderr)
        for f in findings:
            print("  " + f, file=sys.stderr)
        return 1
    print("  clean: no network libraries, no socket calls, no URLs")

    changes = retarget(old, new, apply=False)
    print("would point at the new copy: " + ", ".join(str(f.relative_to(ROOT)) for f in changes))
    if not a.apply:
        print("dry run: nothing changed. Add --apply to do it.")
        return 0

    new.mkdir(mode=0o700)
    em.pin_files({src: new / "terminal"}, say=lambda m: print("  " + m), top=new)
    for sub in ("home", "state"):
        (new / sub).mkdir(mode=0o700)
    files = sorted(p for p in (new / "terminal").rglob("*") if p.is_file() and not p.is_symlink())
    print(f"recording checksums for {len(files)} files")
    em.add_to_manifest(dict(e, pin_dir=new), files, say=lambda m: print("  " + m))
    retarget(old, new, apply=True)
    subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
    print(f"done. Her pinned copy is now {new} (the old one is kept). Next: scripts/use_model.py <n> pins the model "
          "into it and restarts her engine.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
