#!/usr/bin/env bash
# All of Cerys's tests, side by side: the brain's suites (scripts/test_*.py) and the desk's (desk/tests).
#   scripts/run_tests.sh            all of them, in two or three minutes
#   scripts/run_tests.sh brain      only the brain's        scripts/run_tests.sh desk      only the desk's
#   scripts/run_tests.sh chat web   single suites of the brain
# Nothing real is touched: settings, secrets, data, notes and logs are throwaway ones, and no model is asked anything. A suite that
# needs something this computer doesn't have (Chromium, the voice model, an Android emulator) says that it was skipped.
set -euo pipefail
cd "$(dirname "$0")/.."
export PY=${PY:-$PWD/.venv/bin/python}
DESK_PY=${DESK_PY:-$HOME/.local/share/cerys/desk-venv/bin/python}
[ -x "$DESK_PY" ] || DESK_PY=$PY
export WORK; WORK=$(mktemp -d "${TMPDIR:-/tmp}/cerys-tests.XXXXXX")
trap 'rm -rf "${WORK:?}"' EXIT
chmod 700 "$WORK"
ulimit -c 0                   # no crash reports: the speech library may crash after its last check, and that would leave its whole memory on the disk each time
export ASSISTANT_MODELS=${ASSISTANT_MODELS:-$PWD/data/models} PYTHONDONTWRITEBYTECODE=1

# The settings the tests were written for: her own engine, and the free preset, where only what can't be undone asks.
sed -E 's|^base_url = .*|base_url = "http://127.0.0.1:8191/v1"|; s|^key_file = .*|key_file = "~/.config/cerys/engine.env"|; s|^mode = "moderate"|mode = "free"|; s|^unload_ollama_model = .*|unload_ollama_model = "another-model"|; s|^slots = .*|slots = ["one", "two", "three"]|' \
  config/settings.toml > "$WORK/settings.toml"
printf 'token = "%s"\nallowed_logins = ["someone@example"]\n' "$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')" > "$WORK/secrets.toml"
export ASSISTANT_SETTINGS="$WORK/settings.toml" ASSISTANT_SECRETS="$WORK/secrets.toml"

why_not() {
  case $1 in
    android) command -v emulator >/dev/null && [ -n "${ANDROID_TESTS:-}" ] || echo "set ANDROID_TESTS=1 with an emulator running" ;;
    tts|voice) [ -s "$ASSISTANT_MODELS/kokoro-v1.0.onnx" ] || echo "the voice model isn't here (scripts/setup_server.sh gets it)" ;;
    *_page|phone_brain|look) command -v chromium >/dev/null || command -v google-chrome >/dev/null || echo "no Chromium" ;;
  esac
}
suite() {
  local name=$1 own="$WORK/$1" missing
  missing=$(why_not "$name")
  [ -z "$missing" ] || { echo "skipped  $name: $missing"; return 0; }
  mkdir -p "$own/tmp" "$own/state"
  if TMPDIR="$own/tmp" ASSISTANT_DATA_DIR="$own/data" ASSISTANT_WORKSPACE="$own/workspace" CERYS_APP_PEER_DIR="$own/peers" XDG_STATE_HOME="$own/state" \
     timeout 300 "$PY" "scripts/test_$name.py" > "$own.txt" 2>&1 || grep -qE '^([0-9]+)/\1 passed' "$own.txt"; then   # the speech library may crash after the last check
    echo "ok       $name"
  else
    echo "FAILED   $name"; grep -aE '^FAIL|Error' "$own.txt" | head -12 | cut -c1-300; touch "$WORK/failed"
  fi
}
DESK_PARTS=4
desk_part() {      # every fourth test file, with folders of its own
  local own="$WORK/desk$1" files=() all=(desk/tests/test_*.py) i
  for i in "${!all[@]}"; do [ $((i % DESK_PARTS)) != "$1" ] || files+=("${all[$i]#desk/}"); done
  mkdir -p "$own"
  (cd desk && CERYS_UNLOAD_OLLAMA_MODEL=another-model CERYS_DESK_CONFIG_DIR="$own/config" CERYS_USER_MEMORY="$own/memory.md" CERYS_APP_PEER_DIR="$own/peers" CERYS_VOICE_FILE="$own/voice.json" \
      CERYS_ENGINE_CONFIG="$own/engine.json" "$DESK_PY" -m pytest -q -p no:cacheprovider "${files[@]}") > "$own.txt" 2>&1 || touch "$own.failed"
}
desk() {
  local i pids=()
  for ((i = 0; i < DESK_PARTS; i++)); do desk_part "$i" & pids+=($!); done
  wait "${pids[@]}"
  if compgen -G "$WORK/desk*.failed" > /dev/null; then
    touch "$WORK/failed"; echo "FAILED   desk"          # noted first: a grep that finds nothing ends this function
    grep -haE '^(FAILED|ERROR|E  )' "$WORK"/desk?.txt | head -40 | cut -c1-300 || for i in "$WORK"/desk*.failed; do tail -n 15 "${i%.failed}.txt" | cut -c1-300; done
  else
    echo "ok       desk: $(tail -qn1 "$WORK"/desk?.txt | grep -oE '^[0-9]+ passed' | awk '{n += $1} END {print n}') passed"
  fi
}
words() {      # how her words become a page: the same file on the phone and in the app
  if ! command -v node >/dev/null; then echo "skipped  words: no Node"
  elif node --test scripts/test_words.mjs > "$WORK/words.txt" 2>&1; then echo "ok       words"
  else touch "$WORK/failed"; echo "FAILED   words"; grep -E "not ok|Error" "$WORK/words.txt" | head -8 || tail -n 15 "$WORK/words.txt"; fi
}
export -f suite why_not

names=() with_desk=
case ${1:-all} in
  all) with_desk=1; mapfile -t names < <(ls scripts/test_*.py | sed -E 's|.*/test_(.*)\.py|\1|') ;;
  brain) mapfile -t names < <(ls scripts/test_*.py | sed -E 's|.*/test_(.*)\.py|\1|') ;;
  desk) with_desk=1 ;;
  *) names=("$@") ;;
esac
[ -z "$with_desk" ] || desk &
[ "${1:-all}" != all ] || words
[ ${#names[@]} = 0 ] || printf '%s\n' "${names[@]}" | xargs -P "${JOBS:-6}" -I{} bash -c 'suite {}'
wait
[ ! -e "$WORK/failed" ] || exit 1
echo "all of Cerys's tests: OK"
