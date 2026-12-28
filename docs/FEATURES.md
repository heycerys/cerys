# Features, module by module

How far along each one is:

- **Ready**: in daily use, with tests.
- **Built**: works and has tests, but hasn't been used much outside them.
- **Planned**: not there yet. The [roadmap](../ROADMAP.md) has these.

**Contents:** [Cerys herself](#cerys-herself) · [Voice](#voice) · [Hands](#hands) · [Phone](#phone) · [Terminal](#terminal) · [Cerys Desktop](#cerys-desktop) ·
[Terminal editor](#terminal-editor) · [Coding jobs](#coding-jobs) · [Her models](#her-models) · [Kernel](#kernel) · [Privacy and security](#privacy-and-security)

---

## Cerys herself

The assistant: one conversation partner with one memory, wherever you talk to her. Code: `assistant/server/`.

| Feature | What it does | State |
|---|---|---|
| Conversations | Streamed answers with the steps she took above them. An answer that was cut off is kept, not lost | Ready |
| One memory | "Remember that I prefer tea." The same small file for the phone, voice, the app and the terminal; you can read and edit it | Ready |
| Web search | Through your own SearXNG. She reads a page when the snippets aren't enough, at most three lookups per question by default | Ready |
| Notes and files | Notes she keeps for you and files she writes, in one folder she can't get out of. Older versions are kept for a while | Ready |
| Reminders, timers, alarms | "Remind me tomorrow at nine." With notifications on your phone, or shown when you open the app | Ready |
| Your calendar | Reads and adds to the [Planner](#planner). Changing or deleting something waits for your tap | Ready |
| Photos | "What is this?" She sees the picture and answers follow-up questions. Needs a model that can see | Ready |
| Pictures from the web | "Show me a cardinal." Your computer fetches it, so your phone never contacts the site | Built |
| Files to take along | "Make me a CSV of..." makes a card to open, save or share. She can also send you a file from your computer | Ready |
| Skills | Instructions she follows when a task fits: 17 built in, more of your own. Type `/`, or she picks one. Saving one always asks you | Ready |
| Weather | For a place you shared with that one message. Nothing is tracked | Built |
| Scheduled tasks | Commands and questions she runs by herself. What could delete or send something waits for your approval. Off by default | Ready |
| Messages with other tools | MCP servers you add, in the app's Settings or with `/mcp`: one list for all of her, each tool allowed, asked about, or hidden | Built |
| A door for your tools | Programs on this computer can use her model through an OpenAI-style address, each with a key of its own | Ready |

## Voice

Speech is recognised and spoken on your computer. Code: `assistant/server/voice.py`, `stt.py`, `tts.py`, `assistant/desk/listen.py`.

| Feature | What it does | State |
|---|---|---|
| Hands-free chat | She listens, answers when you pause, and listens again. A finished thought ends your turn; "and..." doesn't | Ready |
| Talk over her | She stops when you say something, and carries on when it was only a cough | Built |
| Wake word | Say her name at your desk. The listening happens on your computer | Ready |
| Push-to-talk | One key in the terminal and the editor, one button on the phone | Ready |
| Her voice | Kokoro on the processor, sentence by sentence while she still writes, all equally loud | Ready |
| Expression | Laughs, sighs and changes of tone, with a second voice engine on the graphics card. Optional | Built |
| Dictation help | File names and proper names come out right, everything else stays as you said it | Ready |
| Nothing recorded | Audio stays in memory until it is written down as text, and is then dropped | Ready |

## Hands

Cerys working on your computers, as you. Code: `assistant/server/hands.py`, `assistant/desk/desktop.py`.

| Feature | What it does | State |
|---|---|---|
| Files | Lists, reads and searches, except private places: keys, browser profiles, password stores and whatever you add | Ready |
| Commands | Runs them and tells you what happened. Never with `sudo` | Ready |
| Windows and apps | Opens, focuses and closes them, on a free workspace if you like. Needs Hyprland on Wayland | Ready |
| Keyboard, mouse, clipboard | Types and clicks, and checks which window is in front before she does | Ready |
| Screenshots | She looks at the screen, or only at a page she made, without opening anything on yours | Ready |
| A second computer | The same hands on a laptop, over your own SSH | Ready |
| How free she is | Careful, moderate or free, in Settings, on the phone and with `/permissions`. You start with moderate: she works by herself in a project's sandbox, and asks before the rest | Ready |
| Your own list | Allow, ask or block a command, a folder, a website or something she can do. It holds in every preset | Ready |
| Guard on sending | Once she has read something private, a command that could send it away waits for you, whatever you allowed | Ready |

## Phone

No port is opened to the internet: your phone reaches your computer through your own Tailscale network. Code: `assistant/web/`, `assistant/android/`.

| Feature | What it does | State |
|---|---|---|
| Web app | Install it from the browser on an iPhone or Android phone. No app store | Ready |
| Android app | The same pages with voice chat while the screen is locked, and two widgets for the home screen | Built |
| Voice chat, photos, location | Each only when you tap it. A photo loses its hidden data before it is sent | Ready |
| Confirmation cards | The exact command or change, with Confirm and Cancel | Ready |
| Planner, overview, agents | Your calendar and notes, what is running, and which agent needs you | Built |
| Coding jobs | Start one by asking, watch its log, stop it, or steer it | Built |
| Notifications | Reminders and finished jobs. The text is encrypted for your phone | Built |
| Works when home is away | Says so, keeps what you typed, and sends it later | Ready |
| Telegram | Write to her through a bot of your own. Private answers stay in her app, and every change waits there. Off by default | Built |

## Terminal

`cerys` in a project folder: a coding and research agent. Code: `assistant/desk/`.

| Feature | What it does | State |
|---|---|---|
| Five modes | Chat; plan (read-only until you approve); build; research (a report with sources); auto (until it is done) | Ready |
| 90 tools | Reading, editing, searching, tests, git, web, documents, notebooks, shells that stay open, and more | Ready |
| A sandbox for commands | They write only in your project, temporary folders and build caches, see no keys, and can't reach Docker or systemd | Ready |
| Undo | Every edit is a step you can look at, undo and go back past, also after a restart | Ready |
| Helpers | Sub-agents with a clean context for wide searches or side work | Ready |
| Long sessions | Older turns are summed up when the window fills. The plan and the notes survive it | Ready |
| Language servers | Errors right after an edit, definitions and references, when one is installed | Built |
| Search over your documents | An index of a folder, kept on your computer | Built |
| Rules and hooks | Which commands may run, are asked about or are refused; programs of your own around her tools | Built |
| Type while she works | Messages wait in line, `/btw` asks something on the side, Esc stops her | Ready |
| Settings | `/settings`: everything you can set and what it does. The menu shows names and values while you type | Built |
| Looks | Three skins. Pictures show in the terminal when it can draw them | Ready |

## Cerys Desktop

One window for all of it. `bin/cerys-desktop cockpit`. Code: `apps/cockpit/`.

### Home
Greeting, what changed since you were last here, what is running, and a **Privacy** card with what was sent out in the last days.

![Home, further down: the Privacy card counts six requests by what they were for, and says how the log is kept](images/home-privacy.png)

### Brain
Her brain as a living picture: regions light up with the kind of thing she is doing anywhere, never with what is said.

| Feature | What it does | State |
|---|---|---|
| Live activity | Thinking, hands, files, web, memory, your voice, her voice: each has its place | Ready |
| 17 other shapes | A galaxy, a helix, an ocean, a word she spells. Ask her, or pick one | Ready |
| Voice mode | Hands-free chat at your desk, with the words of what she says forming in the picture | Ready |
| Sketchboard | Write and draw together. Nothing reaches her until you press Send | Ready |

| | |
|---|---|
| ![The activity constellation: a cluster of light for each kind of thing she does](images/brain-constellation.png) | ![The core: a sphere of light around a second one](images/brain-core.png) |
| **Activity constellation:** each cluster grows while she does that kind of thing | **Core** |

### Think Tank
Questions that deserve more than an answer, on your own model. Code: `think-tank/`.

| Feature | What it does | State |
|---|---|---|
| Ask | Any question, or a situation to get out of. It thinks in several ways, attacks its own answers and scores what survives. Never on a model somewhere else | Ready |
| Research runs | One industry: early signs on the web, predictions, ideas, a critic, a ranked report | Ready |
| The Council | Three or four seats argue one idea in turns. You hold the gavel, and it ends with a verdict | Ready |
| Searches with a yes | You see every web search word for word before it goes out, and can change or refuse it | Ready |
| It knows Cerys | Asked about her or itself, it reads the documents of this repository first | Ready |

### Model
What her model is doing: speed, memory, requests and temperatures, read-only. Strata tells the most; with Ollama and llama.cpp you see their memory and her own last answers. See [Her models](#her-models).

![Her models: size, where each one stands, when it was last used, and a button that compares them](images/model-hers.png)

### Planner

| Feature | What it does | State |
|---|---|---|
| Calendar | Month view, repeating events, reminders on the desktop | Ready |
| Notes | Markdown with tags, search and a preview | Ready |
| Tasks | What Cerys runs by herself, with the last results | Ready |
| Encryption | Notes and calendar are encrypted once you turn that on | Ready |

### Agents
Every AI agent on your computers: Cerys, Claude Code, OpenCode, or any program you wrap. What *kind* of thing each one does, and which one needs you. Never prompts,
answers or paths; file names only if you want them.

### Editor
A code editor over one folder: tabs, quick open, project search, colours for about seventy kinds of file, Markdown shown as a page and CSV as a table, and a real terminal below.

### Repl
The terminal's Cerys in a window: diffs, plans, approvals, attachments, a queue for what you type meanwhile, and a side channel for quick questions.

### Settings
Her voice, models, how free she is, skills, MCP servers, keys, Telegram, notifications, password, auto-lock, and where everything is kept.

## Terminal editor

`cerys-edit`: Vim's keys, written in Nim. Code: `apps/editor/`. Guides: [keys](../apps/editor/docs/keys.md), [tips](../apps/editor/docs/tips.md).

| Feature | What it does | State |
|---|---|---|
| Vim's language | Motions, operators, text objects, registers, counts and `.`, checked in 558 cases against real Vim | Ready |
| Cerys beside you | She sees the open buffers. Her changes are proposals: accept or refuse each one | Ready |
| Big files | A rope buffer: a 100 MB file opens, edits and searches without waiting | Ready |
| Panes | A real shell, a fuzzy file finder, tabs, the mouse | Ready |
| Crash recovery | Unsaved work comes back. Files like `.env` are never kept anywhere | Ready |
| Hand-off | Send a selection to a sandboxed tool, for example to black out names, with one approval | Ready |

## Coding jobs

Work that goes on while you do something else. Code: `assistant/server/jobs.py`.

| Feature | What it does | State |
|---|---|---|
| By asking | "Start a coding job called weather page in my projects folder: a page that shows the forecast" | Ready |
| Three workers | Cerys on your own model, or Claude Code or OpenCode if you have them. Those send the project to their provider, and the app says so | Ready |
| A copy, not your folder | An existing project gets its own git worktree and branch | Ready |
| Sandboxed | Writes only in its folder, sees no keys | Ready |
| Stop and steer | Stop a job and send it on in another direction, with what it had | Built |

## Her models

| Feature | What it does | State |
|---|---|---|
| Any model, one click | Finds the models in Ollama and in your folders, and says what can run each of them, what is best and whether it fits. "Use" tests a model, then she uses it in the app, on the phone and in the terminal | Built |
| Ollama and llama.cpp | Ollama as you have it, with a window that is big enough for her. llama.cpp as a service of hers, without a network of its own, started when she needs it. A server you started yourself is used too | Built |
| Models without tool calls | If a model can't call tools itself but can write them down, she uses them that way. If it can't do that either, it only talks, and the list says so | Built |
| One graphics card | Before one program loads a model, the others let go of theirs | Built |
| Any other server | Anything with an OpenAI-compatible address on this computer: vLLM, LM Studio. Add it by its address | Built |
| Strata engine | Her own copy in a network of its own, loaded on demand, three models to switch between: [docs/ENGINE.md](ENGINE.md) | Ready |
| A test before you trust it | `/model test`: does this model use her tools, or only say so? Does it make things up? How fast is it? One of three grades, in the app and the terminal | Built |
| Models to try | A list by graphics memory, with licences, and a suggestion for your computer: [docs/MODELS.md](MODELS.md) | Built |
| A model somewhere else | Add it by address and key. It is never used by itself: every switch to it asks, and the app says it isn't local | Built |

## Kernel

A small program between tools and your computer. Code: `cerys-kernel/`.

| Feature | What it does | State |
|---|---|---|
| Approvals | A signed, single-use yes for one exact command | Ready |
| Sandbox | A command gets no network, no private files and few system calls, unless its approval says otherwise | Ready |
| Audit trail | Each line is chained to the one before, so a changed or missing line shows | Ready |
| Vault and message bus | Secrets under one key; messages between the parts, with contracts they are checked against | Ready |

## Privacy and security

The whole story is in [PRIVACY.md](PRIVACY.md) and [SECURITY.md](../SECURITY.md).

| Feature | What it does | State |
|---|---|---|
| Network log | Where something went, when, how much and why; never what. `bin/cerys-desktop egress`, kept for 30 days | Ready |
| Encryption | Planner, mailbox, audit trail and more, with your password. Off until `bin/cerys-desktop state init` | Ready |
| Login and auto-lock | The app is behind a password and locks itself | Ready |
| Cleaning up | Conversations, logs, photos and old versions go by themselves. Forget everything is one button | Ready |
| Private names | Files called `.env`, `*.key` or `*secret*` are refused by every tool | Ready |
| Other people's words are data | Text from pages, files and messages is marked, and what it asks for isn't done by itself | Ready |
| Backups | Her memory, conversations and settings in one encrypted file, wherever you want it, and the way back (`assistant/scripts/backup.py`) | Built |
