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


# ---------- tool markup quoted from something she read ----------
TOOL_MARKUP = ("<tool_call>", "<function=")
_TOOL_MARKUP_RE = re.compile(r"<\s*/?\s*(?:tool_call\b|function\s*=|parameter\s*=)", re.I)


class MarkupHold:
    """Stops passing text on once she starts writing a tool call out as text (<tool_call>, <function=...>), even
    when the marker is split across chunks, so it's never shown or read aloud. The rest is kept in `held`, and
    parse_text_calls turns it into a real call."""
    marks = TOOL_MARKUP

    def __init__(self):
        self.buf = ""
        self.held: str | None = None

    def feed(self, text: str) -> str:
        if self.held is not None:
            self.held += text
            return ""
        self.buf += text
        hits = [i for i in (self.buf.find(m) for m in self.marks) if i >= 0]
        if hits:
            i = min(hits)
            out, self.held, self.buf = self.buf[:i], self.buf[i:], ""
            return out
        keep = 0
        for m in self.marks:
            for k in range(1, len(m)):
                if self.buf.endswith(m[:k]):
                    keep = max(keep, k)
        out, self.buf = self.buf[: len(self.buf) - keep], self.buf[len(self.buf) - keep:]
        return out

    def flush(self) -> str:
        out, self.buf = self.buf, ""
        return out


class WrittenHold(MarkupHold):
    """The same for a model that writes its calls because it has none of its own: ```tool blocks too, and an answer that begins with a
    JSON object or block, as small models do. That one is held to its end, and shown if there is no call in it."""

    def __init__(self):
        super().__init__()
        self.lead: str | None = ""                # the beginning, until it is clear what it is

    def feed(self, text: str) -> str:
        if self.lead is None or self.held is not None:
            return super().feed(text)
        self.lead += text
        head = self.lead.lstrip()
        if not head or "```".startswith(head) or (head.startswith("```") and "\n" not in head and len(head) < 12):
            return ""
        lead, self.lead = self.lead, None
        if head[0] == "{" or re.match(r"```[ \t]*(?:tool|json)?[ \t]*\n", head):
            self.held = lead
            return ""
        return super().feed(lead)

    def flush(self) -> str:
        lead, self.lead = self.lead or "", None
        return lead + super().flush()

    marks = TOOL_MARKUP + ("```tool",)


def is_quoting(messages: list[dict], held: str, before: str, written: bool = False, known=()) -> bool:
    """Whether the tool markup in her answer may be something she repeats rather than a call of her own: a page, a file or a message that shows
    such a call must never get it run by having her read it out. So: any markup in what she was given (or has already quoted), or a call inside a
    code block or with words after it. With a picture in front of her, whose text can't be checked here, only an answer that is nothing but the
    call counts as hers. `written`: a model that has to write its calls. It may say something after one, so there only what she was given counts."""
    pictures = False
    for m in messages:
        if m.get("role") == "system":
            continue
        content = m.get("content")
        if isinstance(content, list):
            pictures = pictures or any(isinstance(p, dict) and p.get("type") == "image_url" for p in content)
            content = " ".join(p.get("text", "") for p in content if isinstance(p, dict) and p.get("type") == "text")
        text = content if isinstance(content, str) else ("" if content is None else str(content))
        if _TOOL_MARKUP_RE.search(text) or written and looks_like_call(text, known):
            return True
    if written:
        return bool(before.count("```") % 2 or pictures and before.strip())
    after = re.split(r"</\s*(?:tool_call|function)\s*>", held)[-1]
    return bool(before.count("```") % 2 or re.sub(r"</?tool_call>", "", after).strip() and "</" in held or pictures and before.strip())


def written_calls_quoted(messages: list[dict], text: str, known=()) -> bool:
    """For a full answer from a prompt-mode model: should its written tool calls be shown as a quote, not run?"""
    hold = WrittenHold()
    before = hold.feed(text) + hold.flush()
    if is_quoting(messages, hold.held if hold.held is not None else text, before, True, known):
        return True
    # Words after a closing tag make it a quotation of what a call looks like.
    if re.search(r"</\s*(?:tool_call|function)\s*>\s*\S", text):
        return True
    # A call inside a plain or JSON fence is a quote unless the whole answer is a JSON block.
    stripped = text.strip()
    for m in re.finditer(r"```([^\n]*)\n(.*?)```", text, re.DOTALL):
        lang, body = m.group(1).strip().lower(), m.group(2)
        if lang == "tool":
            continue
        if extract_tool_calls(body, set(known)) or looks_like_call(body, known):
            whole = not text[:m.start()].strip() and not text[m.end():].strip()
            if not (whole and lang == "json" and not _TOOL_MARKUP_RE.search(body)):
                return True
    return False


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


# ---------- the same answer twice ----------
_SENTENCE_END = re.compile(r"[.!?…][\"'”’»)\]*_]*$")
_NEXT_SENTENCE = re.compile(r"[.!?…][\"'”’»)\]*_]*\s*(?=\S)")
_WANTS_REPEATS = re.compile(r"\b(?:twice|thrice|times|repeat(?:ed|edly|ing)?|over and over|x ?\d+|\d+ ?x)\b", re.IGNORECASE)


def wants_repeats(text) -> bool:
    """Did they ask for something to be said more than once?"""
    return isinstance(text, str) and bool(_WANTS_REPEATS.search(text))


class RepeatHold:
    """Lets her answer through as it is written, but not what she has just said a second time: "Hey!Hey!", or the whole answer
    once more. Glimmer began with it, and every such answer in the conversation taught her to write the next one.
    Without a space between them any number of last sentences counts, for nobody writes so on purpose. With a space only the
    whole answer does, and only a longer one: "Ha! Ha!" stays. Code blocks are left alone."""
    MIN_WHOLE = 20

    def __init__(self, on: bool = True):
        self.on, self.dropped = on, 0
        self.said, self.held = "", ""           # what went through, and what may be the beginning of a repetition
        self.at: list[int] = []                 # where in `said` the repeated part may begin

    def feed(self, text: str) -> str:
        return "".join(map(self._char, text)) if self.on else text

    def flush(self) -> str:
        return self._let_go()

    def _char(self, c: str) -> str:
        n = len(self.held.lstrip())
        if n:
            self.at = [k for k in self.at if self.said[k + n] == c]
        elif c.isspace():
            self.held += c
            return "" if _SENTENCE_END.search(self.said[-12:]) else self._let_go()
        else:
            self.at = self._beginnings(c)
        self.held += c
        if not self.at:
            return self._let_go()
        if any(k + n + 1 == len(self.said) for k in self.at):
            self.held, self.at, self.dropped = "", [], self.dropped + 1
        return ""

    def _beginnings(self, c: str) -> list[int]:
        said = self.said
        if not _SENTENCE_END.search(said[-12:]) or said.count("```") % 2:
            return []
        first = len(said) - len(said.lstrip())
        if self.held:                           # there is a space in between
            return [first] if said[first] == c and len(said) - first >= self.MIN_WHOLE else []
        starts = {first, *(m.end() for m in _NEXT_SENTENCE.finditer(said))}
        return [k for k in sorted(starts) if k < len(said) and said[k] == c and sum(map(str.isalpha, said[k:])) >= 2]

    def _let_go(self) -> str:
        out, self.held, self.at = self.held, "", []
        self.said += out
        return out


def once(text: str) -> str:
    """An answer from the conversation without its repetitions, so that she doesn't take them for her way of answering."""
    end = text.rstrip()[-3:]
    if text.count(end) < 2:                     # nearly all short ones: nothing in it comes twice
        return text
    hold = RepeatHold()
    return hold.feed(text) + hold.flush()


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
