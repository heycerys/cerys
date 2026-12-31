"""Secret redaction for traces, logs, and LLM context.

Masks common secret patterns so credentials/hashes/tokens do not leak into
logs, exports or model context beyond what is needed.
"""
import re

_KEY_BEGIN = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----")
_KEY_END = re.compile(r"-----END [A-Z ]*PRIVATE KEY-----")


def _redact_private_keys(text: str) -> str:
    """Linear scan (a repeated BEGIN without END must not rescan the tail)."""
    out, pos = [], 0
    while True:
        start = _KEY_BEGIN.search(text, pos)
        if not start:
            out.append(text[pos:])
            break
        end = _KEY_END.search(text, start.end())
        out.append(text[pos:start.start()])
        if not end:
            break
        out.append("***PRIVATE-KEY-REDACTED***")
        pos = end.end()
    return "".join(out)


_PATTERNS = [
    (re.compile(r'(?i)("(?:password|passwd|pass|pwd|api[_-]?key|secret|token|bearer)"\s*:\s*)"[^"]*"'),
     r'\1"***REDACTED***"'),
    (re.compile(r'(?i)(?<![A-Za-z0-9_])(password|passwd|pass|pwd)\s*[:=][ \t]*([^\s\'"]+)'),
     r'\1=***REDACTED***'),
    (re.compile(r'(?i)(?<![A-Za-z0-9_])(api[_-]?key|secret|token|bearer)\s*[:=][ \t]*([^\s\'"]+)'),
     r'\1=***REDACTED***'),
    (re.compile(r'(?i)authorization:\s*bearer\s+\S+'), 'Authorization: Bearer ***REDACTED***'),
    (re.compile(r'(?i)(?<![A-Za-z0-9_-])(cookie|set-cookie):[ \t]*[^\n]+'),
     r'\1: ***REDACTED***'),
    (re.compile(r'(?i)://[^/\s:@]+:[^/\s@]+@'), '://***REDACTED***@'),
    (re.compile(r'eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+'), '***JWT-REDACTED***'),
    (re.compile(r'\bAKIA[0-9A-Z]{16}\b'), '***AWS-KEY-REDACTED***'),
    (re.compile(r'\b(?:gh[pousr]|github_pat)_[A-Za-z0-9_]{20,}\b'),
     '***GITHUB-TOKEN-REDACTED***'),
    (re.compile(r'\bxox[abprs]-[A-Za-z0-9-]{10,}\b'), '***SLACK-TOKEN-REDACTED***'),
    (re.compile(r'\bAIza[0-9A-Za-z_-]{35}\b'), '***GOOGLE-KEY-REDACTED***'),
    (re.compile(r'\b[0-9a-fA-F]{32}\b'), '***MD5-REDACTED***'),
    (re.compile(r'\b[0-9a-fA-F]{40}\b'), '***SHA1-REDACTED***'),
    (re.compile(r'\b[0-9a-fA-F]{64}\b'), '***SHA256-REDACTED***'),
    (re.compile(r'\$[0-9a-z]\$[^\s:]+'), '***CRYPT-REDACTED***'),
    (re.compile(r'(?i)NTLMv?2?\s*[:=]?\s*[0-9a-f]{32,}'), '***NTLM-REDACTED***'),
]


def redact(text: str) -> str:
    if not text:
        return text
    out = _redact_private_keys(text)
    for pat, repl in _PATTERNS:
        out = pat.sub(repl, out)
    return out


def redact_dict(obj):
    if isinstance(obj, str):
        return redact(obj)
    if isinstance(obj, dict):
        return {k: redact_dict(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [redact_dict(x) for x in obj]
    return obj