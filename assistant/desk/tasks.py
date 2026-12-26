"""Session task tracker with IDs and dependencies.

Lazy stdlib module (imported only when a task tool is called). In-memory for the life of the
process: no user content is written to disk (the plan/work log task-state cache is separate).
Titles/descriptions are redacted before storage; progress notes are bounded and capped.
"""

from __future__ import annotations

import re
import time
from collections import OrderedDict

STATUSES = ("pending", "in_progress", "done", "cancelled")
MAX_TASKS = 200
MAX_TITLE = 200
MAX_DETAILS = 2000

_TASKS: "OrderedDict[str, dict]" = OrderedDict()
_NEXT = 1


class TaskError(ValueError):
    """A safe-to-show task tracker error."""


def _redact(text: str) -> str:
    try:
        import safety
        return safety.redact(str(text))
    except Exception:
        return str(text)


def _clean(text: str, limit: int) -> str:
    return _redact(" ".join(str(text or "").split()))[:limit]


def _norm_id(value) -> str:
    if isinstance(value, bool):
        raise TaskError("a task id is required")
    raw = str(value if value is not None else "").strip().lstrip("#").upper()
    if not raw:
        raise TaskError("a task id is required")
    if raw.isdigit():
        raw = "T" + raw
    if not re.fullmatch(r"T\d+", raw):
        raise TaskError(f"unknown task id {value!r} (use T1, T2, ... from task_list)")
    return raw


def _parse_deps(value) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, (list, tuple)):
        parts = [str(v) for v in value]
    else:
        parts = [p for p in re.split(r"[,\s]+", str(value).strip()) if p]
    out: list[str] = []
    for p in parts:
        tid = _norm_id(p)
        if tid not in out:
            out.append(tid)
    return out


def _get(tid: str) -> dict:
    task = _TASKS.get(tid)
    if task is None:
        raise TaskError(f"unknown task id {tid} (see task_list)")
    return task


def _reaches(start: str, target: str) -> bool:
    """True if `start` depends (transitively) on `target`; used for cycle detection."""
    seen: set[str] = set()
    stack = [start]
    while stack:
        cur = stack.pop()
        if cur == target:
            return True
        if cur in seen:
            continue
        seen.add(cur)
        task = _TASKS.get(cur)
        if task:
            stack.extend(task["depends_on"])
    return False


def reset() -> None:
    """Forget all tasks (tests / fresh session)."""
    global _NEXT
    _TASKS.clear()
    _NEXT = 1


def create(title: str, details: str = "", depends_on="") -> str:
    global _NEXT
    title = _clean(title, MAX_TITLE)
    if not title:
        raise TaskError("a task needs a title")
    details = _clean(details, MAX_DETAILS)
    deps = _parse_deps(depends_on)
    for d in deps:
        if d not in _TASKS:
            raise TaskError(f"dependency {d} does not exist (create it first or check task_list)")
    if len(_TASKS) >= MAX_TASKS:
        raise TaskError(f"task limit reached ({MAX_TASKS}); finish or cancel old tasks first")
    tid = f"T{_NEXT}"
    _NEXT += 1
    now = time.time()
    _TASKS[tid] = {"id": tid, "title": title, "details": details, "status": "pending",
                   "depends_on": deps, "created": now, "updated": now}
    tail = f" (depends on {', '.join(deps)})" if deps else ""
    return f"Created task {tid}: {title}{tail}"


def update(task_id: str, status: str = "", title: str = "", details: str = "",
           add_depends_on="", remove_depends_on="") -> str:
    tid = _norm_id(task_id)
    task = _get(tid)
    changes: list[str] = []
    if status not in ("", None):
        st = str(status).strip().lower()
        if st not in STATUSES:
            raise TaskError(f"status must be one of: {', '.join(STATUSES)}")
        if st != task["status"]:
            task["status"] = st
            changes.append(f"status={st}")
    if title not in ("", None):
        new_title = _clean(title, MAX_TITLE)
        if not new_title:
            raise TaskError("title cannot be empty")
        if new_title != task["title"]:
            task["title"] = new_title
            changes.append("title")
    if details not in ("", None):
        new_details = _clean(details, MAX_DETAILS)
        if new_details != task["details"]:
            task["details"] = new_details
            changes.append("details")
    add = _parse_deps(add_depends_on)
    removable = set(_parse_deps(remove_depends_on))
    deps = [d for d in task["depends_on"] if d not in removable]
    for d in add:
        if d == tid:
            raise TaskError("a task cannot depend on itself")
        if d not in _TASKS:
            raise TaskError(f"dependency {d} does not exist")
        if d not in deps:
            # Cycle: adding tid -> d is a cycle when d already depends on tid.
            if _reaches(d, tid):
                raise TaskError(f"dependency cycle: {tid} -> {d} -> ... -> {tid}")
            deps.append(d)
    if deps != task["depends_on"]:
        task["depends_on"] = deps
        changes.append("dependencies")
    if not changes:
        return f"Task {tid} unchanged."
    task["updated"] = time.time()
    return f"Updated task {tid} ({', '.join(changes)}): [{task['status']}] {task['title']}"


def get(task_id: str) -> str:
    tid = _norm_id(task_id)
    task = _get(tid)
    lines = [f"{task['id']} [{task['status']}] {task['title']}"]
    if task["details"]:
        lines.append(f"details: {task['details']}")
    if task["depends_on"]:
        parts = []
        for d in task["depends_on"]:
            dep = _TASKS.get(d)
            parts.append(f"{d} ({dep['status'] if dep else 'missing'})")
        lines.append("depends on: " + ", ".join(parts))
        blockers = [d for d in task["depends_on"]
                    if d in _TASKS and _TASKS[d]["status"] not in ("done", "cancelled")]
        if blockers and task["status"] == "pending":
            lines.append("blocked by: " + ", ".join(blockers))
    dependents = [t["id"] for t in _TASKS.values() if tid in t["depends_on"]]
    if dependents:
        lines.append("blocks: " + ", ".join(dependents))
    return "\n".join(lines)


def list_tasks(status: str = "") -> str:
    wanted = str(status or "").strip().lower()
    if wanted and wanted not in STATUSES:
        raise TaskError(f"status must be one of: {', '.join(STATUSES)}")
    rows = [t for t in _TASKS.values() if not wanted or t["status"] == wanted]
    if not rows:
        return "No tasks." + (f" (filter: {wanted})" if wanted else "")
    lines = []
    for t in rows:
        tail = ""
        if t["depends_on"]:
            open_deps = [d for d in t["depends_on"]
                         if d in _TASKS and _TASKS[d]["status"] not in ("done", "cancelled")]
            if open_deps and t["status"] == "pending":
                tail = f" [blocked by {', '.join(open_deps)}]"
            else:
                tail = f" [deps {', '.join(t['depends_on'])}]"
        lines.append(f"{t['id']} [{t['status']}] {t['title']}{tail}")
    return "\n".join(lines)
