"""Shared test setup: nothing in the test run may talk to the running brain.

Every desk process reports the kind of thing she is doing to the brain (brain_link.ActivityReporter, for Cerys Desktop's Brain
visualizer). The tests drive the real rail, so reporting is off before anything imports cerys.
"""
import os
import tempfile
from pathlib import Path

os.environ["CERYS_ACTIVITY"] = "0"
# Never the owner's own memory, settings or voice. test_memory.py deletes the memory file before each test, and without this it was the real
# one (a run without CERYS_USER_MEMORY deleted it). So a place in their folders isn't taken from outside either.
_own = tempfile.mkdtemp(prefix="cerys-test-own-")
for _name, _file in (("CERYS_USER_MEMORY", "mem.md"), ("CERYS_DESK_CONFIG_DIR", "cfg"), ("CERYS_VOICE_FILE", "voice.json")):
    _given = os.environ.get(_name, "")
    if not _given or any(Path(_given).expanduser().resolve().is_relative_to(Path.home() / _real) for _real in
                         (".local/share/cerys", ".config/cerys", "cerys")):
        os.environ[_name] = os.path.join(_own, _file)
# never Cerys Desktop's real state: its encryption key, Planner, mailbox or egress ledger
os.environ["XDG_STATE_HOME"] = tempfile.mkdtemp(prefix="cerys-test-state-")
# never her real engine.json (its model name and context window): a path that doesn't exist unless a test writes it
os.environ.setdefault("CERYS_ENGINE_CONFIG", os.path.join(tempfile.mkdtemp(prefix="cerys-test-engine-"),
                                                                "engine.json"))
# nor the owner's slots, API models and their keys
for _name in ("CERYS_ENGINE_URL", "CERYS_BRAIN_URL"):       # set on the laptop: a test must never reach the real engine or brain
    os.environ.pop(_name, None)
os.environ["CERYS_CONFIG_DIR"] = tempfile.mkdtemp(prefix="cerys-test-cerys-")
os.environ["CERYS_BRAIN_URL"] = "http://127.0.0.1:9"      # a closed port: a stray request fails at once
os.environ.setdefault("CERYS_CACHE_DIR", os.path.join(tempfile.mkdtemp(prefix="cerys-test-cache-"),
                                                      "cache"))
os.environ["CERYS_NO_ECHO_CANCEL"] = "1"            # never PipeWire's real echo canceller (it opens the mic)
