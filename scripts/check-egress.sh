#!/usr/bin/env bash
# Egress-ledger gate: writer/reader tests, the kernel path, and a
# coverage ratchet for the first-party call sites.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD

PY=${PYTHON:-}
if [ -z "$PY" ]; then
  if [ -x "$HOME/.local/share/cerys/desk-venv/bin/python" ]; then
    PY="$HOME/.local/share/cerys/desk-venv/bin/python"
  else
    PY=python3
  fi
fi

echo "== egress ledger: shared module =="
"$PY" -m unittest apps.cockpit.tests.test_egress -v

echo "== egress ledger: kernel task.run_net =="
(
  cd cerys-kernel
  nim c -r --hints:off --warnings:off \
    --path:src --path:../bindings/nim/cerys_contracts \
    -o:bin/t_netrun tests/t_netrun.nim
)

echo "== egress ledger: coverage ratchet =="
"$PY" - <<'PY'
import os
from pathlib import Path

ROOT = Path.cwd()
_cerys = Path(os.environ.get("CERYS_APP_DESK_DIR") or ROOT / "assistant" / "desk")
CERYS = str(_cerys)
required = [
    ("cerys-kernel/src/cerys_kernel/handoff.nim", "recordEgress"),
    ("cerys-kernel/src/cerys_kernel/egress.nim", "proc recordEgress*"),
    ("shared/egress.py", "def record("),
    ("shared/egress.py", "_PROCESS_RE"),
    (CERYS + "/llm.py", "net_ledger.record_url"),
    (CERYS + "/web_tools.py", "net_ledger.record_url"),
    (CERYS + "/web_tools.py", "net_ledger.record_process"),
    (CERYS + "/mcp.py", "net_ledger.record_url"),
    (CERYS + "/skills.py", "net_ledger.record_url"),
    (CERYS + "/net_ledger.py", "def record_process"),
    ("apps/cockpit/gateway.py", 'if kind == "egress"'),
    ("bin/cerys-desktop", "def cmd_egress("),
]
missing = []
for name, marker in required:
    if name.startswith(CERYS) and not _cerys.is_dir():
        continue                      # a copy of the app alone
    path = ROOT / name
    if not path.is_file() or marker not in path.read_text(encoding="utf-8"):
        missing.append(f"{name} (missing {marker!r})")
if missing:
    raise SystemExit("egress coverage: " + "; ".join(missing))

print(f"egress coverage: {len(required)} call sites present; ratchet clean")
PY

echo "== egress ledger: what the add-ons send out =="
for gate in addons/*/gate.sh; do
  if [ -x "$gate" ]; then PY="$PY" "$gate" egress; fi
done

echo "== egress ledger: every network call in Cerys and the cockpit =="
"$PY" scripts/egress_calls.py

echo "== egress ledger: what her brain sends out =="
BRAIN=$(dirname "${CERYS_APP_DESK_DIR:-$PWD/assistant/desk}")
if [ -x "$BRAIN/.venv/bin/python" ]; then
  "$BRAIN/.venv/bin/python" "$BRAIN/scripts/test_net_log.py"
  "$BRAIN/.venv/bin/python" "$BRAIN/scripts/test_net_words.py"
else
  echo "Cerys isn't installed here; skipping her brain's rows" >&2
fi

echo "egress: OK"
