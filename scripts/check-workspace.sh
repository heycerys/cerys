#!/usr/bin/env bash
# Stage B gate (ADR-0019): the shared module registry, the tmux workspace
# backend and Cerys's module.* tools.  Hermetic: a private tmux server in a
# throwaway TMUX_TMPDIR, synthetic surfaces, no modules and no network.
set -euo pipefail
cd "$(dirname "$0")/.."

PY=${CERYS_TEST_PYTHON:-$HOME/.local/share/cerys/desk-venv/bin/python}
[ -x "$PY" ] || PY=python3
# Her workspace-tool tests.
CERYS_DIR=${CERYS_APP_DESK_DIR:-$PWD/assistant/desk}
CERYS_TESTS=()
[ -f "$CERYS_DIR/tests/test_workspace_tools.py" ] && CERYS_TESTS=("$CERYS_DIR/tests/test_workspace_tools.py")
if [ ! -x "$PY" ]; then
  PY=$(command -v python3 || true)
fi
if [ -z "$PY" ]; then
  echo "workspace-gate: no python3 found" >&2
  exit 1
fi

WORK=$(mktemp -d "${TMPDIR:-/tmp}/cerys-workspace.XXXXXX")
SERVER="cerys-check-$$"
export TMUX_TMPDIR="$WORK/tmux"
mkdir -p "$TMUX_TMPDIR"
chmod 700 "$TMUX_TMPDIR"

cleanup() {
  tmux -L "$SERVER" kill-server 2>/dev/null || true
  rm -rf "$WORK"
}
trap cleanup EXIT

echo "== registry + workspace unit =="
"$PY" -m pytest -q shared/workspace/tests "${CERYS_TESTS[@]}"

if ! command -v tmux >/dev/null 2>&1; then
  echo "== tmux backend =="
  echo "skipped: tmux is not installed"
  exit 0
fi

echo "== tmux backend (real server, synthetic surfaces) =="
export CERYS_APP_TMUX_SERVER="$SERVER"
"$PY" - <<'PY'
import os
from pathlib import Path
from time import sleep

from shared.surfaces import Surface
from shared.workspace import TmuxWorkspace

def fake(name):
    return Surface(id=name, label=name.title(), detail="gate",
                   cmd=("/bin/sh", "-c", "sleep 30"), cwd=Path("/tmp"),
                   ready=True, hint="")

def dying(name):
    return Surface(id=name, label=name.title(), detail="gate",
                   cmd=("/bin/sh", "-c", "exit 7"), cwd=Path("/tmp"),
                   ready=True, hint="")

ws = TmuxWorkspace()
ws.ensure([fake("one"), dying("dead"), fake("two")])
names = [window["name"] for window in ws.windows()]
assert names == ["one", "dead", "two"], names

status_left = ws._text("show-options", "-g", "status-left")
assert "cerys" in status_left, status_left
base = ws._text("show-options", "-g", "base-index")
assert base.endswith("1"), base
remain = ws._text("show-options", "-g", "remain-on-exit")
assert remain.endswith("on"), remain

dead = []
for _ in range(40):
    dead = [w for w in ws.windows() if w["dead"]]
    if dead:
        break
    sleep(0.1)
assert [w["name"] for w in dead] == ["dead"], dead
ws.respawn(fake("dead"))
for _ in range(40):
    if not any(w["dead"] for w in ws.windows()):
        break
    sleep(0.1)
assert not any(w["dead"] for w in ws.windows()), ws.windows()

ws.focus("two")
active = [w["name"] for w in ws.windows() if w["active"]]
assert active == ["two"], active

view = ws.grouped_session("two")
assert view == f"{ws.session}-view-two", view
sessions = ws._text("list-sessions", "-F", "#{session_name}").splitlines()
assert view in sessions, sessions

status = ws.status()
assert status["running"] and status["attached"] == 0, status

socket = ws.socket_path()
assert socket is not None, "no socket path"
mode = socket.parent.stat().st_mode & 0o777
assert mode == 0o700, oct(mode)

ws.stop()
assert not ws.has_session(), "workspace did not stop"
print("tmux backend: ok")
PY
