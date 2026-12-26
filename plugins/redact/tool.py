"""Redaction: take the secrets out of a text selection.

One tool, one job. It is deterministic, offline and stdlib-only: ``rules.py``
is a set of regular expressions.

The Cerys bus adapter (``scripts/redact-bus.py``) runs this through the
kernel's ``task.run``, after the human signed the exact runner argv.
"""

from __future__ import annotations

import re

from .rules import redact

MAX_TEXT_BYTES = 512 * 1024
_ENTRYPOINT = "redact.tool:run"
_REDACTION = re.compile(r"\*\*\*[A-Z0-9-]*REDACTED\*\*\*")


def _string(request: dict, name: str, default: str = "") -> str:
    value = request.get(name, default)
    if not isinstance(value, str):
        raise ValueError(f"{name} must be a string")
    return value


def run(request: dict) -> dict:
    """Redact one text selection. Raises on invalid input; the runner reports it."""
    if not isinstance(request, dict):
        raise ValueError("request must be an object")
    mode = _string(request, "mode", "redact")
    if mode != "redact":
        raise ValueError("this tool only supports mode=redact")
    text = _string(request, "text")
    if not text:
        raise ValueError("text must not be empty")
    encoded = text.encode("utf-8")
    if len(encoded) > MAX_TEXT_BYTES:
        raise ValueError(f"text exceeds {MAX_TEXT_BYTES} bytes")

    redacted = redact(text)
    return {
        "tool": "redact",
        "entrypoint": _ENTRYPOINT,
        "mode": "redact",
        "input_bytes": len(encoded),
        "output_bytes": len(redacted.encode("utf-8")),
        "changed": redacted != text,
        "redactions": len(_REDACTION.findall(redacted)),
        "sensitivity": "internal",
        "redacted": redacted,
    }
