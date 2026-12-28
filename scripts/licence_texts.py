#!/usr/bin/env python3
"""The licence texts of what is compiled into the finished programs: Rust crates, Nim packages and the pages' JavaScript. Their licences ask that the text
goes along with the program, so scripts/build-release.sh puts this file into the archive. It runs there, where all of it was just unpacked.

    scripts/licence_texts.py FILE
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WINDOW, PAGES = ROOT / "apps/cockpit/src-tauri", ROOT / "apps/cockpit/ui"
TEXT = re.compile(r"(?:un)?licen[cs]e|copying|copyright|notice", re.I)


def texts(folder: Path) -> list[str]:
    files = sorted(p for p in folder.iterdir() if p.is_file() and TEXT.match(p.name) and p.suffix.lower() in ("", ".txt", ".md", ".mit", ".bsd") or p.is_file() and TEXT.match(p.name) and re.match(r"licen[cs]e[-_.]", p.name, re.I))
    return [p.read_text(encoding="utf-8", errors="replace").strip().replace("\r\n", "\n") for p in files]


def main() -> int:
    parts: list[tuple[str, str, list[str]]] = []
    crates = json.loads(subprocess.run(["cargo", "metadata", "--locked", "--offline", "--filter-platform", "x86_64-unknown-linux-gnu", "--format-version", "1", "--manifest-path", WINDOW / "Cargo.toml"],
                                       capture_output=True, text=True, check=True).stdout)
    used = {node["id"] for node in crates["resolve"]["nodes"]}
    parts += [(f"{p['name']} {p['version']} (Rust)", p["license"] or "?", texts(Path(p["manifest_path"]).parent)) for p in crates["packages"] if p["source"] and p["id"] in used]
    for where, row in json.loads((PAGES / "package-lock.json").read_text(encoding="utf-8"))["packages"].items():
        if where and not row.get("dev") and (PAGES / where).is_dir():
            parts.append((f"{where.split('node_modules/')[-1]} {row['version']} (JavaScript)", row.get("license") or "?", texts(PAGES / where)))
    svelte = PAGES / "node_modules/svelte"              # a build tool by its lock file, but a part of it is in the pages
    parts.append((f"svelte {json.loads((svelte / 'package.json').read_text())['version']} (JavaScript)", "MIT", texts(svelte)))
    for folder in sorted(Path("/opt/nim-packages").iterdir()):
        name, version = folder.name.rsplit("-", 1)
        parts.append((f"{name} {version} (Nim)", "see the text", texts(folder)))
    parts.append(("Nim's standard library", "MIT", texts(Path("/opt/nim"))))
    parts.append(("Rust's standard library", "MIT OR Apache-2.0", [p.read_text(encoding="utf-8") for p in sorted(Path("/opt/rust/share/doc").rglob("LICENSE-MIT"))[:1]]))
    same: dict[str, list[str]] = {}
    bare = []
    for name, licence, found in sorted(set((n, l, tuple(t)) for n, l, t in parts)):
        for text in found:
            same.setdefault(text, []).append(f"{name}: {licence}")
        if not found:
            bare.append(f"{name}: {licence}")
    if len(parts) < 100 or len(bare) > len(parts) // 4:
        print(f"licence texts: {len(parts)} parts, {len(bare)} without a text: that can't be right", file=sys.stderr)
        return 1
    rule = "\n\n" + "=" * 100 + "\n"
    out = ["The licences of other people's work that is compiled into the window, the kernel, the editor and the app's pages.\n"
           "Every package with its version and where it comes from: docs/LICENCES.md. The source of each is at crates.io, npmjs.com or its own repository."]
    out += ["\n".join(names) + "\n\n" + text for text, names in same.items()]
    if bare:
        out.append("These say which licence they have, and ship no text of it:\n" + "\n".join(bare))
    Path(sys.argv[1]).write_text(rule.join(out) + "\n", encoding="utf-8")
    print(f"licence texts: {len(parts)} parts, {len(same)} texts, {len(bare)} without one")
    return 0


if __name__ == "__main__":
    sys.exit(main())
