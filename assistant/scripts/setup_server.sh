#!/usr/bin/env bash
# One-time (idempotent) setup on the server: access token, SearXNG, Kokoro and Whisper voice models.
# WITHOUT="search voice" leaves out what is named there. Without Docker there is no web search; the rest works.
# SearXNG's settings live in
# ~/.local/share/cerys/searxng (owned by the container's uid 977), served by the container
# cerys-searxng on 127.0.0.1:8888. Inherited from the old phone brain, which used ~/assistant.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
PYTHON="$PWD/.venv/bin/python3"
[ -x "$PYTHON" ] || PYTHON=python3
command -v "$PYTHON" >/dev/null 2>&1 || { echo "setup_server: python3 not found" >&2; exit 1; }
PART_FILES=()
cleanup_parts() { local f; for f in "${PART_FILES[@]:-}"; do [ -n "$f" ] && rm -f "$f" 2>/dev/null || true; done; }
trap cleanup_parts EXIT INT TERM
without() { case " ${WITHOUT:-} " in *" $1 "*) return 0 ;; *) return 1 ;; esac; }
SEARXNG_DIR="${CERYS_SEARXNG:-$HOME/.local/share/cerys/searxng}"
# One fixed version, not whatever "latest" is on the day. For a newer one: SEARXNG_IMAGE=... or change this.
SEARXNG_IMAGE="${SEARXNG_IMAGE:-docker.io/searxng/searxng@sha256:649ac027b32c7175cd21f7dfb52d2aac208a4366d8fdb5df9861320b8c377581}"

# 1. Access token (second auth layer). Never synced from the laptop.
if [ ! -f config/secrets.toml ]; then
  umask 077
  tok=$("$PYTHON" -c 'import secrets,string;a=string.ascii_lowercase+string.digits;print("-".join("".join(secrets.choice(a) for _ in range(5)) for _ in range(4)))')
  printf 'token = "%s"\n' "$tok" > config/secrets.toml
  echo "created config/secrets.toml"
fi
# Who may use the app (Tailscale login, e.g. you@github). Personal, so it lives here, not in git.
if ! grep -q '^allowed_logins' config/secrets.toml; then
  if [ -n "${ASSISTANT_LOGIN:-}" ]; then
    case "$ASSISTANT_LOGIN" in
      *'"'*|*'\'*|*'
'*) echo "ASSISTANT_LOGIN has characters that don't belong in a login" >&2; exit 1 ;;
    esac
    if ! printf '%s' "$ASSISTANT_LOGIN" | grep -Eq '^[A-Za-z0-9._@%+-]+$'; then
      echo "ASSISTANT_LOGIN looks wrong (use the Tailscale login, like you@github)" >&2; exit 1
    fi
    printf 'allowed_logins = ["%s"]\n' "$ASSISTANT_LOGIN" >> config/secrets.toml
    echo "added allowed_logins to config/secrets.toml"
  else
    echo "NOTE: nobody can log in yet. Rerun with ASSISTANT_LOGIN=you@github, or add allowed_logins to config/secrets.toml" >&2
  fi
fi
chmod 600 config/secrets.toml

# 2. SearXNG on 127.0.0.1:8888 only, JSON output enabled, no limiter (local use).
install -d -m 700 "$HOME/.local/share/cerys"      # nobody else on this computer looks in, whatever the umask is
if without search; then
  echo "web search: left out"
elif ! docker info >/dev/null 2>&1; then
  echo "NOTE: Docker isn't here, isn't running, or you may not use it: no web search. Run this again when it works." >&2
else
install -d -m 700 "$SEARXNG_DIR"
if [ ! -f "$SEARXNG_DIR/settings.yml" ]; then
  key=$("$PYTHON" -c 'import secrets;print(secrets.token_hex(32))')
  (umask 077; cat > "$SEARXNG_DIR/settings.yml" <<YML
use_default_settings: true
general:
  contact_url: "mailto:cerys@localhost"
server:
  secret_key: "$key"
  limiter: false
  image_proxy: false
  public_instance: false
search:
  safe_search: 0
  formats: [html, json]
YML
  )
fi
chmod 600 "$SEARXNG_DIR/settings.yml"
chmod 700 "$SEARXNG_DIR"
if ! docker ps -a --format '{{.Names}}' | grep -qx cerys-searxng; then
  docker run -d --name cerys-searxng --restart unless-stopped \
    --cap-drop=ALL --security-opt no-new-privileges:true \
    -p 127.0.0.1:8888:8080 \
    -v "$SEARXNG_DIR:/etc/searxng:ro" \
    -e SEARXNG_BASE_URL=http://127.0.0.1:8888/ \
    "$SEARXNG_IMAGE"
else
  # Verify the existing container is the pinned image; replace it if not (e.g. an older tag).
  existing=$(docker inspect -f '{{.Config.Image}}' cerys-searxng 2>/dev/null || true)
  if [ "$existing" != "$SEARXNG_IMAGE" ]; then
    docker rm -f cerys-searxng >/dev/null 2>&1 || true
    docker run -d --name cerys-searxng --restart unless-stopped \
      --cap-drop=ALL --security-opt no-new-privileges:true \
      -p 127.0.0.1:8888:8080 \
      -v "$SEARXNG_DIR:/etc/searxng:ro" \
      -e SEARXNG_BASE_URL=http://127.0.0.1:8888/ \
      "$SEARXNG_IMAGE"
  else
    # An existing container may have been stopped (e.g. cleanly, before a reboot: unless-stopped then leaves it off).
    docker start cerys-searxng >/dev/null 2>&1 || true
  fi
fi
fi

# 3. Voice models: Kokoro TTS (~330 MB) and pinned faster-whisper small.en (~460 MB).
MODELS="${ASSISTANT_MODELS:-$PWD/data/models}"
if without voice; then
  mkdir -p "$MODELS"
  : > "$MODELS/voice.disabled"
  echo "her voice: left out"
  exit 0
fi
rm -f "$MODELS/voice.disabled"
mkdir -p "$MODELS/faster-whisper-small.en"
base=https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0
while read -r sum f; do                # exactly these two files: a file at that address can be exchanged
  if [ ! -s "$MODELS/$f" ]; then
    PART_FILES+=("$MODELS/$f.part")
    curl -fL --proto '=https' --connect-timeout 15 --retry 3 --silent --show-error -o "$MODELS/$f.part" "$base/$f" \
      || { rm -f "$MODELS/$f.part"; echo "couldn't download $f (check your internet connection and try again)" >&2; exit 1; }
    echo "$sum  $MODELS/$f.part" | sha256sum --check --quiet || { rm -f "$MODELS/$f.part"; echo "$f isn't what it should be (its checksum is wrong); it was not used" >&2; exit 1; }
    mv "$MODELS/$f.part" "$MODELS/$f"
  fi
done <<'SUMS'
7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5 kokoro-v1.0.onnx
bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d voices-v1.0.bin
SUMS
whisper_rev=d1d751a5f8271d482d14ca55d9e2deeebbae577f
while read -r sum f; do                # Speech model: pinned commit and checksum, never whatever main serves.
  if [ ! -s "$MODELS/faster-whisper-small.en/$f" ]; then
    PART_FILES+=("$MODELS/faster-whisper-small.en/$f.part")
    curl -fL --proto '=https' --connect-timeout 15 --retry 3 --silent --show-error -o "$MODELS/faster-whisper-small.en/$f.part" \
      "https://huggingface.co/Systran/faster-whisper-small.en/resolve/$whisper_rev/$f" \
      || { rm -f "$MODELS/faster-whisper-small.en/$f.part"; echo "couldn't download $f (check your internet connection and try again)" >&2; exit 1; }
    echo "$sum  $MODELS/faster-whisper-small.en/$f.part" | sha256sum --check --quiet || { rm -f "$MODELS/faster-whisper-small.en/$f.part"; echo "$f isn't what it should be (its checksum is wrong); it was not used" >&2; exit 1; }
    mv "$MODELS/faster-whisper-small.en/$f.part" "$MODELS/faster-whisper-small.en/$f"
  fi
done <<'SUMS'
666a9605530ac1f61fa8177f3702b4dacec9966749e42610839fcc32661d5fae config.json
62b2a45b05ee59acb4a5341b33ee35e041395d378d418a18acfe4c9e768ee37a model.bin
929c5252409436dce1b38a75d1abbcb5e132d170d8e324e4e04ed915fa2d22df tokenizer.json
ff77588746d3a2595d32ab5b69ffd7b95ce2441ac57533cb66fc3eb575a115cf vocabulary.txt
SUMS
ls -la "$MODELS"
