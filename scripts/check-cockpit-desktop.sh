#!/usr/bin/env bash
# Local desktop-shell check: Svelte build, stdio transport, Rust compile.
# Needs Node and Rust; it is not wired into CI because CI lacks the desktop libs.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD

echo "== svelte build =="
npm --prefix apps/cockpit/ui run build

echo "== built-frontend smoke =="
if command -v chromedriver >/dev/null 2>&1 && \
   { command -v chromium >/dev/null 2>&1 || \
     command -v google-chrome >/dev/null 2>&1; }; then
  python3 scripts/cockpit-ui-smoke.py
else
  echo "skipped: chromium/chromedriver not installed"
fi

echo "== stdio transport =="
PY=python3
if [ -x "$HOME/.local/share/cerys/desk-venv/bin/python" ]; then
  PY="$HOME/.local/share/cerys/desk-venv/bin/python"
fi
"$PY" -m unittest apps.cockpit.tests.test_stdio

echo "== tauri shell (cargo check) =="
cargo check --manifest-path apps/cockpit/src-tauri/Cargo.toml

echo "cockpit-desktop: OK (debug shell; no display required)"
