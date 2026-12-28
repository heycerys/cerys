# Editor Agent Protocol (version 2)

How a local coding agent (Cerys) lives inside the editor. There is **one Cerys**: in
the editor she runs her own REPL, unchanged, in a panel, and this protocol adds the
editor on top. She sees every open buffer live, knows where the user is, and
her file edits arrive as **changes the user accepts or rejects**.

- Editor side: `editorcore/src/editorcore/agent.nim` (the host, no I/O; tests
  `editorcore/tests/t_agent.nim`), `editorcore/src/editorui/panel.nim` (the panel,
  the child process, the review keys; tests `editorcore/tests/t_ui.nim`).
- Cerys's side: `assistant/desk/editor_bridge.py` (tests
  `tests/test_editor_bridge.py` in her repo).

## Transport

- The editor starts the agent's normal interactive command (`[agent] command`,
  `cerys-desktop` by default) in a **pseudo-terminal** in the agent panel, in the
  project root. Her REPL draws itself there exactly as in her own terminal:
  chat, slash commands, modes, subagents, research, skills, memory, model
  switching, safety confirmations, voice and ears (F9 and the wake word run
  in her process; the editor forwards keys while the panel has the focus).
- The protocol runs over a **private socketpair** whose other end is the
  agent's **file descriptor 3**, announced as `CERYS_EDIT_AGENT_FD=3` (and
  `CERYS_EDIT_AGENT_PROTOCOL=2`). Nothing goes through the filesystem or the
  network. An agent that ignores the variable is simply a terminal program in
  the panel. The agent should not pass fd 3 or the variable to its own
  children (Cerys's bridge unsets it and marks the fd non-inheritable).
- **JSON-RPC 2.0, one JSON object per line** (UTF-8, `\n` inside strings
  escaped). Both sides send requests, responses and notifications.
- **Positions** are `[row, col]`, 0-based, `col` in **code points**. A range
  is `start` (included) to `end` (excluded).
- A buffer's text is its lines joined with `"\n"` (no final newline; the
  file's own line endings and final newline are the editor's business).

## Handshake

The editor → agent, request `initialize`:

```json
{"jsonrpc":"2.0","id":1,"method":"initialize","params":{
  "protocolVersion":2,
  "client":{"name":"cerys-edit","version":"0.4.0-dev"},
  "root":"/home/u/project",
  "privacy":{"allowRemote":false,"sensitivePaths":[".env","*.key","..."]},
  "capabilities":{"methods":["editor/getState","buffer/read","buffer/edit","buffer/propose",
                  "editor/open","editor/tab","editor/save","editor/term","editor/ex",
                  "editor/keys","editor/focus","editor/notify","agent/output",
                  "agent/status","agent/model","agent/confirm"],
                  "keys":true,"ex":true,"review":true}}}
```

Agent → the editor, result:

```json
{"jsonrpc":"2.0","id":1,"result":{"name":"cerys","version":"3.0.0",
  "model":{"name":"qwen3:14b","local":true}}}
```

`model.local` must be `true` only when the model runs on this machine or the
user's own box (Ollama). **If it is missing or false, the editor sends no buffer
text at all** (unless the user set `allow_remote`). The editor then sends
`initialized` and the full picture: one `editor/didOpen` per buffer and a
`editor/state`. Before the handshake finishes, the editor refuses every request
(`-32004`).

## The editor → agent notifications: the live context

| method | params | meaning |
|---|---|---|
| `editor/didOpen` | `{doc: Meta, text?}` | a buffer appeared, **or a fresh start** for one the agent already has (new path, access changed, or too many edits at once): replace the mirror |
| `editor/didChange` | `{doc: id, version, changes?: [{start, end, text}]}` | apply `changes` **in order**, each in the coordinates left by the one before; `changes` is absent when the buffer isn't mirrored |
| `editor/didClose` | `{doc: id}` | tab closed |
| `editor/state` | `{mode, activeDoc, cursor, selection, modified: [ids], tabs: [ids], activeTab, pending, panes?, cmdline?}` | whenever it changes (cursor moves too) |
| `agent/voice` | `{action}` | the user pressed a voice key in the editor: `ptt` (push-to-talk toggle; what was said is sent as a turn), `voice-on`/`voice-off`/`voice-toggle` (spoken replies), `wake-on`/`wake-off`/`wake-toggle` (the wake word), `stop` (stop talking) |

`Meta = {id, path, name, version, lines, modified, access, reason?}`;
`access` is `"full"` (mirrored), `"on-demand"` (too big, `max_sync_bytes`:
read with `buffer/read`) or `"none"` (no text ever: a sensitive path, or a
model that isn't local; `reason` says which).

`version` goes up by one for every edit to the buffer (the user's typing,
undo, redo, `:s`, accepted agent changes). The agent's mirror changes
**only** through `didOpen`/`didChange`.

`tabs` lists the open tabs in order (doc ids), `activeTab` is its index,
`pending` is how many of the agent's hunks are waiting for the user, and
`panes` (when the front end has panes) is
`{"terminal": {visible, running}, "panel": {visible, focused}}`. These are
how the agent notices the user opening a tab, switching tabs, opening the
terminal or starting a review.

`selection = {mode: "char"|"line"|"block", start, end}` with **inclusive**
ends (Vim's visual area), or `null`.

## Agent → the editor requests

| method | params | result |
|---|---|---|
| `editor/getState` | `{}` | `editor/state` fields + `docs: [Meta]` + `agent: {model, local, allowRemote}` |
| `buffer/read` | `{doc, start?, end?}` (rows, end excluded) | `{version, start, end, total, lines, truncated}` (100 000 lines max) |
| `buffer/propose` | `{doc \| path, text, baseVersion?, label?}` | when the user has decided: `{accepted, rejected, stale, hunks, saved, version, closed?, note?}` |
| `buffer/edit` | `{doc, baseVersion, edits: [{start, end?, text}], label?}` | `{version}` (applied at once: no review) |
| `editor/open` | `{path?, newTab?}` | `{opened, doc: Meta, activeDoc, tabs: [ids]}` |
| `editor/tab` | `{action: "new"\|"next"\|"prev"\|"close"\|"select", path?, doc?, index?, force?}` | `{ok, note?, activeDoc, tabs: [ids]}` |
| `editor/save` | `{doc?, path?, force?}` | `{saved, doc: Meta, path, note?}` |
| `editor/term` | `{action?: "show"\|"hide"\|"toggle"\|"stop"}` | `{ok, action, note}` |
| `editor/ex` | `{command}` | `{mode, messages: [{kind, text}], pager?, quitBlocked?}` |
| `editor/keys` | `{keys}` (Vim notation) | same as `editor/ex` |
| `editor/focus` | `{doc}` | `{activeDoc}` |
| `editor/notify` | `{text, kind?}` | `null`: shown on the editor's status line |

### `buffer/propose`: changes the user accepts or rejects

The agent sends the **whole new text** of a buffer (by `doc` id, or by `path`:
The editor opens the file in a tab; a missing file becomes an empty buffer that is
created on save). The editor diffs it against the buffer (patience diff) into
hunks and shows them inline: old lines struck through, new lines below them.
Nothing changes until the user decides:

- **Review mode locks the screen** (as soon as the editor is idle; never in
  the middle of the user's typing): only the review keys and the buttons on
  the review bar work, everything else is ignored; the wheel and
  PageUp/PageDown scroll so the change can be read. Keys: `A` accept all,
  `Y` accept the current hunk, `r` reject it, `R` reject all, `S` skip to
  the next hunk, `Q` close the review (rejects what is left). The lock ends
  when nothing is left to decide. (`:accept[!]`, `:reject[!]`, `:hunks`
  remain as ex commands.)
- An accepted hunk is one undo step tagged `agent:cerys` (`u` undoes it).
- Hunks follow the user's own edits (anchors). If the user changes the lines
  under a hunk, it becomes **stale** and can't be applied.
- **The answer comes when every hunk is decided** (or the buffer is closed:
  `closed` says why). `hunks: [{index, status, old, new}]`, status `accepted`,
  `rejected` or `stale`.
- `note` (when anything was rejected, stale or closed): an instruction for
  the agent, to put in its tool result as it is. After a rejection or a
  stale hunk (`AfterRejectNote`): stop, don't write or propose code again
  now, ask the user why they rejected it and what they want instead, and
  wait for the answer. When the buffer was closed (or the editor quit) before the
  user decided (`AfterCloseNote`): nothing was applied and nobody rejected
  it; don't redo it unasked, ask whether they still want it.
- `saved`: once everything is decided, the editor writes the file if any hunk was
  accepted **and** the buffer had no unsaved changes of the user's when the
  proposal came (`[agent] save_accepted`). Otherwise the accepted changes
  stay in the buffer, unsaved; the user's own work is never written behind
  their back.
- `baseVersion` (the mirror's version the text was computed from): if the
  buffer changed since, `-32002`; read again and redo the edit.
- A sensitive path: `-32001`. The editor doesn't edit it for the agent (the agent
  may fall back to its own file tools and its own safety rules).
- `[agent] review = false` applies proposals at once (still one undo step per
  hunk).
- Waits while the user is in the middle of a change (insert mode, a pending
  operator) and, for a path that isn't open yet, until the editor is idle.

**`buffer/edit`** (no review): the ranges are as of `baseVersion`, must not
overlap, and are applied together as one undo step tagged with the agent.
User edits since `baseVersion` are rebased over; an overlap is `-32002`.

**`editor/ex` / `editor/keys`** run as one agent undo step and always leave
the editor in normal mode. Quitting the editor is refused. They wait until the editor is
idle. With no buffer open they answer `-32001` ("use editor/open first").

### `editor/open`, `editor/tab`, `editor/save`, `editor/term`

These are the editor controls the user can ask for. They all wait until the
editor is idle (never mid-insert, mid-operator or in a review) and they
refuse a sensitive path with `-32001`.

- **`editor/open`** `{path?, newTab?}` opens `path` (relative paths are the
  agent's business: the editor resolves absolute paths; a missing file becomes an
  empty buffer created on save). Without `newTab` an already-open file is
  switched to; `newTab: true` always makes a new tab. No path + `newTab`
  gives an untitled `[No Name]` buffer. The answer says `opened` (a tab was
  added) and the buffer's `Meta`.
- **`editor/tab`** `{action: "new"|"next"|"prev"|"close"|"select", path?, doc?,
  index?, force?}`: `new` is `editor/open` with a new tab; `select` takes a
  doc id, a path or a 0-based `index`; `close` closes the active tab and
  refuses the last tab or a modified buffer unless `force`. `ok: false` with
  a `note` says why.
- **`editor/save`** `{doc?, path?, force?}` writes the buffer (the active one
  by default). With `path` it is **Save As**: the file is written there and
  the tab takes that path (the editor re-sends `didOpen` with the new path). This is
  how the agent saves a specific tab's file wherever the user asked. The
  buffer's own line endings and final newline are kept.
- **`editor/term`** `{action?: "show"|"hide"|"toggle"|"stop"}` shows, hides,
  toggles or stops the shell pane (`:term`). The shell gets no buffer text
  and no agent socket (`termpane` privacy rules); only its visibility and
  running state reach the agent, through `editor/state.panes`.

The agent's side exposes these as tools only while she runs inside the editor
(`open_file`, `new_tab`, `switch_tab`, `close_tab`, `save_file`,
`open_terminal`, `run_editor_command`); standalone Cerys has no such tools.
A file the agent saved can then be run with her `run_file` / `run_shell`
`cwd` argument.

## Agent output and model changes

| method (agent → the editor) | params | meaning |
|---|---|---|
| `agent/model` | `{name, local}` | the user switched model: the editor re-sends or withholds the buffers |
| `agent/status`, `agent/output` | as in version 1 | optional; the panel shows her own terminal, so Cerys doesn't send them |
| `agent/confirm` | `{text}` | optional: a yes/no question in the editor (Cerys asks in her own terminal instead) |

`agent/prompt` (the editor → agent) still exists for agents without a REPL; Cerys
answers it with an error (she is talked to in her panel; `:cerys TEXT` types
a line there).

## Errors

| code | meaning |
|---|---|
| -32700 / -32600 / -32601 / -32602 | parse error / invalid request / unknown method / invalid params |
| -32001 | forbidden: sensitive file, model not local, a setting is off, quitting |
| -32002 | conflict: the buffer changed since `baseVersion` |
| -32003 | unknown buffer id |
| -32004 | the handshake hasn't finished |
| -32005 | too many requests or proposals waiting |

## Privacy (owner rules, enforced by the editor and tested)

These are about what the editor sends by itself and what `buffer/*`, `editor/open` and
`editor/save` do. `editor/keys` and `editor/ex` give the agent the user's own
reach, on purpose: their results can show any text.

- Text from a file matching `sensitive_paths` is not sent: not on open, not in
  changes, not in a selection, not through `buffer/read`; `editor/open`,
  `editor/save` and `buffer/propose` refuse one.
- A model that isn't local gets **no buffer text** unless the user turned on
  `allow_remote`. This relies on the agent reporting honestly: Cerys's bridge
  reports Ollama models as local and 9router models as not local, and sends
  `agent/model` whenever `/model` switches.
- The editor makes no network calls for the agent. The socket is a socketpair; the
  agent's screen and the review state live in memory only (nothing is
  written to disk except files the user accepts changes to).

## Cerys's side (`editor_bridge.py`, in her repo)

Inert unless `CERYS_EDIT_AGENT_FD` is set: standalone Cerys is unchanged.

1. `editor_bridge.attach()` in `main()`: the handshake, the buffer mirror, a
   model watcher (`agent/model` on `/model`), voice actions → her own
   `/voice`, `/listen` and F9 code (`_editor_voice` in `cerys.py`).
2. `tools.BUFFERS = bridge`: `read_file` and `edit_file` read the live buffer
   (unsaved text included); `edit_file` / `write_file` (hers and her
   subagents') go through `buffer/propose` and return what the user decided
   (accepted / rejected / stale, the diff of what changed, saved or not). A
   refusal (sensitive file) falls back to writing the file as standalone.
   `add_editor_tools()` adds the editor-control tools (`open_file`, `new_tab`,
   `switch_tab`, `close_tab`, `save_file`, `open_terminal`,
   `run_editor_command`) only while the bridge is attached; standalone Cerys
   never sees them. `save_file(path)` is Save As. `run_file` and
   `run_shell(cwd=...)` run a saved file from a directory the user names.
3. Her system prompt gets a short "You are inside the editor" block:
   open tabs in order (which is active, which has unsaved changes), the
   terminal pane, the active file, line and selection, and what she can
   drive. The block is rebuilt each turn, so manual tab/terminal changes
   appear as she talks.
