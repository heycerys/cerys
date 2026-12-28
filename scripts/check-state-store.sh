#!/usr/bin/env bash
# Checks: explicit sealed SQLite snapshots.
set -euo pipefail
cd "$(dirname "$0")/.."

PY=${PYTHON:-python3}

echo "== state store: unit =="
"$PY" -m unittest apps.cockpit.tests.test_sealed_store -v

echo "== state store: CLI seal/unseal =="
WORK=$(mktemp -d "${TMPDIR:-/tmp}/cerys-desktop-state-store.XXXXXX")
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT
export XDG_STATE_HOME="$WORK/state"
export XDG_RUNTIME_DIR="$WORK/run"
mkdir -p "$XDG_RUNTIME_DIR"
DB="$WORK/app.db"
PASSWORD="correct horse battery"

"$PY" - "$DB" <<'PY'
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
conn.execute("PRAGMA journal_mode=WAL")
conn.execute("CREATE TABLE secrets(value TEXT)")
conn.execute("INSERT INTO secrets(value) VALUES ('sealed-store-target')")
conn.commit()
conn.close()
PY

printf '%s\n%s\n' "$PASSWORD" "$PASSWORD" | \
  ./bin/cerys-desktop state init >/dev/null 2>>"$WORK/state.log"
printf '%s\n' "$PASSWORD" | \
  ./bin/cerys-desktop state unlock >/dev/null 2>>"$WORK/state.log"

./bin/cerys-desktop state store "$DB" --status > "$WORK/status-before.json"
"$PY" - "$WORK/status-before.json" <<'PY'
import json, sys
data = json.load(open(sys.argv[1]))
assert data["plaintext"] is True and data["sealed"] is False, data
PY

./bin/cerys-desktop state store "$DB" --seal > "$WORK/seal.json"
"$PY" - "$WORK/seal.json" "$DB" <<'PY'
import json, sys
from pathlib import Path
data = json.load(open(sys.argv[1]))
assert data["plaintext_removed"] is True, data
db = Path(sys.argv[2])
assert not db.exists(), db
sealed = Path(str(db) + ".enc")
assert sealed.is_file(), sealed
assert b"sealed-store-target" not in sealed.read_bytes()
PY

./bin/cerys-desktop state store "$DB" --unseal > "$WORK/unseal.json"
"$PY" - "$DB" <<'PY'
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
try:
    assert conn.execute("SELECT value FROM secrets").fetchone()[0] == "sealed-store-target"
finally:
    conn.close()
PY

# store-run: unseal, run one command against the live store, reseal on exit.
./bin/cerys-desktop state store "$DB" --seal >/dev/null
cat > "$WORK/insert.py" <<'PY'
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
try:
    conn.execute("INSERT INTO secrets(value) VALUES (?)", ("store-run-target",))
    conn.commit()
finally:
    conn.close()
PY
./bin/cerys-desktop state store-run "$DB" -- "$PY" "$WORK/insert.py" "$DB"
[ ! -e "$DB" ]
[ -f "$DB.enc" ]
./bin/cerys-desktop state store "$DB" --unseal >/dev/null
"$PY" - "$DB" <<'PY'
import sqlite3, sys
conn = sqlite3.connect(sys.argv[1])
try:
    values = [row[0] for row in conn.execute("SELECT value FROM secrets")]
finally:
    conn.close()
assert values == ["sealed-store-target", "store-run-target"], values
PY

./bin/cerys-desktop state lock >/dev/null
if ./bin/cerys-desktop state store "$DB" --seal >/dev/null 2>"$WORK/locked.err"; then
  echo "state store: sealed while locked" >&2
  exit 1
fi
grep -q "locked" "$WORK/locked.err"
[ -f "$DB" ]

echo "state store: OK"
