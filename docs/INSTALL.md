# Setting Cerys up

## The short way

### Option A: From a release (easiest, nothing to compile)

Download the latest release archive (`cerys-desktop-*.tar.xz`), `SHA256SUMS` and `SHA256SUMS.minisig` from [GitHub Releases](https://github.com/heycerys/cerys/releases):

```bash
sha256sum --check SHA256SUMS
minisign -Vm SHA256SUMS -P RWTbEyZemRkUwf/fI61NvCk8Qh1gvSQxTGmWKzl5SVJE/o8fUmWZ4oZK
tar -xf cerys-desktop-*.tar.xz
cd cerys-desktop-*
./install.sh
```

The release archive already includes the compiled native window, kernel, editor and built UI pages. It is for x86_64 Linux systems as new as Ubuntu 22.04 (glibc 2.35). It only needs WebKitGTK 4.1 from your system, which `install.sh` checks and offers to install. How it is built so you can reproduce and compare it: [`scripts/build-release.sh`](../scripts/build-release.sh). Tried on 2026-12-28 in clean containers of Ubuntu 22.04, 24.04 and 26.04, Debian 13, Fedora, Arch and openSUSE Tumbleweed.

### Option B: From git

```bash
git clone https://github.com/heycerys/cerys.git ~/cerys
cd ~/cerys
./install.sh --check         # only looks: what is here, what is missing, and the command that gets it
./install.sh                 # asks what you want, then sets it up
```

`install.sh` runs as you, never as root, and asks before it uses `sudo` (or `doas`) for system packages or Ubuntu's AppArmor sandbox profile. Cerys herself and the terminal are always there; the app, web search, her voice, the Think Tank, the kernel and a window of its own are parts you choose. Pass `--cli-only` to install only her brain and the `cerys` terminal agent without the desktop app or extras.
Run it again anytime to pick up where it left off or add a part (`./install.sh --with kernel`). Upgrading to a new folder? Run `./install.sh --force` in the new folder to switch your commands and service cleanly, or `./install.sh --remove` in the old one first (`--remove` keeps everything she knows).
What it doesn't do for you: get a model ([part 2](#2-a-model)) and connect your phone ([part 6](#6-your-phone)).

> [!IMPORTANT]
> The installer was tried on 2026-12-27 in clean containers of Ubuntu 24.04 and 26.04, Fedora, Arch and openSUSE Tumbleweed. A container has no systemd, sandbox, Docker or graphics card, so these weren't seen there,
> nor were her voice and the window part. The kernel part was tried on Fedora.
> The steps by hand below were tried on 2026-12-26 on fresh installs of Ubuntu 26.04 and 24.04. The phone and voice at the desk were not. If a step doesn't work for you, that is a bug: please open an issue.

The rest of this page is the same by hand, one part at a time. Each part works without the ones after it.

**Contents:** [What you need](#what-you-need) · [1. The code](#1-the-code) · [2. A model](#2-a-model) · [3. Her brain](#3-her-brain) · [4. The terminal](#4-the-terminal) ·
[5. The app](#5-the-app) · [6. Your phone](#6-your-phone) · [Voice](#voice) · [Backups](#backups) · [Taking it off again](#taking-it-off-again)

## What you need

- **Linux** with systemd. Windows, clicks and screenshots also need Hyprland on Wayland; everything else works on any desktop.
- **[Ollama](https://ollama.com) or llama.cpp**, and a model that is good at calling tools. For the pleasant kind of speed that means a graphics card.
- `git`, [`uv`](https://docs.astral.sh/uv/), Python 3.13 or newer, Node 22 or newer, libsodium, sqlite, `ffmpeg`, `bubblewrap`, `ripgrep` and `tmux`.
- To read PDFs: `pdftotext` (poppler). For web search: Docker (for SearXNG). For the app as a window of its own: Rust and WebKitGTK 4.1. For the kernel and the editor: Nim 2.2.14.

### On Ubuntu

```bash
sudo apt update
sudo apt install git curl nodejs npm ffmpeg bubblewrap ripgrep tmux sqlite3 libsodium23 poppler-utils docker.io
sudo usermod -aG docker $USER                                    # for web search; log out and in again after it
```

Install `uv` from the release you can check (with its SHA-256) at <https://github.com/astral-sh/uv/releases>, or use `./install.sh`, which downloads a pinned `uv` and checks its sum. Avoid piping an unpinned `curl | sh`.

Whoever is in the `docker` group can become root on this computer. If you don't want that, leave Docker out: she works without web search.

For building the native window from a git clone (part 5), also (not needed if you use a prebuilt release archive):

```bash
sudo apt install build-essential libwebkit2gtk-4.1-dev
# install Rust with rustup from https://rustup.rs, after checking the script or verifier signature
```

**Ubuntu 24.04 needs two more things.** Its Node is too old: take version 22 from [nodejs.org](https://nodejs.org/en/download). And it doesn't let ordinary programs make a
sandbox. In careful and moderate modes her commands and coding jobs are **refused** until the sandbox works (free mode is the explicit opt-out); allowing it to `bubblewrap` alone fixes it:

```bash
sudo apt install apparmor-profiles
sudo ln -s /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/
sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
```

`/sandbox` in the terminal (part 4) and `cerys-desktop doctor` (part 5) say whether there is a sandbox.

## 1. The code

```bash
git clone https://github.com/heycerys/cerys.git ~/cerys
cd ~/cerys
```

The services expect it in `~/cerys`. For another place, change the paths in `assistant/systemd/*.service` and in `[jobs] cerys_command` of the settings.

## 2. A model

If you have one in Ollama, or a `.gguf` file, that is all: she finds it by herself. Otherwise, with [Ollama](https://ollama.com):

```bash
ollama pull qwen3:14b
```

[MODELS.md](MODELS.md) lists models to try by the graphics memory they need, with their licences.

Then, once she runs (part 3): the app's Home offers it, and **Settings > Models** lists every model with the programs that can run it and whether it fits. In the terminal it is `/model`, and
`/model qwen3` uses one. She tests a model first: does it answer, does it use tools, does it see pictures. A folder of your own is added in Settings > Models.

**Ollama's window.** Her instructions and tools take 14,000 to 22,000 tokens, depending on where you talk to her. Ollama gives a model far fewer by default and drops the beginning without a word, so a model chosen this way gets a window of its own:
a second name in Ollama's list (`cerys-qwen3-14b:64k`) for the same files. Taking the model off her list removes it again.

**llama.cpp** needs `llama-server` in your PATH. She starts it as a user service that can't reach any network. Ubuntu 24.04 forbids that, as it does the sandbox: there, start `llama-server --jinja -c 32768 -m <file>`
yourself, and she finds it at port 8080.

**Without a graphics card** she works too, with a small model and in **light mode**. A model reads her instructions and the descriptions of her tools before its first word, and a processor does that slowly: with a 2B model
on a laptop with two cores it would take about 17 minutes. When she tests a model, she measures this, says how long the first answer will take, and offers light mode: ten tools (web search and pages, reminders, memory,
reading and writing files, commands) and short instructions, so about a minute on the same laptop. It is your choice, for each model: `/model light on` or `off` in the terminal, or the Model tab in the app. What asks
first and what is refused is the same in both. While she reads, she shows about how long it still takes, and Stop works. What she has read stays in memory for half an hour after her last answer.

For another server, change this in `assistant/config/settings.toml`:

```toml
[model]
base_url = "http://127.0.0.1:11434/v1"
name = "qwen3:14b"
key_file = ""
```

`/model test` in the terminal (part 4) says whether the model really uses her tools, and whether it makes things up. Some only claim that they did something.
There is also an engine made for big models on one graphics card: [ENGINE.md](ENGINE.md).

## 3. Her brain

```bash
cd ~/cerys/assistant
uv sync --frozen --managed-python --extra voice   # leave out `--extra voice` for no voice (then use WITHOUT="search voice" below)
ASSISTANT_LOGIN=you@github scripts/setup_server.sh
```

The script makes an access token in `config/secrets.toml` (only you can read it), starts SearXNG on `127.0.0.1:8888` in Docker,
and downloads her voice models: Kokoro (about 330 MB, from GitHub) and the pinned faster-whisper small.en model (about 460 MB,
from Hugging Face), each verified against a SHA-256. Without Docker it leaves web search out; `WITHOUT="search voice"` leaves out
what you name (an install without the voice part installs no speech/TTS Python packages or models and leaves voice off; add it later with `--with voice`). `ASSISTANT_LOGIN` is the name you log in to Tailscale with; without Tailscale, any name will do. You can run it again.

```bash
mkdir -p ~/.config/systemd/user
cp ~/cerys/assistant/systemd/cerys.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now cerys
systemctl --user status cerys
```

She listens on `127.0.0.1:8190`, for this computer only. Opened in a browser here, that address says "forbidden": her pages want to know from Tailscale who you are
([part 6](#6-your-phone)). The terminal and the app don't need it.

Nothing is downloaded on startup: the speech model is installed by `setup_server.sh` above, verified by its pinned hash. If it is
absent, speech-to-text says so instead of fetching anything; setting `[stt] allow_model_download = true` (or `CERYS_ALLOW_MODEL_DOWNLOADS=1`)
opts into downloading the same pinned revision explicitly.

## 4. The terminal

```bash
uv venv --python 3.13 ~/.local/share/cerys/desk-venv
uv pip install --python ~/.local/share/cerys/desk-venv --require-hashes -r ~/cerys/assistant/desk/requirements.pinned.txt
ln -s ~/cerys/assistant/desk/cerys ~/.local/bin/cerys
```

Then type `cerys` in the folder of a project.

She can also search a project by meaning instead of by words. That takes about 5 GB more, most of it PyTorch:

```bash
uv pip install --python ~/.local/share/cerys/desk-venv --require-hashes -r ~/cerys/assistant/desk/requirements-docs.pinned.txt
```

`/help` lists everything. How free she is, you choose once for all of Cerys: in Settings > How free she is, on the phone, or here.

| | |
|---|---|
| `/permissions careful` | She asks before every command and every change of a file |
| `/permissions moderate` | **The one you start with.** She works by herself in the project folder, in a sandbox, and asks before the rest |
| `/permissions free` | She acts as you would. Only what can't be undone waits for you |
| `/permissions block ~/Taxes` | Your own list: `allow`, `ask` or `block` a command, a folder, a website or something she can do |

How free she is, is your decision, and what she does with it is your responsibility. A model can misunderstand you, make mistakes, or be tricked by a page it reads.

## 5. The app

```bash
cd ~/cerys
npm --prefix apps/cockpit/ui ci --ignore-scripts --no-audit --no-fund
npm --prefix apps/cockpit/ui run build
python3 bin/cerys-desktop auth set-password
python3 bin/cerys-desktop install                 # puts cerys-desktop in ~/.local/bin
cerys-desktop cockpit --build                     # the window; Rust compiles for a few minutes
cerys-desktop cockpit
```

`cerys-desktop doctor` says what is still missing. For approvals, the sandbox for plugins and the audit trail, build the kernel. It needs [Nim 2.2.14](https://nim-lang.org/install_unix.html),
and `libsodium-dev` and `libsqlite3-dev` on Ubuntu:

```bash
cd ~/cerys/cerys-kernel && mkdir -p bin && nim c -d:release -o:bin/cerysd src/cerysd.nim
```

Ubuntu, 24.04 and 26.04, also stops the kernel's own sandbox. What a plugin wants to run is refused then; it never runs unprotected. This allows it to the kernel alone:

```bash
sudo tee /etc/apparmor.d/cerysd <<'RULE'
abi <abi/4.0>,
include <tunables/global>
profile cerysd @{HOME}/cerys/cerys-kernel/bin/cerysd flags=(unconfined) {
  userns,
}
RULE
sudo apparmor_parser -r /etc/apparmor.d/cerysd
```

The **Think Tank** has a Python of its own, and a key for her model that opens nothing else:

```bash
cd ~/cerys/think-tank && uv sync --frozen
~/cerys/assistant/scripts/model_keys.py add thinktank
```

It shows you every web search before it goes out. More: [think-tank/README.md](../think-tank/README.md).

To encrypt your calendar, notes and more on the disk: `cerys-desktop state init`. Existing Planner, mailbox, network-log and kernel files are sealed on init/unlock. **There is no way back in without that password.**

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
for her name, and is off until you enable it. These two need packages and models of their own (`onnx-asr` and `kokoro-onnx`)
and haven't been tried on a clean machine yet.

## Backups

One encrypted file with her memory and conversations, your notes, calendar, settings and keys, and what the Think Tank made. It leaves out programs, models, logs, the network log, screenshots, coding jobs, rollback copies, secret-named files in her folder, and Cerys Desktop's desk cache/saved chats (it lists what it left out):

```bash
cd ~/cerys/assistant
.venv/bin/python scripts/backup.py make /media/usb-stick       # asks for a password
.venv/bin/python scripts/backup.py check /media/usb-stick/cerys-<date>.backup
```

**Without the password nobody can open it, you neither.** Keep it on another disk. On a new computer, set Cerys up, stop her, and put it back; what was there before is moved aside, not deleted:

```bash
systemctl --user stop cerys
.venv/bin/python scripts/backup.py restore cerys-<date>.backup --put-back
systemctl --user start cerys
```

`restore FILE --to FOLDER` only unpacks it, to take one thing out. It never runs by itself. For a timer of your own there are `--password-file` and `--keep N`. A restore decrypts into a temporary `~/.cache/cerys-restore-*` folder (0700, removed afterwards; a crash could leave it).

## Taking it off again

`./install.sh --remove`, or by hand:

```bash
systemctl --user disable --now cerys
rm ~/.config/systemd/user/cerys.service ~/.local/bin/cerys
cerys-desktop cockpit --stop; pkill -x cerysd              # the window and the kernel, if they run
docker rm -f cerys-searxng
cerys-desktop install --uninstall
```

What she knows is in `~/.local/share/cerys`, `~/.config/cerys` and `~/.cache/cerys`; what the app keeps is in `~/.local/state/cerys-desktop` and `~/.config/cerys-desktop`. Deleting these
folders deletes your conversations, memory, notes and calendar for good. What the Think Tank made is in `~/cerys/think-tank/data` and `~/cerys/think-tank/reports`.
