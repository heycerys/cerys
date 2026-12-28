"""The model files on this computer, and whether her engine can run them (the Settings page's list).

Where it looks, and nowhere else: the Strata Terminal's model folder, Ollama's own list, and the files and folders the owner
added (~/.config/cerys/model-folders.json, 0600). It never walks the home folder. Of each file it reads the first few
fields of the header, never the weights. Nothing is cached on disk and no name goes to a log.

What Strata can run is Strata's own list (KNOWN_ARCHS of the installed version), read as text and never imported. What
llama.cpp can run is looked up in the installed llama.cpp library. A known kind is not a promise: such a model "should run",
and only one that Strata has set up is ready. This file only knows files; which program can run each of them now, and whether it
fits this computer, is scripts/local_models.py. Standard library only.
"""
from __future__ import annotations

import ast
import hashlib
import json
import mmap
import os
import re
import shutil
import struct
from pathlib import Path

import engine_models as em

MAX_HEADER = 8 << 20                # the fields wanted come first; a header that hides them is "unknown"
MAX_FILES, MAX_DEPTH, MAX_PLACES = 400, 5, 20
SPLIT = re.compile(r"^(?P<stem>.+)-(?P<i>\d{5})-of-(?P<n>\d{5})\.gguf$", re.I)
_SIZES = {0: 1, 1: 1, 2: 2, 3: 2, 4: 4, 5: 4, 6: 4, 7: 1, 10: 8, 11: 8, 12: 8}
_INTS = {0: "B", 1: "b", 2: "H", 3: "h", 4: "I", 5: "i", 10: "Q", 11: "q"}

NOTES = {
    "not_set_up": "Strata should run this. It has to be set up once.",
    "needs_llamacpp": "Strata can't run this kind of model. llama.cpp can.",
    "unsupported": "Neither Strata nor the llama.cpp installed here can run this kind of model.",
    "unknown": "Couldn't tell what this is.",
}


# ---------- headers ----------

def header(path: Path) -> dict:
    """{"arch", "name", "type", "shape"} from a GGUF header, as far as it says. ValueError when it isn't one. `shape`: the whole
    numbers that belong to its kind (layers, heads, the longest window), for scripts/model_fit.py."""
    out: dict = {}
    numbers: dict[str, int] = {}
    want = {"general.architecture": "arch", "general.name": "name", "general.type": "type"}
    with open(path, "rb") as f:
        def take(n: int) -> bytes:
            if n < 0 or f.tell() + n > MAX_HEADER:
                raise EOFError
            data = f.read(n)
            if len(data) != n:
                raise EOFError
            return data

        def number(fmt: str) -> int:
            return struct.unpack(fmt, take(struct.calcsize(fmt)))[0]
        try:
            if take(4) != b"GGUF" or number("<I") not in (2, 3):
                raise ValueError("not a GGUF file")
            number("<Q")
            for _ in range(min(number("<Q"), 4096)):
                key = take(number("<Q")).decode("utf-8", "replace")
                kind = number("<I")
                if key.startswith("tokenizer."):            # long lists from here on; what is wanted comes before
                    break
                if kind == 8:
                    value = take(number("<Q"))
                    if key in want:
                        out[want[key]] = value[:200].decode("utf-8", "replace")
                elif kind == 9:
                    inner, count = number("<I"), number("<Q")
                    if inner == 8:
                        for _ in range(count):
                            take(number("<Q"))
                    elif inner in _INTS and key.endswith(".attention.head_count_kv") and 0 < count <= 4096:
                        each = struct.unpack(f"<{count}{_INTS[inner]}", take(_SIZES[inner] * count))
                        numbers[key] = max(1, round(sum(each) / count))              # one number per layer: their average
                    elif inner in _SIZES:
                        take(_SIZES[inner] * count)
                    else:
                        break
                elif kind in _INTS:
                    numbers[key] = number("<" + _INTS[kind])
                elif kind in _SIZES:
                    take(_SIZES[kind])
                else:
                    break
        except EOFError:
            if not out:
                raise ValueError("not a readable GGUF file") from None
    start = f"{out.get('arch', '')}."
    out["shape"] = {k[len(start):]: v for k, v in numbers.items() if len(start) > 1 and k.startswith(start)}
    return out


# ---------- what can run it ----------

def control_dir(e: dict) -> Path | None:
    """The Strata Terminal in use (components/control/<version>)."""
    root = e["strata_root"] / "components" / "control"
    try:
        folder = json.loads((root / "active.json").read_text(encoding="utf-8")).get("folder")
        if isinstance(folder, str) and "/" not in folder and (root / folder / "VERSION").is_file():
            return root / folder
    except (OSError, ValueError, AttributeError):
        pass
    found = [p.parent for p in root.glob("*/VERSION")]
    return max(found, key=lambda p: em._version_key(p.name)) if found else None


def strata_kinds(control: Path | None) -> set[str]:
    if control is None:
        return set()
    try:
        tree = ast.parse((control / "strata_control" / "model_scan.py").read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "KNOWN_ARCHS" for t in node.targets):
                return {str(x) for x in ast.literal_eval(node.value)}
    except (OSError, ValueError, SyntaxError):
        pass
    return set()


def llamacpp_runs(arch: str) -> bool:
    """Whether the installed llama.cpp has this kind in its own table of names."""
    exe = os.environ.get("CERYS_LLAMA_SERVER") or shutil.which("llama-server")
    if not exe or not re.fullmatch(r"[a-z0-9_.-]{2,60}", arch):
        return False
    needle = b"\0" + arch.encode() + b"\0"
    real = Path(exe).resolve()
    for lib in [*sorted(real.parent.glob("libllama.so*")), real]:
        try:
            with open(lib, "rb") as f, mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ) as m:
                if m.find(needle) >= 0:
                    return True
        except (OSError, ValueError):
            continue
    return False


# ---------- the owner's own places ----------

def places_path() -> Path:
    return em.conf_dir() / "model-folders.json"


def places() -> list[str]:
    try:
        rows = json.loads(places_path().read_text(encoding="utf-8"))["places"]
        return [r for r in rows if isinstance(r, str) and r.startswith("/")][:MAX_PLACES]
    except (OSError, ValueError, KeyError, TypeError):
        return []


def _save_places(rows: list[str]) -> None:
    em.conf_dir().mkdir(mode=0o700, parents=True, exist_ok=True)
    em.write_private(places_path(), json.dumps({"version": 1, "places": rows}, indent=1) + "\n")


def add_place(raw: str) -> list[str]:
    path = Path(raw.strip()).expanduser()
    if not path.is_absolute():
        raise em.ModelError("write the whole path, like ~/models or /data/models")
    path = Path(os.path.normpath(path))
    if not path.exists():
        raise em.ModelError("there is nothing at that path")
    if path.is_file():
        if path.suffix.lower() != ".gguf":
            raise em.ModelError("a model file ends in .gguf")
    elif path.resolve() in (Path.home().resolve(), *Path.home().resolve().parents):
        raise em.ModelError("that folder is too big to look through; choose the folder the models are in, or one .gguf file")
    rows = places()
    if str(path) in rows:
        raise em.ModelError("that place is already on the list")
    if len(rows) >= MAX_PLACES:
        raise em.ModelError(f"{MAX_PLACES} places is the most")
    _save_places([*rows, str(path)])
    return places()


def remove_place(raw: str) -> list[str]:
    _save_places([r for r in places() if r != raw])
    return places()


# ---------- finding ----------

def _walk(top: Path) -> list[Path]:
    """The .gguf files under `top`: a few levels, no links to folders, no hidden or prepared folders."""
    if top.is_file():
        return [top]
    out: list[Path] = []
    for folder, dirs, files in os.walk(top):
        depth = len(Path(folder).relative_to(top).parts)
        dirs[:] = [] if depth >= MAX_DEPTH else sorted(d for d in dirs if not d.startswith(".") and d != "prepared")
        out += [Path(folder) / f for f in sorted(files) if f.lower().endswith(".gguf")]
        if len(out) >= MAX_FILES:
            break
    return out[:MAX_FILES]


def _ollama() -> list[tuple[str, Path, Path | None]]:
    """(name, weights, picture reader) of every model in Ollama's own list, from its files; Ollama itself isn't asked."""
    roots = [os.environ["CERYS_OLLAMA_DIR"]] if os.environ.get("CERYS_OLLAMA_DIR") else \
        ["/var/lib/ollama", "/usr/share/ollama/.ollama/models", str(Path.home() / ".ollama" / "models")]
    out: dict[str, tuple[str, Path, Path | None]] = {}
    for root in map(Path, roots):
        for base in (root / "manifests-v2", root / "manifests"):          # its newer layout, then the older one
            for folder, _dirs, files in os.walk(base):
                for tag in sorted(files):
                    if len(out) >= MAX_FILES:
                        return list(out.values())
                    parts = (Path(folder) / tag).relative_to(base).parts
                    name = "/".join(p for p in parts[:-1] if p not in ("registry.ollama.ai", "ollama.com", "library"))
                    name += f":{tag}" if tag != "latest" else ""
                    try:
                        layers = json.loads((Path(folder) / tag).read_text(encoding="utf-8"))["layers"]
                        blobs = {x["mediaType"].rsplit(".", 1)[-1]: root / "blobs" / x["digest"].replace(":", "-")
                                 for x in layers if re.fullmatch(r"sha256:[0-9a-f]{64}", str(x["digest"]))}
                    except (OSError, ValueError, KeyError, TypeError, AttributeError):
                        continue
                    if "model" in blobs:
                        out.setdefault(name, (name, blobs["model"], blobs.get("projector")))
    return list(out.values())


def _inode(p: Path) -> tuple[int, int] | None:
    try:
        st = p.stat()
        return st.st_dev, st.st_ino
    except OSError:
        return None


def _in_use(e: dict) -> set[tuple[int, int]]:
    """The files the set-up models already use (a linked copy is the same file)."""
    used = set()
    for name, (_, cfg) in [*em.terminal_configs(e).items(), *em.pinned_configs(e).items()]:
        paths = [str(a) for a in cfg.get("args") or []] + [str((cfg.get("vision") or {}).get("model") or "")]
        source = Path(str(cfg.get("custom_source") or "/nonexistent"))
        own = [source] if source.is_file() else sorted(source.glob("*.gguf")) if source.is_dir() else []
        for p in [*(Path(x) for x in paths if x.endswith(".gguf")), *own]:
            m = SPLIT.match(p.name)
            for part in sorted(p.parent.glob(f"{glob_escape(m['stem'])}-*-of-{m['n']}.gguf")) if m else [p]:
                if (i := _inode(part)):
                    used.add(i)
    return used


def glob_escape(text: str) -> str:
    return re.sub(r"([*?[])", r"[\1]", text)


def helper(info: dict, name: str) -> bool:
    """A picture reader, a draft layer or a table: part of a model, not one."""
    arch, low = info.get("arch") or "", name.lower()
    return (arch in ("clip", "strata-ple") or arch.endswith("-mtp") or low.startswith(("mmproj", "mtp-"))
            or info.get("type") in ("mmproj", "adapter", "imatrix", "vocab"))


def model_id(path: Path) -> str:
    return "file-" + hashlib.sha256(str(path).encode()).hexdigest()[:16]


def found(e: dict) -> list[dict]:
    """Every model that isn't set up in Strata: {"name" (an id), "title", "status", "note", "size_bytes", "path", "where", "arch",
    "shape", "refs": the names Ollama has for exactly this file}."""
    known, used = strata_kinds(control_dir(e)), _in_use(e)
    sources = [("Strata", None, p) for p in _walk(e["strata_data"] / "models")]
    for place in places():
        sources += [("your folders", None, p) for p in _walk(Path(place))]
    sources += [("Ollama", name, p) for name, p, _reader in _ollama()]
    out, seen = [], set(used)
    groups: dict[tuple, dict[int, Path]] = {}
    refs: dict[tuple[int, int], list[str]] = {}
    for where, title, p in sources:
        m = SPLIT.match(p.name)
        inode = _inode(p)
        if where == "Ollama" and inode is not None:
            refs.setdefault(inode, []).append(title)
        if inode is not None and inode in seen:
            continue
        if inode is not None:
            seen.add(inode)
        if m:
            groups.setdefault((where, p.parent, m["stem"], int(m["n"])), {})[int(m["i"])] = p
        else:
            out.append(_judge(e, where, title or p.stem, p, [p], known))
    for (where, folder, stem, count), parts in groups.items():
        missing = [i for i in range(1, min(count, 128) + 1) if i not in parts
                   and not (folder / f"{stem}-{i:05d}-of-{count:05d}.gguf").exists()]
        first = parts.get(1) or folder / f"{stem}-00001-of-{count:05d}.gguf"
        if missing:
            size = sum(em._size(p) for p in parts.values())
            word = f"Part {missing[0]} of {count} is missing." if len(missing) == 1 else f"{len(missing)} of {count} parts are missing."
            out.append({"name": model_id(first), "title": stem, "status": "missing", "note": word, "size_bytes": size,
                        "path": str(first), "where": where, "arch": "", "shape": {}})
        elif 1 in parts:                           # the other parts of a set-up model are not a model
            out.append(_judge(e, where, stem, first, list(parts.values()), known))
    for row in (rows := [row for row in out if row]):
        row["refs"] = refs.get(_inode(Path(row["path"])) or (0, 0), [])
    return sorted(rows, key=lambda r: r["title"].lower())


def _judge(e: dict, where: str, title: str, first: Path, parts: list[Path], known: set[str]) -> dict | None:
    row = {"name": model_id(first), "title": title, "size_bytes": sum(em._size(p) for p in parts), "path": str(first),
           "where": where, "arch": "", "shape": {}, "status": "unknown", "note": NOTES["unknown"]}
    try:
        info = header(first)
    except OSError as err:
        return {**row, "status": "missing", "note": f"The file can't be read ({err.strerror})."}
    except ValueError:
        return row
    if helper(info, first.name):
        return None
    arch = info.get("arch") or ""
    if not arch:
        return row
    status = "not_set_up" if arch in known else "needs_llamacpp" if llamacpp_runs(arch) else "unsupported"
    return {**row, "arch": arch, "shape": info.get("shape") or {}, "status": status, "note": NOTES[status]}
