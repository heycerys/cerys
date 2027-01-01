# Changelog

What changed, for people who use Cerys. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions will follow
[Semantic Versioning](https://semver.org/) from the first release on.

## [0.7.0] - 2027-01-01

The first release. Under the Apache License 2.0.

### Added

- Cerys: her brain, voice, hands, skills and memory (`assistant/`).
- The phone's web app and the Android app.
- The terminal agent, with a sandbox for her commands.
- The desktop app: Home, Brain, Think Tank, Model, Planner, Agents, Editor, Repl and Settings.
- The Think Tank: Ask, research runs and the Council (`think-tank/`).
- The terminal editor.
- The kernel: approvals, sandbox, message bus, vault and audit trail.
- Any model in one click: the models in Ollama and in your folders, what can run them, whether they fit, and a test before she uses one.
- Light mode, for a computer without a graphics card: ten tools and short instructions, so that her first answer takes about a minute instead of many. She offers it when her test finds that the computer reads slowly,
  and shows how long the reading still takes.
- Models of every Strata version, side by side: a new one needs one click, and the older ones stay as they are.
- A test that also shows whether a model makes things up, and a list of models to try (`docs/MODELS.md`).
- How free she is, as a choice: careful, moderate (where you start) or free, and a list of your own to allow, ask or block. One choice for the app, the phone and the terminal.
- `/settings` and `/mcp` in the terminal, MCP servers in the app's Settings, and one list of servers for all of her.
- An installer, `install.sh`: parts to choose from, a look before it changes anything, and a way to take it off again.
- An archive for each release with the window, the kernel and the editor finished, so that nothing has to be compiled (`scripts/build-release.sh`).
- Colours for about seventy kinds of file in the app's editor, from TOML and YAML to Dockerfiles, in every theme; Markdown shown as a page and CSV as a table (Ctrl+Shift+M).
- Backups in one encrypted file, and the way back (`assistant/scripts/backup.py`).
- One skills folder (`~/.config/cerys/skills`) shared across the phone, the terminal and the app.
- The licence of every package an installation gets (`docs/LICENCES.md`).

### Security

- An MCP server at an address asks before every use, for her brain too.
- Actions that change something ask first by default.
- Keys of Google, Tailscale, Hugging Face and Telegram and GitHub's newer tokens are blanked out before anything is stored, like the others.
- The rules of her sandbox and her guard can only be changed after `/selfedit`, like the rest of her source (in free mode, approving the first edit of her source grants self-edit for the session).
- Security, privacy and locking hardening across the app, kernel, editor, Android and shared state migration.
