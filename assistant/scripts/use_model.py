#!/usr/bin/env python3
"""Her model: list the Strata models she can run, and switch the one brain to another (docs/ENGINE.md). One brain, one model: a switch here switches her everywhere (the phone, the app, the REPL). The REPL's and the
Cockpit's /model run this.

    .venv/bin/python scripts/use_model.py                  # list
    .venv/bin/python scripts/use_model.py <number|name>    # switch: pin it if needed, write engine.json, restart her engine
    .venv/bin/python scripts/use_model.py --default        # back to [model] name in config/settings.toml
    .venv/bin/python scripts/use_model.py --undo           # back to the model before the last switch
    .venv/bin/python scripts/use_model.py --all            # every model the Terminal has, to pick one for a slot
    .venv/bin/python scripts/use_model.py --set-slot 2 <name> [--activate]     # another model for slot 2
    .venv/bin/python scripts/use_model.py --clear-slot 2                       # nothing in slot 2
    .venv/bin/python scripts/use_model.py --slots          # the slots and every model (--json: what the app's page shows)
The list (and its numbers) is exactly her slots, in order: "model 1", "model 2". They are chosen in the app's Settings.
Changing a slot leaves her engine alone, unless it is the slot of the model she runs; that takes --activate.
    add --json for the desk: progress goes to stderr, one JSON result to stdout

How it works and where the models come from: scripts/engine_models.py. Nothing secret is printed.
"""
import argparse
import json
import signal
import sys

import engine_models as em
import model_files


def _gib(n: int) -> str:
    return f"{n / 2**30:.0f} GB" if n else "?"


def show_all(entries: list[dict]) -> None:
    print("Every model the Strata Terminal has (names for --set-slot):")
    for en in entries:
        tags = [en["title"], _gib(en["size_bytes"]), en["status"]]
        print(f"  {'*' if en['current'] else '-'} {en['name']}  ({', '.join(tags)})")
        if en["note"]:
            print(f"        {en['note']}")


def show(entries: list[dict]) -> None:
    print("Her model. One brain, one model: a switch here switches the phone and the app too.")
    for i, en in enumerate(entries, 1):
        if en["status"] == "not_set_up":
            continue
        mark = "*" if en["current"] else " "
        tags = [en["title"], "leaves this computer: " + en["where"] if en.get("remote") else _gib(en["size_bytes"])]
        if en["default"]:
            tags.append("default")
        if en["status"] != "ready":
            tags.append(en["status"])
        print(f" {i:>2} {mark} {en['name']}  ({', '.join(tags)})" if en["name"] else f" {i:>2}   (empty)")
        if en["note"]:
            print(f"        {en['note']}")
    later = [(i, en) for i, en in enumerate(entries, 1) if en["status"] == "not_set_up"]
    if later:
        print("Downloaded in the Strata Terminal, not set up yet (run it once there):")
        for i, en in later:
            print(f" {i:>2}   {en['name']}  ({_gib(en['size_bytes'])})")


def _stopped(*_a) -> None:
    """Asked to stop (the brain or the app is closing): leave through switch()'s own way back, never half-way."""
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise SystemExit(143)


def main() -> int:
    signal.signal(signal.SIGTERM, _stopped)
    ap = argparse.ArgumentParser(description="List her models, or switch the one brain to another.")
    ap.add_argument("model", nargs="?", help="number (as listed) or name of the model to switch to")
    ap.add_argument("--default", action="store_true", help="switch back to [model] name in config/settings.toml")
    ap.add_argument("--undo", action="store_true", help="switch back to the model before the last switch")
    ap.add_argument("--json", action="store_true", help="machine-readable output (the desk's /model)")
    ap.add_argument("--no-restart", action="store_true", help="write engine.json but leave her engine running")
    ap.add_argument("--all", action="store_true", help="list every model the Terminal has, not only the slots")
    ap.add_argument("--slots", action="store_true", help="list the slots and every model")
    ap.add_argument("--set-slot", nargs=2, metavar=("N", "NAME"), help="put a model in a slot")
    ap.add_argument("--clear-slot", type=int, metavar="N", help="empty a slot")
    ap.add_argument("--retry", metavar="NAME", help="let a model that didn't work be tried again")
    ap.add_argument("--places", action="store_true", help="the files and folders searched for models, besides Strata and Ollama")
    ap.add_argument("--add-place", metavar="PATH", help="search a folder, or list one .gguf file")
    ap.add_argument("--remove-place", metavar="PATH")
    ap.add_argument("--agreed", action="store_true",
                    help="the owner agreed that a model which runs somewhere else gets their conversation")
    ap.add_argument("--activate", action="store_true", help="with --set-slot: switch her too if she runs that slot")
    a = ap.parse_args()
    say = (lambda msg: print(msg, file=sys.stderr, flush=True)) if a.json else print
    try:
        e = em.load_settings()
        if a.set_slot or a.clear_slot is not None:
            n, name = a.set_slot or (a.clear_slot, None)
            if not str(n).isdigit():
                raise em.ModelError(f"there are {em.SLOTS} slots")
            result = em.set_slot(e, int(n), name, activate=a.activate, say=say, agreed=a.agreed)
            print(json.dumps({"ok": True, **result}) if a.json else f"Slot {n}: {name or 'empty'}")
            return 0
        if a.places or a.add_place or a.remove_place:
            rows = model_files.add_place(a.add_place) if a.add_place else \
                model_files.remove_place(a.remove_place) if a.remove_place else model_files.places()
            print(json.dumps({"ok": True, "places": rows}) if a.json else "\n".join(rows) or "none")
            return 0
        if a.retry:
            if (em.load_trials().get(a.retry) or {}).get("ok") is not False:
                raise em.ModelError("that model isn't marked as not working")
            em.save_trial(a.retry, None)
            print(json.dumps({"ok": True, "model": a.retry}) if a.json else f"{a.retry} can be tried again")
            return 0
        if a.slots:
            slots, models = em.catalog(e) if e["slots"] else [], model_files.everything(e)
            if a.json:
                print(json.dumps({"ok": True, "current": em.current_model(), "default": e["default_model"],
                                  "previous": em.previous_model(), "slots": slots, "models": models,
                                  "places": model_files.places()}))
            else:
                show(slots)
                show_all(models)
            return 0
        target = a.model
        if a.default:
            target = e["default_model"]
        elif a.undo:
            target = em.previous_model()
            if not target:
                raise em.ModelError("there is no earlier model to go back to")
        if not target:
            entries = em.catalog(e, all_models=a.all)
            if a.all and not a.json:
                show_all(entries)
                return 0
            if a.json:
                print(json.dumps({"ok": True, "current": em.current_model(), "default": e["default_model"],
                                  "models": entries}))
            else:
                show(entries)
            return 0
        result = em.switch(e, target, say=say, restart=not a.no_restart, agreed=a.agreed)
    except em.ModelError as err:
        ask = isinstance(err, em.NeedsConsent)
        if a.json:
            print(json.dumps({"ok": False, "error": str(err), "consent": str(err) if ask else ""}))
        else:
            print(f"can't switch: {err}" + (" Add --agreed if that is all right." if ask else ""), file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps({"ok": True, **result}))
    elif result["changed"]:
        print(f"Cerys now runs {result['model']} everywhere (was {result['previous'] or 'not set'}). "
              "The model loads on her first answer.")
    else:
        print(f"Cerys already runs {result['model']}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
