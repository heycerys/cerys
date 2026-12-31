#!/usr/bin/env bash
# Checks: crypto primitives + key lifecycle + CLI smoke.
set -euo pipefail
cd "$(dirname "$0")/.."

PY=${PYTHON:-}
if [ -z "$PY" ]; then
  if [ -x "$HOME/.local/share/cerys/desk-venv/bin/python" ]; then
    PY="$HOME/.local/share/cerys/desk-venv/bin/python"
  else
    PY=python3
  fi
fi

echo "== state crypto: unit =="
"$PY" -m unittest apps.cockpit.tests.test_state_crypto -v

echo "== state crypto: stores through a lock and a login =="
"$PY" -m unittest apps.cockpit.tests.test_state_login

echo "== state crypto: CLI lifecycle =="
WORK=$(mktemp -d "${TMPDIR:-/tmp}/cerys-desktop-state.XXXXXX")
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT
ROOT="$WORK/cerys-desktop"
PASSWORD="correct horse battery"

printf '%s\n%s\n' "$PASSWORD" "$PASSWORD" | \
  ./bin/cerys-desktop state --root "$ROOT" init >/dev/null 2>>"$WORK/state.log"
[ -f "$ROOT/keys/state.key" ]
[ "$(stat -c '%a' "$ROOT/keys/state.key")" = "600" ]
[ "$(stat -c '%a' "$ROOT/keys")" = "700" ]
printf '%s\n' "$PASSWORD" | \
  ./bin/cerys-desktop state --root "$ROOT" unlock >/dev/null 2>>"$WORK/state.log"
[ -f "$ROOT/state.key" ]
[ "$(stat -c '%a' "$ROOT/state.key")" = "600" ]
./bin/cerys-desktop state --root "$ROOT" status --json | "$PY" -c '
import json, sys
data = json.load(sys.stdin)
assert data["schema"] == 1
assert data["keyfile_present"] is True
assert data["unlocked"] is True
'
printf '%s' '{"private": true}' > "$WORK/note.json"
./bin/cerys-desktop state --root "$ROOT" encrypt "$WORK/note.json" >/dev/null
[ -f "$WORK/note.json.enc" ]
[ -f "$WORK/note.json" ]
if grep -q 'private' "$WORK/note.json.enc"; then
  echo "state: encrypted file leaked plaintext" >&2
  exit 1
fi
./bin/cerys-desktop state --root "$ROOT" decrypt "$WORK/note.json.enc" >/dev/null
cmp "$WORK/note.json" "$WORK/note.json.enc.plain"

echo "== state crypto: peer mailbox migration =="
export CERYS_APP_PEER_DIR="$WORK/peers"
"$PY" - <<'PY'
from shared.peers import PeerMailbox
box = PeerMailbox()
box.send("tester", "cerys", "note", "legacy mailbox message")
PY
./bin/cerys-desktop state --root "$ROOT" migrate-mailbox >/dev/null
[ -n "$(find "$WORK/peers/inbox" -name '*.json' -print -quit)" ]
./bin/cerys-desktop state --root "$ROOT" migrate-mailbox --apply >/dev/null
[ -n "$(find "$WORK/peers/inbox" -name '*.enc' -print -quit)" ]
[ -n "$(find "$WORK/peers/inbox" -name '*.rollback.sealed' -print -quit)" ]
[ -z "$(find "$WORK/peers/inbox" -name '*.plaintext.bak' -print -quit)" ]
if grep -Rq 'legacy mailbox message' "$WORK/peers/inbox" --include='*.enc' --include='*.rollback.sealed'; then
  echo "state: mailbox ciphertext leaked plaintext" >&2
  exit 1
fi
printf '%s\n' "$PASSWORD" | ./bin/cerys-desktop state --root "$ROOT" unlock >/dev/null 2>>"$WORK/state.log"
./bin/cerys-desktop state --root "$ROOT" migrate-mailbox --rollback >/dev/null
[ -z "$(find "$WORK/peers/inbox" -name '*.enc' -print -quit)" ]
[ -n "$(find "$WORK/peers/inbox" -name '*.json' -print -quit)" ]
unset CERYS_APP_PEER_DIR

./bin/cerys-desktop state --root "$ROOT" lock >/dev/null
[ ! -e "$ROOT/state.key" ]
./bin/cerys-desktop state --root "$ROOT" status --json | "$PY" -c '
import json, sys
data = json.load(sys.stdin)
assert data["keyfile_present"] is True
assert data["unlocked"] is False
'
echo "state crypto: OK"
