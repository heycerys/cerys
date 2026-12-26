#!/usr/bin/env bash
# Verify the v0 contracts: bindings are fresh, and both runtimes agree on every fixture.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== bindings freshness =="
python3 contracts/generate.py --check

echo "== python runtime =="
python3 contracts/tests/test_contracts.py

echo "== nim runtime =="
nim c -r --hints:off --mm:orc \
  --path:bindings/nim/cerys_contracts \
  bindings/nim/cerys_contracts/tests/t_contracts.nim

echo "contracts: OK"
