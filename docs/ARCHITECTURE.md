# Architecture

```mermaid
flowchart TB
    subgraph you["What you touch"]
        phone["Phone<br>assistant/web, assistant/android"]
        window["The app<br>apps/cockpit"]
        repl["Terminal<br>assistant/desk"]
        edit["Editor<br>apps/editor"]
    end
    subgraph her["Cerys"]
        brain["Brain: assistant/server<br>FastAPI on 127.0.0.1:8190"]
        desk["Desk: assistant/desk<br>agent loop, tools, modes"]
        store[("SQLite, notes, memory<br>~/.local/share/cerys")]
    end
    subgraph below["Below"]
        kernel["Kernel: cerys-kernel<br>approvals, sandbox, bus, audit trail"]
        shared["shared/<br>login, encryption, planner, network log"]
    end
    tank["Think Tank: think-tank<br>a process for each run"]
    model[("Model server<br>OpenAI-compatible")]

    phone -->|"HTTPS over Tailscale"| brain
    window --> desk
    window --> brain
    window -->|"starts it, reads its events"| tank
    tank -->|"its own key"| brain
    repl --> desk
    edit -->|"Editor Agent Protocol, fd 3"| desk
    desk -->|"memory, activity, voice"| brain
    brain --> store
    brain --> model
    desk --> model
    window --> shared
    brain --> shared
    window -.->|"Unix socket"| kernel
    edit -.->|"Unix socket"| kernel
```

## The parts

**Brain** (`assistant/server`, Python). One process, one conversation store, one memory. It serves the phone's web app, runs the chat loop with its tools, listens and speaks, keeps
reminders and scheduled tasks, starts coding jobs, and is the one place where "what is Cerys doing right now" is known. It listens on the loopback address only.

**Desk** (`assistant/desk`, Python). The agent for work on a project: modes, about 90 tools, permissions, sandbox, checkpoints, sub-agents. The terminal, the app's Repl and the editor's
panel are three faces of the same session class. It has no memory of its own; it asks the brain.

**App** (`apps/cockpit`, Python, Svelte, Tauri). A gateway that offers a fixed list of typed commands, and a window that calls them. The window has no general access to the system: no shell, no
file dialog, no network. In the desktop build they talk over stdin and stdout, so there is no port at all.

**Think Tank** (`think-tank`, Python). Ask, research runs and the Council. The app starts it as a process of its own, reads its events line by line and gives it the owner's yes to a
search. It uses her model through the brain, with a key that opens nothing else, and keeps its data in its own folder.

**Kernel** (`cerys-kernel`, Nim). What has to be true whatever the rest does: a human's signed approval is used once, a contained command stays contained, the audit trail can't be changed
unseen. It has no idea what an assistant is.

**Editor** (`apps/editor`, Nim). Works without any of the others. When Cerys is there, her changes come in as proposals.

**Shared** (`shared`, Python). What more than one part needs: login, encryption at rest, planner, mailbox, network log, themes. **Contracts** (`contracts`) are JSON schemas for what the
parts say to each other; the code in `bindings` is generated from them.

## Rules that hold everywhere

1. **The window is not trusted with more than it needs.** It sends typed commands; the gateway decides.
2. **Text from outside is data.** Pages, files, messages and tool results are marked as such before a model sees them.
3. **One rule, one file.** What may be deleted, sent or run is decided in one module that both brain and desk import (`assistant/scripts/*_rule.py`, `sandbox.py`).
4. **What leaves is counted.** A new network call without a row in the log is a bug.
5. **Nothing here is needed by the kernel.** It imports none of the rest, and a check keeps it so (`scripts/check-boundary.sh`).

## Adding a part

A folder in `addons/<name>/` with an `addon.json` adds a tab, commands and tests without a change to the rest: `shared/addons.py` says how. A tool that runs in the kernel's sandbox is a
plugin; `plugins/redact` is the example.
