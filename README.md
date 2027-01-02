<p align="center">
  <img src="docs/images/icon.png" width="112" alt="Cerys mark: an open ring with an inner counter-arc and a single point at the center">
</p>

<h1 align="center">Cerys</h1>

<p align="center">
  <b>A private AI assistant that lives on your own computer.</b><br>
  One assistant, one model, one memory: on your desktop, on your phone, in your terminal, and by voice.
</p>

<p align="center">
  <img alt="Status: early release" src="https://img.shields.io/badge/status-early_release-c9b6f0">
  <img alt="Platform: Linux" src="https://img.shields.io/badge/platform-Linux-9ccfd8">
  <img alt="Telemetry: none" src="https://img.shields.io/badge/telemetry-none-93d9b8">
  <img alt="Licence: Apache 2.0" src="https://img.shields.io/badge/licence-Apache%202.0-9ccfd8">
  <img alt="Models: your own" src="https://img.shields.io/badge/models-your%20own-e8c07d">
</p>

<p align="center">
  <a href="docs/FEATURES.md">Features</a> ·
  <a href="docs/INSTALL.md">Install</a> ·
  <a href="GUIDE.md">User Guide</a> ·
  <a href="docs/PRIVACY.md">Privacy</a> ·
  <a href="docs/ARCHITECTURE.md">Architecture</a> ·
  <a href="ROADMAP.md">Roadmap</a> ·
  <a href="CONTRIBUTING.md">Contributing</a>
</p>

![Cerys's brain in the app: a network of light in the shape of a brain, with the front lit up while she listens](docs/images/brain.png)

Cerys (said *SEH-riss*) is a local AI ecosystem, not a model runner. She does not run model weights herself — you connect her to Ollama, llama.cpp, Strata, or any OpenAI-compatible server. Around that model, Cerys provides the rest: the assistant and coding agent (Brain, Desk, Think Tank), the apps you work in (Cerys
Desktop, terminal, editor, phone, voice), and the security layer underneath (Kernel, sandboxes, approvals, network log).


> [!NOTE]
> **This is an early release.** It runs every day on the computer it was made on, and the [installer](docs/INSTALL.md) works in clean containers of five Linux systems, but few others
> have used it, and only Linux is supported. See [what is missing](ROADMAP.md).

## Why Cerys

- **She is the same everywhere.** The chat on your phone, the one in the app and the one in a terminal are one assistant with one memory.
- **She is yours.** Bring your own model engine — Ollama, llama.cpp, Strata, or any OpenAI-compatible address. No account, no telemetry, no update check.
- **She shows her work.** Every request that leaves the computer is a row in a log you can read, and the log says what it can't see.
- **You choose how free she is.** Careful, moderate or free, and a list of your own to block or allow. You start with moderate: in a project she works in a sandbox, and the rest waits for your yes. What can't be undone always waits.
- **She has company.** One page shows every AI agent at work on your computers, hers and others, and which one needs you.

## On your phone

<p align="center">
  <img src="docs/images/phone.png" width="760" alt="Three phone screens: an answer with the steps she took, a command waiting for a tap, and hands-free voice chat">
</p>

## In Cerys Desktop

| | |
|---|---|
| ![Home: an approval that waits, what she just did, and what the system runs on](docs/images/home.png) | ![Her change to a Python file, in red and green, and a command that waits for a yes](docs/images/repl.png) |
| **Home:** what waits for you, and what she just did | **Repl:** she shows each change, and asks before a command |
| ![Two web searches, word for word; one is marked as personal and not ticked](docs/images/think-tank.png) | ![Three seats argue about an idea: Champion, Devil's Advocate and Scribe](docs/images/think-tank-council.png) |
| **Think Tank:** a question, researched. You see each search before it goes out | **The Council:** an idea, argued over until there is a verdict |
| ![The model at work: speed, load, memory and temperature with their curves](docs/images/model.png) | ![A month in the planner, with three things today](docs/images/planner.png) |
| **Model:** what it is doing, live | **Planner:** calendar, notes, and tasks she runs by herself |
| ![Agents at work, and one that waits for an answer](docs/images/agents.png) | ![A Python file in the editor, with the project beside it](docs/images/editor.png) |
| **Agents:** every AI agent on your computers, live | **Editor:** a code editor with a terminal |
| ![Three presets, careful, moderate and free, and a list of one's own](docs/images/settings.png) | ![Clusters of light, one for each kind of thing she does](docs/images/brain-constellation.png) |
| **Settings:** how free she is, and your own list | **Brain:** one of her shapes, a cluster for each kind of thing she does |

<sub>All pictures are the demo, with made-up content, in the theme Widow. There are three more: Moonsilk, which you start with, Graphite and Parchment.</sub>

## Features

The short version. **[The full list, module by module](docs/FEATURES.md)**, says for each one how far along it is.

| Module | What it does |
|---|---|
| [Cerys herself](docs/FEATURES.md#cerys-herself) | Chat, memory, web search, notes and files, reminders, skills, photos, weather |
| [Voice](docs/FEATURES.md#voice) | Hands-free conversation, a wake word, push-to-talk, a voice that laughs when it should |
| [Hands](docs/FEATURES.md#hands) | Files, commands, windows, typing, mouse and screenshots, on this computer and a second one |
| [Phone](docs/FEATURES.md#phone) | A web app for iPhone and Android, an Android app with widgets, notifications, Telegram |
| [Terminal](docs/FEATURES.md#terminal) | A coding and research agent with plan, build, research and auto modes |
| [Cerys Desktop](docs/FEATURES.md#cerys-desktop) | Home, Brain, Think Tank, Model, Planner, Agents, Editor, Repl and Settings in one window |
| [Think Tank](docs/FEATURES.md#think-tank) | Hard questions, research and a council that argues, on your own model, with every search shown first |
| [Editor](docs/FEATURES.md#terminal-editor) | A terminal editor with Vim's keys, where her changes wait for your yes |
| [Coding jobs](docs/FEATURES.md#coding-jobs) | Work that goes on without you, in a copy of the project, by Cerys, Claude Code or OpenCode |
| [Her models](docs/FEATURES.md#her-models) | Your own server, three slots to switch between, and a test that shows whether a model really uses her tools |
| [Kernel](docs/FEATURES.md#kernel) | Single-use approvals, a sandbox for plugins, and a message bus with checked contracts |
| [Privacy and security](docs/FEATURES.md#privacy-and-security) | Network log, encryption, sandboxes, approvals, an audit trail that shows tampering |

## Install

The easiest way on Linux is a [prebuilt release](https://github.com/cryybash/cerys/releases) (nothing to compile — the desktop window, kernel, editor and UI are already built):

```bash
sha256sum --check SHA256SUMS
minisign -Vm SHA256SUMS -P RWTbEyZemRkUwf/fI61NvCk8Qh1gvSQxTGmWKzl5SVJE/o8fUmWZ4oZK
tar -xf cerys-desktop-*.tar.xz
cd cerys-desktop-*
./install.sh
```

Or install straight from git:

```bash
git clone https://github.com/cryybash/cerys.git ~/cerys
cd ~/cerys
./install.sh --check   # inspect first: what is here, what is missing
./install.sh           # interactive setup; undo anytime with --remove
```

Only want to try the terminal agent first, without the desktop window or extras?

```bash
./install.sh --cli-only   # terminal agent only, no desktop window or extras
cerys                     # launch in any project folder
```

It runs as your own user (never root), asks before any `sudo`, and lets you pick which parts to install. Full guide, models, Ubuntu AppArmor sandbox notes, and phone setup: [docs/INSTALL.md](docs/INSTALL.md).

## Try the demo

Want to look around with made-up data and no model first? You need Python 3.13 or newer, Node 22 or newer, and libsodium:

```bash
git clone https://github.com/cryybash/cerys.git ~/cerys
cd ~/cerys
npm --prefix apps/cockpit/ui ci && npm --prefix apps/cockpit/ui run build
python3 bin/cerys-desktop auth set-password  # the app has a login, demo too
python3 apps/cockpit/gateway.py --demo       # opens locally in your browser
```

## Privacy, in short

| | |
|---|---|
| **Stays here** | Your conversations, memory, voice, photos, notes and calendar. The model, speech recognition and her voice run locally |
| **Leaves, when you use it** | Web searches (the Think Tank asks before each one), pages she opens, the weather for a place you shared, notifications (encrypted), Telegram, coding jobs by other companies' agents |
| **Off until you turn it on** | A model somewhere else, Telegram, notifications, scheduled tasks |
| **Never** | Telemetry, accounts, update checks |

What is kept, for how long, and how to check it: [docs/PRIVACY.md](docs/PRIVACY.md).

## How it fits together
Four layers, from what you touch down to the model:

    - **The apps** — Phone, Cerys Desktop, Terminal, and Editor: the interfaces you use.
    - **The agent** — Brain, Desk, and Think Tank: memory, tools, modes, and research runs.
    - **The foundation** — Kernel and `shared/`: approvals, sandboxes, encryption, and audit trail.
    - **Your model engine (external)** — Ollama, llama.cpp, Strata, or another OpenAI-compatible server.

```mermaid
flowchart LR
    phone["Phone<br>web app, Android, Telegram"] --> brain
    app["The app<br>desktop window"] --> desk
    term["Terminal<br>cerys"] --> desk
    editor["Editor<br>cerys-edit"] --> desk
    app --> brain
    desk["Desk<br>tools, modes, sandbox"] --> brain
    brain["Brain<br>one conversation, one memory"] --> model[("Your model<br>on this computer")]
    desk --> model
    app -.-> kernel["Kernel<br>approvals, sandbox, audit trail"]
    editor -.-> kernel
```

More in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

| Folder | What is in it |
|---|---|
| [`assistant/`](assistant/README.md) | Cerys: her brain, her terminal half, the phone's web app, the Android app, her skills |
| [`think-tank/`](think-tank/README.md) | The engine behind the Think Tank: Ask, research runs and the Council |
| [`apps/cockpit/`](apps/cockpit/README.md) | The desktop app (Python, Svelte, Tauri) |
| [`apps/editor/`](apps/editor/README.md) | The terminal editor (Nim) |
| [`cerys-kernel/`](cerys-kernel/README.md) | Approvals, sandbox, message bus, vault and audit trail (Nim) |
| [`contracts/`](contracts/README.md), `bindings/` | The messages between the parts, and the code generated from them |
| `shared/` | Login, encryption, planner, network log, themes |
| `plugins/` | Tools the kernel runs in its sandbox |

## Tests

```bash
scripts/check-kernel.sh             # the kernel
scripts/check-cockpit.sh            # the app
scripts/check-cockpit-ui.sh         # its window, in a headless browser
assistant/scripts/run_tests.sh      # Cerys: brain, phone pages, voice, desk
```

They use throwaway folders and no model. [CONTRIBUTING.md](CONTRIBUTING.md) has the rest.

## Contributing, security, licence

- Questions, bugs and ideas: open an issue. Before you write code, read [CONTRIBUTING.md](CONTRIBUTING.md).
- Found a hole? Please report it in private: [SECURITY.md](SECURITY.md).
- **Licence:** [Apache 2.0](LICENSE). You may use, change and share it, also in something you sell, if you keep the notices. Other people's work in here keeps its own
  licence: [THIRD_PARTY.md](THIRD_PARTY.md), and what an installation gets from elsewhere: [docs/LICENCES.md](docs/LICENCES.md).
