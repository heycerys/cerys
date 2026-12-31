#!/usr/bin/env bash
# Checks: sealed bus, audit trail, approvals, the entity graph and
# artifact metadata, plus the explicit dry-run/apply/rollback migration.
set -euo pipefail
cd "$(dirname "$0")/.."

PY=${PYTHON:-python3}
FLAGS=(--mm:orc --hints:off --warnings:off
       --path:cerys-kernel/src --path:bindings/nim/cerys_contracts)

echo "== state kernel: sealed bus unit =="
nim c -r "${FLAGS[@]}" -o:cerys-kernel/bin/t_bus_sealed cerys-kernel/tests/t_bus_sealed.nim

echo "== state kernel: sealed audit trail unit =="
nim c -r "${FLAGS[@]}" -o:cerys-kernel/bin/t_audit_sealed cerys-kernel/tests/t_audit_sealed.nim

echo "== state kernel: sealed approval unit =="
nim c -r "${FLAGS[@]}" -o:cerys-kernel/bin/t_approval_sealed cerys-kernel/tests/t_approval_sealed.nim

echo "== state kernel: sealed entity unit =="
nim c -r "${FLAGS[@]}" -o:cerys-kernel/bin/t_graph_sealed cerys-kernel/tests/t_graph_sealed.nim

echo "== state kernel: sealed artifact metadata unit =="
nim c -r "${FLAGS[@]}" -o:cerys-kernel/bin/t_artifact_sealed cerys-kernel/tests/t_artifact_sealed.nim

echo "== state kernel: build cerysd =="
nim c "${FLAGS[@]}" -o:cerys-kernel/bin/cerysd cerys-kernel/src/cerysd.nim

echo "== state kernel: CLI migration =="
WORK=$(mktemp -d "${TMPDIR:-/tmp}/cerys-desktop-state-kernel.XXXXXX")
PID=""
cleanup() {
  if [ -n "$PID" ]; then
    kill "$PID" 2>/dev/null || true
    wait "$PID" 2>/dev/null || true      # it still writes while it stops
  fi
  rm -rf "$WORK"
}
trap cleanup EXIT
export XDG_STATE_HOME="$WORK/state"
export XDG_RUNTIME_DIR="$WORK/run"
mkdir -p "$XDG_RUNTIME_DIR"

cerys-kernel/bin/cerysd --state-dir "$XDG_STATE_HOME/cerys-desktop" \
  --socket "$XDG_RUNTIME_DIR/cerys-desktop/cerysd.sock" >"$WORK/daemon.log" 2>&1 &
PID=$!
for _ in $(seq 1 100); do
  [ -S "$XDG_RUNTIME_DIR/cerys-desktop/cerysd.sock" ] && break
  sleep 0.05
done
[ -S "$XDG_RUNTIME_DIR/cerys-desktop/cerysd.sock" ] || {
  echo "state kernel: daemon did not start" >&2
  cat "$WORK/daemon.log" >&2 || true
  exit 1
}

# Legacy bus, audit trail, approval and entity rows, written before the state
# key exists (the pre-B3 layout).
"$PY" - <<'PY'
import sys
sys.path.insert(0, "scripts")
import cerys_app_client as client

socket = client.default_socket()
task = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
envelope = {
    "id": "01ARZ3NDEKTSV4RRFFQ69G5FAW",
    "ts": "2026-12-12T12:00:00.000Z",
    "from": "cerys",
    "to": "editor",
    "kind": "event",
    "task": {"id": task, "parent": None},
    "payload": {"topic": "test.event", "data": {"text": "legacy-secret-value"}},
}
client.call(socket, "bus.publish", {"envelope": envelope})
client.call(socket, "approval.request", {
    "task": task,
    "action": "fs.write",
    "resource": "/tmp/legacy-approval-target",
    "requested_by": "cerys",
    "note": "legacy approval note",
    "detail": {"target": "legacy-approval-target"},
})
client.call(socket, "entity.put", {
    "entity": {"id": "person:jane@example.com", "kind": "person",
               "label": "Jane Doe legacy label", "confidence": 0.9},
    "sensitivity": "private",
    "task": task,
})
PY

for needle in "legacy-secret-value" "legacy approval note" "Jane Doe legacy label"; do
  if ! grep -Rq "$needle" "$XDG_STATE_HOME/cerys-desktop"; then
    echo "state kernel: legacy fixture is not plaintext: $needle" >&2
    exit 1
  fi
done

PASSWORD="correct horse battery"
printf '%s\n%s\n' "$PASSWORD" "$PASSWORD" | \
  ./bin/cerys-desktop state init >/dev/null 2>>"$WORK/state.log"
printf '%s\n' "$PASSWORD" | \
  ./bin/cerys-desktop state unlock >/dev/null 2>>"$WORK/state.log"

# Unlock migrates existing plaintext stores automatically; the explicit
# migrate-kernel commands are therefore dry-run/apply idempotent afterwards.
if grep -Rq "legacy-secret-value" "$XDG_STATE_HOME/cerys-desktop"; then
  echo "state kernel: automatic migration left bus plaintext" >&2
  exit 1
fi
if grep -Rq "legacy approval note\|Jane Doe legacy label" "$XDG_STATE_HOME/cerys-desktop"; then
  echo "state kernel: automatic migration left approval/entity plaintext" >&2
  exit 1
fi
[ -f "$XDG_STATE_HOME/cerys-desktop/audit/trail-0001.log.rollback.sealed" ]
[ ! -e "$XDG_STATE_HOME/cerys-desktop/audit/trail-0001.log.plaintext.bak" ]
if grep -q '/legacy' "$XDG_STATE_HOME/cerys-desktop/audit/trail-0001.log.rollback.sealed"; then
  echo "state kernel: sealed rollback copy leaks plaintext" >&2
  exit 1
fi

./bin/cerys-desktop state migrate-kernel > "$WORK/dry.json"
"$PY" - "$WORK/dry.json" <<'PYI'
import json, sys
data = json.load(open(sys.argv[1]))
assert data["bus"]["would_migrate"] == 0, data
assert data["audit"]["would_seal"] == 0, data
assert data["approvals"]["would_seal"] == 0, data
assert data["graph"]["would_seal"] == 0, data
for section in ("bus", "audit", "approvals", "graph"):
    assert data[section]["errors"] == [], (section, data)
PYI

./bin/cerys-desktop state migrate-kernel --apply > "$WORK/apply.json"
"$PY" - "$WORK/apply.json" <<'PYI'
import json, sys
data = json.load(open(sys.argv[1]))
assert data["bus"]["migrated"] == 0, data
assert data["audit"]["sealed"] == 0, data
assert data["approvals"]["sealed"] == 0, data
assert data["graph"]["sealed"] == 0, data
for section in ("bus", "audit", "approvals", "graph"):
    assert data[section]["errors"] == [], (section, data)
PYI

"$PY" - <<'PY'
import sys
sys.path.insert(0, "scripts")
import cerys_app_client as client

socket = client.default_socket()
status = client.call(socket, "app.status", {})
assert status["audit_ok"] is True, status
assert status["audit_content_verified"] is True, status
fetched = client.call(socket, "bus.poll", {"to": "editor"})["messages"]
assert fetched[0]["payload"]["data"]["text"] == "legacy-secret-value", fetched
request = client.call(socket, "approval.list", {})["requests"][0]
assert request["resource"] == "/tmp/legacy-approval-target", request
assert request["note"] == "legacy approval note", request
entity = client.call(socket, "entity.get", {"id": "person:jane@example.com"})
assert entity["label"] == "Jane Doe legacy label", entity
verified = client.call(socket, "audit.verify", {})
assert verified["ok"] is True and verified["content_verified"] is True, verified
PY

./bin/cerys-desktop state lock >/dev/null
"$PY" - <<'PY'
import sys
sys.path.insert(0, "scripts")
import cerys_app_client as client

socket = client.default_socket()
for method, params in (
        ("bus.poll", {"to": "editor"}),
        ("approval.list", {}),
        ("entity.get", {"id": "person:jane@example.com"})):
    try:
        client.call(socket, method, params)
    except Exception as exc:
        assert "locked" in str(exc).lower(), (method, exc)
    else:
        raise AssertionError(f"locked {method} returned sealed content")
verified = client.call(socket, "audit.verify", {})
assert verified["ok"] is False, verified
assert verified["structural_ok"] is True, verified
assert verified["content_verified"] is False, verified
assert verified["locked"] is True, verified
status = client.call(socket, "app.status", {})
assert status["audit_locked"] is True, status
assert status["audit_content_verified"] is False, status
PY

printf '%s\n' "$PASSWORD" | \
  ./bin/cerys-desktop state unlock >/dev/null 2>>"$WORK/state.log"
./bin/cerys-desktop state migrate-kernel --rollback > "$WORK/rollback.json"
"$PY" - "$WORK/rollback.json" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
assert data["bus"]["restored"] == 2, data
assert data["audit"]["restored"] == 1, data
assert data["audit"]["kept_newer"] == 0, data
assert data["approvals"]["restored"] == 1, data
assert data["graph"]["restored"] == 1, data
for section in ("bus", "audit", "approvals", "graph"):
    assert data[section]["errors"] == [], (section, data)
PY
[ ! -e "$XDG_STATE_HOME/cerys-desktop/audit/trail-0001.log.plaintext.bak" ]
[ ! -e "$XDG_STATE_HOME/cerys-desktop/audit/trail-0001.log.rollback.sealed" ]
"$PY" - <<'PY'
import sys
sys.path.insert(0, "scripts")
import cerys_app_client as client

socket = client.default_socket()
fetched = client.call(socket, "bus.poll", {"to": "editor"})["messages"]
assert fetched[0]["payload"]["data"]["text"] == "legacy-secret-value", fetched
request = client.call(socket, "approval.list", {})["requests"][0]
assert request["resource"] == "/tmp/legacy-approval-target", request
entity = client.call(socket, "entity.get", {"id": "person:jane@example.com"})
assert entity["label"] == "Jane Doe legacy label", entity
PY

echo "state kernel: OK"
