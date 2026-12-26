#!/usr/bin/env bash
# Headless gate for the Phase 4 userland (ADR-0010).
#
# Starts a throwaway cerysd and identity, runs the redaction bus adapter,
# drives the editor's real `:handoff` module (whole buffer) with the test human,
# and checks the buffer, the artifact, the bus response and the audit trail.
# The denial path is exercised too. Nothing outside $TMPDIR is written except
# the build outputs under cerys-kernel/bin and apps/editor/editorcore/tests/bin.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD

WORK=$(mktemp -d "${TMPDIR:-/tmp}/cerys-handoff.XXXXXX")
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

SOCK="$WORK/cerysd.sock"
STATE="$WORK/state"
IDENT="$WORK/identity.key"
INPUT="$WORK/selection.txt"
OUTPUT="$WORK/buffer.txt"
REPORT="$WORK/report.json"
CLI="apps/editor/editorcore/tests/bin/handoff-cli"

echo "== manifest =="
python3 - "$ROOT/plugins/redact/manifest.json" <<'PY'
import json, sys
sys.path.insert(0, "bindings/python")
from cerys_contracts import validate_def
manifest = json.load(open(sys.argv[1], encoding="utf-8"))
validate_def(manifest, "manifest")
assert manifest["entrypoint"] == "redact.tool:run"
assert manifest["network"]["deny"] is True
assert manifest["network"]["egress"] == []
print(f"ok: {manifest['name']} {manifest['version']} ({manifest['role']})")
PY

echo "== adapter guard =="
python3 - "$ROOT" <<'PY'
import importlib.util, sys
from pathlib import Path
path = Path(sys.argv[1]) / "scripts" / "redact-bus.py"
spec = importlib.util.spec_from_file_location("redact_bus", path)
bus = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bus)
runner = str(Path(sys.argv[1]) / "plugins" / "runner.py")
good = [sys.executable, runner, "--root", sys.argv[1], "redact.tool:run"]
assert bus._command_ok(good), good
assert not bus._command_ok(["/bin/sh", "-c", "id"]), "arbitrary shell accepted"
assert not bus._command_ok([sys.executable, runner, "--root", sys.argv[1], "other:run"]), \
    "another entrypoint accepted"
assert not bus._command_ok(good + ["extra"]), "extra arguments accepted"
assert not bus._command_ok([sys.executable, "/tmp/runner.py", "--root", "/tmp",
                            "redact.tool:run"]), "foreign runner accepted"
print("ok: only the redaction runner is accepted")
PY

echo "== identity =="
python3 scripts/cerys-app-identity.py init --path "$IDENT" --human human:ci --json > "$WORK/id.json"
PUB=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["public"])' "$WORK/id.json")

echo "== build =="
needs_build=0
if [ ! -x cerys-kernel/bin/cerysd ]; then
  needs_build=1
elif [ -n "$(find cerys-kernel/src bindings/nim/cerys_contracts cerys-kernel/config.nims \
             -newer cerys-kernel/bin/cerysd -print -quit 2>/dev/null)" ]; then
  needs_build=1
fi
if [ "$needs_build" = 1 ]; then
  nim c --mm:orc --hints:off --warnings:off --path:cerys-kernel/src \
      --path:bindings/nim/cerys_contracts -o:cerys-kernel/bin/cerysd \
      cerys-kernel/src/cerysd.nim
fi
needs_cli=0
if [ ! -x "$CLI" ]; then
  needs_cli=1
elif [ -n "$(find apps/editor/editorcore/src apps/editor/editorcore/tests/handoff_cli.nim \
             -newer "$CLI" -print -quit 2>/dev/null)" ]; then
  needs_cli=1
fi
if [ "$needs_cli" = 1 ]; then
  nim c --hints:off --warnings:off --path:apps/editor/editorcore/src \
      -o:"$CLI" apps/editor/editorcore/tests/handoff_cli.nim
fi

echo "== daemon + adapter =="
cerys-kernel/bin/cerysd --state-dir "$STATE" --socket "$SOCK" \
  --issuer "human:ci:$PUB" > "$WORK/daemon.log" 2>&1 &
DAEMON=$!
ready=0
for _ in $(seq 1 100); do
  if CERYS_APP_SOCKET="$SOCK" python3 -c 'import sys; sys.path.insert(0,"scripts"); import cerys_app_client as mc; mc.call(mc.default_socket(), "app.status")' 2>/dev/null; then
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
CERYS_APP_SOCKET="$SOCK" python3 -u scripts/redact-bus.py --json > "$WORK/adapter.log" 2>&1 &
ADAPTER=$!

printf 'db password=hunter2\napi_key = supersecret\nAuthorization: Bearer eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.abcdefghij\n"caf\303\251" \\ \033[1m\n' > "$INPUT"   # check_private: ok (made up)

echo "== handoff: approval -> bus -> sandbox -> artifact -> buffer =="
CERYS_APP_SOCKET="$SOCK" "$CLI" --socket "$SOCK" --identity "$IDENT" \
  --human human:ci --repo "$ROOT" --file "$INPUT" --out "$OUTPUT" \
  --timeout 20 --approve > "$REPORT"

CERYS_APP_SOCKET="$SOCK" STATE="$STATE" OUTPUT="$OUTPUT" REPORT="$REPORT" \
python3 - <<'PY'
import glob, hashlib, json, os, stat, sys
sys.path.insert(0, "scripts")
import cerys_app_client as mc

report = json.load(open(os.environ["REPORT"], encoding="utf-8"))
body = open(os.environ["OUTPUT"], encoding="utf-8").read()
assert report["ok"] is True, report
assert "hunter2" not in body and "supersecret" not in body, body
assert "eyJhbGciOiJIUzI1NiJ9" not in body, body
assert body.count("REDACTED") >= 3, body

artifact = report["artifact"]
assert artifact["id"].startswith("sha256:"), artifact
stored = mc.call(mc.default_socket(), "artifact.get", {"id": artifact["id"]})
content = json.loads(stored["content"])
assert content["redacted"] == body, (content["redacted"], body)
assert content["redactions"] >= 3, content

# The artifact lives in the 0700/0600 content-addressed store.
hexpart = artifact["id"].split(":", 1)[1]
path = os.path.join(os.environ["STATE"], "artifacts", hexpart[:2], hexpart[2:])
assert os.path.isfile(path), path
assert stat.S_IMODE(os.stat(path).st_mode) == 0o600, oct(os.stat(path).st_mode)
assert "sha256:" + hashlib.sha256(open(path, "rb").read()).hexdigest() == artifact["id"]
assert stat.S_IMODE(os.stat(os.path.dirname(os.path.dirname(path))).st_mode) == 0o700

# The bus shows the request and the adapter's response for the same task.
replayed = mc.call(mc.default_socket(), "bus.replay", {"after": 0, "limit": 100})
task = report["task"]
requests = [m for m in replayed["messages"]
            if m["kind"] == "request" and m["task"]["id"] == task]
responses = [m for m in replayed["messages"]
             if m["kind"] == "response" and m["task"]["id"] == task]
assert len(requests) == 1 and len(responses) == 1, (requests, responses)
assert requests[0]["from"] == "editor" and requests[0]["to"] == "plugin:redact"
assert requests[0]["payload"]["method"] == "redact/run"
assert responses[0]["from"] == "plugin:redact" and responses[0]["to"] == "editor"
assert responses[0]["payload"]["ok"] is True
assert responses[0]["payload"]["result"]["artifact"]["id"] == artifact["id"]

# The text itself leaves the bus again once it was answered.
import time
for _ in range(40):
    left = [path for path in glob.glob(os.path.join(os.environ["STATE"], "cerys-app.db*"))
            if b"hunter2" in open(path, "rb").read()]
    if not left:
        break
    time.sleep(0.1)
assert not left, f"the selection is still in {left}"

status = mc.call(mc.default_socket(), "app.status")
assert status["audit_ok"], status
assert status["artifacts"] == 1, status

audit = "".join(open(path, encoding="utf-8").read()
                for path in glob.glob(os.path.join(os.environ["STATE"], "audit", "trail-*.log")))
for action in ("approval.request", "approval.approve", "approval.check",
               "task.run", "artifact.put"):
    assert action in audit, f"missing audit action {action}"
print(f"ok: {len(body)} bytes back in the buffer, artifact {artifact['id'][:19]}…")
PY

echo "== denial is closed =="
BEFORE=$(CERYS_APP_SOCKET="$SOCK" python3 -c 'import sys;sys.path.insert(0,"scripts");import cerys_app_client as mc;print(mc.call(mc.default_socket(),"app.status")["artifacts"])')
set +e
CERYS_APP_SOCKET="$SOCK" "$CLI" --socket "$SOCK" --identity "$IDENT" \
  --human human:ci --repo "$ROOT" --file "$INPUT" --out "$WORK/denied.txt" \
  --deny > "$WORK/deny.json"
deny_status=$?
set -e
if [ "$deny_status" != 2 ]; then
  echo "expected denial to exit 2, got $deny_status" >&2
  cat "$WORK/deny.json" >&2
  exit 1
fi
[ ! -f "$WORK/denied.txt" ] || { echo "a denial wrote the buffer" >&2; exit 1; }
CERYS_APP_SOCKET="$SOCK" BEFORE="$BEFORE" python3 - <<'PY'
import os, sys
sys.path.insert(0, "scripts")
import cerys_app_client as mc
status = mc.call(mc.default_socket(), "app.status")
assert status["artifacts"] == int(os.environ["BEFORE"]), status
assert status["audit_ok"], status
PY
grep -q "approval.deny" "$STATE"/audit/trail-*.log
echo "ok: denial settled, no artifact, audit verifies"

echo "handoff: OK"
