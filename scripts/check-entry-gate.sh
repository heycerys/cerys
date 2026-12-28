#!/usr/bin/env bash
# The gate: local entry gate, Cerys session/TUI and the
# `cerys-desktop` launcher. Hermetic: temporary XDG dirs, scripted LLM, no daemon,
# no network, no audio.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD

WORK=$(mktemp -d "${TMPDIR:-/tmp}/cerys-desktop-entry.XXXXXX")
cleanup() { rm -rf "$WORK"; }
trap cleanup EXIT

export XDG_STATE_HOME="$WORK/state"
export XDG_RUNTIME_DIR="$WORK/run"
export CERYS_DESK_CONFIG_DIR="$WORK/cerys-config"
export THEME_SYNC=0
mkdir -p "$XDG_RUNTIME_DIR" "$CERYS_DESK_CONFIG_DIR"
chmod 700 "$XDG_RUNTIME_DIR" "$CERYS_DESK_CONFIG_DIR"

PY=${CERYS_TEST_PYTHON:-$HOME/.local/share/cerys/desk-venv/bin/python}
CERYS_DIR=${CERYS_APP_DESK_DIR:-$PWD/assistant/desk}
if [ ! -x "$PY" ]; then
  echo "entry-gate: Cerys's venv missing ($PY); set CERYS_TEST_PYTHON" >&2
  exit 1
fi
if ! "$PY" -c 'import textual, prompt_toolkit, rich, pytest' 2>/dev/null; then
  echo "entry-gate: Cerys venv lacks textual/prompt_toolkit/rich/pytest" >&2
  exit 1
fi

echo "== local entry gate core =="
"$PY" -m unittest shared.auth.tests.test_entry_gate
python3 - <<'PY'
import os, stat
from pathlib import Path
root = Path(os.environ["XDG_STATE_HOME"]) / "cerys-desktop" / "auth"
assert not root.exists(), "new state dir should be empty"
PY

echo "== Cerys session + TUI + launcher (headless) =="
if [ -d "$CERYS_DIR/tests" ]; then
  ( cd "$CERYS_DIR" && "$PY" -m pytest -q tests/test_session.py tests/test_tui_app.py tests/test_parity.py )
else
  echo "skipped: Cerys not installed here (assistant/desk; her tests run in that repo)"
fi

echo "== launcher refuses before login =="
set +e
OUT=$("$PY" bin/cerys-desktop --health 2>&1)
RC=$?
set -e
if [ "$RC" -eq 0 ]; then
  echo "launcher entered the ecosystem while locked" >&2
  exit 1
fi
case "$OUT" in
  *locked*) ;;
  *) echo "missing locked message: $OUT" >&2; exit 1 ;;
esac

echo "== login, unlock, list, lock =="
PASS="gate-check-password-$RANDOM"
"$PY" - "$PASS" <<'PY'
import sys
from shared.auth import EntryGate
gate = EntryGate()
gate.enrol("owner", sys.argv[1])
gate.verify(sys.argv[1])
PY

STATUS=$("$PY" bin/cerys-desktop auth status)
case "$STATUS" in
  *"session: unlocked"*) ;;
  *) echo "unexpected auth status: $STATUS" >&2; exit 1 ;;
esac

LIST=$("$PY" bin/cerys-desktop --list)
for surface in cerys editor $("$PY" -c 'from shared import addons; print(*(row["tab"] for row in addons.found()))'); do
  grep -q "^$surface" <<<"$LIST" || {
    echo "surface missing from launcher: $surface" >&2; exit 1; }
done

echo "== doctor =="
DOCTOR=$("$PY" bin/cerys-desktop doctor)
for topic in "libsodium" "local login" "session" "Repl" "PATH"; do
  grep -q "$topic" <<<"$DOCTOR" || {
    echo "doctor is missing $topic: $DOCTOR" >&2; exit 1; }
done
grep -q "unlocked as" <<<"$DOCTOR" || {
  echo "doctor did not report the unlocked session" >&2; exit 1; }

echo "== install/PATH helper =="
"$PY" bin/cerys-desktop install --bin-dir "$WORK/bin" >/dev/null
[ -L "$WORK/bin/cerys-desktop" ] || { echo "install did not create a symlink" >&2; exit 1; }
"$PY" bin/cerys-desktop install --bin-dir "$WORK/bin" >/dev/null   # idempotent
"$PY" bin/cerys-desktop install --bin-dir "$WORK/bin" --uninstall >/dev/null
[ ! -e "$WORK/bin/cerys-desktop" ] || { echo "uninstall left the symlink" >&2; exit 1; }

echo "== approve stub (read-only) =="
set +e
APPROVE=$("$PY" bin/cerys-desktop approve 2>&1)
APPROVE_RC=$?
set -e
if [ "$APPROVE_RC" -eq 0 ]; then
  echo "approve stub claimed success without a daemon" >&2
  exit 1
fi
case "$APPROVE" in
  *approval*) ;;
  *) echo "unexpected approve output: $APPROVE" >&2; exit 1 ;;
esac

echo "== cockpit desktop launcher (detached) =="
FAKE_COCKPIT="$WORK/fake-cockpit"
export CERYS_APP_COCKPIT_BIN="$FAKE_COCKPIT"
export CERYS_APP_COCKPIT_TEST_FLAG="$WORK/cockpit-env"
cat > "$FAKE_COCKPIT" <<'SH'
#!/usr/bin/env bash
printf '%s\n' "${CERYS_APP_COCKPIT_FULLSCREEN:-0}" > "$CERYS_APP_COCKPIT_TEST_FLAG"
trap 'exit 0' TERM INT
while :; do sleep 1; done
SH
chmod +x "$FAKE_COCKPIT"

COCKPIT_LOG=$("$PY" bin/cerys-desktop cockpit --fullscreen)
grep -q "running in the background" <<<"$COCKPIT_LOG" || {
  echo "cockpit did not detach: $COCKPIT_LOG" >&2; exit 1; }
grep -qx "1" "$CERYS_APP_COCKPIT_TEST_FLAG" || {
  echo "cockpit --fullscreen did not set the start flag" >&2; exit 1; }
COCKPIT_STATUS=$("$PY" bin/cerys-desktop cockpit --status)
case "$COCKPIT_STATUS" in
  *"running"*) ;;
  *) echo "cockpit status missed the running shell: $COCKPIT_STATUS" >&2; exit 1 ;;
esac
python3 - <<'PY'
import os, stat, time
from pathlib import Path
pid = Path(os.environ["XDG_STATE_HOME"]) / "cerys-desktop" / "cockpit.pid"
assert pid.exists(), "cockpit pid file missing"
assert stat.S_IMODE(pid.stat().st_mode) == 0o600, oct(pid.stat().st_mode)
assert pid.read_text().strip().isdigit()
print("ok: cockpit pid 0600")
PY

"$PY" bin/cerys-desktop cockpit --stop >/dev/null
case "$("$PY" bin/cerys-desktop cockpit --status)" in
  *"not running"*) ;;
  *) echo "cockpit --stop left it running" >&2; exit 1 ;;
esac

"$PY" bin/cerys-desktop cockpit >/dev/null
grep -qx "0" "$CERYS_APP_COCKPIT_TEST_FLAG" || {
  echo "cockpit without --fullscreen still set the flag" >&2; exit 1; }

if grep -Rq "$PASS" "$XDG_STATE_HOME/cerys-desktop" "$XDG_RUNTIME_DIR/cerys-desktop"; then
  echo "plaintext password found in auth state" >&2
  exit 1
fi

"$PY" bin/cerys-desktop lock >/dev/null
case "$("$PY" bin/cerys-desktop cockpit --status)" in
  *"not running"*) ;;
  *) echo "cerys-desktop lock did not stop the cockpit" >&2; exit 1 ;;
esac
STATUS=$("$PY" bin/cerys-desktop auth status)
case "$STATUS" in
  *"session: locked"*) ;;
  *) echo "lock did not clear the session: $STATUS" >&2; exit 1 ;;
esac

echo "== owner-only state =="
python3 - <<'PY'
import os, stat
from pathlib import Path
base = Path(os.environ["XDG_STATE_HOME"]) / "cerys-desktop" / "auth"
cred = base / "credentials.json"
assert cred.exists()
assert stat.S_IMODE(cred.stat().st_mode) == 0o600, oct(cred.stat().st_mode)
assert stat.S_IMODE(base.stat().st_mode) == 0o700, oct(base.stat().st_mode)
print("ok: credentials 0600 in a 0700 directory")
PY

echo "entry-gate: OK"
