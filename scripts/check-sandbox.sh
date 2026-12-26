#!/usr/bin/env bash
# Sandbox gate: build the runner (ADR-0007). An add-on may have more to prove about it.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== build sandbox-run =="
nim c --mm:orc --hints:off --warnings:off \
  --path:cerys-kernel/src --path:bindings/nim/cerys_contracts \
  -o:cerys-kernel/bin/sandbox-run cerys-kernel/src/sandbox_run.nim

for gate in addons/*/gate.sh; do
  if [ -x "$gate" ]; then "$gate" kernel; fi
done

echo "sandbox: OK"
