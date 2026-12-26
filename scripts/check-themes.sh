#!/usr/bin/env bash
# The gate (ADR-0016): one catalog, WCAG AA in both runtimes, and one
# Ctrl+T event reaching a second subscriber and a fresh start.
#
# Hermetic: a throwaway cerysd, throwaway XDG state and config, no network.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT=$PWD

WORK=$(mktemp -d "${TMPDIR:-/tmp}/cerys-themes.XXXXXX")
DAEMON=""
cleanup() {
  if [ -n "$DAEMON" ] && kill -0 "$DAEMON" 2>/dev/null; then
    kill "$DAEMON" 2>/dev/null || true
    wait "$DAEMON" 2>/dev/null || true
  fi
  rm -rf "$WORK"
}
trap cleanup EXIT

echo "== catalog schema and contrast (shared data file) =="
python3 - "$ROOT/shared/themes/catalog.v1.json" <<'PY'
import json, re, sys
from pathlib import Path

path = Path(sys.argv[1])
data = json.loads(path.read_text(encoding="utf-8"))
assert data["schema"] == 1, data["schema"]
themes = data["themes"]
ids = [t["id"] for t in themes]
assert len(ids) == len(set(ids)), "duplicate theme ids"
id_re = re.compile(r"^[a-z][a-z0-9-]*$")
assert all(id_re.match(name) for name in ids), ids
order = data["order"]
assert len(order) == len(set(order)), "duplicate ids in order"
assert set(ids) == set(order), (set(ids) ^ set(order))
assert data["default"] in ids
for old, new in data.get("aliases", {}).items():
    assert id_re.match(old) and new in ids, (old, new)

required = {
    "void", "base", "raised", "overlay", "line", "line_strong",
    "ink", "ink_muted", "ink_faint", "ink_ghost",
    "silk", "silk_bright", "mint", "mint_dim", "ice",
    "amber", "sand", "rose", "crit",
}
hexes = re.compile(r"^#[0-9a-fA-F]{6}$")
text = ("ink", "ink_muted", "ink_faint", "silk", "mint", "ice",
        "amber", "sand", "rose", "crit")
surfaces = ("void", "base", "raised")

def luminance(value):
    value = value.lstrip("#")
    red, green, blue = (int(value[i:i + 2], 16) / 255 for i in (0, 2, 4))
    def channel(c):
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    return 0.2126 * channel(red) + 0.7152 * channel(green) + 0.0722 * channel(blue)

def contrast(a, b):
    hi, lo = sorted((luminance(a), luminance(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)

for t in themes:
    assert t["label"] and t["id"], t
    assert set(t["colors"]) == required, (t["id"], set(t["colors"]) ^ required)
    for name, value in t["colors"].items():
        assert hexes.match(value), (t["id"], name, value)
    for name, value in t.get("roles", {}).items():
        assert hexes.match(value), (t["id"], name, value)

for t in themes:
    for fg in text:
        for surface in surfaces:
            ratio = contrast(t["colors"][fg], t["colors"][surface])
            assert ratio >= 4.5, f"{t['id']}:{fg}/{surface}={ratio:.2f}"
    for role, value in t.get("roles", {}).items():
        for surface in surfaces:
            ratio = contrast(value, t["colors"][surface])
            assert ratio >= 4.5, f"{t['id']}:role:{role}/{surface}={ratio:.2f}"

print(f"ok: {len(themes)} palettes, AA on every text role and surface")
PY

echo "== the add-ons' loaders =="
for gate in addons/*/gate.sh; do
  if [ -x "$gate" ]; then WORK="$WORK" "$gate" themes; fi
done

echo "== nim loader and contrast =="
XDG_STATE_HOME="$WORK/nim-state" \
  nim c -r --hints:off --warnings:off \
  --path:apps/editor/editorcore/src \
  --outdir:"$WORK/nim" apps/editor/editorcore/tests/t_theme.nim

echo "== build daemon + theme cli =="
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
nim c --hints:off --warnings:off --path:apps/editor/editorcore/src \
    -o:"$WORK/theme-cli" apps/editor/editorcore/tests/theme_cli.nim

echo "== one Ctrl+T event =="
SOCK="$WORK/cerysd.sock"
STATE="$WORK/daemon-state"
CONFIG="$WORK/editor.toml"
printf 'theme_sync = true\n' > "$CONFIG"
cerys-kernel/bin/cerysd --state-dir "$STATE" --socket "$SOCK" \
  > "$WORK/daemon.log" 2>&1 &
DAEMON=$!
ready=0
for _ in $(seq 1 100); do
  if CERYS_APP_SOCKET="$SOCK" python3 - <<'PY' 2>/dev/null
import sys
sys.path.insert(0, "scripts")
import cerys_app_client as mc
mc.call(mc.default_socket(), "app.status")
PY
  then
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

CERYS_APP_SOCKET="$SOCK" \
THEME_CATALOG="$ROOT/shared/themes/catalog.v1.json" \
THEME_SYNC=1 \
XDG_STATE_HOME="$WORK/state" \
CERYS_EDIT_CONFIG="$CONFIG" \
  "$WORK/theme-cli" > "$WORK/cycle.json"

EXPECTED=$(python3 - "$WORK/cycle.json" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
assert data["sync"] is True, data
assert data["theme"] not in ("editor", "editor-light"), data
print(data["theme"])
PY
)

CERYS_APP_SOCKET="$SOCK" python3 - "$EXPECTED" <<'PY'
import sys
sys.path.insert(0, "scripts")
import cerys_app_client as mc
expected = sys.argv[1]
page = mc.poll(mc.default_socket(), "cerys", 0, 100, 0)
events = [m for m in page["messages"]
          if m.get("kind") == "event"
          and m.get("payload", {}).get("topic") == "theme.changed"]
assert events, "no theme.changed event on the bus"
event = events[-1]
assert event["from"] == "editor", event["from"]
assert event["to"] == "broadcast", event["to"]
data = event["payload"]["data"]
assert data["id"] == expected, (data, expected)
assert data["source"] == "editor", data
assert data["ts"], data
print(f"ok: broadcast {data['id']} from {data['source']}")
PY

STATE_FILE="$WORK/state/theme/current.json"
python3 - "$STATE_FILE" "$EXPECTED" <<'PY'
import json, os, stat, sys
path, expected = sys.argv[1], sys.argv[2]
data = json.load(open(path, encoding="utf-8"))
assert data["id"] == expected, (data, expected)
assert stat.S_IMODE(os.stat(path).st_mode) == 0o600, oct(os.stat(path).st_mode)
print("ok: state 0600 and matches the event")
PY

echo "== the add-ons see it =="
for gate in addons/*/gate.sh; do
  if [ -x "$gate" ]; then WORK="$WORK" CERYS_APP_SOCKET="$SOCK" EXPECTED="$EXPECTED" "$gate" themes-live; fi
done

echo "== restart reads the saved choice =="
CERYS_APP_SOCKET="$SOCK" \
THEME_CATALOG="$ROOT/shared/themes/catalog.v1.json" \
THEME_SYNC=1 \
XDG_STATE_HOME="$WORK/state" \
CERYS_EDIT_CONFIG="$CONFIG" \
  "$WORK/theme-cli" --show > "$WORK/restart.json"
python3 - "$WORK/restart.json" "$EXPECTED" <<'PY'
import json, sys
data = json.load(open(sys.argv[1], encoding="utf-8"))
assert data["theme"] == sys.argv[2], data
print(f"ok: restart starts in {data['theme']}")
PY

echo "themes: OK"
