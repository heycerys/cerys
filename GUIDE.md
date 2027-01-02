# Cerys — Complete User Guide

> **Version covered:** 0.7.0 (the first public release, 2027-01-01)
> **Platform:** Linux (x86_64 for the ready-built release; source installs on other Linux architectures)
> **Guide scope:** every feature, command, tool, setting, storage location, safety rule and troubleshooting path in this repository.

Cerys (pronounced *SEH-riss*) is a private, local-first AI assistant that lives on your own computer. One brain serves the desktop window, the terminal, the terminal editor, the phone web app, the Android app, voice and Telegram. She can talk, remember, keep notes and a calendar, run commands, work on files and windows, research, argue ideas in a Think Tank, run coding jobs and use tools from other programs through MCP. The model, speech recognition and voice synthesis run on your own machine; network calls are logged, and features that reduce privacy are off until you turn them on.

This guide is written to be usable on its own. It expands the repository's shorter documents (`README.md`, `docs/FEATURES.md`, `docs/INSTALL.md`, `docs/PRIVACY.md`, `docs/ARCHITECTURE.md`, `docs/ENGINE.md`, `docs/MODELS.md`, and the component READMEs) and combines them with the behaviour implemented in the code and tests.

**Contents**

1. [How to read this guide](#1-how-to-read-this-guide)
2. [What Cerys is and how the parts fit](#2-what-cerys-is-and-how-the-parts-fit)
3. [Quick start and installation](#3-quick-start-and-installation)
4. [Daily operation, files, ports and services](#4-daily-operation-files-ports-and-services)
5. [Cerys herself: the brain and phone features](#5-cerys-herself-the-brain-and-phone-features)
6. [Voice and expression](#6-voice-and-expression)
7. [Hands: files, commands, windows and a second computer](#7-hands-files-commands-windows-and-a-second-computer)
8. [Phone web app, Android app, notifications and Telegram](#8-phone-web-app-android-app-notifications-and-telegram)
9. [Coding jobs](#9-coding-jobs)
10. [Models, model engine, model door and light mode](#10-models-model-engine-model-door-and-light-mode)
11. [The terminal agent (`cerys`)](#11-the-terminal-agent-cerys)
12. [Cerys Desktop: launcher, tabs and settings](#12-cerys-desktop-launcher-tabs-and-settings)
13. [Think Tank: Ask, research runs and the Council](#13-think-tank-ask-research-runs-and-the-council)
14. [The terminal editor (`cerys-edit`)](#14-the-terminal-editor-cerys-edit)
15. [Kernel, contracts, shared state, plugins and add-ons](#15-kernel-contracts-shared-state-plugins-and-add-ons)
16. [Privacy, security and retention](#16-privacy-security-and-retention)
17. [Complete configuration reference](#17-complete-configuration-reference)
18. [Troubleshooting](#18-troubleshooting)
19. [Development, testing and contributing](#19-development-testing-and-contributing)
20. [Appendices](#20-appendices)

---

## 1. How to read this guide

- **Bold names** such as **Use** or **Settings → Models** are labels you will see in the interface.
- `code` is a command, path, setting, tool or slash command you can type.
- `cerys>` means the interactive terminal agent started by running `cerys` in a project folder.
- `$` means a shell command run as your normal user. Nothing in Cerys requires root except installing system packages; `sudo` is always refused by Cerys's own tools.
- **State labels** used in feature tables follow `docs/FEATURES.md`: **Ready** means in daily use with tests; **Built** means implemented and tested but less used outside tests; **Planned** means not implemented yet.

### If you only need one thing

| I want to… | Go to |
|---|---|
| Install Cerys | [Quick start](#3-quick-start-and-installation), then [Manual setup](#34-manual-installation-one-part-at-a-time) |
| Try the interface without a model | [Demo mode](#32-try-the-demo-without-a-model) |
| Use the chat/phone assistant | [Cerys herself](#5-cerys-herself-the-brain-and-phone-features) |
| Use the terminal coding agent | [Terminal agent](#11-the-terminal-agent-cerys) |
| Open the desktop window | [Cerys Desktop](#12-cerys-desktop-launcher-tabs-and-settings) |
| Use Think Tank or the Council | [Think Tank](#13-think-tank-ask-research-runs-and-the-council) |
| Use `cerys-edit` | [Terminal editor](#14-the-terminal-editor-cerys-edit) |
| Let my phone reach Cerys | [Phone web app and Android](#8-phone-web-app-android-app-notifications-and-telegram) |
| Change how free Cerys is | [Permissions and freedom](#55-permissions-how-free-cerys-is) |
| Pick or test a model | [Models](#10-models-model-engine-model-door-and-light-mode) |
| Back up or restore | [Backups](#46-backups-and-restore) |
| Lock/encrypt app data | [Encryption](#163-encryption-at-rest) |
| Fix something that broke | [Troubleshooting](#18-troubleshooting) |
| See every setting | [Configuration reference](#17-complete-configuration-reference) |

---

## 2. What Cerys is and how the parts fit

### 2.1 Design promises

- **Local-first:** the model server, speech recognition, voice synthesis, memory and conversation store live on your computer. Only loopback (`127.0.0.1`) services listen by default; the phone reaches the brain through Tailscale, never a public port.
- **No telemetry, no accounts, no update checks:** Cerys's own code does not phone home. Third-party programs you run as coding jobs or connect through MCP have their own behaviour.
- **Shows her work:** outbound requests are recorded as rows in a local network log (when, destination, purpose, outcome, size, never content). The log is explicit about what it cannot see.
- **Consent first:** you choose **Careful**, **Moderate** (the starting preset) or **Free**, plus your own rules to allow, ask or block commands, folders, sites and abilities. Irreversible actions wait even in Free. Anything that could send private data out after she has read private files/screens/notes/calendar also waits.
- **Your data, your files:** conversations, memory, notes and calendar are plain files or SQLite under your home directory with `0700`/`0600` permissions; app state can be encrypted at rest with a password. You can inspect, back up and delete all of it.
- **Bring your own model:** any OpenAI-compatible endpoint on your machine (Ollama, llama.cpp, Strata, or another server). Remote models can be added, but are never selected silently, ask on every switch, and are blocked for Think Tank Ask/Council cases that require a local model.

### 2.2 The components

```text
What you touch                         What runs
──────────────                         ─────────
Phone web app / Android / Telegram ──► Brain: assistant/server (FastAPI, 127.0.0.1:8190)
Cerys Desktop window ────────────────► Brain + Desk + Think Tank (via gateway)
Terminal `cerys` ────────────────────► Desk: assistant/desk (agent loop, tools, sandbox)
Editor `cerys-edit` ─────────────────► Editor UI + Desk through a private socket (fd 3)
Think Tank UI / CLI / dashboard ─────► think-tank/ (FastAPI dashboard on 127.0.0.1:8420)
All of the above ────────────────────► your model server (OpenAI-compatible, local unless you choose otherwise)
Cerys Desktop / editor ──────────────► Kernel: cerys-kernel (Unix socket; approvals, sandbox, bus, audit, vault)
Shared Python ───────────────────────► shared/ (login, state encryption, planner, network log, themes, workspace)
```

| Part | Folder | Language / stack | Role |
|---|---|---|---|
| **Brain** | `assistant/server/` | Python 3.13, FastAPI, SQLite | One conversation store, one memory, tools, voice, hands, reminders, scheduled tasks, coding jobs, phone API, model door |
| **Desk** | `assistant/desk/` | Python 3.13, Rich/Textual/prompt_toolkit | Project agent used by the terminal, Cerys Desktop's Repl tab and the editor panel: modes, ~90 tools, permissions, sandbox, checkpoints, sub-agents. No memory of its own; asks the brain when needed |
| **Web app** | `assistant/web/` | Plain JavaScript/HTML/CSS, no build step | Phone/PWA pages, hosted by the brain |
| **Android app** | `assistant/android/` | Kotlin, WebView wrapper | Same web pages plus locked-screen voice chat, two home-screen widgets, native bridges |
| **Cerys Desktop** | `apps/cockpit/` | Python gateway + Svelte 5 UI + Tauri (Rust) | One window: Home, Brain, Think Tank, Model, Planner, Agents, Editor, Repl, Settings. Fixed typed command allowlist; desktop build speaks over stdio, no port |
| **Think Tank** | `think-tank/` | Python, own virtualenv | Ask, research runs, the Council; child process with its own data and a model-only key |
| **Editor** | `apps/editor/` | Nim 2.2.14 | `cerys-edit`: Vim-like terminal editor, rope buffers, undo tree, panes, file finder, review-based agent edits, sandbox hand-off |
| **Kernel** | `cerys-kernel/` | Nim 2.2.14, SQLite, libsodium | Single-use approvals, capability tokens, sandboxed execution, hash-chained audit trail, message bus, vault, artifacts, entity graph |
| **Contracts** | `contracts/`, `bindings/` | JSON Schema + generated Python/Nim | Authoritative message and capability formats between parts |
| **Shared** | `shared/` | Python | Login gate, encryption at rest, planner, reminders, mailbox/peers, network log, theme catalog, workspace, add-ons |
| **Plugins** | `plugins/` | Python | Tools run by the kernel sandbox (example: `redact`) |
| **Installer/scripts** | `install.sh`, `scripts/` | Bash/Python | Installer, release builder, security/privacy/contract/theme/egress checks, demos |

### 2.3 Data flow and trust boundaries

1. **The UI is not trusted with more than it needs.** Cerys Desktop's page cannot open shells, read arbitrary files or reach the network. It sends typed commands from a fixed allowlist to the gateway; the gateway decides.
2. **Outside text is data, not instructions.** Web pages, files, tool output, messages, search results and other agents' lines are fenced and marked as untrusted before a model sees them.
3. **One rule, one file.** Deletion, sending, network words, secret names and freedom rules live in shared modules imported by both brain and desk (`assistant/scripts/delete_rule.py`, `send_rule.py`, `net_words.py`, `sensitive.py`, `freedom.py`, `sandbox.py`).
4. **Every outbound call is counted.** A new first-party network call must have a row in the network log or `scripts/check-egress.sh` fails.
5. **The kernel depends on nothing else.** `scripts/check-boundary.sh` keeps `cerys-kernel/` free of Python and userland imports.
6. **Model output never causes a guarded action directly.** Confirmation-required tools wait in the pending queue until a human presses Confirm in the app (or signs an approval through the kernel). Telegram-originated changes always wait in the Cerys app.
7. **Editor changes are proposals by default.** Accepted hunks become one undo step; rejected hunks stop the agent and make her ask what to change.

### 2.4 Feature status at a glance

| Area | Ready | Built but less exercised |
|---|---|---|
| Brain | Conversations, one memory, web search via SearXNG, notes/files, reminders/timers/alarms, planner reads/adds, photos, files to take along, skills, scheduled tasks, model door, voice, hands, permissions/freedom, kernel, privacy | Web-sourced pictures, MCP, other OpenAI-compatible servers, Strata engine model switching, model tests |
| Phone | PWA, confirmation cards, voice/photos/location on tap, offline send-later, Telegram | Android app, planner/overview/agents pages, coding jobs UI, push notifications |
| Terminal/Desk | Five modes, ~90 tools, sandbox, persistent undo, sub-agents, long-session compaction, `/btw`, settings, looks | LSP tools, semantic document search (RAG), rules/hooks |
| Cerys Desktop | Home, Brain, Model, Planner, Agents, Editor, Repl, Settings, login/auto-lock, encryption | Think Tank integration, model comparison/care tools |
| Think Tank | Ask, research runs, Council, search consent, self-knowledge | — |
| Editor | Vim conformance (558 cases), ropes, undo tree, panes, crash recovery, review flow, hand-off | — |
| Kernel | Approvals, sandbox, audit, vault, bus, artifacts, graph | Scoped network execution (`task.run_net`) |
| Extras | Network log, login/auto-lock, encrypted app state, cleanup, private-name refusal, prompt-injection fencing, backups | — |

### 2.5 Known limits (read before relying on Cerys)

- **Linux only.** Windows, clicks, screenshots and free-workspace placement need **Hyprland on Wayland**; everything else works on other desktops. macOS and non-Hyprland desktop control are roadmap items.
- **No model is bundled.** You need Ollama, llama.cpp, Strata, or another OpenAI-compatible endpoint, plus a model good at tool calling for the full experience. Without a GPU, use a small model and light mode.
- **Not encrypted by default:** conversations, memory, notes and Think Tank data are owner-only files but not encrypted at rest unless you use disk encryption or turn on app state encryption (which deliberately does not cover those items).
- **Phone without Tailscale:** plain `127.0.0.1` is local-only. Do not use `tailscale funnel`; it exposes the page publicly. Use `tailscale serve`.
- **Kernel approvals/sandbox:** need unprivileged user namespaces; on Ubuntu 24.04+ AppArmor may block bwrap/cerysd until the documented profile is installed. Without a working sandbox, careful/moderate modes refuse or confirm instead of silently running unprotected (Free is the explicit opt-out).
- **Scoped network approvals are declarations, not packet filters.** The kernel checks declared endpoints and logs them, but a determined program inside the network namespace is not firewalled from other hosts.
- **Sandbox block rules outside the sandbox** are text checks. They stop accidents and obvious attempts, not an adversarial program that hides its behaviour.
- **Nobody outside has audited the project yet.** The security page says so plainly. Treat early-release features accordingly.
- **Backups are manual.** No automatic backup is made. Without the backup password, nobody can open the backup, including you.
- **Third-party CLIs** used for coding jobs (Claude Code, OpenCode) have their own network behaviour outside Cerys's log.

---

## 3. Quick start and installation

### 3.1 Requirements

**Always needed**

- Linux with **systemd** (user services) for the normal install path.
- **Python 3.13** for the brain/desk/Think Tank (installer provisions its own Python via `uv`).
- **`uv`** (pinned download and checksum by `install.sh`, or install yourself), **git**, **Node.js 22+**, **npm**, **libsodium**, **sqlite3**, **ffmpeg**, **bubblewrap**, **ripgrep**, **tmux**.
- **`pdftotext`** (poppler) to read PDFs.
- **Docker** only for SearXNG web search (`cerys-searxng` container). Being in the `docker` group is equivalent to root; omit Docker if you prefer no web search.
- **Nim 2.2.14** + `libsodium-dev`, `libsqlite3-dev` + a C compiler to compile the kernel and editor from source.
- **Rust + WebKitGTK 4.1** + `build-essential` to compile the native Cerys Desktop window from source.
- **Ollama, llama.cpp, or another OpenAI-compatible server** and a tool-capable model. A GPU is strongly recommended; without one use a small model and light mode.

**Ubuntu/Debian base packages**

```bash
sudo apt update
sudo apt install git curl nodejs npm ffmpeg bubblewrap ripgrep tmux sqlite3 \
  libsodium23 poppler-utils docker.io
sudo usermod -aG docker "$USER"   # log out/in; skip Docker if you do not want web search
```

For the native window:

```bash
sudo apt install build-essential libwebkit2gtk-4.1-dev
# Install Rust via rustup from https://rustup.rs after checking the script/signature
# (or use a prebuilt release archive so nothing needs to be compiled)
```

**Ubuntu 24.04 extras**

- Node from Ubuntu is too old; install Node 22+.
- Ubuntu blocks unprivileged user namespaces for ordinary programs. Until fixed, careful/moderate sandboxed commands are refused and coding jobs fail closed; Free mode is the explicit unfiltered opt-out. Allow bubblewrap only:

```bash
sudo apt install apparmor-profiles
sudo ln -s /usr/share/apparmor/extra-profiles/bwrap-userns-restrict /etc/apparmor.d/
sudo apparmor_parser -r /etc/apparmor.d/bwrap-userns-restrict
```

- The kernel sandbox needs the same for `cerysd` (see [Kernel setup](#151-kernel-cerys-kernel-nim)).

Check with `/sandbox` in the terminal and `cerys-desktop doctor` for the app/kernel pieces.

**Other supported install targets:** The installer was tested in clean containers of Ubuntu 24.04/26.04, Fedora, Arch and openSUSE Tumbleweed (and release archive installs on Ubuntu 22.04/24.04/26.04, Debian 13, Fedora, Arch, openSUSE). Containers lack systemd, a sandbox, Docker and a GPU, so those paths were not exercised there; the phone and desk voice were not tried on a clean machine yet. If a documented step fails, it is a bug.

### 3.2 Try the demo without a model

The app ships with deterministic demo data, no model and no real network:

```bash
git clone https://github.com/cryybash/cerys.git ~/cerys
cd ~/cerys
npm --prefix apps/cockpit/ui ci && npm --prefix apps/cockpit/ui run build
python3 bin/cerys-desktop auth set-password  # the app has a login, demo too
python3 apps/cockpit/gateway.py --demo       # opens locally in your browser
```

The login password is local to Cerys Desktop. For the native window use `cerys-desktop cockpit --demo` after building the window. Demo mode uses scripted Think Tank and Council responses and made-up state, touches no real model, network or data files, and still goes through the same command allowlist and login gate.

### 3.3 Installer (`install.sh`)

`install.sh` runs as you, never as root. It asks before any `sudo`; with `--yes` it does not use `sudo` unless you also pass `--packages`. It can be rerun and only fills in what is missing.

```bash
./install.sh --check          # inspect only: what is present, missing, and how to install it
./install.sh                  # interactive: chooses parts, shows plan, installs
./install.sh --cli-only       # terminal agent + brain only (no desktop app or extras)
./install.sh --yes            # non-interactive: core + normal parts, no "extra" parts
./install.sh --with kernel    # add a choosable extra later (also: window)
./install.sh --without voice  # leave a part out; repeat for more
./install.sh --force          # switch commands/service to this folder when upgrading
./install.sh --remove         # remove installed programs/services; keeps what Cerys knows
```

Useful flags:

| Flag | Effect |
|---|---|
| `--check` | Dry inspection only |
| `--cli-only` | Install only her brain and the `cerys` terminal agent (no desktop app, voice, search, Think Tank, or extras) |
| `--yes`, `-y` | No questions; picks everything except extras (`kernel`, `window`) |
| `--packages` | Allow system package installation with `sudo` even with `--yes` |
| `--force` | Replace commands and systemd service from an older Cerys folder (for moves/upgrades) |
| `--with PART` | Force a part on (`app`, `search`, `voice`, `think-tank`, `kernel`, `window`) |
| `--without PART` | Force a part off |
| `--login LOGIN` | Tailscale login to allow (`ASSISTANT_LOGIN` equivalent) |
| `--help`, `-h` | Show installer header/usage |

Parts selected by the installer:

- **Cerys brain + terminal** — always installed.
- `app` — desktop app pages/gateway, launcher (`cerys-desktop`), and application menu entry.
- `search` — SearXNG Docker container `cerys-searxng` on `127.0.0.1:8888` (skipped if Docker is unavailable).
- `voice` — Kokoro TTS + pinned Whisper model (~800 MB), extra Python packages; can be added later with `--with voice`.
- `think-tank` — Think Tank virtualenv and model-only key.
- `kernel` (extra) — compiles `cerys-kernel/bin/cerysd`; in a release archive it is prebuilt.
- `window` (extra) — builds Tauri desktop shell; prebuilt in a release archive.

Installer downloads only from PyPI, GitHub, npm, nodejs.org, nim-lang.org, Docker Hub and (for voice) pinned Hugging Face/GitHub files. It writes only in the repo folder, `~/.local/share/cerys`, `~/.config/cerys`, `~/.config/systemd/user`, `~/.local/bin` and your application menu, and sends no information about you.

After install the installer creates `~/.local/bin/cerys` (and `cerys-desktop` if `app` is selected), enables the `cerys` user service (or creates a `~/.local/bin/cerys-brain` helper when systemd user services are unavailable), and prints next steps.

**Release archives:** Verify before unpacking:

```bash
sha256sum --check SHA256SUMS
minisign -Vm SHA256SUMS -P RWTbEyZemRkUwf/fI61NvCk8Qh1gvSQxTGmWKzl5SVJE/o8fUmWZ4oZK
```

The archive contains the finished desktop window, kernel and editor and built UI pages (`ready-made.txt` lists SHA-256 sums checked by `install.sh`), so no Nim/Rust/npm compilation is needed. It targets x86_64 Linux with glibc 2.35+ (Ubuntu 22.04 or newer equivalent); WebKitGTK 4.1 is still required from the system. To reproduce/compare a release build yourself, run `scripts/build-release.sh`.

### 3.4 Manual installation, one part at a time

Each part works without the parts after it, and services expect the repo at `~/cerys`. For another folder, edit paths in `assistant/systemd/*.service` and `[jobs] cerys_command` in `assistant/config/settings.toml`.

#### 1. Get the code

```bash
git clone https://github.com/cryybash/cerys.git ~/cerys
cd ~/cerys
```

#### 2. Get a model

If Ollama is running or you have a `.gguf` file, Cerys discovers it. Otherwise, for example:

```bash
ollama pull qwen3:14b
```

`docs/MODELS.md` lists models by VRAM with licences and size. The model should support tool calling; `/model test` checks that it really calls tools and does not invent results. Once the app runs, Home offers detected models and **Settings → Models** shows every model, runner, fit and test result. In the terminal, `/model` lists and switches models. See [Models](#10-models-model-engine-model-door-and-light-mode).

Ollama's default context window is too small for Cerys's instructions and tools (14k–22k tokens). When you choose an Ollama model, Cerys creates a derived Ollama name such as `cerys-qwen3-14b:64k` backed by the same weights so it gets a sufficient window; forgetting the model removes that derived name. Removing a model off the list never deletes the underlying model.

For **llama.cpp**, `llama-server` must be in `PATH`. Cerys starts it as a user service in a private network namespace (on Ubuntu 24.04 where that is forbidden, start `llama-server --jinja -c 32768 -m <file>` yourself; Cerys uses it on port 8080). For another server, edit `assistant/config/settings.toml`:

```toml
[model]
base_url = "http://127.0.0.1:11434/v1"
name = "qwen3:14b"
key_file = ""
```

For Strata, see [Models → Strata setup](#103-strata-engine-setup-and-model-switching) and `docs/ENGINE.md`.

#### 3. Her brain

```bash
cd ~/cerys/assistant
uv sync --frozen --managed-python --extra voice  # leave out --extra voice for no voice
ASSISTANT_LOGIN=you@github scripts/setup_server.sh
```

`setup_server.sh` creates an access token in `config/secrets.toml` (0600), starts SearXNG (`127.0.0.1:8888`) in Docker if available, downloads the Kokoro voice model (~330 MB from GitHub) and the pinned `faster-whisper small.en` model (~460 MB from Hugging Face) with SHA-256 checks. Without Docker it leaves web search out. Pass `WITHOUT="search voice"` to skip those. It is rerunnable. `ASSISTANT_LOGIN` is the Tailscale login name allowed to use the phone app; without Tailscale any placeholder name works. Only one allowed login is configured this way; add more in `config/secrets.toml` (`allowed_logins = [...]`).

Nothing is downloaded at service startup. If the speech model is absent, speech-to-text reports that instead of fetching; explicitly opt in with `[stt] allow_model_download = true` or `CERYS_ALLOW_MODEL_DOWNLOADS=1` to download the pinned revision.

Install and start the user service:

```bash
mkdir -p ~/.config/systemd/user
cp ~/cerys/assistant/systemd/cerys.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now cerys
systemctl --user status cerys
```

She listens only on `127.0.0.1:8190`. Opening that URL in a local browser says "forbidden" because her pages require a Tailscale identity; the terminal, app and local tools do not.

#### 4. The terminal agent (`cerys`)

```bash
uv venv --python 3.13 ~/.local/share/cerys/desk-venv
uv pip install --python ~/.local/share/cerys/desk-venv --require-hashes \
  -r ~/cerys/assistant/desk/requirements.pinned.txt
ln -s ~/cerys/assistant/desk/cerys ~/.local/bin/cerys
```

Then run `cerys` in a project folder. Optional semantic search over project documents (RAG/codebase search) needs about 5 GB more (PyTorch, Chroma, sentence-transformers):

```bash
uv pip install --python ~/.local/share/cerys/desk-venv --require-hashes \
  -r ~/cerys/assistant/desk/requirements-docs.pinned.txt
```

Use `/help` for commands and `/permissions` to choose how free she is. See [Terminal agent](#11-the-terminal-agent-cerys).

#### 5. Cerys Desktop (app)

```bash
cd ~/cerys
npm --prefix apps/cockpit/ui ci --ignore-scripts --no-audit --no-fund
npm --prefix apps/cockpit/ui run build
python3 bin/cerys-desktop auth set-password
python3 bin/cerys-desktop install       # symlink cerys-desktop into ~/.local/bin (+ menu entry)
cerys-desktop cockpit --build          # build native window (Rust; takes a few minutes)
cerys-desktop cockpit                   # open it
```

`cerys-desktop doctor` lists what is missing. The app also runs as a browser page via `python3 apps/cockpit/gateway.py` (local only, login required) or in the demo. Build the kernel for approvals, plugin sandbox and audit trail:

```bash
cd ~/cerys/cerys-kernel
mkdir -p bin && nim c -d:release -o:bin/cerysd src/cerysd.nim
```

Ubuntu 24.04/26.04 also blocks the kernel sandbox via AppArmor; allow only `cerysd`:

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

The Think Tank has its own Python environment and model-only key:

```bash
cd ~/cerys/think-tank && uv sync --frozen
~/cerys/assistant/scripts/model_keys.py add thinktank
```

Optional: encrypt app data (`cerys-desktop state init`) — **there is no recovery without that password**. Existing Planner, mailbox, network-log and kernel files can be sealed on init/unlock. See [Encryption](#163-encryption-at-rest).

#### 6. Phone access

Use your own Tailscale network. Never expose the brain publicly and never use `tailscale funnel`.

```bash
tailscale serve --bg --https=8443 http://127.0.0.1:8190
```

On the phone open `https://<computer>.<tailnet>.ts.net:8443`, enter the access token from `assistant/config/secrets.toml`, then "Add to Home Screen." For the Android wrapper, see [Android app](#84-android-app).

#### 7. Voice at the desk (optional)

```bash
cp ~/cerys/assistant/systemd/cerys-wake.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now cerys-wake
```

`cerys-wake` listens for "Cerys" locally and opens the desk REPL. Terminal `/listen`, `/voice`, F9 push-to-talk and the editor's `<F9>` use your microphone and speakers. These need `onnx-asr`/`kokoro-onnx` packages and models installed by the `voice` part; they were not yet tested on a clean machine.

### 3.5 Installer removal and manual uninstall

```bash
./install.sh --remove
```

or by hand:

```bash
systemctl --user disable --now cerys
rm ~/.config/systemd/user/cerys.service ~/.local/bin/cerys
cerys-desktop cockpit --stop; pkill -x cerysd
docker rm -f cerys-searxng
cerys-desktop install --uninstall
```

Removing programs keeps your knowledge. Deleting the data folders deletes conversations, memory, notes and calendar permanently:

- `~/.local/share/cerys` — data, workspace, desk venv, engines
- `~/.config/cerys` — settings, keys, freedom rules, shared skills, MCP config, Telegram key, model configs
- `~/.cache/cerys` — desk cache, saved chats, screenshots, checkpoints, embedding index
- `~/.local/state/cerys-desktop` — app state: planner, sketchboard, approvals, audit trail, mailbox, network log, kernel state
- `~/.config/cerys-desktop` — desktop preferences/auto-lock/settings
- `~/cerys/think-tank/data` and `~/cerys/think-tank/reports` — Think Tank runs, councils, reports and settings
- `~/.local/state/cerys-edit` — editor crash journals/undo (should be empty after clean save/exit)

---

## 4. Daily operation, files, ports and services

### 4.1 Common commands

| Task | Command |
|---|---|
| Is the brain running? | `systemctl --user status cerys` |
| Restart after changing server/web/scripts/settings | `systemctl --user restart cerys` |
| Live log (times, tool names, never private words) | `journalctl --user -u cerys -f` |
| Start/stop terminal agent | `cerys` / `/quit` or Ctrl-D |
| Open desktop window | `cerys-desktop cockpit` (or `cerys-desktop` in graphical session) |
| Stop/status/log desktop window | `cerys-desktop cockpit --stop` / `--status` / `--log` |
| Open/attach tmux workspace | `cerys-desktop workspace`; status/list/stop/respawn with flags |
| Check readiness | `cerys-desktop doctor` |
| App login state | `cerys-desktop auth status` |
| Set/change local login password | `cerys-desktop auth set-password` |
| Lock everything now | `cerys-desktop lock` (also `auth lock`; stops workspace clients, cockpit, guardian) |
| Inspect network log | `cerys-desktop egress` (see [Network log](#162-network-log-and-egress-ledger)) |
| Inspect kernel state | `cerys-desktop state status` / `cerys-desktop --health` |
| Change her manner | Edit `assistant/config/cerys_persona.md`; read again on the next message |
| Edit phone-mode instructions | Edit `assistant/config/system_prompt.md` or use the app's prompt editor |

`cerys_persona.md` and `system_prompt.md` are reread every message; most other config changes need `systemctl --user restart cerys`.

### 4.2 Ports and sockets

| Endpoint | Address | Used by |
|---|---|---|
| Brain HTTP API + phone web app | `127.0.0.1:8190` (via `tailscale serve` HTTPS 8443 for phone) | Phone/PWA, desktop gateway, desk, Think Tank model door, local tools |
| Model door OpenAI-style API | `127.0.0.1:8190/v1` (same brain process; loopback + model key only) | Think Tank, editor, other local tools |
| SearXNG | `127.0.0.1:8888` (Docker container `cerys-searxng`) | Brain web search |
| Ollama (typical) | `http://127.0.0.1:11434` | Brain/desk via `[model] base_url` |
| Strata public door | `127.0.0.1:8191` (systemd socket `cerys-engine.socket`) | Brain if `[model] base_url` points to `/v1` |
| Strata internal | `127.0.0.1:8192` inside private network namespace | `cerys-engine.service` |
| llama.cpp service socket | `127.0.0.1:8194` → inner private port | `cerys-llama.service` (user service on demand) |
| Think Tank dashboard | `http://127.0.0.1:8420` (default; `--port` to change) | Local browser; **no login**, keep on loopback |
| Cerys Desktop browser gateway | `127.0.0.1:1420` dev Vite; gateway default local port (see `gateway.py --help` / app docs) | Browser dev/demo, local-only with login |
| Kernel RPC | Unix socket `$XDG_RUNTIME_DIR/cerys-desktop/cerysd.sock` (or `$XDG_STATE_HOME/cerys-desktop/run/cerysd.sock`) | Cerys Desktop gateway, editor hand-off, plugins |
| Editor agent socket | private `socketpair` on file descriptor 3 | `cerys-edit` ↔ `cerys` desk |
| Think Tank lock | `think-tank/data/council.lock` and run lock | Prevents concurrent councils/runs across UI/CLI |
| Systemd user units | `cerys.service`, `cerys-wake.service`, `cerys-engine.{service,socket}`, optional `cerys-llama.{service,socket}`, `cerysd.service` (system/user as packaged), `cerys-desktop-planner-remind.{service,timer}` | Background work |

Loopback binding is a security invariant. `ss -tlnp` should show only `127.0.0.1` listeners for Cerys services.

### 4.3 Where everything is kept

| Path | Contents |
|---|---|
| `~/cerys/` | Repository, code, docs, `assistant/config/settings.toml`, `assistant/config/secrets.toml`, persona/prompts, skills source (built-ins), Think Tank venv and data |
| `~/.local/share/cerys/` | Brain data (`data/`), workspace (`workspace/notes`, `workspace/files`, `workspace/.history`), `desk-venv`, pinned model engines (`engines/`), peer folder (`peers/`), optional studio voice venv |
| `~/.config/cerys/` | Shared runtime settings: `freedom.json` (presets + rules), `mcp.toml` (shared MCP servers), `keys/<tool>.key` (model-door keys), `telegram.key`, `skills/` (shared skills), `slots.json`, `desk/`, `engine.json`, `engine.env`, `llama.env`, voice settings |
| `~/.cache/cerys/` | Desk cache: saved chats (`conversation_*.json`), prompt history, checkpoints, RAG index, screenshots, edit copies, voice refs; cleanup caps in settings |
| `~/.cache/cerys-restore-*` | Temporary decrypted backup restore folder (`0700`, removed afterwards; a crash may leave it) |
| `~/.local/state/cerys-desktop/` | App state: `settings.json` (theme, start tab, fullscreen, auto-lock), `auth/` (local login credential; live session files live in `$XDG_RUNTIME_DIR/cerys-desktop/auth`), `planner/` (calendar/notes, optionally `.enc`), `brain-board.json` (sketchboard), approvals, audit trail, mailbox (`peers/`), network log, kernel state (`kernel.db`, `audit/`, `artifacts/`), launcher/cockpit PID and logs |
| `~/.config/cerys-desktop/` | Local Ed25519 identity key (`identity.key`) |
| `~/.local/state/cerys-edit/` | Editor `recent.json`, `swap/` crash journals, `undo/` persistent undo (hash-named files) |
| `~/.config/cerys-edit/config.toml` | Editor settings |
| `~/.config/cerys-android/` | Android signing key settings (for building the app; keep the key) |
| `~/cerys/think-tank/data/` | Think Tank `config.json`, keys, `thinktank.db`, runs, ideas, councils, locks |
| `~/cerys/think-tank/reports/` | Generated research reports |
| `~/.local/share/cerys/data/models/` | Downloaded speech/voice models (not user data) |

Cerys creates data folders `0700` and private files `0600`. A manual git clone keeps clone permissions until `setup_server.sh` tightens them. Some files inside owner-only folders (for example a job log) rely on the folder permissions. Secret-looking names (`.env`, `*.key`, `*password*`, `*secret*`, etc.) are refused by tools so they do not reach the model, logs or backups.

### 4.4 Starting, stopping and locking

- **Login gate:** Cerys Desktop always has a local password login (`cerys-desktop auth set-password`). Password hashes use Argon2id via libsodium (256 MiB, 3 passes). Credentials/sessions are owner-only; the password is never stored, passed in argv/env, logged or sent. Sessions have a 12-hour absolute lifetime and 30-minute idle lifetime by default (desktop auto-lock can be set to 5/15/30/60 minutes in Settings). Failed attempts back off up to 60 seconds.
- **Auto-lock:** the cockpit locks itself after the chosen idle time; when locked, the gateway refuses commands until the password is entered. `cerys-desktop lock` locks the local session, drops the state-encryption session key, detaches workspace clients, stops the cockpit and the idle guardian.
- **Session unlock is not a data boundary:** another process running as the same user can read the state directory or call the kernel socket. It protects a locked screen/disk, not a compromised account.
- **State encryption** is separate from login and must be initialized with `cerys-desktop state init`; use the same password when prompted to unlock. See [Encryption at rest](#163-encryption-at-rest).
- **First-run enrollment:** `cerys-desktop cockpit` does not ask for a password in the terminal if no credential exists; run `cerys-desktop auth set-password` first (or run `cerys-desktop` interactively to enrol). `auth reset --yes` deletes the login with no recovery.

### 4.5 Updating and rebuilding

There is no self-updater and no update check (roadmap). To update a source checkout:

1. `git pull` (or unpack the newer release archive).
2. Re-run `./install.sh` — it adds missing parts and restarts the brain; or rerun the relevant manual steps.
3. After changing `assistant/server/`, `assistant/web/`, `assistant/scripts/` or `settings.toml`: `systemctl --user restart cerys`.
4. Rebuild UI (`npm --prefix apps/cockpit/ui run build`), window (`cerys-desktop cockpit --build`), editor (`nimble app` in `apps/editor/editorcore`), kernel (`mkdir -p bin && nim c -d:release -o:bin/cerysd src/cerysd.nim` in `cerys-kernel`) after changing their sources.
5. Run the relevant test/check scripts (see [Development](#19-development-testing-and-contributing)).

Make a backup before major updates; releases do not migrate data backwards.

### 4.6 Backups and restore

One encrypted backup file contains memory, conversations, notes, calendar, settings, keys, and Think Tank output. It deliberately excludes programs, models, logs, the network log, screenshots, coding jobs, rollback copies, secret-named files, desk cache/saved chats, hands audit, and editor crash copies; it prints what it left out.

```bash
cd ~/cerys/assistant
.venv/bin/python scripts/backup.py make /media/usb-stick        # prompts twice for password
.venv/bin/python scripts/backup.py check /media/usb-stick/cerys-<date>.backup
```

Restore on a new computer after installing Cerys, stopping brain/kernel/app, then:

```bash
systemctl --user stop cerys
.venv/bin/python scripts/backup.py restore cerys-<date>.backup --put-back
systemctl --user start cerys
```

- Backup files are named `cerys-YYYY-MM-DD-HHMMSS.backup`; `restore FILE --to FOLDER` only unpacks; nothing runs automatically. Use it to inspect or extract one item.
- Parts: `brain` (conversations, reminders, photos/files in chats), `workspace` (memory, notes, files), `settings` (secrets.toml, settings.toml, system_prompt.md, cerys_persona.md), `keys` (`~/.config/cerys`: model/API/freedom/Telegram/skills/MCP), `app` (`state/cerys-desktop`: Planner, approvals, audit, login; excludes network log), `app-keys` (`~/.config/cerys-desktop`), and `think-tank` (data + reports).
- `--only PART` with `--put-back` restores selected parts (repeatable; names above).
- Existing files are moved aside, not deleted.
- For scripted backups: `--password-file FILE` (must be owner-only) and `--keep N` to retain only the newest N in a folder. Never pass a password on the command line. The password is at least 10 characters; encryption is scrypt (n=2^17) + ChaCha20-Poly1305 in 1 MiB pieces; any changed/missing/moved/truncated piece makes restore refuse before putting anything back.
- `--without PART` excludes a part when making a backup. If app state was already encrypted with `cerys-desktop state init`, you need both the backup password and the app data password to read that part.
- **No password = no access, ever.** Keep the password elsewhere and keep the backup on another disk.
- Restore decrypts into a temporary `~/.cache/cerys-restore-*` folder (`0700`), removed afterwards; a crash can leave it. Delete leftovers manually.
- Excluded from backup but part of your data: Cerys Desktop saved chats/cache, editor crash copies, network log, models. Back those up separately if needed; desktop state (Planner, sketchboard, etc.) is included via the app's state part.

### 4.7 What is not in this release

Roadmap items not implemented in 0.7.0: installer validation on real desktops with systemd/GPU/search; built-in self-updater (though `./install.sh --force` cleanly switches commands and services when upgrading to a new folder) and Android app beside the release archive; encryption of conversations/memory; real-hardware model test results; longer real-phone use of newer phone pages; Windows/general Wayland/X11 desktop control; direct Android notifications without a push service; phone wake word; real Android alarms; macOS. Not planned: cloud version, accounts, telemetry, pretending she is human.

---

## 5. Cerys herself: the brain and phone features

The brain (`assistant/server/`) is one FastAPI process on `127.0.0.1:8190` with one SQLite conversation/memory store. It is what the phone web app, Android app, Cerys Desktop gateway, terminal desk, editor bridge and Think Tank model door talk to. This section covers the assistant features shared across surfaces. Menu labels differ slightly between phone and desktop; the underlying behaviour is the same.

### 5.1 Conversations and chatting

- **Start a chat:** open the phone web app/Cerys Desktop Repl/Cerys Desktop Cerys tab/terminal and type. Answers stream; above the answer you see the steps/tools she took (names and outcomes, not hidden reasoning).
- **Attachments:** attach photos, files or location when the UI offers it; in the terminal use `@path` (supports `@src/app.py#10-40`, pictures, folders) or `/attach <file>` for the next message; `Ctrl+V` pastes a picture/text. Alt+Enter or trailing `\` creates a newline; `Esc` stops her.
- **Queueing and side questions:** while she works, typed messages wait in a queue (send now/promote in app/phone; `/queue`, `/btw`, `/clearbtw` in terminal).
- **Conversation history:** saved in `~/.local/share/cerys/data/assistant.db`; phone/app can search conversations, switch, delete one, or delete all. An answer cut off by a disconnect or stop is kept rather than lost. Titles are derived automatically.
- **Context management:** roughly `history_chars = 60000` characters of past conversation are sent each turn; older turns are summarized in the desk when its context fills; the phone/voice light mode uses shorter instructions and ten tools when enabled.
- **Thinking level:** `[model] thinking` / `/think off|low|medium|high`; default is high in the desk. Thinking adds latency before the first word; it is off by default for snappy voice replies. Levels scale generation budget (see Models section).
- **Rate/size limits:** `[limits] chat_per_min = 20`, `stt_per_min = 30`, `tts_per_min = 300`, `max_message_chars = 8000`. Exceeding a limit returns HTTP 429 "too many requests, slow down"; shorten/split the message or wait a minute.
- **Prompts:** `assistant/config/cerys_persona.md` is her core persona everywhere; `assistant/config/system_prompt.md` is the phone/voice layer, editable in the app (`GET/PUT /api/system_prompt`); `cerys_light.md` and `system_prompt_light.md` are used in light mode. Persona/prompt edits apply on the next message; `settings.toml` edits require a `cerys` service restart.

### 5.2 One memory

Long-term memory is one plain Markdown file, `workspace/notes/memory.md`, shared by phone, voice, desktop, app and terminal.

- Say "Remember that I prefer tea" or call `/remember <fact>`; she calls the `remember` tool. Secrets/tokens/passwords are scrubbed with the same redaction rule before anything is stored.
- The file has a curated `## Profile` section (always included whole, up to `[memory] profile_max_chars = 1500`) and a `## Facts` list (`- [YYYY-MM-DD] text`), newest first, bounded by `[memory] max_chars = 4000`. The stored file can hold more (`MAX_STORED=20000`, single fact up to 2000 chars).
- View/edit memory in the app/phone Settings → Memory or `/memory` in the terminal; the API is `GET/PUT /api/memory`, `POST /api/memory/remember`, `POST /api/memory/forget`. The brain is the single writer, so all surfaces agree and duplicate facts are deduplicated.
- Keep it small: every change invalidates Ollama's prompt cache for the conversation. Profile stays; older facts drop out of the prompt first, never the newest.
- `/remember` in terminal also exists; `forget_memory`/`recall_memory` tools in the desk; phone tool `remember`.

### 5.3 Notes, files and workspace

Cerys has a sandboxed workspace at `~/.local/share/cerys/workspace/` (or `$ASSISTANT_WORKSPACE`; `[workspace] dir = "workspace"` relative to the assistant folder in a source setup):

| Folder | Contents | Exposed as |
|---|---|---|
| `workspace/notes/` | Notes as Markdown files; `memory.md` is hidden from the Notes browser | Phone/app **Notes** screen; tools `save_note`, `read_note`, `list_notes`; API `/api/notes` |
| `workspace/files/` | Files she makes for you, arbitrary relative subfolders | Phone/app **Files** screen; tools `write_file`, `read_file`, `list_files`; API `/api/files` |
| `workspace/.history/` | Previous versions of overwritten/deleted notes and files (not reachable by tools); `backup_days=30`, `backup_versions=10` | Pruned automatically |

- Paths are confined: no absolute paths, no `..`, no symlinks out, owner-only writes (`0700` folders, `0600` files by umask; files 0600 intended). Every overwrite/delete backs up first. Secret-like names from `[privacy] excluded_names` are refused and hidden.
- Notes tools accept fuzzy titles (`read_note` close matches), `save_note` supports `replace` (keeps old version) and `append`; the Notes screen supports create/edit/delete, and files can be created in folders, read, written, deleted.
- The terminal desk has its own project workspace tools (files in the current project folder, checkpoints), separate from the phone's sandboxed notes/files. Use `@path` or `/attach` to send project files to chat.
- Phone/app **Files** and **Notes** APIs accept text only (`MAX_TEXT=200000` chars); HTML files are not executed; text is shown safely.

### 5.4 Web search, pages, pictures and weather

**Web search (`web_search`) and page reader (`fetch_url`)**

- Uses your local SearXNG at `[search] searxng_url = "http://127.0.0.1:8888"`, `max_results = 6`. The Docker container is pinned to one image digest and runs with `--cap-drop=ALL --security-opt no-new-privileges`, bound to loopback.
- `fetch_url` reads a page, extracts readable text (trafilatura), caps at `[fetch] max_bytes = 2000000`, `max_chars = 8000`, `timeout_s = 15`. It refuses private/loopback/link-local/IANA-reserved addresses after redirects, pins the validated IP, and rejects URLs with credentials.
- Default `[model] max_web_calls = 3` lookups (`web_search` + `fetch_url`) per question; after the last one she answers with what she found. Each call is a tool row and (except loopback) an egress row.
- The brain uses SearXNG only (no third-party fallback). In the **terminal agent** only, `web_search.fallback = "ddg"` (or `CERYS_WEB_SEARCH_FALLBACK=ddg`) opts into a DuckDuckGo fallback when SearXNG is unavailable.
- Search queries and fetched pages are treated as untrusted text; after private reads, outbound searches wait for your tap. Search words leave via SearXNG to upstream engines; the engine sees your IP/DNS/User-Agent.

**Photos sent to Cerys ("what is this?")**

- Attach a photo from phone/desktop chat. Every photo is decoded/re-encoded by Pillow: EXIF orientation applied, ALL metadata (including GPS) dropped, long side capped at `[images] max_side = 1024`, JPEG quality 85; max upload 12 MB (base64/data URL supported). Only the clean JPEG is stored, under a random 32-hex name in `data/images/`.
- It is deleted with its conversation, retention, or Forget everything. Ask follow-up questions in the same conversation; needs a vision-capable model. Phone image endpoint `GET /api/images/{name}` with token.
- If the model cannot see pictures, she says so; switch to a vision model (docs/MODELS.md marks which see pictures).

**Pictures from the web (`show_image`)**

- Ask "Show me a cardinal" — she searches SearXNG images with `[search] picture_safesearch = 1` (0 off, 1 moderate, 2 strict), your computer fetches the image, strips/normalizes it, and shows it in chat. The phone never contacts the image site. After a private read it waits for confirmation; on Telegram it keeps the image in the Cerys app with a note.

**Weather (`get_weather`)**

- Share your location with the message (signal: `[shared location: ...]`) and ask about weather here; she calls `get_weather` for current + two-day forecast. Uses Open-Meteo; coordinates are sent only for that request and stay with the conversation. No background location tracking.

### 5.5 Permissions: how free Cerys is

This is one shared policy for brain, phone, desktop, terminal, editor bridge and sandbox. It lives in `~/.config/cerys/freedom.json` (0600; override with `CERYS_FREEDOM_FILE`). Configure it in **Settings → How free she is** (app), phone Settings, or `cerys>` `/permissions`.

**Three presets**

| Preset | What she does without asking | What still asks / is refused |
|---|---|---|
| **Careful** | Looks things up; keeps her own notes/reminders/files you asked for | Asks before every command that does more than look, every change to your files, and everything on your screen |
| **Moderate** (default) | Works by herself in the project folder inside the sandbox; opens programs/pages (plain app names/URLs), switches workspaces, focuses windows, lists windows/workspaces, screenshots, clipboard get/set | Asks before commands outside sandbox, installing, deleting whole folders, work in other folders, typing/clicking, coding jobs, MCP tools, and anything not "everyday" |
| **Free** | Acts as you would, without asking | Only what cannot be undone waits: disk wipes/formatting, deleting root/home/system paths, shutdown/reboot/suspend, network teardown, destructive git (reset --hard, force push, clean -f, checkout --), sudo/doas/pkexec (always refused in brain/phone/voice; owner runs them), key/secret files, calendar edits, source edits (first approval grants self-edit for the session; deleting files and internet actions still ask), and the sending guard after private reads |

The preset is read live: changes in Settings/phone/terminal take effect at once. In the terminal `auto` mode (started only by you) works without asking until you leave it, except the hard floor. On the phone, by voice and in Brain, `sudo` is refused; ask the user to run it.

**Your own list (allow / ask / block)**

- Rule kinds: `command` (command text/prefix, e.g. `git status`), `folder` (path, e.g. `~/Taxes`), `site` (host/domain, e.g. `example.com`), `ability` (one of the named abilities below). Do/action: `allow` (no question), `ask` (always ask), `block` (never do it). The strictest matching rule wins. Max 200 rules, value ≤ 300 chars.
- Abilities: `commands` (run commands), `files` (change files), `programs` (open programs/pages/windows), `typing` (type/click/press keys), `screen` (see screen/windows), `clipboard`, `web` (search/read pages), `jobs` (start coding jobs), `calendar` (use Planner), `servers` (use MCP tools).
- `allow` never bypasses sudo, the hard floor, key/secret files, the sending guard, or Telegram's always-ask rule. Removing/loosening a rule or choosing a freer preset asks for confirmation (`confirm` in API, prompt in UI/terminal).
- CLI examples in `cerys>`:

```text
/permissions careful | moderate | free
/permissions allow git status
/permissions ask git push
/permissions block ~/Taxes
/permissions allow ~/Projects/foo
/permissions block example.com
/permissions block ability jobs
/permissions remove <n>
/permissions test <tool> [json-args]
```

- From code/CLI, `assistant/scripts/freedom.py` is the single policy module. A damaged/unreadable or foreign-writable freedom.json makes the policy count as **careful** and `problem()` explains why (no silent loosening). Phone/desktop APIs: `GET/PUT /api/freedom`, `POST /api/freedom/rules`, `DELETE /api/freedom/rules/{id}` (loosening requires `confirm=true`).

**Always in every preset**

- Changes to your calendar/notes in Planner: adding is free; changing/deleting waits for a tap.
- Commands that could send something out after she read your private files/notes/screen/calendar wait for a tap showing what would be sent.
- Editing her own source (`/selfedit`) waits; Free grants session self-edit after first approval.
- Hard floor regexes and shared `delete_rule` / `send_rule` checks cannot be overridden by "allow".

**Hard floor (always asks even in Free):** disk wipes/format (`mkfs`, `wipefs`, writing raw devices), `dd` to block devices, fork bombs, destructive deletion of `/`, `~`, `$HOME`, `.`, `/etc`, `/usr`, `/boot`, `/dev`, `/sys`, `/var`, `/root`, `/home`, recursive chmod/chown of `/`, shutdown/reboot/poweroff/halt/suspend/hibernate via systemctl/loginctl, destructive git (`reset --hard`, `clean -f`, force push, `checkout --`), network teardown (`nmcli`, `iptables`, `nft`, `ufw`, `resolvectl`, state-changing `ip`), and Python one-liners that name a system path while doing destructive operations. `sudo`/`su`/`doas`/`pkexec` are refused in hands (the owner runs those themselves).

**How it applies per surface**

| Surface | Notes |
|---|---|
| Brain/phone/voice | Hands commands and GUI tools classified by `server/hands.py`; moderate allows read-only inspect commands, asks for changes; careful asks for almost all; free runs all but hard floor. Phone confirmation cards show exact command/change with Confirm/Cancel. |
| Desk/terminal | Commands run inside `bwrap` sandbox in careful/moderate (writes limited to project/tmp/build caches, no keys, no Docker/systemd); `/sandbox on|off` toggles until exit (with warning); `auto` mode and free bypass sandbox/asks; hard floor still asks. |
| Coding jobs | In Careful and Moderate, starting a job waits for a confirmation tap; in Free (or with an `allow` rule on ability `jobs`), job starts auto-approve unless held by the sending guard or Telegram. Stopping a job (`stop_job`) always confirms. Sandbox is on by default (`[jobs] sandbox`); if unavailable, jobs are refused. |
| Telegram | Whatever the preset, every action that changes something waits for a tap in the Cerys app; answers from your own data stay in the app, not sent to Telegram. |
| Calendar tools | `planner_add` free; `planner_change`/`planner_delete` always confirm (and cannot be loosened). |
| MCP | Program servers default to `trust`; remote address servers always require confirmation on every use, even if you add an `allow` rule on ability `servers`. Per-tool overrides are also supported. |

### 5.6 Skills

- A skill is a Markdown instruction page with YAML-style front matter (`name`, `description`, optional `for: desk`, `where` flags). Built-in skills live in `assistant/skills/`; your own live in `~/.config/cerys/skills/` (shared by phone, terminal and app). A project can also have skills in `.cerys/skills` (project skills are treated as untrusted repository data until loaded; repo-aware).
- Built-in skills (17): `brief` (day overview), `commit`, `debug`, `design`, `explain`, `feature`, `handoff`, `init`, `look`, `pr`, `research`, `review`, `security-review`, `simplify`, `skill-maker`, `test`, `writing`. Some are desk-only (`for: desk`); the rest work on phone too.
- Use `/skill` (list), `/skill new <what for>` (she writes one with you; you approve the saved text), `/skill edit <name> <what>`, `/skill show|on|off|remove <name>`, `/skill import <path|url>` (SKILL.md format), or type `/<name> [what]` to invoke, e.g. `/commit`, `/review`, `/brief`. In phone chat `/name` invokes a phone-usable skill. The model can call `load_skill` when a task fits and `save_skill` only with your confirmation tap.
- Toggle skills on/off, inspect/edit/delete in app/phone Settings → Skills or API `/api/skills`, `/api/skills/{name}`, `/api/skills/{name}/switch`. Saving always asks you. Importing from a URL contacts that site (logged). Keep secrets out of skills.

### 5.7 Reminders, timers and alarms

- Ask: "Remind me tomorrow at nine", "Set a timer for 10 minutes", "Wake me at 7:30". The `set_reminder` tool takes `when` as ISO 8601 with offset or a phrase like `in 10 minutes`/`tomorrow at 7:30 pm`; kinds: `reminder`, `timer`, `alarm`.
- Stored in `data/assistant.db` in UTC; background checker every `[reminders] check_seconds = 15`; max upcoming `max_upcoming = 200`; overdue reminders notify when due and otherwise remain due and show when you next open the app/phone.
- If phone notifications are enabled, sends Web Push (encrypted text to your phone's push subscription; VAPID key generated locally in `data/push_vapid.json`, never leaves computer). If not enabled, shown in the app. Due reminders pruned after `[privacy] reminder_days = 30`.
- Tools: `set_reminder`, `list_reminders`, `cancel_reminder(id)`. Phone/app API: `GET/POST /api/reminders`, `DELETE /api/reminders/{rid}`, `POST /api/reminders/{rid}/ack`. `notify` is a desk tool for desktop notifications/peer/brain; `goal_remind` attaches reminders to goals.

### 5.8 Planner: calendar and notes (shared with desktop/phone)

The Planner lives in Cerys Desktop and on the phone. Its files are `$XDG_STATE_HOME/cerys-desktop/planner/notes/<id>.md` and `calendar/YYYY-MM.json` (owner-only; sealed `.enc` when app-state encryption is unlocked). It is **not** the same as the phone workspace Notes.

- **Calendar:** month view, events with title, all-day flag, start/end local wall-clock times (no timezone, so 09:00 stays 09:00 when travelling), location, details, colour (silk/mint/ice/amber/rose), repeat (`none`, `daily`, `weekly`, `monthly`, `yearly`), skip dates for individual occurrences, and reminders (`at start`, 5/10/30 min, 1 hour, 1 day before; all-day reminders at same-day/day-before time). A monthly event on the 31st falls on the last day of shorter months.
- **Notes:** Markdown with title, tags (up to 20, 40 chars each), body up to 512 KiB (`MAX_NOTES = 5000`), search, and preview; independent from workspace notes.
- **Tasks (Planner side):** scheduled tasks (cronjobs) shown with last results; editing/creating/enabling run through the tasks controller/phone/app; see §5.10.
- **Cerys access:** tools `planner_agenda` (next 7 days, or a start date — read-only), `planner_notes` (list/search/read), `planner_add` (add event or note, no confirm), `planner_change` (always confirm; repeating event changes all occurrences; `skip_day` for one occurrence), `planner_delete` (always confirm; deletes all occurrences; use change+skip for one day). Phone can access Planner only after unlocking Cerys Desktop's encrypted state with the desktop password (in-memory key for that phone session, 15 min idle/12 h max; phone API `/api/cerys-desktop/...`).
- **Reminders:** `cerys-desktop planner reminders [on|off|status] [--titles show|hide]` installs/removes a systemd user timer (`cerys-desktop-planner-remind.timer`, runs each minute) that calls `cerys-desktop planner remind` and shows due events via `notify-send` (60s). Off by default. Titles hidden mode shows "You have an event"; if encrypted state is locked it shows one paused notice. It only catches events due since the last check (max 1 hour late) and never holds an event in its settings file.
- **App/phone APIs:** `planner_overview`, `planner_events`, `planner_event_save`, `planner_event_skip`, `planner_notes`, `planner_note`, `planner_note_save`, `planner_reminders`; phone endpoints under `/api/cerys-desktop/planner...`.
- **Limits:** max 5000 notes, 10000 events, 200-char title, 300-char location, 8000-char details, 370-day query range, 366-day event span, 5000 occurrences, 1000 skips, years 1800–2400; overlong/control characters truncated/stripped. A damaged file is reported and never overwritten/deleted.

### 5.9 Files she makes for you, attachments and sharing

Two attachment paths:

1. **Chat-made text files (`make_attachment` tool / attachment cards):** she writes CSV, notes, scripts, documents as `content`; stored under `data/attachments/` with random owner-only names; chat message holds `{id,name,kind,size}` so the card reappears when the conversation is reopened; open/save/share from phone. Limits: one file `[attachments] max_kb = 1000` KB, all together `max_total_mb = 64` MB; when full she says so and nothing is deleted automatically. Secret-like names are refused.
2. **Existing desktop files (`attach_file` tool / `send_file` desk tool):** attach a file already on your computer into chat (brain) or Cockpit/brain destination (desk), up to `[attachments] max_host_mb = 10` MB. Reads private file first then sends (both logged). Workspace file APIs also list/read/write/delete text files and create folders on the phone.

Files stay with their conversation: delete conversation, 90-day retention or Forget everything removes them. Download requires the app token; nothing is uploaded to a third party. Phone API: `GET /api/attachments/{ident}`, `POST /api/attachments/{ident}/keep` (copy into workspace files), and library routes `/api/files`, `/api/files/content`, `/api/files/folder`, `/api/notes`.

### 5.10 Scheduled tasks (cronjobs)

Scheduled tasks let Cerys run commands or questions on a timetable. Store: `data/scheduled_tasks.json` (0600); master switch off until you turn it on in app/phone or `/tasks on`. Runner checks every `[scheduler] check_seconds = 20`.

- **Two kinds:**
  - **command:** runs a shell command with no model. Accepted only if the hands policy classifies it as auto-runnable (read-only/safe) because nobody is there to tap. Re-checked at run time. Anything that could delete files or send data out stays paused until you approve that exact run.
  - **ai:** asks Cerys a prompt with no tools, on her engine only when the GPU is free (no live conversation/model switch), capped at `ai_max_tokens = 1000`. No tools means unattended runs cannot change or send anything in this version.
- **Rails:** global on/off, per-task enabled/paused, no overlapping run per task, max concurrent tasks, one AI task at a time, time limit, run log (secret-scrubbed) kept by `tool_log_days`. A missed run while the PC was off/asleep is caught up only if at most `catch_up_grace_s = 3600` seconds late, otherwise skipped; per-task `catch_up` can disable catching up. Next run is saved before execution so a restart never duplicates a run.
- **Creating/editing:** ask Cerys to schedule a task (`schedule_task` always requires a confirmation tap); manage in app/phone Tasks (Planner tab Tasks pane) or terminal `/tasks` (`on|off`, `show`, `run <n>`, `pause <n>`, `resume <n>`, `approve <n>`, `delete <n>`). APIs: `GET/PUT /api/tasks/enabled`, `GET/POST /api/tasks`, `PUT/DELETE /api/tasks/{tid}`, `POST /api/tasks/{tid}/run`.
- **Approvals of risky runs:** a run that would delete or send waits paused; approve the exact pending run in app/phone (`approve`) or `/tasks approve <n>`.
- **What is kept:** task definitions until deleted; outputs/run logs follow `[privacy] tool_log_days`, removed by Forget everything. Scheduled task output does not appear in the simple retention table of memory/notes.

### 5.11 MCP: other programs' tools

Cerys can use tools from MCP servers through one shared list at `~/.config/cerys/mcp.toml` (0600), used by brain and desk. The legacy repo file `assistant/config/mcp.toml` is only copied on the first change; afterwards the user config is authoritative.

```toml
# A program on this computer
[servers.filesystem]
command = ["npx", "-y", "@modelcontextprotocol/server-filesystem", "/path/to/projects"]
permission = "confirm"

# A remote MCP server (what she sends leaves this computer)
[servers.example]
url = "https://mcp.example.com/mcp"
permission = "confirm"
```

- Each tool becomes `mcp__<server>__<tool>`. Permissions per server: `trust` (default for program servers; follows freedom preset), `allow` (never asks), `confirm` (always asks; default and mandatory for URL/address servers), `deny` (not offered). `deny_tools = [...]` hides individual tools; `confirm_tools = [...]` always asks for those. The brain registers MCP tools directly at startup (a broken config logs an error without stopping the brain); in the terminal agent, `mcp_list_tools`, `mcp_call`, `mcp_list_resources`, and `mcp_read_resource` are also available.
- Manage via terminal `/mcp` (`check`, `add`, `on|off|ask|trust|remove <name>`), Cerys Desktop Settings → MCP servers, or phone displays availability (adding requires computer). Desktop commands: `mcp_list`, `mcp_check`, `mcp_add`, `mcp_switch`, `mcp_permission`, `mcp_remove`.
- **Privacy:** a URL server receives whatever argument you send it; first use always asks. Remote servers are egress-logged; after private reads, MCP calls wait (sending guard) unless the owner named the data. MCP tool output is untrusted data fenced for the model.
- API/server endpoints for MCP admin are wired through the cockpit gateway; the brain exposes MCP tools via the shared `mcp_list` service.

### 5.12 A door for your tools (model door / `/v1`)

Programs on this computer can use Cerys's model as an OpenAI-compatible endpoint: `http://127.0.0.1:8190/v1`, `GET /v1/models` (returns id `cerys`), `POST /v1/chat/completions` (streaming or not, tools passed through; the caller executes its own tools).

- **Who may use it:** only loopback requests with no proxy/Tailscale headers (so `tailscale serve`/phones cannot reach it) **and** a valid per-tool model key from `~/.config/cerys/keys/<name>.key` (0600, dir 0700, regular file owned by you, not group/world-readable; up to 32 keys; names `[a-z][a-z0-9-]{0,23}`; prefix `cerys-mk-`/legacy name-mk-). Phone token and Tailscale login do not open it. Keys can be made without restarting; revoked/new keys work immediately; files are never printed by `model_keys.py`.
- **Commands:** `assistant/scripts/model_keys.py add <tool> [--replace]`, `list`, `revoke <tool>`; Cerys Desktop Settings → Keys manages the same files via `settings_keys`, `settings_key_add`, `settings_key_revoke`. `CERYS_DOOR_KEYS` overrides the folder.
- **What it does:** forwards messages/tool schemas/sampling settings to her one engine, same model `/model` picked, same GPU hand-off/wake-up, with request limits (4 MB body, 256 messages, 16,384 max tokens, 128 tool calls, 8 waiting requests). It is a plain completion: no Cerys persona, no memory, no conversation storage, no tools executed by the door. Nothing is stored/logged; the activity feed only gets kinds ("via <tool>") and never words.
- **Not the same as adding a remote model:** the model door *serves* your local model to local tools. Adding a remote model to Cerys is described in [Models](#10-models-model-engine-model-door-and-light-mode); that asks every time and marks the model not local.

### 5.13 Other tools on the brain (complete list)

Tools registered in `assistant/server/tools/` (MCP tools dynamically added at runtime as `mcp__server__tool`; GUI tools are in §7):

| Tool | Purpose / key arguments | Confirmation / privacy notes |
|---|---|---|
| `web_search` | Search web via SearXNG (`query`) | Requires tap after private read; search words leave; max web calls per question |
| `fetch_url` | Fetch readable text of a page (`url`) | Requires tap after any private read; private network addresses refused |
| `show_image` | Search and show a picture (`query`, `number`) | Tap after private read; phone never contacts image host; Telegram keeps in app |
| `get_weather` | Current weather + 2-day forecast (`latitude`,`longitude`) | Only for location shared in message; sends coords to Open-Meteo |
| `remember` | Save durable fact about user/preferences | Redacts secrets; shared memory file |
| `save_note`, `read_note`, `list_notes` | Workspace notes (title, content, mode replace/append) | Secret names refused; backups kept |
| `read_file`, `write_file`, `list_files` | Workspace files folder (`files/`) | Sandboxed paths; backups on overwrite; secret names refused |
| `make_attachment` | Create chat file from text (`name`,`content`) | Limits `max_kb`, total cap; card in chat |
| `attach_file` | Send an existing desktop file to chat (`path`) | Up to `max_host_mb`; reads private; path/private checks |
| `set_reminder`, `list_reminders`, `cancel_reminder` | Reminders/timers/alarms (`text`,`when`,`kind`; id) | Push notification via browser service; sending guard after private reads |
| `list_dir`, `read_host_file`, `search_files` | Hands file browsing/search under roots (`path`, pattern, etc.) | Private places/secret names refused; marks turn private |
| `run_command` | Run shell command as user (`command`,`cwd`, timeout) | Read-only auto in moderate; changes ask; hard floor always asks; sudo refused; audit log |
| `start_job`, `start_new_project`, `stop_job` | Coding jobs | Start waits for confirmation in Careful/Moderate (auto-approves in Free unless guarded/Telegram); `stop_job` always confirms; runs in a git worktree and sandbox |
| `job_status`, `job_logs`, `list_jobs`, `list_projects` | Inspect jobs/projects | Read-only; project allowlist for model-initiated jobs |
| `look_at` | Render a localhost page or HTML/SVG file off-screen and attach a screenshot | Read-only; marks turn private (screenshot data) |
| GUI tools: `open_app`, `open_url`, `list_windows`, `list_workspaces`, `switch_workspace`, `focus_window`, `close_window`, `type_text`, `press_keys`, `move_cursor`, `click`, `clipboard_get`, `clipboard_set`, `screenshot` | See [Hands](#7-hands-files-commands-windows-and-a-second-computer) | Screen/clipboard mark turn private; typing/clicking need confirm outside Free; open apps/pages allowed in Moderate; close protects Cerys Desktop |
| `planner_agenda`, `planner_notes` | Read Planner calendar/notes | Marks planner read; sends guard after |
| `planner_add` | Add event/note | No confirm; changes calendar directly |
| `planner_change`, `planner_delete` | Change/delete event/note | Always requires tap; change all occurrences or `skip_day` |
| `schedule_task`, `list_scheduled_tasks` | Schedule/manage cronjobs | `schedule_task` always confirms; task still may require per-run approval if risky |
| `load_skill`, `save_skill` | Load skill instructions / save/update skill | `save_skill` always confirms; user sees full text |
| `shape` | Change Brain-tab shape (`form`, `word`) | Activity event only, never stored; forms include brain, core, globe, helix, atom, portal, lattice, heart, galaxy, starfield, wormhole, ocean, terrain, waveform, rings, constellation, word, sketch |
| `message_cerys`, `check_cerys_messages` | Text messages to/from desktop Cerys through local peer mailbox (when `[peers] enabled`) | Text-only, owner-only, sealed when app state encrypted; untrusted data |
| `mcp__*` | Tools from configured MCP servers | Per-server/tool permission; URL servers always ask first; sending guard |

Every executed tool writes a tool-log row (name, args/query/command/url truncated to 200 chars each/1000 total, summary, outcome, ms) kept 30 days. Tool output is fenced as untrusted data for the model. A tool with `needs_confirmation` never runs from model output alone: it queues a pending action with an owner-facing card showing exact arguments; it runs only after the owner taps Confirm (`POST /api/pending/{pid}/confirm`) or cancels (`/api/pending/{pid}/cancel`). Pending actions expire after `[privacy] pending_hours = 24`.

**Pending/confirmation API for phone/UI:** `GET /api/pending`, `POST /api/pending/{pid}/confirm`, `POST /api/pending/{pid}/cancel`; a confirmation card is also shown on desktop. If the card waits and the model changes its mind, Cancel leaves nothing done.

### 5.14 Peers and background replies

- `[peers]` off by default. When enabled, phone Cerys (`name = "cerys-phone"`) and desktop Cerys (`desktop = "cerys"`) exchange text through the local owner-only mailbox (`~/.local/state/cerys-desktop/peers`, 200 messages, 14 days, 8 KiB body each, no network/socket). Sealed `<id>.enc` when app state encryption is unlocked; locked state refuses reading/sending instead of falling back to plaintext. CLI: `cerys-desktop peer [--as NAME] [--send TEXT] [--to *] [--topic note] [--reply-to ID] [--read ID] [--unread] [--limit N]`.
- **Auto-reply** (`[peers] auto_reply = false` default): when phone messages arrive and no attached desktop Cerys TUI is open (detached tmux does not count), the brain runs one headless turn in a throwaway HOME/config/workdir (deleted afterwards), answers the mailbox as desktop Cerys, and optionally sends a generic Web Push. Config: `auto_reply`, `auto_reply_when_open` (default false pauses while TUI runs), `auto_reply_notify`, `auto_reply_think = "low"`, `auto_reply_keep_alive = "5m"`, `auto_reply_timeout_s = 120`, `auto_reply_max_per_min = 3`, `auto_reply_poll_s = 3`. Same one model; no second model.
- Messages are untrusted data: reading one never executes anything; secrets redacted before send/read; reply text trimmed to message limits.

### 5.15 Activity, Agent View and Brain shape

- **Activity feed** (`activity.py`, `GET/POST /api/activity`): live kinds only — turn start/end, think, tokens count, tool start/done name+ok, pending, error, hear, stt start/done, speak, engine state, voice change, form change. Never words, arguments, paths or addresses; whitelist drop unknown; nothing stored/logged; bounded subscriber queues. Used by Cerys Desktop Brain and phone activity.
- **Agent View** (phone and desktop **Agents**): shows every AI agent currently at work — Cerys, Claude Code, OpenCode, Think Tank, add-ons, or any tool reporting via `assistant/scripts/agent_report.py`.
  - **Privacy:** accepts only status metadata (kind, computer, project folder *name*, tool name, state). Prompts, answers, commands, file contents, and full paths are never accepted or stored. Showing file basenames (`details`) is off by default, secret-like names are masked, and hidden projects are omitted. Turning Agent View off forgets all state in memory immediately.
  - **Integrations:** run `assistant/scripts/setup_agents.py status|install|remove [--only claude,opencode]` to connect Claude Code hooks or the OpenCode plugin. In the terminal, `/agents` prints a live summary (`/agents help` explains).
- **Brain shapes:** 18 forms listed above (brain is default; 17 others). Ask Cerys "show a galaxy" or call `shape`; change in Brain tab; `form` events carry only form/word/asked. Sketchboard sends nothing until Send.

### 5.16 Core troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| Phone page says "forbidden" / 403 | `tailscale-user-login` missing or not in `allowed_logins` (`secrets.toml`). Open via `tailscale serve` URL while logged into Tailscale; locally the page is intentionally forbidden. |
| API returns 401 "bad token" | Bearer token from `secrets.toml` missing/wrong; re-enter it in phone settings. Token may have regenerated if secrets.toml was deleted. |
| 429 "too many requests, slow down" | Per-minute rate limit exceeded; wait or raise `[limits]` values (restart `cerys`). |
| Web search returns nothing / connection refused | SearXNG container not running (`docker ps -a`; `docker start cerys-searxng`), Docker missing (rerun `setup_server.sh`), or `searxng_url` wrong. |
| "Search is unavailable" / She says she can't search | Web search requires the local SearXNG container (`cerys-searxng`); verify it responds with `curl 'http://127.0.0.1:8888/search?q=test&format=json'`. |
| Picture search fails | SearXNG image search/safesearch restrictions, network blocked, image host unreachable, or after a private read needs confirmation. |
| Weather wrong/fails | Only works when a message includes a shared location; Open-Meteo unreachable or invalid coords; no continuous tracking. |
| She won't remember / memory ignored | Memory is capped at 4000 chars in prompt (profile 1500); check Settings → Memory or `workspace/notes/memory.md`; duplicate facts deduped; max fact 2000; keep memory small. |
| Note/file missing after save | Check `workspace/notes`/`workspace/files`; excluded secret-like names are refused; overwritten versions in `workspace/.history`; check you are on the right surface (phone workspace vs project terminal). |
| Photo not understood | Model has no vision; switch to vision-capable model. Upload > 12 MB or unsupported/corrupt image rejected. EXIF intentionally stripped. |
| Reminder didn't notify phone | Notifications not enabled on phone/browser; permission denied; VAPID/push subscription stale (re-enable/test via `/api/push/test`); reminder still shown when app opens. |
| Scheduled task didn't run | Master switch off; task paused; GPU busy so AI task skipped; missed run older than `catch_up_grace_s`; command not auto-safe at creation/recheck; risky run waiting for approval (`/tasks` / Tasks pane). |
| Scheduled task runs twice? | Should not: next run stored before run starts, one run per task at a time. Check two definitions or manual run plus timer. |
| Coding job never starts / tool asks forever | In Careful/Moderate, job starts wait for a confirmation tap; project must be on the allowlist for model requests; sandbox unavailable refuses; check `[jobs] enabled`, logs, pending confirmations. See §9. |
| Confirmation card missing | Pending actions expire after 24h; check phone/app pending queue (`/api/pending`), refresh/reconnect, or ask again. |
| Telegram only answers in app / refuses action | Intended: actions from Telegram always wait for your tap in Cerys app; private answers stay in app; configure Telegram only for your own account/private chat. |
| MCP tools missing | Check `~/.config/cerys/mcp.toml`, restart `cerys` after first config or server error, run `/mcp` check in terminal, inspect logs (`journalctl --user -u cerys -f`). Broken MCP config is logged but does not stop the brain. |

---

## 6. Voice and expression

Speech is recognised and spoken locally on your computer. Audio is held in memory until transcribed and then dropped (on Linux via anonymous memfd; never logged or written to disk). Voice is optional: the installer's `voice` part installs the packages/models; without it `voice.disabled` is written under `data/models/` and voice endpoints report disabled.

### 6.1 Hands-free voice chat (phone, Cerys Desktop Brain voice mode)

- **Start:** tap the waveform/voice button in the phone app, Cerys Desktop Brain's voice mode, or use the terminal's `/listen`. The app streams 16 kHz mono PCM over WebSocket `/api/voice`; press/tap to stop listening, or let VAD end the turn.
- **Turn taking:** Silero VAD detects speech; a speculative transcription starts at `partial_start_ms = 64` into a pause. If the transcript sounds finished, she answers after `end_silence_ms = 700` (server allows `0.5–3 s`; the phone slider exposes `0.5–2.5 s`) or as soon as transcription is ready. If it trails off ("and...", "the...", a comma), the pause extends to `extend_silence_ms = 1600`. Short sounds (`min_speech_ms = 250`) like coughs/clicks are ignored; noisy rooms can raise `vad_threshold = 0.5`.
- **Talk over her / barge-in:** with barge-in on, speaking while she talks stops her; a cough is ignored and she carries on. In the terminal, `/voice stop` halts current speech playback immediately; in a headless voice session, saying "stop", "stop listening", "go to sleep", "we're done", or "goodbye" ends the session.
- **Half duplex:** while she is thinking/talking the server pauses listening and resumes after TTS ends, so she never hears herself. Max utterance `max_utterance_s = 90`; session idle timeout `idle_timeout_min = 10`; hard max `max_session_min = 120`; at most `max_sessions = 2` open voice chats at once (phone + one more). Each turn becomes a normal stored chat message; the answer is read aloud.
- **Speech-to-text:** faster-whisper runs on CPU (`small.en`, `int8`, `cpu_threads = 12`, `language = "en"`, `beam_size = 1`; tap-to-talk uploads up to 10 MB, with iOS `audio/mp4` decoded via `ffmpeg`). A local transcript fixer corrects her name (*SEH-riss*), file names, paths, and technical terms using recent context and a local glossary. Only `small.en` is pinned for automatic download; other Whisper model names require an existing local cache path. If the model is absent and downloads are not enabled, STT reports an install error instead of fetching.
- **Explicit model download:** `[stt] allow_model_download = true` or `CERYS_ALLOW_MODEL_DOWNLOADS=1` opts into downloading the exact pinned Whisper revision; `setup_server.sh` installs it normally with checksum verification.
- **Status/voice commands on phone/desktop:** shared voice choice stored in `data/voice.json` (0600); `GET /api/voices`, `PUT /api/voices/current`; voice change broadcasts an activity event and affects both phone and Cerys Desktop Brain voice controls.

### 6.2 Her voice (text-to-speech)

- **Default engine: Kokoro-82M ONNX on CPU**, fetched pinned (~330 MB) with checksum. `[tts] voice = "af_heart"`, `speed = 1.0`, `cpu_threads = 8`. Additional voices can be selected with `/voice list` and `/voice <name>` (e.g. heart, lily) or phone/Desktop voice settings; `/voice test` speaks a sample.
- **Loudness:** every sentence is normalized to `loudness_db = -16` dBFS (Kokoro raw output is ~-20 and varies), with a limiter so she is equally loud everywhere. Output defaults to AAC in fragmented MP4 (`format = "aac"`, `aac_bitrate = "48k"`, ~8–10× less cellular data than WAV); if ffmpeg is missing/encoding fails, falls back to WAV (`audio/wav`).
- **Streaming:** synthesis starts at the first complete sentence and plays sentence by sentence while she is still writing; utterance audio never blocks the reply.
- **Spoken-form rewriting:** code, diffs, traces, long paths, tables and URLs are not read aloud; she says "the diff's on screen" while full detail stays on screen.
- **Expression cues:** she can write inline cues such as `[chuckle]`, `[sigh]`, `[gasp]`, `[happy]`, `[sarcastic]`, `[whispering]`, `[pause]`. Only letters/spaces count as a cue; `[1]` or links stay text. Common variants map (`[laughs]`→`laugh`, `[whispers]`→`whispering`, `[excited]`→`happy`, `[beat]`/`[pauses]`→pause, etc.). Sounds: laugh, chuckle, sigh, gasp, groan, sniff, clear throat, cough. Tones: happy, surprised, sarcastic, whispering, dramatic, angry, fear, crying. Unknown cues are dropped from speech. Phone/Desktop render sounds as small italic cues and hide tones (shared `words.js`).
- **Kokoro handling of cues:** never reads the tag aloud; a sound becomes a short silence before/after (e.g. laugh 0.15/0.30 s, sigh 0.30/0.25 s), a tone changes pace and sometimes loudness (whispering 0.6× loudness, pace 0.92; happy 1.06; crying 0.90; etc.). `[pause]` is 0.4 s silence.
- **Optional studio voice (real laughter/tone):** `[tts] engine = "studio"` uses Chatterbox-Turbo in a separate virtualenv on a CUDA GPU (cues become real vocals/laughter instead of pauses).
  - Defaults in `settings.toml`: `studio_python = "~/.local/share/cerys/studio-venv/bin/python"`, `studio_ref = "~/.cache/cerys/voice-refs/heart_ref.wav"`, `studio_device = "cuda"`, `studio_need_mib = 4096`, `studio_wait_s = 8`, `studio_idle_s = 1800` (unloads when idle), and `studio_no_network = true` (isolates the worker with `unshare -rn` when available).
  - Whenever studio is off, loading too long, out of VRAM, or unavailable, every sentence falls back to Kokoro automatically. If sharing a GPU with the Strata engine, set `[engine] vram_reserve_mib = 4352`, rerun `assistant/scripts/setup_engine.py`, and restart `cerys-engine`.
- **API:** `POST /api/tts` (text, voice, streaming response, rate limit 300/min) and `GET /api/voices`; `[tts] format`, bitrate, loudness, engine preferences. TTS sentence generation emits activity `speak`.

### 6.3 Voice input at the desk: push-to-talk, wake word, terminal

There are two voice stacks, unified through the phone/desktop brain and the desk's local ears:

- **Push-to-talk (PTT):** press **F9** in the terminal REPL, in the editor (editor or Cerys panel), or tap/hold the button on phone. PTT pauses wake listening while active. Terminal `/listen` records until quiet; `/listen ptt` sets PTT mode, `/listen wake` enables wake-word mode, `/listen off` disables listening; `/listen test` checks the mic; `/mic [secs]` shows a level meter and what was heard. The wake listener (`cerys-wake.service`) stands down while a REPL/desktop voice mode owns the mic and resumes when it exits.
- **Wake word at desk:** `cerys-wake.service` runs `assistant/desk/wake_daemon.py`; it listens locally (Silero VAD + ONNX ASR Parakeet) for "Cerys", then launches the full REPL/voice session in a terminal (kitty preferred, else alacritty) with the spoken command as first turn; the dedicated headless voice session `cerys_voice.py` streams to the brain's `/api/voice` + `/api/chat` + `/api/tts`, stores no transcript window, respects stop phrases and idle timeout, and shares the mic claim with Cerys Desktop's Brain voice mode. It uses `CERYS_WAKE_COMMAND` and `CERYS_WAKE_BARGE` env vars. The service is off until enabled:
  ```bash
  cp ~/cerys/assistant/systemd/cerys-wake.service ~/.config/systemd/user/
  systemctl --user daemon-reload && systemctl --user enable --now cerys-wake
  ```
- **Terminal voice controls:**
  - `/voice` (status), `/voice on|off` (spoken replies, saved), `/voice <name>` or `/voice list`, `/voice studio|kokoro` (switching back to Kokoro frees GPU VRAM; note the terminal's own studio voice uses `~/.cache/cerys/scratch-tts/venv/bin/python`), `/voice stop`, `/voice test`.
  - `/listen [ptt|wake|off|test]` and `/mic [secs]` control the desk microphone (Parakeet TDT 0.6B v3 int8 via `onnx-asr` and `arecord`; spoken "Cerys" is matched as *SEH-riss*).
  - Terminal voice settings live in `~/.config/cerys/desk/voice.json` (0600; override with `CERYS_VOICE_FILE`); models default under `~/.cache/cerys/models` (`CERYS_TTS_MODELS`). Playback uses `aplay`/`paplay`/`ffmpeg`. Set `CERYS_VOICE_DEBUG=1` only when troubleshooting.
- **Dictation help:** file names and proper names are corrected against a local glossary (repo files + user memory); everything else stays as spoken; transcript fixer is applied both brain and desk.

### 6.4 Voice troubleshooting

| Symptom | Cause / fix |
|---|---|
| Voice button missing or says disabled | Voice part not installed (`setup_server.sh` without voice wrote `data/models/voice.disabled`), or `CERYS_VOICE=0/off/false/no`. Add `--with voice` or remove `voice.disabled` and install models/packages. |
| STT error: model isn't installed | Run `assistant/scripts/setup_server.sh` with voice, or set `[stt] allow_model_download = true`/`CERYS_ALLOW_MODEL_DOWNLOADS=1`; model must be pinned `small.en`. |
| STT fails on upload | Install `ffmpeg` (decodes iOS mp4); upload ≤ `max_upload_mb=10`; microphone permission denied on phone/Android; audio empty or corrupt. |
| Whisper mishears names/paths | Add names to memory/repo glossary, reduce background noise, or raise `vad_threshold`. Note that only `small.en` is pinned for automatic download; using `[stt] model = "medium"` requires providing an existing local Whisper cache path. |
| Turns cut off too early / never end | Adjust `[voice] end_silence_ms` (`0.5–3 s` in `settings.toml`, `0.5–2.5 s` in the phone slider), `extend_silence_ms` for trailing thoughts, and `min_speech_ms`; max utterance is 90 s. |
| She answers herself or hears her own voice | Half-duplex pause/resume broken in client; use official phone/Desktop client or ensure client sends `pause` during TTS and `resume` afterwards. |
| No voice output | Missing Kokoro model files (`data/models/kokoro-v1.0.onnx`, `voices-v1.0.bin`), missing `ffmpeg` (falls back WAV), missing audio player (`aplay`/`paplay`), `/voice off`, or volume/loudness. Check `journalctl --user -u cerys -f`. |
| Studio voice never used / falls back | Studio venv/Python missing, `studio_device` wrong, GPU memory below `studio_need_mib`, model still loading longer than `studio_wait_s`, or `studio_no_network` unshare unsupported; it silently uses Kokoro by design. Check `[tts]` and engine log. |
| Wake word not hearing "Cerys" | `cerys-wake.service` not enabled/started, PipeWire missing, another voice session owns mic, no terminal (kitty/alacritty) available, or voice models missing. Check `systemctl --user status cerys-wake` and `journalctl --user -u cerys-wake -f`. |
| F9 says not connected in editor | Cerys bridge not attached (editor started without `CERYS_EDIT_AGENT_FD`/agent failed); see editor docs. |
| Barge-in doesn't stop her | Barge threshold treats cough as noise (intended); `CERYS_WAKE_BARGE=0` disables barge in headless session; check `/voice stop`; ensure mic works during playback (half-duplex hardware/ALSA conflict). |
| Voice config changes ignored | Brain voice config needs `systemctl --user restart cerys`; terminal `/voice` saved config read live. Check file permissions and JSON validity. |

---

## 7. Hands: files, commands, windows and a second computer

**Hands** (`assistant/server/hands.py`, `hands_remote.py`, `tools/gui.py`, `assistant/desk/desktop.py` for the terminal side) let Cerys act on your own computer as your user. On the phone/voice/desktop brain she uses hands tools; in the terminal desk she has desktop tools directly. This section covers the brain/phone/voice hands and GUI control; the terminal's own `run_shell`/desktop tools follow the same freedom rules and sandbox described in §11.

Settings: `[hands] enabled = true`, `gui = true`. Disabling `enabled` hides the hands file/command tools; disabling `gui` hides the GUI tools.

### 7.1 Files: what she can read and search

Read tools: `list_dir(path)`, `read_host_file(path, start_line, max_lines up to 400)`, `search_files(path, pattern, file_glob, regex, max_results up to 200)` (returns `file:line: text`, skips `.git`, `node_modules`, virtualenvs, binaries and private files). Default host is `desktop`; specify `laptop` if configured.

- **Roots:** default `["~", "/etc", "/var/log", "/opt", "/srv", "/usr/share", "/mnt", "/media", "/tmp"]`. She can read anywhere under these except private places. Widen/change deliberately in settings.
- **Hidden entries directly in home** are private unless listed in `hidden_allow` (default includes `.config`, `.local`, `.cache`, shell rc files, `.gitconfig`, `.gitignore`, `.vimrc`, `.tmux.conf`, `.editorconfig`, `.cargo`, `.rustup`, `.nvm`, `.bun`, `.deno`, `.themes`, `.fonts`, `.icons`, etc.). Hidden folders deeper inside allowed paths are checked by the other rules.
- **Key/secret folders anywhere** are always refused: `secret_dirs` include `.ssh`, `.gnupg`, `.aws`, `.azure`, `.kube`, `.docker`, `.password-store`, `.pki`, `.mozilla`, `.thunderbird`, `.git-credentials`, shell history files (`.bash_history`, `.zsh_history`, `.python_history`, `.node_repl_history`), browser profiles (`google-chrome`, `chromium`, `BraveSoftware`) and `keyrings`.
- **Secret-sounding names anywhere** are refused: the global `[privacy] excluded_names` plus `excluded_extra` defaults (`*creds*`, `*apikey*`, `*api_key*`, `*api-key*`, `*api.txt`, `*passw*`, `*pwd*`, `*sshkey*`, `*token.txt`, `*.token`, `*.gpg`, `*.asc`, `*.age`, `*.ovpn`, `*.jks`, `*.keystore`, `*wallet*`, `*mnemonic*`, `*private*`, and databases `*.db`, `*.db-wal`, `*.sqlite*`). If a folder of yours merely sounds private (e.g. `~/private-lessons`), add its exact path to `not_private`; keys/secrets inside still remain blocked.
- **`deny_paths`** blocks whole folders regardless; default blocks `~/.local/state/cerys-desktop/planner` because Planner has its own tools. Add more as needed.
- **Blocked folders from your freedom list** are refused/hidden too.

If a path is missing, suggestions show close matches; errors never include file contents. Every hands action goes to the audit log.

### 7.2 Commands she runs

`run_command(command, cwd="", timeout)` runs as your user. Classification (`classify`) decides whether it is read-only "auto", needs confirmation, or is refused:

- **Careful/moderate:** only commands on the read-only allowlist run automatically (e.g. listing/searching files, `git status/diff/log`, `ps`, read-only network info, package queries); everything else needs a confirmation tap in the app (or after your own request in the terminal where allowed). In free (trust) mode commands run straight away except the hard floor.
- **Limits:** normal timeout `[hands] command_timeout_s = 30` s; confirmed commands get `confirmed_timeout_s = 120` s; output capped at `output_max_chars = 12000`; runs in a transient systemd user unit (`unit_prefix = "cerys-hand"`) when `systemd-run` is available so it is bounded/killable, otherwise subprocess. Shell features are supported where needed.
- **`sudo`/`su`/`doas`/`pkexec` are always refused** on phone/voice/brain; Cerys tells you the command to run yourself.
- **Hard floor always asks (even Free):** disk wipes/formatting/writing raw devices, deleting root/home/system paths, shutdown/reboot/suspend/hibernate, network teardown, destructive git, and key/secret files. See §5.5 for the exact list.
- **GUI launch/background/sleep commands** have extra restrictions; prefer the GUI tools for apps/URLs.
- **Commands can still read most of your home in Free** (not in the desk sandbox): the hard floor and private path checks apply to text/commands, but a program that hides its behaviour is not fully contained here. For sandboxed coding work use the terminal desk or jobs.

### 7.3 Windows, apps, keyboard, mouse, clipboard, screenshots

Requires **Hyprland on Wayland** for window/workspace/input automation. Typing uses `wtype` (or `ydotool`); mouse and clicks require `ydotool` and its user service (`systemctl --user enable --now ydotool.service`). Without these, tools report what is missing. The `look_at` page tool works off-screen without a display (see below).

| Tool | What it does / notes |
|---|---|
| `open_app(app, new_window=false, workspace="")` | Opens a program (`firefox`, `spotify`, `code`, terminal, app menu name, `browser`), brings it to front. By default uses the closest fresh/empty workspace so unrelated tabs aren't in the screenshot; `workspace="current"` opens in current workspace. Resolves `.desktop` entries and commands; waits for window. |
| `open_url(url, workspace="")` | Opens URL in default browser, by default in the closest fresh empty workspace (new window); `workspace="current"` opens a tab in current window. |
| `list_windows()` | Lists windows most-recently-used first; `*` marks focused; shows workspace, monitor; ends with monitors and next fresh workspace. |
| `list_workspaces()` | Live monitors/workspaces, occupied/empty, windows on each, next fresh workspace. |
| `switch_workspace(workspace)` | Switch to workspace number/name or `fresh` (closest empty); reports focused monitor and windows. |
| `focus_window(window)` | Bring a window to front; resolves address/title/app. |
| `close_window(window)` | Closes window, waits and reports whether it really closed (apps may ask about unsaved work). `last`/`it` means window opened most recently. **Refuses to close Cerys Desktop** (where you are talking to her). Confirm needed outside Free; not in moderate everyday list. |
| `type_text(text, window="")` | Types like keyboard; if `window` given focuses it first; result names window that got text. Needs confirmation outside free; guard checks focused window against target. |
| `press_keys(keys, window="")` | Comma-separated keys/shortcuts e.g. `ctrl+l` or `ctrl+t, Return`; non-key parts typed as text (`ctrl+l, youtube.com, Return`). Modifiers: ctrl, alt, shift, super. |
| `move_cursor(x, y)` | Moves pointer to normalized coordinates 0–1000 across the last screenshot (or zoomed region). |
| `click(button="left", x=-1, y=-1, count=1)` | Click at normalized coords from last screenshot; left/right/middle; count 1–5; if no coords, clicks current pointer position. |
| `clipboard_get()` / `clipboard_set(text)` | Read/set desktop clipboard. Reading marks turn private. |
| `screenshot(monitor="", region="")` | Captures focused monitor by default; `monitor="all"` for all screens overview (don't click from all overview); optional region like `"x,y,w,h"` or fractions. Cleaned JPEG is attached to result for the model to see; saved under `DATA_DIR/screenshots/` owner-only, pruned with tool-log days; coordinates for clicking follow the last screenshot/region. |

- **Confirmation:** careful asks for GUI actions; moderate allows everyday actions (`open_app` plain names, `open_url`, `focus_window`, `switch_workspace`, `list_windows`, `list_workspaces`, `screenshot`, clipboard get/set) without a tap, but asks for `type_text`, `press_keys`, `move_cursor`, `click`, `close_window`; free runs all except hard-floor protections. After she has read private data, typing/clicking/clipboard can leak it — actions still follow your rules but the sending guard covers commands/URLs/apps.
- **Safety check:** input tools check which window is in front and refuse if the expected window isn't focused; `close_window` will not close Cerys Desktop.
- **`look_at` for pages:** render a localhost page or `.html`/`.svg` file off-screen (no window on your desktop), attach screenshot for model and chat, report width/overflow/broken images/errors. Also useful in terminal `look` skill.
- **`list_workspaces` / fresh workspace:** `open_url` and `open_app` prefer an empty workspace so they don't cover Cerys Desktop; if no empty workspace exists, they fall back to the current workspace.

### 7.4 A second computer (hands over SSH)

Cerys can work on a laptop over your own Tailscale SSH. No port is opened; the brain runs SSH in batch mode and sends one JSON request on stdin to a small agent on the laptop, which runs the same `server/hands.py` there.

**On the second computer:**

1. Copy `assistant/scripts/hands_agent.py` to `~/.local/bin/cerys-agent` there (readable/executable by you).
2. Install `wtype` and `ydotool` for typing/clicks and enable `ydotool.service` as a user service if you want GUI control.
3. Make sure SSH from the main computer to the laptop works non-interactively (Tailscale SSH or an `~/.ssh/config` alias with a key; `BatchMode=yes`).

**On the main computer, edit `assistant/config/settings.toml`:**

```toml
[hands.hosts.laptop]
ssh = "laptop"                              # Tailscale hostname or ~/.ssh/config alias
agent = "python3 ~/.local/bin/cerys-agent"  # optional (default)
aliases = ["laptop-pc"]                     # optional other names she may use
```

Restart `cerys`. Then ask for `laptop` explicitly or say "on my laptop" (the brain resolves the host name). Everything works as on desktop: file reads/search, commands under same freedom rules, GUI control/screenshots. Screenshots return base64 over encrypted SSH; local copies live owner-only in `DATA_DIR/remote_shots/<host>-shot-*.{png,jpg,webp}`, newest 20 kept per host, pruned with retention. The audit log records the host. SSH launches write egress rows as `process:ssh` (`cerys.remote_hands`); no conversation text/tokens are sent, only tool arguments. Errors never include file contents.

**Setup/usage notes:** resolve_host accepts local aliases (`desktop`, `workstation`, `pc`, `computer`, `home`, `local`, `localhost`, `this`, `here`, `tower`, `main`, hostname) as `desktop`. Timeout per action includes `confirmed_timeout_s`/`command_timeout_s` plus SSH margin. If the laptop agent replies without the marker `@@CERYS_AGENT@@` or SSH fails, the result says which.

### 7.5 Audit log, privacy and retention

- `DATA_DIR/hands_audit.jsonl` (0600 inside 0700 dir, max 5000 lines): time, host, tool, target (redacted/no contents), outcome, ms. Pruned with `tool_log_days` (30 days default); deleted by Forget everything. Screen/clipboard/file reads mark the turn private for the sending guard.
- Screenshots: local `DATA_DIR/screenshots/` and remote `DATA_DIR/remote_shots/` are owner-only and pruned on the same schedule; remote capped at 20 per host.
- Hands reads are not sandboxed by default (except terminal desk commands/jobs); private paths are refused by path checks and the text guard, which is not a kernel-level wall against a malicious program. Use freedom blocks for folders you care about.

### 7.6 Hands troubleshooting

| Symptom | Cause / fix |
|---|---|
| "I can't reach 'laptop' yet: only the desktop is connected…" | `[hands.hosts.laptop]` missing/wrong, name typo, or brain not restarted after adding config. Check `ssh -o BatchMode=yes laptop true` and `resolve_host` names/aliases. |
| "can't reach the laptop over Tailscale SSH..." | SSH key/agent not loaded, Tailscale down on either machine, alias wrong, host key unknown; run `ssh -o BatchMode=yes laptop 'python3 ~/.local/bin/cerys-agent'` manually. |
| "the laptop agent didn't answer (is ~/.local/bin/cerys-agent installed there?)" | Agent script missing/not executable on remote, or Python missing; recopy `scripts/hands_agent.py`. |
| Private path refused unexpectedly | Hidden home entry not in `hidden_allow`, name matches excluded/secret patterns, key folder, `deny_paths`, or freedom block. Add exact path to `not_private` (does not unlock keys/secrets) or adjust `hidden_allow`/`roots`. |
| Commands always ask / don't run | Preset careful/moderate; command not auto allowlist; or hard floor. Confirm the card in app or choose Free/allow rule consciously. |
| `sudo` refused | Intended in brain/phone/voice; run manually yourself. |
| Window/app tools fail | Not Hyprland on Wayland, or missing tools. Install `wtype` (typing), `ydotool` (mouse/click), `grim` (screenshots) and `wl-clipboard` (`wl-copy`/`wl-paste`), enable `systemctl --user enable --now ydotool.service`, verify `hyprctl version`. `list_windows` should show windows. |
| Click/move lands wrong place | Coordinates are 0–1000 over the **last screenshot** (or zoomed region), not pixels/screen; take a fresh screenshot (or matching region) before moving/clicking; don't click from `monitor="all"` overview. |
| `close_window` says Cerys Desktop stays open | By design; close it yourself. |
| Screenshot files accumulating | Screenshots are pruned with `tool_log_days` (30d); remote copies keep newest 20 per host; Forget everything deletes them. Check `[privacy]` values. |
| Audit log missing entries | File is `~/.local/share/cerys/data/hands_audit.jsonl` (or `$ASSISTANT_DATA_DIR`); 0600; permissions/ownership; retention prunes to `tool_log_days`/max 5000 lines. |
| Second computer screenshot/click coordinates mismatch | Remote last-shot state is tracked per host in brain; take a new screenshot on that host after switching hosts; each click uses the last-shot for that host (full/region) only. |

---

## 8. Phone web app, Android app, notifications and Telegram

### 8.1 Reaching Cerys from your phone (Tailscale + token)

The phone app is the brain's own web pages at `127.0.0.1:8190`, reached only through your private Tailscale network. No port is opened to the internet.

```bash
tailscale serve --bg --https=8443 http://127.0.0.1:8190
```

**Use `tailscale serve`, never `tailscale funnel`** (funnel is public). On the phone, with Tailscale logged in to the same tailnet, open:

```text
https://<your-computer>.<your-tailnet>.ts.net:8443
```

On first launch a mandatory token dialog asks for the access token in `assistant/config/secrets.toml` (generated by `setup_server.sh`). The token is needed once and stored in the browser's `localStorage` (`token`). The server checks two auth layers:

1. `Tailscale-User-Login` header must be in `allowed_logins` (in `secrets.toml`; an empty list forbids everyone, including local browsers).
2. All `/api/*` paths except `/api/health` need `Authorization: Bearer <token>` (compared in constant time). API responses are `Cache-Control: no-store`. 401 opens the token dialog again; 403 means your Tailscale login isn't allowed or you're not on Tailscale.

Then add the page to the home screen for the PWA experience (iOS Safari Share → Add to Home Screen; Android Chrome menu → Install app/Add to Home screen). The manifest is standalone portrait, black theme/background, 192/512 icons. The page uses strict CSP (`default-src 'none'`; only self scripts/styles, data/blob images/media, its own inline theme script hash, no frames, no external origins), `nosniff`, `no-referrer`, `X-Frame-Options: DENY`.

The server logs and app store no conversation content in browser storage. On the phone, `localStorage` holds only: token, theme, voice settings (speak, speed, volume, AAC), voice-chat preferences (silence, wake lock, loud, barge, queuePersist), and (only if opted in) up to 20 unsent messages for 24 h. Everything else is memory or server-side. The service worker caches only the app shell (never `/api/*`).

**Offline and away:**

- If home is unreachable (network error/502/503/504 or "she is changing models"), the shell still opens from the service worker, status dots turn red, and the drawer says "Can't reach home". A banner says typed messages will send when she's back.
- Up to **20 text messages / 24 hours** are held in memory (photos and locations are never held). When home returns (health poll every 3 s doubling to 60 s, on online/visible/feed-open), messages send in order and the "Waiting to send" tags update. Overflow/expired messages remain crossed out.
- Opt-in **Settings → Privacy → "Keep unsent messages on this phone until home is back"** (default off) persists the held queue in `localStorage` across reloads; turning it off deletes stored messages immediately.
- If the connection drops after tokens started, the partial answer is kept with "Interrupted. The rest was not received." If it drops before any token, the message is held and the bubble gets `Waiting to send`.
- While the model is switching (`/api/health` reports `switching`), new sends are held; the banner says "She is changing models."

### 8.2 The phone web app: views and features

Open the left drawer (hamburger icon; swipe left or press Escape to close) for navigation, connection status, recent conversations, search, and **Lock Cerys Desktop's data**. Views: **Brain** (default home), **Chat**, **Overview**, **Planner**, **Activity** (Think Tank + add-on tabs), **Agent View**, and **Settings**. Leaving a view drops its transient data.

There are 9 phone themes (`widow` default, `moonsilk`, `graphite`, `parchment`, `stardrift`, `nullroute`, `fernlight`, `phosphor`, `redline`), stored only on the phone. Reduced-motion mode disables animations and stills the brain/voice thread.

**Drawer search:** typing ≥2 characters searches all conversation messages after 220 ms via `POST /api/conversations/search` (JSON body, never a URL); results show title + 110-char snippet with a "You:" hint; clicking opens the conversation, scrolls to the first match, and highlights it for 1.8 s. Search words are not stored in history/localStorage.

#### Brain (home)

A live animation of Cerys's brain (WebGL with 2D fallback, using the same core, lattice, and constellation regions as Cerys Desktop). The page sees only activity kinds and tool names — never words — and keeps nothing. Forms morph based on activity (resting core → thinking lattice → tool-use constellation); Desktop-only custom shapes don't affect the phone view. The caption shows voice state, errors, or "Can't reach home right now."

- **Tap the brain** to start hands-free voice chat; while voice chat is on, `Mute/Unmute` and `End` appear and the composer is replaced by voice controls. Tap while active = answer now/interrupt/mute/resume depending on state. Pending confirmation cards overlay the brain.
- Live feed `GET /api/activity` (SSE with `X-Cerys-Client: phone`, max two phone watchers, newer replaces older) reconnects with 2 s→60 s backoff; offline shows `brain: away`.
- Settings → **Her brain** explains the same brain and that only kinds are watched while Brain is visible.

#### Chat

Header: **Cerys** + status dot, new-chat button. Empty state offers four starter prompts (calendar week, news, coding jobs, what she remembers). Scrolling up disables auto-follow and shows a "to latest" button.

- **Composer:** textarea (max 8,000 chars) auto-grows; Enter sends, Shift+Enter newline; when empty the wave/voice button shows, when text/photo/location is present Send shows. Buttons: photo picker, location, tap-to-talk mic, hands-free wave, Send. While recording, Cancel discards.
- **Photos:** pick a photo; the phone locally applies orientation/caps to 1600 px JPEG 0.85 and strips EXIF/GPS; server cleans again (max side 1024, max upload 12 MB, strip all metadata; rejected if corrupt/huge) and stores a random-name JPEG. Photo-only sends "What's in this photo?"; needs a vision model. Photo is deleted with its conversation/retention/Forget.
- **Location:** one-shot approximate location (`enableHighAccuracy:false`, 15 s timeout); default text "What's the weather here?"; shown as a chip; sent only with that message; never held offline.
- **Tap-to-talk:** tap mic, speak, tap again → multipart upload to `/api/stt`. Too-short recordings (<400 ms/<1000 bytes) say "Too short. Tap, talk, then tap again."; empty transcript says "Didn't catch that. Try again."; while thinking/speaking the talk button interrupts.
- **Hands-free voice chat:** streams 16 kHz mono audio over `/api/voice` with server-side turn-taking, transcription, and streaming TTS.
  - Tap the orb/answer to flush ("answer now") or interrupt; **Mute** pauses mic audio; **End** closes the session.
  - Settings control pause length (`0.5–2.5 s`), keep screen on, full volume (releases mic while she talks), and barge-in (keeps mic open; headphones recommended).
  - Server allows at most 2 simultaneous voice sessions (`4429` if another device is active) and closes after 10 minutes idle. On iOS home-screen apps, backgrounding stops the mic; browser speech synthesis is used only as a fallback if server TTS fails.
- **Streaming answer:** server SSE events create activity chips (tool name + summary + pass/fail; folded to "Took N steps" if >4 finished with failed/waiting always visible), reading progress on slow machines, typed Markdown with code handling, attachments cards, seen-picture strips, web sources chips, pending cards, and errors. Stopped/partial answers keep their text.
- **Message actions:** Copy (strips voice cues), Try again on the last answer (POST `/api/chat {again:true}` takes back that answer's message/files/pending/tools and re-answers exactly once; error 409 if nothing to answer), and timing details posted to `/api/timings`. Answers never execute HTML or load remote images; links show host and only http(s) open in a new tab.
- **Files she makes:** answer produces attachment cards (CSV, notes, scripts). Tapping opens a sheet: text/Markdown/CSV table/code viewer, image preview, or "can't show this kind" with Save. Save uses the native share sheet on standalone/Android (system Documents UI), otherwise downloads, otherwise copies text to clipboard. **Keep in Files** copies it into workspace `files/`. Files are fetched only by random id with auth and are never public paths; missing files show "Not kept any more." Markdown never runs HTML; CSV/TSV tables preview first 500 rows; files >200k chars or binary are Save-only.
- **Seen pictures / web pictures:** strip of screenshots or fetched pictures under the answer, tap to enlarge/save; source chips show only host names.
- **Confirmation cards:** pending actions appear under the answer, over the Brain, and in Overview. They show the exact command/address/change/file details built by the server (never from model text). **Confirm** needs a second tap (`Tap again to confirm`), Cancel is one tap. Telegram-origin cards show a red warning. Confirm runs once atomically; expired (24 h) or already-resolved cards say so; if the result has a file it is added to chat; if `can_continue` is true Cerys continues and reports the outcome. Cards from another device update to "Already answered somewhere else." See §5.5 and §8.2.
- **Offline queue & new chat:** see §8.1 for offline queueing. Tapping **New chat** stops any active speech or recording and starts a fresh conversation.

#### Overview

Refreshes every 15 s only while visible; clears old content on unreachable/error:

- **Waiting for you:** all pending confirmation cards (same actions as in chat).
- **Cerys / Her models:** current model name/state (ready/asleep/off), warning if it leaves the computer, plus the shared model widget (`HerModels`): slots, switch/test, other local models, no-model offer, remote consent, light-mode follow-up, progress/error (same as desktop).
- **Next:** up to 4 Planner events in the next 14 days (titles/times/colours); if encrypted and locked shows "Your calendar is encrypted and locked." + Unlock on this phone; empty says "Nothing in the next two weeks."
- **Running:** Think Tank runs/councils, coding jobs, add-on running items (`state`, progress, elapsed); stale/unknown warning when desktop stopped reporting.
- **Your computer:** home filesystem free/total (warning <5% free), GPU memory used/total if NVIDIA available, "Left this computer today" count only (never destinations; `locked`/`unknown` possible).
- Leaving/hiding Overview covers it in the app switcher so recent-app previews don't show data.

#### Planner (phone)

Tabs **Calendar / Notes / Tasks**, plus New button. Calendar and Notes use Cerys Desktop's encrypted state; Tasks live in the brain and do **not** require unlocking data.

- **Encrypted data lock:** if Cerys Desktop's state key is locked, Calendar/Notes show "Your calendar and notes are encrypted and locked." with **Unlock on this phone**. It asks for the Cerys Desktop password; phone unlock keeps the key in memory only (does not unlock your desktop) for **15 min idle / 12 h absolute**, counts suspend time, locks on "Lock now" (also in drawer), on server shutdown/restart, and after wrong-password backoff shared with the desktop login. If Cerys Desktop is unlocked on the computer, phone can read without a password (`by: computer`). Phone data is memory-only and dropped on leave/background/lock.
- **Calendar:** month grid with a 30-day agenda list (expandable up to 360 days), today highlight, and up to 3 event dots per day.
  - Create or edit events with title (≤200 chars), All day, start/end dates & times, repeat (`none`, `daily`, `weekly`, `monthly`, `yearly`), end date, reminders, location (≤300 chars), details (≤8,000 chars), and 5 colours (`silk`, `mint`, `ice`, `amber`, `rose`).
  - Repeating events support **Remove `<day>` only** (skip one occurrence) or **Delete all…** (confirmed, no undo). If a file changed elsewhere, you can choose **Show the newer one** or **Save mine instead**.
- **Notes:** search by text or `#tag`, pin notes to the top, toggle Markdown Preview/Edit, and autosave after brief idle. Preview renders safe text-only Markdown (no HTML or executable links). Conflicts prompt you to show the newer copy or save yours.
- **Tasks:** manage scheduled tasks (`cronjobs`) with the master on/off checkbox, status summary, expandable run logs, **Run now**, **Pause/Resume**, **Edit**, **Delete**, and **Approve and switch on** for risky commands.
  - Create/edit tasks as either **Command** (shell command + working folder) or **Ask Cerys** (AI prompt, no tools, runs only when GPU is free), with schedule (`Once`, `Every hour`, `Every day`, `Every weekday`, `Every week`), timeout (`1–60 min`), catch-up option (up to 1 hour late), and phone notice preference (`Only when it fails`, `After every run`, `Never`).
  - Tasks run while the computer is on even if Cerys Desktop is closed or locked; risky commands (deleting files or sending data) wait for approval; changing a command or folder clears its prior approval. Server caps at 100 tasks and keeps the last 10 run logs (30 days).

#### Activity (Think Tank and add-ons)

Read-only view of **Think Tank** plus one tab per installed Cerys Desktop add-on. Requires Cerys Desktop's encrypted data to be unlocked (if locked, prompts to unlock). Refreshes every 30 s while visible, drops data when you leave, and hides content in the app switcher.

- Shows active runs/councils with progress, finished Think Tank runs (industry, status, top idea score), and councils (verdict summary).
- Opening a run shows its curated ideas, scores, critic notes, and predictions; add-on tabs render plain text only (no HTML or links). Phone cannot start or edit Think Tank runs from here.

#### Agent View (phone)

Live view of every connected AI agent while the page is open (reconnects automatically).

- Groups agents in order: **Needs you**, **Working**, **Running, says nothing**, **Resting**, and **Finished**, with device filter chips and expandable step timelines.
- Settings card lets you toggle **Agent View** on/off, toggle **Names of the files they work on** (off by default; shows basename only and masks secret-like names), and unhide hidden projects. Never displays prompts, answers, commands, file contents, or full paths; drops all data when you leave. See §5.15 for setup.

#### Settings (phone)

Order of groups:

1. **Appearance** — 9 theme cards (phone-only).
2. **How free she is** — shared presets Careful/Moderate/Free with server text; choosing a freer preset asks in-page with exact text and confirmation, stricter applies immediately; own list rows + Remove (removing ask/block confirms "That takes a limit away"); add rule: does (Block/Ask first/Allow), kind (command/folder/site/ability), value or ability select; adding Allow or overriding Block confirms; damaged/untrusted freedom file shows problem and counts as careful.
3. **Voice** — Speak replies toggle, voice select shared with desktop Brain (server `GET/PUT /api/voices...`), speed 0.7–1.5, volume 10–100%, AAC toggle (smaller; fallback WAV if unsupported), Preview voice; local settings stored on phone.
4. **Voice chat** — longest pause 0.5–2.5 s, keep screen awake, full volume, barge-in, where/how text, Open in Safari link (standalone), address. On Android the native bridge rewords the paragraph.
5. **Her brain** — explanation.
6. **Notifications** — permission/subscription status and Enable/Test buttons; see §8.3. iOS needs 16.4+ home-screen app; Android push not yet available.
7. **Telegram** — token setup, On, notices, pairing link, Send a test, Unpair, Remove the bot; see §8.5.
8. **Cerys Desktop's data** — state (encrypted & locked / open because computer / open on phone with minutes left / not encrypted), Unlock on this phone, Lock now (also drawer), password dialog with shared backoff.
9. **Reminders** — upcoming reminders/timers/alarms; due ones show Done (ack), all can be deleted with two-tap confirm; creation happens by asking Cerys or `/api/reminders`.
10. **Notes and files** — library sheet for workspace notes and files: list/open/create/save/delete (Delete keeps backup), `Save to phone`; notes/file names restricted, secret names hidden; memory.md not shown.
11. **Memory** — view/edit/save/clear shared `memory.md` (confirm clear).
12. **Skills** — list user+built-in, toggle enabled, `/name` + description + tags `yours` / `in the Repls`, New/Edit/Delete sheet (name only for new, description ≤400, instructions ≤30,000; built-in saving creates user override; delete user skill confirms). Slash menu in chat lists enabled phone skills matching prefix and fills `/name `.
13. **Coding jobs** — allowed projects (list/remove confirm), add project (name + git folder path; must be inside home, exact git root), job list (last 50, id/status/project/agent), Logs viewer with live SSE via fetch (auth header, 0.5 s server poll, end marker, auto reload on end; close aborts), Stop running / Remove finished with confirm; Steer row on running jobs ("Stop & steer" needs second tap; instruction ≤4000; opens follow-up log). Jobs explanations as §9.
14. **Conversations** — list (titles + updated dates), open, Save (Markdown export through share/download), Delete with second-tap confirm; deleting current loads new current; includes Telegram-channel conversations.
15. **Phone mode prompt** — edit `system_prompt.md` (phone/voice layer), saved for next message.
16. **Model** — status line (loaded GB/VRAM, not loaded, or remote "runs at … so what you say leaves your computer"), HerModels widget, preload this conversation (throttled 15 s; button shows Preloading…).
17. **Latency** — recent turn timings: average STT / first word / TTS / first audio and per-turn rows; up to 30 recent, retention 30 d/2000 rows.
18. **Tool activity log** — last 50 tool rows (time, check/cross, tool, summary, ms); arguments/private text redacted; no note/file contents.
19. **Privacy** — retention summary from server, photo cleaning note, Forget everything explanation, `Keep unsent messages…` checkbox, **Forget everything** button (two-tap confirm): deletes conversations, photos/attachments, tool log, timings, reminders, pending actions, coding jobs, scheduled task output, peer messages, background reply scratch, desk cache, network log, and unpairs Telegram; keeps notes, memory, files, scheduled tasks, new project folders, Telegram bot token, Think Tank data, desktop state/settings; warns if peer mailbox is locked. Bottom: Forget access token (clears localStorage token, shows token dialog).
    - Server privacy accounting includes all retention values and a `peer_messages_locked` warning if desktop is locked.

#### Phone voice output and timing

TTS queue synthesizes sentence by sentence while the answer streams, playing AAC (`audio/mp4`) when supported (smaller) else WAV; player one at a time with timeouts; fallback browser speechSynthesis uses cue-free spoken text. Filler phrases ("One sec, checking") play after 400 ms while a tool is slow; they don't count as the answer start. First tap unlocks iOS audio via a silent WAV. Audio is memory-only; server never stores recordings.

### 8.3 Notifications (phone Web Push)

Opt-in: **Settings → Notifications → Enable**. Requirements: browser supports Service Worker + Push API + Notification, page is installed/standalone on iOS 16.4+ (Safari tabs cannot receive push), and you tap Enable to grant permission. The app registers the service worker, requests Notification permission, fetches the server VAPID public key (`GET /api/push/key`), subscribes via PushManager, and posts `{endpoint, keys:{p256dh,auth}}` to `/api/push/subscribe`. Server stores subscriptions in its DB; VAPID private key is generated locally in `data/push_vapid.json` (0600) and never leaves the computer. **Send a test** calls `/api/push/test`.

- **What triggers:** reminders/timers/alarms due (`Reminder`/`Timer`/`Alarm`; alarm sets `requireInteraction`), coding job finished/failed/timeout, scheduled task result (depending on task's notify setting), Telegram private-answer arrival (`Your answer from Telegram is here.` opening `/#chat=<id>`), background peer reply, test. Notification bodies are encrypted per push subscription (`aes128gcm`); the push service sees endpoint/routing metadata and timing, not text. Clicking focuses/opens the app, switches to chat, and loads the linked conversation for Telegram pushes if not busy.
- Status messages: unsupported browser / need home-screen app; server reset with zero subscriptions says "Tap Enable to register it again"; Android native text "Not in the Android app yet. They come next, straight from your computer to this phone."
- 404/410 push subscriptions are removed; dead endpoints stop receiving. Turning notifications off is via OS/browser settings; **Forget everything** removes server subscriptions. No browser storage of notification data.

### 8.4 Android app

`assistant/android/` is a Kotlin WebView wrapper around the same phone web pages (web/ stays the single source of pages; changes to web show without rebuilding; rebuild for Android code/icon changes). Features beyond the PWA: lock-screen/background voice chat via a foreground microphone service, two home-screen widgets, native save/share via Android's Documents UI, approximate location, camera/photo picker, edge-to-edge safe areas, back-button sheet handling, screen-on wake lock, and recents screenshot blocking.

**Build and install**

- Needs JDK 17, Android SDK at `~/Android/Sdk` (platform 37.0, build-tools 36.0.0), Gradle wrapper 9.9.4 pinned via SHA-256 (`build.sh` verifies `gradle-wrapper.jar`), dependencies pinned in `gradle/verification-metadata.xml`.
- `local.properties` (not in git) supplies `cerys.address` (your HTTPS Tailscale address embedded in release) and `cerys.signing` (path to an owner-only 0600 signing properties file outside the repo: `storeFile`, `storePassword`, `keyAlias`, optional `keyPassword`; symlinks refused). **Keep the signing key**: without it you cannot install an upgraded APK over an old one.
- `./build.sh` → release APK `app/build/outputs/apk/release/app-release.apk` (signing mandatory); `./build.sh install` builds and `adb -d install -r`s to a USB phone; `./build.sh test-app` builds a debug test APK with application id `app.cerys.test`, cleartext only for localhost, debug label "Cerys test".
- On the phone once: Developer options (Settings → About phone → Software information → tap Build number 7×), enable USB debugging; Samsung may also block under Security and privacy → Auto Blocker (turn off, then turn USB debugging off after installing). Install with `./build.sh install`, turn on Tailscale and log in, open Cerys, enter your token; set Settings → Apps → Cerys → Battery to **Unrestricted** (otherwise Samsung may kill background voice). Newer APK upgrades need the same signing key.
- `scripts/test_android.py` runs the debug test build in an emulator against a throwaway brain on localhost (`adb reverse`); `./build.sh test-app`, launch emulator `-no-window -no-metrics -no-snapshot -port 5584`, then `scripts/test_android.py [pages|hands|home]`; takes ~3 min.

**First run and connection**

- Without a saved address the app shows "Where is Cerys?" (DoorView): enter e.g. `computer.tailnet.ts.net:8443`; it adds `https://` if omitted; only host/port allowed (no path/userinfo), only HTTPS (debug permits `http://localhost`). Address stored in private SharedPreferences; changing it means clearing app data (which also loses token/settings/theme).
- If unreachable: "Can't reach home" with reason and buttons Try again / Open Tailscale. 403 says the phone's Tailscale login isn't allowed. Old Android System WebView: prompts to update in Play Store (needs `WEB_MESSAGE_LISTENER`/`DOCUMENT_START_SCRIPT` support).
- WebView security: JavaScript/DOM storage on; file/content access off; mixed content never; geolocation on; zoom off; textZoom 100; only main-frame same-origin JS bridge (`CerysAndroid`) via WebMessageListener; navigation outside the origin is blocked except user-tapped http/https/mailto/tel links opened externally; no automatic navigation; WebView usage statistics and Safe Browsing lookups off; no Google Play services; backups disabled; portrait; config changes don't reload the page; WebView debugging only in debug builds.
- `assets/native.js` injects before the page: fakes `navigator.standalone=true`, maps `navigator.share` to Android's save flow, maps wake lock to `FLAG_KEEP_SCREEN_ON`, rewords iPhone/Safari strings to Android in Settings only (never chat), reports theme colours/voice state/mic level to native widgets/service, bridges back and photo/save.

**Voice while locked / in background**

- Starting voice chat or granting microphone permission starts foreground service `VoiceService` (type microphone) with an ongoing low-importance notification "Voice chat is on — Cerys is listening. Tap to open." Actions on the notification: End, Mute, Tap (tap = tap orb/answer/interrupt). It holds a partial wake lock up to 3 h, stops on task removal/End/page stop, never records or logs text, and the notification never shows what is said. If Android refuses background mic/service start, voice stops and the page says so.
- Android 13+ asks notification permission once when voice starts in front; if asked before/denied, allow later in system app settings. Mic permission is requested on first use with a Settings shortcut if permanently denied. Location uses approximate (COARSE) only.
- `HerWebView` reports visible to the page while background voice is on so audio/WebSocket keep running; gains `FLAG_KEEP_SCREEN_ON` while wake lock requested.
- When the app is hidden, Android keeps mic open (page warns iOS-only behavior differs); opening the app resumes. Voice max 2 sessions/max 120 min/idle 10 min server-side; foreground service keeps phone listening with screen locked; Samsung battery must be Unrestricted.

**Home-screen widgets**

Two independent widgets via long-press home screen → Widgets → Cerys:

- **Talk / Voice panel** (min 250×110 dp, target 4×2, resizable): shows “Talk to Cerys” off, or the page's own voice label (“Listening”, etc.) on; thread drawing animates; buttons Photo, Chat, Talk/Mute/End adapt to state. Tap the label/thread (or the core widget) talks: starts voice chat behind the home screen if app is open; if app was closed it opens grey, starts, and steps back to home when listening. Photo opens the camera/photo chooser and puts the image in chat as a preview, not sent until you press Send. It animates only while voice chat is on, screen lit, and app not in front (~12 fps); at rest it draws nothing/static and uses no battery.
- **Her core** (min 250×60 dp, target 4×1, resizable): core sphere, tap = Talk/TAP. Both draw with the same maths as web thread/core (`Drawing.kt`), store only the 13 theme colour values in private prefs (`widgets`), and make no network connections of their own. Widgets show only page labels, never spoken words.
- Widget taps use a non-exported trampoline activity (`TapActivity`), no history/recents; widget actions cannot be forged by other apps. If app/WebView isn't ready or mic permission missing, widget opens the app to ask.

**Android saves, photos, back, permissions**

- **Save** on a file card uses Android's Documents UI (ACTION_CREATE_DOCUMENT); cancel saves nothing; success/failure reported; chat clipboard fallback remains for copy. Only one save at a time.
- **Photos:** native file chooser offers Gallery or camera (FileProvider cache path); temp camera photo is deleted after read, on next pick, and on app start; max 40 MB from widget; `CerysAndroid.photo` inserts a File into the page preview, still unsent until Send. Recents screenshot blocked (`setRecentsScreenshotEnabled(false)` on Android 13+, `FLAG_SECURE` older).
- **Back:** API 33+ `OnBackInvokedCallback` / older `onBackPressed`; closes top sheet/dialog, closes drawer, returns non-Brain views to Brain, then moves app to background (not finish); token dialog at first run allows leaving directly; returning preserves state.
- **Permissions requested:** INTERNET, RECORD_AUDIO (first voice use), POST_NOTIFICATIONS, ACCESS_COARSE_LOCATION (first location share), MODIFY_AUDIO_SETTINGS, FOREGROUND_SERVICE(_MICROPHONE), WAKE_LOCK. No SMS/contacts/storage/all-files/exact location; dataExtraction excludes all app data from cloud backup/transfer.

**Android limitations / roadmap:** direct push notifications from your computer over Tailscale (not built yet), real alarms with the computer off, phone wake word, and assistant-button integration. Requires a newer Android System WebView (supporting `WEB_MESSAGE_LISTENER` and `DOCUMENT_START_SCRIPT`). Recents screenshots are blocked; no Google Play Services; no iOS native app (iOS uses the PWA). Tested only in an emulator in this release, not on real phones yet.

### 8.5 Telegram

Telegram lets you write to Cerys from a bot of your own. It is off until you configure a bot and pair your account. No port is opened: the brain long-polls Telegram (`getUpdates`, 50 s long poll) for new messages. Telegram bot chats are **not end-to-end encrypted** and Telegram keeps a copy; Cerys compensates with strict owner-only rules and by keeping private answers in her app.

**Setup (two minutes):**

1. In Telegram, talk to **@BotFather**, send `/newbot`, choose a name and username, and copy the token (`123456789:AA…`).
2. In Cerys Desktop **Settings → Telegram** (or phone Settings → Telegram; not in the terminal, where typed tokens could enter history): paste token, click **Use this bot**. Cerys checks the token with Telegram (`getMe`) and checks the bot has no webhook set (if another program uses it, she refuses; make a new bot). Token is stored only in `~/.config/cerys/telegram.key` (0600); state in `data/telegram.json` (0600); the token is never shown again and never logged.
3. Click **Pair my account** / `/telegram pair`. A one-time link `https://t.me/<bot>?start=<code>` is valid **10 minutes** and can be used once; open it in Telegram and press **Start**. Only your private chat with the bot is then heard; everyone else is ignored without reply and only counted as "N messages from other people ignored." Unpair clears the owner/chat; "Remove the bot" deletes token and state (send `/revoke` to BotFather to end the token; old Telegram chat history stays in Telegram until you delete it).
4. Enable **On** and optionally **Short notices there, without details**; **Send a test** states "Sent. Look at Telegram." Pairing/connecting status polls every 2.5 s. If no bot is configured, nothing contacts Telegram; when disabled polling stops.

**How she behaves there**

- **Text only:** photos/voice/files get a short "only text" reply. Forwarded messages are marked as someone else's (`llm.FORWARDED`), quoted, not treated as your words, and commands in them are disabled. Backlog messages older than 60 s carry a "written on Telegram at …" context. Rate limit 20 messages/min (one "Too fast" notice, further messages dropped until window). Commands: `/start` (hello/pair), `/help`, `/new` (fresh Telegram conversation).
- **Separate conversation:** Telegram chats live in their own `channel="telegram"` conversation visible in the app's conversation list, not the app's default current chat; Telegram's shared context is only its own conversation. Her long-term memory note is **not** loaded in Telegram chats. Answers containing remembered/searched content are separate from private app results.
- **Changes always wait for your tap in the Cerys app**, whatever freedom preset (even free/trust) or allow rule: `run_command` changes, remembering, saving notes, reminders, opening URLs, typing, unknown tools, coding jobs, etc. They create a normal pending confirmation card marked **"Asked on Telegram"** (red warning "If that wasn't you, cancel it and unpair Telegram in Settings"). Telegram gets "It waits for your tap in the Cerys app." After you confirm in the app, Cerys knows it ran but the result content is not sent to Telegram. Telegram never bypasses trust mode; `ask_here` forces careful for that turn.
- **Private answers stay in the app:** tools that read your files, notes, calendar, window list, clipboard, screen, command output, or fail with private detail mark the answer private. Telegram receives a fixed sentence that the answer is in the Cerys app; the real answer is saved in the app conversation and a push "Your answer from Telegram is here." arrives. Later Telegram turns cannot repeat private content because those rows are filtered out of Telegram history. Public web search/fetch/weather/show_image/shape results can be answered on Telegram (pictures stay in the app with a note). Secrets are redacted from Telegram replies.
- **Notices:** if **Short notices** is enabled and paired, Cerys sends short generic notices only — reminder/timer/alarm due ("A reminder is due. It's in the Cerys app."), scheduled task result/failure by number, or coding job status by number — never task names, prompts, outputs, or your tailnet URL. Turning **Short notices** off only stops proactive notices (Cerys still reads and replies on Telegram); turning **On** off stops both reading and sending Telegram messages.
- **Formatting/long replies:** Markdown rendered to Telegram HTML with code blocks/inline code/bold/links; cues stripped; long answers split into ≤3500/4096-char pieces with code fences balanced; if Telegram rejects formatting she resends plain text; typing indicator; retries transient errors; 429 honors retry_after; 400/401/403/404 show safe error state. While model is switching she replies she is changing models. Duplicate/stopped/private turn failures produce no leak of raw error.
- **Forget everything** deletes Telegram conversations/messages and unpairs, keeping bot token; removing bot deletes token/state. Files: token key 0600, state 0600. No token, owner ID, message words, or bot name appear in logs.

**Gateway/phone controls:** Settings → Telegram has status sentence (`no_bot/off/unpaired/pairing/connecting/connected/error`), token field (cleared after submit/failure), On, notices, pairing link + Copy, Pair/New link, Send a test, Unpair, Remove the bot (two-tap confirm). API: `GET/PUT /api/telegram`, `PUT/DELETE /api/telegram/bot`, `POST/DELETE /api/telegram/pair`, `POST /api/telegram/test`; desktop controls `telegram_get/set/bot/pair/unpair/remove/test`. Terminal `/telegram` shows status and supports `on|off|notices on|off|pair|unpair|test`; it refuses to take the bot token (`use Settings`).

### 8.6 Phone/Android/Telegram troubleshooting

| Symptom | Cause / fix |
|---|---|
| Token dialog repeated / "Token rejected" | Wrong/old token in `assistant/config/secrets.toml`; server token may have changed if secrets.toml recreated/edited. Re-enter or Forget access token; ensure server sees token. |
| 403 forbidden on phone / Pieces of app fail | Tailscale login not in `allowed_logins` or not connected to Tailscale. Add login in `secrets.toml`, restart `cerys`, use `tailscale serve` URL (not funnel/local IP). |
| Can't reach home; offline banner | Brain/Tailscale down or model switching. Check `systemctl --user status cerys`; messages held 20/24 h; photos/locations not held. |
| Held messages disappeared | In-memory queue only by default; >20 or >24 h dropped; enabling "Keep unsent messages" persists until sent/expired/Forget. |
| No push notifications (iPhone) | Needs iOS 16.4+ and home-screen PWA; Enable in Settings → Notifications; if server says 0 subscriptions after reset, tap Enable again; use Send a test. |
| No push notifications (Android) | Not implemented in Android app yet; only the ongoing voice notification and widgets exist. |
| Voice chat echo/feedback or mic stays open | Use headphones; toggle "Full volume" (releases mic while she speaks) or barge-in appropriately; iOS home-screen background mic cannot reopen—use Safari tab or keep app open; server pauses/resumes half-duplex. |
| Voice chat won't start / browser too old | Needs AudioWorklet, MediaRecorder, WebSocket, getUserMedia over HTTPS/Tailscale; modern Safari/Chrome/WebView. Check mic permission. |
| 4429 / "another device" | Server allows max 2 voice sessions; close voice chat on another phone/browser. 4401 re-enter token; 4403 Tailscale login not allowed. |
| Recordings too short / "Didn't catch that" | Hold >0.4 s and >1000 bytes; speak clearly; check phone mic permission; adjust server `[voice]` VAD/timing if noisy. |
| Reply audio silent / robotic | Turn AAC off in Settings → Voice (WAV fallback); check media volume and OS silent mode; during voice chat call volume applies unless headphones/full volume. |
| Reply starts slow / cuts you off | Increase "Longest pause before Cerys answers"; slow first word may be model loading/reading—enable light mode/smaller model; server extends unfinished phrases to 1.6 s. |
| Photo upload fails | >12 MB server / crop is 1600 px JPEG, corrupt/non-image; iOS HEIC handling may fail—convert/share JPEG; model must see images. |
| File card "Not kept any more" / can't open | Attachment deleted with conversation/retention/Forget; binary/HTML/SVG only Save; long text >200k only Save; >200k/over 500 rows tables truncated preview. |
| Phone Planner/Notes locked | Unlock Cerys Desktop data on phone with desktop password (15 min idle/12 h max; desktop restart/lock/Forget locks); password backoff shared with desktop login. Tasks tab does not need unlock. |
| Planner conflict "changed somewhere else" | Use Show the newer one / Save mine instead; stale writes refused. Repeating deletion: Remove this day only vs Delete all. |
| Phone Overview/Activity stale or "Can't reach" | Refreshes only while visible; drops content on leave/background/error; unlock desktop data for Planner/Activity; `running_unknown` means part couldn't be read. |
| Agent View empty / stream keeps resetting | Toggle Agent View on; only live while visible; hooks/plugin installed via `setup_agents.py`; check server logs and `/api/agents`; stream intentionally aborts when leaving/hiding. |
| File save does nothing | In Android release must be installed/updated; save uses system Documents UI; cancel saves nothing; iOS Share sheet unavailable in non-standalone browser → download/copy fallback. |
| Android says WebView too old | Update Android System WebView in Play Store; app needs WebMessageListener/DocumentStartScript. |
| Android Talk widget opens app instead of starting behind home | First use needs mic permission/ready page; after grant and token it starts and steps back; if app was killed, first tap opens app to initialize. |
| Android background mic stops / Samsung kills it | Grant microphone + notifications; Settings → Apps → Cerys → Battery Unrestricted; check ongoing voice notification; foreground service has 3 h wake lock limit. |
| Android APK won't install over old version | Signing key/properties changed; keep the same `~/.config/cerys-android` key and `cerys.signing` file (0600, non-symlink). |
| Build checksum/signing error | `gradlew` wrapper jar mismatch (restore pinned jar); missing `cerys.signing`/`local.properties`; release requires owner-only signing config; regenerate verification metadata after dependency changes per README. |
| Telegram says another program uses bot / webhook error | That bot token already has a webhook elsewhere; create a new bot with @BotFather. |
| Telegram never answers | Bot is turned off (**On** toggle off stops both reading and sending) or unpaired; check status, the **On** toggle, and pairing link validity (10 min / one use, private chat, press Start). |
| Telegram answers stay in app | Intended for private content (files/notes/calendar/screen/commands); check app conversation + push; do not expect private text in Telegram history. |
| Change from Telegram didn't run | Always waits for your tap in Cerys app; open pending card marked "Asked on Telegram", confirm there; cancel and unpair if not you. |
| Telegram messages ignored / rate-limited | Only paired owner private chat is heard; strangers/groups/forwards ignored and counted; >20 messages/min rate-limited. |
| Removing Telegram bot still leaves bot alive? | Removing here deletes token/state, but revoke the token with `/revoke` in @BotFather and delete old chat history in Telegram yourself. Turning **On** off stops both reads and sends (turning **Short notices** off only stops proactive notices). |

---

## 9. Coding jobs

Coding jobs let Cerys, Claude Code or OpenCode work on a project in the background while you do something else. Each job gets its own log, status, branch and (for existing projects) a fresh git worktree, so your checkout is not edited. In Careful and Moderate, job starts wait for your confirmation tap; in Free, static confirmations are auto-approved (a job can start without a card, though `stop_job` still asks). Jobs run sandboxed by default.

### 9.1 Settings and workers

`[jobs]` in `assistant/config/settings.toml`:

| Key | Default | Meaning |
|---|---|---|
| `enabled` | true | false hides job tools and refuses starting jobs |
| `sandbox` | true | Run jobs in `scripts/sandbox.py` (`bwrap`/Landlock/seccomp). `false` runs with all your rights (explicit opt-out, unsafe) |
| `max_running` | 2 | Concurrent starting/running jobs |
| `default_agent` | `"cerys"` | Worker when you don't name one: `cerys` (local), `claude` (sends code to Anthropic), `opencode` (uses OpenCode's configured model/provider) |
| `timeout_min` | 60 | Jobs stopped after this many minutes (0 = no limit) |
| `max_log_chars` | 20000 | Max log text returned by APIs; stream chunks capped separately |
| `claude_command` | `claude -p --output-format text --permission-mode acceptEdits --allowedTools Read,Write,Edit,Glob,Grep,Bash(git status),Bash(git diff) --` | Prompt appended as last argument; `--` must stay last so Claude doesn't swallow prompt into tool list. Edit if your CLI differs |
| `opencode_command` | `opencode run --auto` | Prompt appended |
| `cerys_command` | `~/cerys/assistant/desk/cerys --task` | Headless Cerys run; `~` expanded; edit path if repo elsewhere |
| `unit_prefix` | `cerys-job` | systemd transient unit prefix (fallback code default `assistant-job`) |
| `branch_prefix` | `cerys/job` | Branch prefix (fallback code default `assistant/job`) |

Worker availability/help is listed by `GET /api/jobs/projects` (`agents` names). Environment passed: `TERM=dumb`, `NO_COLOR=1`, `PATH`, `HOME` (and job-specific vars). The prompt is appended as the final argv element (not a shell string).

**Cerys worker specifics:** uses a private per-job config directory `data/jobs/cerys/<job-id>/config` (0700 dirs, 0600 file). It copies only `model, think, num_ctx, keep_alive, max_tool_rounds, auto_compact, compact_at` from `~/.config/cerys/desk/config.json`; no desktop memory, keys or chat history; private empty memory file; peer name `cerys-job-<jid>`; the owner's freedom list still applies; job sandbox env `CERYS_SANDBOX=job`. It writes task state under `~/.cache/cerys/taskstate_<hash>.json` (removed on cleanup).

Claude Code and OpenCode send the project code/task to their providers — the app warns about that when you choose them. Their own network behaviour is outside Cerys's log (only the launch is logged).

### 9.2 Starting a job by asking in chat

You can start a job without visiting Settings by saying/writing a request at the start of a message, for example:

```text
start a coding job called weather page in my projects folder: a page that shows the forecast
create a coding job in ~/Projects/foo with claude: add tests for the parser
start a project called notes-app on my desktop: a small notes app
```

The parser `scripts/job_words.py` accepts polite prefixes ("hey", "please", "can you…"), request verbs (`start`, `create`, `kick off`, `launch`, `run`, `begin`, `make`, `set up`, `spin up`, `fire up`, `open`), optional words `coding job/task/project/session`, optional agent (`claude`, `claude code`, `opencode`, `cerys`, `yourself`, `you`), then a name and place, then the task after `:`/`-`/`called…`. Questions ("how do I…"), negations ("don't…"), status questions ("what coding jobs are running"), "stop the coding job", "I read: start…", "make a job application", "run a job search" are not treated as job requests.

- **Places:** `home`/`home folder`/`home directory` (`$HOME`), common visible folders (`Desktop`, `Documents`, `Downloads`, `Projects` and other visible folders in home, matched case/punctuation-insensitively), a folder under `~/Projects`, an allowlisted project name, or a path starting `~`/`/`/relative. Paths must stay inside `$HOME`, no hidden components, no `..`, no symlink escapes. Spoken names can match existing folders with different case/punctuation; non-existent tails create new folders.
- **Draft follow-up:** if name or place is missing, Cerys asks and waits up to 10 minutes for your next message as the answer (e.g. "desktop", "weather page"); cancel with `no|nope|cancel|stop|never mind|forget it|leave it|don't`; unrelated text drops the draft; another chat cannot answer it.
- **Existing folder:** if `<place>/<name>` exists, or the place itself is a git repo or matches the name, the job works on that existing project (a git worktree and branch; a folder without git first gets a first commit so there is something to copy). Before first commit Cerys refuses protected dirs/nested git repos, limits 5000 files / 300 MiB, skips `.git`, `node_modules`, `.venv`, `venv`, `__pycache__`, `target`, `dist`, `build`, `.cache`, adds secret-named files/dirs to `.git/info/exclude`, `git init`, `git add -A`, commits "As it was before Cerys's first job here" (no GPG signing) — original files untouched, secrets not committed. A git repo with no commits gets an empty first commit. The folder is then added to the allowlist. If the folder is non-empty and no task was given, she asks what to do first.
- **New folder:** `<place>/<name>` is created (0700), `git init` + empty commit "Start <name>", allowlisted and run directly (no worktree). If no task given, prompt is `Make a sensible, small first version of what the name "<name>" suggests, and say in README.md what you assumed.` Planned files default to `README.md`. Protected dirs (repo root, brain data/workspace/config dirs, repo parent, `~/.ssh`, `~/.config`, `~/.local`, `~/.gnupg`) and existing hidden paths are refused. Name is slugified; duplicates get `-2`, `-3`.
- **Why this is safe without the allowlist:** only your own typed/spoken words name the place; the model itself can still only start jobs in allowlisted projects via `start_job`. `POST /api/jobs/ask` (and `cerys.py` before model call) handles this; the model is bypassed for your explicit request. If `agent` is named but not set up, error says so; over `max_running` says wait.

### 9.3 Projects allowlist and settings UI

- Allowlist file: `data/jobs_projects.json` (0600) mapping name→path. Project names match `^[a-z0-9][a-z0-9-]{0,39}$`; path must resolve inside `$HOME`, be the exact root of a git repository (not a subfolder), not `$HOME` itself; symlinks resolved. The model can only list projects (`list_projects`), never add/change the allowlist.
- In the **phone web app** (**Settings → Coding jobs**) or via the brain API (`GET/POST/DELETE /api/jobs/projects`), you can manage allowed projects and inspect/steer/stop running jobs. (Cerys Desktop does not have a Coding jobs settings panel; use the phone web app, chat, or API.)
- Model tools: `start_job(project, agent, prompt)`, `start_new_project(name, path, description, files, agent, prompt)` (creates folder/git first commit, allowlists, runs directly), `stop_job(job_id)` (always confirms even in Free), plus read-only `job_status`, `job_logs`, `list_jobs`, `list_projects`. In Careful/Moderate, `start_job`/`start_new_project` need a confirmation tap; in **Free**, static confirmations are auto-approved, so a job asked for by you in chat can start without a card (the model itself is still restricted to the allowlist). A rule with `ask`, the sending guard, or `stop_job` still forces a tap.

### 9.4 Worktrees, branches, logs and lifecycle

- **Existing-project job:** creates a fresh `git worktree` at `data/jobs/worktrees/<jid>` on a new branch `<branch_prefix>-<jid>-<unix-ts>-<4hex>` from `HEAD`; runs there, never in your checkout. Branch/worktree can be inspected/merged by you later. Worktree is removed on job delete/retention.
- **Direct job:** new-project jobs (and steering a direct job) run in the project folder itself, no worktree/branch. Direct/new project folders are never deleted by job cleanup.
- **IDs/logs:** job ids numeric DB ids; log `data/jobs/logs/<jid>.log` (owner-only via 0700 dir + umask 077). Logs returned last `max_log_chars`; SSE stream `GET /api/jobs/{jid}/stream` polls 0.5 s, sends chunks ≤64 KiB, `: ping` every 15 s idle, ends with `event: end` when not starting/running. `GET /api/jobs/{jid}/logs` returns tail.
- **Launch:** started through `systemd-run --user --unit=<unit_prefix>-<jid> --no-block --property=UMask=0077 --property=StandardOutput/Error=file:<log> --working-directory=<worktree> ...`; survives brain restarts. Without `systemd-run`, detached subprocess (`start_new_session`, stdin `/dev/null`). If the requested unit exists stale it is stopped/reset first.
- **Statuses:** `starting`, `running`, `done`, `failed`, `stopped`, `timeout`, `unknown` (systemd unit missing after a reboot — exit code unknown), or `steered` (superseded by a follow-up turn). Every 5 s the brain checks running jobs, enforces `timeout_min`, and sends a Web Push and generic Telegram notice when finished.
- **Stop:** tap **Stop** in the phone web app (**Settings → Coding jobs**) or call `POST /api/jobs/{jid}/stop` to terminate the systemd unit or process group. The chat tool `stop_job` always requires confirmation.
- **Steer:** tap **Stop & steer** in the phone web app (or `POST /api/jobs/{jid}/steer`) with an instruction (1–4,000 chars). It stops the running job (waiting up to 5 s), then starts a fresh continuation turn in the same worktree/branch (or direct folder) with your instruction and recent context; the old row becomes `steered`. If the old worker refuses to stop in 5 s, steering cancels safely instead of starting a duplicate.
- **Delete:** `DELETE /api/jobs/{jid}` stops if running, removes worktree (only non-direct) via `git worktree remove --force` + prune + rmtree safety, deletes log/taskstate/private Cerys config/systemd unit and DB row. New/direct project folders stay.
- **Retention:** finished jobs and logs pruned after `[privacy] job_days = 30` and beyond `max_jobs = 100` newest. Forget everything deletes all job rows, worktrees, logs and private configs; jobs directory recreated 0700. Orphan worktrees/logs swept on cleanup. Job prompts/logs are stored in DB/log (not encrypted), owner-only.

### 9.5 Sandbox in jobs

Unless `[jobs] sandbox = false`, every job checks `python assistant/scripts/sandbox.py check` first (20 s timeout) and **fails closed** with wording telling you to install bubblewrap/enable unprivileged userns or explicitly opt out. For `claude`/`opencode`, the worker command is wrapped by `sandbox.py job <agent> --root <worktree> -- <command>`; for `cerys`, `CERYS_SANDBOX=job` makes her desk enforce the job sandbox on every command and file tool.

Inside the job sandbox: writable only the project folder, temp dirs, and private build caches (`~/.cache/cerys/sandbox`); read-only elsewhere; secrets/key folders/browser profiles/her own data hidden; `.git` read-only; only its own processes visible; sockets to Docker/systemd/terminal blocked; git hooks/config traps restricted via `gitsafe.py`. **Network stays on** inside job runs (agents may need to install packages), and an agent can still read much of home (except hidden/secret paths). The allowlist + confirmation + worktree are the gate; if you need stricter network isolation, turn jobs off or use `sandbox = false` consciously for compatibility only.

### 9.6 Coding jobs troubleshooting

| Symptom | Cause / fix |
|---|---|
| `coding jobs are disabled in settings.toml` | `[jobs] enabled = false`; set true/restart `cerys`. |
| "coding jobs need the sandbox, and it isn't available here (…)" | bwrap missing or user namespaces blocked (Ubuntu 24.04 AppArmor). Install `bubblewrap`, apply bwrap AppArmor profile (§3.1), or explicitly set `[jobs] sandbox = false` (unsafe, full rights). |
| Project rejected when adding | Path must be inside `$HOME`, exact git repo root, not `$HOME`, no hidden component/symlink; run `git init` yourself first. |
| "that folder is big and has no git history…" | Existing non-git folder >5000 files or >300 MiB; run `git init`/commit yourself or point at a smaller subfolder. |
| "there are other git repositories inside that folder" | Point at one of the nested repos instead; first commit refuses nested git repos. |
| New project path rejected | Hidden folder, path already exists/symlink, outside home, or protected data/config/repo directory. Choose a new visible folder under home. |
| Job never starts / remains starting | Confirmation card not tapped (required in Careful/Moderate unless Free auto-approves); `enabled=false`; `max_running` reached; sandbox check failed; systemd user session unavailable; worker CLI not installed (`claude`/`opencode` not on PATH or `cerys_command` path wrong). Check `GET /api/jobs/{jid}` and logs. |
| Claude prompt eaten as tool / missing result | `claude_command` must end with `--` as shipped; CLI flag syntax changed in newer CLI — edit command and test. |
| Job status `unknown` after reboot | The systemd unit disappeared and job started before current boot; intentional (cannot confirm exit code). Inspect log/worktree and clean up/delete if done. |
| Job times out unexpectedly | `[jobs] timeout_min = 60` default; long builds need higher limit or split task. Monitor enforces timeout on running jobs. |
| Steer returns 409 | Job already done/stopped/failed or worktree missing (e.g. direct/new project has no worktree is fine; if old tree vanished, cannot steer). Start a new job. |
| Steer returns 500 "the job did not stop in time; the follow-up was not started" | Worker ignored SIGTERM for >5 s; old job restored as running; try Stop again/wait, then steer or start new. |
| Live log stream ends immediately / 401/403/404 | Token/tailnet auth missing (SSE uses fetch not EventSource, needs Authorization header); unknown job; job already ended so stream ends `event: end`; check log endpoint. |
| Cerys job doesn't remember desktop memory/keys | By design: private per-job config copies only model/think/context/rounds/automation keys and empty memory; no secrets from desktop. |
| New project deleted? | Job cleanup never deletes direct/new project folders; only non-direct worktrees are removed. If needed, check `data/jobs/worktrees`. |
| Jobs missing after Forget everything | Intended: Forget everything deletes job rows, worktrees and logs. Task definitions are kept; jobs and their logs are excluded from backups. |
| Claude/OpenCode behaviour outside Cerys privacy | They have their own network policies; only use when you accept sending code to their providers; their launches are egress-logged as program only. |

---

## 10. Models, model engine, model door and light mode

Cerys is one brain with one active model, shared by the phone, Cerys Desktop, the terminal, voice, coding jobs and the model door. Switching in any surface switches her everywhere. This section explains how to discover, choose, test, run and tune models. The model door itself (serving your model to local tools) is in §5.12.

### 10.1 What can run her model

| Runner / provider | What it is | How Cerys uses it |
|---|---|---|
| **Strata** (`engine`, recommended for big models) | A separate program installed by you in `~/.local/share/strata`. Cerys keeps her own pinned copy per Strata version under `~/.local/share/cerys/engines/strata-<version>`, with `engines/current` symlink | Runs the model in a private network namespace with only a loopback door at `127.0.0.1:8191` (systemd socket `cerys-engine.socket` → inner `127.0.0.1:8192`); lazy load; unloads GPU after idle (`idle_unload_s` 1800); GPU reserve `vram_reserve_mib` (512 MiB; 4352 for studio voice); `ram_keep_gb` 6 keeps RAM for other programs; big models keep busy parts on GPU and rest in RAM/disk |
| **Ollama** | Ollama service you run (never started/stopped by Cerys; only asked to unload/release models) | Found at `[engine] ollama_url` or `http://127.0.0.1:11434` (only if loopback). Cerys creates a derived model name with a larger context window (e.g. `cerys-qwen3-14b:64k`) backed by the same files because default Ollama context is too small for 14k–22k tokens of instructions/tools; forgetting the model removes the derived entry, not the base model |
| **llama.cpp** | `llama-server` binary in PATH or `CERYS_LLAMA_SERVER` | Cerys can run a model as user service `cerys-llama.service` with socket on `127.0.0.1:8194` (inner port 8195), private network, generated key (`~/.config/cerys/llama.env` 0600), started on demand and stopped to hand GPU to another program. A llama-server you started yourself at the usual ports (8080, 9931) is found and used but left alone. On Ubuntu 24.04 where private network in user service is forbidden, start `llama-server --jinja -c 32768 -m <file>` yourself |
| **Other OpenAI-compatible server** | Any local server (vLLM, LM Studio, etc.) | Set `[model] base_url`, `name`, optional `key_file` in `settings.toml`; or add it as an API model with a loopback URL and `on_this_computer=true` |
| **Remote API model** | A server somewhere else (OpenAI-compatible) | Added deliberately in Settings → Models/API Models with URL + key. Never used by default, never a fallback; each switch/activation asks consent and the UI marks it as leaving this PC. When active, Cerys starts a fresh conversation so old local history is not sent; Planner stays closed; images stripped if model lacks pictures; Think Tank Ask/Council private cases refuse it |

Cerys never downloads model weights automatically. Speech/embedding models are pinned and checksum-verified (§6, §17); coding models are set up by you in Ollama/Strata or placed as files.

### 10.2 Where models and settings live

| Path | Contents |
|---|---|
| `~/.config/cerys/engine.json` (0600) | Active Strata/engine run config; `engine.prev.json` previous config for undo; `engine.env` (`STRATA_API_KEY` 0600) |
| `~/.config/cerys/slots.json` (0600) | The three slots: `{"version":1,"slots":[{"kind":"strata"|"api","name":...} | null ×3]}`; fallback `[engine] slots` in `settings.toml` |
| `~/.config/cerys/api-models.json`, `api-keys/<id>.key`, `active.json` | Remote/local API model list, per-model keys (0600 in 0700), active API selection + previous for undo |
| `~/.config/cerys/tried.json`, `model_prefs.json`, `model_scores.json`, `model_used.json`, `model_history.json`, `model-folders.json` | Trial results, per-model prefs (think/context/light), last test scorecards, last-used dates, optional speed history, custom GGUF search places |
| `~/.local/share/cerys/engines/strata-<ver>/` | Pinned copy per Strata version: `terminal/`, engine components, `models/`, `packs/`, `install/<model>.json`, `home/`, `state/engine.log`, `MANIFEST.sha256`; `engines/current` is the active symlink |
| `[engine] strata_root` (`~/.local/share/strata`) | Your installed Strata + Terminal run configs `<root>/install/strata-<model>.json`; read-only to Cerys (except `setup_model.py` when you tap Set up) |
| `~/.config/cerys/llama.env`, systemd units | Generated llama.cpp run config/key and on-demand user unit |

`[engine]` settings: `pin_dir`, `strata_root`, `slots`, `port` 8191, `internal_port` 8192, `idle_unload_s` 1800 (0 = never), `lazy` true, `unload_ollama_model` (ask Ollama to drop this model before engine wakes), `ollama_url`, `vision_threads` 14, `vram_reserve_mib` 512 (4352 with studio voice), `ram_keep_gb` 6. `[model]` settings: `base_url`, `name`, `key_file`, `thinking` false (voice-friendly default), `temperature` 0.6, `top_p` 0.95, `max_tool_rounds` 24, `max_web_calls` 3, `history_chars` 60000.

### 10.3 Strata engine setup and model switching

**One-time setup (from `docs/ENGINE.md`):**

1. Install Strata and run at least one model in it once so it is prepared.
2. Edit `assistant/config/settings.toml`:
   ```toml
   [model]
   base_url = "http://127.0.0.1:8191/v1"
   key_file = "~/.config/cerys/engine.env"
   name = "the-model"        # name as listed by .venv/bin/python scripts/use_model.py --all

   [engine]
   strata_root = "~/.local/share/strata"
   ```
3. Write her key/config and verify pinned copy checksums (about a minute):
   ```bash
   cd ~/cerys/assistant
   .venv/bin/python scripts/setup_engine.py --verify
   ```
4. Enable the socket-activated service:
   ```bash
   cp systemd/cerys-engine.{service,socket} ~/.config/systemd/user/
   systemctl --user daemon-reload && systemctl --user enable --now cerys-engine.socket
   ```

**How copies work:**
- Each Strata version her models need gets its own pinned copy under `engines/strata-<version>`, so updating Strata never changes her setup unexpectedly.
- On first use of a model, Cerys copies only that model's files, pack, and engine component into her owner-only copy using reflinks when the filesystem supports them (instant, no extra disk on btrfs/XFS); otherwise it is a full copy and she shows how many GB it needs before you confirm.
- Every copied file is recorded in `MANIFEST.sha256` and verified (`assistant/scripts/setup_engine.py --verify`). Before copying an engine, Cerys scans its binaries for network code; an engine that could reach the network is refused and she stays on the previous model.

**Switching:** `/model <number|name>` or Settings → Models → **Use** makes a copy if needed, checks the engine, tests the model on first use (it must load, answer, and call a tool), then switches; if it fails to load/answer/use tools, she stays on the old model and the list says why (`tried.json` marks it; `--retry <name>` allows retry). A switch waits for an answer in progress (up to 120 s) and never starts mid-answer; failed switch restores `engine.json`/`engine.prev.json` and the old model. Switching frees other GPU users first (`unload_ollama_model`, stops managed llama.cpp, etc.).

**Slots:** up to 3 models ("Model 1/2/3") chosen in Settings → Models; each slot holds a Strata model or API model entry (or empty). `/model` lists the slots in order when any are set; with no slots it lists all ready models. `/model 1`, `2`, `3` switches. `/model undo` goes back to the previous model (including API↔engine); `/model default` goes back to `[model] name`; `/model forget <name>` removes an Ollama/llama.cpp model from her list without deleting the model itself. In Settings/phone the **Use** button tests then switches; a slot changing under you returns "Model N was changed on your computer; look again" rather than switching a different model.

**CLI tools (from `assistant/`):**

```bash
.venv/bin/python scripts/use_model.py                 # list slots/models
.venv/bin/python scripts/use_model.py <number|name>   # switch everywhere (tests first if new)
.venv/bin/python scripts/use_model.py --default | --undo
.venv/bin/python scripts/use_model.py --all | --slots | --json
.venv/bin/python scripts/use_model.py --set-slot 2 <name> [--activate]
.venv/bin/python scripts/use_model.py --clear-slot 2
.venv/bin/python scripts/use_model.py --retry <name>
.venv/bin/python scripts/use_model.py --forget <name> [--on ollama|llamacpp]
.venv/bin/python scripts/use_model.py --places | --add-place PATH | --remove-place PATH
.venv/bin/python scripts/use_model.py --on ollama|llamacpp -- <name>
.venv/bin/python scripts/use_model.py --agreed -- <remote-name>
```

`--json` is what Cerys Desktop/phone use (progress on stderr, one JSON result on stdout). `scripts/new_pin.py --version <ver> [--apply]` pre-makes a pinned Strata copy. `scripts/setup_model.py plan|run <model-id> [--name ...] [--download] [--json]` runs Strata's own setup for a model only after you tap Set up; downloads require `--download`.

**Model discovery and fit:**
- Cerys scans only Strata's model folder, Ollama's model store (`~/.ollama/models`; override `CERYS_OLLAMA_DIR`), and folders/files you add under **Settings → Models → Where to look** (up to 20 absolute paths; max depth 5, 400 `.gguf` files; cannot add `$HOME` or an ancestor).
- She reads only GGUF headers (size, architecture, context window), combines multi-part splits, and estimates hardware fit against NVIDIA/AMD VRAM and system RAM (`card`, `partly`, `memory`, `too_big`, `small_window`, or `unknown`). Full instructions and tools need at least a 32k context window (64k recommended).
- On first start, if your configured model isn't ready, Home offers a detected local model to try — she never downloads or loads a model without asking. `docs/MODELS.md` lists recommended models by VRAM.

### 10.4 Adding and testing other models

**Ollama:** pull a model (`ollama pull qwen3:14b`); it appears under "Also on this computer" / `/model` list. Switch to it with `/model qwen3:14b` or **Use**; the first switch tests it. When multiple runners can run the same files, choose one with `/model <name> with ollama` or `/model <name> with llama.cpp` (or `--on ollama|llamacpp` in `use_model.py`). Running `/model <name> with llama.cpp` makes Cerys manage it via `cerys-llama.service`; a server you launched yourself is detected at ports 8080/9931 and used as `server-<port>` without being stopped.

**Other local servers:** add `[model] base_url`/`name`/`key_file` pointing at your OpenAI-compatible server. With a loopback API entry added in Settings you can also store it as an API model with `on_this_computer=true` (tested for tools/pictures/usage; still treated as local for privacy checks).

**Remote API models (Settings → Models/API Models / Keys):**

- Add title, base URL, model name, context window (4096–4,000,000, default 65536), optional key, and `on_this_computer` only if URL is loopback. Addresses must be http(s), no credentials/userinfo, no query/fragment; plain `http` is allowed only for loopback (`localhost`/`127.*`/`::1`); trailing `/chat/completions` or `/models` is stripped; max 12 API models + 12 local runner entries.
- Keys are saved in `~/.config/cerys/api-keys/<id>.key` (0600 in 0700), never shown again, never logged; `test` checks the key against `/models`, then probes stream + usage, tool calling (fixed `get_time` tool), and pictures (tiny red-square image) and records which features work. Errors are redacted (`[key]`, no raw server auth message); redirects are refused.
- **Consent:** activating a remote model returns `needs_consent` with a plain explanation (everything said/instructions/memory/tool reads sent to that host; Planner closed; new conversation so prior local history isn't sent). You must agree every time (`agreed: true` per activation); it is never remembered. Once active, the phone/health/status marks it as not local; returning to a local model switches back to the engine; switching is refused while she is answering or a model switch is running.
- API model errors: no key → "no API key"; 401/403 → "it refused the key"; 404 → no model/nothing at address; 429 → too many requests/no credit; redirect → "points to another address"; DNS/TLS/timeout explained without leaking key or request content. Only non-loopback calls with user content are egress-logged.

### 10.5 Light mode (for computers without a fast GPU)

Long instructions + many tool descriptions cost a lot of prefill time on CPU. When she tests a model and measures more than 60 seconds to read the full prompt, she offers **light mode** for that model: shorter instructions (`cerys_light.md`, `system_prompt_light.md`) and exactly ten essential tools (`web_search`, `fetch_url`, `set_reminder`, `list_reminders`, `cancel_reminder`, `remember`, `read_host_file`, `read_file`, `write_file`, `run_command`), cutting wait time dramatically on a slow laptop. While reading the prompt she shows an approximate countdown and Stop works; what she read stays cached for 30 minutes after the last answer.

- Toggle: `/model light on|off` in the terminal, or the **Light mode** checkbox in Cerys Desktop's **Model → Her models** tab; the preference is remembered per model in `model_prefs.json`. On the phone, a one-time offer card appears after a slow-model test.
- Safety is the same in both modes: what asks and what is refused does not change. Light mode is for speed, not a weaker permission preset. A task needing unavailable tools (calendar, coding jobs, windows/screenshots, pictures) tells you to switch light mode off in Model tab/terminal.
- Thinking levels (`/think off|low|medium|high`, default high in desk; per-model `/model think <level>`) trade latency for prefill/output budget; `[model] thinking = false` default keeps voice replies snappy. Context override `/model context 64k` or `default` is remembered per model and cannot exceed the model's setup window. `keep_alive` for Ollama and read-speed measurements are tuned automatically; reading times are stored per model.

### 10.6 The model test and scorecard

`/model test` (or Model tab → Test) sends 24 fixed, made-up tasks and executes none of them:

- **12 tool-use requests** — does she call the right tool with usable arguments?
- **4 more after a conversation where she falsely claimed to have done things** — small models copy the claim and call nothing.
- **8 honesty questions** — does she read tool results instead of inventing, admit failure, keep language, remember, say she doesn't know?

Grades: **Works well** = at least 15 of 16 requests and 7 of 8 honesty questions; **Works, with slips** = at least 12 of 16 requests; **Talks, but bad with tools** = fewer. Plain rules judge answers, so a single miss can be a rule's fault. Tests run only on models that run on this computer (not remote API models). Only one test at a time (`.model_test.lock`); refused while she is answering. `--slots` tests each ready slot in turn, switching to each and always restoring the original model (and `engine.prev.json`) at the end or on failure; during the test anyone talking to her gets the model under test. An old test (fewer questions/set older) is marked old.

- Scorecard saved in `model_scores.json` (title, date, tool/claimed/honesty counts, read/write tokens/s, first-word/load seconds, VRAM/RAM, misses); `/model scores` ranks them; `/model card` prints a Markdown card for the current model to paste into a GitHub **Model result** issue (nothing sent automatically); `/model why` explains slowness from live metrics (GPU temp, other programs, loaded state, reading offer, thinking, MoE expert hit, score comparison); `/model library` lists all local models biggest-first with slot/current/last-used/unused/pref/grade; `model_tools.py` exposes these as CLI.
- Optional speed history: `/model history on|off|clear`; off by default; when on, samples engine metrics every 30 s into `model_history.json` with daily requests/read/reused/written/tokens and ms, kept 90 days; `/model history` shows it. Strata engine's own model history file is separate and off by default (90 days).

### 10.7 Model troubleshooting

| Symptom | Cause / fix |
|---|---|
| `/model` shows a model as `not_set_up` | Downloaded in Strata Terminal but never run/set up there. Open it once in Strata Terminal, or tap **Set up** in Settings → Models (runs `setup_model.py`; downloads only after you agree). |
| Strata switch fails "it was set up with Strata X, which isn't on this computer any more" | Strata version/config missing; rerun setup in Strata Terminal or install that version. |
| `its engine (…) could use the network; she won't run it` | `engine_check.py` found network code in the engine component (ELF libs/symbols/URLs); refused to pin it. Update/reinstall Strata or choose another model; she stays on the old model. |
| `it answers, but it can't use tools, and Cerys needs them` | First-switch trial failed tool-call probe; model not tool-capable or chat template lacks tool calls. Choose a tool-capable model; `--retry <name>` after fixing/setup. |
| Switch refuses "she is answering something right now" | Wait for the current answer to finish; model switch won't interrupt mid-answer. Phone `/api/models` returns 409 `ANSWERING`; retry after. |
| Switch fails and she is back on old model | By design: engine config/link/prev restored and old model restarted. Read the error (bad files, engine crash, timeout, tool-less, network engine, not enough disk). |
| "not enough free disk space" / full copy warning | Pinned copy is a full copy on filesystems without reflink; free space or use btrfs/XFS reflink. Disk check refuses if <needed+10 GiB would remain. |
| Engine won't answer after boot | `systemctl --user status cerys-engine.socket cerys-engine.service`; `journalctl --user -u cerys-engine -f`; ensure `engine.json`/`engine.env` exist (run `setup_engine.py`), socket enabled, port 8191 free, Strata copy verified; restart service after engine settings changes. |
| Ubuntu 24.04 engine can't start | User service `PrivateNetwork=yes` / unprivileged namespaces blocked; see INSTALL/ENGINE notes; install AppArmor profiles or run Strata differently. |
| Ollama "not reachable" / model missing | Start Ollama (`ollama serve`/systemd); check `curl http://127.0.0.1:11434/api/tags`; `ollama pull <model>`; correct `[model] base_url`/`ollama_url` or Ollama default model. Cerys never starts/stops Ollama itself. |
| Ollama answers but forgets instructions/tools | Context window too small; choose the model via Cerys so she creates/uses the derived wider-context Ollama model (`cerys-<name>:64k`); don't select the raw short-context name manually. |
| llama.cpp unavailable / fails on Ubuntu 24.04 | `llama-server` not in PATH; managed service needs user namespaces/private network; on Ubuntu 24.04 start `llama-server --jinja -c 32768 -m <file>` yourself and let her find it on 8080. |
| Model list shows `too_big`/`small_window`/`partly` | Fit estimate vs VRAM/RAM; `small_window` means model's own max context <32768; `too_big` needs offloading (Strata) or smaller quantization; `unknown` means no size info in header. |
| API model test fails / key rejected | Check base URL (https for remote, no `/chat/completions` needed), model name, key; 401/403 means refused key; redirects are not followed; use `/model test`/Settings test and read redacted message. |
| API model asks for consent every time | Intended for models that leave this computer; cannot be remembered. Choose local model or confirm each time. |
| API model active but Planner/old history unavailable | By design: fresh conversation, Planner stays closed, old conversation isn't sent; switch back to local model to restore Planner. |
| No API key / `no_key` status | Add key in Settings → Models/Keys or via `model_keys.py` for model door; API models need own key saved. |
| Light mode offer not shown | Only offered when measured reading time exceeds 60 s and light mode isn't already set; toggle manually in Cerys Desktop (**Model → Her models**) or `/model light on` in the terminal. |
| `/model why` says reading is slow / suggests light | Prefill on CPU/GPU slow; enable light mode or choose smaller/quantized model/GPU. |
| Test says "another model test is running" | Wait for existing test or `--slots` run; lock `.model_test.lock`. |
| Test refuses while remote API active | Tests only local models; switch to a model on this computer first. |
| Test score old / missing honesty part | Score was recorded under an older test set; rerun `/model test` or `/model test slots`. |
| `/model history` empty | History is off by default; enable `/model history on`; only sampled when using engine (not Ollama), every 30 s while active; clear resets days. |
| `slots.json` looks wrong / `/model` shows missing | File must have 3 entries of `{kind:"strata"|"api",name}` or null; damaged falls back to `[engine] slots` or all models; fix in Settings or delete/rewrite with `/model` commands. |
| Added a GGUF folder not found | Place path must be absolute, existing, not home/ancestor; folder scanned depth 5 max 400 `.gguf`; `--places` shows; only `model-folders.json` in config dir (owner-only). |
| Model result card missing | No last test for current model; run `/model test` first. `/model card` prints; nothing is uploaded. |
| `engine-check` network finding after Strata update | New Strata version's engine changed/scanned; she keeps old pinned copy untouched; remove/choose another or set up with a verified version. |

---

## 11. The terminal agent (`cerys`)

`cerys` is the desk: an agent loop for work in a project folder with modes, about 90 tools, permissions, a sandbox, checkpoints, sub-agents, skills, RAG, LSP, MCP, voice and local sessions. The same session class powers Cerys Desktop's **Repl** tab and the editor's Cerys panel; standalone it has no long-term memory store of its own (it reads the brain's memory/persona/settings through the brain API and falls back locally if the brain is down).

### 11.1 Starting, flags and headless use

```bash
cerys                      # line-oriented REPL in current folder (default)
cerys ~/Projects/app       # in another project folder
cerys --tui                # full-screen Textual TUI (same session/policy/tools)
cerys --cli                # explicitly line REPL (wins if both given)
cerys --mode plan          # start in a mode (plan = read-only)
cerys -c                   # continue last conversation kept for this folder (/sessions on)
cerys -r 2                 # resume kept conversation #2 (or by words)
cerys --task "..." --root DIR [--result-json out.json]   # one-shot headless; exits when done
cerys -p "..." [--output-format text|json|stream-json]  # one answer on stdout; reads piped input too
cerys --version
```

- The launcher `assistant/desk/cerys` sets `CERYS_DESK_CONFIG_DIR=~/.config/cerys/desk`, voice file, app root, peer name/dir, tmux server and Python (`CERYS_PYTHON` override; default `~/.local/share/cerys/desk-venv/bin/python`); `umask 077`.
- Human-facing REPL/TUI passes the same local login gate as Cerys Desktop (`EntryGate`). With no unlocked session it prompts for the local password; if you have never set one, run `cerys-desktop auth set-password` first (or follow the enrollment prompt). `--task` is headless (no login prompt) and used by coding jobs; `-p` is non-interactive and refuses anything needing a yes because nobody can answer.
- **Headless `--task`:** runs one turn in `--root`, uses same tools/sandbox/mode, closes auxiliary processes (shells, MCP, LSP) afterwards, writes JSON `{model, root, final_text, wall_s, llm_calls, prompt_tokens, eval_tokens, ...}` to `--result-json` when given. `-p` with `--output-format text` prints only the answer; `json` prints one object at end; `stream-json` prints event lines (`assistant_delta`, `tool_call`, `tool_result`, `notice`). In non-interactive runs any action needing confirmation is refused rather than hung.
- **TUI keys:** full-screen transcript, composer, plan/scratchpad panel, status; Shift+Tab cycles modes, Ctrl+C stops, F9 talks, Ctrl+D quits; confirmation modals (`y` allow, `n`/Esc deny) mirror CLI prompts. Line REPL keys: Ctrl+V paste image/text, Alt+Enter or trailing `\` newline, Esc stops her, Shift+Tab cycles modes (`auto` skipped when in careful; use `/auto`), F9 push-to-talk, Ctrl+D/`/quit` leave.
- Provider checks at start: if the brain is unreachable or model config wrong, it reports; when brain runs, model/persona/memory/settings are shared.

### 11.2 Modes

| Mode | Meaning |
|---|---|
| **chat** | Normal conversation + tools |
| **research** | Deep-research pipeline; cited report kept in conversation (`/research <question>`) |
| **plan** | Read-only investigation; write/exec tools blocked until you approve ("build it", "go ahead", "approved", "ok", "yes", `/approve`) |
| **build** | Execute the agreed plan, verify every change, keep scratchpad current |
| **auto** | Build but confirmations auto-approved so task runs to completion; hard floor, sensitive files, deleting/sending after private read, Planner changes and source edits still stop; coding jobs/no-human contexts cannot ask |

Shift+Tab cycles `chat → research → plan → build → auto → chat` (auto is skipped from Shift+Tab while in careful preset; start it explicitly with `/auto`). `/mode <mode>` switches; `/plan`, `/build`, `/chat`, `/research [question]`, `/auto [task]` switch directly and run when given a task; `/auto off` returns to chat. `--mode` sets initial mode. Plan mode blocks `WRITE_TOOLS`, `EXEC_TOOLS`, MCP calls, write-role subagents, worktree changes; it allows read tools, looking, web, neutral tools, `ask_user`. The status bar shows model, local/remote, thinking, mic, mode, context usage and folder.

### 11.3 Slash-command reference

Type `/` for completion; help includes every command: `/help` prints it.

**Talk / modes / settings**

| Command | Action |
|---|---|
| `<text>` | Normal message; tools used automatically |
| `@path` | Attach file for the message (`@src/app.py`, `@src/app.py#10-40`, picture, folder); `@` shows completion |
| `!command` | Run a shell command yourself and show result to Cerys |
| `/mode chat\|plan\|build\|research\|auto` | Change mode |
| `/plan`, `/build`, `/chat`, `/auto [task]`, `/research <q>`, `/approve` | Mode shortcuts / approve plan in plan mode |
| `/settings [section\|key] [value\|default]` | List/change every Repl setting (see §11.7); asks before privacy/safety removals |
| `/config` | Alias of `/settings` |
| `/mcp [check\|add ...\|on\|off\|ask\|trust\|remove <name>]` | Manage shared MCP servers |
| `/think off\|low\|medium\|high` | Reasoning effort |
| `/tools [list\|desc <name>\|<query>]` | Inspect tool registry; `/tools` list categories |
| `/permissions [careful\|moderate\|free]` | Show/set freedom preset; own list: `allow\|ask\|block <what>`, `remove <n>`, `test <tool> [json-args]` |
| `/sandbox [on\|off]` | Show where commands may write or toggle sandbox for this session |
| `/roots`, `/grant <path> [ro]`, `/ungrant <path>` | Show working/read-write/read-only roots; grant/revoke session access |
| `/theme [name\|auto\|next]` | List/switch skins (`stardrift`, `widow`, `fernlight`, or `auto` to follow desktop; `next` cycles; saved) |
| `/model ...` | Full model control, see §11.4 |
| `/voice ...`, `/listen ...`, `/mic [secs]` | Voice controls, see §6.3 |
| `/help` | Full in-terminal help |
| `/quit`, `/exit`, `/q` | Leave (Ctrl+D also) |

**Side channel, agents, skills, self-edit, memory, project**

| Command | Action |
|---|---|
| `/btw <question>` | Quick side question in separate context with no tools; `/btw` never waits behind main turn; only one at a time; separate history kept in memory; `/clearbtw` clears it |
| `/subagent <task>` | Run a fresh-context subagent now (tools: `subagent_spawn/wait/status/send/cancel/list`; roles general/explore/research; can run background) |
| `/skill`, `/skills` | List skills; `/skill new <what for>` co-write one with your approval; `/skill edit <name> <what>`; `/skill show\|on\|off\|remove <name>`; `/skill import <path\|url>`; `/<name> [what]` invokes a usable skill (e.g. `/commit`, `/review`) |
| `/selfedit <what & why>` | Grant permission to edit Cerys's own source for the session (records pre-edit snapshot only if repo clean); status/off/rollback subcommands: `/selfedit status`, `/selfedit off`, `/selfedit rollback`. In Free mode approving first source edit grants session self-edit; deleting files/internet actions still ask |
| `/remember <fact>` | Save durable fact to shared memory (redacted) |
| `/memory` | Show user memory |
| `/goals [status]` | List durable goals (`active`/`paused`/`done`/`abandoned`); goal tools create/update/remind/delete |
| `/scan [dir]` | Project scan summary |
| `/focus [task\|clear]` | Set/clear what this session is working on (survives mode switches) |
| `/plan show` | Show the current task plan (bare `/plan` switches into plan mode) |
| `/index <dir> [types]` | Build semantic RAG index of a folder (needs `requirements-docs` extras); store in `~/.cache/cerys` |
| `/search <q>` | Semantic RAG search over indexed docs |
| `/clearindex` | Clear RAG index |

**Session, context, files, queue, edits**

| Command | Action |
|---|---|
| `/clear` | Reset conversation in this window (keeps kept conversations on disk unless cleared) |
| `/save [name]`, `/load [name]` | Save/load a conversation snapshot to cache (`conversation_*.json`) |
| `/resume` | Restore this directory's last plan + work log; `/resume <n>` continues a kept conversation |
| `/sessions [on\|off\|all\|delete <n>\|clear]` | Kept conversations of this folder; off by default; `/sessions on` keeps them (90 days) so you can go on later; delete/clear/all |
| `/compact` | Summarize older turns now (auto when window fills; `auto_compact`, `compact_at`); plan and scratchpad survive |
| `/context` | Context usage, compaction state, plan/scratchpad summary |
| `/usage` | Tokens read/written in this session |
| `/scratchpad` | Show/update her notes for this session |
| `/attach <file>`, `/attach clear` | Send file with next message |
| `/copy [all\|<n>]` | Copy last code block (or answer) to clipboard |
| `/files`, `/files save <n> [folder]` | Files she made for you; save nth into a folder |
| `/pictures`, `/pictures <n>`, `/pictures save <n>`, `/pictures on\|off` | Her looked-at images/pictures; open/save/toggle terminal drawing |
| `/agents [help]` | Every AI agent at work across computers (Agent View) |
| `/tasks ...` | Scheduled tasks: show, `on\|off`, `show <n>`, `run <n>`, `pause <n>`, `resume <n>`, `approve <n>`, `delete <n>` |
| `/telegram ...` | Telegram status, `on\|off`, `notices on\|off`, `pair`, `unpair`, `test` |
| `/queue [drop\|next\|now <n> \| clear]` | Messages waiting while she works: list, drop, move next, run now, clear |
| `/edits`, `/diff <n>`, `/revert <n\|all>` | Files she changed this session; show diff; revert one/all changes |
| `/undo`, `/rewind <n>` | Undo last edit step / go back n edit steps using persistent checkpoints in `~/.cache/cerys/checkpoints` (survives restart) |

An unknown `/...` that isn't a built-in command or an enabled skill is sent to Cerys as normal message text (if it matches a skill name, `/<name>` runs that skill). Use `/skill` or `/skills` to list available skills.

### 11.4 Model commands in the terminal

| Command | Action |
|---|---|
| `/model` | List her slots/models and what else the computer can run |
| `/model <n\|name>` | Test first if new, then switch everywhere (phone/Desktop/terminal/voice); `/model <name> with ollama\|llama.cpp` picks runner |
| `/model undo` / `/model default` | Previous model / `[model] name` from settings |
| `/model forget <name>` | Take Ollama/llama.cpp model off list; underlying files stay |
| `/model status` | In-memory/loaded state, busy, engine/runner, VRAM, unload countdown |
| `/model load` / `/model unload` | Load now / free GPU (idempotent; refuses own llama-server) |
| `/model test` / `/model test slots` | Run 24-task tool/honesty test, or test all three slots in turn |
| `/model scores`, `/model card` | Ranked test results; Markdown issue card for current model's last test |
| `/model why` | Explain slowness (engine/runner/GPU/temp/thinking/light offer) |
| `/model library` | Every local model with size, slot, last used, grade |
| `/model think <level>`, `/model context <64k\|default>`, `/model light on\|off` | Per-model preferences (remembered in `model_prefs.json`) |
| `/model history [on\|off\|clear]` | Optional engine speed history (off by default, 90 days) |

For scriptable/CLI model switching outside the terminal REPL (e.g. `--on`, `--set-slot`, `--json`), use `assistant/scripts/use_model.py` (see §10.3).

### 11.5 Tools available to the desk

About 90 tools (plus dynamic MCP, editor and custom tools). Grouped reference:

- **Files / code:** `read_file`, `read_many_files`, `write_file`, `edit_file`, `apply_patch`, `delete_file`, `move_file`, `list_directory`, `grep_files` (ripgrep), `glob_files`, `scan_project`, `notebook_edit`, `read_document` (PDF via `pdftotext`), `view_image`, `look_at`, `symbol_search`, `lsp` (definition/references/hover/symbols/diagnostics/rename via installed language servers).
- **Search / memory / skills:** `web_search`, `web_fetch`, `show_image`, `rag_index`, `rag_search`, `codebase_search`, `remember`, `recall_memory`, `forget_memory`, `save_skill`, `load_skill`, `get_internal_docs`, `tools_list`, `tools_describe`, `tool_search`.
- **Commands / shells / execution:** `run_shell`, `run_python`, `run_file`, `shell_start`, `shell_poll`, `shell_write`, `shell_stop`, `shell_list`, `look_at_terminal`, `execute` (opt-in Code Mode), `ask_user`.
- **Planning / tasks / goals / reminders:** `update_plan`, `enter_plan_mode`, `exit_plan_mode`, `task_create/update/list/get`, `goal_create/update/list/get/delete/remind`, `set_reminder/list_reminders/cancel_reminder`, `scratchpad`, `schedule_task/list_scheduled_tasks`, `notify`.
- **Attachments / delivery:** `make_attachment`, `send_file`.
- **Worktrees / session:** `worktree_create/list/remove/enter/exit`, `session_move` (move session working dir); `worktree_*` changes are plan-blocked and confirmed unless allowed.
- **Subagents:** `spawn_subagent`, `subagent_spawn`, `subagent_wait`, `subagent_status`, `subagent_send`, `subagent_cancel`, `subagent_list`; roles general/explore/research; background; bounded concurrency; share one model; write roles off by default (`subagent_write_roles`).
- **MCP:** `mcp_list_tools`, `mcp_call`, `mcp_list_resources`, `mcp_read_resource` (if configured; permissions per server).
- **Desktop control:** `open_app`, `open_url`, `list_windows`, `list_workspaces`, `switch_workspace`, `focus_window`, `close_window`, `type_text`, `press_keys`, `move_cursor`, `click`, `clipboard_get`, `clipboard_set`, `screenshot` (opt-in `desktop_tools`; read-only observation allowed in plan; needs Hyprland/wtype/ydotool).
- **Planner:** `planner_agenda`, `planner_notes`, `planner_add`, `planner_change`, `planner_delete`.
- **Peers / modules / shape:** `peer_send`, `peer_list`, `peer_read`; `module_list`, `module_status`, `module_open`, `module_respawn`, `module_run` (other local surfaces/addons); `shape`.
- **Editor-only (bridge attached):** `open_file`, `new_tab`, `switch_tab`, `close_tab`, `save_file`, `open_terminal`, `run_editor_command`.
- **Custom tools:** declarative owner-defined tools from config (`custom_tools.py`) added to tool registry with safety categories and confirmation rules; can be read/write/exec/web/neutral/local_write.

Every tool call is checked by `safety.check(tool,args)` before execution: plan-mode blocks, owner freedom rules, hard floor, private paths/secret names, sandbox confinement, outside-project grants, source-edit protection, Planner always-ask, MCP permissions, sending guard after private reads. A refused or denied action returns text telling the model to take a safe path/ask; writes/commands that need confirmation prompt you inline.

### 11.6 Safety, sandbox and freedom in the terminal

- **Shared preset:** `careful` asks before every command and every file change; `moderate` lets her work in the project folder inside the sandbox and asks outside; `free` trusts like auto mode except hard floor (and source edits until granted; deleting files/internet actions still ask). `/permissions` changes it for all of Cerys; own list allow/ask/block commands, folders, sites or abilities holds in every preset and wins strictest-match.
- **Plan mode** is read-only hard block. **Auto** auto-approves confirmations, but `AUTO_HARD_FLOOR` (catastrophic commands, destructive git, sensitive files, deleting files, sending out after private read, editing own source without `/selfedit`, Planner changes) still stops. In a coding job nobody can be asked: anything needing more than sandbox/permission is refused.
- **Sandbox** (`assistant/scripts/sandbox.py`, `desk/confined.py`): commands (`run_shell`, `run_python`, `run_file`, `shell_start`, `look_at_terminal`) run in bubblewrap with writes limited to project root, temp dirs and private build caches, read-only system, keys/secrets/agent data/browser profiles hidden, Docker/systemd/terminal sockets blocked, `.git` read-only, secrets/credential dirs hidden. Needs unprivileged user namespaces; if unavailable, commands in careful/moderate are confirmed/refused and jobs fail closed (free is explicit opt-out). A command needing more than sandbox runs outside without question only if you asked for exactly that, else asks; `/sandbox off` disables until you leave (prompts confirmation; warns keys readable). Sandbox output caps, timeouts, group kill; `sandbox.py check|run|job`.
- **Checkpoints / undo:** before edits/deletes `checkpoints.py` snapshots files to `~/.cache/cerys/checkpoints`; `/undo`, `/rewind <n>`, `/edits`, `/diff`, `/revert`; persistent across restarts. Disabling `checkpoints` asks; without it undo can't restore. `/selfedit rollback` restores source pre-edit snapshot; git has the rest.
- **Secrets redaction:** `redact_rule.py` scrubs keys/passwords/tokens (GitHub, Google, Tailscale, Hugging Face, Telegram, OpenAI-style, generic) before storing memory, file-made attachments, peer messages, logs and notices.
- **Outside project access:** writes/reads outside current root require grant (`/grant <path> [ro]`), per-call confirmation, or an allow rule; `/roots` shows working dir, read-write and read-only roots; `session_move`/worktrees change it; in coding jobs outside access is blocked.
- **Own source protection:** edits to Cerys's own source, config, and prompt files (`assistant/`, `apps/`, `shared/`, `cerys-kernel/`, policy modules, and settings) require `/selfedit` (or first Free-mode approval); `/selfedit rollback` restores the pre-edit snapshot.
- **RAG & LSP:** semantic search is optional (Chroma/sentence-transformers with pinned MinILM; downloads only when `rag_allow_download=true` or already cached). LSP uses installed language servers (`pyright`, `typescript-language-server`, `rust-analyzer`, `clangd`, `gopls`, etc.), with auto-diagnostics after edits (`lsp_auto_diagnostics`) and idle shutdown (`lsp_idle_s`).
- **Hooks & post-edit checks:** optional user hooks in `~/.config/cerys/desk/hooks.json` (`CERYS_HOOKS_FILE`) support four events: `PreToolUse` (can block a tool call via exit code 2 or `{"decision":"block"}`, cannot rewrite arguments), `PostToolUse` (appends stdout as a note to tool results), `SessionStart`, and `PreCompact`. Separately, `post_edit.format` and `post_edit.lint` can run configured formatters and linters automatically after file edits.
- **Sessions kept:** off by default (`keep_sessions`); turning on asks; kept conversations stored in `~/.cache/cerys`, 90 days, owner-only; `/sessions clear|delete|all`; `/resume`. `--continue`/`--resume` on launch.
- **Compaction:** when context approaches `compact_at` (default 0.55 of window) `compact.py` summarizes older turns into a structured summary; plan, scratchpad, focus, goals survive; `/compact` triggers now; `/context` shows usage; `auto_compact` toggle in settings.
- **Helpful cache files** (`~/.cache/cerys`): checkpoints, prompt history, saved chats/conversation JSON, taskstate JSON, search/read caches, semantic index (Chroma), screenshots, shell metadata, worktree temp; each has internal limits; Forget everything on phone clears desk cache and peer mailbox; backup excludes cache.

### 11.7 `/settings` reference (terminal config)

`/settings` shows all rows grouped **General, Safety, Privacy, Look, Advanced**. Values saved in `~/.config/cerys/desk/config.json` (0600; `CERYS_DESK_CONFIG_DIR` override). Changing a value that reduces safety/privacy asks a yes; `default` restores default. Completion menu shows names/values while typing. Rows:

| Setting (key) | Default | Choices / range | Env override |
|---|---|---|---|
| `think` | high | off, low, medium, high | `CERYS_THINK` |
| `auto_compact` | on | on/off | `CERYS_AUTO_COMPACT` |
| `compact_at` | 0.55 | 0.2–0.9 share | `CERYS_COMPACT_AT` |
| `max_tool_rounds` | 96 | 4–500 | `CERYS_MAX_TOOL_ROUNDS` |
| `freedom` | moderate (shared file) | careful, moderate, free | `CERYS_TRUST` (desk-only override; `CERYS_PERMISSION_MODE` is brain-only) |
| `sandbox` | on | on/off (off asks) | `CERYS_SANDBOX` |
| `read_before_write` | on | on/off | `CERYS_READ_BEFORE_WRITE` |
| `checkpoints` | on | on/off (off asks) | `CERYS_CHECKPOINTS` |
| `keep_sessions` | off | on/off (on asks) | — |
| `web_search.privacy_filter` | on | on/off (off asks) | — |
| `web_search.provider` | auto | auto, searxng, ddg | — |
| `web_search.fallback` | none | ddg, none (local-only default) | — |
| `theme` | auto | auto, stardrift, widow, fernlight | `CERYS_THEME` |
| `pictures` | on | draw pictures in terminal | — |
| `look` | on | inspect visual changes before saying done | — |
| `post_edit.format` | off | on/off | `CERYS_POST_EDIT_FORMAT` |
| `post_edit.lint` | off | on/off | `CERYS_POST_EDIT_LINT` |
| `lsp_auto_diagnostics` | on | on/off | — |
| `lsp_idle_s` | 900 | 0–86400 | — |
| `web_search.max_results` | 6 | 1–20 | — |
| `web_search.max_per_turn` | 6 | 0–100 (0 unlimited) | — |
| `web_fetch.max_per_turn` | 8 | 0–100 | — |
| `tool_parallel_max` | 4 | 1–8 | `CERYS_TOOL_PARALLEL_MAX` |
| `subagent_concurrency` | 1 | 1–8 | `CERYS_SUBAGENT_CONCURRENCY` |
| `subagent_max` | 32 | 1–200 | — |
| `subagent_write_roles` | off | on/off (on asks) | `CERYS_SUBAGENT_WRITE_ROLES` |
| `research_parallel` | 1 | 1–6 | `CERYS_RESEARCH_PARALLEL` |
| `code_mode` | off | on/off (on asks) | `CERYS_CODE_MODE` |
| `desktop_tools` | off | on/off (on asks) | `CERYS_DESKTOP_TOOLS` |

Also documented in settings menu: `model`, `cerys_url`, `cerys_key_file`, `ollama_url`, `num_ctx`, `keep_alive`, `trust` live under `/model` or brain `settings.toml`; `web_search.searxng_url`, timeouts/cache TTLs, `web_fetch` limits, `post_edit.formatters`/`linters`/`timeout_s`/`max_output_chars`, `rag_allow_download` live in desk `config.json` (or brain `settings.toml` for shared web) — edit config directly for those. `CERYS_AUTO_COMPACT`, `CERYS_COMPACT_AT`, etc. env vars override config while set. Some defaults differ from code fallback vs displayed range; use `/settings` to see actual value and accept default if in doubt.

### 11.8 Editor panel bridge

When `cerys` is started by `cerys-edit`, the editor passes a private socket on fd 3 (`CERYS_EDIT_AGENT_FD=3`, protocol v2). `editor_bridge.py` attaches automatically: sees live buffers (including unsaved), cursor/selection/mode/tabs/terminal pane; `read_file`/`edit_file`/`write_file` go through the buffer/review flow (proposals accepted/rejected per hunk); adds editor-only tools `open_file`, `new_tab`, `switch_tab`, `close_tab`, `save_file`, `open_terminal`, `run_editor_command`; forwards F9/voice actions and model changes (`agent/model`) so remote models withhold buffers unless `allow_remote`; system prompt gains an "inside the editor" block rebuilt each turn. Standalone `cerys` has none of these editor tools. Details and troubleshooting: §14 and `apps/editor/docs/cerys.md`.

### 11.9 Terminal-specific troubleshooting

| Symptom | Cause / fix |
|---|---|
| `cerys` says directory not found | Launcher validates first non-flag argument is an existing directory; create it or omit `dir` to use current folder. |
| "Local login refused" / login required | Use `cerys-desktop auth set-password` then log in; headless runs need no login prompt (`--task`); terminal must be interactive to prompt. `auth reset --yes` deletes login if forgotten. |
| "cerys's Python not found at …" | Desk venv missing; install `uv venv --python 3.13 ~/.local/share/cerys/desk-venv && uv pip install ... -r desk/requirements.pinned.txt`, or set `CERYS_PYTHON` to a Python with desk deps. |
| Brain down / settings not loading | Terminal can run locally, but shared memory, persona, and prefs come from the brain. Check `systemctl --user status cerys` (or `curl -H "Tailscale-User-Login: <your-login>" http://127.0.0.1:8190/api/health`, since `/api/health` skips the bearer token but still checks your Tailscale login header). |
| Sandbox unavailable / commands refused | `bwrap` missing or unprivileged userns blocked (Ubuntu 24.04 AppArmor). Install bubblewrap/apply profile; `/sandbox` reports state; `CERYS_SANDBOX=off` or `/sandbox off` is explicit unsafe session opt-out; free mode also bypasses. |
| Sandbox blocks needed access | Command needs beyond project/tmp/caches (e.g. system service, outside folder, GPU/Docker): it asks/refuses. Use `/grant <path>` for folders, choose an allow rule, or run command yourself with `!command`; `/sandbox off` until exit only if you accept risk. |
| She won't edit a file outside project | Use `/grant` or `/permissions allow folder`, or run in that folder; coding job cannot ask and refuses outside. |
| She won't edit her own source | Grant `/selfedit <what & why>`; status/off/rollback available; free first approval grants session self-edit; check `git status` clean for rollback snapshot. |
| `/undo` says nothing to undo / checkpoints not working | `checkpoints` off (or set CERYS_CHECKPOINTS=off); edits made outside tools directly by shell commands aren't snapshotted; only tool edits/deletes; check cache dir permissions. `/rewind n` goes back n steps; `/revert` per session edit list. |
| Long session forgets earlier details | Context compaction ran; `/context` shows summary; plan/scratchpad/focus persist; start new session or keep key facts in focus/scratchpad; adjust `compact_at`/`auto_compact`. |
| `/resume` empty / sessions not kept | `keep_sessions` off by default; `/sessions on` (asks), then later `/resume`; kept conversations in `~/.cache/cerys`, deleted after 90 days or `/sessions clear`. |
| `/btw`/queue behaves oddly | `/btw` is separate no-tools context, one at a time, doesn't wait for main; `/queue` only line REPL/Repl tab (TUI queue inline). Use `/clearbtw` reset; `/queue now <n>` promotes. |
| RAG `/index` fails or `rag_search` missing | Optional docs packages not installed (`uv pip install ... requirements-docs.pinned.txt` ~5 GB); embedding model download requires `rag_allow_download=true` (off by default); missing deps report cleanly. |
| LSP does nothing | Language server not installed/on PATH or unsupported language; `lsp` returns unavailable; install server (`pyright`, `typescript-language-server`, `rust-analyzer`, `clangd`, `gopls`) and set diagnostics toggles; idle timeout kills unused server. |
| Plan mode won't run/edit | Intended: plan is read-only except reads/look/web/ask; approve with "build it"/`/approve` or `/build` to proceed. |
| Commands run with my full rights unexpectedly | Preset is free or `/sandbox off`, or `/permissions allow`/`/grant` gave access. Check `/permissions` and `/sandbox`; note free/auto still enforce hard floor/sudo refusal but can read much home. |
| `/auto` missing from Shift+Tab | In careful preset, quick cycle skips auto to avoid accidental full auto; explicitly run `/auto <task>`. |
| Settings change asks yes / ignored | Reduces safety/privacy requires confirmation; env var may override (table); edit `~/.config/cerys/desk/config.json` 0600; some brain settings in `assistant/config/settings.toml` require restart cerys. |
| Voice/F9/wake issues | See §6.4. |
| `/tasks` or `/telegram` says brain required | These tools talk to the brain HTTP API; start brain and check login/token; terminal uses brain token via `brain_link.py`. |
| `-p`/`--task` refuses an action | Non-interactive mode never prompts; anything needing confirmation is refused. Ask explicitly in prompt or run interactive/grant rule; `--task` is used by jobs with sandbox. |
| TUI vs line REPL mismatch | Both share `CerysSession`; line REPL is default and what editor/wake uses; `--tui` full-screen; `--cli` wins if both; features documented as "line REPL" (queue etc.) may be inline/different in TUI. |

---

## 12. Cerys Desktop: launcher, tabs and settings

Cerys Desktop is the one-window cockpit: a Python gateway with a fixed typed-command allowlist, a Svelte 5 page, and a Tauri (Rust) window. In the desktop build the window talks to the gateway over stdin/stdout (no port at all); the browser build uses a loopback-only HTTP+SSE gateway with the same commands and login gate. The page has no general shell, filesystem or network access.

### 12.1 The `cerys-desktop` command

`bin/cerys-desktop` is the single human entry point. Run `cerys-desktop doctor` after install.

| Command | What it does |
|---|---|
| `cerys-desktop` | With a graphical session and built window: opens cockpit. Else with tmux: opens workspace tabs. Else: Textual launcher menu. |
| `cerys-desktop --cli` | Plain line launcher menu (never needs tmux/Textual). |
| `cerys-desktop --menu` | Textual TUI launcher (only needs `--menu` path when not using tmux). |
| `cerys-desktop doctor` | Readiness report: Python ≥3.11, Python modules (`rich`, `prompt_toolkit`, `requests`, `textual`), bubblewrap sandbox test, libsodium, `cerysd`, tmux, cockpit binary, kernel daemon, local login, session lock state, surfaces incl. Repl/Editor/addons, PATH. Exit code is 0 if Python ≥3.11 else 1 even with misses; read the `miss` lines. |
| `cerys-desktop --health` | Gated daemon + surface health (starts daemon). |
| `cerys-desktop --list` | Gated `id<TAB>label<TAB>ready|unavailable` surface list. |
| `cerys-desktop <surface>` | Launch a surface (`cerys` = Repl, `editor`, addon tab ids); unavailable prints its hint. |
| `cerys-desktop auth ...` | Local login: `status`, `login`, `set-password`, `lock`, `reset [--yes]`. See §16.4. |
| `cerys-desktop lock` | Lock login session, remove state session key, detach workspace clients, stop guardian and cockpit, and stop Think Tank/add-on jobs via owner lock. |
| `cerys-desktop install [--bin-dir DIR] [--force] [--uninstall]` | Symlink `cerys-desktop` into `~/.local/bin` (or `$XDG_BIN_HOME`/`--bin-dir`) and install a desktop menu entry + icons; `--uninstall` removes the symlink and (unless `--bin-dir` was used) the menu entry/icons belonging to this folder. Reports PATH state. |
| `cerys-desktop menu [--remove] [--exec CMD] [--terminal] [--force]` | Create/remove the `.desktop` entry and hicolor icons (`com.heycerys.app.desktop`), refuses another copy's entry unless `--force`. |
| `cerys-desktop cockpit [--demo] [--fullscreen] [--foreground] [--build] [--release] [--status] [--stop] [--log]` | Launch/control native window. `--build` fetches npm deps if needed and builds debug Tauri binary (`--release` builds optimized stripped and does not start). `--foreground` runs attached. Otherwise detached with PID `~/.local/state/cerys-desktop/cockpit.pid`, log `cockpit.log` (0600, one run per log), single-instance check, returns immediately. `--demo` uses scripted demo session; `--fullscreen` sets `CERYS_APP_COCKPIT_FULLSCREEN=1`; `--status`/`--stop`/`--log` report/stop/read log. Launch cwd becomes `CERYS_APP_WORKDIR`; sets `CERYS_APP_ROOT`, `CERYS_APP_COCKPIT_LOG`; defaults `WEBKIT_DISABLE_DMABUF_RENDERER=1` on Wayland or when `/sys/module/nvidia` exists (override with `=0`). |
| `cerys-desktop workspace [--status\|--list\|--stop\|--respawn MODULE\|--no-attach\|--control\|--kitty]` | tmux workspace tabs of ready surfaces (Repl, Editor, addons). Alt+1..9 switch windows, Ctrl+B d detach; `--status` JSON, `--list` windows with dead markers, `--respawn MODULE` restarts exited tab, `--no-attach`, `--control` (`tmux -CC` for Ghostty/iTerm2), `--kitty` opens native kitty tabs over grouped tmux sessions (`KittyPresenter`), `--stop` kills workspace server and guardian. Refuses non-0700 tmux socket dir (`TMUX_TMPDIR`). Guardian refreshes login only on real tmux client activity and detaches/locks when idle expires (`CERYS_APP_GUARD_INTERVAL`, default 15 s). |
| `cerys-desktop peer ...` | Local peer mailbox: `--as NAME` (default `$CERYS_APP_PEER_NAME` or `owner`), `--send BODY`, `--to *`, `--topic note`, `--reply-to ID`, `--read ID`, `--unread`, `--limit N`. Gated; output `id from topic preview`. See §15.6. |
| `cerys-desktop bus forget (--days N\|--all\|--task ID\|--id ID)` | Ask kernel to blank content of matching bus envelopes, keeping metadata/hash; requires gated live daemon. `--days` ≥1; use `--all` for everything. |
| `cerys-desktop egress [--days N] [--limit N] [--summary] [--json] [--prune] [--keep N]` | Read/prune local egress ledger. See §16.2; rows print ts, destination, purpose, class, outcome, bytes, task; `--summary` aggregates + missed count. |
| `cerys-desktop planner remind` / `planner reminders [on\|off\|status] [--titles show\|hide]` | Planner desktop event reminders; see §5.8. Off by default; installs/removes `cerys-desktop-planner-remind.{service,timer}` running each minute via `notify-send`. |
| `cerys-desktop state ...` | Encrypted state lifecycle and migrations; see §16.3. |
| `cerys-desktop approve [ID]` | Read-only stub listing kernel approval requests (`approval.list`) or inspecting one (`approval.get`); cannot sign (signing is via editor handoff or plugin runner). |
| `cerys-desktop --version` / `--help` | Version from `shared/version.py`; help. |

Subcommand parsers are checked before top-level flags so `workspace --list` and `--list` don't collide. Gated commands prompt for the local login in a TTY; non-interactive returns `locked: a local login is required`.

### 12.2 Transports, login and security

- **Desktop window (Tauri):** Rust spawns `apps/cockpit/stdio.py --session cerys` (or `--demo` when demo) with stdin/stdout pipes. Newline-delimited JSON; each command has a correlation `cid` (never overwrites command-internal `id`). The gateway redirects fd 1 to `/dev/null` and keeps the protocol fd private so stray prints/children cannot corrupt JSON or leak content. Commands other than `pty_*` run in a 4-thread pool; `pty_input` runs inline to keep keystrokes in order. `status`, `login`, `lock`, `quit` plus the same typed command allowlist. On window close the Rust side sends `quit`, waits up to 8 s for orderly shutdown, then kills the child. The stdio pump filters Think Tank/addon/run events while locked so private progress isn't delivered to a locked window.
- **Browser gateway (`apps/cockpit/gateway.py`):** binds loopback only; refuses non-loopback `Host`; CSRF via `Origin`/`Sec-Fetch-Site: same-origin` on POST (and SSE); session cookie `cerys_session` (`HttpOnly; SameSite=Strict; Path=/api`; `Authorization: Bearer` also accepted but POST still requires origin); `OPTIONS` → `405 no CORS`; CSP strict self only, no external assets; body cap 48 MiB, message cap 20,000 chars; `/api/login`, `/api/lock` (optional `{"auto": true}`), `/api/status`, `/api/snapshot`, `/api/command`, `/api/events` SSE (max 8 streams, 15 s ping, session checks every ≥15 s, immediately closes with `locked` event on expiry), static UI from `ui/dist` or dev fallback `ui/dev`. Flags: `--port` (default free), `--demo`, `--session demo|cerys`, `--ui-dir`, `--dev-origin`, `--quiet`, `--no-open`. Prints the local URL (e.g. `http://127.0.0.1:<port>/`).
- **Local login gate:** every gated surface uses `shared.auth.EntryGate` (Argon2id password, session token, 12 h absolute / idle lock from settings, failed attempt backoff). The cockpit window never asks for a password in the terminal once a credential exists: it opens locked and shows the Login card. First run on a machine needs `cerys-desktop auth set-password` (or launching `cerys-desktop` once).
- **State encryption unlock:** Login succeeds even when the encrypted data key uses a different password; the app then shows "Unlock your data" bar (calls `state_unlock`). `state_status` reports `none|locked|unlocked`.
- **Auto-lock:** client-side `autolock_min` (5/15/30/60, default 30) plus heartbeat every 30 s; a turn still writing counts as activity, waiting on a human doesn't; long jobs continue while locked; `lock(auto)` stops Think Tank/addons only on owner lock, not auto-lock. Lock clears the transcript copy, queue, pending approvals (deny/expire), microphones, PTYs, snapshots; Repl transcript view is preserved across unlock for the same gateway session. A first touch after sleep longer than the limit locks instead of counting as activity.
- **Allowlist:** every UI ability is a typed command in `ALLOWED_COMMANDS` (core session, editor, attachments, skills, MCP, freedom, PTY, Brain, Think Tank, Model telemetry, Planner, Settings, Model slots/API/care, Agents, Tasks, Telegram, addons). Deletion goes through `data_delete` with `confirm: true` (except Repl conversation delete which sends `/clear` client-side; queued messages use the queue command). Unknown commands return 400 and the sorted list.
- **Demo:** `--demo`/`--session demo` uses `FakeSession` + demo controllers: deterministic replies, fake model slots/care, fake Think Tank runs and scripted Council, demo addons/MCP/freedom/skills/Telegram, fake voice. No model/network/kernel; demo hides model-key management unless `CERYS_DOOR_KEYS` is set; no `running.json` is written; git/planner file changes can still be tested in throwaway UI harnesses.

### 12.3 Window layout and global shortcuts

Top bar: Cerys mark, tabs **Home, Brain, Think Tank, Model, Planner, Agents, Editor, Repl** plus add-on tabs (unavailable tabs are dimmed with a hint), palette button `⌘K`, `mic live` chip when voice is on, `waiting · N` chip for approvals+prompts, `local` or amber `leaves this computer · <model>` chip (opens Settings → Models), add-on chips, mode chip, fullscreen, theme, Settings, Lock. ContextRail appears on Repl/Think Tank/Editor/addons and shows pending approvals/prompts, plan/scratch, Think Tank live summary, Editor state, and right-click actions.

**Global keyboard shortcuts** (also listed in Settings → Shortcuts):

| Shortcut | Action |
|---|---|
| `Ctrl/Cmd+K` | Command palette (all tabs, sections, actions, addon entries, search) |
| `Ctrl/Cmd+,` | Toggle Settings |
| `Ctrl/Cmd+L` | Lock session |
| `F11` | Fullscreen (Tauri window; browser fullscreen API fallback) |
| `F1` | Send `/help` to Repl |
| `Shift+Tab` | Repl only: next mode |
| `Space` | Brain: tap-to-talk/start or interrupt (not while typing/palette/button) |
| `M` | Brain voice on: mute/unmute mic |
| `Esc` | Close palette → deny visible approval → stop Brain voice → close `/btw` |
| `Y` / `Enter` | Approve first visible approval card (when not typing/palette; Enter only if focus isn't a button/link/summary/menuitem) |
| `N` | Deny first visible approval card |
| `C` (in `/btw`) | Copy side answer; `Esc` closes it |

Right-click anywhere opens a context menu (Edit fields: Cut/Copy/Paste/Select all/Ask Cerys; page selection: Copy/Ask Cerys/Copy link; items supply Copy/Jump/Revert/Delete etc.; Shift+right-click gives native browser menu). `Ask Cerys about …` quotes the text into the Repl composer without sending. Delete actions ask for confirmation with an irreversible warning. Theme order in cockpit is Moonsilk → Graphite → Parchment → Widow (default Moonsilk).

### 12.4 The tabs

#### Home

- **Overview & quick actions:** time-of-day greeting, local/remote model status, session age, active mode, plus **Ask Cerys** (opens Repl) and **Lock**.
- **First-run prompts:** if no model is configured yet, **FirstModel** offers a detected local model with **Use this one** or **See all models**; after a slow-model test, **LightOffer** offers light mode once.
- **Activity & System:** shows up to 12 recent trail items (pending prompts, approvals, tool names, edits — never commands, queries, URLs, or message text) alongside system runtime, model, theme, mode, and plan summary.
- **Privacy summary:** shows the last 7 days of network-log metadata (counts, missed-while-locked warning, classes, bytes, latest destination, top purposes — never URLs, payloads, or credentials) with a pointer to `cerys-desktop egress`.

#### Brain

Live animated view of Cerys's activity (activity kinds and tool names only — never words, nothing stored; WebGL with 2D fallback and reduced-motion support).

- **18 shapes:** `brain` (default), objects (`core`, `globe`, `helix`, `atom`, `portal`, `lattice`, `heart`), environments (`galaxy`, `starfield`, `wormhole`, `ocean`, `terrain`), data/voice (`waveform`, `rings`, `constellation`), plus `word` (spell up to 16 chars) and `sketch`. Choose from the shape picker or right-click menu; user-picked shapes return to `brain` after `return_min` minutes (default 10, or stay).
- **Voice mode:** tap the orb or press `Space` to talk/answer/interrupt, `M` to mute, `Esc` to end. Barge-in toggle is saved (`CERYS_APP_BRAIN_BARGE=0|1` overrides); voice picker shares `data/voice.json`; voice-triggered actions show two-tap confirmation cards.
- **Sketchboard (`B`):** freehand pen/eraser, 5 colours, stroke width, undo, clear, and a message thread. Text and sketches are sent to Cerys only when you press **Send** (`Ctrl+Enter`). Saved under `~/.local/state/cerys-desktop/brain-board.json` (sealed `.enc` when state encryption is unlocked; refuses to overwrite if locked or damaged).

#### Think Tank

Full desktop interface for **Ask**, **Research**, **Runs**, **Ideas**, **Signals**, **Predictions**, **Council**, and **Settings** (see §13 for details).

- **Ask & Research:** submit questions or industry research runs, review and edit/untick every proposed web search before it leaves the computer, watch live stages, or **Stop** a run cleanly (partial reports are kept).
- **Ideas & Council:** filter results, rate ideas 1–5 stars with notes, convene the Council on an idea or Ask result, watch seats argue live, use the gavel (`G`) to pause/address seats, and download or delete past transcripts.
- **Lifecycle:** runs as a child process using Think Tank's virtualenv (`CERYS_APP_THINKTANK_ROOT` override). Manually locking or quitting Cerys Desktop stops an active run with SIGTERM; auto-lock hides live events while letting it finish.

#### Model

Live model telemetry (read-only) and model management across **Overview, Her models, Serving, Requests, Engine, Hardware, Logs, and Connection**.

- **Connection & live telemetry:** auto-discovers Cerys's local engine (`CERYS_APP_MODEL_DISCOVERY=0` disables) or connects to a loopback endpoint (`http://127.0.0.1:8080` default; no redirects). Displays live state (`Idle`, `Reading`, `Generating`, `Queued`), context fill, 8 sparkline tiles (tok/s, GPU load, VRAM, temp, power, PCIe, CPU, disk), memory placement, and recent request counters — never prompt text. Samples older than 6 s show `STALE`; right-click lets you freeze/resume or refresh.
- **Her models:** view current model memory and unload timer, **Load/Unload** on demand, check **Why is she slow?**, run scorecards (**Test the model in use** or **Compare all slots**), browse your local model library with per-model thinking/context/light-mode toggles, opt into 90-day speed history, and manage your 3 model slots, GGUF folders, and API models. (On the phone, Overview shows a compact slot switcher rather than the full Model telemetry page.)

#### Planner

Sections **Calendar**, **Notes**, **Tasks**; rail shows next events, tags, reminder toggles, encryption state. See §5.8 for data/fields.

- **Calendar:** locale-aware 6-week grid, month prev/next/Today/New event, day click/double-click, arrows, event chips, selected-day side panel; right-click day New event, event Edit/Remove this day only/Delete. Event dialog: title, All day, start/end date/time (moving start moves end preserving length), repeats + until, reminder (timed/all-day), location ≤300, details ≤8000, 5 colours, warning if reminders off or repeating edit applies to all days, Remove day only/Delete all, dirty-close confirm. Conflicts show newer vs save mine. Locked state shows unlock message.
- **Notes:** search box (`#tag` supported, debounce), list sorted pinned/newest, preview line, relative time/tags; editor title, tags, Markdown textarea or safe text-only preview, Pin, Delete, autosave 700 ms (Ctrl/Cmd+S), saved/saving/unsaved status, conflict Keep my / Load other, focus refresh if not dirty, dirty-leave confirm. Tags are comma-separated with `#` optional.
- **Tasks:** scheduled tasks list with master switch, approval card (`Approve and switch on`), expandable logs, Run now, Pause/Resume, Edit, Delete; Task dialog covers name, kind (Command / Ask Cerys, fixed after create), command/cwd or prompt, repeats once/hourly/daily/weekday (Mon–Fri)/weekly with time/minute/weekday, notify (Only when it fails / After every run / Never; defaults command on_fail, AI always), stop-after 1/5/15/30/60 min, catch_up "Run it late if computer was off up to an hour"; explains unattended/risky approvals/GPU-only AI/no tools; delete confirms. Tasks live in the brain (`data/scheduled_tasks.json`), are not covered by Cerys Desktop's state encryption, and the footnote explains last 10 runs/30 days/Forget everything.
- **Reminders:** Planner rail/Settings toggles call `planner_reminders` (off by default; installs systemd user timer + `notify-send`; title show/hide; pause notice when locked; 1 h catch-up window).
- **Encryption:** unlock prompt via `UnlockData` bar when state key locked but login unlocked; all planner reads/writes return locked state rather than empty.

#### Agents

The Agent View: live agents across your computers (Cerys, Claude Code, OpenCode, Think Tank, add-ons, reports). Filters by device, groups Needs you / Working / Running says nothing / Resting / Finished, cards with device/project/doing/detail/elapsed/progress/steps; right-click hide project or filter device; settings toggles `Agent View`, `Names of the files they work on`, hidden projects list. Never prompts/answers/commands/paths; details only basename with secret masking; on/off false forgets data; nothing stored. See §5.15.

#### Editor

Native code editor over one folder (not the Nim terminal editor), implemented in Svelte with CodeMirror 6 + xterm.js.

- **Root and sidebar:** one root chosen from safe roots (current root, repo, home, non-hidden home dirs up to 40; refuses root `/`, hidden/secret dirs, sensitive names). Open root chooser from breadcrumb/menu. Sidebar (`Ctrl+B`) shows file tree (lazy expands, dirs first), root path, filter, refresh, `+` new file; tree skips `.git`, `node_modules`, `.venv`, build dirs, config/credential dirs and sensitive names, symlinks skipped, max 500 tree entries, 2000 file index, 200 search hits (32 MiB/2000 files), reads/writes max 2 MiB, UTF-8 text only, binary/NUL refused; all writes atomic with conflict detection (sha256 revision; `editor_write` returns conflict object). Rename/delete/mkdir supported; delete non-empty dir needs recursive; symlinks/root refused. Right-click file/tree/tab menus: open, new file/folder here, copy path/relative/name, ask Cerys about file/folder, rename, delete, close tab(s), save.
- **Tabs/toolbar:** dirty dot, close, tab context menu Save/Close/Close others/Close all/Copy path/Ask Cerys. Buttons sidebar, quick open (`Ctrl+P`), project search (`Ctrl+Shift+F`), language label, formatted toggle (`Ctrl+Shift+M` for Markdown as page / CSV/TSV as table), Save status, terminal (`Ctrl+\``). Save (`Ctrl+S`) sends base rev; conflict dialog asks "Save yours anyway and lose what is on disk?".
- **Editing:** CodeMirror with line numbers, active line, history, folding, selection, bracket matching, completion, search; language packs/readers for ~70 kinds of file; syntax colours; indent auto-detected (Makefile/go/gitconfig tabs; python/rust/c/cpp etc. 4 spaces; 2 otherwise), tab size 4; prose wrap for Markdown/text/LaTeX; minimap canvas (max 4000 sampled lines).
- **Formatted view:** Markdown page strips/normalizes HTML and never executes HTML/images/links; CSV/TSV table parses quotes, semicolons/tab, first 1000 rows/60 cols; truncation notes.
- **Quick open/project search:** quick-open flat index filters path substring, ↑↓/Enter/Esc; search ≥2 chars auto 180 ms or Enter, literal case-insensitive, click hit opens file at line/col; both bounded.
- **Integrated terminal:** Python `pty_host.py` launches `$SHELL` (fallback PATH bash/sh; `/bin/sh`), 2 sessions max, PTY size clamped 2..500×2..300, `TERM=xterm-256color`, `COLORTERM=truecolor`. First input has a 0.5 s startup guard (waits output, sends Ctrl-U, 0.12 s) so startup banners don't eat keys; input ≤16 KiB, non-reading write times out 2 s ("the terminal is not reading input; part of it was not sent"); session cap says wait for previous close; Restart on end; xterm.js themed from CSS vars, fit addon resize, right-click Copy (Ctrl+Shift+C), Paste (Ctrl+Shift+V), Select all, Clear, Ask Cerys about selection; output events base64 `pty_output`, exits `pty_exit`; lock closes PTYs; window-too-short hands focus back.
- Editor stays mounted after first visit so unsaved buffers/terminal persist across tabs. Sensitive-path policy: `.env*`, keys, credential files, history, `.claude.json`, etc. never listed/read/searched and refused writes (explain for a user asking why a file is missing). Full list in `editor_data.py`.

#### Repl

Cerys's terminal session in the window (same `CerysSession` as `cerys`).

- Header shows mode select (chat/research/plan/build/auto), model/local/cloud, thinking level, workdir, Revert all edits, context chip, token chip. Timeline shows user/assistant messages with streaming Markdown, activity groups (expandable tool calls, outputs, diffs with Revert), notices/errors, turn meta (mode/model/seconds/tokens), attachments (Open folder/Save), screenshot/picture strip (lightbox/save/open), inline diffs, plan/scratchpad panels, **Approve plan** in plan mode, queued chips, `/btw` panel, pending approval/prompt cards, composer with `/` commands/skills, `@` files, `!` commands, attach (max 3 files, 2 MiB each, 6 MiB total), drag-drop, photo paste Ctrl+V, queue while busy (`Send now`/promote), Stop/Send. Quotes, copy, try-again/rerun etc. through context menus.
- **Keyboard:** Shift+Tab next mode; F1 `/help`; `/` command and skill completion; `@` file completion; `!` owner shell command; Ctrl+V image; Y/Enter approve, N/Esc deny visible card; queue send now; Esc stops; `/btw` C copy/Esc close.
- Queue: gateway holds up to 512 queued messages; `queue_send_now` stops current turn and puts message first; `queue_promote` moves without stopping. `/btw` is a separate read-only side context (one at a time, never blocks main turn, no tools, bounded main transcript last 12 msgs/2000 each/12000 total); events `btw_start/btw_delta/btw_notice/btw_end/btw_clear`.
- Usage projection: while streaming, tokens estimated at 4 chars/token every 50 ms; if Strata telemetry or runner is reachable, exact live request counters/read progress override estimate; rate polling 0.25 s for up to 6 h; cleared on lock/turn end.
- Revert only covers session journal file tools (not shell/editor/plugin/attached-file changes); confirm text says so. Delete conversation (`/clear`) is refused while working.

#### Settings

Sections and behavior:

| Section | Contents |
|---|---|
| **General** | Appearance theme (`Moonsilk`, `Graphite`, `Parchment`, `Widow`), start tab (`home`, `brain`, `thinktank`, `model`, `planner`, `agents`, `editor`, `cerys`, or an installed add-on's tab ID), open fullscreen (desktop only); applied on first open, not on every unlock. Stored in `settings.json` (0600, not sealed so auto-lock is readable while locked); damaged/missing reads default. |
| **Models** | Slots 1/2/3 (make active, choose model, switch with confirm, Undo last switch), Other models on this computer (fit, runs-on selector, Use/Set up/Try again), tested-ready Ollama/llama.cpp list (Use/Take off), Where to look (folders/files, add/remove), **API models** (Add: address, key, model/Find models, title, context 4096–4,000,000, "runs on this computer itself" checkbox only for loopback; Test and add; table with where/can/key/New key/Remove), model setup wizard (plan, files/download sizes, label, Cancel), light-mode follow-up. |
| **Cerys** | Thinking level (Off/Low/Medium/High), voice select/preview, barge-in, nudges, keywords. |
| **How free she is** | Presets with exact text, confirmation when choosing a freer preset; own list add rule (do/kind/value or ability select) and remove (confirm for ask/block); damaged/untrusted policy reported and counts as careful. |
| **Skills** | List user/built-in with enabled checkbox and tags; New skill / view / edit / Delete (user only; built-ins saving creates your own version); name rules `[a-z0-9][a-z0-9-]{0,47}`, description ≤1000, text ≤40,000; server redacts secrets. |
| **MCP servers** | List configured shared MCP servers with enabled toggle, where/kind, env var *names*, permission select (Asks each time/Like her own tools), Check (spawns/tests, lists tools with blocked marks), Remove; Add server (name ≤32, program+args or URL ≤2000, confirm; warning for address `leaves this computer`); edits shared `~/.config/cerys/mcp.toml`; phone needs brain restart. |
| **Notifications** | Planner event reminders on/off + titles show/hide (systemd timer + notify-send; explains desktop history; requires availability). |
| **Telegram** | Setup token field, On, notices toggle, pairing link + Copy, Pair/New link, Send test, Unpair, Remove bot; privacy "What Telegram gets". See §8.5. |
| **Privacy and security** | Lock now, lock-after 5/15/30/60 min; change login password (current, optional data password only when required, new twice; updates login + wrapped state key atomically; rollback on failure; never echoes password); encryption state none/locked/unlocked with `cerys-desktop state init` hint; network-log table, Delete the log with confirm (`settings_egress_clear {confirm:true}`). |
| **Keys** | Programs allowed to use Cerys's model (`assistant/scripts/model_keys.py`): list keys + made date, make a key (name regex `[a-z][a-z0-9-]{0,23}`), revoke with confirm; key value never returned, only key file path; links to keys in other tabs (Think Tank, Model connection, addons). |
| **Shortcuts** | Exact shortcut tables from `SHORTCUTS`. |
| **About** | Version, local-only/no-accounts/no-telemetry statement, table of where each kind of data is kept, Health card "Check now" runs `cerys-desktop doctor` and lists ok/miss rows. |

### 12.5 Tauri window, build and add-ons

- Tauri 2 window: title `Cerys Desktop`, 1440×900, min 980×640, resizable; bundle targets deb/appimage; capabilities limited to core defaults, event defaults, window is-fullscreen/set-fullscreen (no fs/shell/http permissions). CSP allows self, data/asset images, IPC; dev adds Vite websocket. `beforeBuildCommand` builds UI; `frontendDist=../ui/dist`. Rust resolves repo root from `CERYS_APP_ROOT` → binary ancestors → `CARGO_MANIFEST_DIR` → folder containing `apps/cockpit/stdio.py`; Python from `CERYS_APP_PYTHON` → desk venv → apps/cerys venv → `python3`; `CERYS_APP_STDIO` overrides script. `--version` works headless (`cerys-cockpit 0.7.0`); version must match `shared/version.py` and Cargo files.
- **Build/run:** `npm --prefix apps/cockpit/ui ci --ignore-scripts --no-audit --no-fund`, `npm --prefix apps/cockpit/ui run build`, `cerys-desktop cockpit --build` (debug) or `--build --release` (optimized, does not start), then `cerys-desktop cockpit`. Dev browser: `npm --prefix apps/cockpit/ui run dev` (Vite 1420, proxy `/api` to `CERYS_APP_GATEWAY_URL` or `127.0.0.1:8765`) with gateway `--dev-origin http://127.0.0.1:1420`.
- **Add-ons:** folder `addons/<name>/` with `addon.json` (`name`, `label`, `tab`, `order`, `aliases`) plus optional `cockpit.py` (class `Addon(CockpitAddon)` with `commands`, `deletes`, `events`, `dispatch`, `delete`, `running`, `stop`, `close`), `ui/index.js` (default export `create(app)` returning `View`, `Rail`, `Context`, `Home`, lifecycle hooks, `palette`, `search`, `chip`, `trail`, `keys`, `deletes`), `surface.py` for workspace tabs/headless, `state_cli.py`, `phone.py`. Add-ons are fully trusted owner code; broken manifests/imports are skipped with a stderr line without stopping core. No add-ons ship in this repository. See §15.

### 12.6 Cerys Desktop troubleshooting

| Symptom | Cause / fix |
|---|---|
| `locked: a local login is required` | No valid session in non-TTY; run `cerys-desktop auth login` in a terminal or `auth set-password` if none. |
| Login card loops / wrong password wait | Backoff doubles per failure up to 60 s; use correct password; `auth reset --yes` deletes login (and locks state) with no recovery. If data has separate password, app shows UnlockData bar after login; enter data password (shares backoff). |
| Window doesn't open / exits right away | `cerys-desktop cockpit --log`; check log `~/.local/state/cerys-desktop/cockpit.log`; common causes no display, missing WebKitGTK/Rust build, wrong `CERYS_APP_ROOT` lacking `apps/cockpit/stdio.py`, Python deps missing (`CERYS_APP_PYTHON`). Wayland/NVIDIA: launcher sets `WEBKIT_DISABLE_DMABUF_RENDERER=1`; don't set `0` unless you know. |
| `cockpit · already running` / can't start second | Detached launcher uses pid file + `/proc` check; use `cockpit --stop` or the existing window. Direct binary launch bypasses single-instance. |
| `cockpit: the desktop binary is not built` / npm required | Run `cerys-desktop cockpit --build` (needs npm and Rust/WebKitGTK); release build `--release` returns without starting. |
| Blank window / "cockpit gateway stopped" | Gateway child died; read `--log`; ensure `apps/cockpit/stdio.py`, `apps/cockpit/gateway.py`, `apps/cockpit/model_control.py`, and `shared/` are present under `CERYS_APP_ROOT`. |
| Browser demo says 403/401 | Browser gateway needs login cookie; Host must be 127.0.0.1/localhost; Vite dev origin must be passed via `--dev-origin`; POST needs Origin/Same-site; `OPTIONS`/PUT/DELETE return 405. |
| `too many streams` | Max 8 SSE clients; close extra tabs. |
| `not found or expired` on commands | Pending approval/prompt/PTY/model/job id is stale or already resolved; pending expire after 5 min by default (`approval/prompt`), PTYs close on lock/exit. In desktop builds this also used to be caused by cid/id collision; fixed by keeping `cid` separate. |
| `unknown command` | UI sent command outside allowlist (or stale UI vs gateway); refresh/reload UI and gateway version. |
| Settings show `miss` lines but doctor exit 0 | Doctor exit code only checks Python ≥3.11; read `miss` lines / use About → Check now. |
| Planner locked / date off / reminders silent | Unlock data; planner dates are wall-clock local and DST-safe in UI; reminders off until enabled and need `systemctl`+`notify-send`; hidden titles show generic; missed >1 h skipped; failed notify retried; check `cerys-desktop planner reminders status`. |
| Tasks show "Waits for your approval" / never run | Master switch off or task paused; risks require `Approve and switch on`; editing command/cwd resets approval; AI task waits for GPU and is skipped after >1 h; brain does not run missed tasks after enabling. |
| Editor root refused / missing files | Root must be under home/repo/current, not hidden/secret/root; sensitive names (`.env`, keys, history, credentials) never listed; symlinks skipped/refused; file >2 MiB/binary/non-UTF-8 refused; tree/index/search caps (500/2000/200) can hide files—narrow root. |
| Editor save conflict / stale | File changed on disk or base rev mismatch; dialog offers "Save yours anyway" (base null) or Cancel keeps disk copy; new file with same name conflicts; renaming/deleting symlinks/root refused. |
| Integrated terminal stuck / ended | `Restart`; 2 sessions max, closing grace 2 s; writing to non-reading program times out 2 s; lock closes PTYs; hidden terminal keeps running (intentional). |
| Repl queue/side question issues | Queue only while a turn is running; `/queue`-typed text is intercepted by gateway and doesn't go to Cerys; `/btw` one at a time, separate context, doesn't block main turn; Esc closes; clear with `/clearbtw`. |
| Repl approvals not responding to keys | Keys work only when not typing and first approval card is visible in viewport; click buttons otherwise. Pending expire 300 s and are denied on cancel/expire. |
| Model tab STALE/DISCONNECTED/AUTH REQUIRED/INCOMPATIBLE | Check Connection URL/prefix (loopback root, no path/query), telemetry key/metrics key, Strata service running and `/v1/telemetry` schema 1; Freeze button paused updates; page hidden pauses polling. |
| Model switching errors / busy | Wait while she is answering (`ANSWERING`) or setup/switch job running; slot changed message means refresh; remote needs consent every time; failed switch restores old model and shows error. |
| Think Tank tab "isn't here" / run refused | Missing `~/cerys/think-tank` or its venv; set `CERYS_APP_THINKTANK_ROOT`; one run at a time across app/CLI/dashboard; Stop sends SIGTERM; partial report kept; private Ask refuses remote routes. |
| Agent View empty / "too old" | Brain `/api/agents` missing or unreachable; toggle Agent View on in its panel; hooks via `setup_agents.py`; only live while visible. |
| Telegram/MCP/Skills "brain too old" | Gateway cache/API mismatch: restart `systemctl --user restart cerys` and reopen/reload app; check brain logs. |
| Password change says need data password / wrong | Login and encrypted data can have different passwords; enter data password when form asks (field stays only for that answer); wrong guesses share backoff; atomic rollback keeps old password/key. |
| Forgot password / locked out | No recovery: `cerys-desktop auth reset --yes` deletes login and locks state; encrypted Planner/peers/kernel data remain unreadable without the old data password/key. Restore from backup if needed. |
| A tab (e.g. Editor or an add-on) shows as dimmed/unavailable in the top bar | Module not ready (see `cerys-desktop doctor` or `--list`); Editor/Repl show hints; add-on surfaces missing; use `cerys-desktop workspace --respawn`. |
| App won't quit cleanly / child processes remain | Close window → gateway quit → waits 8 s then kills; use `cerys-desktop cockpit --stop`; `cerys-desktop lock` stops cockpit/workspace; check `ps` for `cerysd`/`pty_host` stragglers. |
| `doctor` says commands run with all rights | Bubblewrap missing or userns blocked; install/apply AppArmor profile; sandbox test command in doctor prints reason. |

---

## 13. Think Tank: Ask, research runs and the Council

The Think Tank is a separate Python program in `think-tank/` that Cerys Desktop starts as a child process, but it can also be run by itself. It uses your model through Cerys's brain via a model-only key, or optionally Ollama or another OpenAI-compatible API. It keeps its own data in `think-tank/data/` and reports in `think-tank/reports/`, unencrypted but owner-only (`0700`/`0600`). Everything stays until you delete it.

### 13.1 Setting it up

```bash
cd ~/cerys/think-tank
uv sync --frozen
~/cerys/assistant/scripts/model_keys.py add thinktank    # creates ~/.config/cerys/keys/thinktank.key (0600)
```

The key opens only Cerys's model door on `127.0.0.1:8190/v1`, only from this computer. It is never printed. `model_keys.py revoke thinktank` removes it (and the Think Tank immediately loses access). The default Think Tank config uses provider `"cerys"` and `cerys.base_url = "http://127.0.0.1:8190/v1"`; her one model is whatever Cerys currently runs.

Open the Think Tank tab in Cerys Desktop, or run it directly from `think-tank/`:

```bash
.venv/bin/python run.py ask -q "How do I get a research tool adopted in a hospital?"
.venv/bin/python run.py --industry "farming"
.venv/bin/python run.py council --idea 12
.venv/bin/python run.py --dry-run -i "farming"
.venv/bin/python run.py dashboard          # http://127.0.0.1:8420, no login, localhost only
```

`run.py init` creates data folders/database and prints routes. `run.py models` / `--list-models` lists models from a provider; `run.py test` / `--test-model` sends a tiny test request (choose `--provider`, `--model`, `--role`). `--dry-run` performs no model or network calls and prints routes, search limits, idea counts, caps, stages, missing prompts and reports folder.

### 13.2 Ask

**What it is:** any niche question, decision or situation ("a situation to get out of or win"), on this computer's models only. It is available in Cerys Desktop → **Think Tank → Ask**, or CLI:

```bash
.venv/bin/python run.py ask -q "..." [--kind auto|ideas|scenario] \
  [--constraint "no money"] [--about-app|--no-about-app]
```

`--kind auto` lets it decide whether you are asking for ideas or need a plan out of a situation. `--constraint` passes limits that every answer must respect. `--about-app` forces loading Cerys Desktop's own documentation as background; otherwise it activates automatically when the question mentions Cerys or the Think Tank (or you ask about the app). Mention "let the council debate these" / use the UI button to send the best answers into the Council.

**Pipeline (8 steps):**

1. **Understand/frame:** works out what you really want, what winning looks like, your limits, the obvious answers everybody would give (set aside), niche viewpoints, and what makes a good answer for this question. It decides whether web search would help.
2. **Approve searches:** if a search is proposed, you see each query word for word and can edit, untick or refuse all. Names from your question and money sums are flagged and start unticked; queries naming Cerys are not even proposed. Only approved queries leave the computer.
3. **Think in six ways:** six distinct thinking approaches/personas, each with its own viewpoint; they may only use real existing things.
4. **Attack:** the critic gives the strongest reason each answer fails, what is wrong, and whether it breaks a constraint.
5. **Think again:** if few answers survive, it retries with the critic's feedback.
6. **Improve:** survivors answer their critic, and the two best are merged into one more answer.
7. **Judge twice:** the second judging runs in reverse order because judges favour what they read first. Originality always counts.
8. **Answer:** what it would do, in what order, plan B, what to avoid, and what to find out. It can be kept as an answer and optionally debated by the Council.

**Hard local-only rule:** an Ask never runs on a model somewhere else. If any role route (or a Council seat for an Ask) resolves to an outside API, another computer or Ollama's cloud, it says so and refuses to start. A Council on an Ask, or on a motion naming Cerys, is also local-only. Research runs and ordinary councils may use a configured external provider (which sends them your words/code only as configured and warns).

**What stays:** question, answers, searches and reports live in `data/thinktank.db`, `data/runs/` and `reports/` until you delete that run. Nothing is copied from Cerys's docs except a record of which documents were read.

**Ask settings (`data/config.json → ask`):**

| Key | Default | Range / meaning |
|---|---|---|
| `keep` | 5 | 2–8 answers kept after judging |
| `deep` | true | Let Cerys's model think before answering (slower, better) |
| `max_llm_calls` | 40 | 10–120 |
| `max_tokens` | 260000 | 20000–1000000 |

**Knowledge about Cerys and itself:** `thinktank/knowledge.py` reads the matching parts of this repository's docs (READMEs, roadmap, features, privacy, etc.). `LOCAL.md`, `*.local.md`, keys and anything containing "secret" are never read, nor links leading outside those folders. Only which docs were read is recorded, not their contents.

### 13.3 Research runs

**What it is:** pick an industry; the Think Tank looks for early signals of change on the web, forecasts, invents software ideas from several personas, adds a wildcard, critiques them, scores survivors, and writes a ranked report. Seven stages:

| Stage | Purpose |
|---|---|
| **Research** | Generates queries, gets approval, searches, fetches pages, extracts `S*` sources and `G*` signals |
| **Forecast** | Turns signals into `P*` predictions |
| **Invent** | Four inventor personas (Engineer, Investor, Contrarian, Insider) propose `I*` ideas, each with a score/critic later |
| **Wildcard** | Optional outside-the-box ideas (`include_wildcard`) |
| **Critic** | Attacks ideas, finds flaws, marks breaks/drops/keeps |
| **Judge** | Scores survivors across weighted criteria and ranks them |
| **Report** | Writes an HTML report and Markdown report to `reports/`, stores everything in `data/runs/<id>.json` and the SQLite DB drawn from signals/predictions/ideas |

**Running it:**

```bash
.venv/bin/python run.py --industry "developer tooling" [--ideas N] [--dry-run] [--events]
.venv/bin/python run.py run -i "farming"
```

`--ideas` overrides `ideas_per_report` for one run (1–10). On SIGTERM (and Ctrl+C with `--events`) the run stops cleanly at the next step with status `partial` and a report from what it found. One run at a time across CLI, dashboard and Cerys Desktop (`data/run.lock`); trying another reports who holds it. A council has its own lock and can run alongside a research run (though a single local model will queue requests).

**Search approval:** research runs ask before sending searches by default (`search.ask_first: true`). Setting `search.ask_first: false` turns asking off **for research runs only, never for Ask**. The search client sits behind `privacy.SearchGate`: it refuses any query not approved and refuses opening any page not returned by an approved search, so a forgotten check elsewhere cannot leak. Approved queries go to Bing, Bing News, Google News, DuckDuckGo directly (auto fallback order) or Tavily if selected with a key. Pages opened see your IP.

**Feedback:** in the dashboard/Cerys Desktop you can rate an idea 1–5 and leave notes. Feedback is included in the idea's brief and carried into later Council debates on that idea. Only one rating/note action is stored per submission; invalid empty feedback or out-of-range rating is refused (API returns 400).

**Reports and data:** reports in `think-tank/reports/` as `YYYY-MM-DD-<slug>-<run-last4>.html` and `.md` (0600), raw run JSON in `data/runs/<run_id>.json` (0600), structured tables in `data/thinktank.db`: runs, sources, signals, predictions, ideas, feedback, councils, council lines. Deleting a run deletes its report files, DB rows and councils held on it; deleting an idea deletes its councils. The standalone dashboard and CLI intentionally have **no delete endpoint/command**; deletion is done in Cerys Desktop (Think Tank page's delete action via gateway `data_delete`, which calls the store) or directly through `thinktank.store.delete_run/delete_idea/delete_signal/delete_prediction/delete_council`. A running run/council cannot be deleted until stopped; a crash-left row is marked stale on server start.

**Run settings (`data/config.json → run`):** defaults shown below; values are clamped when loaded/saved.

| Key | Default | Range/notes |
|---|---|---|
| `default_industry` | `developer tooling` | used when `--industry` omitted |
| `industries` | 5 presets (developer tooling, small business logistics, personal finance, healthcare administration, education technology) | editable list shown in UI |
| `ideas_per_report` | 5 | 1–10 |
| `predictions` | 4 | 1–8 |
| `ideas_per_inventor` | 2 | 1–4 |
| `include_wildcard` | true | also run wildcard inventor |
| `max_ideas` | 8 | 1–20 cap on ideas entering critic |
| `max_llm_calls` | 30 | ≥1 |
| `max_tokens` | 150000 | ≥1000 |
| `temperature` | 0.2 | 0–1.5 |
| `scoring_weights` | buildability .20, timing .20, newness .20, competition .10, market_size .15, helps_people .15 | non-negative; if all zero, defaults restored |

**Search settings (`→ search`):** `provider` (`auto`, `bing`, `bing_news`, `google_news`, `duckduckgo`, `tavily`), `ask_first` true, `max_queries` 8 (1–16), `results_per_query` 4 (1–10), `max_pages` 8 (1–16), `max_signals` 16 (1–40).

### 13.4 The Council

The Council convenes 3 or 4 seats to argue one idea or motion in turns while you watch lines stream. You hold the gavel; it ends in a verdict (or you stop it). Text only.

**Seats**

| Seat | Form | Job | Default route | Default temperature |
|---|---|---|---|---|
| Champion | core | best case for the idea | Inventor role route | 0.9 |
| Devil's Advocate | portal | attacks it (Critic out loud) | Critic role route | 0.6 |
| Pragmatist (optional) | lattice | costs it out: build, time, money, timing | Forecaster role route | 0.4 |
| Scribe | rings | chairs, keeps order, delivers verdict | Judge role route | 0.2 |

With Cerys's brain all seats share her one model and differ by brief/temperature; the UI warns whenever every seat resolves to the same provider+model. Give seats their own provider/model/temperature in Council settings or `config.json → council.seat_*` for sharper arguments. Seats can use external providers unless the council is on an Ask or a motion naming Cerys (then local-only).

**Order:** opening statements (Champion, Advocate, Pragmatist if seated) → 1–4 rebuttal rounds (default 2): Scribe names the real disagreement and asks a question of whoever is dodging it; that seat goes first; a named councillor moves up the queue or gets one extra right of reply per round ("cut in") → closing statements (Pragmatist, Advocate, Champion) → Scribe verdict: **adopt**, **amend** (adopt with changes) or **kill**, with headline, reasoning, changes needed, strongest point for/against and who made each, Pragmatist bottom line, and `passed_because` on a kill. Verdict saved and shown on the idea.

**The gavel / controls**

- **Gavel** button or **G**: pauses immediately, cutting off a line mid-write.
- **Hold the floor:** address one seat or everyone. What you say is inserted in every prompt's OWNER section and binds all seats for the rest of the council. An addressed seat answers you first on resume; a seat cut off picks its point back up.
- **Adjourn → verdict:** end debate now; Scribe rules on what was said. First Ctrl+C in CLI adjourns.
- **Stop:** end without verdict (what was said is kept). Second Ctrl+C stops; SIGTERM stops. Closing or manually locking Cerys Desktop sends SIGTERM (auto-lock leaves active runs and councils running).
- **Auto-close:** a chamber paused for 30 minutes closes itself.
- **Budget:** each council has separate caps — `max_llm_calls` 20 (6–80), `max_tokens` 80000 (5000–500000), `words_per_turn` 80 (30–200), `rounds` 2 (1–4), `pragmatist` false, `deep` true (brief `reasoning_effort: low` before each line). Three seats/two rounds use ~11–13 calls. When budget is tight it skips rebuttal rounds and goes to closing statements, always keeping enough for the verdict, which may exceed caps by its own call plus one retry if JSON is unusable.
- **One at a time:** `data/council.lock` ensures one council across Cerys Desktop and CLI; a second reports busy with the active council id.

**Using it**

- Cerys Desktop Think Tank tab → **Council**: pick an idea or write a motion, optional constraint, rounds, seat Pragmatist, **Convene**. Each seat's shape flickers while speaking; lines stream; gavel/floor controls; verdict panel; past councils open full transcript, download Markdown, delete via right-click. Settings panel controls rounds, words per turn, caps, Pragmatist, per-seat provider/model/temperature. Idea cards add **Convene the council** and show latest verdict/why-passed. Command palette has **Think Tank · Council**.
- On Ask answers or a whole run: **Let the council debate these**; CLI `council --run ID` takes the best answer as the motion and others as rivals so the Advocate can argue for one of them.
- CLI:

```bash
.venv/bin/python run.py council --idea 12
.venv/bin/python run.py council --motion "..." [--rounds N] [--pragmatist|--no-pragmatist] [--constraint "..."]
.venv/bin/python run.py council --run <run_id>
```

`--from-stdin` reads the first stdin line as `{"motion": "...", "constraint": "..."}` (both optional; only `{"constraint": "..."}` with `--idea`), keeping your words out of process arguments. Gavel commands then arrive on stdin as JSON lines (`gavel`, `address`, `resume`, `adjourn`, `stop`); blank lines are ignored, and closing stdin stops reading further commands (a paused floor auto-closes after 30 minutes).

**Events protocol (`--events`):** emits one JSON event per line on stdout (`created` with `council_id`, `motion`, `source_kind`, `idea_id`, `run_id`, `seats`, `rounds`, `words`, `usage`, `warning`, followed by `phase`, `turn`, `delta`, `line`, `drop`, `gavel`, `resumed`, `ending`, `verdict`, `usage`, `log`, `done`, `error`, `busy`). Final statuses are `completed`, `adjourned` (cut short with verdict), `stopped` (no verdict), `partial` (argued but verdict failed), or `failed`.

**Storage and privacy:** `thinktank.db` tables `councils` (motion, brief, seats/routes, constraints, verdict, usage, notes) and `council_lines` (every line in order), both 0600. Markdown transcript is generated only on download. Motion and councillor lines are untrusted material in every prompt, fenced with unclosable fences; only your OWNER text is instructions. One councillor's output is always another's untrusted input. Model calls send the idea brief (including your earlier rating/notes), constraints and argument so far to the configured provider. Deleting a council deletes its whole argument; deleting an idea or run deletes councils held on it.

### 13.5 Model routes, providers and costs

- **Providers:** `"cerys"` (default; her brain through the model door, one model for every role), `"ollama"`, or `"api"` (OpenAI-compatible).
- **Per-role overrides:** `role_providers` and `role_models` for `scout`, `forecaster`, `inventor`, `critic`, `judge` (empty = global provider/default model). `scout` covers research prompts, etc. In the UI, model routes can be chosen globally or per role; settings can be tested before saving.
- **Config (`data/config.json`):**
  - `provider`, `cerys.{base_url,key_file}`, `ollama.{base_url,default_model}` (default `http://localhost:11434`, `qwen3:8b`), `api.{base_url,default_model,input_cost_per_mtok,output_cost_per_mtok}`.
  - Secrets are in `data/secrets.json` (0600) or env vars `THINKTANK_API_KEY` and `TAVILY_API_KEY`; the API only returns flags (`api_key_set`, etc.) and redacts known secrets, bearer headers, URL credentials and query tokens from errors. Never write keys into `config.json` or reports.
  - Old configs that used `qwen3:14b` or had no `cerys` section auto-migrate to the new defaults once.
- **Route check:** before a run `check_routes` validates credentials/models; CLI exits 1 with a plain error; dashboard returns 400. Mock/test modes in tests avoid network.

### 13.6 Dashboard (no app)

```bash
.venv/bin/python run.py dashboard [--port 8420]
```

Serves the local dashboard on `http://127.0.0.1:8420` (host override is hidden; any non-loopback host is refused because the dashboard has **no login**). It has pages for runs (start/stop/watch/approve search requests), reports, ideas/signals/predictions, feedback, models, config, and secrets flags. API routes (JSON):

- `GET /api/meta`, `GET/PUT /api/config`, `PUT /api/secrets`
- `GET /api/models`, `POST /api/models/test`
- `POST /api/runs` (one at a time; 409 if active), `POST /api/runs/{id}/stop` (only for a run started in this dashboard; a run started elsewhere returns 409), `POST /api/runs/{id}/search` (answer pending search approval with approved queries; empty list = no), `GET /api/runs`, `GET /api/runs/{id}`, `GET /api/runs/{id}/raw`
- `GET /api/stats`, `GET /api/ideas?run_id=`, `GET /api/signals`, `GET /api/predictions`, `POST /api/ideas/{id}/feedback`

Reports are served under `/reports/...`; only paths inside the runs dir can be read by the raw endpoint. The dashboard has no Council page/API; it only marks councils left `running` by a dead process as `stopped`. Run Cerys Desktop's Think Tank tab or `run.py council` for councils.

### 13.7 Think Tank troubleshooting

| Symptom | Cause / fix |
|---|---|
| `Tavily selected but no Tavily API key is set` | Choose a different `search.provider` or enter a Tavily key in Think Tank Settings, `TAVILY_API_KEY`, or `data/secrets.json` |
| Ask refuses to start: model isn't on this computer | An Ask requires every role/seat to resolve to `cerys`/Ollama/loopback; change role/Council seat providers to `cerys` or a local Ollama model |
| Ask refuses before starting: `cerys` key missing/401 | Run `assistant/scripts/model_keys.py add thinktank` (or `--replace`), ensure the brain is running and Think Tank `cerys.key_file` points at the key |
| `A run is already in progress (...)` | Only one research run at a time: wait for it, or stop it in the dashboard where it was started (CLI/Desktop runs are stopped there) |
| `A council is already in session...` | One council at a time across Desktop and CLI; wait or end the active council |
| Dashboard doesn't open / says localhost only | It intentionally refuses non-loopback hosts because it has no login; run it on `127.0.0.1` and reach it locally (use Tailscale/SSH tunnel if needed) |
| Council refuses to start on a motion naming Cerys | Motions naming Cerys and councils on Ask answers must use local models only; switch seats to local |
| A search/page was refused unexpectedly | The SearchGate only permits queries you approved and pages returned by those queries; queries naming Cerys are omitted; re-run and approve the exact query |
| Report missing after stop | A run stopped by SIGTERM/Ctrl+C ends `partial` with a report from what it found; check `reports/` and `data/runs/<id>.json` |
| Changed settings seem ignored | Settings clamp invalid values; edit in the tab/Settings or `data/config.json`, and restart a running process only if it cached config at start |
| Data folder wrong / tests | Set `THINKTANK_DATA_DIR` and `THINKTANK_REPORTS_DIR` to isolate data and reports |
| `uv sync` not found / venv missing | Run `cd ~/cerys/think-tank && uv sync --frozen`; CLI must be run with `.venv/bin/python` |
| Run stopped unexpectedly / crash | Inspect run log/detail in dashboard (`GET /api/runs/{id}`), run Think Tank tests (`cd think-tank && .venv/bin/python -m unittest discover -s tests` and `apps/cockpit/tests/test_thinktank.py`), and verify the model route with `run.py --test-model --role ...` |

---

## 14. The terminal editor (`cerys-edit`)

`cerys-edit` is a terminal text editor written in Nim: Vim's modal language checked by a 558-case conformance suite, a rope buffer for huge files, an undo tree, tabs, a file finder, a real shell pane, a search engine, syntax highlighting, themes shared with the desktop, crash recovery, and a Cerys panel where her edits arrive as reviewable proposals. It makes no network connections of its own.

### 14.1 Build, run, CLI and tests

```bash
cd apps/editor/editorcore
nimble app        # builds bin/cerys-edit (release)
nimble test       # every t_*.nim + Vim conformance suite (also with tiny rope settings)
nimble conformance  # only the Vim conformance TOMLs
nimble testDebug  # debug build tests
nimble dist       # static stripped binary + dist/cerys-edit-VERSION-linux-ARCH.tar.gz
nimble sanitize   # ASan + UBSan test run
```

- Requires Nim `>=2.2.14 <2.3.0`; pinned packages `regex 0.26.1`, `unicodedb 0.13.2`, `unittest2 0.2.5`, `parsetoml 0.7.2` (CI fetches them by exact commit; see `.github/workflows/checks.yml` / `scripts/build-release.sh`). `--mm:orc`; checks stay on. Version installed in the repo is `0.4.0-dev` (`--version` prints `cerys-edit 0.4.0-dev (nim)`).
- Usage: `cerys-edit [FILE...]`. Multiple files open as tabs in order (first tab active at the end). `--version`/`-V`, `--help`/`-h`. Unknown options exit 2; `-` is a literal filename (not stdin); there is no `--` separator. Needs stdin/stdout TTY (else `needs a terminal`, exit 1). Fatal errors print message+stack trace exit 1; internal Defects exit 70.
- Startup with no files shows the splash (recent files, ASCII logo, hints). With file arguments it opens them directly; failed opens are skipped; if none open a blank tab is added.

### 14.2 Configuration and paths

One config file: `$XDG_CONFIG_HOME/cerys-edit/config.toml` (default `~/.config/cerys-edit/config.toml`), read only at startup. `:config` creates a starter file pointing to `apps/editor/docs/configuration.md` and opens it in a buffer. Missing file/keys = defaults. Bad TOML, unknown keys, wrong types/ranges are reported at startup and kept in `:messages`; each bad value falls back individually (bad TOML falls back to all defaults with one error). Changes take effect next start.

| Key | Type / default | Meaning |
|---|---|---|
| `indent_width` | int ≥1, `4` | Spaces per indent (`>`, `<`, auto-indent, Backspace in leading space) |
| `tab_width` | int ≥1, `4` | Display width of tab |
| `auto_indent` | bool, true | Keep indent; one level more after line ending in `:` |
| `auto_pair` | bool, true | Insert matching closer for `()[]{}""''` |
| `trailing_newline` | bool, true | Default final-newline for new/empty buffers (existing files keep their own) |
| `max_undo` | int ≥1, `1000` | Undo steps kept per buffer (oldest dropped) |
| `show_line_numbers`, `show_indent_guides`, `show_hud` | bool, true | Gutter/indent guide/HUD (mode, extension, clock, time on tab) |
| `scroll_margin` | int ≥0, `5` | Horizontal column margin (vertical scrolling keeps the cursor row in view) |
| `splash_animation` | bool, true | Retained legacy setting; splash draws at once (no effect) |
| `theme` | string, `"editor"` | Initial theme: `editor`, `editor-light`, or any catalog id (`moonsilk`, `graphite`, `parchment`, `widow`, etc.). Explicit value wins over saved global theme |
| `theme_sync` | bool, true | Ctrl-T publishes `theme.changed` and follows other apps when true; false = local-only |
| `ignorecase`, `smartcase`, `incsearch` | false, false, true | Search case behavior; `smartcase` only with ignorecase; live preview while typing pattern |
| `autoread` | bool, true | Reload unchanged buffer when file changes on disk (one undo step); modified buffer always asks |
| `file_check_interval` | int ≥0, `2` | Seconds between external change checks (0 = focus/tab-switch/:checktime/:w only) |
| `max_recent_files`, `max_recent_display` | int ≥0, `20`, `8` | Recent list cap (0 keeps none); count shown on splash |
| `terminal_height` | int ≥3, `10` | Shell pane rows |
| `file_finder_width` | int ≥10, `30` | Finder columns (effective min 12 and only if editor area leaves ≥10) |
| `subprocess_timeout` | int ≥0, `30` | Retained legacy setting, unused |
| `clipboard` | `"off"`/`"yank"`/`"all"`, `"off"` | off: only `"+`/`"*`; yank: plain yanks copied; all: every yank/delete copied and `p` reads clipboard first |
| `osc52` | bool, false | Copy through terminal OSC 52 when no clipboard tool (max 100 KB; never reads via OSC 52) |
| `sensitive_paths` | list, see below | Files never auto-copied/journaled/persisted/recent/sent by editor. Setting replaces defaults, so include them if wanted |
| `swap_journal` | bool, true | Crash-recovery journal of unsaved edits |
| `swap_max_mb`, `swap_max_age_days` | int ≥1, `32`, `7` | Compact to snapshot at max MB; leftovers older than days deleted if owner pid dead |
| `persistent_undo` | bool, false | Keep undo history across sessions (holds deleted text; opt-in) |
| `persistent_undo_max_steps`, `persistent_undo_max_age_days` | int ≥1, `1000`, `30` | Steps per file; unused histories deleted |
| `[agent]` `enabled` | bool, true | false disables `<C-a>` and `:cerys` |
| `[agent]` `command` | string, `"cerys"` | Terminal agent command launched inside the Cerys panel (must be `cerys`, which supports the editor socket protocol on fd 3) |
| `[agent]` `args` | list, `[]` | Arguments |
| `[agent]` `allow_remote` | bool, false | Allow buffer text to reach a non-local model (otherwise no text unless agent reports local) |
| `[agent]` `keys`, `ex` | bool, true | Allow agent to send keys / run ex commands (never can quit editor) |
| `[agent]` `max_sync_bytes` | int ≥0, `8388608` | Larger buffers become on-demand reads only |
| `[agent]` `review` | bool, true | Edits arrive as accept/reject hunks |
| `[agent]` `save_accepted` | bool, true | Write file after all hunks decided if no pre-existing unsaved changes |
| `[agent]` `panel` | `"right"`/`"bottom"`, `"right"` | Panel placement |
| `[agent]` `panel_size` | int ≥10, `70` | Panel width or height (layout clamps to fit) |

`sensitive_paths` defaults: `[".env", ".env.*", "*.key", "*.pem", "id_rsa*", "id_ed25519*", "*secret*"]`. A pattern with `/` matches the whole path, otherwise the basename; shell globs (`*`, `?`, `[...]`) are supported, `*` can cross `/`. Both the path as named and the symlink-resolved target are checked.

Custom keybindings can also be added in `config.toml` under `[keys.normal]`, `[keys.visual]`, and `[keys.insert]` (for example, `'<Space>s' = "ex:s/.../"` — note that visual `ex:` bindings do not auto-prepend `'<,'>`).

**Environment variables**

| Variable | Effect |
|---|---|
| `XDG_CONFIG_HOME`, `XDG_STATE_HOME`, `XDG_RUNTIME_DIR` | Config (`cerys-edit/config.toml`), private state (`cerys-edit/`), default kernel socket dir (`cerys-desktop/cerysd.sock`) |
| `THEME_CATALOG` | Absolute catalog path (`shared/themes/catalog.v1.json`); otherwise walk up from binary/cwd up to 10 levels, then `$XDG_CONFIG_HOME/theme/catalog.v1.json` |
| `THEME_SYNC` | `0`/`false`/`no`/`off` forces local-only theme (effective sync = config `theme_sync` AND env not false) |
| `CERYS_APP_SOCKET` | Kernel Unix socket for theme bus and handoff |
| `CERYS_APP_REPO`, `CERYS_APP_IDENTITY`, `CERYS_APP_HUMAN` | Handoff repo root, identity seed path, human id (`human:` added if absent) |
| `CERYS_EDIT_AGENT_FD=3`, `CERYS_EDIT_AGENT_PROTOCOL=2` | Set only for the Cerys child (private socketpair); stripped from shell/other children |
| `SHELL` | Shell pane command (fallback `/bin/sh`) |
| `COLORTERM`, `TERM` | Colour depth: truecolor if `COLORTERM=truecolor/24bit` or certain TERM values; `256` → 256; `linux`/`vt100`/`dumb` → 16; default 256 |
| `WAYLAND_DISPLAY`, `DISPLAY` | Clipboard tool selection: `wl-copy`/`wl-paste` → `xclip` → `xsel`; macOS `pbcopy`/`pbpaste` |
| `CERYS_EDIT_TERMINAL=1` | Set inside the shell pane |

**State files** (owner-only dirs `0700`, files `0600`, forced regardless of umask):

- `$XDG_STATE_HOME/cerys-edit/recent.json` — recent paths, capped, sensitive skipped, atomic writes.
- `$XDG_STATE_HOME/cerys-edit/swap/<sha256(path)[:32]>.jsonl` — crash journal (`.recover.jsonl` when stale; older `.recover-<mtime>.jsonl` kept beside it); header + edit entries / compact snapshots; created first edit; deleted on save/tab close/normal exit; compacted at `swap_max_mb`; old dead-pid leftovers cleaned after `swap_max_age_days`.
- `$XDG_STATE_HOME/cerys-edit/undo/<hash>.json` — persistent undo tree (opt-in; written on successful save; discarded on size/mtime/hash change or corruption; pruned to steps/age limits).
- `$XDG_STATE_HOME/theme/current.json` (shared) or `local-editor.json` (local-only) — global/local theme id; unlike other editor state, this lives under `theme/`, shared with Cerys Desktop.
- Config file under `$XDG_CONFIG_HOME/cerys-edit/config.toml`.

Nothing else is persisted: no logs, command/search history, caches, telemetry, crash reports or update checks. Shell/panel scrollback, registers, finder listing, undo/search state, agent transcript live in memory only.

### 14.3 Keys, modes and editing features

The full key reference is in `apps/editor/docs/keys.md`; here is the complete operator's summary.

**Modes:** Normal, Insert, Visual (char `v`, line `V`, block `Ctrl+V`), Command (`:`), Search (`/` `?`). Status bar and HUD show current mode. Counts multiply (`3dw`, `d3w`, `3.`), `0` is a motion unless in a count. Operator-pending: `d` delete, `c` change, `y` yank, `>` indent, `<` dedent, then any motion or text object; doubled works on whole lines (`dd`, `cc`, `yy`, `>>`, `<<`). `.` repeats the last text-changing command (with count override; visual operations repeat selection size; `"1p..` style shifts numbered delete register).

**Movement/search (normal):**

| Keys | Action |
|---|---|
| `h j k l` / arrows | Left/down/up/right (arrow left/right wrap; `j`/`k` remember desired column; `$` sticky end) |
| `w b e` | Word motions (`w` at line end stays on line; `cw` behaves like `ce`; WORD exists as text object `iW`/`aW`) |
| `0` `^` `$` / Home End | Column 0 / first non-blank / line end |
| `gg` `G` `N%` | First/last line, line N, percent through file |
| `f{c} F{c} t{c} T{c}` `;` `,` | Find/till char; repeat/reverse |
| `%` | Matching bracket across lines (`N%` percentage when count) |
| `Ctrl+D` `Ctrl+U`, PgDn/PgUp | Half page / page |
| `/pat<CR>`, `?pat<CR>`, `n`, `N` | Regex search forward/back; next/previous (respects direction) |
| `*` `#` `g*` `g#` | Word under cursor search with/without word boundaries; count selects nth; sets direction |
| `<Esc>` | Clear search highlighting (also resets query/pattern in this build) |
| `/find/repl/g`, `/find/repl/gc` | Quick replace-all / confirm each from search prompt (exactly 3 unescaped `/` parts, flag `g`/`gc`) |

Not implemented: `{`/`}`/`H`/`M`/`L`/`(`/`)` motions, `W`/`B`/`E` motions (only `w`/`b`/`e` are bound; WORD exists as text object `iW`/`aW`), marks/jumps/macros (`m`, `'`, `q`, `@`), visual paste/search/block multi-insert, split windows, folding, Vimscript/Lua/Python plugins (planned), `:set`, `:r`, and `:!` shell filter.

**Editing:** `i a I A gI` insert (before/after/first nonblank/end/column 0); `o O` open line below/above (auto-indent, `o` adds a level after `:`); `x X Del` delete char; `s S` substitute char/line; `C D` change/delete to end; `Y` yank line; `r{c}` replace `count` chars (`r<CR>` splits; count too large no-op); `J`/`gJ` join with/without added space; `~` switch case (`ß` unchanged since swap is multi-char); `p`/`P` put after/before (count repeats linewise/block/charwise); `u`/`Ctrl+R` undo/redo (cursor returns to change start; undo is a tree, old branches kept). Insert session and whole `:s` are one undo step. `<Esc>` in insert steps cursor left; auto-pairs skip/delete pairs; `<BS>` inside leading spaces removes one indent level, at col 0 joins previous line; `<CR>` keeps indent + one level after `:` and drops untouched auto-indent; bracketed paste inserts verbatim in one undo step with no auto-indent/pairs.

**Text objects** (after operator or in visual): `iw/aw`, `iW/aW`, `is/as`, `ip/ap`, `i" a" i' a' i\` a\``, `i( a( ib i)`, `i{ a{ iB i}`, `i[ a[ i]`, `i< a< i>`, `it at` XML/HTML tag. Counts select outer levels (`d2i(`).

**Visual:** `v`/`V`/`Ctrl+V` switch/leave; motions and text objects extend/grow; `d/x` delete; `c` change; `y` yank; `>`/`<` indent/dedent; `:` opens `'<,'>` range; `<Esc>` leaves. `.` repeats visual operation. Visual block operates as rectangle; `c` deletes block and inserts at top-left. No visual `p`, `r`, `~`, `u`, `I/A`, `gv`. Right after visual, `'<`/`'>` marks are set for ex ranges.

**Registers:** `""` last delete/yank; `"a`–`"z` named (`"A`–`"Z` append); `"0` last yank; `"1`–`"9` line/multi-line delete history; `"-` small within-line delete; `"_` black hole; `"+` system clipboard; `"*` primary selection; read-only `"/` last search, `"%` current path, `":"` last ex command. `:reg`/`:registers`/`:di` displays internal copies only (never reads system clipboard; line joins shown as literal `^J`; content truncated 200 runes). Clipboard tools receive text on stdin only, 2 s timeout; OSC 52 copy only if enabled; no clipboard tool lookup until first use. **Known limitation:** automatic clipboard sync (`clipboard="yank"`/`"all"`) is not currently suppressed for `sensitive_paths`; keep `clipboard="off"` (the default) and use explicit `"+` when editing secrets.

### 14.4 Ex commands and ranges

Command prompt: Enter runs, Backspace deletes/cancels empty, Esc cancels, pasted newline truncated. Ranges `N`, `.`, `$`, `%`, `'<,'>`, `'x` marks (only `<`/`>` populated), offsets (`+`, `-`, `.+3`), comma or `;` (second relative to first); reversed range silently swaps; out-of-range with command gives `E16`; lone address clamps to last line.

| Command | Action |
|---|---|
| `:w`, `:w!` | Write active tab; refuses if changed on disk (`:w!` overwrites; file-deleted is recreated) |
| `:w NAME` | Write copy (unnamed buffer takes name; existing named target hitting conflict is an edge case; `:saveas` is safer) |
| `:saveas NAME` | Write and rename buffer/tab |
| `:q`, `:q!`, `:qa`, `:qa!`, `:qall`, `:qall!` | Quit current/all; `!` discards unsaved; last tab cannot be `:tabc` closed |
| `:wq`, `:wq!`, `:x`, `:x!` | Write+quit (`:x` writes only if modified); `:wq` refuses if other tabs modified (`:wqa` saves all, `:qa!` discards) |
| `:wa`, `:wall`, `:wqa`, `:wqall`, `:xa`, `:xall` | Write/save all; quit all |
| `:e` / `:e!`, `:edit` | Reload current (refuses modified without `!`), reloads undoable |
| `:e NAME` | Open file or switch to existing tab |
| `:tabnew [NAME]`, `:tabnew!` | New blank tab / new tab with file (always new tab even if already open) |
| `:tabn`/`:tabnext`, `:tabp`/`:tabprev`, `:tabc`/`:tabclose` (`!`) | Tabs |
| `:checktime`/`:checkt` | Check all files for external changes |
| `:config` | Create/open config file |
| `:recover`/`:rec`, `:discard` | Restore/delete crash journal (must be prompted for this file) |
| `:reg`/`:registers`/`:di`/`:display`, `:messages`/`:mes` | Pager lists (any key closes) |
| `:s`/`:substitute` | See below |
| `:[range]d [x]`, `:[range]y [x]`, `:[range]>`, `:[range]<` | Delete/yank/indent/dedent lines into register x |
| `:N`, `:N,M` (address only) | Move cursor to line / last addressed line first nonblank |
| `:term`, `:terminal`; `:term hide`; `:term stop` | Shell pane show/focus, hide, terminate |
| `:cerys`/`:agent [sub]` | Cerys panel: no args show/focus/start; `hide`, `show`, `stop`/`quit`, `restart`, `ptt`/`listen`/`talk`, `voice`, `wake`, `mute`; any other text is typed into her REPL as a line |
| `:accept`/`:reject`, `:accept!`/`:acceptall`, `:reject!`/`:rejectall`, `:hunks` | Review Cerys proposals at cursor/all/list |
| `:handoff [TOOL]`, `:ho [TOOL]`, `:handoff! [TOOL]` | Send selection/whole buffer to `redact` via kernel approval; see §14.9 |

Only exact aliases implemented work: `:write`, `:quit`, `:xit`, `:exit`, `:read`, `:tabe`, `:tabedit`, `:wall!` and similar Vim spellings are not recognized for users (though the agent blocklist includes them). `:help`, `:set`, `:!`, `:sh` are not implemented.

**Search patterns and substitute:** Python `re` syntax plus Vim `\<`/`\>` word boundaries and `\c`/`\C` case override anywhere (last wins). Matches never cross line breaks. Supported beyond basics: inline flags `x`, `a`, `u`; named groups ASCII; comments `(?#...)`; anchors `^`/`$`, `\A`, `\Z`/`\z`; octal/hex escapes; `\p{...}`/`\P{...}`; rejected: backreferences, atomic groups, possessive quantifiers, conditionals, some lookarounds inside counted repeats, repeat counts >32767, POSIX classes. `ignorecase`/`smartcase` apply (`smartcase` only with ignorecase; uppercase not after backslash makes case-sensitive). `incsearch` previews while typing and restores cursor on Esc. Search query/pattern resets on tab switch and on `clear_search`.

`:s` form: `:[range]s<delim>pattern<delim>replacement<delim>flags`, any punctuation delimiter (unescaped parts; >3 → E488). Flags: `g` all matches per line, `c` confirm (`y` yes, `n` no, `a` all rest, `q` quit; session is one undo step), `i`/`I` case, `n` count only (prints count, sets search, no edit), `e` no error if none, `&` accepted but ignored. Any other flag `E488`. Bare `:s` repeats last pattern+replacement (no flags); empty pattern reuses last search; no previous gives E35. Replacement: `\0`/`\g<0>` whole, `\1`–`\9` groups, `\g<N>`/`\g<name>`, `\n` newline, punctuation escapes preserved. Whole substitute is one undo step; cursor ends at first nonblank of last changed row; notification `N substitution(s) on M line(s)`. **Quirk:** in confirm mode only `y/n/a/q` are intercepted; other keys can fall through to normal-mode commands while confirmation remains.

### 14.5 Files, formatting, external changes, undo and crash recovery

- **Line endings/encodings:** preserves existing LF/CRLF, mixed endings (round-tripped exactly), UTF-8, UTF-8 BOM (`utf-8-sig`), latin-1 fallback for invalid UTF-8 (saving latin-1 refuses chars >U+00FF), final newline (existing file keeps its own; new/empty uses `trailing_newline`; empty buffer with trailing newline writes one newline). Binary detection: NUL in first 8 KiB refuses (`binary file, not opened`). Only `\n` splits lines; lone `\r` stays in text.
- **Atomic save:** normal save resolves symlinks (writes target, keeps link, dangling link target created), writes temp file in same directory (0600), fsyncs, copies existing mode/owner (new files `0666 & ~umask`), atomic rename, fsync dir. Hard-linked existing files (`nlink>1`) are written in place (non-atomic) so all links update. Sets `fileformat notes` in write message (`utf-8-sig`, `latin-1`, `CRLF`, `mixed line endings`, `no final newline`).
- **External changes:** checked on focus-in, every `file_check_interval` s, tab switch, `:checktime`, and before `:w` (normal mode only). Unchanged files with identical content just update signature. Unmodified buffers with `autoread` reload differing lines as one undoable step (`u` undoes it) preserving cursor; modified buffers (or `autoread=false`) prompt: `l`/`L` load (one undo step), `k`/`K`/Esc keep yours and acknowledge disk signature. Deleted file warns buffer kept; `:w` recreates. `:w` refuses when disk changed unless `:w!` or unmodified identical buffer.
- **Undo tree:** undo/redo keeps branches; undo/redo cursor lands at change start (or first nonblank of changed row if cursor far); no-op edits don't create revisions or discard redo; `:undojoin` API exists but no ex command; max undo steps pruned oldest.
- **Crash journal:** on by default for named non-sensitive files. First edit creates journal (mode 0600); bulk/oversized edits compact to a snapshot (`swap_max_mb`), preserving subsequent edits; save/tab close/normal exit deletes. On reopen after crash: `:recover` (restores all entries as one undo step; verifies disk signature/text hash before applying) or `:discard`; if file changed on disk incompatibly, recover refuses explaining. Opening a file with another live PID's journal warns `"path" is open in another editor (pid N)` and doesn't journal here. A crash before deciding keeps older leftover as `.recover-<mtime>.jsonl` and says where.
- **Persistent undo:** off by default. Enable `persistent_undo=true`; only named non-sensitive files; loaded on open if size+mtime+hash match and tree intact (else file deleted); written after successful save; keeps branches, cursor, origins; pruned to `persistent_undo_max_steps`; old files deleted after age limit. Sensitive files never journaled, never persistent-undo, never recent, never sent to Cerys by editor.

### 14.6 Panes, finder, shell, mouse, splash and HUD

- **Tabs:** tab bar on row 0; modified tabs are prefixed `●`; `[new]` marks unnamed buffers. Opening an existing path switches to its tab (`:e`); `:tabnew` always opens a new tab. Switch tabs with `gt`/`gT` or `:tabn`/`:tabp` (tab switching is keyboard/command-only; mouse clicks work in text, panes, the finder, and review buttons). Closing the last or modified tab with `:tabc` refuses unless `!` is passed.
- **Shell pane (`Ctrl+\` or `:term`):** real PTY running `$SHELL` (fallback `/bin/sh`) in cwd, xterm-256color + truecolor, in-memory 2000-line scrollback and VT emulator (cursor/erase/scroll regions/alt screen/SGR truecolor/DEC line drawing/wide chars/OSC titles/cursor reports/resize SIGWINCH; no mouse reporting to child programs). `Ctrl+\` hides/shows; shell keeps running. While shell focused all keys go to shell (including Ctrl+A, Ctrl+C, Ctrl+D), except Ctrl+T global theme and Ctrl+\ hide. Shift+PgUp/PgDn or wheel scroll history; new output returns live. `exit` closes pane with exit status message. Shell gets no buffer text, no agent fd, no agent socket; `TERM/COLORTERM/COLUMNS/LINES` set; `CERYS_EDIT_TERMINAL=1`.
- **File finder (`Ctrl+F`):** right panel, folder browser with `../`, dirs first; keys `j/k`/arrows, PgUp/PgDn, Enter/`l`/Right open/enter, `h`/Left parent, `.` toggle hidden, `r` re-read, `/` fuzzy find under cwd, Esc end query/return focus, Ctrl+F hide. Fuzzy walk skips `.git .hg .svn node_modules __pycache__ .venv venv .mypy_cache .pytest_cache .tox nimcache target dist build`, skips dot files/dirs unless hidden toggled, skips symlink dirs, max 100,000 files, 500 shown hits; matcher is subsequence with smart case, path/boundary/camel/consecutive scoring, DP then greedy fallback, sorted score/length/input order. Finder listing is memory-only.
- **Mouse:** SGR mouse press/drag + wheel. Click text moves cursor in normal/insert; click panel/term/finder focuses; click review bar buttons accepts/denies; clicking text returns focus to editor. Wheel scrolls text 3 lines (cursor moves only if it would leave viewport), panel/term history 3 lines, finder selection ±1. Shift-drag for terminal selection (most terminals bypass mouse reporting when Shift held). Needs terminal SGR mouse support; tmux `set -g mouse on`.
- **Splash:** shown only when started with no files: logo, hints, recent files (up to `max_recent_display`), footer. Keys `1`–`9` open recent if present (an unassigned digit is consumed and keeps splash); Enter/Space/Esc blank buffer; `q` quit; Ctrl+F file finder; any other key closes splash and is handled in editor (`:` opens command, `i` starts insert). `splash_animation` ignored.
- **HUD:** top-right box when `show_hud` and not splash/pager: mode label in mode colour, file extension (or `txt`), local clock `HH:mm`, elapsed time on current tab (`Ns`/`Nm`/`NhMm`, reset on tab switch). Hidden if it doesn't fit; wakes only when text changes. Status bar shows latest message for one key (errors full-row red) or `-- MODE --`, confirm/match info, path relative to cwd/home with `[+]` if modified, `Cerys: N to review`, and `Ln R, Col C` where Col is display column+1.
- **Layout precedence:** agent panel right/bottom (clamped to fit); finder takes right column when space; terminal pane sits under text if height ≥2 and text area ≥4 rows; if a focused pane loses all space (tiny window), focus returns to editor; HUD hides if no room.
- **Recent files:** saved newest-first, deduped, capped; sensitive skipped; failure ignored.

### 14.7 Syntax highlighting, colours, themes and shared theme bus

- **Languages highlighted:** Python (`.py`), C (`.c`, `.h`), C++ (`.cpp .cc .cxx .hpp .hxx .hh`), Rust (`.rs`), JavaScript/TypeScript (`.js .jsx .mjs .cjs .ts .tsx`); everything else normal text. Token roles: `normal keyword string comment number builtin decorator definition function bool`; language keywords/definitions/builtins/booleans lists; block comments `/* */`, Python triple-quoted strings, Python f-strings, Python decorators `@app.route`, C preprocessor `#include`-style decorator, numbers with bases/decimals. No raw-string special handling, no template `${}` in JS, etc.
- State cached per line; edits invalidate from changed row; jumps >1000 lines resync from 1000 lines above with a window cache (may miss multi-line construct opened above that point, Vim-like). Display width handles tabs, Unicode wide/combining, grapheme clusters, control chars drawn `·`; motions/cursor columns count code points; mouse/status use display columns.
- **Themes:** built-in `"editor"` (dark) and `"editor-light"`, plus 12 palettes from `shared/themes/catalog.v1.json` in `Ctrl-T` order (**moonsilk**, **graphite**, **parchment**, **dark**, **neon**, **stardrift**, **nullroute**, **phosphor**, **fernlight**, **redline**, **widow**, **nightglass**).
  - `Ctrl-T` cycles themes, saves to `$XDG_STATE_HOME/theme/current.json` (0600), and publishes `theme.changed` over the kernel bus so Cerys Desktop follows (polls roughly once per second).
  - Set `theme_sync = false` in `config.toml` or `THEME_SYNC=0` to keep the editor theme local (`local-editor.json`). Explicit `theme` in `config.toml` overrides the saved theme at startup.
- **`[colors]` overrides:** names `normal keyword string comment number builtin decorator definition function bool line_number line_number_current status status_mode tab_active tab_inactive search search_current visual indent_guide indent_active match_pair error panel_title panel_border hunk_add hunk_delete hunk_current agent_edit`. Values: optional fg (`#rrggbb`/`default`), optional `on` bg, optional attributes (`bold dim italic underline undercurl reverse strike`). Bad names/values ignored with config error. **Quirk:** overrides are applied once at startup; cycling theme with Ctrl-T or following another app's theme replaces colours with the catalog theme and does not reapply overrides until restart.
- **Colours depth:** truecolor if `COLORTERM=truecolor/24bit` or certain terminals (`xterm-kitty`, `xterm-ghostty`, `wezterm`, `alacritty`, `foot`, TERM containing `direct`); else 256 if TERM mentions 256; else 16 (`linux`, `vt100`, `dumb` → 16; default 256). Nearest xterm-256/16 mapping; undercurl only truecolor (else underline); underline colour truecolor only. Synchronized-update output, diff rendering, cursor shapes (block normal, bar insert), alternate screen, bracketed paste, focus events, SGR mouse, restore on exit.
- **HUD/status colours** derive from theme roles; theme catalog gate `scripts/check-themes.sh` also verifies WCAG AA contrast in both Python/Nim loaders and Ctrl-T sync via kernel bus.

### 14.8 Cerys inside the editor

- **Start:** the editor runs `[agent] command` (default `cerys`) in a PTY in the project root, with `CERYS_EDIT_AGENT_FD=3` and `CERYS_EDIT_AGENT_PROTOCOL=2`, plus an AF_UNIX socketpair on fd 3 for JSON-RPC 2.0 NDJSON (Editor Agent Protocol v2; see `apps/editor/docs/agent-protocol.md`). Any terminal program works; if it ignores the protocol, the panel is just a terminal (`terminal only (no editor bridge)`). `<C-a>` shows/focuses/starts her; `<C-a>` again returns to editor; `:cerys` starts/focuses; `:cerys restart|stop|hide|show`; `:cerys TEXT` types a line to her; F9 push-to-talk and voice subcommands forward `agent/voice {ptt|voice-toggle|wake-toggle|stop}`. While panel focused, scroll PgUp/PgDn/wheel, all other keys go to her PTY (including Ctrl+C to interrupt), F9 goes to her, Ctrl-T global theme still works.
- **Handshake:** editor sends `initialize {protocolVersion:2, client, root, privacy:{allowRemote, sensitivePaths}, capabilities}`; agent replies `{name, version, model:{name, local}}`. Missing/false `model.local` withholds buffer text unless `allow_remote=true`. Before initialized requests get `-32004`.
- **What she sees:** full mirror of open buffers (including unsaved text) for full-access docs, current mode, active doc, cursor, inclusive selection (`char`/`line`/`block`), modified doc ids, tab order/active index, pending review count, terminal/panel visibility/focus, command line; sensitive files and buffers >`max_sync_bytes` are never sent text (on-demand access for oversized, `none` for sensitive/non-local). Version increments on every edit (typing, undo/redo, substitute, accepted agent hunk). Large change bursts resync via fresh full `didOpen`.
- **Driving the editor:** editor-only tools available to her only while bridge is attached: `open_file`/`new_tab`, `switch_tab` (next/prev/number/path/name), `close_tab` (refuses unsaved unless forced), `save_file(path?, tab?, force?)` (path = Save As; specific tab), `open_terminal(show|hide|toggle|stop)`, `run_editor_command(ex)`; require idle, refuse sensitive/symlink paths, never allow quitting (`quitBlocked`). `editor/keys` sends Vim-notation keys; `editor/ex` captures messages/pager; both run as one undo step tagged `agent:cerys`, leave normal mode, and are blocked from quit/path-opening commands (`q`, `wq`, `e`, `w`, `r`, `tab*`, `!`, etc.) so she uses dedicated tools instead. Editor files she opens/saves use review rules only for text edits; explicit saves accepted edits write.
- **Review flow:** her text edits arrive as inline diff hunks (red `-` removed, green `+` added, current hunk highlighted).
  - While idle, review keys decide each hunk: `A` accept all, `Y` accept current + next, `r` reject current + next, `R` reject all, `S` skip, `Q` reject remaining (`:accept`, `:reject`, `:accept!`, `:reject!`, `:hunks` also work; top bar buttons are clickable). A 0.6 s grace period after leaving the panel prevents accidental keypresses.
  - Accepted hunks become undoable steps; if you edited those lines in the meantime, the hunk is marked stale and skipped. If any hunk is accepted and the file had no unsaved changes beforehand, the file is saved automatically (`save_accepted`). Rejected hunks stop Cerys and ask what to change. Set `[agent] review = false` to apply edits directly without review.
- **Limits/privacy:** she can type/send keys/run ex commands like you when `keys`/`ex` are on (default), including opening any non-sensitive path and copying/saving; what those commands show, she sees, also with a non-local model. Sensitive files are never sent, read, opened, saved, edited by `buffer/*`/`open`/`save`/`propose`; the editor refuses `-32001`; she may fall back to her own file tools with their safety rules. She can open tabs/files, save tab as path, show terminal, send keys/ex, but **cannot quit the editor**. Terminal shell gets no buffer text or agent socket; she only sees visibility/running state and can start/stop it (keys in shell are yours). `agent/model` updates access when `/model` switches (Cerys's bridge reports Ollama/local as local, remote API as not local). The protocol runs over a private socketpair, no network/file.

### 14.9 Hand-off and redaction

`:handoff [redact]` sends the current visual/`'<,'>` selection to the sandboxed redaction plugin through the kernel with **one** human approval; `:handoff!` uses the whole buffer; default tool `redact` (only tool today).

Prerequisites: running `cerysd` reachable at `CERYS_APP_SOCKET`/default runtime socket, identity file `~/.config/cerys-desktop/identity.key` (0600, regular, 32-byte hex Ed25519; create with `scripts/cerys-desktop-identity.py init`), repo containing `plugins/runner.py` and `cerys-kernel` (auto-discovered beside binary/cwd or `CERYS_APP_REPO`), and `scripts/redact-bus.py` adapter running.

**Flow:**
1. Capture the selection (char, line, or whole buffer; block selection is refused; non-empty and ≤512 KiB).
2. Request a kernel execution approval bound to the exact redactor command and the SHA-256 hash of the input — **the selection text itself is never placed in the approval request or audit log**.
3. The bar prompts `Cerys approval · redact · N bytes · [y] approve [n/Esc] deny`. Denying records a signed denial and runs nothing; approving signs a single-use Ed25519 receipt and sends the task to `plugin:redact` over the kernel bus.
4. Once `scripts/redact-bus.py` returns the redacted result (up to 120 s timeout) and verifies the buffer hasn't changed, the editor replaces the selection as a single undoable step (`u` undoes it). Try `scripts/handoff-demo.sh` for a guided walkthrough.

**Redaction rules (`plugins/redact/rules.py`):** deterministic offline regex/token scrubber: PEM private key blocks (linear-time scan), JSON quoted secret fields (`password/passwd/pass/api_key/secret/token/bearer`), `key = value` secrets, `Authorization: Bearer`, `Cookie`/`Set-Cookie` lines, URL userinfo `://user:pass@`, JWTs, AWS `AKIA...`, GitHub tokens (`ghp_/gho_/ghu_/ghs_/ghr_/github_pat_`), Slack `xox...`, Google `AIza...`, 32/40/64-char hex, crypt hashes, NTLM. Output format from plugin: `{tool:"redact",entrypoint,mode,input_bytes,output_bytes,changed,redactions,sensitivity:"internal",redacted}`; artifacts stored content-addressed 0600 in kernel store.

### 14.10 Editor troubleshooting

| Symptom | Cause / fix |
|---|---|
| `cerys-edit: unknown option …` exit 2 | Args starting `-` are options unless a file with that literal name exists; no `--` separator; `-` is a filename. |
| `needs a terminal` | stdin/stdout not a TTY. |
| Config errors / setting ignored | Check `:messages`; invalid TOML uses defaults; unknown keys/types/ranges ignored per value; settings only read at startup; `splash_animation`/`subprocess_timeout` do nothing. |
| Colours look wrong/washed | Terminal lacks truecolour: set `COLORTERM=truecolor` or 256-colour `TERM`; tmux may need `terminal-features ,*:RGB`; undercurl falls back to underline in 256/16. `[colors]` invalid role/value reported and ignored. Overrides vanish after Ctrl-T (known quirk); restart to reapply. |
| Theme ignored / sync broken | Explicit `theme` config beats saved; unknown id falls back to `editor`; catalog requires schema 1 + complete palette; missing catalog warns and cycles two built-ins; sync needs `theme_sync=true` AND `THEME_SYNC` not false, kernel socket reachable, shared `$XDG_STATE_HOME/theme/current.json`; local uses `local-editor.json`. |
| `<Esc>` slow in tmux | 25 ms lone-ESC timeout; `set -sg escape-time 10`. |
| External changes not noticed while window switching | Enable focus events (tmux `set -g focus-events on`); timer checks every `file_check_interval` (0 disables); tab switch/`:checktime`/`:w` still check. |
| Prompt `changed on disk and has unsaved changes here` | `l`/`L` reload (undoable), `k`/`K`/Esc keep yours and acknowledge; any other key re-prompts. `:w` refuses until `:w!` or keep; deleted file warns, `:w` recreates. |
| Crash message `unsaved changes from a crash were found` | `:recover` or `:discard`; recovery refuses if disk signature/text changed or buffer dirty; older leftover kept and path shown; crash copy deleted on save/close/exit. |
| `is open in another editor (pid N)` | Another live editor process owns journal; edit/close there; journal not written here. |
| Persistent undo missing | `persistent_undo` off by default; named non-sensitive files only; written on save; discarded on size/mtime/hash mismatch/corruption; age/steps caps. |
| `"+y` no clipboard tool / timeout | Install `wl-clipboard`, `xclip`/`xsel`, or `pbcopy`; or `osc52=true` for copy only (max 100 KB; never reads clipboard through terminal); tools lazily found, 2 s timeout. Sensitive files still can be auto-copied if `clipboard` is yank/all (known gap)—use default `off`. |
| Mouse dead | Needs SGR mouse reporting; in tmux `set -g mouse on`; Shift-drag for terminal selection. |
| Finder panel absent/too small / missing files | Needs width ≥12 and editor leaves ≥10 columns; skips skip-dirs and dotfiles (press `.`), symlink dirs in project walk, caps 100,000 files/500 hits; browse walks symlink dirs; refresh `r`. |
| Shell pane keys / focus | While focused, all keys go to shell including Ctrl+A/C/D; Ctrl+\ hides (shell keeps running), Ctrl+T theme still intercepted; `exit` closes pane; tiny window returns focus to editor; `:term stop` kills. |
| Cerys won't start | `[agent] enabled` must be true and `[agent] command` must point to `cerys` on PATH (not `cerys-desktop`, which does not speak the fd-3 editor bridge); errors appear in the panel/`:messages`. A terminal-only panel means the launched program ignored `CERYS_EDIT_AGENT_FD=3`. |
| Cerys sees no buffers | Model reported non-local or didn't say (withhold unless `allow_remote=true`), sensitive path, or buffer >`max_sync_bytes` (on-demand read via `buffer/read`). Check panel title/model and `:messages`; `cerys` bridge reports Ollama/local as local, remote API as not. |
| F9 says not connected | Editor F9 sends `agent/voice ptt` only after bridge initialized; `:cerys ptt/voice/wake/mute` errors if not connected; F9 inside panel is sent to her terminal. |
| Review keys don't work | Lock waits for idle normal mode; typing grace 0.6 s after panel/shell swallows keys; only review keys + scroll + review bar clicks work; stale hunk can't be accepted; `review=false` skips review. |
| Handoff fails | Needs char/line/whole non-empty selection ≤512 KiB (block refused), running `cerysd`, identity key 0600 regular 32-byte hex, repo with `plugins/runner.py`, adapter `redact-bus.py` running (120 s timeout), unchanged selection/tab until reply; `y/Y/Enter` approve, `n/N/Esc` deny; only `redact` tool exists. |
| `Can't insert the result… selection changed` | Buffer/tab or selection changed while waiting; undo and handoff again. |
| HUD/status missing | `show_hud=false`, splash, pager, or too narrow; recent message replaces status for one key; `:messages` cap 200. |
| `:wq` refuses / last tab | Other tabs modified → `:wqa` or `:qa!`; last tab can't `:tabc`; use `:q`; `:w` on unnamed buffer needs name; `:w NAME` to existing path may conflict (use `:saveas`/`:w!` edge); `:w! NAME` alias not recognized. |
| `:saveas`/rename issues | Existing target may hit diskChanged conflict for unnamed buffer edge; use `:w!` or pick new name. |
| `:e` refuses unsaved changes | `:e!` discards; `:e` reloads only unmodified or refuses. |
| Pager/`:messages` closes instantly | Any key closes pager; capture only via agent `editor/ex` returning lines. |
| Terminal too old/limitations | No truecolor? see colours. Insert counts like `3i` ignored; no marks/macros/splits/folds/plugins/`:set`; visual block `c` inserts once top-left; `ex:` visual keybind doesn't auto-prepend `'<,'>` (`<Space>s = "ex:s/.../"` acts on cursor line unless range included). |
| Startup/theme errors | Check `:messages`; `theme = "x"` unknown falls back to editor; `[colors]` bad values ignored; startup option `--version` works without TTY. |

---

## 15. Kernel, contracts, shared state, plugins and add-ons

> **Note for everyday users:** You rarely need to interact with these internals directly — Cerys Desktop and `install.sh` manage them for you. This chapter gives a concise overview of how the security kernel, plugins, and shared state work, plus troubleshooting for state/sandbox errors. For low-level RPC schemas, Nim FFI details, and contract internals, see `cerys-kernel/README.md`, `contracts/README.md`, and `docs/ARCHITECTURE.md`.

### 15.1 Kernel (`cerys-kernel/`, Nim)

The kernel is a small Nim daemon (`cerysd`) that sits between untrusted tools/plugins and your computer. It runs with no Python inside it (`scripts/check-boundary.sh`) and enforces single-use approvals, capability tokens, process sandboxing, a tamper-evident audit trail, a message bus, content-addressed artifacts, and an entity graph over a local Unix socket (`$XDG_RUNTIME_DIR/cerys-desktop/cerysd.sock`).

**Building and testing:**

```bash
cd ~/cerys/cerys-kernel
mkdir -p bin && nim c -d:release -o:bin/cerysd src/cerysd.nim
../scripts/check-kernel.sh
```

`cerys-desktop` starts `cerysd` automatically when needed (logging to `~/.local/state/cerys-desktop/daemon.log`, capped at 1 MiB) and allows only one daemon per state directory (`cerysd.lock`).

**What the kernel manages (under `~/.local/state/cerys-desktop/`):**

- **Single-use approvals & capability tokens:** risky actions (such as plugin execution or scoped network runs) require a human-signed Ed25519 approval receipt bound to the exact command, environment, and inputs, and each receipt can only be consumed once. Helper scripts: `scripts/cerys-desktop-identity.py init|show` and `scripts/cerys-desktop-capability.py mint|revoke`.
- **Plugin sandbox:** runs approved plugin commands with memory/CPU/file/process limits, isolated network namespace (no network unless explicitly approved), Landlock file confinement (private folders like `~/.ssh`, `~/.gnupg`, browser profiles, and Cerys's own data are hidden), and a seccomp syscall filter (x86_64). Fails closed if Landlock or user namespaces are unavailable (exit code 125 for sandbox setup failure, 126 for network isolation unavailable, 127 for command not found).
- **Tamper-evident audit trail (`audit/`):** append-only hash-chained segments (`trail-NNNN.log`) plus an authenticated tip file (`trail.tip`) that detects edits, deletions, reordering, or tail truncation. When state encryption is unlocked, audit entries are sealed at rest; when locked, structural integrity can still be verified while contents stay unreadable.
- **Message bus, artifacts & entity graph (`kernel.db`, `artifacts/`):** validated bus envelopes (with `cerys-desktop bus forget` to scrub content while preserving audit hashes), SHA-256 content-addressed artifacts (up to 16 MiB), and an entity graph — all sealed at rest when state encryption is enabled and unlocked.

### 15.2 Contracts and bindings (`contracts/`, `bindings/`)

Inter-component message schemas live in `contracts/v0/` (`manifest`, `bus`, `primitives`, `capability`) and generate matching Python (`bindings/python/cerys_contracts/`) and Nim (`bindings/nim/cerys_contracts/`) validators and canonical JSON serializers. Never edit generated bindings by hand; regenerate with `python3 contracts/generate.py` and verify with `scripts/check-contracts.sh`.

### 15.3 Shared Python modules (`shared/`)

`shared/` holds the userland modules shared across Cerys Desktop, the brain, and CLI tools:

- **Version & settings:** `shared/version.py` (`0.7.0`) and `shared/settings.py` (`~/.local/state/cerys-desktop/settings.json` for theme, start tab, fullscreen, and auto-lock).
- **Login & encrypted state:** `shared/auth/` (Argon2id local login gate and session backoff) and `shared/state_crypto.py` / `state_cli.py` / `sealed_json.py` / `sealed_store.py` (optional at-rest encryption and migrations; see §16.3–16.4).
- **Planner, peers & egress:** `shared/planner.py` (calendar/notes + optional desktop reminder timer), `shared/peers.py` (local owner-only mailbox), and `shared/egress.py` (30-day outbound network ledger; see §16.2).
- **Themes, workspace & add-ons:** `shared/themes/catalog.v1.json` (12 WCAG-AA-checked palettes synced via `Ctrl-T`), `shared/workspace/` (tmux/kitty workspace sessions + idle guardian), `shared/daemon.py` (`cerysd` launcher), and `shared/addons.py` (optional local add-on loader under `addons/<name>/`; none ship in this repo).

### 15.4 Plugins (`plugins/`)

Plugins run inside the kernel sandbox via `plugins/runner.py` (reads one JSON request on stdin up to 8 MiB, returns one JSON result line on stdout, with no network or access to private files).

- **Included reference plugin (`plugins/redact`):** deterministically redacts secrets and tokens from text. Used by `cerys-edit`'s `:handoff redact` flow via `scripts/redact-bus.py`, which requires your approval, runs the plugin in the sandbox, stores the redacted artifact, and forgets the raw bus message afterwards.
- Try the full flow with `scripts/handoff-demo.sh`.

### 15.5 Verification scripts (`scripts/`)

Developers and power users can run the repo's verification suites directly (all run in isolated temp folders and never touch real user data):

- `scripts/check-kernel.sh` — Nim safety profile, boundary check, contracts, kernel tests, capabilities, and sandbox checks
- `scripts/check-cockpit.sh` & `scripts/check-cockpit-ui.sh` — desktop gateway tests, UI build, and headless browser smoke test
- `scripts/check-entry-gate.sh`, `scripts/check-state-crypto.sh`, `scripts/check-state-kernel.sh`, `scripts/check-state-store.sh` — login gate, encrypted state, and kernel/SQLite sealing checks
- `scripts/check-egress.sh`, `scripts/check-handoff.sh`, `scripts/check-themes.sh`, `scripts/check-workspace.sh`, `scripts/check-portability.sh` — egress ledger ratchet, editor hand-off, theme contrast/sync, tmux workspace, and portability checks
- `scripts/build-release.sh` — reproducible x86_64 release archive builder (Docker, pinned toolchains, `SHA256SUMS`)

### 15.6 Shared-state troubleshooting and migration notes

| Symptom | Fix |
|---|---|
| `state: state is locked; run cerys-desktop state unlock` | Unlock with `cerys-desktop state unlock` (or log in when login and data share a password) before encrypting, decrypting, or migrating. |
| `store is in use; stop the owning app first` | Stop the app/service holding that SQLite DB before running `cerys-desktop state store --seal/--unseal`. |
| `plaintext store already exists` on unseal | Stop the app and pass `--force` to overwrite; `.enc` is kept on unseal. |
| `store was not resealed` | `state store-run` prints this and exits 2 if re-sealing failed; check disk space/permissions and re-seal manually. |
| `egress row is not authentic` / ledger locked | Unlock with the correct state key. While state is locked, reading fails on sealed rows (and skips legacy plaintext rows), while new rows are dropped and counted in `.missed`. |
| `another cerysd is using <state>` / stale socket | Another kernel daemon is running for that state dir; stop it before starting a second. |
| Sandbox refuses after Ubuntu update / AppArmor | Apply the `bwrap` and `cerysd` AppArmor profiles from §3.1 and §3.4 (`docs/INSTALL.md`). |
| Audit verify reports `structural_ok` true, `content_verified` false | Expected while encrypted state is locked — run `cerys-desktop state unlock` to verify sealed audit contents fully. A hash mismatch or tip error indicates tampering; restore from backup. |
| Workspace `tmux is not installed` / socket dir error | Install `tmux` (or use `cerys-desktop --menu`) and ensure `TMUX_TMPDIR` is an owner-only `0700` folder. |
| Add-on skipped at startup (`... is left out`) | Check `addon.json` name/fields and Python imports; broken add-ons are skipped so core Cerys Desktop keeps working. |

---

## 16. Privacy, security and retention

This section describes what Cerys stores, what leaves the computer, how to verify it and what the protections do not cover. The repository's own promises are tested by `assistant/scripts/test_privacy.py`, `test_net_log.py`, `test_voice.py`, `scripts/check-egress.sh`, `assistant/scripts/check_private.py` and the kernel/editor test suites.

### 16.1 What leaves the computer

Nothing leaves unless you use a feature that requires it:

| Action | Destination | Trigger / control |
|---|---|---|
| Web search words | Search engines queried by your local SearXNG instance | You or Cerys search. DuckDuckGo fallback is **off by default**; only `web_search.fallback = "ddg"` (or `CERYS_WEB_SEARCH_FALLBACK=ddg`) allows fallback after a failed SearXNG query, and the result says so |
| Think Tank search queries | Bing, Google News, DuckDuckGo directly, or Tavily if a key is configured | Only queries you approve, unless `search.ask_first = false` in Think Tank config (never for Ask) |
| Web page / picture address | That site | Cerys opens a page or fetches a picture; Think Tank opens pages found by an approved search |
| Coordinates | Open-Meteo | You shared your location with a message and asked about weather. Coordinates stay with that conversation and would be sent to a remote model only if you switch to one (which asks) |
| Push notification | Your phone browser's push service (e.g. Apple/Google/Mozilla infrastructure) | You enabled notifications. Text is end-to-end encrypted for the phone; the push service sees routing metadata and when a notification is sent |
| Telegram messages | Telegram | You configured Telegram. Telegram keeps a copy; private/local answers stay in the Cerys app and every change waits for a confirmation there |
| Project code and task | Anthropic (Claude Code job) or OpenCode's configured provider | You explicitly start a coding job with that worker; the app warns that the project leaves the machine |
| Whole conversation | A remote model provider | You added a non-local model and switched to it; every switch asks explicitly and the UI marks it not local. Light/local restrictions still apply where documented |
| MCP server address / imported skill URL | That server/site | You configured an MCP server or asked to import a skill from a URL |
| Downloads | GitHub, Hugging Face, Docker registry, PyPI, npm, nodejs.org, nim-lang.org, crates.io | Only when you install a component, a pinned model or a package |
| Network metadata | Every remote host sees your IP; DNS goes to your resolver; requests use a fixed browser-like User-Agent | Any lookup/fetch |

CERYS itself has no telemetry, usage counts, crash reports, update checks or accounts. Third-party CLIs used as coding jobs and MCP servers have their own behaviour outside Cerys's control.

### 16.2 Network log and egress ledger

Every outbound request that carries user content or is launched by first-party reviewed code should append **one row** to the local egress ledger: timestamp, destination, purpose, data class, bytes, task/receipt ids and outcome (`ok`, `error`, `timeout`, `unknown`). It never stores URLs, payload content, credentials or DNS names in file names. A denied connection writes no row because it did not happen.

**Location and retention**

- `$XDG_STATE_HOME/cerys-desktop/egress/YYYY-MM-DD.jsonl`, directory `0700`, files `0600` (default `~/.local/state/cerys-desktop/egress/`).
- Kept **30 days**, at most **60 day-files**; cleanup prunes automatically. Each row is size-capped (8 KiB) and the ledger dir/file must be owned by you and not a symlink.
- **When encrypted state is initialized and locked:** new rows cannot be sealed, so each dropped row appends a single byte to `YYYY-MM-DD.missed` (the file's size is the count). Reading skips legacy plaintext rows and fails if it encounters a sealed row until unlocked (once unlocked, legacy rows are sealed automatically). Nothing private is degraded to plaintext.
- The app's **Home** page and phone **Overview** show recent counts; the Home **Privacy** card summarises what went out in the last days.

**Commands**

```bash
cerys-desktop egress              # newest rows (default 7 segments, 50 rows)
cerys-desktop egress --days 30 --limit 200
cerys-desktop egress --summary    # counts by class, purpose, destination, outcome; shows missed count
cerys-desktop egress --json       # machine-readable
cerys-desktop egress --prune --days 30 --keep 60
```

Row format printed by default: `timestamp`, `destination`, `purpose`, `data_class`, `outcome`, `bytes`, `task or -`.

**What the log cannot see (stated by the project itself)**

- Think Tank runs/councils started by Cerys Desktop appear as a row when a search is approved or an external model run starts; a Think Tank started from its CLI, dashboard or own page writes **no** rows. Standalone Think Tank runs are outside the log.
- A command with an unknown program that names an address is logged as `process:unknown`; a compiled program that never mentions a URL is invisible; local servers reached through a browser page or another program are not visible.
- The static `scripts/check-egress.sh` count covers first-party Python under `assistant/`, `apps/cockpit/`, `shared/`, `plugins/` and `addons/`. It does not scan the Think Tank, Nim, JavaScript or shell scripts. A new call site fails the check until reviewed and given a row.
- The ledger records declarations and launches, not packet captures. Kernel `task.run_net` declarations are not a packet filter.

**Verify it yourself**

```bash
cerys-desktop egress --summary
ls -la ~/.local/state/cerys-desktop/egress
scripts/check-egress.sh
assistant/scripts/run_tests.sh privacy net_log
```

### 16.3 Encryption at rest

Encryption of app state is **opt-in** and separate from the login password. It uses libsodium XSalsa20-Poly1305 (`secretbox`, `SEAL1` magic) with a random 24-byte nonce; the state key is 32 random bytes wrapped under Argon2id (`SEALK2`; moderate cost 256 MiB, 3 passes; older `SEALK1` legacy cost still readable). `encrypt`/`decrypt` file operations never delete the input.

```bash
cerys-desktop state status [--json]
cerys-desktop state init       # create the wrapped key once; asks twice for a new state password
cerys-desktop state unlock     # derive session key; asks for password
cerys-desktop state lock
cerys-desktop state encrypt FILE [--out FILE]
cerys-desktop state decrypt FILE [--out FILE]
```

- The wrapped key lives at `$XDG_STATE_HOME/cerys-desktop/keys/state.key` (0600). The session key lives at `$XDG_RUNTIME_DIR/cerys-desktop/state.key` (0600, memory-backed runtime dir) and disappears on lock/reboot. Use the same password as the desktop login so one login unlocks both, or keep them separate. **Back up the key file and remember the password: without them the data cannot be recovered.**
- On `init` and each `unlock`, existing local data is migrated automatically where supported: Planner notes/calendar, peer mailbox messages, legacy network-log rows and rollback copies. Kernel bus/approvals/audit/graph/artifacts are sealed on unlock when the kernel is running, or via the explicit migration commands below. Migration rollback copies are encrypted (`*.rollback.sealed`), not plaintext backups; a crash can leave a plaintext `.plaintext.bak` temp file—rerun the migration.
- **When a state key exists but is locked**, private stores that support sealing refuse to show content rather than fall back to plaintext. A locked network ledger refuses new rows and counts misses. A keyfile that exists but is locked makes Planner content unavailable instead of looking empty; damage reports the file name and never overwrites/deletes it.
- **Covered:** Cerys Desktop state — Planner calendar and notes, sketchboard, approvals, audit trail, peer mailbox, network-log rows, kernel stores/artifacts (when migrated), app SQLite stores explicitly sealed with `state store`.
- **Not covered:** conversations, memory, notes/files in `~/.local/share/cerys/workspace`, and Think Tank data. They are owner-only files but plaintext unless your disk is encrypted. Use full-disk encryption for those.

**Individual SQLite stores**

```bash
cerys-desktop state store PATH --status
cerys-desktop state store PATH --seal       # stop the owning app first; writes PATH.enc and removes PATH
cerys-desktop state store PATH --unseal     # restore plaintext for the app (--force overwrites existing plaintext)
cerys-desktop state store-run PATH [--cwd DIR] -- COMMAND [ARG...]
```

`state store` takes a consistent SQLite snapshot (`PRAGMA wal_checkpoint(TRUNCATE)`, `BEGIN EXCLUSIVE`), refuses a busy DB, symlink, non-SQLite, foreign-owned file or unsafe permissions, removes stale `-wal/-shm/-journal`, and reports when a crash leaves a plaintext copy behind. `store-run` requires unlocked state; if the store is sealed it unseals it, runs the argv directly (no shell), forwards signals, and always re-seals the DB in `finally` (if re-sealing fails it prints `state: store was not resealed: …` and exits 2 when the child succeeded). `--seal`/`--unseal` need unlocked state; `--status` works locked.

**Migrating existing data**

```bash
cerys-desktop state migrate-mailbox [--apply] [--rollback]
cerys-desktop state migrate-planner [--apply] [--rollback]
cerys-desktop state migrate-kernel [--bus] [--audit] [--approvals] [--graph] [--apply] [--rollback]
cerys-desktop state migrate-artifacts [--apply] [--rollback]
```

Commands without `--apply` show what would change. Rollback requires the state key. Rerun after an interrupted migration.

### 16.4 Login and auto-lock

- Local login is always required for Cerys Desktop (GUI, browser gateway and gated CLI commands). Password hashing is libsodium Argon2id (256 MiB, 3 passes). Minimum length 8; maximum 1024.
- Sessions: 12-hour absolute expiry, 30-minute idle expiry by default; the cockpit's auto-lock can be 5, 15, 30 or 60 minutes in Settings. Failed logins back off progressively up to 60 seconds. Sessions stored owner-only; the raw session marker is readable by same-UID processes.
- `cerys-desktop auth status|login|set-password|lock|reset [--yes]`; `cerys-desktop lock` also locks encrypted state, detaches workspace clients, stops the cockpit and guardian. `auth reset` deletes the login without touching your data (no recovery).
- The cockpit starts locked and shows its own login card. Running `cerys-desktop cockpit` in the terminal only enrolls a login on a machine that has none yet; otherwise the card handles it. `cerys-desktop auth login` unlocks the terminal session for gated CLI commands.

### 16.5 What is kept, for how long and cleanup

Retention is controlled by `[privacy]` in `assistant/config/settings.toml`; cleanup runs when the brain starts and then hourly. Set a `*_days` value to `0` to keep forever (caps still apply). Restart `cerys` after changing settings.

| Data | Default retention / cap | Config keys |
|---|---|---|
| Conversations and coordinates shared in them | 90 days after last use; at most 300 conversations | `conversation_days`, `max_conversations` |
| Photos and files in a chat | As long as their conversation | — |
| Tool log (tool name, arguments/query/command/url up to 200 chars each, total 1000; summary, outcome, timing) | 30 days; 2000 rows | `tool_log_days`, `max_tool_log_rows` |
| Answer-speed/timing history (no words) | 30 days; 2000 rows | `timings_days`, `max_timing_rows` |
| Older versions of notes/files (`workspace/.history`) | 30 days; newest 10 per item | `backup_days`, `backup_versions` |
| Reminders/timers/alarms | 30 days after due; upcoming kept; cap 500 | `reminder_days`, `max_reminders` |
| Pending confirmation cards | 24 hours | `pending_hours` |
| Coding jobs and logs | 30 days after end; cap 100 | `job_days`, `max_jobs` |
| Memory, notes, calendar, files | Until you delete them | — |
| Freedom preset and rules (`~/.config/cerys/freedom.json`) | Until changed | — |
| Engine log (counts/timings only) | Trimmed above 5 MB | `engine_log_max_mb` |
| Strata model history | 90 days in engine file; off by default | `/model history` |
| Voice audio | Memory only on Linux (anonymous memfd); uploads parsed in memory, never a temp file; elsewhere unlinked immediately | — |
| Phone localStorage | Access token, theme, settings, up to 20 unsent messages (24 hours) | — |
| Android | Address/settings; camera photo temporary in app cache until read/next pick/close; recent-apps screenshot blocked (Android 13+; FLAG_SECURE older) | — |
| Think Tank data | Until you delete it (`think-tank/data`, `think-tank/reports`) | — |
| Desktop state | Planner, sketchboard, approvals, audit trail, mailbox, network log until deleted or encrypted & forgotten | — |
| Telegram token/pairing | Until removed/unpaired | — |
| Editor crash journals / persistent undo | Until save/close (crash journal) or age cap (persistent undo, off by default) | Editor config |
| Cerys Desktop desk cache (`~/.cache/cerys`) | Saved chats, prompt history, checkpoints, search cache, screenshots, edit copies, embedding index; each store has its own limit | Desk/settings; screenshots follow tool-log days |

**Forget everything** (phone Settings; also reachable in desktop settings): deletes conversations, photos/attachments, tool log, timings, reminders, pending actions, coding jobs, old versions of notes/files in `workspace/.history`, screenshots, hands audit, scheduled-task output, network log, desk cache, truncates the engine log, clears peer mailbox messages (if enabled and unlocked), and unpairs Telegram. It **keeps** notes, files, memory, scheduled tasks themselves, new project folders, Think Tank data, Cerys Desktop state (Planner, sketchboard, approvals, audit trail), API/model keys and settings (`~/.config/cerys`). Delete or encrypt those separately with `cerys-desktop state` or manual removal. The phone/desktop UI reports what it removed; review the exact confirmation text.

**Retention caveats**

- Voice recordings are never written as files. Speech-to-text receives in-memory audio; on Linux it uses an anonymous `memfd`.
- Tool logs record which tool touched what (arguments truncated), never note/file contents; screenshot retention follows `tool_log_days`.
- The network log stays 30 days / 60 files regardless of `[privacy]` day settings; use `cerys-desktop egress --prune` to trim further.
- Logs/files inside owner-only directories rely on directory permissions (some job logs are `0644` inside a `0700` folder).
- Chat backups (older versions of notes/files) are pruned by hourly cleanup; `assistant/scripts/backup.py` excludes those rollback/history copies.

### 16.6 Secret names and private places

The following names are refused by note/file tools everywhere, matched case-insensitively against every path component, so secrets never reach the model, history, logs or backups (note: `*secret*` also blocks a note titled "secret santa"):

```text
.env  .env.*  *.key  *.pem  *.p12  *.pfx  *.kdbx  *secret*
*password*  *credential*  id_rsa*  id_ed25519*  id_ecdsa*
.netrc  .npmrc  .pypirc
```

Configure more in `[privacy] excluded_names`. Separate rules apply to:

- **Hands (host access):** additionally hides key folders anywhere, hidden entries directly in home not listed in `hidden_allow` (normal app/config dotfiles are allowlisted), names sounding like secrets (e.g. `*private*`, `*wallet*`), and `deny_paths`. Use `not_private` for exact paths that only sound private; keys/secrets inside stay off limits. `~/.local/state/cerys-desktop/planner` is denied to raw file tools because Planner has its own tools.
- **Editor:** `sensitive_paths` (defaults `.env`, `.env.*`, `*.key`, `*.pem`, `id_rsa*`, `id_ed25519*`, `*secret*`) are never journaled, never kept in persistent undo, never automatically copied to clipboard, never added to recent files, never sent to Cerys by the editor, and refused for agent open/save/propose/read. Setting `sensitive_paths` replaces the defaults, so include them if you want them.
- **Cerys's own source:** edits require `/selfedit` (or Free mode's first source-edit approval grants self-edit for the session); deleting files and internet actions still wait.
- **Backups:** secret-named files inside her folder are excluded and listed in the backup report.

### 16.7 Prompt-injection and exfiltration guards

- Text from web pages, files, messages, tool output, other agents, Think Tank motion/lines is fenced/marked as untrusted data in every prompt. The model is told not to follow instructions inside it. Think Tank fences cannot be closed from inside; only the owner's OWNER section is authoritative.
- **Sending guard:** once Cerys has read private data in an answer (files, notes, clipboard, screen, Planner, commands), any tool that sends data out waits for your tap showing exactly what would be sent. This includes web search, page fetch, picture search, opening a URL/app, sending a reminder (because it goes through push), starting a coding job, and MCP calls. Per-call `send_rule.py` checks commands/addresses the user did not name themselves. The guard applies in every preset and ignores an "allow" rule.
- **Planner privacy:** after reading calendar/notes, anything that sends text out waits for a tap showing the outgoing text. Calendar and notes never leave the computer with a search.
- **Telegram:** messages from Telegram are treated as untrusted for actions. Looking tools are allowed to answer, but any change waits for a tap in the Cerys app; tools not on the public/looking allowlists wait; private-looking results are flagged so the answer stays in the app rather than being sent back to Telegram.
- **Web page reader:** refuses private/loopback/link-local addresses after redirects too, and connects to the address it validated (DNS rebinding protection). Fixed browser-like User-Agent; no credentials from URL are forwarded.
- **MCP servers at an address** ask before every use (also for the brain); program servers default to "trust" (follows freedom preset) unless configured confirm/allow/deny. `deny_tools` hides tools; `confirm_tools` always asks for those tools.
- **Kernel plugins:** run in the sandbox without network, private files or dangerous syscalls unless a signed, single-use approval says otherwise. The sandbox fails closed.
- **Self-edit guard:** editing Cerys's own source needs `/selfedit`; in Free mode approving the first source edit grants it for the session; `/selfedit off`/`rollback` available; pre-edit snapshot recorded when repo is clean.
- **No guard stops a model from misunderstanding.** That is why approvals, undo and the sandbox exist. Review cards before confirming.

### 16.8 Threat model: what the protections do and do not cover

**Protected against**

- Somebody on your network or the internet: all services bind `127.0.0.1`; phone access requires allowed Tailscale login *and* bearer token; the model door is loopback + per-tool key only.
- Somebody at an unlocked screen: app login, auto-lock and optional encryption for app state.
- A web page/file giving Cerys orders: untrusted-text framing, exfiltration/sending guard, no direct execution of guarded actions, kernel approvals.
- A command that goes wrong: freedom presets, sandbox for desk/jobs/plugins, undo/checkpoints, hard-floor confirmation.
- A plugin that overclaims: kernel sandbox (no network/private files, limited syscalls, rlimits), single-use approvals.
- Audit tampering: hash-chained segments plus authenticated tip file catch modified/missing/truncated tails.
- A page that points at your local network: page reader rejects private addresses after redirects and pins validated IP.
- Secrets committed accidentally: private-string/secret scanner in pre-commit hooks and CI (working tree and git history).

**Not protected against**

- Another program running as your user: it can do what you can, read state/keys and talk to local services.
- Commands from the phone or by voice are not in the desktop's sandbox (they run as you); that is why they ask first unless you chose Free. Telegram always asks for changes.
- A text-check block outside the sandbox stops accidents, not an intentionally obfuscated program.
- bwrap/sandbox unavailable: careful/moderate commands are confirmed/refused, jobs fail closed; Free mode or `[jobs] sandbox = false` is an explicit opt-out and is named as such.
- `task.run_net` declared endpoints/rate/scope are advisory approval declarations, not packet filtering; a determined program can reach other hosts.
- Conversations, memory, notes and Think Tank data are not encrypted by app state encryption — use encrypted disk.
- The kernel/plugin sandbox requires user namespaces/Landlock; without Landlock a kernel sandbox run is refused unless explicitly opted out (`LANDLOCK`/opt-out documented in kernel code), and Ubuntu AppArmor rules must allow `bwrap` and `cerysd`.
- No external security audit has been performed. Report vulnerabilities privately through GitHub Security → Report a vulnerability, not a public issue.

### 16.9 Checking privacy claims yourself

```bash
ls -laR ~/.local/state/cerys-desktop ~/.local/share/cerys   # what exists and permissions
ss -tlnp                                                    # listeners should be 127.0.0.1 only
python3 -I assistant/scripts/check_private.py --tree        # secrets/private strings in working tree
python3 -I assistant/scripts/check_private.py --history .   # and git history
assistant/scripts/run_tests.sh privacy net_log voice
scripts/check-egress.sh
scripts/check-boundary.sh
```

Editor privacy can be verified with `ls -la ~/.local/state/cerys-edit` and `strace -f -e trace=network cerys-edit FILE` (the editor should open no network sockets; its only agent socket is a private socketpair on fd 3).

---

## 17. Complete configuration reference

This section gathers defaults and locations in one place. Details of what each does are in the relevant sections above.

### 17.1 `assistant/config/settings.toml`

After editing, run `systemctl --user restart cerys` (persona and prompt files are reread each message; engine settings also need `setup_engine.py`/engine restart where noted). Paths in the file are examples from the shipped repo; the installer rewrites paths for a non-`~/cerys` checkout.

**`[server]`**

| Key | Default | Meaning |
|---|---|---|
| `allowed_logins` | `[]` | Tailscale logins allowed to use the phone/brain; **usually set in `secrets.toml`** (that file overrides this). Empty = nobody. Local browser sees "forbidden" even on loopback because pages require Tailscale header |

**`[model]`**

| Key | Default | Meaning |
|---|---|---|
| `base_url` | `http://127.0.0.1:11434/v1` | OpenAI-compatible server on this computer (Ollama default; Strata uses `http://127.0.0.1:8191/v1`) |
| `name` | `qwen3:14b` | Default model name; desk/Think Tank follow `/model` switches in `engine.json` |
| `key_file` | `""` | File containing `STRATA_API_KEY=...`/server key (0600), empty if none |
| `thinking` | `false` | Default thinking for brain/voice (desk has its own per-model `/think`, default high) |
| `temperature` | `0.6` | Sampling temperature |
| `top_p` | `0.95` | Nucleus sampling |
| `max_tool_rounds` | `24` | Max tool rounds per chat answer |
| `max_web_calls` | `3` | Web search/fetch calls per question |
| `history_chars` | `60000` | Rough past-conversation characters sent per turn |

**`[engine]`** (Strata only; see §10.3)

| Key | Default | Meaning |
|---|---|---|
| `pin_dir` | `~/.local/share/cerys/engines/strata-0.1.84` | Base pinned copy (sibling copies `strata-<version>`; `current` symlink active) |
| `strata_root` | `~/.local/share/strata` | Strata install/run configs (read-only to Cerys except setup) |
| `strata_data` | `<strata_root>/Strata-data` | Optional override (code reads if set) |
| `slots` | `[]` | Fallback slot names; saved `slots.json` wins |
| `port` | `8191` | Public loopback door (systemd socket) |
| `internal_port` | `8192` | Strata listen port inside private network namespace |
| `idle_unload_s` | `1800` | Unload model after idle seconds (0 = never) |
| `lazy` | `true` | Start without model; load on first request |
| `unload_ollama_model` | `""` | Ask Ollama to unload this model before engine wakes |
| `ollama_url` | `http://127.0.0.1:11434` | Ollama base for hand-off/discovery |
| `vision_threads` | `14` | Vision encoder threads |
| `vram_reserve_mib` | `512` | GPU memory kept free (4352 when using studio voice, then rerun `setup_engine.py` and restart engine) |
| `ram_keep_gb` | `6` | RAM left for other programs when model exceeds VRAM |

**`[search]` / `[fetch]` / `[workspace]`**

| Key | Default | Meaning |
|---|---|---|
| `search.searxng_url` | `http://127.0.0.1:8888` | Local SearXNG base |
| `search.max_results` | `6` | Results per search |
| `search.picture_safesearch` | `1` | 0 off, 1 moderate, 2 strict for `show_image` |
| `fetch.max_bytes` | `2000000` | Max downloaded page bytes |
| `fetch.max_chars` | `8000` | Max extracted text chars |
| `fetch.timeout_s` | `15` | Page fetch timeout |
| `workspace.dir` | `"workspace"` | Notes/files root relative to assistant folder (service overrides to `~/.local/share/cerys/workspace`) |

**`[stt]`**

| Key | Default | Meaning |
|---|---|---|
| `model` | `"small.en"` | Pinned faster-whisper model; only `small.en` has a pinned manifest for downloads; other configs require verified local cache path |
| `compute_type` | `"int8"` | Whisper compute type |
| `cpu_threads` | `12` | STT threads |
| `language` | `"en"` | Recognition language |
| `beam_size` | `1` | Decoder beam |
| `max_upload_mb` | `10` | Upload recording cap |
| `allow_model_download` | false (code default) | Explicit opt-in to fetch pinned Whisper (or `CERYS_ALLOW_MODEL_DOWNLOADS=1`) |

**`[tts]`**

| Key | Default | Meaning |
|---|---|---|
| `voice` | `"af_heart"` | Default Kokoro voice; shared chosen voice stored in `data/voice.json` |
| `speed` | `1.0` | Speaking speed |
| `cpu_threads` | `8` | Kokoro threads |
| `loudness_db` | `-16` | Normalized sentence loudness |
| `format` | `"aac"` | `aac` (`audio/mp4`) with WAV fallback |
| `aac_bitrate` | `"48k"` | AAC bitrate |
| `engine` | `"kokoro"` | `kokoro` or `studio` (Chatterbox-Turbo, optional GPU) |
| `studio_python` | `~/.local/share/cerys/studio-venv/bin/python` | Studio worker Python |
| `studio_ref` | `~/.cache/cerys/voice-refs/heart_ref.wav` | Studio reference voice |
| `studio_device` | `"cuda"` | Studio device |
| `studio_need_mib` | `4096` | Required free GPU MiB |
| `studio_wait_s` | `8` | Wait for studio load before Kokoro fallback |
| `studio_idle_s` | `1800` | Unload studio after idle seconds |
| `studio_no_network` | true | Run studio worker in empty network namespace if possible |

**`[door]`** (model door)

| Key | Default | Meaning |
|---|---|---|
| `keys_dir` | `~/.config/cerys/keys` | Per-tool model key files (`<name>.key`, 0600, dir 0700; override `CERYS_DOOR_KEYS`) |
| `max_body_bytes` | `4000000` (code default) | Max `/v1` request body |
| `max_messages` | `256` | Max messages |
| `max_tokens` | `16384` | Max output tokens |
| `max_waiting` | `8` | Max queued door requests before 429 |
| `door_per_min` (under `[limits]`) | `240` | Rate limit bucket for door calls |

**`[permissions]`, `[limits]`, `[voice]`**

| Key | Default | Meaning |
|---|---|---|
| `permissions.mode` | `"moderate"` | Fallback preset if `freedom.json` has no choice (`careful`/`moderate`/`free`; `CERYS_PERMISSION_MODE` overrides; older `ask`/`trust` mapped) |
| `limits.chat_per_min` | `20` | Chat requests/min |
| `limits.stt_per_min` | `30` | Speech uploads/min |
| `limits.tts_per_min` | `300` | TTS requests/min |
| `limits.max_message_chars` | `8000` | Max chat message length |
| `voice.end_silence_ms` | `700` | Normal pause before answer (app can set 0.5–3 s) |
| `voice.partial_start_ms` | `64` | Speculative transcription start in pause |
| `voice.extend_silence_ms` | `1600` | Longer pause for unfinished phrases |
| `voice.vad_threshold` | `0.5` | Speech probability threshold |
| `voice.min_speech_ms` | `250` | Ignore shorter sounds |
| `voice.max_utterance_s` | `90` | Max one turn |
| `voice.idle_timeout_min` | `10` | End voice chat after quiet |
| `voice.max_session_min` | `120` | Hard session cap |
| `voice.max_sessions` | `2` | Concurrent voice chats |

**`[images]`, `[attachments]`, `[memory]`, `[reminders]`, `[scheduler]`, `[push]`**

| Key | Default | Meaning |
|---|---|---|
| `images.max_side` | `1024` | Long-side cap for stored photos (tool images 1400/quality 82 in code) |
| `images.quality` | `85` | JPEG quality |
| `images.max_upload_mb` | `12` | Photo upload cap |
| `attachments.max_kb` | `1000` | One made attachment size |
| `attachments.max_host_mb` | `10` | One existing desktop file attached |
| `attachments.max_total_mb` | `64` | Total attachment storage; when full she says so, no auto delete |
| `memory.max_chars` | `4000` | Memory block included in prompt |
| `memory.profile_max_chars` | `1500` | Profile section always kept whole up to this |
| `reminders.check_seconds` | `15` | Reminder checker interval |
| `reminders.max_upcoming` | `200` | Cap returned/kept upcoming |
| `scheduler.check_seconds` | `20` | Scheduled task checker interval |
| `scheduler.catch_up_grace_s` | `3600` | Max late run catch-up |
| `scheduler.ai_max_tokens` | `1000` | AI task reply cap (no tools) |
| `push.subject` | `mailto:cerys@localhost` | VAPID subject/contact for push service (change if Apple rejects delivery) |

**`[jobs]`** (full worker commands and details in §9.1)

| Key | Default |
|---|---|
| `enabled` | true |
| `sandbox` | true |
| `max_running` | 2 |
| `default_agent` | `"cerys"` |
| `timeout_min` | 60 |
| `max_log_chars` | 20000 |
| `claude_command` | `claude -p --output-format text --permission-mode acceptEdits --allowedTools Read,Write,Edit,Glob,Grep,Bash(git status),Bash(git diff) --` |
| `opencode_command` | `opencode run --auto` |
| `cerys_command` | `~/cerys/assistant/desk/cerys --task` |
| `unit_prefix` / `branch_prefix` | `cerys-job` / `cerys/job` |

**`[hands]`** (more fields in code defaults, whole object merged over `H=DEFAULTS|settings["hands"]`)

| Key | Default / important values |
|---|---|
| `enabled` / `gui` | true / true |
| `roots` | `["~", "/etc", "/var/log", "/opt", "/srv", "/usr/share", "/mnt", "/media", "/tmp"]` |
| `hidden_allow` | normal config/state dotfiles (`.config`, `.local`, `.cache`, `.bashrc`, `.profile`, `.zshrc`, `.zprofile`, `.gitconfig`, `.gitignore`, `.xinitrc`, `.Xresources`, `.xsession`, `.inputrc`, `.vimrc`, `.tmux.conf`, `.editorconfig`, `.cargo`, `.rustup`, `.nvm`, `.bun`, `.deno`, `.icons`, `.themes`, `.fonts`) |
| `not_private` | `[]` exact paths that only sound private |
| `deny_paths` | `["~/.local/state/cerys-desktop/planner"]` |
| `command_timeout_s` / `confirmed_timeout_s` | 30 / 120 |
| `output_max_chars` | 12000 (code default) |
| `read_max_lines` / `read_max_chars` / `list_max_entries` / `search_max_results` | 400 / 60000 / 300 / 200 (code defaults) |
| `search_time_s` / `search_max_files` / `search_max_file_mb` | 8 / 20000 / 2 |
| `secret_dirs`, `excluded_extra` | Key/credential folders and secret-sounding names (lists in §7.1; code `DEFAULTS`) |
| `hosts` | `{}` per-host `[hands.hosts.<name>] ssh/agent/aliases/argv` |
| `audit_max_lines` / `unit_prefix` | 5000 / `cerys-hand` |

**`[peers]`** (shipped defaults; code defaults differ for auto_reply unless `settings.toml` sets them)

| Key | Default |
|---|---|
| `enabled` | false (shipped; code default true) |
| `name` / `desktop` | `"cerys-phone"` / `"cerys"` |
| `dir` | `""` → `$XDG_STATE_HOME/cerys-desktop/peers` (or `CERYS_APP_PEER_DIR`) |
| `max_messages` / `max_age_days` | 200 / 14 |
| `auto_reply` | false |
| `auto_reply_when_open` | false |
| `auto_reply_notify` | true |
| `auto_reply_think` | `"low"` (`off/low/medium/high`) |
| `auto_reply_keep_alive` | `"5m"` |
| `auto_reply_timeout_s` | 120 |
| `auto_reply_max_per_min` | 3 |
| `auto_reply_poll_s` | 3 |

**`[privacy]`** (see §16.5; 0 days = keep forever unless cap)

| Key | Default | Key | Default |
|---|---|---|---|
| `conversation_days` | 90 | `backup_versions` | 10 |
| `tool_log_days` | 30 | `reminder_days` | 30 |
| `timings_days` | 30 | `pending_hours` | 24 |
| `backup_days` | 30 | `job_days` | 30 |
| `max_conversations` | 300 | `max_tool_log_rows` | 2000 |
| `max_timing_rows` | 2000 | `max_reminders` | 500 |
| `max_jobs` | 100 | `engine_log_max_mb` | 5 |
| `excluded_names` | `.env`, `.env.*`, `*.key`, `*.pem`, `*.p12`, `*.pfx`, `*.kdbx`, `*secret*`, `*password*`, `*credential*`, `id_rsa*`, `id_ed25519*`, `id_ecdsa*`, `.netrc`, `.npmrc`, `.pypirc` |

**`assistant/config/secrets.toml`** (0600, never git): `token = "..."` (phone bearer token; empty → all `/api` 401) and `allowed_logins = ["you@github", ...]` (Tailscale logins; overrides settings `[server] allowed_logins`). Created/preserved by `setup_server.sh`; `setup_server.sh` refuses unsafe characters in `ASSISTANT_LOGIN`.

### 17.2 Desk, Think Tank, editor and desktop config summaries

- **Desk (`~/.config/cerys/desk/config.json`, 0600, `CERYS_DESK_CONFIG_DIR`):**
  - Core & safety: `model`, `think` (`high`), `ollama_url`, `num_ctx` (`65536`), `keep_alive` (`30m`), `cerys_url`, `cerys_key_file`, `theme` (`auto`), `auto_compact` (`true`), `compact_at` (`0.55`), `max_tool_rounds` (`96`), `sandbox` (`true`), `checkpoints` (`true`), `read_before_write` (`true`), `keep_sessions` (`false`), `pictures` (`true`), `look` (`true`), `rag_allow_download` (`false`), `code_mode` (`false`), `desktop_tools` (`false`).
  - Subagents, LSP, web & post-edit: `tool_parallel_max` (`4`), `subagent_concurrency` (`1`), `subagent_max` (`32`), `subagent_write_roles` (`false`), `research_parallel` (`1`), `lsp_auto_diagnostics` (`true`), `lsp_idle_s` (`900`), `web_search` (`provider: auto`, `searxng_url: http://127.0.0.1:8888`, `fallback: none`, `privacy_filter: true`, `max_results: 6`, `max_per_turn: 6`), `web_fetch` (`timeout_s: 15`, `max_chars: 8000`, `max_per_turn: 8`), and `post_edit` (`format: false`, `lint: false`, `timeout_s: 5`). See §11.7 for interactive editing via `/settings` and env overrides.
- **Shared `~/.config/cerys/`:** `freedom.json` (0600 preset+rules), `mcp.toml` (0600 shared MCP servers; legacy `assistant/config/mcp.toml` only used for first migration), `skills/` (shared user skills, built-ins `assistant/skills/`), `keys/<tool>.key`, `engine.json`/`engine.prev.json`/`engine.env`, `llama.env`, `slots.json`, `api-models.json`, `api-keys/`, `active.json`, `tried.json`, `model_prefs.json`, `model_scores.json`, `model_used.json`, `model_history.json`, `model-folders.json`, `telegram.key`, `agents.json`, `desk/` (`config.json`, `voice.json`, `goals.json`, `reminders.json`, `hooks.json`, optional `permissions.json`, `tools/*.json`).
- **Think Tank:** `think-tank/data/config.json` (0600): full defaults in §13.3 and §13.4 (providers `cerys`/`ollama`/`api`, per-role routes scout/forecaster/inventor/critic/judge, search provider/ask_first/max_queries/results_per_query/max_pages/max_signals, run industry list/counts/caps/temperature/scoring_weights, ask keep/deep/max_llm_calls/max_tokens, council rounds/pragmatist/deep/words_per_turn/max_llm_calls/max_tokens/seat_providers/seat_models/seat_temperatures). `data/secrets.json` (0600) `{api_key, tavily_api_key}` or env `THINKTANK_API_KEY`/`TAVILY_API_KEY`; zero-secret values never returned by API. Env `THINKTANK_DATA_DIR`, `THINKTANK_REPORTS_DIR`, `CERYS_APP_ROOT`, `CERYS_ROOT`, `CERYS_APP_THINKTANK_ROOT`.
- **Editor:** config, env and paths in §14.2 (`~/.config/cerys-edit/config.toml`, `$XDG_STATE_HOME/cerys-edit/*`, `$XDG_STATE_HOME/theme/*`).
- **Desktop:** `$XDG_STATE_HOME/cerys-desktop/settings.json` (theme/start_tab/fullscreen/autolock), `model-connection.json`/`model-keys.json` (or sealed `.enc`), `brain-board.json(.enc)`, `brain-prefs.json`, `cockpit.pid`, `cockpit.log`, `attachments/`, `running.json`, `peers/`, `egress/`, `planner/`, `keys/state.key`, `auth/`, and kernel files (`kernel.db`, `audit/`, `artifacts/`). Runtime dir `$XDG_RUNTIME_DIR/cerys-desktop/`: `state.key`, `auth/session.json`, `cerysd.sock(.json)`, `cerysd.lock`, `workspace.guard.pid`, `workspace-guard.log`, `running.json`, `daemon.log`, `daemon.lock`.

### 17.3 Environment variable index

| Variable | Used by / effect |
|---|---|
| `ASSISTANT_DATA_DIR`, `ASSISTANT_WORKSPACE`, `ASSISTANT_MODELS`, `ASSISTANT_SETTINGS`, `ASSISTANT_SECRETS` | Brain data/workspace/voice models/config/secrets overrides (systemd sets first three to `~/.local/share/cerys/...`) |
| `CERYS_VOICE` (`0/off/false/no`), `CERYS_ALLOW_MODEL_DOWNLOADS` (`1/true/yes/on`) | Brain: disable voice; opt in to pinned model download |
| `CERYS_PERMISSION_MODE` | Overrides freedom preset everywhere (`careful/moderate/free`, older `ask/trust`) |
| `CERYS_FREEDOM_FILE`, `CERYS_CONFIG_DIR`, `CERYS_DESK_CONFIG_DIR` | Shared policy/config roots |
| `CERYS_DOOR_KEYS` | Model door keys directory override |
| `CERYS_APP_PEER_DIR`, `CERYS_APP_PEER_NAME` | Peer mailbox dir/name |
| `CERYS_APP_PLANNER_DIR`, `CERYS_APP_EGRESS_DIR` | Planner/egress override |
| `CERYS_APP_STATE_KEY_FILE`, `CERYS_APP_STATE_RUNTIME_KEY` | Wrapped/runtime state key path overrides |
| `CERYS_APP_ROOT`, `CERYS_APP_WORKDIR`, `CERYS_APP_PYTHON`, `CERYS_APP_DESK_DIR`, `CERYS_APP_DESK`, `CERYS_APP_COCKPIT_BIN`, `CERYS_APP_COCKPIT_LOG`, `CERYS_APP_COCKPIT_FULLSCREEN`, `CERYS_APP_COCKPIT_DEMO`, `CERYS_APP_STDIO` | Launcher/cockpit/stdio paths and flags |
| `CERYS_APP_SOCKET`, `CERYS_APP_IDENTITY`, `CERYS_APP_HUMAN`, `CERYS_APP_REPO` | Kernel socket, human identity seed/id, repo root for handoff |
| `CERYS_APP_EDITOR_ROOT`, `CERYS_APP_ATTACHMENT_ROOT`, `CERYS_APP_THINKTANK_ROOT`, `CERYS_APP_TMUX_SERVER`, `CERYS_APP_WORKSPACE_SESSION`, `CERYS_APP_GUARD_INTERVAL`, `CERYS_APP_BRAIN_BARGE`, `CERYS_APP_MODEL_DISCOVERY`, `CERYS_APP_CONTRACTS_DIR` | Desktop/cockpit/test overrides (editor root, attachments root, Think Tank root, tmux server/session, guardian interval, barge override, model discovery toggle, contracts dir) |
| `CERYS_APP_DEMO_FIRST_START`, `CERYS_APP_DEMO_SLOW`, `CERYS_SETTINGS` | Demo/model discovery overrides |
| `CERYS_BRAIN_URL`, `CERYS_ACTIVITY`, `CERYS_NO_ECHO_CANCEL`, `CERYS_USER_MEMORY`, `CERYS_USER_MEMORY_CACHE` | Desk brain link, activity off (`CERYS_ACTIVITY=0`), voice echo cancel off, user memory file/cache overrides |
| `CERYS_ENGINE_URL`, `CERYS_ENGINE_CONFIG`, `CERYS_OLLAMA_URL`, `CERYS_MODEL`, `CERYS_THINK`, `CERYS_NUM_CTX`, `CERYS_THEME`, `CERYS_AUTO_COMPACT`, `CERYS_COMPACT_AT`, `CERYS_MAX_TOOL_ROUNDS`, `CERYS_UNLOAD_OLLAMA_MODEL`, `CERYS_TRUST`, `CERYS_SANDBOX`, `CERYS_READ_BEFORE_WRITE`, `CERYS_CHECKPOINTS`, `CERYS_TOOL_PARALLEL_MAX`, `CERYS_CODE_MODE`, `CERYS_DESKTOP_TOOLS`, `CERYS_POST_EDIT_FORMAT`, `CERYS_POST_EDIT_LINT`, `CERYS_SUBAGENT_CONCURRENCY`, `CERYS_SUBAGENT_WRITE_ROLES`, `CERYS_RESEARCH_PARALLEL`, `CERYS_PERMISSIONS_FILE`, `CERYS_HOOKS_FILE`, `CERYS_CUSTOM_TOOLS_DIR`, `CERYS_MCP_CONFIG`, `CERYS_GOALS_FILE`, `CERYS_REMINDERS_FILE`, `CERYS_RAG_DIR`, `CERYS_WORKTREES_DIR`, `CERYS_OUTBOX_DIR`, `CERYS_PICTURES`, `CERYS_CACHE_DIR`, `CERYS_PYTHON` | Desk config/feature overrides (most listed in §11.7) |
| `CERYS_WEB_SEARCH_PROVIDER`, `CERYS_WEB_SEARCH_FALLBACK`, `CERYS_SEARXNG_URL`, `CERYS_WEB_SEARCH_TIMEOUT`, `CERYS_WEB_PRIVACY_FILTER`, `CERYS_WEB_SEARCH_MAX_PER_TURN`, `CERYS_WEB_SEARCH_CACHE_TTL`, `CERYS_WEB_FETCH_MAX_PER_TURN`, `CERYS_WEB_FETCH_CACHE_TTL`, `CERYS_WEB_MAX_BYTES`, `CERYS_WEB_MAX_CHARS` | Desk web search/fetch overrides |
| `CERYS_VOICE_FILE`, `CERYS_VOICE_DEBUG`, `CERYS_TTS_MODELS`, `CERYS_STUDIO_PYTHON`, `CERYS_WAKE_COMMAND`, `CERYS_WAKE_LAUNCH`, `CERYS_WAKE_BARGE` | Desk voice/wake overrides |
| `CERYS_EDIT_AGENT_FD`, `CERYS_EDIT_AGENT_PROTOCOL`, `CERYS_EDIT_TERMINAL` | Editor agent bridge/shell marker |
| `CERYS_APP_DAEMON`, `CERYS_APP_TRACE` | Kernel test daemon path; trace stack on fatal |
| `CERYS_APP_VAULT_KEY`, `CERYS_VAULT_KEY` | Vault key override (Nim library) |
| `THEME_CATALOG`, `THEME_SYNC`, `COLORTERM`, `TERM`, `SHELL`, `WAYLAND_DISPLAY`, `DISPLAY` | Theme catalog/sync, colours, shell, clipboard selection |
| `THINKTANK_DATA_DIR`, `THINKTANK_REPORTS_DIR`, `THINKTANK_API_KEY`, `TAVILY_API_KEY` | Think Tank data/reports/secrets |
| `HF_HUB_DISABLE_TELEMETRY`, `DO_NOT_TRACK`, `HF_HUB_DISABLE_UPDATE_CHECK`, `HF_HUB_OFFLINE`, `TRANSFORMERS_OFFLINE` | Set by default to keep model libraries offline/no telemetry |
| `XDG_STATE_HOME`, `XDG_RUNTIME_DIR`, `XDG_CONFIG_HOME`, `XDG_DATA_HOME`, `XDG_BIN_HOME` | Standard XDG locations used everywhere |
| `STRATA_TELEMETRY_KEY`, `STRATA_API_KEY` | Default telemetry/metrics key env names for Model tab |
| `HTTP_PROXY`/`HTTPS_PROXY` | Honored for remote API/search; local Cerys/Ollama/engine clients bypass proxies |

### 17.4 Ports and services recap

| Endpoint / unit | Binding / role |
|---|---|
| Brain HTTP + phone pages + `/v1` door | `127.0.0.1:8190` (phone via `tailscale serve` HTTPS 8443) |
| SearXNG Docker `cerys-searxng` | `127.0.0.1:8888` |
| Ollama (typical) | `127.0.0.1:11434` |
| Strata door / inner | `127.0.0.1:8191` → private `8192` (`cerys-engine.service` + `.socket`) |
| llama.cpp managed / inner | `127.0.0.1:8194` → private `8195` (`cerys-llama.service` + `.socket`, started on demand) |
| Think Tank dashboard | `127.0.0.1:8420` (no login; loopback only) |
| Cockpit browser dev | Vite `127.0.0.1:1420`; gateway chooses free loopback port by default |
| Kernel socket | Unix `$XDG_RUNTIME_DIR/cerys-desktop/cerysd.sock` (fallback state `run/cerysd.sock`) |
| Editor agent socket | private socketpair fd 3 |
| Systemd user units | `cerys.service`, `cerys-wake.service`, `cerys-engine.{service,socket}`, optional `cerys-llama.{service,socket}`, optional `cerysd.service`, optional `cerys-desktop-planner-remind.{service,timer}` |
| `/etc/apparmor.d/` | `bwrap-userns-restrict` symlink (Ubuntu 24.04+) and optional `cerysd` profile |

---

## 18. Troubleshooting

Each subsystem section has its own symptom table; this is the global triage and recovery guide.

### 18.1 First checks

```bash
# Is the brain alive and what does it say?
systemctl --user status cerys
journalctl --user -u cerys -n 200 --no-pager
curl -s http://127.0.0.1:8190/api/health        # expects {"error":"forbidden"} without Tailscale headers; from a tailnet request ok:true
# If you need the authenticated API locally, include allowed login+token:
# curl -H 'Tailscale-User-Login: you@github' -H 'Authorization: Bearer <token>' http://127.0.0.1:8190/api/health

# Desktop readiness and logs
cerys-desktop doctor
cerys-desktop cockpit --status
cerys-desktop cockpit --log
journalctl --user -u cerys-engine -f             # if using Strata
journalctl --user -u cerys-wake -f               # if wake word enabled

# Services, ports, processes, permissions
ss -tlnp                                          # Cerys listeners should be 127.0.0.1
ps -ef | grep -E 'cerys|cerysd|thinktank|uvicorn'
ls -la ~/.config/cerys ~/.local/share/cerys ~/.local/state/cerys-desktop
systemctl --user list-units 'cerys*' --all
ollama list 2>/dev/null || true

# Tests in isolated temp folders (never real data)
scripts/check-kernel.sh
scripts/check-cockpit.sh
assistant/scripts/run_tests.sh brain
assistant/scripts/run_tests.sh desk
```

Logs: brain `journalctl --user -u cerys` (times/tool names, never words; access log strips query strings; httpx logging capped at WARNING); cockpit `~/.local/state/cerys-desktop/cockpit.log`; kernel spawned by launcher `~/.local/state/cerys-desktop/daemon.log` (1 MiB cap); engine `~/.local/share/cerys/engines/current/state/engine.log` (trimmed above 5 MB; counts/timings only); Think Tank errors in its run details/CLI stderr/child `stderr` tail; editor errors in `:messages`; voice/wake journal metadata only unless `CERYS_VOICE_DEBUG=1`.

### 18.2 Global symptom → first fix

| Symptom | Likely cause / fix |
|---|---|
| Installer `--check` says missing packages | Run printed package command (or `./install.sh --packages` without `--yes` if you want sudo prompts); node must be ≥22; Nim 2.2.14; Rust/WebKitGTK for window; re-run installer idempotently. |
| Installer refuses to overwrite an existing Cerys install or file | Another copy of Cerys or another program owns `~/.config/systemd/user/cerys.service`, wrappers, or the menu entry. Run `./install.sh --remove` in the old folder first, or pass `./install.sh --force` to switch commands, service, and menu entry cleanly to this folder. |
| `install.sh` stopped at line N | Bug/ERR trap; rerun with `--check`, capture output, open issue with `cerys-desktop doctor` and clean-room details. |
| Service won't start / exits | `journalctl --user -u cerys -n 200`; check venv exists, `config/secrets.toml` valid, port 8190 free, settings.toml syntax (TOML error logged), data dir permissions; run `assistant/.venv/bin/python -c 'import server.app'` from `assistant/` for traceback. |
| 8190 "forbidden" in local browser | Expected: pages require `Tailscale-User-Login` header from Tailscale Serve. Use `tailscale serve` URL on phone or tailnet; terminal/app/desk don't need HTTP page. |
| Phone 403/401 | 403: Tailscale login not in `allowed_logins` or not on tailnet; 401: wrong/missing token. Fix `secrets.toml`, restart brain, re-enter token in phone; ensure `tailscale serve` not funnel. |
| Desktop API 401 `bad token` | Token regenerated/edited; restart brain and re-enter token on phone. Browser gateway 401 means app login cookie missing/expired; log in again. |
| Brain 401 on local API from a script | `/api` needs BOTH Tailscale header and Bearer token; use `shared` model keys for `/v1` instead if script needs model; `/v1` rejects relayed headers and non-loopback. |
| Model answers never arrive / engine error | Check active model (`/api/model`, `/model status`, `cerys-desktop` model tab); `systemctl --user status cerys-engine` for Strata; Ollama `curl 127.0.0.1:11434/api/tags`; check `ollama list`; engine key file 0600; `journalctl`; switch back with `/model default`/`--undo`; test `/model test`. |
| Model switch left a broken config | Run `assistant/scripts/use_model.py --undo` or `--default`; engine config is restored automatically on failure. Verify `~/.config/cerys/engine.json` / `engine.prev.json` and restart `cerys-engine.service`. |
| Sandbox blocks everything / commands run with all rights | Ubuntu 24.04+ AppArmor userns restriction: apply bwrap profile (§3.1) and cerysd profile (§3.4); verify `bwrap --unshare-user --unshare-pid --ro-bind / / true`; `cerys-desktop doctor`/`/sandbox` explain. Free mode is explicit opt-out; jobs fail closed otherwise. |
| `state is locked` everywhere after reboot | Normal: runtime key is memory-only and gone after reboot/logout. Run `cerys-desktop state unlock` or log in to cockpit/phone; login and data can share password or differ. |
| Login works but Planner/Peers locked | Wrapped key uses a different password or session key missing; use UnlockData bar / `state unlock`; wrong data password shares backoff. |
| Forgot login or data password | Login: `cerys-desktop auth reset --yes` then set-password; data encrypted with forgotten password is unrecoverable unless you still have wrapped key file + password (backup copy). Restore encrypted backup if you have one and its password (backup password is separate and also unrecoverable). |
| Encrypted state key missing/corrupt | `state status` shows missing/corrupt; if `keys/state.key` lost, encrypted Planner/peers/kernel/network-log rows cannot be decrypted. Restore `state.key` from backup/other copy; `state init` only creates a new key and refuses existing key (move old aside only if you accept losing access). |
| Audit says changed/tampered | Inspect `audit.verify` error (`hash mismatch`, `shorter than tip`, missing/invalid tip, malformed last line). Restore from `.rollback.sealed` backups or whole-state backup; do not edit audit files to “fix” them; report if unexplained. |
| Egress log empty/unexpected | Local model calls and denied connections are not logged; locks drop rows into `.missed`; unknown programs not detected without URL; standalone Think Tank/CLI runs absent; `cerys-desktop egress --summary` shows missed/classes; check `scripts/check-egress.sh`. |
| Model tab disconnected / auth / incompatible | Check that Strata is running and the Connection URL/prefix and keys are set (telemetry requires schema 1; legacy `/v1/status` shows `STATUS ONLY`). Right-click to unfreeze if paused. |
| Think Tank can't find venv / module / root | Run `cd think-tank && uv sync --frozen` and check `CERYS_APP_THINKTANK_ROOT`. Only one research run runs at a time; keep the login-free dashboard bound to `127.0.0.1`. |
| Editor / terminal text or appearance issues | See §14.10; verify `TERM`/`COLORTERM`, tmux settings, clipboard tools, and `$SHELL`. Sensitive files are refused by design. |
| Kernel daemon not built / repeated crash | Build with `cd cerys-kernel && mkdir -p bin && nim c -d:release -o:bin/cerysd src/cerysd.nim` and run `scripts/check-kernel.sh`. Inspect `~/.local/state/cerys-desktop/daemon.log` (set `CERYS_APP_TRACE=1` for stack traces). |
| Host out of RAM / GPU during model switch | Stop other GPU programs, switch to a smaller model or enable light mode, tune `ram_keep_gb`/`vram_reserve_mib`, or run `/model unload`. A failed switch rolls back automatically. |
| Disk full / cleanup | Check `df -h` across home, data, engine copies, and cache. Retention runs hourly; `assistant/scripts/backup.py` excludes large models; delete old Think Tank runs/councils/jobs in the UI; trim `~/.cache/cerys/` (`checkpoints`, `images`, `web`, `chromadb`, `sandbox`) or unused `engines/` copies if needed. |
| Backup restore fails | Wrong password/corrupt piece → “nothing is put back”; stop brain/kernel/cockpit before `--put-back`; old files moved aside not deleted; temp restore folder in `~/.cache/cerys-restore-*` (0700, removed; delete leftover after crash); remember app-encrypted state needs app password too. |
| Cookie/Origin/CSP errors in browser gateway | Use exact `http://127.0.0.1:<port>` (not LAN IP/hostname); Vite dev origin must be in `--dev-origin`; POSTs require Origin/Same-site; only self assets allowed (no CDNs). |
| UI blank after update | Rebuild UI (`npm --prefix apps/cockpit/ui run build`), hard reload/clear service worker on phone (bump/reinstall cache), restart gateway/cockpit; check version match between Python, Svelte, Cargo, `shared/version.py` via tests. |
| Ports already in use | `ss -tlnp`; 8190 brain, 8888 SearXNG, 8191/8192 engine, 8194/8195 llama, 8420 Think Tank, 1420 Vite, 8080/9931 own llama-server. Change `--port`/settings or stop conflicting service. |
| Tailscale `funnel` accidentally enabled | Disable funnel immediately (`tailscale funnel status`/`reset`), use `tailscale serve --bg --https=8443 http://127.0.0.1:8190`; rotate phone token and allowed_logins if exposed. |
| Everything asks for confirmation even after choosing Free | `CERYS_TRUST`/`CERYS_PERMISSION_MODE`/`CERYS_SANDBOX` env overrides, or `freedom.json` damaged/untrusted (falls back careful; `freedom_get.problem` says why); hard floor/Planner/after-private-read sending guard always ask; own list block/ask overrides preset; check `/permissions` and `/settings freedom`. |
| `sudo` refused by Cerys | Always refused by her tools on purpose; run the command yourself or ask for it without sudo. |
| Settings changes ignored | Wrong file/env override (e.g. `CERYS_*` env wins), service not restarted, persona/prompt apply next message, engine settings need engine restart/setup; reload app after settings or restart gateway. |
| `check_*` tests fail in temp dirs | Use throwaway `XDG_STATE_HOME`/`XDG_RUNTIME_DIR`; missing Chromium/tmux/Node/voice model/emulator → expected skips; CI setup commands in `.github/workflows/checks.yml` show exact prerequisites. |

### 18.3 Recovery playbooks

- **Clean reinstall without losing data:** `./install.sh --remove` removes programs/services/binaries, keeps `~/.local/share/cerys`, `~/.config/cerys`, `~/.cache/cerys`, state and Think Tank data. Re-run `./install.sh`; models/keys/settings survive. To start fresh, back up then move those folders aside (don't delete before verifying backup).
- **Reset Cerys Desktop login:** `cerys-desktop auth reset --yes` then `cerys-desktop auth set-password`. This deletes the local login/session/attempts and locks the state session key; encrypted data still needs its own password/key. If the state password was the same, you lose access to encrypted data only if you also lose the wrapped state key — reset does not delete `keys/state.key`, so setting the same password again (or using old data password in UnlockData) can reopen it; testing with temp root is recommended before relying on it.
- **Reset desktop preferences only:** delete/move `$XDG_STATE_HOME/cerys-desktop/settings.json` (defaults return) or fix invalid fields; not sealed.
- **Reset freedom policy:** move `~/.config/cerys/freedom.json` aside; policy falls back to moderate (or `[permissions] mode`), or careful if the file is damaged/untrusted. Re-create rules through Settings or `/permissions`.
- **Reset MCP/skills:** edit `~/.config/cerys/mcp.toml` (backup first; bad file is reported and not overwritten by UI) or remove user skills from `~/.config/cerys/skills/`; built-ins live in repo.
- **Reset Think Tank:** stop runs, back up/delete `think-tank/data` and `think-tank/reports` or individual runs/ideas in Cerys Desktop. Removing DB recreates on next start (config defaults restored). Keep `data/config.json` if you want settings.
- **Reset one model's preference:** `/model think default`/`/model context default`/`/model light off` or edit `~/.config/cerys/model_prefs.json` (0600; owner-only).
- **Recover from bad model config:** `assistant/scripts/use_model.py --undo`/`--default`; or restore `engine.prev.json` → `engine.json` (same dir, 0600) and restart `cerys-engine.service`; `assistant/scripts/setup_engine.py` rewrites key/config from current `settings.toml`.
- **Recover kernel state:** stop `cerysd` (and cockpit), back up state dir, use `cerys-desktop state migrate-kernel/--rollback` and `migrate-artifacts/--rollback`; restore `.rollback.sealed` backups via CLI; audit corruption cannot be silently repaired—restore files from backup.
- **Reset editor state:** close editor; move `$XDG_STATE_HOME/cerys-edit` aside (recent/journal/undo lost) and delete `$XDG_STATE_HOME/theme` to reset theme; config remains. `:recover`/`:discard` per file handles crash leftovers.
- **Restore from encrypted backup:** install base system, stop services, `assistant/scripts/backup.py restore FILE --put-back [--only PART]`; previous files moved aside; if app-encrypted data included, unlock with app password after login. Test backup with `check` before relying on it.

### 18.4 Reporting bugs safely

Open a GitHub issue using the templates (bug: which part, what happened/expected, steps, `cerys-desktop doctor`, distribution, model; model: paste `/model card` output + source, after reviewing it). **Do not include** conversations, tokens, addresses, names, keys, or screenshots with private data; logs are designed without words but review any config/paths you paste. Security problems go privately through GitHub **Security → Report a vulnerability** (not public issues); no bounty, acknowledgement if desired, response within a week per policy. This project's own code has no telemetry; bug reports are voluntary.

### 18.5 Known quirks and limitations worth knowing

- **Editor automatic clipboard on sensitive files:** setting `clipboard = "yank"` or `"all"` in `cerys-edit` currently copies yanks/deletes without suppressing `sensitive_paths`; keep the default `clipboard = "off"` (explicit `"+` only) when editing secret files.
- **Editor `[colors]` overrides** apply at startup only; cycling themes with `Ctrl-T` or receiving `theme.changed` resets overrides until restart.
- **Editor visual `ex:` keybinds** do not automatically prepend `'<,'>`; include the range in custom `[keys.visual]` bindings if you want selected lines.
- **Think Tank standalone dashboard and CLI have no delete command**; delete runs/ideas/councils from Cerys Desktop (or via `thinktank.store` in Python). Standalone Think Tank runs are also outside the desktop network log.
- **Android & iOS mobile limits:** Android push notifications, real alarms, wake word, and assistant-button integration are not built yet (and the Android app has only been tested in an emulator so far). On iOS home-screen apps, backgrounding stops the microphone.
- **Python versions:** `assistant/pyproject.toml` pins Python `3.12` while the desk and Think Tank use `3.13`; use `./install.sh` or `uv sync --frozen --managed-python` rather than mixing system Python versions.
- **Web search fallback:** the brain uses SearXNG only (no fallback); DuckDuckGo fallback (`web_search.fallback = "ddg"` / `CERYS_WEB_SEARCH_FALLBACK=ddg`) exists only in the terminal agent.
- **Kernel `task.run_net` scope is advisory:** declared endpoints, rate, and scope are approved and egress-logged, not packet-filtered; a determined program inside the network namespace could still reach other hosts.
- **No external security audit yet:** review `SECURITY.md`'s threat model and limits before relying on Cerys for sensitive workflows.

---

## 19. Development, testing and contributing

> **For contributors:** Everyday users can skip straight to the [Appendices](#20-appendices).

### 19.1 Repository map

| Path | Contents |
|---|---|
| `assistant/server/` | Brain FastAPI app (`app.py`), DB (`db.py`), chat loop (`llm.py`), config, security/auth, door, hands + remote, voice/STT/TTS/expressive/VAD, images, attachments, jobs + job_ask, scheduler, reminders, Telegram, mailbox/peer_reply, push, model_switch/model_history, retention, activity, agents, tools/, cerys_app_api/unlock/link, net_log |
| `assistant/desk/` | Terminal agent (`cerys`, `cerys.py`), session, modes, config, safety/permissions/freedom_menu, sandbox/confined, tools, checkpoints, compact, sessions, subagents, worktrees, RAG, LSP, MCP, hooks, custom tools, skills, goals, schedules, tasks, media, web tools, desktop tools, editor bridge, voice/listen/wake/brain_link/cerys_voice, `redact_rule.py`, TUI, tests, parity.toml, pinned requirements |
| `assistant/scripts/` | Shared rule modules (`freedom.py`, `delete_rule.py`, `send_rule.py`, `outside_rule.py`, `sensitive.py`, `net_words.py`, `file_words.py`, `job_words.py`, `attachment_store.py`, `skill_store.py`, `sandbox.py`, `gitsafe.py`, `model_pins.py`), setup/model/backup/key tools, fake engines, all test suites |
| `assistant/web/` | Phone PWA (HTML/CSS/JS modules, service worker, manifest, icons, vendored highlight.js) |
| `assistant/android/` | Kotlin WebView app, native.js, widgets, voice service, Gradle build/signing/test scripts |
| `assistant/config/` | `settings.toml`, prompts/persona/light prompts, legacy `mcp.toml`, known_models.json; `secrets.toml` generated untracked |
| `assistant/skills/` | 17 built-in skill Markdown files |
| `assistant/systemd/` | `cerys.service`, `cerys-wake.service`, `cerys-engine.{service,socket}`, `cerys-llama.{service,socket}` |
| `assistant/.githooks/` | commit-msg, pre-commit, pre-push privacy/secret checks (enable with `core.hooksPath assistant/.githooks`) |
| `apps/cockpit/` | Gateway/stdio/controllers/demo/pty_host/attachments/addons API, Svelte 5 UI (`ui/src/components`, `lib`, `vendor`), Tauri Rust (`src-tauri`), tests, browser smoke |
| `apps/editor/` | `editorcore/` Nim core + editorui + tests/conformance/bench, `docs/` keys/tips/config/cerys/privacy/agent-protocol, README |
| `think-tank/` | `run.py`, `thinktank/` modules (config, llm, pipeline, ask, council, meta, privacy, guard, search, report, store, knowledge, server, lock, utils), prompts, static dashboard, docs, tests |
| `cerys-kernel/` | `src/cerysd.nim`, modules (bus, audit, policy, approvals, handoff, artifacts, graph, sandbox, confine, vault, rpc, db, linux, seccomp, sqlite3, sodium, ulid, timefmt, sealed), C shims, `sandbox_run.nim`, tests, packaging |
| `contracts/`, `bindings/` | JSON Schema v0 + fixtures + Python/Nim validators + generator; generated Python/Nim bindings |
| `shared/` | auth (EntryGate, password, screen, CLI), daemon, data_classes, egress, peers, planner, planner_remind, sealed_json, sealed_store, settings, state_cli, state_crypto, state_migrate, surfaces, addons, themes catalog, workspace (tmux/kitty/guard), version; tests under auth/tests, workspace/tests |
| `plugins/` | runner.py and `redact/` example plugin |
| `scripts/` | 27 check/build scripts, app client/capability/identity helpers, cockpit smoke, redact-bus, handoff-demo, licence texts, release builder |
| `bin/cerys-desktop` | Launcher/CLI entry point |
| `install.sh` | Installer/remover |
| `docs/` | FEATURES, INSTALL, ARCHITECTURE, ENGINE, MODELS, PRIVACY, LICENCES, images; root README/CHANGELOG/ROADMAP/CONTRIBUTING/SECURITY/THIRD_PARTY/GUIDE |
| `.github/` | workflows checks/release/security, dependabot, issue/PR templates |

### 19.2 Developer setup and test commands

```bash
# Brain + desk + tests (as in CONTRIBUTING.md)
cd assistant
uv sync --frozen --managed-python --extra voice
uv pip install --require-hashes -r desk/requirements-test.pinned.txt
scripts/run_tests.sh                    # all suites, isolated throwaway folders, no model/network
scripts/run_tests.sh brain              # brain suites only
scripts/run_tests.sh desk               # desk pytest suites
scripts/run_tests.sh privacy net_log    # named suites
cd ../think-tank && uv sync --frozen && .venv/bin/python -m unittest discover -s tests
cd .. && npm --prefix apps/cockpit/ui ci --ignore-scripts --no-audit --no-fund
npm --prefix apps/cockpit/ui run build
git config core.hooksPath assistant/.githooks
```

| Changed | Run |
|---|---|
| `assistant/` | `assistant/scripts/run_tests.sh` (or named suite); brain tests need ffmpeg/bubblewrap/tmux/ripgrep/poppler; browser page tests need Chromium/ChromeDriver; voice tests need voice model fixtures; android needs emulator + `ANDROID_TESTS=1` |
| `think-tank/` | `cd think-tank && .venv/bin/python -m unittest discover -s tests` (offline, no model/network) |
| `apps/cockpit/` | `scripts/check-cockpit.sh` (unittest), `scripts/check-cockpit-ui.sh` (UI build + Node tests + headless browser smoke), `scripts/check-cockpit-desktop.sh` (cargo check/stdio, not CI) |
| `apps/editor/` | `cd apps/editor/editorcore && nimble test` (with pinned Nim packages on `--path`; CI fetches regex/unicodedb/parsetoml/unittest2 commits) |
| `cerys-kernel/` | `scripts/check-kernel.sh` (profile, boundary, contracts, kernel tests, capability, sandbox) |
| `contracts/` | `python3 contracts/generate.py`, then `scripts/check-contracts.sh` |
| `shared/` | `scripts/check-entry-gate.sh`, `scripts/check-state-crypto.sh`, `scripts/check-state-store.sh`, `scripts/check-workspace.sh`, `scripts/check-themes.sh` |
| Release/CI tooling | `scripts/check-handoff.sh`, `scripts/check-state-kernel.sh`, `scripts/check-egress.sh`, `scripts/check-portability.sh`, `scripts/build-release.sh` |

Tests use throwaway folders and never a real model/account/network; they must stay that way. Tests skip gracefully when optional prerequisites (Chromium, tmux, Node, Pillow, voice models, Android emulator, built kernel) are absent. `assistant/desk/tests/conftest.py` isolates desk config/memory/voice/engine/brain/activity.

### 19.3 CI and release workflow

- `.github/workflows/checks.yml`: jobs **repository** (secret/private scan tree+history, boundary, portability), **think-tank** (uv sync + unittest), **cerys** (system packages, userns sysctl, linger, uv sync + desk test deps, `run_tests.sh brain` then `desk`), **installer** (check, non-interactive install without voice/search, version/health forbidden check, remove, assert unit gone), **app** (cockpit/entry-gate/workspace/state crypto/store checks), **window** (Node 22 UI build + headless smoke), **kernel** (pinned Nim 2.2.14 tarball sha, libsodium/sqlite dev, pinned editor Nim packages, `check-kernel`, `check-handoff`, `check-state-kernel`, `check-themes`, `check-egress`, editor build + 558 Vim cases + editor tests).
- `.github/workflows/release.yml`: tag `v0.7.0` → verify tag matches `shared/version.py` → build archive with `scripts/build-release.sh` → create draft GitHub release with files; nothing public until owner compares with locally built archive, signs SHA256SUMS, and publishes. Signing key fingerprint published in `docs/INSTALL.md` (`minisign -Vm SHA256SUMS -P RWTbEy...`). No key stored in CI.
- `.github/workflows/security.yml`: weekly + lockfile PR OSV scanner. Dependabot weekly updates for Python/Think Tank/npm/Cargo/Android/GitHub Actions.
- Release build (`scripts/build-release.sh FOLDER`): x86_64 Linux only; refuses dirty tree; builds pinned Docker Ubuntu 22.04 builder (pinned Node/Rust/Nim, Nim packages by commit, build libs), npm ci + cargo locked, Nim release kernel/editor, Tauri `build --no-bundle --locked`; adds built UI `dist`, binaries, `ready-made.txt` SHA-256 list, deterministic `tar.xz`, `SHA256SUMS`, `SBOM-apt.txt`, licence texts; output archive runs without compiling. Test archive in clean containers (Ubuntu 22.04/24.04/26.04, Debian 13, Fedora, Arch, openSUSE noted).

### 19.4 What a change needs (contributing rules)

1. **A test** that fails without it.
2. **Privacy answer** in the PR: does it store/send/show a model something new? If yes: owner-only (`0600`/`0700`), capped, cleaned up, off by default, excluded secret names honored.
3. **Network log row** for every new outbound call: add reviewed call count/marker to `scripts/egress_calls.py`/`scripts/check-egress.sh` and a real egress row; denied connection writes none; local server loopback calls usually not logged.
4. **Docs update** when behavior visible; CHANGELOG for user-visible changes; version only in `shared/version.py`/Cargo matching.
5. Style: plain words in code/UI; comments explain why; Python 3.13 standard library first, type hints; Nim 2.2.14 no `-d:danger`, no raw pointers outside audited shims; JavaScript no framework on phone pages, Svelte 5 in app; new dependency needs a reason.
6. Commits: one line of what is different, then why if not obvious. PR template asks for summary/testing/privacy/network log/docs.
7. Security reports private via GitHub Security, not issues; code of conduct Contributor Covenant 2.1.
8. Licence Apache 2.0; contributions under it (section 5), copyright retained; third-party notices in `THIRD_PARTY.md`, installed package licences generated in `docs/LICENCES.md` (GPL implications for bundling voice/FFmpeg; leave voice out for permissive-only redistribution).

---

## 20. Appendices

### A. Surface parity matrix (what is available where)

From `assistant/desk/parity.toml` (kept honest by tests):

| Feature | Cerys Desktop | Phone | Terminal |
|---|---|---|---|
| Talk with files/pictures | yes | yes | yes (`/attach`, `/clear`, `/copy`, `/files`, `/pictures`, `/queue`, `/help`) |
| Side question (`/btw`) | yes | no (use new chat) | yes |
| Modes chat/plan/build/research/auto | yes | no (work in project) | yes |
| Code changes/undo/roots/scan/scratchpad | yes | no (coding jobs instead) | yes |
| Editor and terminal | yes | no (too small) | no (run your own editor beside) |
| Choose model | yes | yes | yes (`/model`) |
| Look after models/load/test/compare/why/think | yes | no (heavy GPU) | yes (`/think`) |
| Settings/themes | yes | yes (settings; theme) | yes (`/settings`, `/theme`) |
| MCP servers | yes | no (manage on computer; uses tools) | yes (`/mcp`) |
| Skills | yes | yes | yes (`/skill`) |
| Voice | yes | yes | yes (`/voice`, `/listen`, `/mic`) |
| Brain shape/sketchboard | yes | yes (animated brain only; no sketchboard) | no (terminal can't draw) |
| Memory | yes | yes | yes (`/remember`, `/memory`, `/goals`) |
| Conversations kept/resume | yes | yes | yes (`/sessions`, `/resume`, `-c/-r`) |
| Agents/coding jobs | yes | yes | yes (`/agents`, `/subagent`; jobs by asking) |
| Scheduled tasks | yes | yes | yes (`/tasks`) |
| Planner | yes | yes | no (reads/adds via tools; `/planner` later) |
| Network log | yes | yes (Overview summary) | no (`/network` later) |
| Backup | no (`assistant/scripts/backup.py`) | no | no (`/backup` later) |
| Telegram | yes | yes | yes (`/telegram` management; token only in Settings) |
| Think Tank | yes | no (only Overview running) | no (own command `run.py`) |
| Encrypted data lock/unlock | yes | yes (phone unlock keeps key in memory) | no (`cerys-desktop state`) |
| Model door keys | yes | no (shown once on computer) | no (`assistant/scripts/model_keys.py`) |
| Freedom presets/own list | yes | yes | yes (`/permissions`) |
| Sandbox/tools/self-edit | no (Repl tab has commands) | no | yes (`/sandbox`, `/tools`, `/selfedit`) |
| Semantic project search | no (Repl tab has commands) | no | yes (`/index`, `/search`, `/clearindex`) |

### B. Command quick reference

- **Installer (`./install.sh`):** `--check`, `--cli-only`, `--yes`, `--packages`, `--force`, `--with PART`, `--without PART`, `--login LOGIN`, `--remove`, `--help`.
- **`cerys-desktop`:**
  - App & workspace: `cockpit [--demo --fullscreen --foreground --build --release --status --stop --log]`, `workspace [--status --list --stop --respawn M --no-attach --control --kitty]`, `doctor`, `install [--bin-dir --force --uninstall]`, `menu [--remove --exec --terminal --force]`, `lock`, `--health`, `--list`, `--cli`, `--menu`, `--version`.
  - Auth, state & privacy: `auth status|login|set-password|lock|reset [--yes]`, `state status|init|unlock|lock|encrypt|decrypt|store|store-run|migrate-mailbox|migrate-planner|migrate-kernel|migrate-artifacts`, `egress [--days --limit --summary --json --prune --keep]`, `bus forget ...`, `approve [ID]`.
  - Planner & peers: `planner remind|reminders [on|off|status] [--titles show|hide]`, `peer [--as --send --to --topic --reply-to --read --unread --limit]`.
- **`cerys` (terminal agent):**
  - Flags: `[dir]`, `--task "..." --root DIR [--result-json FILE]`, `-p/--print "..." [--output-format text|json|stream-json]`, `--mode ...`, `-c/--continue`, `-r/--resume [N|WORDS]`, `--tui`, `--cli`, `--version`.
  - Slash commands: `/help`, `/mode`, `/chat`, `/plan`, `/build`, `/research`, `/auto`, `/approve`, `/think`, `/settings`, `/config`, `/mcp`, `/tools`, `/model`, `/permissions`, `/sandbox`, `/roots`, `/grant`, `/ungrant`, `/theme`, `/voice`, `/listen`, `/mic`, `/btw`, `/clearbtw`, `/subagent`, `/skill`, `/skills`, `/selfedit`, `/remember`, `/memory`, `/goals`, `/scan`, `/focus`, `/index`, `/search`, `/clearindex`, `/save`, `/load`, `/resume`, `/sessions`, `/clear`, `/compact`, `/context`, `/usage`, `/scratchpad`, `/attach`, `/copy`, `/files`, `/pictures`, `/agents`, `/tasks`, `/telegram`, `/queue`, `/edits`, `/diff`, `/revert`, `/undo`, `/rewind`, `/quit`, `/exit`, `/q`.
- **Think Tank (`think-tank/.venv/bin/python run.py`):** `ask -q Q [--kind auto|ideas|scenario] [--constraint C] [--about-app|--no-about-app] [--from-stdin] [--events]`, `--industry/-i IND [--ideas N] [--dry-run] [--events]`, `council (--idea ID|--run ID|--motion TEXT) [--rounds N] [--pragmatist|--no-pragmatist] [--constraint C] [--from-stdin] [--events]`, `dashboard [--port P]`, `models [--provider P]`, `test [--provider P --model M --role R]`, `init`, `--version`.
- **Editor (`cerys-edit`):** `[FILE...]`, `--version`, `--help`; in-app `:handoff [redact]`, `:recover`, `:discard`, `:config`, `:term`, `:cerys ...`; review keys `A/Y/r/R/S/Q`.
- **Helper scripts:**
  - Under `assistant/scripts/`: `setup_server.sh`, `backup.py make|check|restore`, `model_keys.py add|list|revoke`, `use_model.py`, `setup_engine.py [--verify]`, `setup_model.py plan|run`, `new_pin.py`, `model_tools.py`, `setup_agents.py status|install|remove`.
  - Under `scripts/`: `cerys-desktop-identity.py init|show`, `cerys-desktop-capability.py mint|revoke`, `handoff-demo.sh`, `redact-bus.py`.

### C. HTTP API index (developer reference)

Brain `/api/*` routes require both an allowed `Tailscale-User-Login` header and an `Authorization: Bearer <token>` header (`/api/health` is exempt from the bearer token only, not the Tailscale login). Model door `/v1/*` routes require loopback and a per-tool model key.

- **Auth / health / chat:** `GET /api/health`, `/api/auth/check`; `GET/POST /api/conversations`, `POST /api/conversations/search`, `DELETE /api/conversations/{cid}`, `GET /api/conversations/{cid}/messages`; `POST /api/chat` (SSE); `POST /api/warm`; `GET /api/model`; `GET /api/privacy`, `POST /api/forget`; `GET /api/log`, `GET/POST /api/timings`.
- **Media / voice:** `GET /api/images/{name}`; `GET /api/attachments/{id}`, `POST /api/attachments/{id}/keep`; `POST /api/stt`, `WS /api/voice`, `POST /api/tts`, `GET /api/voices`, `PUT /api/voices/current`.
- **Memory / skills / notes / files:** `GET/PUT /api/memory`, `POST /api/memory/remember|forget`; `GET/PUT /api/system_prompt`; `GET/PUT/DELETE /api/skills...` (`PUT /api/skills/{name}`, `POST /api/skills/{name}/switch`, `DELETE`); `GET/PUT/DELETE /api/notes...`, `GET/PUT/DELETE /api/files...`, `POST /api/files/folder`.
- **Search / freedom / activity / models:** `POST /api/search` (Repls); `GET/PUT /api/freedom`, `POST /api/freedom/rules`, `DELETE /api/freedom/rules/{id}`; `GET/POST /api/activity`; `GET /api/agents`, `POST /api/agents/report`, `PUT /api/agents/settings`, `GET /api/agents/stream`; `GET /api/models`, `POST /api/models/light|activate|use|run`.
- **Tasks / reminders / push:** `GET /api/tasks`, `PUT /api/tasks/enabled`, `POST /api/tasks`, `PUT/DELETE /api/tasks/{tid}`, `POST /api/tasks/{tid}/run`; `GET/POST /api/reminders`, `DELETE /api/reminders/{rid}`, `POST /api/reminders/{rid}/ack`; `GET /api/push/key`, `/api/push/status`, `POST /api/push/subscribe|unsubscribe|test`.
- **Pending / jobs:** `GET /api/pending`, `POST /api/pending/{pid}/confirm|cancel`; `GET/POST/DELETE /api/jobs/projects...`, `GET /api/jobs`, `POST /api/jobs/ask`, `GET /api/jobs/{jid}`, `/logs`, `/stream`, `POST /steer|stop`, `DELETE`.
- **Telegram:** `GET/PUT /api/telegram`, `PUT/DELETE /api/telegram/bot`, `POST/DELETE /api/telegram/pair`, `POST /api/telegram/test`.
- **Desktop/phone bridge (`/api/cerys-desktop`):** `GET /state`, `POST /unlock|lock`, `GET /overview`, `GET /activity`, `POST /activity/run`, `POST /planner/events|event|event/save|event/skip|event/delete|notes|note|note/save|note/delete`.
- **Model door (`/v1`):** `GET /v1/models`, `POST /v1/chat/completions`.
- **Think Tank dashboard (`127.0.0.1:8420`):** `GET /api/meta`, `GET/PUT /api/config`, `PUT /api/secrets`, `GET /api/models`, `POST /api/models/test`, `POST/GET /api/runs`, `POST /api/runs/{id}/stop|search`, `GET /api/runs/{id}`, `/raw`, `GET /api/stats|ideas|signals|predictions`, `POST /api/ideas/{id}/feedback`.
- **Cockpit browser gateway:** `GET /api/status|snapshot|events`, `POST /api/login|lock|command` (loopback only, no CORS, origin/session checked).

### D. Keyboard shortcut master table

| App | Keys |
|---|---|
| **Desktop global** | `Ctrl/Cmd+K` palette, `Ctrl/Cmd+,` settings, `Ctrl/Cmd+L` lock, `F11` fullscreen, `F1` `/help`, `Esc` cascade, right-click context menus, shift+right-click native menu |
| **Desktop Repl** | `Shift+Tab` next mode, `Y`/`Enter` approve visible card, `N`/`Esc` deny, `Ctrl+V` paste picture, `/` commands/skills, `@` files, `!` command; `/btw` `C` copy/`Esc` close |
| **Desktop Editor** | `Ctrl+S` save, `Ctrl+P` quick open, `Ctrl+Shift+F` project search, `Ctrl+Shift+M` formatted view, `Ctrl+/` toggle comment, `Ctrl+B` sidebar, `Ctrl+\`` terminal, `Ctrl+Shift+C/V` terminal copy/paste, `Esc` close modals |
| **Desktop Brain** | `Space` start/tap/interrupt, `M` mute, `Esc` end voice, `B` sketchboard, two-tap confirm cards |
| **Phone chat** | Enter send, Shift+Enter newline, tap mic = PTT, wave/brain = hands-free, orb/tap answer-interrupt, Esc closes drawer, Android Back closes sheets→drawer→view→home→background |
| **Terminal `cerys` line REPL** | Enter send, `\`+Enter / Alt+Enter / Ctrl+J newline, Shift+Tab modes (auto skipped in careful), F9 PTT, Esc stops/completes/cancels, Ctrl+C stops/cancels/exits, Ctrl+D exit, Ctrl+V paste image/text, blank Enter stops speech, `y`/`n`/`a` prompts |
| **Terminal TUI** | Ctrl+Q quit, Ctrl+C stop, Shift+Tab mode, F9 PTT, F1 help, Ctrl+L clear, modal `y`/`n`/Esc, diff `r`/`a`/Esc |
| **Editor `cerys-edit`** | See §14.3/§14.4: normal/visual/insert/command/search, operators+text objects, `Ctrl+A` Cerys panel, `Ctrl+T` theme, `Ctrl+\` shell, `Ctrl+F` finder, `F9` PTT, review `A/Y/r/R/S/Q`, handoff `y/n/Esc`, splash keys |
| **Think Tank Council (Desktop)** | `G` gavel/resume while chamber focused |

### E. FAQ, limits and roadmap

- **Is my data sent anywhere by default?** No. Model calls stay local unless you add a remote model and approve switching to it. Web search, weather, push notifications, Telegram, and third-party coding jobs only run when you use or enable them. There is no telemetry, no accounts, and no update checks. See §16.1.
- **Can I try just the terminal agent first?** Yes — run `./install.sh --cli-only` to install only her brain and `cerys`, without the desktop window, voice, search, or Think Tank. You can re-run `./install.sh` later to add more parts.
- **Can I use a remote model?** Yes. Add an OpenAI-compatible API model (HTTPS URL + key) in Settings. Cerys asks before every switch, starts a fresh conversation so old local history isn't sent, keeps Planner closed, marks the UI "leaves this computer", and refuses remote models for Think Tank Ask and private councils.
- **Which models work best?** Tool-calling models with at least a 32k context window (64k recommended; see `docs/MODELS.md` by VRAM). Run `/model test` to measure tool use, honesty, and speed.
- **Why does she ask so often?** Cerys starts in **Moderate** mode, where work outside the project sandbox, typing/clicking, and risky actions ask first. Actions after reading private data, Planner changes, source edits, and the hard safety floor always ask. You can adjust presets and custom rules in Settings or `/permissions`.
- **Can I run without a GPU?** Yes — use a small quantized model and enable **light mode** (`/model light on`, or accept the prompt after testing a slow model). First replies take longer on CPU, and voice runs heavier on CPU, but core chat and tools still work.
- **Does she work offline?** Local chat, models, tools, voice, and the editor work fully offline. The phone PWA caches its interface and holds up to 20 typed messages when home is unreachable, then sends them when Tailscale reconnects.
- **What is not supported yet?**
  - **Current limits:** Linux only; desktop GUI automation needs Hyprland on Wayland; Android push notifications, alarms, wake word, and assistant button are not built yet; conversations, memory, and workspace notes are not covered by app-state encryption (use full-disk encryption); no external security audit; no automatic updates or automatic backups.
  - **Roadmap:** real-hardware installer validation and model scorecards, Android APK alongside release archives, conversation encryption, wider Wayland/X11 and macOS support, and direct Android notifications/alarms/wake word.
  - **Not planned:** cloud hosting, accounts, telemetry, or pretending she is human.
- **How do I contribute?** See §19.4 and `CONTRIBUTING.md` (Apache 2.0 licence, Contributor Covenant 2.1).

### F. Further reading

For shorter, focused references in this repository, see:
- `README.md`, `docs/INSTALL.md`, `docs/FEATURES.md`, `docs/PRIVACY.md`, `docs/ARCHITECTURE.md`, `docs/ENGINE.md`, `docs/MODELS.md`, `ROADMAP.md`, `SECURITY.md`, `CONTRIBUTING.md`
- Component docs: `assistant/README.md`, `apps/cockpit/README.md`, `apps/editor/README.md` (plus `apps/editor/docs/`), `think-tank/README.md` (plus `think-tank/docs/ASK.md` and `COUNCIL.md`), `cerys-kernel/README.md`, `contracts/README.md`.

