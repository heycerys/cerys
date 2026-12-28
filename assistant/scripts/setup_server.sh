#!/usr/bin/env bash
# One-time (idempotent) setup on the server: access token, SearXNG, Kokoro voice model.
# WITHOUT="search voice" leaves out what is named there. Without Docker there is no web search; the rest works.
# SearXNG's settings live in
# ~/.local/share/cerys/searxng (owned by the container's uid 977), served by the container
# cerys-searxng on 127.0.0.1:8888. Inherited from the old phone brain, which used ~/assistant.
set -euo pipefail
cd "$(dirname "$0")/.."
without() { case " ${WITHOUT:-} " in *" $1 "*) return 0 ;; *) return 1 ;; esac; }
SEARXNG_DIR="${CERYS_SEARXNG:-$HOME/.local/share/cerys/searxng}"
# One fixed version, not whatever "latest" is on the day. For a newer one: SEARXNG_IMAGE=... or change this.
SEARXNG_IMAGE="${SEARXNG_IMAGE:-docker.io/searxng/searxng@sha256:649ac027b32c7175cd21f7dfb52d2aac208a4366d8fdb5df9861320b8c377581}"

# 1. Access token (second auth layer). Never synced from the laptop.
if [ ! -f config/secrets.toml ]; then
  umask 077
  tok=$(python3 -c 'import secrets,string;a=string.ascii_lowercase+string.digits;print("-".join("".join(secrets.choice(a) for _ in range(5)) for _ in range(4)))')
  printf 'token = "%s"\n' "$tok" > config/secrets.toml
  echo "created config/secrets.toml"
fi
# Who may use the app (Tailscale login, e.g. you@github). Personal, so it lives here, not in git.
if ! grep -q '^allowed_logins' config/secrets.toml; then
  if [ -n "${ASSISTANT_LOGIN:-}" ]; then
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
mkdir -p "$SEARXNG_DIR"
if [ ! -f "$SEARXNG_DIR/settings.yml" ]; then
  key=$(python3 -c 'import secrets;print(secrets.token_hex(32))')
  cat > "$SEARXNG_DIR/settings.yml" <<YML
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
fi
if ! docker ps -a --format '{{.Names}}' | grep -qx cerys-searxng; then
  docker run -d --name cerys-searxng --restart unless-stopped \
    -p 127.0.0.1:8888:8080 \
    -v "$SEARXNG_DIR:/etc/searxng" \
    -e SEARXNG_BASE_URL=http://127.0.0.1:8888/ \
    "$SEARXNG_IMAGE"
else
  # An existing container may have been stopped (e.g. cleanly, before a reboot: unless-stopped then leaves it off).
  docker start cerys-searxng >/dev/null 2>&1 || true
fi
fi

# 3. Kokoro TTS model (~330 MB).
if without voice; then echo "her voice: left out"; exit 0; fi
mkdir -p data/models
base=https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0
while read -r sum f; do                # exactly these two files: a file at that address can be exchanged
  if [ ! -s "data/models/$f" ]; then
    curl -fL --retry 3 -o "data/models/$f.part" "$base/$f"
    echo "$sum  data/models/$f.part" | sha256sum --check --quiet || { rm -f "data/models/$f.part"; echo "$f isn't what it should be (its checksum is wrong); it was not used" >&2; exit 1; }
    mv "data/models/$f.part" "data/models/$f"
  fi
done <<'SUMS'
7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5 kokoro-v1.0.onnx
bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d voices-v1.0.bin
SUMS
ls -la data/models
