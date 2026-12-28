#!/usr/bin/env bash
# a locally minted net.outbound token is accepted by the kernel, and
# the owner seed never leaves the minting process.
#
# Starts a throwaway cerysd with a throwaway owner identity, mints one token
# per declared endpoint with scripts/cerys-desktop-capability.py, and proves the
# daemon's policy check accepts exactly those tokens. Nothing outside $TMPDIR is
# written.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD

WORK=$(mktemp -d "${TMPDIR:-/tmp}/cerys-capability.XXXXXX")
DAEMON=""
cleanup() {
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
TOKENS="$WORK/tokens.json"

if [ ! -x cerys-kernel/bin/cerysd ]; then
  echo "cerysd is not built; run cerys-kernel/tests/run.sh first" >&2
  exit 1
fi

echo "== identity =="
python3 scripts/cerys-desktop-identity.py init --path "$IDENT" --human human:ci --json > "$WORK/id.json"
PUB=$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["public"])' "$WORK/id.json")

echo "== mint =="
python3 scripts/cerys-desktop-capability.py mint \
  --identity "$IDENT" --human human:ci --subject plugin:example \
  --egress crt.sh:443 --egress cloudflare-dns.com:443 \
  --rate 10/min --uses 3 --expires 2999-01-01T00:00:00Z \
  --out "$TOKENS"

python3 - "$TOKENS" "$IDENT" <<'PY'
import json, os, stat, sys
tokens = json.load(open(sys.argv[1], encoding="utf-8"))
seed = open(sys.argv[2], encoding="ascii").read().strip()
assert len(tokens) == 2, tokens
assert {token["resource"] for token in tokens} == {"crt.sh:443", "cloudflare-dns.com:443"}
assert all(token["action"] == "net.outbound" for token in tokens)
assert all(token["subject"] == "plugin:example" for token in tokens)
assert all(token["issued_by"] == "human:ci" for token in tokens)
assert all(token["signature"].startswith("ed25519:") for token in tokens)
blob = open(sys.argv[1], encoding="utf-8").read()
assert seed not in blob, "the owner seed leaked into the token file"
mode = stat.S_IMODE(os.stat(sys.argv[1]).st_mode)
assert mode == 0o600, oct(mode)
print(f"ok: {len(tokens)} tokens, 0600, no seed")
PY

echo "== daemon =="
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

echo "== accept =="
CERYS_APP_SOCKET="$SOCK" TOKENS="$TOKENS" python3 - <<'PY'
import json, os, sys
sys.path.insert(0, "scripts")
import cerys_app_client as mc

tokens = json.load(open(os.environ["TOKENS"], encoding="utf-8"))
for token in tokens:
    allowed = mc.call(mc.default_socket(), "policy.check", {
        "token": token, "subject": "plugin:example",
        "action": "net.outbound", "resource": token["resource"]})
    assert allowed["allowed"] is True, allowed
    denied = mc.call(mc.default_socket(), "policy.check", {
        "token": token, "subject": "cerys",
        "action": "net.outbound", "resource": token["resource"]})
    assert denied["allowed"] is False, denied
print(f"ok: kernel accepts all {len(tokens)} minted tokens; wrong subject denied")
PY

echo "capability: OK"
