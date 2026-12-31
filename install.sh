#!/usr/bin/env bash
# Sets Cerys up for you, out of the folder this file is in. Any Linux; no root.
#
#   ./install.sh                     asks what you want, says what it will do, then does it
#   ./install.sh --check             only looks: what is here, what is missing, and the command that gets it
#   ./install.sh --yes               no questions: everything but the parts marked "extra"
#   ./install.sh --without voice     leave a part out (again for more); --with kernel adds an extra one
#   ./install.sh --remove            takes the programs off again; what she knows stays
#
# Cerys herself (her brain and the terminal) is always there. The parts you can choose:
#   app          the desktop app: planner, agents, editor and more
#   search       web search through a SearXNG of your own (needs Docker)
#   voice        her voice: Kokoro TTS and pinned Whisper speech model (about 800 MB)
#   think-tank   questions that are researched and argued over
#   kernel       extra: approvals, the plugin sandbox and the audit trail (compiles for a few minutes; needs gcc)
#   window       extra: the app as a window of its own instead of in your browser (compiles for a few minutes; needs Rust and WebKitGTK)
# In a release's archive the kernel, the window, the editor and the app's pages are finished already. Then the last two aren't extras, and nothing is compiled.
# Your phone needs no part: it opens a page of her brain. The guide (docs/INSTALL.md) says how.
#
# It writes in this folder, ~/.local/share/cerys, ~/.config/cerys, ~/.config/systemd/user, ~/.local/bin and your menu, and nowhere else.
# It downloads from: PyPI, GitHub, npm, nodejs.org, nim-lang.org, docker.io, and (only for the voice part) Hugging Face/GitHub pinned models.
# It sends nothing about you.
# It never uses sudo without asking; with --yes it doesn't use it at all, unless you add --packages.
# You can run it again: it does what is missing and leaves the rest.
set -euo pipefail

set -E; trap 'echo "install: stopped at line $LINENO, and that is a bug; please open an issue with what stands above" >&2' ERR
ROOT=$(cd "$(dirname "$(readlink -f "$0")")" && pwd)
SHARE="$HOME/.local/share/cerys"
TOOLS="$SHARE/tools"
DESK_VENV="$SHARE/desk-venv"
BIN="${XDG_BIN_HOME:-$HOME/.local/bin}"
UNITS="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
MENU="${XDG_DATA_HOME:-$HOME/.local/share}/applications/com.heycerys.app.desktop"
UNIT="$UNITS/cerys.service"

# Tools that a distribution may not have, or only an old one of: one exact version each, checked before it is used, for Cerys alone.
UV_VERSION=0.13.15
UV_SHA_x86_64=0bfe1e1319fcf977189b2cae1e39de6525f9412714a580b5c6d209d03e7dceab
UV_SHA_aarch64=9c7ffc5ef480251577f6388ef1c09b5d717a61df5b23bdbd03ebf63ee9102767
NODE_VERSION=22.24.0
NODE_SHA_x86_64=d97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2
NODE_SHA_aarch64=2c80687029b236cb3db838be270e061391b6cee0bf32ac9aa303a3f15c405152
NIM_VERSION=2.2.14
NIM_SHA_x86_64=c1cbd106f9ff0c856e38abebd0ac9503c23aa3393174fcfc3307ee3b2bfe909a

CHOICES=(app search voice think-tank)
EXTRAS=(kernel window)
declare -A WANT=([app]=1 [search]=1 [voice]=1 [think-tank]=1 [kernel]= [window]=)
DO=install YES= PACKAGES= LOGIN="${ASSISTANT_LOGIN:-}"

if [ -t 1 ]; then B=$'\e[1m' D=$'\e[2m' R=$'\e[31m' G=$'\e[32m' Y=$'\e[33m' N=$'\e[0m'; else B='' D='' R='' G='' Y='' N=''; fi
step() { printf '\n%s%s%s\n' "$B" "$*" "$N"; }
ok() { printf '  %sok%s    %s\n' "$G" "$N" "$*"; }
miss() { printf '  %s--%s    %s\n' "$Y" "$N" "$*"; }
note() { printf '        %s\n' "$*"; }
die() { printf '%sinstall: %s%s\n' "$R" "$*" "$N" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }
ask() {                       # ask "question" y|n : yes or no, with the answer that Enter gives
  [ -n "$YES" ] && { [ "$2" = y ]; return; }
  local a hint='[y/N]'; [ "$2" = y ] && hint='[Y/n]'
  read -r -p "  $1 $hint " a < /dev/tty || a=
  case "${a:-$2}" in [Yy]*) return 0 ;; *) return 1 ;; esac
}
# A release's archive has finished programs in it, and this list of them with their sums. A clone has neither, and compiles as always.
MADE="$ROOT/ready-made.txt"
made() {                      # made FILE: it is in the archive, whole, and was built for a system like this one
  [ -f "$MADE" ] || return 1
  local arch glibc here; read -r _ _ arch glibc < "$MADE"
  here=$(getconf GNU_LIBC_VERSION 2>/dev/null) || return 1
  [ "$arch" = "$(uname -m)" ] && [ "$(printf '%s\n' "$glibc" "${here##* }" | sort -V | head -1)" = "$glibc" ] || return 1
  (cd "$ROOT" && grep -F "  $1" "$MADE" | sha256sum --check --status 2>/dev/null)
}
made_dist() {                 # made_dist: every prebuilt page file is listed in ready-made.txt and matches its sum
  [ -f "$MADE" ] || return 1
  local arch glibc here; read -r _ _ arch glibc < "$MADE"
  here=$(getconf GNU_LIBC_VERSION 2>/dev/null) || return 1
  [ "$arch" = "$(uname -m)" ] && [ "$(printf '%s\n' "$glibc" "${here##* }" | sort -V | head -1)" = "$glibc" ] || return 1
  [ -n "$(find "$ROOT/apps/cockpit/ui/dist" -type f -print -quit 2>/dev/null)" ] || return 1
  local listed present
  listed=$(grep -cF "  apps/cockpit/ui/dist/" "$MADE" 2>/dev/null || true)
  present=$(find "$ROOT/apps/cockpit/ui/dist" -type f | wc -l)
  [ "$listed" = "$present" ] || return 1
  (cd "$ROOT" && grep -F "  apps/cockpit/ui/dist/" "$MADE" | sha256sum --check --status 2>/dev/null)
}
install_hooks() {
  if [ -d "$ROOT/.git" ] && [ -d "$ROOT/assistant/.githooks" ] && have git; then
    git -C "$ROOT" config core.hooksPath assistant/.githooks 2>/dev/null && ok "her hooks: secrets and private strings are checked before a commit"
  fi
}
starts() { made "$1" && "$ROOT/$1" --version >/dev/null 2>&1; }
KERNEL=cerys-kernel/bin/cerysd WINDOW=apps/cockpit/src-tauri/target/release/cerys-cockpit
! made "$KERNEL" || WANT[kernel]=1
! made "$WINDOW" || WANT[window]=1
part() { [ -n "${WANT[$1]+x}" ] || die "there is no part called '$1' (${CHOICES[*]} ${EXTRAS[*]})"; WANT[$1]=$2; }

while [ $# -gt 0 ]; do
  case $1 in
    --check) DO=check ;;
    --remove) DO=remove ;;
    --yes|-y) YES=1 ;;
    --packages) PACKAGES=1 ;;
    --with) part "${2:-}" 1; shift ;;
    --without) part "${2:-}" ''; shift ;;
    --login) LOGIN=${2:-}; shift ;;
    -h|--help) sed -n '2,/^set -euo/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "I don't know $1 (--help)" ;;
  esac
  shift
done

[ "$(uname -s)" = Linux ] || die "this one is for Linux"
[ "$(id -u)" != 0 ] || die "run it as yourself, not as root: she works with your rights, and with no more"
[[ "$ROOT" =~ ^[A-Za-z0-9_./@+-]+$ ]] || die "the folder $ROOT has a space or an unusual letter in its name; the services can't start from there"
ARCH=$(uname -m); [ "$ARCH" = arm64 ] && ARCH=aarch64
[ -t 0 ] || [ -n "$YES" ] || [ "$DO" = check ] || [ -r /dev/tty ] || die "nobody is here to answer: use --yes"
umask 022

# -- what the system has ---------------------------------------------------------------------------------
manager() { for m in apt-get dnf pacman zypper apk xbps-install; do have "$m" && { echo "$m"; return; }; done; echo none; }
MANAGER=$(manager)
library() { { ldconfig -p 2>/dev/null || /sbin/ldconfig -p 2>/dev/null; } | grep -F "$1" >/dev/null; }
sodium() { { ldconfig -p 2>/dev/null || /sbin/ldconfig -p 2>/dev/null; } | grep -q 'libsodium\.so' || compgen -G '/usr/lib*/libsodium.so*' >/dev/null || compgen -G '/usr/lib/*/libsodium.so*' >/dev/null; }
docker_works() { have docker && docker info >/dev/null 2>&1; }
need() {                      # the names that are missing here: command, its package for apt, dnf, pacman, zypper
  local rows=(
    "curl curl curl curl curl" "find findutils findutils findutils findutils" "tar tar tar tar tar" "xz xz-utils xz xz xz" "git git git git git"
    "ffmpeg ffmpeg ffmpeg-free ffmpeg ffmpeg" "bwrap bubblewrap bubblewrap bubblewrap bubblewrap" "rg ripgrep ripgrep ripgrep ripgrep"
    "tmux tmux tmux tmux tmux" "pdftotext poppler-utils poppler-utils poppler poppler-tools")
  local column row cells
  case $MANAGER in apt-get) column=1 ;; dnf) column=2 ;; pacman) column=3 ;; zypper) column=4 ;; *) column=0 ;; esac
  for row in "${rows[@]}"; do
    read -r -a cells <<< "$row"
    have "${cells[0]}" || echo "${cells[$column]}"
  done
  sodium || case $MANAGER in apt-get) echo libsodium23 ;; zypper) echo libsodium26 ;; *) echo libsodium ;; esac
  if [ -n "${WANT[window]}" ] && made "$WINDOW" && ! library libwebkit2gtk-4.1.so.0; then
    case $MANAGER in apt-get) echo libwebkit2gtk-4.1-0 ;; dnf) echo webkit2gtk4.1 ;; pacman) echo webkit2gtk-4.1 ;; zypper) echo libwebkit2gtk-4_1-0 ;; *) echo "WebKitGTK 4.1" ;; esac
  fi
  if [ -n "${WANT[kernel]}" ] && made "$KERNEL"; then
    library libsqlite3.so.0 || case $MANAGER in apt-get|zypper) echo libsqlite3-0 ;; dnf) echo sqlite-libs ;; *) echo sqlite ;; esac
  elif [ -n "${WANT[kernel]}" ]; then
    have gcc || echo gcc
    if [ ! -e /usr/include/sodium.h ] || [ ! -e /usr/include/sqlite3.h ]; then
      case $MANAGER in apt-get) echo "libsodium-dev libsqlite3-dev libc6-dev" ;; dnf) echo "libsodium-devel sqlite-devel" ;; pacman) echo "libsodium sqlite" ;; zypper) echo "libsodium-devel sqlite3-devel" ;; *) echo "the headers of libsodium and sqlite" ;; esac
    fi
  fi
}
get_line() {
  case $MANAGER in
    apt-get) echo "sudo apt-get install -y $*" ;; dnf) echo "sudo dnf install -y $*" ;; pacman) echo "sudo pacman -S --needed --noconfirm $*" ;;
    zypper) echo "sudo zypper install -y $*" ;; *) echo "get these with your system's package manager: $*" ;;
  esac
}
sandbox_works() { have bwrap && bwrap --unshare-user --unshare-pid --ro-bind / / true 2>/dev/null; }
models() { curl -fsS --max-time 3 http://127.0.0.1:11434/api/tags 2>/dev/null | tr ',{' '\n\n' | sed -n 's/^"name":"\([^"]*\)".*/\1/p' || true; }       # nobody there is an answer too
user_services() { have systemctl && systemctl --user show-environment >/dev/null 2>&1; }
setting() { sed -n "s/^$1 = \"\(.*\)\".*/\1/p" "$ROOT/assistant/config/settings.toml" | head -1; }

look() {
  step "This computer"
  # shellcheck source=/dev/null
  ok "$( (. /etc/os-release 2>/dev/null && echo "${PRETTY_NAME:-Linux}") || echo Linux), $ARCH"
  local missing; missing=$(need | tr '\n' ' ')
  if [ -z "${missing// /}" ]; then ok "all the system programs she needs"; else miss "not here yet: $missing"; note "$(get_line $missing)"; fi
  if user_services; then ok "systemd starts her by itself"; else miss "no systemd for users: you start her by hand (it says how at the end)"; fi
  if sandbox_works; then ok "her commands can be shut in a sandbox"
  elif have bwrap; then
    miss "this system doesn't allow sandboxes, so her commands would run with all your rights"
    [ -d /etc/apparmor.d ] && note "Ubuntu: docs/INSTALL.md, \"Ubuntu 24.04 needs two more things\""
  fi
  if [ -n "${WANT[search]}" ]; then
    if docker_works; then ok "Docker, for web search"
    elif have docker; then miss "Docker is here, but you may not use it or it isn't running: no web search until you may (docs/INSTALL.md, \"On Ubuntu\")"
    else miss "no Docker: she works, but can't search the web"; fi
  fi
  local found; found=$(models | tr '\n' ' ')
  if [ -n "$found" ]; then ok "models in Ollama: $found"; else miss "no model found at 127.0.0.1:11434; she needs one (docs/INSTALL.md, part 2)"; fi
}

# -- what is there already belongs to somebody -------------------------------------------------------------
ours() {                      # a file that this script made, for this folder
  [ -f "$1" ] && { grep -qF "$ROOT/" "$1" || grep -qxF "X-Cerys-Folder=$ROOT" "$1"; } 2>/dev/null
}
strangers() {
  local f
  if [ -e "$UNIT" ] && ! ours "$UNIT"; then echo "$UNIT"; fi
  for f in cerys cerys-desktop; do
    if [ -L "$BIN/$f" ]; then [[ "$(readlink -f "$BIN/$f")" == "$ROOT"/* ]] || echo "$BIN/$f"
    elif [ -e "$BIN/$f" ] && ! ours "$BIN/$f"; then echo "$BIN/$f"; fi
  done
}

# -- tools of her own ----------------------------------------------------------------------------------------
fetch() {                     # fetch URL SHA256 FOLDER: unpacked there, or nothing
  local file; file=$(mktemp "$TOOLS/.get.XXXXXX")
  curl -fL --proto '=https' --retry 3 --silent --show-error -o "$file" "$1" || { rm -f "$file"; die "couldn't download $1"; }
  echo "$2  $file" | sha256sum --check --quiet >/dev/null 2>&1 || { rm -f "$file"; die "$1 isn't what it should be (its checksum is wrong); nothing of it was used"; }
  rm -rf "${3:?}.new"; mkdir -p "$3.new"
  tar -xf "$file" -C "$3.new" --strip-components=1
  rm -f "$file"; rm -rf "${3:?}"; mv "$3.new" "$3"
}
pinned() { local v="$1_SHA_$ARCH"; [ -n "${!v:-}" ] || die "there is no $1 for $ARCH that this script knows; install it yourself, then run this again"; echo "${!v}"; }
get_uv() {
  UV=$TOOLS/uv-$UV_VERSION/uv
  [ -x "$UV" ] || fetch "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$ARCH-unknown-linux-gnu.tar.gz" "$(pinned UV)" "$TOOLS/uv-$UV_VERSION"
}
get_node() {
  if have node && have npm && [ "$(node -p 'process.versions.node.split(".")[0]')" -ge 22 ]; then return; fi
  local a=x64; [ "$ARCH" = aarch64 ] && a=arm64
  [ -x "$TOOLS/node-$NODE_VERSION/bin/node" ] || fetch "https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-linux-$a.tar.xz" "$(pinned NODE)" "$TOOLS/node-$NODE_VERSION"
  PATH="$TOOLS/node-$NODE_VERSION/bin:$PATH"
}
get_nim() {
  if have nim && nim --version | grep -q "Version $NIM_VERSION"; then return; fi
  [ -x "$TOOLS/nim-$NIM_VERSION/bin/nim" ] || fetch "https://nim-lang.org/download/nim-$NIM_VERSION-linux_x64.tar.xz" "$(pinned NIM)" "$TOOLS/nim-$NIM_VERSION"
  PATH="$TOOLS/nim-$NIM_VERSION/bin:$PATH"
}
quietly() {                   # quietly WHAT COMMAND...: the output only when it fails
  local what=$1 log; shift; log=$(mktemp "$TOOLS/.log.XXXXXX")
  if "$@" > "$log" 2>&1; then rm -f "$log"; ok "$what"; else tail -25 "$log" >&2; rm -f "$log"; die "$what: that didn't work (above is why). Nothing else was changed; you can run this again."; fi
}
wrapper() {                   # wrapper NAME LINE...: a small command in ~/.local/bin
  local name=$1; shift; mkdir -p "$BIN"; rm -f "$BIN/$name"
  printf '#!/bin/sh\n# made by %s/install.sh\n%s\n' "$ROOT" "$*" > "$BIN/$name"; chmod 755 "$BIN/$name"
}

# -- the parts -------------------------------------------------------------------------------------------------
do_brain() {
  step "Her brain"
  local extra=(); [ -z "${WANT[voice]}" ] || extra+=(--extra voice)
  quietly "her Python and its packages" "$UV" sync --frozen --managed-python --no-dev ${extra[@]+"${extra[@]}"} --project "$ROOT/assistant"
  local without=(); [ -n "${WANT[search]}" ] || without+=(search); [ -n "${WANT[voice]}" ] || without+=(voice)
  (umask 077; PATH="$ROOT/assistant/.venv/bin:$PATH" ASSISTANT_LOGIN="$LOGIN" WITHOUT="${without[*]:-}" quietly "her access token${WANT[search]:+, web search}${WANT[voice]:+, her voice}" "$ROOT/assistant/scripts/setup_server.sh")
  if [ "$ROOT" != "$HOME/cerys" ]; then sed -i "s|\"~/cerys/assistant/desk/cerys\"|\"$ROOT/assistant/desk/cerys\"|" "$ROOT/assistant/config/settings.toml"; fi
}
do_terminal() {
  step "The terminal"
  [ -x "$DESK_VENV/bin/python" ] || quietly "its Python" "$UV" venv --managed-python --python 3.13 "$DESK_VENV"
  quietly "its packages" "$UV" pip install --python "$DESK_VENV/bin/python" --require-hashes -r "$ROOT/assistant/desk/requirements.pinned.txt"
  mkdir -p "$BIN"; ln -sfn "$ROOT/assistant/desk/cerys" "$BIN/cerys"; ok "the command: cerys"
}
do_app() {
  step "The app"
  if [ -f "$MADE" ] && [ -f "$ROOT/apps/cockpit/ui/dist/index.html" ]; then
    # In an archive the pages come prebuilt: verify them against ready-made.txt (never trust by timestamp alone).
    made_dist || die "the prebuilt pages don't match ready-made.txt; this archive is damaged or was changed"
    ok "its pages are built (checked against the archive list)"
  elif [ -f "$ROOT/apps/cockpit/ui/dist/index.html" ] && [ -z "$(find "$ROOT/apps/cockpit/ui/src" -newer "$ROOT/apps/cockpit/ui/dist/index.html" -type f -print -quit)" ]; then
    ok "its pages are built"
  else
    get_node
    quietly "what its pages are built with" npm --prefix "$ROOT/apps/cockpit/ui" ci --ignore-scripts --no-audit --no-fund --no-update-notifier
    quietly "its pages" npm --prefix "$ROOT/apps/cockpit/ui" run build
  fi
  wrapper cerys-desktop "exec \"$DESK_VENV/bin/python\" \"$ROOT/bin/cerys-desktop\" \"\$@\""; ok "the command: cerys-desktop"
}
do_window() {
  step "A window of its own"
  if starts "$WINDOW"; then ok "it is in this archive, finished"; return; fi
  have cargo || die "the window needs Rust (rustup.rs) and the headers of WebKitGTK 4.1; without them, leave it out: the app opens in your browser"
  get_node
  quietly "the window" "$DESK_VENV/bin/python" "$ROOT/bin/cerys-desktop" cockpit --build --release
}
menu() {
  local run terminal=false
  if [ -n "${WANT[window]}" ] || ! made "$WINDOW" && [ -n "$(find "$ROOT/apps/cockpit/src-tauri/target" -maxdepth 2 -name cerys-cockpit -type f -perm -u+x -print -quit 2>/dev/null)" ]; then run="$BIN/cerys-desktop cockpit"
  else     # in the browser: a small terminal shows that it runs, and closing it ends it
    terminal=true
    run="env CERYS_APP_PYTHON=$DESK_VENV/bin/python CERYS_APP_DESK_DIR=$ROOT/assistant/desk CERYS_APP_DESK=$ROOT/assistant/desk/cerys $DESK_VENV/bin/python $ROOT/apps/cockpit/gateway.py"
  fi
  if [ "$terminal" = true ]; then set -- --terminal; else set --; fi
  quietly "her place in the menu" "$DESK_VENV/bin/python" "$ROOT/bin/cerys-desktop" menu --exec "$run" "$@"
}
do_kernel() {
  step "The kernel"
  if starts "$KERNEL"; then ok "approvals, sandbox and audit trail: in this archive, finished"; return; fi
  have gcc || die "the finished kernel doesn't start on this system, and compiling it needs gcc; without it, leave it out: --without kernel"
  get_nim
  (cd "$ROOT/cerys-kernel" && quietly "approvals, sandbox and audit trail" nim c -d:release --hints:off --nimcache:"$TOOLS/nimcache" -o:bin/cerysd src/cerysd.nim)
  rm -rf "${TOOLS:?}/nimcache"
}
do_think_tank() {
  step "The Think Tank"
  quietly "its Python and packages" "$UV" sync --frozen --managed-python --project "$ROOT/think-tank"
  if [ -s "${CERYS_CONFIG_DIR:-$HOME/.config/cerys}/keys/thinktank.key" ]; then ok "its key for her model"
  else quietly "a key for her model that opens nothing else" "$ROOT/assistant/.venv/bin/python" "$ROOT/assistant/scripts/model_keys.py" add thinktank; fi
}
do_service() {
  step "Starting her"
  if user_services; then
    mkdir -p "$UNITS"
    sed "s|%h/cerys/|$ROOT/|g" "$ROOT/assistant/systemd/cerys.service" > "$UNIT"
    systemctl --user daemon-reload
    systemctl --user enable --quiet cerys
    systemctl --user restart cerys
    local i
    for i in $(seq 60); do curl -s -o /dev/null --max-time 2 http://127.0.0.1:8190/ && { ok "she is awake, on 127.0.0.1:8190"; return; }; sleep 1; done
    miss "she doesn't answer yet. Check the installer output above and: systemctl --user status cerys"
  else
    wrapper cerys-brain "cd \"$ROOT/assistant\" && umask 077 && ASSISTANT_DATA_DIR=\"\$HOME/.local/share/cerys/data\" ASSISTANT_WORKSPACE=\"\$HOME/.local/share/cerys/workspace\" CERYS_APP_PEER_DIR=\"\$HOME/.local/share/cerys/peers\" CERYS_DESK_CACHE=\"\$HOME/.cache/cerys\" exec .venv/bin/uvicorn server.app:app --host 127.0.0.1 --port 8190 --proxy-headers --forwarded-allow-ips 127.0.0.1"
    ok "start her with: cerys-brain"
  fi
}

# -- taking it off ----------------------------------------------------------------------------------------------
remove() {
  step "Taking Cerys off"
  ask "Remove her programs, services and commands? What she knows stays." y || exit 0
  if ours "$UNIT"; then
    user_services && systemctl --user disable --now --quiet cerys 2>/dev/null || true
    rm -f "$UNIT"; user_services && systemctl --user daemon-reload || true
    ok "her service"
  fi
  local f
  if [ -x "$BIN/cerys-desktop" ] && ours "$BIN/cerys-desktop"; then "$BIN/cerys-desktop" cockpit --stop >/dev/null 2>&1 || true; fi
  for f in cerys cerys-desktop cerys-brain; do
    if [ -L "$BIN/$f" ] && [[ "$(readlink -f "$BIN/$f")" == "$ROOT"/* ]] || ours "$BIN/$f"; then rm -f "$BIN/$f"; ok "the command $f"; fi
  done
  if ours "$MENU"; then rm -f "$MENU" "$(dirname "$(dirname "$MENU")")"/icons/hicolor/*/apps/com.heycerys.app.png; ok "her place in the menu"; fi
  rm -rf "$ROOT/assistant/.venv" "$ROOT/think-tank/.venv" "$ROOT/apps/cockpit/ui/node_modules" "$DESK_VENV" "$TOOLS"
  ok "her Pythons and tools"
  if docker_works && docker ps -a --format '{{.Names}}' | grep -qx cerys-searxng && ask "Remove the search engine (the container cerys-searxng) too?" y; then docker rm -f cerys-searxng >/dev/null && ok "web search"; fi
  step "Still here, because it is yours"
  for f in "$SHARE" "$HOME/.config/cerys" "$HOME/.cache/cerys" "$HOME/.local/state/cerys-desktop" "$HOME/.config/cerys-desktop" "$ROOT/assistant/config/secrets.toml" "$ROOT/think-tank/data" "$ROOT/think-tank/reports"; do
    if [ -e "$f" ]; then note "$f"; fi
  done
  note "Delete these and your conversations, memory, notes and calendar are gone for good."
}

# -- go -----------------------------------------------------------------------------------------------------------
[ "$DO" != remove ] || { remove; exit 0; }
[ -f "$ROOT/assistant/uv.lock" ] || die "$ROOT isn't a copy of Cerys"
OTHERS=$(strangers)
if [ "$DO" = check ]; then
  look
  [ -z "$OTHERS" ] || { step "In the way"; for f in $OTHERS; do miss "$f belongs to another copy of Cerys or another program"; done; }
  exit 0
fi
[ -z "$OTHERS" ] || die "there is another Cerys here, or something else with that name; nothing was changed:
$(printf '  %s\n' $OTHERS)
Take that one off first."

printf '%sCerys%s: a private assistant on your own computer.\n' "$B" "$N"
if [ -z "$YES" ]; then
  step "What would you like? (Cerys herself and the terminal are always there)"
  for p in "${CHOICES[@]}" "${EXTRAS[@]}"; do
    about=$(sed -n "s/^#   $p  *\(.*\)/\1/p" "$0" | head -1)
    if { [ "$p" = kernel ] && made "$KERNEL"; } || { [ "$p" = window ] && made "$WINDOW"; }; then about=${about#extra: }; about=${about% (compiles*}; fi
    if ask "$p: $about?" "$([ -n "${WANT[$p]}" ] && echo y || echo n)"; then WANT[$p]=1; else WANT[$p]=; fi
  done
fi
[ -z "${WANT[window]}" ] || WANT[app]=1
look
MISSING=$(need | tr '\n' ' ')
if [ -n "${MISSING// /}" ]; then
  line=$(get_line $MISSING)
  case $line in sudo*) ;; *) die "$line" ;; esac
  if [ -n "$PACKAGES" ] || { [ -z "$YES" ] && ask "Run this now? It asks for your password.  $line" y; }; then
    [ "$MANAGER" != apt-get ] || sudo apt-get update
    $line || die "the system programs couldn't be installed"
    left=$(need | tr '\n' ' '); [ -z "${left// /}" ] || die "still missing: $left"
  else die "run this first, then ./install.sh again:
  $line"; fi
fi
if [ -n "${WANT[search]}" ] && ! docker_works; then WANT[search]=; fi
if [ -z "$LOGIN" ] && ! grep -qs '^allowed_logins' "$ROOT/assistant/config/secrets.toml"; then
  if [ -z "$YES" ]; then read -r -p "  The name you log in to Tailscale with, for your phone (Enter if you don't use it): " LOGIN < /dev/tty || true; fi
  LOGIN=${LOGIN:-$USER@this-computer}
fi

(umask 077; mkdir -p "$SHARE" "$TOOLS"); chmod 700 "$SHARE"
step "Getting ready"
install_hooks
get_uv; ok "uv $UV_VERSION, for her Pythons"
do_brain
do_terminal
[ -z "${WANT[app]}" ] || do_app
[ -z "${WANT[window]}" ] || do_window
[ -z "${WANT[app]}" ] || menu
[ -z "${WANT[kernel]}" ] || do_kernel
[ -z "${WANT[think-tank]}" ] || do_think_tank
do_service

step "Ready"
MODEL=$(setting name)
if ! models | grep -qx "$MODEL"; then
  if [ -n "$(models)" ]; then note "${B}Choose a model.${N} She found some in Ollama."; else note "${B}A model is still missing.${N} With Ollama: ollama pull $MODEL"; fi
  note "Any other model you have works too: /model in the terminal, or Settings > Models in the app, lists them and tests the one you choose."
fi
case ":$PATH:" in *":$BIN:"*) ;; *) note "$BIN isn't in your PATH yet. Add to your shell's settings: export PATH=\"$BIN:\$PATH\"" ;; esac
note "In a terminal:   cerys"
if [ -n "${WANT[app]}" ]; then
  if [ -z "$YES" ] && [ -t 0 ] && "$BIN/cerys-desktop" auth status 2>/dev/null | grep -qiE "no (local )?login|not (set|configured|enrolled)"; then "$BIN/cerys-desktop" auth set-password || true; fi
  note "The app:         Cerys Desktop in your menu. Choose its password first: cerys-desktop auth set-password"
fi
note "On your phone:   docs/INSTALL.md, part 6"
note "A backup:        assistant/.venv/bin/python assistant/scripts/backup.py make FOLDER"
note "Take it off:     ./install.sh --remove"
