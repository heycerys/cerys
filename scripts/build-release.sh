#!/usr/bin/env bash
# Makes the archive of a release: the files of this repository, with the window, the kernel, the editor and the app's pages finished, so that nobody
# has to compile them. It needs Docker and the internet, and sends nothing.
#   scripts/build-release.sh FOLDER        the archive and its checksum, in that folder
# It is built in Ubuntu 22.04, the oldest system with WebKitGTK 4.1; what is newer can run it. Each tool is one exact version, checked by its sum.
# The source, Node, Rust and Nim are pinned; apt packages in the build image are not version-pinned yet, so the same commit is
# reproducible only while the Ubuntu mirrors serve the same package versions. An SBOM of the apt packages is written beside the archive.
# Her voice and the sound decoder aren't in it (docs/LICENCES.md).
# It leaves a Docker image (cerys-build) and a volume with downloads (cerys-build-cache); both can be deleted.
set -euo pipefail
cd "$(dirname "$0")/.."
[ $# = 1 ] || { sed -n '2,/^set -euo/p' "$0" | sed '$d; s/^# \{0,1\}//'; exit 2; }
[ "$(uname -m)" = x86_64 ] || { echo "build: only x86_64 for now" >&2; exit 1; }
mkdir -p "$1"; OUT=$(cd "$1" && pwd)
VERSION=$(sed -n 's/^VERSION = "\([0-9][0-9A-Za-z.-]*\)"$/\1/p' shared/version.py); [ -n "$VERSION" ]
EPOCH=${SOURCE_DATE_EPOCH:-$(git log -1 --format=%ct 2>/dev/null || date +%s)}
[ -z "$(git status --porcelain --untracked-files=no 2>/dev/null)" ] || { echo "build: this folder has changes that aren't committed; commit them first (the archive is built from HEAD)" >&2; exit 1; }
WORK=$(mktemp -d "${TMPDIR:-/tmp}/cerys-build.XXXXXX"); trap 'rm -rf "${WORK:?}"' EXIT
eval "$(grep -E '^(NODE|NIM)_(VERSION|SHA_x86_64)=[0-9a-f.]+$' install.sh)"          # the same ones the installer uses

cat > "$WORK/Dockerfile" <<D
FROM ubuntu:22.04@sha256:f8094bc50f643efc04935a4bc01e4050c7e117cfaefc6653c8215aa876f7762f AS get
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends ca-certificates curl git xz-utils
RUN printf '%s\n' 'set -e; curl -fsSL --retry 3 -o /tmp/t "\$1"; echo "\$2  /tmp/t" | sha256sum --check --quiet; mkdir -p "\$3"; tar -xJf /tmp/t --strip-components=1 -C "\$3"; rm /tmp/t' > /get
FROM get AS node
RUN sh /get https://nodejs.org/dist/v$NODE_VERSION/node-v$NODE_VERSION-linux-x64.tar.xz $NODE_SHA_x86_64 /opt/node
FROM get AS rust
RUN sh /get https://static.rust-lang.org/dist/rust-1.93.1-x86_64-unknown-linux-gnu.tar.xz 518872275a3648f735471d7add854d39171c5a6b17f423c4d7f931f52120c2af /tmp/rust && /tmp/rust/install.sh --prefix=/opt/rust --components=rustc,cargo,rust-std-x86_64-unknown-linux-gnu --disable-ldconfig
FROM get AS nim
RUN sh /get https://nim-lang.org/download/nim-$NIM_VERSION-linux_x64.tar.xz $NIM_SHA_x86_64 /opt/nim
# By commit: a tag can be moved. The versions are the ones of apps/editor/editorcore/*.nimble.
RUN printf '%s\n' 'set -e; mkdir -p "/opt/nim-packages/\$1"; cd "/opt/nim-packages/\$1"; git init -q; git fetch -q --depth 1 "\$2" "\$3"; git checkout -q FETCH_HEAD; rm -rf .git' > /package
RUN sh /package regex-0.26.1 https://github.com/nitely/nim-regex 0673df07cb266e15942c3b5f5b8a4732f049cd73 && sh /package unicodedb-0.13.2 https://github.com/nitely/nim-unicodedb 66f2458710dc641dd4640368f9483c8a0ec70561 && sh /package parsetoml-0.7.2 https://github.com/NimParsers/parsetoml d297f5a81be2472905d367aa675dcbbca6e7a5d2
FROM ubuntu:22.04@sha256:f8094bc50f643efc04935a4bc01e4050c7e117cfaefc6653c8215aa876f7762f
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends build-essential ca-certificates libsodium23 libsqlite3-dev libwebkit2gtk-4.1-dev python3 xz-utils && rm -rf /var/lib/apt/lists/*
COPY --from=node /opt/node /opt/node
COPY --from=rust /opt/rust /opt/rust
COPY --from=nim /opt/nim /opt/nim
COPY --from=nim /opt/nim-packages /opt/nim-packages
ENV PATH=/opt/node/bin:/opt/nim/bin:/opt/rust/bin:/usr/bin:/bin
D
IMAGE=cerys-build:$(sha256sum < "$WORK/Dockerfile" | cut -c1-12)
docker image inspect "$IMAGE" >/dev/null 2>&1 || { echo "build: the tools (once, a few minutes)"; docker build --progress=plain -t "$IMAGE" - < "$WORK/Dockerfile" > "$WORK/image.txt" 2>&1 || { grep -v '^#[0-9]* sha256\|^$' "$WORK/image.txt" | tail -40 >&2; exit 1; }; }

NAME=cerys-desktop-$VERSION
mkdir -p "$WORK/in/$NAME"; git archive --format=tar HEAD | tar -xf - -C "$WORK/in/$NAME"
cat > "$WORK/in/build.sh" <<'B'
set -euo pipefail
export CARGO_HOME=/cache/cargo npm_config_cache=/cache/npm npm_config_update_notifier=false SOURCE_DATE_EPOCH=$EPOCH
mkdir /build; cp -r "/in/$NAME" /build/; cd "/build/$NAME"; A=apps/cockpit; umask 022
quietly() { local what=$1 s=$SECONDS; shift; if "$@" > "/tmp/$what.txt" 2>&1; then echo "  ok    $what ($((SECONDS-s)) s)"; else tail -40 "/tmp/$what.txt" >&2; echo "build: $what failed" >&2; return 1; fi; }
all() { local bad=0 p; for p in "$@"; do wait "$p" || bad=1; done; [ $bad = 0 ]; }
NIM_PACKAGES=(/opt/nim-packages/*/src); NIM_PACKAGES=("${NIM_PACKAGES[@]/#/--path:}")
nimc() { nim c -d:release --hints:off --warnings:off --noNimblePath "${NIM_PACKAGES[@]}" --passL:-s --nimcache:"/tmp/nim-$1" -o:"$2" "$3"; }
quietly packages-pages npm --prefix $A/ui ci --ignore-scripts --no-audit --no-fund & a=$!
quietly packages-tauri npm --prefix $A ci --ignore-scripts --no-audit --no-fund & b=$!
quietly crates cargo fetch --locked --manifest-path $A/src-tauri/Cargo.toml & c=$!
quietly kernel nimc kernel cerys-kernel/bin/cerysd cerys-kernel/src/cerysd.nim & d=$!
quietly editor nimc editor apps/editor/editorcore/bin/cerys-edit apps/editor/editorcore/src/editorapp.nim & e=$!
all $a $b $c
quietly window npm --prefix $A run tauri -- build --no-bundle -- --locked & f=$!
all $d $e $f
MADE=($A/src-tauri/target/release/cerys-cockpit cerys-kernel/bin/cerysd apps/editor/editorcore/bin/cerys-edit)
for p in "${MADE[@]}"; do "$p" --version; done
python3 -I scripts/licence_texts.py docs/LICENCE_TEXTS.txt
mkdir -p "/pack/$NAME"; cp -r "/in/$NAME/." "/pack/$NAME/"
cp --parents "${MADE[@]}" docs/LICENCE_TEXTS.txt "/pack/$NAME/"; cp -r --parents $A/ui/dist "/pack/$NAME/"
cd "/pack/$NAME"
{ echo "# $VERSION $(uname -m) $(getconf GNU_LIBC_VERSION | cut -d' ' -f2)"; find "${MADE[@]}" $A/ui/dist -type f | LC_ALL=C sort | xargs -d '\n' sha256sum; } > ready-made.txt
cd /pack; FILE=$NAME-linux-$(uname -m).tar.xz        # one time for every file: the pages aren't older than what they are made from, and two builds are the same
LC_ALL=C tar --sort=name --mtime="@$EPOCH" --owner=0 --group=0 --numeric-owner --mode=u+rwX,go+rX,go-w -cf - "$NAME" | xz -6 -T4 > "/out/$FILE"
cd /out; sha256sum "$FILE" > SHA256SUMS
dpkg-query -W -f='${Package}=${Version}\n' | LC_ALL=C sort > SBOM-apt.txt
chown "$OWNER" "$FILE" SHA256SUMS SBOM-apt.txt; ls -l "$FILE"; cat SHA256SUMS
B
docker run --rm -e NAME="$NAME" -e VERSION="$VERSION" -e EPOCH="$EPOCH" -e OWNER="$(id -u):$(id -g)" -v "$WORK/in:/in:ro" -v "$OUT:/out" -v cerys-build-cache:/cache "$IMAGE" bash /in/build.sh
