#!/usr/bin/env bash
# Cockpit gateway scaffold gate (ADR-0020): hermetic, loopback only, no daemon.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD

WORK=$(mktemp -d "${TMPDIR:-/tmp}/cerys-cockpit.XXXXXX")
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT

export XDG_STATE_HOME="$WORK/state"
export XDG_RUNTIME_DIR="$WORK/run"
mkdir -p "$XDG_RUNTIME_DIR"
chmod 700 "$XDG_RUNTIME_DIR"

PY=${PYTHON:-}
if [ -z "$PY" ]; then
  # The desktop sidecar runs under the Cerys venv; use the same interpreter so
  # optional imports (PyYAML and friends) match the shipped runtime.
  if [ -x "$HOME/.local/share/cerys/desk-venv/bin/python" ]; then
    PY="$HOME/.local/share/cerys/desk-venv/bin/python"
  else
    PY=python3
  fi
fi

echo "== cockpit gateway =="
"$PY" -m unittest discover -s apps/cockpit/tests -t . -v

for tests in addons/*/tests; do
  [ -d "$tests" ] || continue
  echo "== $tests =="
  "$PY" -m unittest discover -s "$tests" -t . -v
done

echo "== cockpit gateway: no plaintext password in the tree =="
if grep -Rq "correct horse battery" "$WORK" 2>/dev/null; then
  echo "cockpit: a test password leaked into the state tree" >&2
  exit 1
fi

echo "cockpit: OK"
