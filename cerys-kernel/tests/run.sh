#!/usr/bin/env bash
# Build the daemon and run every kernel test.
set -euo pipefail
cd "$(dirname "$0")/.."

ROOT=".."
FLAGS=(--mm:orc --hints:off --warnings:off
       --path:src --path:"$ROOT/bindings/nim/cerys_contracts")

mkdir -p bin
echo "== build cerysd =="
nim c "${FLAGS[@]}" -o:bin/cerysd src/cerysd.nim

echo "== build sandbox-run =="
nim c "${FLAGS[@]}" -o:bin/sandbox-run src/sandbox_run.nim

export CERYS_APP_DAEMON="$PWD/bin/cerysd"
status=0
for test in tests/t_*.nim; do
  echo "== $test =="
  out="bin/$(basename "$test" .nim)"
  if ! nim c -r "${FLAGS[@]}" -o:"$out" "$test"; then
    status=1
  fi
done
exit "$status"
