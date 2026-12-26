#!/usr/bin/env bash
# Headless smoke test: no editor, no network, throwaway state.
#
# Starts a private cerysd, exercises the status file, the artifact store and
# the bus, then verifies the daemon removes its status file on SIGTERM. This is
# the fastest way to see the kernel work; scripts/check-kernel.sh is the
# full approval -> sandbox -> artifact -> bus loop.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD

WORK=$(mktemp -d "${TMPDIR:-/tmp}/cerys-app-smoke.XXXXXX")
SOCK="$WORK/cerysd.sock"
STATE="$WORK/state"
DAEMON=""
cleanup() {
  if [ -n "$DAEMON" ] && kill -0 "$DAEMON" 2>/dev/null; then
    kill "$DAEMON" 2>/dev/null || true
    wait "$DAEMON" 2>/dev/null || true
  fi
  rm -rf "$WORK"
}
trap cleanup EXIT

echo "== daemon =="
"$ROOT/cerys-kernel/bin/cerysd" --state-dir "$STATE" --socket "$SOCK" \
  > "$WORK/daemon.log" 2>&1 &
DAEMON=$!
for _ in $(seq 1 100); do
  [ -S "$SOCK" ] && break
  sleep 0.05
done
if [ ! -S "$SOCK" ]; then
  echo "cerysd did not start" >&2
  cat "$WORK/daemon.log" >&2
  exit 1
fi
if [ ! -f "$SOCK.json" ]; then
  echo "cerysd did not publish its status file" >&2
  exit 1
fi

echo "== status, artifact, bus =="
CERYS_APP_SOCKET="$SOCK" python3 - <<'PY'
import sys
sys.path.insert(0, "scripts")
import cerys_app_client as mc

sock = mc.default_socket()
status = mc.call(sock, "app.status")
assert status["audit_ok"] is True, status
assert status["artifacts"] == 0 and status["envelopes"] == 0, status
print("status: audit chain verifies, empty store")

content = "hello cerys-app"
artifact = mc.call(sock, "artifact.put", {
    "content": content,
    "mime": "text/plain",
    "sensitivity": "internal",
    "origin": {"app": "editor"},
    "title": "smoke",
})
assert artifact["id"].startswith("sha256:") and artifact["bytes"] == len(content.encode()), artifact
assert mc.call(sock, "artifact.get", {"id": artifact["id"]})["content"] == content
print(f"artifact: {artifact['id'][:19]}… stored and re-read")

envelope = {
    "id": mc.new_ulid(),
    "ts": mc.now_rfc3339(),
    "from": "editor",
    "to": "broadcast",
    "kind": "event",
    "task": {"id": mc.new_ulid(), "parent": None},
    "payload": {"topic": "demo.smoke", "data": {"text": "hello"}},
}
assert mc.call(sock, "bus.publish", {"envelope": envelope})["seq"] == 1
page = mc.poll(sock, "broadcast", after=0, limit=10)
assert len(page["messages"]) == 1 and page["cursor"] == 1, page
print("bus: published and polled one broadcast (no capability field needed)")

status = mc.call(sock, "app.status")
assert status["envelopes"] == 1 and status["artifacts"] == 1, status
assert status["audit_ok"] is True, status
print("status: audit chain still verifies after the writes")
PY

echo "== shutdown =="
kill "$DAEMON" 2>/dev/null || true
wait "$DAEMON" 2>/dev/null || true
DAEMON=""
if [ -e "$SOCK.json" ]; then
  echo "status file was not removed on SIGTERM" >&2
  exit 1
fi
echo "status file removed on SIGTERM"
echo "cerys-app-smoke: OK"
