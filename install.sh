#!/usr/bin/env bash
# Sets Cerys up for you, out of the folder this file is in. Any Linux; no root.
#
#   ./install.sh                     asks what you want, says what it will do, then does it
#   ./install.sh --check             only looks: what is here, what is missing, and the command that gets it
#   ./install.sh --yes               no questions: everything but the parts marked "extra"
#   ./install.sh --cli-only          only her brain and the terminal agent (no desktop app or extras)
#   ./install.sh --without voice     leave a part out (again for more); --with kernel adds an extra one
#   ./install.sh --force             replace commands/service from another copy of Cerys (for moves/upgrades)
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

TMPFILES=()
cleanup() {
  local f
  for f in "${TMPFILES[@]:-}"; do
    [ -n "$f" ] && rm -f "$f" 2>/dev/null || true
  done
}
on_int() {
  cleanup
  printf '\ninstall: stopped by user. Run ./install.sh again anytime — it picks up where it left off.\n' >&2
  exit 130
}
trap cleanup EXIT
trap on_int INT TERM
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
DO=install YES= PACKAGES= FORCE= CLI_ONLY= LOGIN="${ASSISTANT_LOGIN:-}" SEARCH_SKIPPED=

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
made_arch_ok() {
  [ -f "$MADE" ] || return 1
  local arch glibc here
  read -r _ _ arch glibc < "$MADE" || return 1
  [ -n "$arch" ] && [ -n "$glibc" ] || return 1
  here=$(getconf GNU_LIBC_VERSION 2>/dev/null) || return 1
  [ "$arch" = "$(uname -m)" ] && [ "$(printf '%s\n' "$glibc" "${here##* }" | sort -V | head -1)" = "$glibc" ]
}
made() {                      # made FILE: it is in the archive, whole, and was built for a system like this one
  made_arch_ok || return 1
  local line
  line=$(awk -v f="$1" 'NF == 2 && $2 == f { print $1 "  " $2 }' "$MADE" 2>/dev/null)
  [ -n "$line" ] || return 1
  (cd "$ROOT" && printf '%s\n' "$line" | sha256sum --check --status 2>/dev/null)
}
made_dist() {                 # made_dist: every prebuilt page file is listed in ready-made.txt and matches its sum
  made_arch_ok || return 1
  [ -n "$(find "$ROOT/apps/cockpit/ui/dist" -type f -print -quit 2>/dev/null)" ] || return 1
  local lines listed present
  lines=$(awk 'NF == 2 && index($2, "apps/cockpit/ui/dist/") == 1 { print $1 "  " $2 }' "$MADE" 2>/dev/null)
  [ -n "$lines" ] || return 1
  listed=$(printf '%s\n' "$lines" | wc -l)
  present=$(find "$ROOT/apps/cockpit/ui/dist" -type f | wc -l)
  [ "$listed" = "$present" ] || return 1
  (cd "$ROOT" && printf '%s\n' "$lines" | sha256sum --check --status 2>/dev/null)
}
install_hooks() {
  if [ -d "$ROOT/.git" ] && [ -d "$ROOT/assistant/.githooks" ] && have git; then
    if git -C "$ROOT" config core.hooksPath assistant/.githooks 2>/dev/null; then
      ok "her hooks: secrets and private strings are checked before a commit"
    fi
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
    --force) FORCE=1 ;;
    --cli-only) CLI_ONLY=1; for p in "${CHOICES[@]}" "${EXTRAS[@]}"; do WANT[$p]=''; done ;;
    --with) [ $# -ge 2 ] || die "--with needs a part name (${CHOICES[*]} ${EXTRAS[*]})"; part "$2" 1; shift ;;
    --without) [ $# -ge 2 ] || die "--without needs a part name (${CHOICES[*]} ${EXTRAS[*]})"; part "$2" ''; [ "$2" != app ] || WANT[window]=''; shift ;;
    --login) [ $# -ge 2 ] || die "--login needs a Tailscale login (e.g. you@github)"; LOGIN=$2; shift ;;
    -h|--help) sed -n '2,/^set -euo/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 0 ;;
    *) die "I don't know $1 (try ./install.sh --help)" ;;
  esac
  shift
done

[ "$(uname -s)" = Linux ] || die "this installer is for Linux"
[ "$(id -u)" != 0 ] || die "run it as yourself, not as root: she works with your rights, and with no more"
[[ "$ROOT" =~ ^[A-Za-z0-9_./@+-]+$ ]] || die "the folder $ROOT has a space or an unusual letter in its name; move Cerys to a simpler path like ~/cerys"
ARCH=$(uname -m); [ "$ARCH" = arm64 ] && ARCH=aarch64
[ -t 0 ] || [ -n "$YES" ] || [ "$DO" = check ] || [ -r /dev/tty ] || die "nobody is here to answer: use --yes"
umask 022

# -- what the system has ---------------------------------------------------------------------------------
manager() { for m in apt-get dnf pacman zypper apk xbps-install; do have "$m" && { echo "$m"; return; }; done; echo none; }
MANAGER=$(manager)
ELEVATE=
if have sudo; then ELEVATE=sudo; elif have doas; then ELEVATE=doas; fi
library() { { ldconfig -p 2>/dev/null || /sbin/ldconfig -p 2>/dev/null; } | grep -F "$1" >/dev/null; }
sodium() { { ldconfig -p 2>/dev/null || /sbin/ldconfig -p 2>/dev/null; } | grep -q 'libsodium\.so' || compgen -G '/usr/lib*/libsodium.so*' >/dev/null || compgen -G '/usr/lib/*/libsodium.so*' >/dev/null; }
docker_works() { have docker && docker info >/dev/null 2>&1; }
need_raw() {                  # the names that are missing here: command, its package for apt, dnf, pacman, zypper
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
  if [ -n "${WANT[window]}" ] && made "$WINDOW"; then
    if ! library libwebkit2gtk-4.1.so.0; then
      case $MANAGER in apt-get) echo libwebkit2gtk-4.1-0 ;; dnf) echo webkit2gtk4.1 ;; pacman) echo webkit2gtk-4.1 ;; zypper) echo libwebkit2gtk-4_1-0 ;; *) echo "WebKitGTK 4.1" ;; esac
    fi
  elif [ -n "${WANT[window]}" ]; then
    have gcc || case $MANAGER in apt-get) echo build-essential ;; pacman) echo base-devel ;; *) echo gcc ;; esac
    if ! { have pkg-config && pkg-config --exists webkit2gtk-4.1 2>/dev/null; }; then
      case $MANAGER in
        apt-get) echo "build-essential"; echo "pkg-config"; echo "libwebkit2gtk-4.1-dev" ;;
        dnf) echo "gcc"; echo "pkgconf-pkg-config"; echo "webkit2gtk4.1-devel" ;;
        pacman) echo "base-devel"; echo "webkit2gtk-4.1" ;;
        zypper) echo "gcc"; echo "pkg-config"; echo "webkit2gtk3-devel" ;;
        *) echo "WebKitGTK 4.1 development headers, pkg-config, and a C compiler" ;;
      esac
    fi
  fi
  if [ -n "${WANT[kernel]}" ] && made "$KERNEL"; then
    library libsqlite3.so.0 || case $MANAGER in apt-get|zypper) echo libsqlite3-0 ;; dnf) echo sqlite-libs ;; *) echo sqlite ;; esac
  elif [ -n "${WANT[kernel]}" ]; then
    have gcc || case $MANAGER in apt-get) echo build-essential ;; pacman) echo base-devel ;; *) echo gcc ;; esac
    if [ ! -e /usr/include/sodium.h ] || [ ! -e /usr/include/sqlite3.h ]; then
      case $MANAGER in
        apt-get) echo "libsodium-dev"; echo "libsqlite3-dev"; echo "libc6-dev" ;;
        dnf) echo "libsodium-devel"; echo "sqlite-devel" ;;
        pacman) echo "libsodium"; echo "sqlite" ;;
        zypper) echo "libsodium-devel"; echo "sqlite3-devel" ;;
        *) echo "the headers of libsodium and sqlite" ;;
      esac
    fi
  fi
}
need() { need_raw | awk 'NF && !seen[$0]++'; }
get_line() {
  local prefix=${ELEVATE:+$ELEVATE }
  case $MANAGER in
    apt-get) echo "${prefix}apt-get install -y $*" ;;
    dnf) echo "${prefix}dnf install -y $*" ;;
    pacman) echo "${prefix}pacman -S --needed --noconfirm $*" ;;
    zypper) echo "${prefix}zypper install -y $*" ;;
    *) echo "get these with your system's package manager: $*" ;;
  esac
}
sandbox_works() { have bwrap && bwrap --unshare-user --unshare-pid --ro-bind / / true 2>/dev/null; }
apparmor_blocks_userns() {
  [ -d /etc/apparmor.d ] && [ "$(cat /proc/sys/kernel/apparmor_restrict_unprivileged_userns 2>/dev/null || echo 0)" = 1 ]
}
models() { curl -fsS --max-time 3 http://127.0.0.1:11434/api/tags 2>/dev/null | tr ',{' '\n\n' | sed -n 's/^"name":"\([^"]*\)".*/\1/p' || true; }       # nobody there is an answer too
user_services() { have systemctl && systemctl --user show-environment >/dev/null 2>&1; }
setting() { sed -n "s/^$1 = \"\(.*\)\".*/\1/p" "$ROOT/assistant/config/settings.toml" | head -1; }
free_mb() { df -Pk "$1" 2>/dev/null | awk 'NR==2 { print int($4 / 1024) }' || true; }

look() {
  step "This computer"
  # shellcheck source=/dev/null
  ok "$( (. /etc/os-release 2>/dev/null && echo "${PRETTY_NAME:-Linux}") || echo Linux), $ARCH"
  local missing; missing=$(need | tr '\n' ' ')
  if [ -z "${missing// /}" ]; then ok "all the system programs she needs"; else miss "not here yet: $missing"; note "$(get_line $missing)"; fi
  if [ -n "${WANT[window]}" ] && ! made "$WINDOW"; then
    if have cargo; then ok "Rust (cargo), to compile the native window"
    else miss "no Rust (cargo): needed to compile the native window (rustup.rs, or use a prebuilt release)"; fi
  fi
  if user_services; then ok "systemd starts her by itself"; else miss "no systemd for users: you start her by hand (it says how at the end)"; fi
  if sandbox_works; then ok "her commands can be shut in a sandbox"
  elif have bwrap; then
    miss "this system blocks user-namespace sandboxes (in careful/moderate mode commands wait until allowed)"
    apparmor_blocks_userns && note "Ubuntu AppArmor fix: docs/INSTALL.md (\"Ubuntu 24.04 needs two more things\")"
  fi
  if [ -n "${WANT[search]}" ]; then
    if docker_works; then ok "Docker, for web search"
    elif have docker; then miss "Docker is here, but isn't running or your user isn't in the docker group: no web search yet"
    else miss "no Docker: she works, but can't search the web yet (add later with ./install.sh --with search)"; fi
  fi
  local found; found=$(models | tr '\n' ' ')
  if [ -n "$found" ]; then ok "models in Ollama: $found"
  elif have ollama; then miss "Ollama is installed, but no model is running at 127.0.0.1:11434 yet"
  elif have llama-server; then ok "llama-server found (she checks port 8080 or starts it for .gguf files)"
  else miss "no model found at 127.0.0.1:11434; she needs one (docs/INSTALL.md, part 2)"; fi
  local mb; mb=$(free_mb "$HOME")
  local want_mb=1500; [ -z "${WANT[voice]}" ] || want_mb=2500
  if [ -n "$mb" ] && [ "$mb" -lt "$want_mb" ]; then
    miss "only ~${mb} MB free in $HOME (recommend at least ${want_mb} MB)"
  fi
}

# -- what is there already belongs to somebody -------------------------------------------------------------
ours() {                      # a file that this script made, for this folder
  [ -f "$1" ] && { grep -qF "$ROOT/" "$1" || grep -qxF "X-Cerys-Folder=$ROOT"; } 2>/dev/null
}
strangers() {
  local f
  if [ -e "$UNIT" ] && ! ours "$UNIT"; then echo "$UNIT"; fi
  for f in cerys cerys-desktop; do
    if [ -L "$BIN/$f" ]; then
      # Ignore broken symlinks left behind after deleting an older unpacked folder.
      [ -e "$BIN/$f" ] || continue
      [[ "$(readlink -f "$BIN/$f")" == "$ROOT"/* ]] || echo "$BIN/$f"
    elif [ -e "$BIN/$f" ] && ! ours "$BIN/$f"; then echo "$BIN/$f"; fi
  done
}

# -- tools of her own ----------------------------------------------------------------------------------------
fetch() {                     # fetch URL SHA256 FOLDER: unpacked there, or nothing
  local file; file=$(mktemp "$TOOLS/.get.XXXXXX")
  TMPFILES+=("$file")
  curl -fL --proto '=https' --connect-timeout 15 --retry 3 --silent --show-error -o "$file" "$1" \
    || { rm -f "$file"; die "couldn't download $1 (check your internet connection and run ./install.sh again)"; }
  echo "$2  $file" | sha256sum --check --quiet >/dev/null 2>&1 \
    || { rm -f "$file"; die "$1 isn't what it should be (its checksum is wrong); nothing of it was used"; }
  rm -rf "${3:?}.new"; mkdir -p "$3.new"
  tar -xf "$file" -C "$3.new" --strip-components=1 \
    || { rm -rf "$file" "${3:?}.new"; die "couldn't unpack $1 (check disk space and xz/tar)"; }
  rm -f "$file"; rm -rf "${3:?}"; mv "$3.new" "$3"
}
pinned() { local v="$1_SHA_$ARCH"; [ -n "${!v:-}" ] || die "there is no $1 for $ARCH that this script knows; install it yourself, then run this again"; echo "${!v}"; }
get_uv() {
  UV=$TOOLS/uv-$UV_VERSION/uv
  [ -x "$UV" ] || fetch "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$ARCH-unknown-linux-gnu.tar.gz" "$(pinned UV)" "$TOOLS/uv-$UV_VERSION"
}
get_node() {
  if have node && have npm && [ "$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || echo 0)" -ge 22 ]; then return; fi
  local a=x64; [ "$ARCH" = aarch64 ] && a=arm64
  [ -x "$TOOLS/node-$NODE_VERSION/bin/node" ] || fetch "https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-linux-$a.tar.xz" "$(pinned NODE)" "$TOOLS/node-$NODE_VERSION"
  PATH="$TOOLS/node-$NODE_VERSION/bin:$PATH"
}
get_nim() {
  if have nim && nim --version 2>/dev/null | grep -q "Version $NIM_VERSION"; then return; fi
  [ -x "$TOOLS/nim-$NIM_VERSION/bin/nim" ] || fetch "https://nim-lang.org/download/nim-$NIM_VERSION-linux_x64.tar.xz" "$(pinned NIM)" "$TOOLS/nim-$NIM_VERSION"
  PATH="$TOOLS/nim-$NIM_VERSION/bin:$PATH"
}
quietly() {                   # quietly WHAT COMMAND...: live status on a TTY, full tail on failure
  local what=$1 log start=$SECONDS elapsed; shift
  log=$(mktemp "$TOOLS/.log.XXXXXX")
  TMPFILES+=("$log")
  if [ -t 1 ]; then printf '  %s...%s   %s' "$D" "$N" "$what"; fi
  if "$@" > "$log" 2>&1; then
    rm -f "$log"
    elapsed=$((SECONDS - start))
    if [ -t 1 ]; then printf '\r\033[2K'; fi
    if [ "$elapsed" -ge 2 ]; then ok "$what ${D}(${elapsed}s)${N}"; else ok "$what"; fi
  else
    if [ -t 1 ]; then printf '\r\033[2K'; fi
    tail -30 "$log" >&2
    rm -f "$log"
    die "$what failed (above is why). Fix that and run ./install.sh again — it picks up where it left off."
  fi
}
wrapper() {                   # wrapper NAME LINE...: a small command in ~/.local/bin
  local name=$1; shift; mkdir -p "$BIN"; rm -f "$BIN/$name"
  printf '#!/bin/sh\n# made by %s/install.sh\n%s\n' "$ROOT" "$*" > "$BIN/$name"; chmod 755 "$BIN/$name"
}

fix_apparmor_bwrap() {
  [ -z "$YES" ] || return 0
  [ "$MANAGER" = apt-get ] && [ -n "$ELEVATE" ] && have bwrap && ! sandbox_works && apparmor_blocks_userns || return 0
  step "Sandbox (Ubuntu AppArmor)"
  note "Ubuntu blocks bubblewrap sandboxes by default, so Cerys's commands are refused in moderate/careful mode."
  if ask "Enable Ubuntu's bwrap-userns-restrict AppArmor profile now? It asks for your password." y; then
    if [ ! -e /usr/share/apparmor/extra-profiles/bwrap-userns-restrict ]; then
      "$ELEVATE" apt-get update || true
      "$ELEVATE" apt-get install -y apparmor-profiles || { miss "couldn't install apparmor-profiles; see docs/INSTALL.md"; return 0; }
    fi
    if [ -e /usr/share/apparmor/extra-profiles/bwrap-userns-restrict ]; then
      "$ELEVATE" ln -sfn /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/bwrap-userns-restrict \
        && "$ELEVATE" apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict || true
    fi
    if sandbox_works; then ok "her commands can now run in a sandbox"
    else miss "sandbox still blocked; see docs/INSTALL.md"; fi
  fi
}

fix_apparmor_kernel() {
  [ -z "$YES" ] || return 0
  [ -n "$ELEVATE" ] && [ -x "$ROOT/$KERNEL" ] && apparmor_blocks_userns || return 0
  [ -f /etc/apparmor.d/cerysd ] && grep -qF "$ROOT/$KERNEL" /etc/apparmor.d/cerysd 2>/dev/null && return 0
  if ask "Allow the kernel's own plugin sandbox in AppArmor (/etc/apparmor.d/cerysd)? It asks for your password." y; then
    printf 'abi <abi/4.0>,\ninclude <tunables/global>\nprofile cerysd %s flags=(unconfined) {\n  userns,\n}\n' "$ROOT/$KERNEL" \
      | "$ELEVATE" tee /etc/apparmor.d/cerysd >/dev/null \
      && "$ELEVATE" apparmor_parser -r /etc/apparmor.d/cerysd \
      && ok "AppArmor allows cerysd's plugin sandbox" \
      || miss "couldn't install /etc/apparmor.d/cerysd; see docs/INSTALL.md"
  fi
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
  local run terminal=false args=()
  if [ -n "${WANT[window]}" ] || { ! made "$WINDOW" && [ -n "$(find "$ROOT/apps/cockpit/src-tauri/target" -maxdepth 2 -name cerys-cockpit -type f -perm -u+x -print -quit 2>/dev/null)" ]; }; then
    run="$BIN/cerys-desktop cockpit"
  else     # in the browser: a small terminal shows that it runs, and closing it ends it
    terminal=true
    run="env CERYS_APP_PYTHON=$DESK_VENV/bin/python CERYS_APP_DESK_DIR=$ROOT/assistant/desk CERYS_APP_DESK=$ROOT/assistant/desk/cerys $DESK_VENV/bin/python $ROOT/apps/cockpit/gateway.py"
  fi
  [ "$terminal" != true ] || args+=(--terminal)
  [ -z "$FORCE" ] || args+=(--force)
  quietly "her place in the menu" "$DESK_VENV/bin/python" "$ROOT/bin/cerys-desktop" menu --exec "$run" ${args[@]+"${args[@]}"}
}
do_kernel() {
  step "The kernel"
  if starts "$KERNEL"; then ok "approvals, sandbox and audit trail: in this archive, finished"; fix_apparmor_kernel; return; fi
  have gcc || die "the finished kernel doesn't start on this system, and compiling it needs gcc; without it, leave it out: --without kernel"
  get_nim
  mkdir -p "$ROOT/cerys-kernel/bin"
  (cd "$ROOT/cerys-kernel" && quietly "approvals, sandbox and audit trail" nim c -d:release --hints:off --nimcache:"$TOOLS/nimcache" -o:bin/cerysd src/cerysd.nim)
  rm -rf "${TOOLS:?}/nimcache"
  fix_apparmor_kernel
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
    if ! systemctl --user daemon-reload || ! systemctl --user enable --quiet cerys || ! systemctl --user restart cerys; then
      miss "couldn't start the user service; check: systemctl --user status cerys"
      return 0
    fi
    local i
    for i in $(seq 60); do
      if curl -s -o /dev/null --max-time 2 http://127.0.0.1:8190/; then
        ok "she is awake, on 127.0.0.1:8190"
        return 0
      fi
      if [ "$i" -gt 5 ] && ! systemctl --user is-active --quiet cerys 2>/dev/null; then
        miss "cerys.service stopped while starting:"
        journalctl --user -u cerys --no-pager -n 12 2>/dev/null | sed 's/^/        /' >&2 || true
        note "Check: systemctl --user status cerys"
        return 0
      fi
      sleep 1
    done
    miss "she didn't answer within 60s. Check: systemctl --user status cerys"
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
  [ -z "$OTHERS" ] || { step "In the way"; for f in $OTHERS; do miss "$f belongs to another copy of Cerys or another program"; done; note "Use ./install.sh --force to switch to this folder, or run ./install.sh --remove in the old one."; }
  exit 0
fi
if [ -n "$OTHERS" ] && [ -z "$FORCE" ]; then
  die "there is another Cerys here, or something else with that name; nothing was changed:
$(printf '  %s\n' $OTHERS)
Run ./install.sh --remove in the old folder first, or re-run with ./install.sh --force to switch to this folder."
fi

printf '%sCerys%s: a private assistant on your own computer.\n' "$B" "$N"
if [ -z "$YES" ] && [ -z "$CLI_ONLY" ]; then
  step "What would you like? (Cerys herself and the terminal are always there)"
  for p in "${CHOICES[@]}" "${EXTRAS[@]}"; do
    about=$(sed -n "s/^#   $p  *\(.*\)/\1/p" "$0" | head -1)
    if { [ "$p" = kernel ] && made "$KERNEL"; } || { [ "$p" = window ] && made "$WINDOW"; }; then about=${about#extra: }; about=${about% (compiles*}; fi
    default=$([ -n "${WANT[$p]}" ] && echo y || echo n)
    if [ "$p" = search ] && ! docker_works; then
      default=n
      about="$about — Docker isn't ready yet"
    fi
    if ask "$p: $about?" "$default"; then WANT[$p]=1; else WANT[$p]=; fi
  done
fi
[ -z "${WANT[window]}" ] || WANT[app]=1

# Fail fast if the user asked to compile the native window from source without Rust.
if [ -n "${WANT[window]}" ] && ! made "$WINDOW" && ! have cargo; then
  if [ -z "$YES" ]; then
    miss "building the native window from source needs Rust (rustup.rs), or a prebuilt release archive."
    if ask "Continue without the native window? (The app will open in your browser instead)" y; then
      WANT[window]=
    else
      die "install Rust from https://rustup.rs (or use a prebuilt release), then run ./install.sh again"
    fi
  else
    die "building the native window needs Rust (cargo); install from https://rustup.rs, use a prebuilt release, or leave it out (--without window)"
  fi
fi

look
MISSING=$(need | tr '\n' ' ')
if [ -n "${MISSING// /}" ]; then
  line=$(get_line $MISSING)
  if [ "$MANAGER" = none ] || [ -z "$ELEVATE" ]; then
    die "install these first, then run ./install.sh again:
  $line"
  fi
  if [ -n "$PACKAGES" ] || { [ -z "$YES" ] && ask "Run this now? It asks for your password.  $line" y; }; then
    if [ "$MANAGER" = apt-get ]; then
      "$ELEVATE" apt-get update || miss "apt-get update reported an error; continuing to try package install"
    fi
    $line || die "the system packages couldn't be installed; run this manually, then ./install.sh again:
  $line"
    left=$(need | tr '\n' ' '); [ -z "${left// /}" ] || die "still missing after package install: $left"
  else
    die "run this first, then ./install.sh again:
  $line"
  fi
fi
fix_apparmor_bwrap
if [ -n "${WANT[search]}" ] && ! docker_works; then
  WANT[search]=
  SEARCH_SKIPPED=1
fi
if [ -z "$LOGIN" ] && ! grep -qs '^allowed_logins' "$ROOT/assistant/config/secrets.toml"; then
  if [ -z "$YES" ] && [ -z "$CLI_ONLY" ]; then read -r -p "  The name you log in to Tailscale with, for your phone (Enter if you don't use it): " LOGIN < /dev/tty || true; fi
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
  if [ -n "$(models)" ]; then
    note "${B}Choose a model.${N} She found some in Ollama."
  elif have ollama; then
    note "${B}A model is still missing.${N} Pull one with: ollama pull $MODEL"
  elif have llama-server; then
    note "${B}Point her at a .gguf model.${N} Open Settings > Models in the app, or /model in the terminal."
  else
    note "${B}A model is still missing.${N} Install Ollama (https://ollama.com), then: ollama pull $MODEL"
  fi
  note "Any other model you have works too: /model in the terminal, or Settings > Models in the app, lists them and tests the one you choose."
fi
case ":$PATH:" in
  *":$BIN:"*) ;;
  *)
    case "$(basename "${SHELL:-sh}")" in
      fish) note "$BIN isn't in your PATH yet. Run: fish_add_path \"$BIN\"" ;;
      zsh)  note "$BIN isn't in your PATH yet. Add to ~/.zshrc: export PATH=\"$BIN:\$PATH\"" ;;
      *)    note "$BIN isn't in your PATH yet. Add to ~/.bashrc: export PATH=\"$BIN:\$PATH\"" ;;
    esac
    ;;
esac
note "In a terminal:   cerys"
if [ -n "${WANT[app]}" ]; then
  need_pw=
  if "$BIN/cerys-desktop" auth status 2>/dev/null | grep -qiE "no (local )?login|not (set|configured|enrolled)"; then
    need_pw=1
    if [ -z "$YES" ] && { [ -t 0 ] || [ -r /dev/tty ]; }; then
      step "Cerys Desktop login"
      if "$BIN/cerys-desktop" auth set-password < /dev/tty; then need_pw=; fi
    fi
  fi
  if [ -n "$need_pw" ]; then
    note "The app:         Choose its password first: cerys-desktop auth set-password"
    note "                 Then open Cerys Desktop in your menu."
  elif [ -n "${WANT[window]}" ]; then
    note "The app:         Cerys Desktop in your menu (or run: cerys-desktop)"
  else
    note "The app:         Cerys Desktop in your menu (opens in your browser), or run: cerys-desktop"
  fi
fi
if [ -n "$SEARCH_SKIPPED" ]; then
  note "Web search:      skipped (Docker isn't ready). Add later: ./install.sh --with search"
fi
[ -z "$CLI_ONLY" ] || note "Add more later:  ./install.sh"
note "On your phone:   docs/INSTALL.md, part 6"
note "A backup:        assistant/.venv/bin/python assistant/scripts/backup.py make FOLDER"
note "Take it off:     ./install.sh --remove"
