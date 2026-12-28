#!/usr/bin/env bash
# The demo, one command.
#
#   scripts/handoff-demo.sh [FILE]
#
# Starts a private cerysd (unless one is already running), starts the
# redaction bus adapter, and opens the editor on FILE (or a sample with fake
# secrets). In the editor:
#
#   V          select the text (or use any visual selection)
#   :handoff   Enter   -> the approval bar shows the tool, size and argv
#   y          approve exactly once
#
# The redacted text lands back in the buffer as one undo step; :w writes it.
# `:messages` shows the exact argv that was approved. The demo writes nothing
# outside the Cerys state directory and the sample under $TMPDIR.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD

WORK=$(mktemp -d "${TMPDIR:-/tmp}/cerys-demo.XXXXXX")
DAEMON=""
ADAPTER=""
cleanup() {
  if [ -n "$ADAPTER" ] && kill -0 "$ADAPTER" 2>/dev/null; then
    kill "$ADAPTER" 2>/dev/null || true
    wait "$ADAPTER" 2>/dev/null || true
  fi
  if [ -n "$DAEMON" ] && kill -0 "$DAEMON" 2>/dev/null; then
    kill "$DAEMON" 2>/dev/null || true
    wait "$DAEMON" 2>/dev/null || true
  fi
  rm -rf "$WORK"
}
trap cleanup EXIT

echo "== build =="
if [ ! -x cerys-kernel/bin/cerysd ]; then
  nim c --mm:orc --hints:off --warnings:off --path:cerys-kernel/src \
      --path:bindings/nim/cerys_contracts -o:cerys-kernel/bin/cerysd \
      cerys-kernel/src/cerysd.nim
fi
if [ ! -x apps/editor/editorcore/bin/cerys-edit ]; then
  (cd apps/editor/editorcore && nim c -d:release --hints:off --warnings:off \
      -o:bin/cerys-edit src/editorapp.nim)
fi

echo "== identity =="
if ! python3 scripts/cerys-desktop-identity.py show --json > "$WORK/id.json" 2>/dev/null; then
  python3 scripts/cerys-desktop-identity.py init --json > "$WORK/id.json"
fi
HUMAN=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["human"])' "$WORK/id.json")
PUB=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["public"])' "$WORK/id.json")
IDENTITY=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["path"])' "$WORK/id.json")
export CERYS_APP_IDENTITY="$IDENTITY"
export CERYS_APP_REPO="$ROOT"

echo "== daemon =="
if CERYS_APP_SOCKET="${CERYS_APP_SOCKET:-}" python3 -c 'import sys; sys.path.insert(0,"scripts"); import cerys_app_client as mc; mc.call(mc.default_socket(), "app.status")' 2>/dev/null; then
  echo "using the running cerysd"
  echo "note: it must know $HUMAN; otherwise restart it with --issuer $HUMAN:$PUB"
else
  SOCKET_ARG=()
  if [ -n "${CERYS_APP_SOCKET:-}" ]; then SOCKET_ARG=(--socket "$CERYS_APP_SOCKET"); fi
  cerys-kernel/bin/cerysd "${SOCKET_ARG[@]}" --issuer "$HUMAN:$PUB" > "$WORK/daemon.log" 2>&1 &
  DAEMON=$!
  ready=0
  for _ in $(seq 1 100); do
    if python3 -c 'import sys; sys.path.insert(0,"scripts"); import cerys_app_client as mc; mc.call(mc.default_socket(), "app.status")' 2>/dev/null; then
      ready=1
      break
    fi
    sleep 0.05
  done
  if [ "$ready" != 1 ]; then
    echo "cerysd did not start" >&2
    cat "$WORK/daemon.log" >&2
    exit 1
  fi
fi

echo "== redaction adapter =="
python3 -u scripts/redact-bus.py > "$WORK/adapter.log" 2>&1 &
ADAPTER=$!
sleep 0.3

FILE=${1:-}
if [ -z "$FILE" ]; then
  FILE="$WORK/selection.txt"
  printf 'db password=hunter2\napi_key = sk_live_EXAMPLE\nAuthorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghij\n' > "$FILE"   # check_private: ok (made up)
  chmod 600 "$FILE"
fi

echo
echo "The editor opens $FILE"
echo "  select text, then :handoff  and press y to approve."
echo
apps/editor/editorcore/bin/cerys-edit "$FILE"
