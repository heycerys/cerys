# Setting Cerys up

There is no installer yet, so this is done by hand, one part at a time. Each part works without the ones after it.

> [!IMPORTANT]
> These steps are written down from a computer where Cerys runs every day. Nobody has walked through them on a clean machine yet. If one
> doesn't work for you, that is a bug: please open an issue.

**Contents:** [What you need](#what-you-need) · [1. The code](#1-the-code) · [2. A model](#2-a-model) · [3. Her brain](#3-her-brain) · [4. The terminal](#4-the-terminal) ·
[5. The app](#5-the-app) · [6. Your phone](#6-your-phone) · [Voice](#voice) · [Taking it off again](#taking-it-off-again)

## What you need

- **Linux** with systemd. Windows, clicks and screenshots also need Hyprland on Wayland; everything else works on any desktop.
- **A model server** with an OpenAI-compatible address, and a model that is good at calling tools. For the pleasant kind of speed that means a graphics card.
- `git`, [`uv`](https://docs.astral.sh/uv/), Python 3.13 or newer, Node 22 or newer, libsodium, sqlite, `ffmpeg`, `bubblewrap`, `ripgrep` and `tmux`.
- To read PDFs: `pdftotext` (poppler). For web search: Docker (for SearXNG). For the app as a window of its own: Rust and WebKitGTK 4.1. For the kernel and the editor: Nim 2.2.14.

## 1. The code

```bash
git clone <the address of this repository> ~/cerys
cd ~/cerys
```

The services expect it in `~/cerys`. For another place, change the paths in `assistant/systemd/*.service` and in `[jobs] cerys_command` of the settings.

## 2. A model

Cerys talks to one server, for everything. With [Ollama](https://ollama.com):

```bash
ollama pull qwen3:14b
```

Her instructions and tools take about 20,000 tokens, so give the model a window of at least 32,000. For Ollama, set `OLLAMA_CONTEXT_LENGTH=32768` where the server is
started. With another server, or another model, change this in `assistant/config/settings.toml`:

```toml
[model]
base_url = "http://127.0.0.1:11434/v1"
name = "qwen3:14b"
key_file = ""
```

`/model test` in the terminal (part 4) says whether the model really uses her tools. Some only claim that they did.
There is also an engine made for big models on one graphics card: [ENGINE.md](ENGINE.md).

## 3. Her brain

```bash
cd ~/cerys/assistant
uv sync --frozen
ASSISTANT_LOGIN=you@github scripts/setup_server.sh
```

The script makes an access token in `config/secrets.toml` (only you can read it), starts SearXNG on `127.0.0.1:8888` in Docker, and downloads her voice (about 330 MB, from
GitHub). `ASSISTANT_LOGIN` is the name you log in to Tailscale with; without Tailscale, any name will do. You can run it again.

```bash
mkdir -p ~/.config/systemd/user
cp systemd/cerys.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now cerys
systemctl --user status cerys
```

She listens on `127.0.0.1:8190`, for this computer only.

## 4. The terminal

```bash
uv venv ~/.local/share/cerys/desk-venv
uv pip install --python ~/.local/share/cerys/desk-venv -r ~/cerys/assistant/desk/requirements.txt
ln -s ~/cerys/assistant/desk/cerys ~/.local/bin/cerys
cd some/project && cerys
```

`/help` lists everything. By default she asks before she changes something; `"trust": true` in `~/.config/cerys/desk/config.json` turns that off for what can be undone, and
`[permissions] mode = "trust"` in `settings.toml` does the same for her brain.

## 5. The app

```bash
cd ~/cerys
npm --prefix apps/cockpit/ui ci
npm --prefix apps/cockpit/ui run build
python3 bin/cerys-app auth set-password
python3 bin/cerys-app install                 # puts cerys-app in ~/.local/bin
cerys-app cockpit --build                     # the window; Rust compiles for a few minutes
cerys-app cockpit
```

`cerys-app doctor` says what is still missing. For approvals, the sandbox for plugins and the audit trail, build the kernel:

```bash
cd ~/cerys/cerys-kernel && nim c -d:release -o:bin/cerysd src/cerysd.nim
```

To encrypt your calendar, notes and more on the disk: `cerys-app state init`. **There is no way back in without that password.**

The terminal editor is a part of its own: [apps/editor](../apps/editor/README.md).

## 6. Your phone

Your phone reaches your computer over your own [Tailscale](https://tailscale.com) network. Nothing is opened to the internet.

```bash
tailscale serve --bg --https=8443 http://127.0.0.1:8190
```

Use `serve`, never `funnel`: that one is public. Then open `https://<your computer>.<your tailnet>.ts.net:8443` on the phone, enter the token from `config/secrets.toml`, and add
the page to the home screen. The Android app is in [assistant/android](../assistant/android/README.md).

## Voice

Talking to her on the phone needs nothing more. At your desk, the terminal's `/listen` and `/voice` use your microphone and speakers; `assistant/systemd/cerys-wake.service` listens
for her name, and is off until you enable it. The first use downloads a small speech model from Hugging Face.

## Taking it off again

```bash
systemctl --user disable --now cerys
rm ~/.config/systemd/user/cerys.service ~/.local/bin/cerys
docker rm -f cerys-searxng
cerys-app install --uninstall
```

What she knows is in `~/.local/share/cerys`, `~/.config/cerys` and `~/.cache/cerys`; what the app keeps is in `~/.local/state/cerys-app` and `~/.config/cerys-app`. Deleting these
folders deletes your conversations, memory, notes and calendar for good.
