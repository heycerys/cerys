"""Scheduled tasks in the Planner: the page for what Cerys's brain runs by itself.

  tasks_get                                    the switch and every task
  tasks_on     {on}                            everything on or off
  tasks_save   {id?, task}                     a new task, or a changed one
  tasks_change {id, enabled?, approved?}       pause, go on, or approve one that can delete files or send data out
  tasks_run    {id}                            run it now
Deleting is `data_delete` with "planner_task".

The brain (assistant/server/scheduled.py) keeps the tasks, runs them and decides what is allowed, so they also run while Cerys Desktop is
closed or locked, and this page, the phone and /tasks in both Repls show the same. Only passed on here: nothing is stored or logged.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta
from typing import Any

FIELDS = ("id", "name", "kind", "schedule", "when", "enabled", "catch_up", "notify", "timeout_s", "command", "cwd", "prompt",
          "last_run", "last_status", "last_result", "next_run", "running", "waiting", "risks", "needs_approval")
RUN = ("ts", "status", "summary")
EDITABLE = ("name", "kind", "schedule", "command", "cwd", "prompt", "catch_up", "notify", "timeout_s")


class DemoTasks:
    """Made-up tasks for ``--demo`` and the browser test. Nothing is ever run."""

    def __init__(self) -> None:
        now = time.time()
        eight = (datetime.now() + timedelta(days=1)).replace(hour=8, minute=0, second=0, microsecond=0).timestamp()
        self.on, self.tasks, self.next = False, [], 1
        self._add({"name": "Back up my notes", "kind": "command", "command": "tar czf ~/backup/notes.tgz ~/notes",
                   "schedule": {"repeat": "daily", "time": "08:00"}}, next_run=eight, last_run=now - 7200, last_status="ok",
                  last_result="(exit 0, 1240 ms, in /home/user)\n(no output)")
        self._add({"name": "Morning brief", "kind": "ai", "prompt": "Give me one good question to start the day with.",
                   "schedule": {"repeat": "weekday", "time": "08:00"}}, next_run=eight, last_run=now - 90000, last_status="skipped",
                  last_result="missed (it was due yesterday)")

    def _add(self, task: dict, **more) -> dict:
        row = {"id": self.next, "enabled": True, "catch_up": True, "notify": "on_fail", "timeout_s": 300, "command": "", "cwd": "", "prompt": "",
               "last_run": None, "last_status": None, "last_result": "", "next_run": time.time() + 3600, "running": False, "waiting": False,
               "approved": False, **task, **more}
        row["log"] = [{"ts": row["last_run"], "status": row["last_status"], "summary": row["last_result"]}] if row["last_run"] else []
        self.next += 1
        self.tasks.append(self._fit(row))
        return row

    @staticmethod
    def _fit(row: dict) -> dict:
        row["when"] = f"every {row['schedule'].get('repeat')} at {row['schedule'].get('time', '')}"
        row["risks"] = ["can delete files (rm)"] if "rm " in row["command"] else []
        row["needs_approval"] = bool(row["risks"]) and not row["approved"]
        row["enabled"] = row["enabled"] and not row["needs_approval"]
        return row

    def request(self, method: str, path: str, body: dict | None = None) -> dict:
        body = body or {}
        if path == "/api/tasks/enabled":
            self.on = body["enabled"]
            return {"enabled": self.on}
        if path == "/api/tasks":
            return {"task": self._add(body)} if method == "POST" else {"enabled": self.on, "tasks": self.tasks}
        row = next((t for t in self.tasks if t["id"] == int(path.split("/")[3])), None)
        if row is None:
            raise ValueError("no such task")
        if method == "DELETE":
            self.tasks.remove(row)
            return {"deleted": True}
        if path.endswith("/run"):
            row.update(last_run=time.time(), last_status="ok", last_result="(demo: nothing was run)")
            row["log"].append({"ts": row["last_run"], "status": "ok", "summary": row["last_result"]})
            return {"status": "ok", "summary": row["last_result"]}
        if body.get("command", row["command"]) != row["command"]:
            row["approved"] = False
        row.update(body)
        return {"task": self._fit(row)}


class TaskList:
    def __init__(self, brain: Any, *, demo: bool = False):
        self.brain, self.demo = brain, DemoTasks() if demo else None

    def _ask(self, method: str, path: str, body: dict | None = None) -> dict:
        if self.demo is not None:
            return self.demo.request(method, path, body)
        module = self.brain._module()
        if module is None:
            raise ValueError(self.brain.error or "Cerys isn't available here")
        try:
            return self.brain._client().request(method, path, body)
        except module.BrainError as exc:
            text = str(exc)
            raise ValueError("Cerys's brain is too old for scheduled tasks; restart it" if text == "Not Found" else text) from None

    @staticmethod
    def _path(ident: Any, end: str = "") -> str:
        if type(ident) is not int or ident < 1:
            raise ValueError("which task?")
        return f"/api/tasks/{ident}{end}"

    @staticmethod
    def _row(task: dict) -> dict:
        return {**{k: task.get(k) for k in FIELDS}, "log": [{k: run.get(k) for k in RUN} for run in task.get("log") or []]}

    def get(self) -> dict:
        try:
            data = self._ask("GET", "/api/tasks")
        except ValueError as exc:
            return {"available": False, "error": str(exc), "on": False, "tasks": []}
        return {"available": True, "error": "", "on": data.get("enabled") is True, "tasks": [self._row(t) for t in data.get("tasks") or []]}

    def switch(self, on: Any) -> dict:
        if type(on) is not bool:
            raise ValueError("on is yes or no")
        return {"on": self._ask("PUT", "/api/tasks/enabled", {"enabled": on}).get("enabled") is True}

    def save(self, ident: Any, task: Any) -> dict:
        if not isinstance(task, dict) or not task:
            raise ValueError("a task is needed")
        if unknown := set(task) - set(EDITABLE):
            raise ValueError(f"unknown: {', '.join(sorted(map(str, unknown)))}")
        if ident is None:
            return {"task": self._row(self._ask("POST", "/api/tasks", task)["task"])}
        return {"task": self._row(self._ask("PUT", self._path(ident), {k: v for k, v in task.items() if k != "kind"})["task"])}

    def change(self, ident: Any, data: dict) -> dict:
        change = {k: data[k] for k in ("enabled", "approved") if k in data}
        if not change or not all(type(v) is bool for v in change.values()):
            raise ValueError("enabled and approved are yes or no")
        return {"task": self._row(self._ask("PUT", self._path(ident), change)["task"])}

    def run(self, ident: Any) -> dict:
        answer = self._ask("POST", self._path(ident, "/run"))
        return {"status": answer.get("status"), "summary": answer.get("summary")}

    def delete(self, ident: Any) -> dict:
        self._ask("DELETE", self._path(ident))
        return {"deleted": True}


def dispatch_tasks(tasks: TaskList, kind: str, data: dict) -> dict:
    if kind == "tasks_get":
        return tasks.get()
    if kind == "tasks_on":
        return tasks.switch(data.get("on"))
    if kind == "tasks_save":
        return tasks.save(data.get("id"), data.get("task"))
    if kind == "tasks_change":
        return tasks.change(data.get("id"), data)
    if kind == "tasks_run":
        return tasks.run(data.get("id"))
    raise KeyError(kind)
