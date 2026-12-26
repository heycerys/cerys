#!/usr/bin/env bash
# Full kernel gate: build profile, boundary, contracts, kernel suite.
set -euo pipefail
cd "$(dirname "$0")/.."

echo "== nim profile =="
bash scripts/check-nim-profile.sh
echo "== boundary =="
bash scripts/check-boundary.sh
echo "== contracts =="
bash scripts/check-contracts.sh
echo "== kernel tests =="
bash cerys-kernel/tests/run.sh
echo "== capability minting =="
bash scripts/check-capability.sh
echo "== sandbox parity =="
bash scripts/check-sandbox.sh

echo "kernel: OK"
