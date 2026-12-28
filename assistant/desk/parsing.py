"""Prompt-mode tool-call parsing and the degeneration guard.

Models without native tool support (e.g. modified quants) emit tool calls as
text. Small models drift between syntaxes, so several formats are accepted:

  * the canonical ```tool fenced JSON block,
  * <function=NAME>{...}</function> tags,
  * OpenAI-style {"name", "arguments"} objects,
  * bare JSON that names a known tool.

detect_degeneration() catches modified models spiralling into
word-association chains so the stream can be stopped and trimmed.

One file for everybody, like redact_rule.py: the Repls import it, the phone's brain (server/llm.py) and the first test of a
model (scripts/local_models.py) load it by its path. Standard library only.
"""

import json
import re

_FENCE_RE = re.compile(r"```(?:tool|json)?\s*\n(.*?)\n```", re.DOTALL)
_TOOLCALL_TAG_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.DOTALL)
_FUNCTION_TAG_RE = re.compile(r"<function\s*=\s*([a-zA-Z0-9_]+)\s*>(.*?)</function>", re.DOTALL)


# What a model without tool calls of its own is told. The list of tools comes after it.
PROTOCOL = """This model has no native tool support, so call tools by emitting a fenced block.
Use EXACTLY this format and NOTHING else (no XML, no <function> tags, no <tool_call>).
The JSON MUST contain a "tool" field (the tool's name) and an "args" object.

Example — to read a file you would emit exactly:

```tool
{"tool": "read_file", "args": {"path": "requirements.txt"}}
```

Rules:
- ALWAYS include the "tool" field. A block without a "tool" name is ignored.
- Put every argument inside "args".
- Emit one block per tool call; you may emit several. After tools return, continue."""


def looks_like_call(text: str, known) -> bool:
    """Whether a text holds a written call, or something that could be read as one of the `known` tools."""
    if re.search(r"```[ \t]*tool\b|<\s*/?\s*(?:tool_call\b|function\s*=|parameter\s*=)", text or "", re.I):
        return True
    return any(m in known for m in re.findall(r"[\"']tool[\"']\s*:\s*[\"']([\w.-]+)[\"']", text or ""))


def written_call(name: str, args: dict) -> str:
    """A call in the one form the model is asked for: how its own earlier calls stand in the conversation."""
    return "```tool\n" + json.dumps({"tool": name, "args": args}, ensure_ascii=False) + "\n```"


def describe_tools(schemas: list[dict]) -> str:
    """The tools as text, from their OpenAI-style schemas: one line each, optional arguments with a question mark."""
    lines = []
    for schema in schemas:
        fn = schema.get("function") or {}
        params = fn.get("parameters") or {}
        need = set(params.get("required") or [])
        args = []
        for key, about in (params.get("properties") or {}).items():
            about = about if isinstance(about, dict) else {}
            kind = "|".join(map(str, about["enum"])) if about.get("enum") else str(about.get("type") or "string")
            words = " ".join(str(about.get("description") or "").split())
            args.append(f"{key}{'' if key in need else '?'}: {kind}" + (f" ({words})" if words else ""))
        lines.append(f"- **{fn.get('name')}**({', '.join(args)}): {' '.join(str(fn.get('description') or '').split())}")
    return "\n".join(lines)


def iter_json_objects(s: str):
    """Yield balanced {...} JSON object substrings, respecting strings/escapes."""
    depth = 0
    start = None
    in_str = False
    esc = False
    quote = ""
    for i, ch in enumerate(s):
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == quote:
                in_str = False
            continue
        if ch in ('"', "'"):
            in_str = True
            quote = ch
        elif ch == "{":
            if depth == 0:
                start = i
            depth += 1
        elif ch == "}":
            if depth > 0:
                depth -= 1
                if depth == 0 and start is not None:
                    yield s[start:i + 1]
                    start = None


def normalize_call(raw, tag_name: str | None = None) -> dict | None:
    """Normalize a parsed object into {'tool': name, 'args': {...}}."""
    if not isinstance(raw, dict):
        return None
    name = raw.get("tool") or raw.get("name") or raw.get("function")
    args = raw.get("args")
    if args is None:
        args = raw.get("arguments")
    if args is None:
        args = raw.get("parameters")

    # <function=NAME> form: tag names the tool unless the body already does.
    if name is None and tag_name and tag_name != "tool":
        name = tag_name
    if name is None:
        return None

    if args is None:
        args = {k: v for k, v in raw.items()
                if k not in ("tool", "name", "function", "args", "arguments", "parameters")}
    if isinstance(args, str):
        try:
            args = json.loads(args)
        except Exception:
            args = {}
    if not isinstance(args, dict):
        args = {}
    return {"tool": str(name), "args": args}


def extract_tool_calls(text: str, known: set[str]) -> list[dict]:
    """Extract tool calls naming a known tool from model text, in several tolerated formats."""
    calls: list[dict] = []
    seen = set()

    def add(call: dict | None):
        if not call or call["tool"] not in known:
            return
        key = (call["tool"], json.dumps(call["args"], sort_keys=True, default=str))
        if key not in seen:
            seen.add(key)
            calls.append(call)

    for m in _FUNCTION_TAG_RE.finditer(text):
        tag = m.group(1)
        body = m.group(2) or ""
        objs = list(iter_json_objects(body))
        if objs:
            for obj in objs:
                try:
                    add(normalize_call(json.loads(obj), tag_name=tag))
                except Exception:
                    continue
        else:
            add(normalize_call({}, tag_name=tag))

    for m in _FENCE_RE.finditer(text):
        for obj in iter_json_objects(m.group(1)):
            try:
                add(normalize_call(json.loads(obj)))
            except Exception:
                continue

    for m in _TOOLCALL_TAG_RE.finditer(text):
        for obj in iter_json_objects(m.group(1)):
            try:
                add(normalize_call(json.loads(obj)))
            except Exception:
                continue

    if not calls:
        for obj in iter_json_objects(text):
            try:
                data = json.loads(obj)
            except Exception:
                continue
            add(normalize_call(data))

    return calls


def detect_degeneration(text: str, window: int = 600) -> bool:
    """True when the tail has lost sentence structure (modified quants spiral into word chains)."""
    if len(text) < window:
        return False
    tail = text[-window:]
    if text.count("```") % 2 == 1:
        return False
    tail_lines = tail.split("\n")
    table_chars = sum(len(l) for l in tail_lines if l.strip().startswith("|"))
    if table_chars > len(tail) * 0.5:
        return False
    structure_marks = sum(1 for c in tail if c in ".!?\n|")
    if structure_marks < 3:
        return True
    words = tail.split()
    if len(words) > 80:
        punctuated = sum(1 for w in words if w and w[-1] in ".,;:!?)|")
        if punctuated < 4:
            return True
    return False
