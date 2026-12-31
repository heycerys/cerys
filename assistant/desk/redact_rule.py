"""Keys and passwords are blanked out of a text before it is stored or shown. One rule for both sides: the Repls (safety.py) and the brain
(server/memory.py). Standard library only; it reads the text and keeps nothing.

She can't change it without /selfedit (safety.py is_protected), and /selfedit rollback brings it back.

It knows keys by their shape. A password in a plain sentence isn't seen.
"""
from __future__ import annotations

import re

_KEY_BEGIN = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_KEY_END = re.compile(r"-----END [A-Z ]*PRIVATE KEY-----")


def _redact_private_keys(text: str) -> str:
    """Linear scan: a repeated BEGIN marker without END must not rescan to the end each time."""
    out, pos = [], 0
    while True:
        start = _KEY_BEGIN.search(text, pos)
        if not start:
            out.append(text[pos:])
            break
        end = _KEY_END.search(text, start.end())
        out.append(text[pos:start.start()])
        if not end:
            break                        # leave an unmatched marker as it was, in one pass
        out.append("[REDACTED:private_key]")
        pos = end.end()
    return "".join(out)


PATTERNS = [
    # private keys are handled by _redact_private_keys (bounded, linear)
    ("aws_key", re.compile(r"\bAKIA[0-9A-Z]{16}\b")),
    ("github_token", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})\b")),
    ("openai_style_key", re.compile(r"\bsk-[A-Za-z0-9_\-]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[abposr]-[A-Za-z0-9-]{10,}\b")),
    ("google_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}(?![0-9A-Za-z_-])")),
    ("tailscale_key", re.compile(r"\btskey-[A-Za-z0-9-]{10,}\b")),
    ("huggingface_token", re.compile(r"\bhf_[A-Za-z0-9]{30,}\b")),
    ("telegram_token", re.compile(r"\b\d{8,12}:AA[A-Za-z0-9_-]{33}(?![A-Za-z0-9_-])")),
    ("cerys_key", re.compile(r"\b[a-z]{2,24}-mk-[A-Za-z0-9_-]{20,}")),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b")),
    ("assignment", re.compile(r"(?i)(\b[A-Z0-9_]*(?:SECRET|TOKEN|PASSWORD|PASSWD|API_KEY|APIKEY)[A-Z0-9_]*\s*[=:]\s*)([^\s\"',;\\]+)")),
]


def redact(text: str) -> str:
    """Replace detected secrets before anything is stored."""
    text = _redact_private_keys(text)
    for kind, rx in PATTERNS:
        if kind == "assignment":
            text = rx.sub(lambda m: m.group(1) + "[REDACTED:secret]", text)
        else:
            text = rx.sub(f"[REDACTED:{kind}]", text)
    return text
