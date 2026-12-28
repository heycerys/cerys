"""Structured ask_user questions for the desk.

Pure stdlib and imported lazily only when ask_user is called. Holds the
question normalization (header/prompt/options/multi-select/free-form/timeout/
secret), prompt text formatting for frontends, and answer resolution shared by
the CLI, CerysSession/Cerys Desktop SessionHost.prompt, and any RAIL.prompt hook.
"""

from __future__ import annotations

import json
import re

MAX_HEADER_CHARS = 80
MAX_PROMPT_CHARS = 2000
MAX_OPTIONS = 20
MAX_OPTION_CHARS = 200
DEFAULT_TIMEOUT_S = 300
MAX_TIMEOUT_S = 3600


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def parse_options(raw) -> list[str]:
    if raw is None or raw == "" or raw == []:
        return []
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return []
        if text.startswith("["):
            try:
                raw = json.loads(text)
            except ValueError as exc:
                raise ValueError("options must be a list of strings") from exc
        elif "\n" in text:
            raw = [line.strip() for line in text.splitlines() if line.strip()]
        else:
            raw = [text]
    if not isinstance(raw, (list, tuple)):
        raise ValueError("options must be a list of strings")
    options: list[str] = []
    for item in raw:
        text = str(item).strip()
        if not text:
            continue
        options.append(text[:MAX_OPTION_CHARS])
        if len(options) >= MAX_OPTIONS:
            break
    return options


def normalize(header="", prompt="", options=None, multi_select=False,
              free_form=True, timeout_s=DEFAULT_TIMEOUT_S, secret=False) -> dict:
    prompt_text = str(prompt or "").strip()
    if not prompt_text:
        raise ValueError("prompt is empty")
    prompt_text = prompt_text[:MAX_PROMPT_CHARS]
    header_text = str(header or "").strip()[:MAX_HEADER_CHARS]
    opts = parse_options(options)
    free = _truthy(free_form) if free_form is not None else True
    if not opts and not free:
        raise ValueError("options are required when free_form=false")
    multi = _truthy(multi_select) and bool(opts)
    try:
        timeout = int(timeout_s if timeout_s not in (None, "") else DEFAULT_TIMEOUT_S)
    except (TypeError, ValueError) as exc:
        raise ValueError("timeout_s must be a number") from exc
    timeout = max(0, min(MAX_TIMEOUT_S, timeout))
    return {
        "header": header_text,
        "prompt": prompt_text,
        "options": opts,
        "multi_select": bool(multi),
        "free_form": bool(free),
        "timeout_s": timeout,
        "secret": _truthy(secret),
    }


def prompt_text(payload: dict) -> str:
    """Readable text for CLI and single-line Cockpit prompt cards."""
    lines: list[str] = []
    header = str(payload.get("header") or "").strip()
    if header:
        lines.append(f"[{header}]")
    lines.append(str(payload.get("prompt") or "").strip())
    options = list(payload.get("options") or [])
    if options:
        for i, option in enumerate(options, 1):
            lines.append(f"  {i}. {option}")
        if payload.get("multi_select"):
            hint = "Enter option numbers separated by commas (e.g. 1,3)"
            if payload.get("free_form"):
                hint += ", or type your own answer"
        elif payload.get("free_form"):
            hint = "Enter an option number, or type your own answer"
        else:
            hint = "Enter an option number"
        lines.append(hint + ".")
    elif payload.get("secret"):
        lines.append("(input hidden)")
    return "\n".join(lines)


def _match_option(token: str, options: list[str]) -> str | None:
    try:
        idx = int(token) - 1
        if 0 <= idx < len(options):
            return options[idx]
    except ValueError:
        pass
    low = token.strip().lower()
    for option in options:
        if option.lower() == low:
            return option
    return None


def _select_items(items: list, payload: dict) -> tuple[list[str], list[str]]:
    options = list(payload.get("options") or [])
    selected: list[str] = []
    unresolved: list[str] = []
    for item in items:
        text = str(item).strip()
        if not text:
            continue
        match = _match_option(text, options) if options else None
        if match is not None:
            if match not in selected:
                selected.append(match)
        else:
            unresolved.append(text)
    if not payload.get("multi_select") and len(selected) > 1:
        selected = selected[:1]
        unresolved = []
    return selected, unresolved


def _format_selected(payload: dict, selected: list[str], extra: str = "") -> str:
    options = list(payload.get("options") or [])
    labels = [str(options.index(s) + 1) for s in selected if s in options]
    if len(selected) == 1 and not extra:
        return f"Selected: {selected[0]}"
    joined = ", ".join(selected)
    out = f"Selected: {joined}"
    if labels:
        out += f" (choice {', '.join(labels)})"
    if extra:
        out += f"; answer: {extra}"
    return out


def resolve_answer(payload: dict, raw) -> str:
    """Turn a frontend value (str/list/None) into the compact tool result."""
    if raw is None:
        timeout = payload.get("timeout_s")
        if timeout:
            return f"Timed out after {timeout}s waiting for the user."
        return "No answer (timed out)."
    if isinstance(raw, (list, tuple)):
        if not raw:
            return "User cancelled (no answer)."
        selected, unresolved = _select_items(list(raw), payload)
        if selected and not unresolved:
            return _format_selected(payload, selected)
        if selected and payload.get("free_form"):
            return _format_selected(payload, selected, extra=" ".join(unresolved))
        if selected:
            return _format_selected(payload, selected)
        if unresolved and payload.get("free_form"):
            return f"Answer: {' '.join(unresolved)}"
        return f"Invalid choice; expected one of: {', '.join(payload.get('options') or [])}."
    text = str(raw).strip()
    if not text:
        return "User cancelled (no answer)."
    options = list(payload.get("options") or [])
    if options:
        if payload.get("multi_select"):
            parts = [p for p in re.split(r"[,;]+", text) if p.strip()]
            if len(parts) == 1 and parts[0].strip().isdigit() and " " in parts[0].strip():
                parts = parts[0].split()
            if len(parts) == 1 and " " in text.strip() and all(
                    _match_option(tok, options) is not None for tok in text.split()):
                parts = text.split()
        else:
            parts = [text]
        selected, unresolved = _select_items(parts, payload)
        if selected and not unresolved:
            return _format_selected(payload, selected)
        if selected and payload.get("free_form"):
            return _format_selected(payload, selected, extra=" ".join(unresolved))
        if selected:
            return _format_selected(payload, selected)
        if unresolved and payload.get("free_form"):
            return f"Answer: {text}"
        if unresolved:
            labels = "; ".join(f"{i}. {opt}" for i, opt in enumerate(options, 1))
            return f"Invalid choice {text!r}; choose a number 1-{len(options)} ({labels}) or an option."
    return f"Answer: {text}"
