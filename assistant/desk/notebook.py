"""Safe Jupyter notebook (.ipynb) cell editing.

Lazy stdlib-only module. Validates notebook JSON, edits one cell operationally, and writes
atomically preserving the file mode. No cell execution, no macros, no embedded execution; bounded
file size/cell count/source length.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
from pathlib import Path

MAX_BYTES = 5 * 1024 * 1024
MAX_CELLS = 1000
MAX_SOURCE = 200_000
ACTIONS = ("replace", "insert_before", "insert_after", "append", "delete")
CELL_TYPES = ("code", "markdown", "raw")


class NotebookError(ValueError):
    """A safe-to-show notebook edit error."""


def _source_lines(source: str) -> list[str]:
    text = str(source if source is not None else "")
    if len(text) > MAX_SOURCE:
        raise NotebookError(f"cell source is too long (max {MAX_SOURCE} characters)")
    if not text:
        return []
    return text.splitlines(keepends=True)


def _new_cell(source: str, cell_type: str, nb_minor: int) -> dict:
    ct = str(cell_type or "code").strip().lower()
    if ct not in CELL_TYPES:
        raise NotebookError(f"cell_type must be one of: {', '.join(CELL_TYPES)}")
    cell = {"cell_type": ct, "metadata": {}, "source": _source_lines(source)}
    if nb_minor >= 5:
        cell["id"] = secrets.token_hex(4)
    if ct == "code":
        cell["execution_count"] = None
        cell["outputs"] = []
    return cell


def _change_type(cell: dict, cell_type: str, nb_minor: int) -> None:
    ct = str(cell_type or "").strip().lower()
    if not ct or ct == cell.get("cell_type"):
        return
    if ct not in CELL_TYPES:
        raise NotebookError(f"cell_type must be one of: {', '.join(CELL_TYPES)}")
    cell["cell_type"] = ct
    if ct == "code":
        cell.setdefault("execution_count", None)
        cell.setdefault("outputs", [])
    else:
        cell.pop("execution_count", None)
        cell.pop("outputs", None)


def edit(path: Path, action: str = "replace", cell_index: int = 1,
         source: str = "", cell_type: str = "") -> str:
    p = Path(path)
    if not p.exists():
        raise NotebookError(f"File not found: {p}")
    if not p.is_file():
        raise NotebookError(f"Not a file: {p}")
    try:
        size = p.stat().st_size
    except OSError as e:
        raise NotebookError(f"cannot read notebook: {e}")
    if size > MAX_BYTES:
        raise NotebookError(f"notebook is too large ({size // 1024} KB; max "
                            f"{MAX_BYTES // 1024} KB)")
    try:
        raw = p.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise NotebookError(f"cannot read notebook: {e}")
    try:
        data = json.loads(raw)
    except ValueError as e:
        raise NotebookError(f"not a valid notebook JSON ({e})")
    if not isinstance(data, dict) or not isinstance(data.get("cells"), list):
        raise NotebookError("not a valid notebook (missing cells list)")
    cells = data["cells"]
    if len(cells) > MAX_CELLS:
        raise NotebookError(f"notebook has too many cells (max {MAX_CELLS})")
    act = str(action or "replace").strip().lower()
    if act not in ACTIONS:
        raise NotebookError(f"action must be one of: {', '.join(ACTIONS)}")
    try:
        idx = int(cell_index)
    except (TypeError, ValueError):
        raise NotebookError("cell_index must be a number (1-based)")
    nb_minor = int(data.get("nbformat_minor") or 0) if isinstance(data.get("nbformat_minor"), int) else 0

    if act == "append":
        if len(cells) >= MAX_CELLS:
            raise NotebookError(f"notebook cell limit reached ({MAX_CELLS})")
        cells.append(_new_cell(source, cell_type or "code", nb_minor))
        where = f"appended cell {len(cells)}"
    elif act in ("insert_before", "insert_after"):
        if act == "insert_before":
            if not (0 <= idx <= len(cells)):
                raise NotebookError(f"cell_index {idx} out of range (0-{len(cells)})")
            at = idx - 1 if idx > 0 else 0
        else:
            if not (1 <= idx <= len(cells)):
                raise NotebookError(f"cell_index {idx} out of range (1-{len(cells)})")
            at = idx
        if len(cells) >= MAX_CELLS:
            raise NotebookError(f"notebook cell limit reached ({MAX_CELLS})")
        cells.insert(at, _new_cell(source, cell_type or "code", nb_minor))
        where = f"inserted cell {at + 1}"
    else:
        if not (1 <= idx <= len(cells)):
            raise NotebookError(f"cell_index {idx} out of range (1-{len(cells)})")
        cell = cells[idx - 1]
        if not isinstance(cell, dict):
            raise NotebookError(f"cell {idx} is not a valid cell")
        if act == "delete":
            cells.pop(idx - 1)
            where = f"deleted cell {idx}"
        else:
            cell["source"] = _source_lines(source)
            _change_type(cell, cell_type, nb_minor)
            if cell.get("cell_type") == "code":
                cell["outputs"] = []
                cell["execution_count"] = None
            where = f"updated cell {idx}"

    try:
        payload = json.dumps(data, indent=1, ensure_ascii=False) + "\n"
    except (TypeError, ValueError) as e:
        raise NotebookError(f"cannot serialize notebook: {e}")
    tmp = p.with_name("." + p.name + f".{os.getpid()}.{secrets.token_hex(3)}.tmp")
    try:
        mode = p.stat().st_mode & 0o777
    except OSError:
        mode = 0o644
    try:
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(payload)
        try:
            os.chmod(tmp, mode)
        except OSError:
            pass
        os.replace(tmp, p)
    except OSError as e:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise NotebookError(f"cannot write notebook: {e}")
    return (f"Notebook {p.name}: {where} ({len(cells)} cell(s) now). "
            "Use read_document to review cells.")
