"""Fast local symbol search: Python AST definitions + common-language regex scan.

Lazy stdlib-only module (imported only when symbol_search is called). No model, no embeddings,
no network; bounded files/size/time so it never stalls a turn. Uses rag's ignore/sensitive file
collector so it skips hidden/sensitive/gitignored files the same way the index does.
"""

from __future__ import annotations

import ast
import os
import re
import time
from pathlib import Path

MAX_FILES = 3000
MAX_FILE_BYTES = 1_000_000
TIME_BUDGET_S = 5.0
MAX_MATCHES = 60
MAX_CHARS = 8000

CODE_EXTENSIONS = {
    ".py", ".js", ".ts", ".jsx", ".tsx", ".mjs", ".cjs", ".go", ".rs", ".c", ".cc", ".cpp",
    ".h", ".hpp", ".java", ".kt", ".swift", ".rb", ".php", ".sh", ".bash", ".fish", ".sql",
    ".lua", ".zig", ".nim", ".scala", ".cs", ".ex", ".exs", ".dart", ".r", ".jl",
}

_SYMBOL_RE = re.compile(
    r"^\s*(?:export\s+|default\s+|async\s+|pub(?:\([^)]*\))?\s+|static\s+|final\s+|public\s+|"
    r"private\s+|protected\s+|open\s+|override\s+)*"
    r"(def|class|function|func|fn|interface|struct|enum|trait|impl|type|module|namespace|const|"
    r"let|var)\s+(?:\([^)]*\)\s*)?([A-Za-z_$][\w$]*)"
)


class _PyVisitor(ast.NodeVisitor):
    def __init__(self):
        self.stack: list[str] = []
        self.out: list[tuple[str, str, int]] = []

    def visit_FunctionDef(self, node):
        self._add("def", node.name, node.lineno)
        self._body(node)

    def visit_AsyncFunctionDef(self, node):
        self._add("def", node.name, node.lineno)
        self._body(node)

    def visit_ClassDef(self, node):
        self._add("class", node.name, node.lineno)
        self._body(node)

    def _add(self, kind: str, name: str, line: int):
        qual = ".".join([*self.stack, name])
        self.out.append((kind, qual, line))
        self.stack.append(name)

    def _body(self, node):
        for child in getattr(node, "body", []):
            self.visit(child)
        if self.stack:
            self.stack.pop()


def _py_symbols(text: str) -> list[tuple[str, str, int]]:
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError):
        return []
    v = _PyVisitor()
    v.visit(tree)
    # visitor pushes for both def and class; keep qualnames clean for top-level records
    out = []
    for kind, qual, line in v.out:
        out.append((kind, qual, line))
    return out


def _regex_symbols(text: str) -> list[tuple[str, str, int]]:
    out = []
    for lineno, line in enumerate(text.splitlines(), 1):
        if len(line) > 400:
            continue
        m = _SYMBOL_RE.match(line)
        if m:
            out.append((m.group(1), m.group(2), lineno))
    return out


def _collect(path: Path) -> list[Path]:
    import rag
    return rag.collect_files(path, CODE_EXTENSIONS, max_files=MAX_FILES)


_LANG_EXT = {
    "python": {".py"}, "py": {".py"},
    "javascript": {".js", ".jsx", ".mjs", ".cjs"}, "js": {".js", ".jsx", ".mjs", ".cjs"},
    "typescript": {".ts", ".tsx"}, "ts": {".ts", ".tsx"},
    "rust": {".rs"}, "rs": {".rs"},
    "go": {".go"}, "golang": {".go"},
    "java": {".java", ".kt"}, "kotlin": {".kt"},
    "ruby": {".rb"}, "rb": {".rb"},
    "php": {".php"},
    "c": {".c", ".h"}, "cpp": {".cc", ".cpp", ".h", ".hpp", ".h"},
    "shell": {".sh", ".bash", ".fish"}, "bash": {".sh", ".bash", ".fish"},
}


def symbol_search(query: str, path: str, project_dir: str = "", language: str = "") -> str:
    q = str(query or "").strip()
    if not q:
        return "Error: a symbol query is required."
    p = Path(str(path or ".")).expanduser()
    if not p.is_absolute() and project_dir:
        p = Path(project_dir) / p
    try:
        files = _collect(p)
    except Exception as e:
        return f"Error: {e}"
    lang = str(language or "").strip().lower()
    if lang:
        exts = _LANG_EXT.get(lang)
        if exts is None:
            return f"Error: unknown language {language!r}."
        files = [f for f in files if f.suffix.lower() in exts]
    if not files:
        return f"No indexable code files found in {p.resolve()}" + (f" for {lang}." if lang else ".")
    base = Path(project_dir).resolve() if project_dir else Path(os.getcwd()).resolve()
    ql = q.lower()
    matches: list[tuple[int, str, int, str, str, str]] = []
    deadline = time.monotonic() + TIME_BUDGET_S
    scanned = 0
    for fp in files:
        if time.monotonic() > deadline:
            break
        try:
            st = fp.stat()
            if st.st_size > MAX_FILE_BYTES:
                continue
            raw = fp.read_bytes()
        except OSError:
            continue
        if b"\x00" in raw[:4096]:
            continue
        text = raw.decode("utf-8", errors="replace")
        scanned += 1
        symbols = _py_symbols(text) if fp.suffix.lower() == ".py" else _regex_symbols(text)
        try:
            disp = str(fp.resolve().relative_to(base))
        except ValueError:
            disp = str(fp)
        for kind, name, line in symbols:
            low = name.lower()
            if ql == low:
                score = 0
            elif low.startswith(ql):
                score = 1
            elif ql in low:
                score = 2
            elif ql in kind.lower():
                score = 3
            else:
                continue
            matches.append((score, name, line, kind, disp, name))
    if not matches:
        return (f"No symbols match {q!r} in {scanned} scanned file(s)"
                + (" (time budget reached)" if time.monotonic() > deadline else "") + ".")
    matches.sort(key=lambda m: (m[0], m[1].lower(), m[4], m[2]))
    lines = []
    total = 0
    truncated = len(matches) > MAX_MATCHES
    for _score, _name, line, kind, disp, name in matches[:MAX_MATCHES]:
        row = f"{disp}:{line}: {kind} {name}"
        if total + len(row) + 1 > MAX_CHARS:
            truncated = True
            break
        lines.append(row)
        total += len(row) + 1
    if truncated or len(matches) > len(lines):
        lines.append(f"... ({len(matches)} matches; narrow the query or path)")
    return "\n".join(lines)[:MAX_CHARS]
