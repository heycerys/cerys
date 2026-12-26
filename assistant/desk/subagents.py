"""Fresh-context subagents for Cerys.

A subagent is the same proven chat loop with its own conversation, a
role-scoped toolset, and no slash commands. It reports back as text and its
context never pollutes the main conversation.

Roles (read-only by default — the main agent stays the writer):
  explore  — file tools: read/grep/glob/list/scan + memory recall
  research — web tools + rag
  general  — both
  write    — optional (owner config subagent_write_roles=true): file edits,
             still gated by the session's Safety layer and /selfedit rules

Synchronous ``spawn_subagent``/``run_subagent`` remain (backward compatible).
The tools add background/resumable subagents with ids:
  subagent_spawn / subagent_wait / subagent_status / subagent_send /
  subagent_cancel / subagent_list

Background runs use a bounded scheduler (default concurrency 1 so one local
GPU/model is not starved; config.json ``subagent_concurrency`` or
CERYS_SUBAGENT_CONCURRENCY). Nothing starts at import: threads only exist
while a backdrop subagent is alive, waits are event-driven (Condition), and
``shutdown()`` cancels them on session close/exit.
"""

import json
import os
import secrets
import threading
import time

import llm
import tools as tools_mod
from tools import TOOLS, execute_tool, build_ollama_tools, get_tools_description

ROLE_TOOLS = {
    "explore": {"read_file", "read_document", "view_image", "list_directory",
                "grep_files", "glob_files", "scan_project", "rag_search",
                "recall_memory", "lsp"},
    "research": {"web_search", "web_fetch", "read_file", "read_document",
                 "rag_search"},
}
ROLE_TOOLS["general"] = ROLE_TOOLS["explore"] | ROLE_TOOLS["research"]

# Optional write-capable role. Never enabled unless the owner opts in via
# config.json ("subagent_write_roles": true) or CERYS_SUBAGENT_WRITE_ROLES=1;
# every tool call still goes through the shared Safety layer.
WRITE_ROLE_TOOLS = ROLE_TOOLS["explore"] | {"write_file", "edit_file", "apply_patch"}
WRITE_ROLES = {"write"}

ROLE_PROMPTS = {
    "explore": """You are one of Cerys's exploration subagents. You have a fresh context
and a single mission; report your findings, do not attempt to make changes.

Investigate the task with the read-only file tools available to you.
Be thorough but efficient: locate the relevant files, read what matters,
and return a dense, factual report. Quote exact paths, symbols and line
numbers so the main agent can act on them without re-searching.""",
    "research": """You are one of Cerys's research subagents. You have a fresh context
and one sub-question of a larger research task.

Run several web_search queries with different phrasings, then web_fetch the
most promising sources and read them. Prefer primary documentation, official
sources and recent material. Ignore paywalled or empty pages and move on.

Return a compact report: key findings as bullets, each fact traceable to a
source URL. Note disagreements between sources and any gaps you could not
resolve. Do not pad — dense information only.""",
    "general": """You are one of Cerys's subagents. You have a fresh context and a
single mission. Use the read-only file tools and web tools to investigate,
then return a dense, factual report the main agent can act on directly.
Cite file paths for code findings and URLs for web findings.""",
    "write": """You are one of Cerys's write-capable subagents. You have a fresh
context and a single mission. You may read files and apply focused edits with
the file tools, then verify what you changed where possible. Stay strictly
inside the mission, respect the safety layer, and return a dense report of
what changed (exact paths and a short summary) and anything left unfinished.""",
}

MAX_ROUNDS = 12
MAX_ROUNDS_CAP = 48
MAX_REPORT_CHARS = 20_000
MAX_SUBAGENTS = 32
THINK_LEVELS = ("off", "low", "medium", "high")

# UI hook: cerys.py replaces this to print progress lines through rich.
progress = lambda text: print(text)
# Optional frontend/event hook: cerys.py wires this to RAIL events.
event = None
# Optional safety hooks: cerys.py wires these to the session Safety layer.
seen = None               # callable(tool_name, args, result): web results, for the guard on sending (safety.py)
declined = None           # callable(tool_name, args) -> what she is told when they said no
said_yes = None           # callable(tool_name, args): they said yes to this call
safety_check = None       # callable(mode, tool_name, args) -> (verdict, reason)
confirm = None            # callable(description) -> bool
mode_getter = None        # callable() -> current mode string


class _Cancelled(Exception):
    pass


def _cfg() -> dict:
    try:
        import config
        return config.load()
    except Exception:
        return {}


def _truthy(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def write_roles_enabled() -> bool:
    env = os.environ.get("CERYS_SUBAGENT_WRITE_ROLES")
    if env is not None:
        return _truthy(env)
    return _truthy(_cfg().get("subagent_write_roles", False))


def _concurrency() -> int:
    val = os.environ.get("CERYS_SUBAGENT_CONCURRENCY")
    if val is None:
        val = _cfg().get("subagent_concurrency", 1)
    try:
        n = int(val)
    except (TypeError, ValueError):
        n = 1
    return max(1, min(8, n))


def _max_subagents() -> int:
    try:
        n = int(_cfg().get("subagent_max", MAX_SUBAGENTS))
    except (TypeError, ValueError):
        n = MAX_SUBAGENTS
    return max(1, min(64, n))


def _emit(payload: dict) -> None:
    hook = event
    if hook is None:
        return
    try:
        hook(payload)
    except Exception:
        pass


def _role_tools(role: str) -> set[str] | None:
    if role in WRITE_ROLES:
        if not write_roles_enabled():
            return None
        return set(WRITE_ROLE_TOOLS) & set(TOOLS)
    base = ROLE_TOOLS.get(role)
    if base is None:
        return None
    return set(base) & set(TOOLS)


def _parse_tools(raw, allowed: set[str]) -> set[str]:
    if raw is None or raw == "" or raw == []:
        return set(allowed)
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return set(allowed)
        if text.startswith("["):
            try:
                raw = json.loads(text)
            except ValueError as exc:
                raise ValueError("tools must be a list or comma-separated names") from exc
        else:
            raw = [part.strip() for part in text.replace("\n", ",").split(",") if part.strip()]
    if not isinstance(raw, (list, tuple, set)):
        raise ValueError("tools must be a list or comma-separated names")
    wanted = {str(x).strip() for x in raw if str(x).strip()}
    invalid = sorted(wanted - set(allowed))
    if invalid:
        raise ValueError(f"tool(s) not available to this role: {', '.join(invalid)}")
    return wanted or set(allowed)


def _parse_model(raw):
    if raw is None or raw == "":
        return None
    if isinstance(raw, (tuple, list)) and len(raw) == 2:
        return (str(raw[0]), str(raw[1]))
    text = str(raw).strip()
    if not text:
        return None
    if ":" not in text:
        raise ValueError("model must look like 'cerys:<name>' or 'ollama:<name>' (or omit it for the current model)")
    try:
        import config
        provider, mid = config.parse_model(text)
    except Exception:
        provider, sep, mid = text.partition(":")
    if provider not in ("cerys", "ollama") or not mid:
        raise ValueError("model must be a cerys: or ollama: provider model")
    return provider, mid


def _normalize_think(raw) -> str:
    text = str(raw or "low").strip().lower()
    if text not in THINK_LEVELS:
        raise ValueError(f"think must be one of: {', '.join(THINK_LEVELS)}")
    return text


def _normalize_rounds(raw) -> int:
    try:
        n = int(raw if raw not in (None, "") else MAX_ROUNDS)
    except (TypeError, ValueError) as exc:
        raise ValueError("max_rounds must be a number") from exc
    return max(1, min(MAX_ROUNDS_CAP, n))


def _system_prompt(role: str, allowed: set[str], task: str) -> str:
    return (
        f"{ROLE_PROMPTS[role]}\n\n"
        "## Tools\n"
        "Call tools through the tool-calling interface. Call several when it helps. "
        "After tools return, use their results to continue. Your final message "
        "should be the report — plain text, no preamble.\n\n"
        f"Available tools:\n{get_tools_description(only=allowed)}\n\n"
        f"## Your mission\n{task}"
    )


class Subagent:
    def __init__(self, sid: str, task: str, role: str, allowed: set[str],
                 model, think: str, max_rounds: int, background: bool):
        self.id = sid
        self.task = task
        self.role = role
        self.allowed = set(allowed)
        self.model = model
        self.think = think
        self.max_rounds = max_rounds
        self.background = bool(background)
        self.system = _system_prompt(role, self.allowed, task)
        self.conv: list[dict] = []
        self.state = "queued"           # queued|running|finished|error|cancelled|cancelling
        self.report = ""
        self.error = ""
        self.pending: list[str] = []
        self.created = time.time()
        self.started: float | None = None
        self.finished: float | None = None
        self.rounds = 0
        self.tool_calls = 0
        self.cancel_event = threading.Event()
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.thread: threading.Thread | None = None

    def elapsed(self) -> float:
        end = self.finished or time.time()
        return max(0.0, end - self.created)

    def summary(self) -> str:
        with self.lock:
            line = (f"{self.id}  {self.state}  role={self.role}  "
                    f"{self.elapsed():.1f}s  task={_one_line(self.task)[:100]}")
            return line


def _one_line(text: str) -> str:
    return " ".join(str(text or "").split())


def _arg_preview(args: dict) -> str:
    for key in ("path", "query", "command", "pattern", "url"):
        if key in args:
            return str(args[key])[:60]
    return json.dumps(args)[:60] if args else ""


def _check_and_execute(sub: Subagent, name: str, args: dict) -> str:
    verdict, reason = "allow", None
    hook = safety_check
    if hook is not None:
        mode = "chat"
        if mode_getter is not None:
            try:
                mode = mode_getter() or "chat"
            except Exception:
                pass
        try:
            verdict, reason = hook(mode, name, args)
        except Exception as exc:
            return f"Error checking tool: {exc}"
    elif sub.role in WRITE_ROLES and name in {"write_file", "edit_file", "apply_patch"}:
        return "Error: write-capable subagents need the session safety layer."
    if verdict == "blocked":
        return f"[Blocked] {reason}"
    if verdict == "confirm":
        if confirm is None:
            return ("Error: this tool call needs the user's confirmation and cannot be "
                    "confirmed from a subagent right now.")
        try:
            ok = bool(confirm(reason))
        except Exception:
            ok = False
        if not ok:
            return declined(name, args) if declined is not None else "User declined to run this. Adjust the approach or ask how to proceed."
        if said_yes is not None:
            said_yes(name, args)
    result = execute_tool(name, args)
    if seen is not None:
        seen(name, args, result)
    return result


def _run_loop(sub: Subagent) -> tuple[bool, str]:
    """Run one segment of the subagent loop. Returns (True, report)."""
    schema = build_ollama_tools(only=sub.allowed)
    names = set(sub.allowed)
    last_text = ""
    for round_num in range(sub.max_rounds + 1):
        if sub.cancel_event.is_set():
            raise _Cancelled()
        with sub.lock:
            if sub.pending:
                msgs = sub.pending[:]
                sub.pending.clear()
                for msg in msgs:
                    sub.conv.append({"role": "user", "content": msg})
        try:
            result = llm.chat_with_fallback(sub.conv, sub.system, model=sub.model,
                                            think=sub.think, tools_schema=schema,
                                            tool_names=names)
        except Exception:
            if sub.cancel_event.is_set():
                raise _Cancelled()
            raise
        if sub.cancel_event.is_set():
            raise _Cancelled()
        text = result.get("content") or ""
        calls = result.get("tool_calls") or []
        last_text = text or last_text
        assistant: dict = {"role": "assistant", "content": text}
        if result.get("raw_tool_calls"):
            assistant["tool_calls"] = [
                {"name": c["name"], "arguments": c["arguments"], "id": c.get("id") or f"call_{i}"}
                for i, c in enumerate(result["raw_tool_calls"])
            ]
        sub.conv.append(assistant)
        sub.rounds += 1

        if not calls or round_num >= sub.max_rounds:
            return True, last_text or "(subagent produced no report)"

        for i, call in enumerate(calls):
            if sub.cancel_event.is_set():
                raise _Cancelled()
            name, args = call["tool"], call.get("args", {}) or {}
            if name not in sub.allowed:
                result_text = f"Error: tool '{name}' is not available to a subagent."
            else:
                if not sub.background and progress is not None:
                    progress(f"  [dim][{sub.role}] {name} {_arg_preview(args)}[/dim]")
                result_text = _check_and_execute(sub, name, args)
                sub.tool_calls += 1
            sub.conv.append({"role": "tool", "content": result_text,
                             "tool_name": name,
                             "tool_call_id": call.get("id") or f"call_{i}"})
    return True, last_text or "(subagent produced no report)"


class _Manager:
    def __init__(self):
        self._lock = threading.RLock()
        self._cond = threading.Condition(self._lock)
        self._items: dict[str, Subagent] = {}
        self._counter = 0
        self._running = 0
        self._closed = False

    def _new_id_locked(self) -> str:
        self._counter += 1
        return f"sa_{self._counter:03d}_{secrets.token_hex(3)}"

    def _prune_locked(self) -> None:
        limit = _max_subagents()
        if len(self._items) < limit:
            return
        # Prefer dropping old finished/cancelled subagents; never drop live ones.
        finished = sorted(
            ((s.finished or s.created, sid) for sid, s in self._items.items()
             if s.state in ("finished", "error", "cancelled")),
            key=lambda item: item[0])
        for _, sid in finished:
            if len(self._items) < limit:
                break
            self._items.pop(sid, None)

    def spawn(self, task: str, role: str = "general", tools="", model="",
              think: str = "low", max_rounds=MAX_ROUNDS,
              background: bool = True) -> Subagent:
        task = str(task or "").strip()
        if not task:
            raise ValueError("task is empty")
        role = str(role or "general").strip().lower() or "general"
        allowed = _role_tools(role)
        if allowed is None:
            if role in WRITE_ROLES:
                raise ValueError(
                    "write-capable subagents are disabled; enable config.json "
                    "\"subagent_write_roles\": true (or CERYS_SUBAGENT_WRITE_ROLES=1) first")
            raise ValueError(f"unknown role {role!r}; use general, explore or research")
        allowed = _parse_tools(tools, allowed)
        if not allowed:
            raise ValueError("no available tools for this role")
        parsed_model = _parse_model(model)
        normalized_think = _normalize_think(think)
        rounds = _normalize_rounds(max_rounds)

        with self._lock:
            if not background and len(self._items) >= _max_subagents():
                self._prune_locked()
            self._closed = False
            if len(self._items) >= _max_subagents():
                raise ValueError(f"too many subagents (limit {_max_subagents()}); cancel or wait for old ones")
            sid = self._new_id_locked()
            sub = Subagent(sid, task, role, allowed, parsed_model,
                           normalized_think, rounds, background)
            self._items[sid] = sub
        if background:
            self._start(sub)
        else:
            self._run_single(sub)
        return sub

    def _start(self, sub: Subagent) -> None:
        t = threading.Thread(target=self._run, args=(sub,),
                             name=f"subagent-{sub.id}", daemon=True)
        with sub.lock:
            sub.thread = t
            sub.state = "queued"
        t.start()
        _emit({"type": "subagent", "state": "queued", "id": sub.id,
               "role": sub.role, "name": "subagent", "detail": sub.task[:200]})

    def _run_single(self, sub: Subagent) -> None:
        """Synchronous spawn (background=false): same path, current thread."""
        with sub.lock:
            sub.state = "running"
            sub.started = time.time()
        _emit({"type": "subagent", "state": "start", "id": sub.id,
               "role": sub.role, "name": "subagent", "detail": sub.task[:200]})
        try:
            ok, report = _run_loop(sub)
            with sub.lock:
                sub.state = "finished" if ok else "error"
                sub.report = report if ok else ""
                if not ok:
                    sub.error = report
                sub.finished = time.time()
                sub.cond.notify_all()
            _emit({"type": "subagent", "state": sub.state, "id": sub.id,
                   "role": sub.role, "name": "subagent", "detail": ""})
        except _Cancelled:
            with sub.lock:
                sub.state = "cancelled"
                sub.finished = time.time()
                sub.cond.notify_all()
            _emit({"type": "subagent", "state": "cancelled", "id": sub.id,
                   "role": sub.role, "name": "subagent", "detail": ""})
        except Exception as exc:
            with sub.lock:
                sub.state = "error"
                sub.error = f"{type(exc).__name__}: {exc}"[:500]
                sub.finished = time.time()
                sub.cond.notify_all()
            _emit({"type": "subagent", "state": "error", "id": sub.id,
                   "role": sub.role, "name": "subagent", "detail": sub.error[:200]})

    def _acquire(self, sub: Subagent) -> bool:
        with self._cond:
            while self._running >= _concurrency():
                if sub.cancel_event.is_set() or self._closed:
                    return False
                self._cond.wait()
            if sub.cancel_event.is_set() or self._closed:
                return False
            self._running += 1
            return True

    def _release(self) -> None:
        with self._cond:
            self._running = max(0, self._running - 1)
            self._cond.notify_all()

    def _run(self, sub: Subagent) -> None:
        if not self._acquire(sub):
            with sub.lock:
                sub.state = "cancelled"
                sub.finished = time.time()
                sub.cond.notify_all()
            _emit({"type": "subagent", "state": "cancelled", "id": sub.id,
                   "role": sub.role, "name": "subagent", "detail": ""})
            return
        try:
            with sub.lock:
                if sub.cancel_event.is_set() or self._closed:
                    sub.state = "cancelled"
                    sub.finished = time.time()
                    sub.cond.notify_all()
                    _emit({"type": "subagent", "state": "cancelled", "id": sub.id,
                           "role": sub.role, "name": "subagent", "detail": ""})
                    return
                sub.state = "running"
                sub.started = time.time()
            _emit({"type": "subagent", "state": "start", "id": sub.id,
                   "role": sub.role, "name": "subagent", "detail": sub.task[:200]})
            final_state, detail = "finished", ""
            while True:
                ok, report = _run_loop(sub)
                with sub.lock:
                    if sub.cancel_event.is_set():
                        sub.state = "cancelled"
                        final_state = "cancelled"
                        break
                    if ok and sub.pending:
                        msgs = sub.pending[:]
                        sub.pending.clear()
                        for msg in msgs:
                            sub.conv.append({"role": "user", "content": msg})
                        # A message arrived as the segment finished: keep the
                        # same conversation and run another bounded segment.
                        continue
                    if ok:
                        sub.state = "finished"
                        sub.report = report
                        final_state = "finished"
                    else:
                        sub.state = "error"
                        sub.error = report
                        final_state = "error"
                    break
            with sub.lock:
                sub.finished = time.time()
                sub.cond.notify_all()
            _emit({"type": "subagent", "state": final_state, "id": sub.id,
                   "role": sub.role, "name": "subagent", "detail": ""})
        except _Cancelled:
            with sub.lock:
                sub.state = "cancelled"
                sub.finished = time.time()
                sub.cond.notify_all()
            _emit({"type": "subagent", "state": "cancelled", "id": sub.id,
                   "role": sub.role, "name": "subagent", "detail": ""})
        except Exception as exc:
            with sub.lock:
                sub.state = "error"
                sub.error = f"{type(exc).__name__}: {exc}"[:500]
                sub.finished = time.time()
                sub.cond.notify_all()
            _emit({"type": "subagent", "state": "error", "id": sub.id,
                   "role": sub.role, "name": "subagent", "detail": sub.error[:200]})
        finally:
            self._release()

    def get(self, sid: str) -> Subagent | None:
        with self._lock:
            return self._items.get(str(sid or "").strip())

    def send(self, sid: str, message: str) -> str:
        sub = self.get(sid)
        if sub is None:
            return f"Error: no subagent with id {sid!r}. Use subagent_list to see ids."
        message = str(message or "").strip()
        if not message:
            return "Error: message is empty."
        with sub.lock:
            if sub.state in ("queued", "running"):
                sub.pending.append(message)
                sub.cond.notify_all()
                return f"Message queued for subagent {sub.id} ({sub.state})."
            if sub.state == "cancelling":
                return f"Error: subagent {sub.id} is still cancelling; try again after subagent_wait/status."
            # Terminal (finished/error/cancelled): resume the same conversation.
            sub.pending.append(message)
            sub.error = ""
            sub.cancel_event.clear()
            sub.finished = None
        self._start(sub)
        return (f"Resumed subagent {sub.id} with your message; use subagent_wait("
                f"subagent_id={sub.id!r}) or subagent_status to read the reply.")

    def cancel(self, sid: str) -> str:
        sub = self.get(sid)
        if sub is None:
            return f"Error: no subagent with id {sid!r}. Use subagent_list to see ids."
        with sub.lock:
            if sub.state in ("finished", "error", "cancelled"):
                return f"Subagent {sub.id} is already {sub.state}."
            sub.cancel_event.set()
            if sub.state in ("queued", "running"):
                sub.state = "cancelling"
            sub.cond.notify_all()
        with self._cond:
            self._cond.notify_all()
        return f"Cancellation requested for subagent {sub.id}."

    def wait(self, sid: str, timeout_s: float = 120.0) -> str:
        sub = self.get(sid)
        if sub is None:
            return f"Error: no subagent with id {sid!r}. Use subagent_list to see ids."
        try:
            timeout = float(timeout_s if timeout_s not in (None, "") else 120)
        except (TypeError, ValueError):
            timeout = 120.0
        timeout = max(0.0, min(3600.0, timeout))
        deadline = time.monotonic() + timeout
        with sub.lock:
            while sub.state in ("queued", "running", "cancelling") and timeout > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                sub.cond.wait(remaining)
            state = sub.state
            if state == "finished":
                return (f"Subagent {sub.id} finished (role={sub.role}, "
                        f"{sub.tool_calls} tool calls).\n\n{sub.report[:MAX_REPORT_CHARS]}")
            if state == "error":
                return f"Subagent {sub.id} failed: {sub.error or 'unknown error'}"
            if state == "cancelled":
                return f"Subagent {sub.id} was cancelled."
            return (f"Subagent {sub.id} is still {state} (role={sub.role}, "
                    f"{sub.elapsed():.0f}s). Call subagent_wait again with a longer timeout_s "
                    "or subagent_status to check.")

    def status(self, sid: str) -> str:
        sub = self.get(sid)
        if sub is None:
            return f"Error: no subagent with id {sid!r}. Use subagent_list to see ids."
        with sub.lock:
            lines = [f"Subagent {sub.id}: {sub.state} (role={sub.role}, "
                     f"rounds={sub.rounds}, tools={sub.tool_calls}, {sub.elapsed():.1f}s)",
                     f"Task: {_one_line(sub.task)[:300]}"]
            if sub.pending:
                lines.append(f"Queued messages: {len(sub.pending)}")
            if sub.state == "finished" and sub.report:
                lines.append("\nReport:\n" + sub.report[:MAX_REPORT_CHARS])
            elif sub.state == "error":
                lines.append("Error: " + (sub.error or "unknown"))
            return "\n".join(lines)

    def list_text(self) -> str:
        with self._lock:
            subs = list(self._items.values())
        if not subs:
            return "No subagents."
        subs.sort(key=lambda s: s.created)
        return "\n".join(s.summary() for s in subs[:MAX_SUBAGENTS])

    def shutdown(self) -> None:
        with self._lock:
            self._closed = True
            subs = list(self._items.values())
            self._items.clear()
        for sub in subs:
            with sub.lock:
                if sub.state in ("queued", "running", "cancelling"):
                    sub.cancel_event.set()
                    sub.cond.notify_all()
            if sub.thread is not None and sub.thread.is_alive():
                sub.thread.join(timeout=0.2)
        with self._cond:
            self._cond.notify_all()


_manager = _Manager()


# ---------------------------------------------------------------------------
# Synchronous API (existing behavior) + manager tool entry points
# ---------------------------------------------------------------------------

def run_subagent(task: str, role: str = "general", model: tuple | None = None,
                 think: str = "low", max_rounds: int = MAX_ROUNDS) -> str:
    """Run one subagent to completion. Returns its final report text."""
    role = str(role or "general").strip().lower() or "general"
    if role not in ROLE_TOOLS and role not in WRITE_ROLES:
        role = "general"
    allowed = _role_tools(role)
    if allowed is None:
        if role in WRITE_ROLES:
            return ("Error: write-capable subagents are disabled; enable config.json "
                    "\"subagent_write_roles\": true first.")
        role = "general"
        allowed = _role_tools(role) or set()
    rounds = _normalize_rounds(max_rounds)
    sub = Subagent("sync", str(task or ""), role, allowed, model,
                   think if think in THINK_LEVELS else "low", rounds, False)
    _, report = _run_loop(sub)
    return report


def tool_spawn_subagent(task: str, role: str = "general") -> str:
    """The legacy synchronous entry point. Returns the subagent's report."""
    role = str(role or "general").strip().lower() or "general"
    if role not in ROLE_TOOLS and role not in WRITE_ROLES:
        role = "general"
    progress(f"[bold cyan]◇ subagent ({role})[/bold cyan] [dim]{str(task)[:100]}[/dim]")
    report = run_subagent(str(task), role=role, think="low")
    progress("[dim]◇ subagent finished[/dim]")
    return report


def tool_subagent_spawn(task: str, role: str = "general", tools: str = "",
                        model: str = "", think: str = "low",
                        max_rounds: int = 12, background: bool = True) -> str:
    try:
        sub = _manager.spawn(task, role=role, tools=tools, model=model,
                             think=think, max_rounds=max_rounds,
                             background=_truthy(background) if not isinstance(background, bool) else background)
    except ValueError as exc:
        return f"Error: {exc}"
    if not sub.background:
        return _format_final(sub)
    return (f"Started subagent {sub.id} (role={sub.role}, background). "
            f"Use subagent_wait(subagent_id={sub.id!r}) to wait for its report, "
            "subagent_status to check, subagent_send to add a message, or subagent_list.")


def _format_final(sub: Subagent) -> str:
    with sub.lock:
        if sub.state == "finished":
            return sub.report[:MAX_REPORT_CHARS]
        if sub.state == "error":
            return f"Subagent {sub.id} failed: {sub.error}"
        if sub.state == "cancelled":
            return f"Subagent {sub.id} was cancelled."
        return sub.summary()


def tool_subagent_wait(subagent_id: str, timeout_s: int = 120) -> str:
    return _manager.wait(subagent_id, timeout_s)


def tool_subagent_status(subagent_id: str) -> str:
    return _manager.status(subagent_id)


def tool_subagent_send(subagent_id: str, message: str) -> str:
    return _manager.send(subagent_id, message)


def tool_subagent_cancel(subagent_id: str) -> str:
    return _manager.cancel(subagent_id)


def tool_subagent_list() -> str:
    return _manager.list_text()


def shutdown() -> None:
    _manager.shutdown()


# ---------------------------------------------------------------------------
# Test/helper hooks
# ---------------------------------------------------------------------------

def forget_all() -> None:
    """Cancel background runs and drop their reports (a new conversation that mustn't see the old one's; tests)."""
    _manager.shutdown()
    with _manager._lock:
        _manager._items.clear()
        _manager._counter = 0
        _manager._running = 0
        _manager._closed = False
