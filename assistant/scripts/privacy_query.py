"""Deterministic local privacy check for web search queries (shared by the desk and the brain)."""
from __future__ import annotations

import importlib.util
import re
from pathlib import Path

_QUERY_PATH_RE = re.compile(
    r"(?i)(?:^|\s)(?:(?:~|\.{1,2})/[^\s]+|/[^\s]+/[^\s]+|[A-Za-z]:\\[^\s]+)")
_QUERY_CODE_RE = re.compile(
    r"[{};]|\b(?:def|class|function|import|from)\s+[A-Za-z_]\w*\s*[\(:=]|"
    r"\bselect\b.+\bfrom\b|\binsert\s+into\b", re.IGNORECASE)


def _redactor():
    spec = importlib.util.spec_from_file_location("cerys_redact_rule", Path(__file__).with_name("redact_rule.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def error(query: str) -> str | None:
    """Why this query must stay local, or None."""
    q = str(query or "")
    if "\n" in q or "\r" in q:
        return "query has multiple lines; keep it to a short search query (no file contents)"
    if len(q) > 500:
        return "query is too long (max 500 characters); summarize it"
    try:
        redactor = _redactor()
        if redactor.redact(q) != q:
            return "query looks like it contains a secret; remove it before searching"
    except Exception:
        pass
    if _QUERY_PATH_RE.search(q):
        return "query contains a local file path; remove paths before searching"
    if _QUERY_CODE_RE.search(q):
        return "query looks like code; describe what you need instead of pasting code"
    return None
