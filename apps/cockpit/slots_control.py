"""Cerys's models, for the Settings page, Home and the Model tab's dropdown.

  slots_get                              the slots, every model on this computer and what can run it, what she runs, and a switch in progress
  slots_use {name, on?}                  one click: a model that Strata has set up, or that Ollama or llama.cpp can run. The first
                                         time it is tested, then she uses it everywhere. ``on``: which of them, when both can
  slots_forget {name}                    take such a model off her list again; the model itself stays
  slots_set {slot, name, activate?}      another model for a slot; ``activate`` allows the switch this is for the active one
  slots_clear {slot}                     nothing in a slot
  slots_activate {slot}                  make a slot active: she switches, everywhere
  slots_undo                             back to the model before the last switch
  slots_retry {name}                     let a model that didn't work on its first switch be tried again
  slots_place_add {path}, slots_place_remove {path}    the owner's own model folders and files
  slots_plan {name}                      what setting up a new model would do and need; changes nothing
  slots_setup {name, label?, download?}  Strata's own setup for it; it asks (``needs_download``) before any download
  slots_setup_cancel                     stop it; it removes what it had made
  slots_api_models {address, key}        the model names an OpenAI-compatible address offers
  slots_api_add {title, address, key, model, context?, on_this_computer?}    test a model with fixed questions, then add it
  slots_api_key {name, key}, slots_api_remove {name, confirm}

An API model can run on another company's computers. Making one active answers ``needs_consent`` with what would leave this
computer, every time, until the command says ``agreed``. Keys only ever go in: no answer, event or error holds one. The rules
themselves are Cerys's (assistant/scripts/api_models.py).

There is one switch, Cerys's own (assistant/scripts/use_model.py through her desk's llm.py). This only asks for it,
in the background and one at a time, and says how it goes in ``model_switch`` events. While it runs it takes the place
of a turn, so a message sent meanwhile waits in the queue. Setup reports in ``model_setup`` events and doesn't hold her up:
it pauses while she answers. ``model_control.py`` stays a reader.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any, Callable

SLOTS = 3
MAX_LINE = 300


class NeedsConsent(ValueError):
    """The model runs somewhere else: the text is what the owner has to agree to."""


class DeskLink:
    """Cerys's desk, the same module /model uses. Imported late: her folder is on sys.path once her session is."""

    @staticmethod
    def _llm():
        try:
            import llm
        except ImportError:
            raise ValueError("Cerys isn't available here") from None
        if not hasattr(llm, "her_slots"):
            raise ValueError("this Cerys is too old for model slots")
        return llm

    def _call(self, name: str, *args, **kwargs) -> dict:
        llm = self._llm()
        try:
            return getattr(llm, name)(*args, **kwargs)
        except llm.ModelSwitchError as exc:
            raise (NeedsConsent if getattr(exc, "consent", "") else ValueError)(str(exc)) from None

    def slots(self) -> dict:
        return self._call("her_slots")

    def set_slot(self, number: int, name: str | None, *, activate: bool, on_line: Callable[[str], None],
                 agreed: bool = False) -> dict:
        return self._call("set_slot", number, name, activate=activate, agreed=agreed, on_line=on_line)

    def switch(self, target: str | None, *, undo: bool, on_line: Callable[[str], None], agreed: bool = False, on: str = "") -> dict:
        return self._call("switch_model", target, undo=undo, agreed=agreed, on_line=on_line, **({"on": on} if on else {}))

    def forget(self, name: str) -> dict:
        return self._call("forget_model", name)

    def api(self, what: str, *args, **kwargs) -> Any:
        """One of api_models.py's own functions; its errors are safe to show."""
        module = self._llm().api_models
        try:
            return getattr(module, what)(*args, **kwargs)
        except module.ApiError as exc:
            raise ValueError(str(exc)) from None

    def places(self, *, add: str | None = None, remove: str | None = None) -> dict:
        return self._call("model_places", add, remove)

    def retry(self, name: str) -> dict:
        return self._call("retry_model", name)

    def plan(self, name: str) -> dict:
        return self._call("plan_setup", name)

    def setup(self, name: str, label: str, *, download: bool, on_line, on_start) -> dict:
        return self._call("setup_model", name, label, download=download, on_line=on_line,
                          on_start=lambda proc: on_start(proc.terminate))


DEMO_LIGHT = ("This computer reads slowly: her first answer in a conversation takes about 17 minutes. In light mode it takes about a minute. She then has "
              "ten tools instead of all of them: web search and pages, reminders, memory, reading and writing files, and commands.")


class DemoLink:
    """Made-up models for ``--demo`` and the browser test. Nothing is switched."""

    PAUSE = 0.4

    def __init__(self) -> None:
        gib = 2 ** 30
        self.models = [
            {"name": "demo-small", "title": "Demo Small", "status": "ready", "size_bytes": 20 * gib, "note": ""},
            {"name": "demo-large", "title": "Demo Large", "status": "ready", "size_bytes": 66 * gib, "note": ""},
            {"name": "demo-coder", "title": "Demo Coder", "status": "ready", "size_bytes": 55 * gib, "note": ""},
            {"name": "demo-spare", "title": "Demo Spare", "status": "ready", "size_bytes": 30 * gib, "note": ""},
            {"name": "demo-broken", "title": "Demo Broken", "status": "ready", "size_bytes": 9 * gib, "note": ""},
            {"name": "demo-newer", "title": "Demo Newer", "status": "ready", "size_bytes": 17 * gib, "note": "", "strata": "0.1.96", "tested": False,
             "first": "The first time, it is tested with a few fixed questions."},
            {"name": "demo-gone", "title": "Demo Gone", "status": "missing", "size_bytes": 0, "note": "Its files are gone."},
            {"name": "file-new", "title": "Demo New", "status": "not_set_up", "size_bytes": 21 * gib, "where": "your folders",
             "note": "Strata should run this. It has to be set up once."},
            {"name": "file-other", "title": "Demo Other Kind", "status": "can_use", "size_bytes": 9 * gib, "where": "Ollama", "kind": "found",
             "note": "Fits on the graphics card.", "best": "ollama", "best_why": "Ollama has it already.", "fit": {"word": "card", "window": 65536},
             "runs_on": [{"runner": "ollama", "title": "Ollama", "ok": True}, {"runner": "llamacpp", "title": "llama.cpp", "ok": True}]},
            {"name": "file-huge", "title": "Demo Too Big", "status": "too_big", "size_bytes": 190 * gib, "where": "your folders", "kind": "found",
             "note": "Too big for this computer.", "fit": {"word": "too_big", "window": 32768}, "runs_on": [{"runner": "llamacpp", "title": "llama.cpp", "ok": True}]},
        ]
        self.start = {"chosen": True, "offer": None, "hint": ""}
        if os.environ.get("CERYS_APP_DEMO_FIRST_START") == "1":        # what somebody without a model sees
            offered = next(m for m in self.models if m["status"] == "can_use")
            self.start = {"chosen": False, "offer": offered, "hint": ""}
        self.own: list[str] = []
        self.apis: dict[str, dict] = {}
        self.names: list[str | None] = ["demo-small", "demo-large", "demo-coder"]
        self.current, self.previous = "demo-large", None

    def _entry(self, name: str | None) -> dict:
        found = next((m for m in self.models if m["name"] == name), None)
        if found is None:
            return {"name": "", "title": "Empty", "status": "empty", "size_bytes": 0, "note": "", "current": False, "kind": ""}
        return {"kind": "strata", **found, "current": name == self.current}

    def slots(self) -> dict:
        return {"start": self.start, "places": self.own, "current": self.current, "previous": self.previous, "slots": [self._entry(n) for n in self.names],
                "models": [self._entry(m["name"]) for m in self.models]}

    def set_slot(self, number, name, *, activate, on_line, agreed=False) -> dict:
        if name is not None and self.names[number - 1] == self.current and name != self.current:
            self.switch(name, undo=False, on_line=on_line, agreed=agreed)
        self.names[number - 1] = name
        return {"changed": True}

    def api(self, what, *args, **kwargs):
        if what == "available":
            if args[1] != "demo-key":
                raise ValueError("it refused the key")
            return ["demo-big", "demo-mini"]
        if what == "models":
            return list(self.apis.values())
        if what == "key_set":
            return True
        if what == "remote":
            return True
        if what == "host_of":
            return "api.example.com"
        if what == "consent":
            return f"{args[0]['title']} runs at api.example.com, not on this computer."
        if what == "test":
            return {"tools": True, "pictures": False, "usage": True}
        if what == "add":
            entry = {"id": "api-demo", "title": args[0], "model": args[2], "context": 65536, **self.api("test")}
            self.apis[entry["id"]] = entry
            self.models.append({"name": entry["id"], "title": entry["title"], "status": "ready", "size_bytes": 0, "note": "",
                                "kind": "api", "remote": True, "where": "api.example.com"})
            return entry
        if what == "remove":
            self.apis.pop(args[0], None)
            self.models = [m for m in self.models if m["name"] != args[0]]
            self.current = "demo-large" if self.current == args[0] else self.current
        return None

    def forget(self, name) -> dict:
        self.models = [m for m in self.models if m["name"] != name]
        self.names = [None if n == name else n for n in self.names]
        return {"model": name}

    def switch(self, target, *, undo, on_line, agreed=False, on="") -> dict:
        target = self.previous if undo else target
        if found := next((m for m in self.models if m["name"] == target and m["status"] == "can_use"), None):
            on_line("testing it with Ollama: does it answer, does it use tools")
            time.sleep(self.PAUSE)
            runner = on or found["best"]
            found.update(name="api-ollama-demo", status="ready", kind="api", runner=runner, where={"ollama": "Ollama", "llamacpp": "llama.cpp"}[runner], tools="yes", note="")
            target, self.start = found["name"], {"chosen": True, "offer": None, "hint": ""}
        if first := next((m for m in self.models if m["name"] == target and m.get("first")), None):
            on_line("first use: loading it for a short test")
            time.sleep(self.PAUSE)
            first.update(tested=True, first="")
        if any(m["name"] == target and m.get("remote") for m in self.models) and not agreed:
            raise NeedsConsent("not agreed")
        on_line("restarting her engine")
        time.sleep(self.PAUSE)
        if target == "demo-broken":
            raise ValueError(f"her engine didn't answer; she is back on {self.current}")
        self.previous, self.current = self.current, target
        slow = os.environ.get("CERYS_APP_DEMO_SLOW") == "1" and target == "api-ollama-demo"        # a computer without a graphics card
        return {"changed": True, "model": target, "title": self._entry(target)["title"], "light": {"text": DEMO_LIGHT} if slow else None}

    def places(self, *, add=None, remove=None) -> dict:
        self.own = [*self.own, add] if add else [p for p in self.own if p != remove]
        return {"places": self.own}

    def retry(self, name) -> dict:
        return {"model": name}

    def plan(self, name) -> dict:
        model = next(m for m in self.models if m["name"] == name)
        return {"model": {"name": name, "title": model["title"], "size_bytes": model["size_bytes"]}, "label": model["title"],
                "blocked": "", "notes": ["Strata hasn't tested exactly these files."], "runs_as": "Demo 35B Q4", "context": 131072,
                "kv": "int8", "pictures": False, "need_bytes": 31 * 2 ** 30, "free_bytes": 137 * 2 ** 30}

    def setup(self, name, label, *, download, on_line, on_start) -> dict:
        stopped = threading.Event()
        on_start(stopped.set)
        on_line("step 1: checking the files")
        if stopped.wait(self.PAUSE * 2):
            raise ValueError("setup was cancelled")
        if not download:
            return {"done": False, "needs_download": True, "why": "could not download the draft layer",
                    "files": [{"name": "draft.gguf", "size_bytes": 2 * 2 ** 30, "source": "example.org"}]}
        model = next(m for m in self.models if m["name"] == name)
        model.update(name="demo-new", title=label, status="ready", note="")
        model.update(strata="0.1.96", tested=False, first="The first time, it is tested with a few fixed questions.")
        return {"done": True, "model": "demo-new", "title": label, "warnings": []}


class ModelSlots:
    def __init__(self, host: Any, hub: Any, *, link: Any = None, demo: bool = False):
        self.host, self.hub = host, hub
        self.link = link or (DemoLink() if demo else DeskLink())
        self._lock = threading.Lock()
        self._job: dict = {"running": False, "slot": None, "name": "", "line": "", "error": "", "light": None}
        self._setup: dict = {"running": False, "name": "", "title": "", "line": "", "error": "", "result": None}
        self._stop: Callable[[], None] | None = None
        self._cancelled = False

    # -- reading -----------------------------------------------------------
    def get(self) -> dict:
        with self._lock:
            job, setup = dict(self._job), dict(self._setup)
        try:
            data = self.link.slots()
        except ValueError as exc:
            return {"available": False, "error": str(exc), "slots": [], "models": [], "places": [], "apis": [], "job": job, "setup": setup,
                    "start": {"chosen": True, "offer": None, "hint": ""}}
        slots = [self._row(entry, number=i) for i, entry in enumerate((data.get("slots") or [])[:SLOTS], 1)]
        slots += [{"number": n, "name": "", "title": "Empty", "status": "empty", "size_bytes": 0, "note": "",
                   "kind": "", "active": False} for n in range(len(slots) + 1, SLOTS + 1)]
        holds = {row["name"]: row["number"] for row in slots if row["name"]}
        models = [{**self._row(entry), "slot": holds.get(entry.get("name"))} for entry in data.get("models") or []]
        current = str(data.get("current") or "")
        start = data.get("start") if isinstance(data.get("start"), dict) else {}
        title = next((m["title"] for m in models if m["name"] == current), current)
        return {"available": True, "error": "", "slots": slots, "models": models, "current": current,
                "current_title": title, "active": next((s["number"] for s in slots if s["active"]), None),
                "previous": str(data.get("previous") or ""), "places": list(data.get("places") or []), "apis": self._apis(), "job": job,
                "setup": setup, "start": {"chosen": start.get("chosen") is not False, "offer": start.get("offer"), "hint": str(start.get("hint") or "")}}

    @staticmethod
    def _row(entry: dict, number: int | None = None) -> dict:
        row = {"name": str(entry.get("name") or ""), "title": str(entry.get("title") or entry.get("name") or ""),
               "status": str(entry.get("status") or "unusable"), "size_bytes": int(entry.get("size_bytes") or 0),
               "note": str(entry.get("note") or ""), "kind": str(entry.get("kind") or "strata" if entry.get("name") else ""),
               "active": entry.get("current") is True, "where": str(entry.get("where") or ""),
               "remote": entry.get("remote") is True, "runner": str(entry.get("runner") or ""), "tools": str(entry.get("tools") or ""),
               # a model Strata has set up: with which version, whether she has used it, and what the first use does besides switching
               "strata": str(entry.get("strata") or ""), "tested": entry.get("tested") is True, "first": str(entry.get("first") or ""),
               "setup": str(entry.get("setup") or "") if entry.get("status") != "not_set_up" else str(entry.get("setup") or entry.get("name") or "")}
        if number is None:                         # which programs here can run it, the best of them and why, and whether it fits
            fit = entry.get("fit") if isinstance(entry.get("fit"), dict) else {}
            row.update(best=str(entry.get("best") or ""), best_why=str(entry.get("best_why") or ""), fit=str(fit.get("word") or ""), window=int(fit.get("window") or 0),
                       runs_on=[{"runner": str(r.get("runner") or ""), "title": str(r.get("title") or ""), "ok": r.get("ok") is True}
                                for r in entry.get("runs_on") or [] if isinstance(r, dict)])
        return row if number is None else {"number": number, **row}

    def _apis(self) -> list[dict]:
        try:
            return [{"name": m["id"], "title": m["title"], "model": m["model"], "where": self.link.api("host_of", m),
                     "remote": self.link.api("remote", m), "key_set": self.link.api("key_set", m["id"]), "context": m["context"],
                     "tools": m["tools"], "pictures": m["pictures"]} for m in self.link.api("models") if not m.get("runner")]
        except (ValueError, AttributeError):       # a Cerys without API models
            return []

    def _consent(self, model: dict, agreed: Any) -> dict | None:
        """What to ask before this model gets her conversations, or None."""
        if not model.get("remote") or agreed is True:
            return None
        entry = next((m for m in self.link.api("models") if m["id"] == model["name"]), None)
        if entry is None:
            raise ValueError("that API model isn't on the list any more")
        return {"needs_consent": self.link.api("consent", entry), "name": model["name"], "title": model["title"]}

    def _slot(self, slot: Any, slots: list[dict]) -> dict:
        if type(slot) is not int or not 1 <= slot <= SLOTS:
            raise ValueError(f"a slot is a number from 1 to {SLOTS}")
        return slots[slot - 1]

    def _read(self) -> dict:
        data = self.get()
        if not data["available"]:
            raise ValueError(data["error"])
        return data

    # -- changing ----------------------------------------------------------
    def set(self, slot: Any, name: Any, activate: Any = False, agreed: Any = False) -> dict:
        data = self._read()
        row = self._slot(slot, data["slots"])
        model = next((m for m in data["models"] if m["name"] == name), None) if isinstance(name, str) and name else None
        if model is None:
            raise ValueError("that model isn't on the list")
        if model["status"] != "ready":
            raise ValueError(model["note"] or "that model isn't ready")
        if model["slot"] not in (None, slot):
            raise ValueError(f"{model['title']} is already Model {model['slot']}")
        if row["active"] and name != row["name"]:
            if activate is not True:
                raise ValueError("she uses this slot now, so changing it switches her")
            if ask := self._consent(model, agreed):
                return ask
            self._start(slot, name, lambda say: self.link.set_slot(slot, name, activate=True, on_line=say, agreed=agreed is True))
            return self.get()
        self._idle()
        self.link.set_slot(slot, name, activate=False, on_line=lambda _line: None)
        return self._changed()

    def clear(self, slot: Any) -> dict:
        row = self._slot(slot, self._read()["slots"])
        if row["active"]:
            raise ValueError("she uses this slot now; make another one active first")
        self._idle()
        self.link.set_slot(slot, None, activate=False, on_line=lambda _line: None)
        return self._changed()

    def activate(self, slot: Any, agreed: Any = False) -> dict:
        row = self._slot(slot, self._read()["slots"])
        if row["status"] != "ready":
            raise ValueError(row["note"] or f"Model {slot} is {row['status']}")
        if not row["active"]:
            if ask := self._consent(row, agreed):
                return ask
            self._start(slot, row["name"],
                        lambda say: self.link.switch(row["name"], undo=False, on_line=say, agreed=agreed is True))
        return self.get()

    def use(self, name: Any, on: Any = "") -> dict:
        """One click on a model that Strata, Ollama or llama.cpp can run. It never runs anywhere else, so there is nothing to agree to."""
        model = next((m for m in self._read()["models"] if m["name"] == name), None) if isinstance(name, str) and name else None
        if model is None:
            raise ValueError("that model isn't on the list")
        if model["remote"] or model["status"] not in ("can_use", "ready") or model["status"] == "ready" and not (model["runner"] or model["kind"] == "strata"):
            raise ValueError(model["note"] or "that isn't possible for this model")
        if model["active"]:
            return self.get()
        if on not in ("", None) and on not in [r["runner"] for r in model["runs_on"] if r["ok"] and r["runner"] != "strata"]:
            raise ValueError("that program can't run it here")
        self._start(model["slot"], name, lambda say: self.link.switch(name, undo=False, on_line=say, **({"on": on} if on else {})))
        return self.get()

    def forget(self, name: Any) -> dict:
        model = next((m for m in self._read()["models"] if m["name"] == name and m["runner"]), None)
        if model is None:
            raise ValueError("that model isn't on the list")
        if model["active"]:
            raise ValueError("she uses it now; switch to another model first")
        self._idle()
        self.link.forget(name)
        return self._changed()

    def undo(self, agreed: Any = False) -> dict:
        data = self._read()
        if not data["previous"]:
            raise ValueError("there is no earlier model to go back to")
        model = next((m for m in data["models"] if m["name"] == data["previous"]), {})
        if ask := self._consent(model, agreed):
            return ask
        slot = next((s["number"] for s in data["slots"] if s["name"] == data["previous"]), None)
        self._start(slot, data["previous"], lambda say: self.link.switch(None, undo=True, on_line=say, agreed=agreed is True))
        return self.get()

    def _idle(self) -> None:
        with self._lock:
            self._idle_locked()

    def _idle_locked(self) -> None:
        if self._job["running"]:
            raise ValueError("she is switching models now; wait until it is done")
        if self._setup["running"]:
            raise ValueError("a model is being set up now; wait until it is done, or cancel it")
        care = getattr(self.host, "care", None)
        if care is not None:
            with care._lock:
                if care._job["running"]:
                    raise ValueError("a model job is running now; wait until it is done, or stop it")

    # -- API models ---------------------------------------------------------
    @staticmethod
    def _typed(**fields: Any) -> None:
        for what, value in fields.items():
            if not isinstance(value, str) or len(value) > 4096:
                raise ValueError(f"the {what} is missing")

    def api_models(self, address: Any, key: Any) -> dict:
        self._typed(address=address, key=key)
        return {"models": self.link.api("available", address, key)}

    def api_add(self, data: dict) -> dict:
        title, address, key, model = (data.get(k) for k in ("title", "address", "key", "model"))
        self._typed(name=title, address=address, key=key, model=model)
        here, context = data.get("on_this_computer") is True, data.get("context")
        can = self.link.api("test", address, model, key)
        entry = self.link.api("add", title or model, address, model, key, context=context, on_this_computer=here, **can)
        self._emit("changed")
        return {"added": entry["title"], **can}

    def _api(self, name: Any) -> dict:
        entry = next((m for m in self._apis() if m["name"] == name), None)
        if entry is None:
            raise ValueError("that API model isn't on the list")
        return entry

    def api_key(self, name: Any, key: Any) -> dict:
        self._typed(key=key)
        self._api(name)
        self.link.api("set_key", name, key)
        return self._changed()

    def api_remove(self, name: Any, confirm: Any) -> dict:
        entry = self._api(name)
        if confirm is not True:
            raise ValueError("removing it needs a confirmation")
        data = self._read()
        if self.host.busy() and data["current"] == name:
            raise ValueError("she is answering with it now; wait until she has finished")
        self._idle()
        self.link.api("remove", name)               # if she used it, she is on the model on this computer from here on
        row = next((s for s in data["slots"] if s["name"] == name), None)
        if row is not None:
            self.link.set_slot(row["number"], None, activate=False, on_line=lambda _line: None)
        self._refresh_session()
        return {**self._changed(), "removed": entry["title"]}

    # -- finding and setting up --------------------------------------------
    def place(self, *, add: Any = None, remove: Any = None) -> dict:
        path = add if add is not None else remove
        if not isinstance(path, str) or not path.strip() or len(path) > 4096:
            raise ValueError("a path is needed")
        self.link.places(add=add, remove=remove)
        return self._changed()

    def _model(self, name: Any, status: str) -> dict:
        model = next((m for m in self._read()["models"] if m["name"] == name), None)
        if model is None or not name:
            raise ValueError("that model isn't on the list")
        if model["status"] != status and not (status == "not_set_up" and model["setup"]):       # llama.cpp runs it, and Strata could
            raise ValueError(model["note"] or "that isn't possible for this model")
        return model

    def retry(self, name: Any) -> dict:
        self._model(name, "failed")
        self.link.retry(name)
        return self._changed()

    def plan(self, name: Any) -> dict:
        self._model(name, "not_set_up")
        return self.link.plan(name)

    def setup(self, name: Any, label: Any = "", download: Any = False) -> dict:
        model = self._model(name, "not_set_up")
        label = " ".join(label.split())[:60] if isinstance(label, str) else ""
        if self.host.busy():
            raise ValueError("she is answering now; wait until she has finished")
        with self._lock:
            self._idle_locked()
            self._stop, self._cancelled = None, False
            self._setup = {"running": True, "name": name, "title": label or model["title"], "line": "", "error": "", "result": None}

        def started(stop: Callable[[], None]) -> None:
            with self._lock:
                self._stop = stop
                late = self._cancelled                 # cancelled before there was anything to stop
            if late:
                stop()

        def say(line: str) -> None:
            with self._lock:
                self._setup["line"] = str(line).strip()[:MAX_LINE]
            self._emit_setup("working")

        def run() -> None:
            result, error = None, ""
            try:
                result = self.link.setup(name, label, download=download is True, on_line=say, on_start=started)
            except ValueError as exc:
                error = str(exc)[:600]
            except Exception as exc:                   # noqa: BLE001 - the page must never wait for ever
                error = f"setup stopped ({type(exc).__name__})"
            with self._lock:
                self._setup.update(running=False, line="", error=error, result=result)
                self._stop = None
            self._emit_setup("failed" if error else "done")

        self._emit_setup("working")
        threading.Thread(target=run, name="cockpit-model-setup", daemon=True).start()
        return self.get()

    def cancel_setup(self) -> dict:
        with self._lock:
            if not self._setup["running"]:
                raise ValueError("nothing is being set up")
            self._cancelled = True
            self._setup["line"] = "cancelling, and removing what it had made"
            stop = self._stop
        if stop is not None:
            try:
                stop()
            except OSError:
                pass
        return self.get()

    def close(self) -> None:
        """Cerys Desktop is closing: a setup must not go on with nobody to see it."""
        with self._lock:
            self._cancelled, stop = True, self._stop
        if stop is not None:
            try:
                stop()
            except OSError:
                pass

    def _emit_setup(self, state: str) -> None:
        with self._lock:
            setup = dict(self._setup)
        self.hub.publish({"type": "model_setup", "state": state, **setup})

    def _changed(self) -> dict:
        self._emit("changed")
        return self.get()

    # -- the switch, in the background --------------------------------------
    def _emit(self, state: str) -> None:
        with self._lock:
            job = dict(self._job)
        self.hub.publish({"type": "model_switch", "state": state, **job})

    def _refresh_session(self) -> None:
        if isinstance(self.link, DemoLink):
            self.host.session.far = next((m["title"] for m in self.link.models
                                          if m["name"] == self.link.current and m.get("remote")), "")
        push = getattr(self.host.session, "push_snapshot", None)
        if callable(push):
            push()

    @staticmethod
    def _light(result: Any) -> dict | None:
        """The question that comes with a model which reads slowly here (scripts/reading.py): whether to use light mode."""
        ask = result.get("light") if isinstance(result, dict) else None
        if not isinstance(ask, dict) or not ask.get("text") or not result.get("model"):
            return None
        return {"name": str(result["model"]), "title": str(result.get("title") or result["model"]), "text": str(ask["text"])[:600]}

    def light_answered(self, name: str) -> None:
        """Yes or no, it isn't asked again."""
        with self._lock:
            if not (self._job["light"] or {}).get("name") == name:
                return
            self._job["light"] = None
        self._emit("changed")

    def _start(self, slot: int | None, name: str, work: Callable[[Callable[[str], None]], dict]) -> None:
        with self._lock:
            self._idle_locked()
            self.host.hold()                       # Busy when a turn is running
            self._job = {"running": True, "slot": slot, "name": name, "line": "", "error": "", "light": None}

        def say(line: str) -> None:
            with self._lock:
                self._job["line"] = str(line).strip()[:MAX_LINE]
            self._emit("working")

        def run() -> None:
            error, light = "", None
            try:
                light = self._light(work(say))
            except ValueError as exc:
                error = str(exc)[:600]
            except Exception as exc:               # noqa: BLE001 - the page must never wait for ever
                error = f"the switch stopped ({type(exc).__name__})"
            with self._lock:
                self._job.update(running=False, line="", error=error, light=light)
            try:
                self._refresh_session()            # the Repl and the top bar show what she runs now, whatever happened
            finally:
                try:
                    self._emit("failed" if error else "done")
                finally:
                    self.host.release()

        try:
            self._emit("working")
            threading.Thread(target=run, name="cockpit-model-switch", daemon=True).start()
        except Exception:
            with self._lock:
                self._job.update(running=False, line="", error="could not start switch")
            self.host.release()
            raise


def dispatch_slots(slots: ModelSlots, kind: str, data: dict) -> dict:
    if kind == "slots_get":
        return slots.get()
    if kind == "slots_set":
        return slots.set(data.get("slot"), data.get("name"), data.get("activate"), data.get("agreed"))
    if kind == "slots_clear":
        return slots.clear(data.get("slot"))
    if kind == "slots_activate":
        return slots.activate(data.get("slot"), data.get("agreed"))
    if kind == "slots_use":
        return slots.use(data.get("name"), data.get("on"))
    if kind == "slots_forget":
        return slots.forget(data.get("name"))
    if kind == "slots_undo":
        return slots.undo(data.get("agreed"))
    if kind == "slots_api_models":
        return slots.api_models(data.get("address"), data.get("key"))
    if kind == "slots_api_add":
        return slots.api_add(data)
    if kind == "slots_api_key":
        return slots.api_key(data.get("name"), data.get("key"))
    if kind == "slots_api_remove":
        return slots.api_remove(data.get("name"), data.get("confirm"))
    if kind == "slots_retry":
        return slots.retry(data.get("name"))
    if kind == "slots_place_add":
        return slots.place(add=data.get("path"))
    if kind == "slots_place_remove":
        return slots.place(remove=data.get("path"))
    if kind == "slots_plan":
        return slots.plan(data.get("name"))
    if kind == "slots_setup":
        return slots.setup(data.get("name"), data.get("label"), data.get("download"))
    if kind == "slots_setup_cancel":
        return slots.cancel_setup()
    raise KeyError(kind)
