"""Concise local documentation for the desk.

Static, offline summaries of the shared desk core (Cerys CLI line REPL + Cerys Desktop Repl tab). No
network, no files read at import; imported lazily only when get_internal_docs is called.
"""

from __future__ import annotations

MAX_CHARS = 6000

SECTIONS: dict[str, tuple[tuple[str, ...], str]] = {
    "overview": (("overview", "desk", "cerys", "repl", "what"), """\
Cerys desk: the shared core for the Cerys CLI line REPL (`cerys`, `desk/cerys.py`) and
Cerys Desktop's Repl tab/Cockpit (`AppSession` -> `CerysSession`). One brain, one session, local-first:
her model runs on the owner's Strata engine (cerys provider; Ollama with CERYS_MODEL), no
telemetry, no cloud calls unless the owner explicitly runs a web tool/configured MCP server.
Files: tools.py (registry + tools), cerys.py (agent loop, slash commands, modes, headless),
session.py (events, diffs, attachments), safety.py (permissions/redaction), llm.py (providers,
image messages), config.py (owner-only config.json), cerys_ui.py (line REPL), subagents.py,
research.py, compact.py, memory.py, skills.py, rag.py."""),

    "tools": (("tools", "tool", "registry", "list", "describe", "introspection"), """\
Tools are in desk/tools.py `TOOLS` (compact schemas via build_ollama_tools/get_tools_description;
safety sets in safety.py). Use tools_list(query?) to see available tools and tools_describe(name)
for category, plan-mode availability and parameters. Groups: files/search (read_file, write_file,
edit_file, apply_patch, grep_files, glob_files, list_directory, view_image, read_document,
read_many_files, notebook_edit, delete_file, move_file); shell (run_shell, run_python, run_file,
shell_start/poll/write/stop/list); web (web_search, web_fetch,
show_image: a picture from the web in the chat); code intelligence (lsp); RAG/search
(rag_index, rag_search, codebase_search, symbol_search); agents (spawn_subagent, subagent_spawn/
wait/status/send/cancel/list); interaction (ask_user, update_plan, task_create/update/list/get,
scratchpad, enter_plan_mode/exit_plan_mode); durable goals (goal_create/update/list/get/delete,
goal_remind links a goal to a local reminder); worktrees/session (worktree_*, session_move);
reminders (set_reminder, list_reminders, cancel_reminder); local delivery (notify, send_file;
attached Cockpit/Repl rails also get an additive `notice` event); memory/skills (remember dedupes,
recall_memory lexical or semantic=true, forget_memory removes one entry, by whole words); Cerys Desktop module/peer
tools; the owner's calendar and notes in Cerys Desktop's Planner (planner_agenda, planner_notes and planner_add
run freely; planner_change and planner_delete always ask the owner, in every mode; all refuse in
headless runs and with a model that isn't on this computer); tasks that run by themselves (schedule_task always asks the
owner, list_scheduled_tasks is free; the owner manages them with /tasks or in the Planner's Tasks); Telegram (the owner sets it up in Settings and sees it with /telegram;
from there everything that changes something waits for a tap in the app); after a private read a command that can send
something out, or a web address the owner didn't give, waits for a yes in every mode; opt-in desktop tools (desktop_tools) and opt-in Python Code Mode `execute` + `tool_search`
(JS Code Mode declined: syntax needs a safe JS sandbox/Node dependency). MCP facade/custom tools
register only when configured."""),

    "modes": (("modes", "mode", "plan", "build", "auto", "research", "approve", "chat"), """\
Modes: chat (normal), research (deep-research report kept in conversation), plan (read-only until
approved), build (execute/verify), auto (run to completion, almost without questions: it asks for administrator
rights, force pushes/resets, secrets, deleting what can't come back, sending things out after private reads, sharing a port over Tailscale (once per port), and
other existing folders the owner didn't name; a new folder you make in their home is yours to write in). Shift+Tab cycles; /mode, /plan, /build, /chat, /research, /auto switch; /approve
or saying "build it" approves a plan. In plan mode writes/exec/desktop actions/worktree changes
are blocked (desktop list_windows/screenshot and read/web tools stay allowed). Model tools
enter_plan_mode and exit_plan_mode exist; exit_plan_mode always asks the user and is refused in
headless mode."""),

    "safety": (("safety", "permission", "permissions", "trust", "hard floor", "plan", "redact",
                "privacy", "permissions.json"), """\
Safety (safety.py): tool classes READ/WRITE/EXEC/WEB/NEUTRAL/LOCAL_WRITE plus MCP/desktop/worktree
sets. Plan mode blocks write/exec/local-write/worktree/desktop actions. How free you are is the
user's choice for all of Cerys (/permissions careful|moderate|free, Settings, the phone; scripts/freedom.py,
~/.config/cerys/freedom.json): careful asks before every command and file change, moderate works in the
project and asks about the rest, free auto-approves non-critical confirmations. Their own list
(/permissions allow|ask|block <command, folder, website or ability>) holds in each; the strictest wins, and
only they change it. All of them keep
the hard floor (disk wipes, root/home deletion, shutdown/reboot/network teardown, destructive git,
sensitive/secret paths, writes outside roots, Cerys's own source without /selfedit — including
worktrees of her own repo). In free mode, approving the first edit of her own source grants
self-edit for the session; while self-editing, deleting files and internet actions still ask, and
the rest of the hard floor is unchanged. /selfedit grants own-source edits; read-only attachment roots never
allow writes or execution; secrets are redacted via safety.redact before storage/display.
Owner rule-based permissions (lazy permissions.py): config.json `permissions.rules` or an
owner-only permissions.json (0600 regular non-symlink; CERYS_PERMISSIONS_FILE override), rules
{tool fnmatch, action allow|ask|deny, path fnmatch or list, pattern regex, name}. Precedence
deny > ask > allow; ask forces confirmation even in trust/auto; deny blocks; allow only skips a
non-critical confirmation and never bypasses plan mode, sensitive/own-source hard floor, or
read-only attachments. /permissions lists active rules; /permissions test <tool> [json-args]
dry-runs a call against the active rules and current mode without logging."""),

    "config": (("config", "config.json", "environment", "env", "settings"), """\
Config: ~/.config/cerys/desk/config.json (owner-only 0600; CERYS_DESK_CONFIG_DIR overrides).
Cache/data: ~/.cache/cerys (owner-only 0700/0600; CERYS_CACHE_DIR overrides). Useful keys:
model, think, auto_compact, compact_at, max_tool_rounds, cerys_url,
desktop_tools (false) + desktop policy (allow/deny apps/origins), code_mode (false),
subagent_concurrency (1), subagent_max (32), subagent_write_roles (false), research_parallel (1),
web_search/web_fetch sections (including privacy_filter true, max_per_turn 6/8, search cache_ttl_s 7d,
fresh_ttl_s 1d), tool_parallel_max (4), lsp/lsp_auto_diagnostics/lsp_idle_s, post_edit (format/lint false,
formatters/linters maps, timeout_s, max_output_chars), checkpoints (true), read_before_write (true),
permissions ({rules: []} owner allow/ask/deny rules).
Env overrides use CERYS_*
(e.g. CERYS_TRUST, CERYS_DESKTOP_TOOLS, CERYS_CODE_MODE, CERYS_CACHE_DIR, CERYS_SEARXNG_URL,
CERYS_POST_EDIT_FORMAT/LINT, CERYS_CHECKPOINTS, CERYS_READ_BEFORE_WRITE, CERYS_HOOKS_FILE,
CERYS_PERMISSIONS_FILE, CERYS_GOALS_FILE, CERYS_OUTBOX_DIR,
CERYS_WEB_PRIVACY_FILTER, CERYS_WEB_*_MAX_PER_TURN).
/settings shows and changes these (a table in settings_menu.py). MCP servers: /mcp; custom tools: desk/tools/*.json. Goals live in
goals.json (owner-only 0600); delivery audit/outbox live under $CERYS_CACHE_DIR (0700/0600)."""),

    "desktop": (("desktop", "browser", "screenshot", "click", "window", "hyprland", "mcp browser"), """\
Desktop control is OPT-IN: set config.json "desktop_tools": true or CERYS_DESKTOP_TOOLS=1.
Then 12 tools are registered: open_app, open_url, list_windows, focus_window, close_window,
type_text, press_keys, move_cursor, click, clipboard_get, clipboard_set, screenshot (Hyprland/
Wayland; wtype/ydotool; grim). Policy allow/deny lists under config "desktop" (allow_apps,
deny_apps, allow_origins, deny_origins; deny wins). Screenshots are saved owner-only and a cleaned
JPEG is attached to the result for vision; actions append a sanitized owner-only audit log (no
typed text/clipboard contents). The browser engine is NOT built in: use the MCP facade
(mcp.toml) with Playwright or Chrome DevTools MCP for browser automation."""),

    "mcp": (("mcp", "custom tool", "plugin", "extension"), """\
MCP: ~/.config/cerys/mcp.toml, one list for the brain and the Repls (/mcp; CERYS_MCP_CONFIG overrides), defines stdio or opt-in HTTP
servers with env/permissions (trust/allow/confirm/deny), deny_tools/confirm_tools, timeouts and
output caps. When at least one enabled non-deny server is configured, compact facade tools are
registered lazily: mcp_list_tools, mcp_call, mcp_list_resources, mcp_read_resource (zero tools/
schema/import cost when unconfigured). Results are untrusted-wrapped, capped and redacted; remote
HTTP records the egress ledger. Custom tools: owner-only JSON manifests in desk/tools/ (subprocess
JSON stdin/stdout), loaded lazily via register_extensions; defer beyond 8 via tool_search."""),

    "worktrees": (("worktree", "worktrees", "branch", "session move", "isolation", "git"), """\
Worktrees/session: worktree_create(name, base?) creates a linked git worktree with branch
cerys/<name> under the owner-only cache (worktrees/<repo>-<hash>/<name>); worktree_list shows
paths/branches and main/current markers; worktree_enter switches this session's working directory
into a worktree (safety roots follow); worktree_exit returns; session_move(path) changes to any
existing folder; worktree_remove removes a linked worktree (refuses the main/current one and dirty
changes unless force=true; branch kept). Worktrees of Cerys's own repo stay protected for
/selfedit."""),

    "reminders": (("reminder", "reminders", "schedule", "timer", "alarm", "task", "tasks", "goal",
                   "goals", "durable", "notify", "send_file", "make_attachment", "attachment", "delivery", "outbox"), """\
Tasks: task_create(title, details?, depends_on?), task_update(task_id, status?, title?,
details?, add_depends_on?, remove_depends_on?), task_list(status?), task_get(task_id). IDs are
T1, T2...; dependencies validated with cycle refusal; session-scoped in memory (no disk); use with
update_plan/scratchpad. Durable goals: goal_create/update/list/get/delete persist in
owner-only goals.json (0600/0700, redacted, capped 100, closed goals pruned after 90 days) and
active/paused goals appear compactly in the system prompt; /goals lists them. Reminders:
set_reminder(text, when, kind), list_reminders, cancel_reminder(id) store locally in owner-only
reminders.json (redacted, capped, pruned); due reminders surface as a notice at the start of a later
turn (no background thread, no cloud/phone push). Local delivery: notify(message, title?,
channel?) sends desktop notify-send + local peer mailbox by default (auto), or desktop/peer/brain
(brain creates an immediate local brain reminder; owner-initiated only). send_file(path,
destination? cockpit|brain, name?, note?) copies to the owner-only outbox + peer notice (cockpit)
or hands UTF-8 text to the local brain Files library under sent/ (brain). make_attachment(name,
content) makes a text file for the owner to take along: a card with Save in Cerys Desktop, a line with its
path in the terminal, /files in both. Monitor/watch is folded
into shell_start + shell_poll (event-driven wait for output)."""),

    "rag": (("rag", "search", "codebase_search", "symbol", "semantic", "index", "pdf", "memory"), """\
RAG/search: rag_index(path, file_types?) incrementally indexes text/code and PDF/DOCX/
XLSX/PPTX/notebooks into Chroma under the desk cache (manifest hash+mtime; unchanged files are
skipped, changed/removed files updated; ignore rules + sensitive-name exclusion; no startup CPU/
model load — sentence-transformers loads lazily on first use; Chroma anonymized telemetry disabled).
rag_search(query, n_results?) searches the index. codebase_search(query, path?, n_results?)
incrementally refreshes that folder then searches. symbol_search(query, path?) does a fast local
definition/symbol scan (no model). recall_memory(query, semantic=true) ranks project/user memory
lines by local embedding similarity with an in-memory cache and lexical fallback (no extra disk
index); lexical recall_memory stays the fast default. remember dedupes identical facts and
forget_memory removes one entry from user/project memory (owner-only 0600; several matches: it lists them and removes none). The MiniLM model
was live-verified (cached under ~/.cache/huggingface); first semantic use downloads it if absent."""),

    "media_lsp": (("image", "pdf", "document", "notebook", "lsp", "diagnostics", "vision"), """\
Media: view_image attaches a cleaned metadata-free JPEG (Pillow lazy; owner-only cache);
read_document extracts PDF text (pdftotext) or page images (pdftoppm), DOCX/XLSX/PPTX/ipynb.
Images only travel as provider content built during a request, never base64 in text/events.
Notebooks: notebook_edit edits cells safely. LSP: lsp tool for definition/references/
hover/symbols/workspace_symbols/implementations/call_hierarchy/diagnostics (lazy stdio servers,
short timeouts, idle shutdown); edits append diagnostics only if a matching server is already
running (never starts one, never fails the edit)."""),

    "agents": (("subagent", "subagents", "research", "ask_user", "question"), """\
Subagents: spawn_subagent (legacy sync) and background subagent_spawn/wait/status/send/
cancel/list with fresh context, roles general/explore/research, configurable tools/model/think/
max_rounds, default concurrency 1 (one local model), resumable follow-ups, events; write role
disabled unless owner enables subagent_write_roles and every tool call still passes Safety.
Deep research can fan out bounded workers with research_parallel (default 1). ask_user
asks structured questions (header/prompt/options/multi_select/free_form/timeout/secret) through
the CLI or Cerys Desktop's prompt card; noninteractive mode refuses instead of hanging."""),

    "privacy": (("privacy", "owner-only", "cache", "storage", "telemetry", "local"), """\
Privacy: local-first, no telemetry/phone-home/proxies (web fetch uses trust_env=False with SSRF/
DNS-rebind guards; web search tries local SearXNG before optional DDG fallback). Everything that
stores user content is owner-only (0700 dirs, 0600 files) under ~/.cache/cerys or the desk
config dir, capped and pruned (screenshots, image cache, shell spills, web cache/spills/search_cache, MCP/LSP logs, reminders,
worktrees, checkpoints for /undo, hooks.json config). Sensitive paths/names (.ssh, .gnupg, .env, keys, browser profiles,
etc.) are excluded from reads/searches and redacted via safety.redact before storage or display.
Attachment roots are read-only. Remote MCP is opt-in and recorded in the egress ledger."""),

    "workflow": (("workflow", "post_edit", "format", "lint", "checkpoint", "checkpoints", "undo",
                  "rewind", "grant", "grants", "roots", "budget", "privacy filter", "search cache",
                  "permissions", "rules", "typescript", "tsc", "goals", "notify"), """\
Workflow hardening: read-before-write is on by default (config read_before_write /
CERYS_READ_BEFORE_WRITE=0 disables): edit_file, write_file overwrite, apply_patch updates/deletes/moves
and notebook_edit require the file to have been read in this session (read_file/read_document/view_image
mark it; created/edited files count); Editor buffers keep their own review. Syntax gate before any
write/edit/patch: Python compile, JSON parse, .js/.mjs/.cjs node --check when node is installed (3 s
timeout), .ts/.tsx/.mts/.cts tsc --noEmit (PATH or project node_modules/.bin/tsc; syntax TS1xxx/TS17xxx
boundaries only, type errors allowed, 8 s timeout, skipped if tsc absent), .sh/.bash bash -n;
already-broken files are not blocked from being repaired. Owner rule-based permissions:
permissions.rules or owner-only permissions.json (tool/path/pattern allow|ask|deny; /permissions).
Durable goals with goal_* tools and /goals; semantic memory via recall_memory semantic=true.
Local notify/send_file delivery to desktop/peer/brain/outbox with additive `notice`
events seen by attached Cockpit/Repl rails; memory dedupe + forget_memory; goal_remind linked to
local reminders; /permissions test dry-run. JS Code Mode is declined (Python Code Mode only).
Owner-only hooks
($CERYS_DESK_CONFIG_DIR/hooks.json or CERYS_HOOKS_FILE, regular 0600 non-symlink): PreToolUse (JSON payload on
stdin; exit 2 or stdout JSON decision=block vetoes, fail-open on missing/timeout), PostToolUse (stdout or
JSON append/message/context appended as a redacted capped note), SessionStart (stdout injected once as
## Session hook context), PreCompact (runs before compaction, note shown); argv only, no shell, cwd root,
timeout, outputs capped/redacted; zero import/subprocess when the file is absent.
Post-edit hooks are opt-in (config post_edit format/lint false default; env
CERYS_POST_EDIT_FORMAT/LINT) — auto-format and lint after successful write_file/edit_file/apply_patch
with built-in auto-detect (ruff/black/prettier/rustfmt/gofmt; ruff/pyflakes) or owner argv templates
{path}/{root}; failures non-fatal, output redacted/capped. Multi-root grants are owner-typed commands
only: /roots shows working/read-write/read-only roots; /grant <path> [ro] adds a session root
(read-only with ro; attachments stay read-only; refusals for the working dir); /ungrant revokes;
grants survive workdir/worktree switches. Web search has a deterministic privacy filter (rejects
secrets, local paths, multiline/oversize, code/SQL-like queries before any network), per-turn budgets
(6 searches / 8 fetches, cache hits free, reset each chat turn) and an owner-only search cache (7-day
TTL, 1 day for latest/news/version; errors not cached). Edit checkpoints are on by default: before
write/edit/apply_patch/notebook_edit/delete_file/move_file the changed files' pre-edit bytes/mode/
existence go to an owner-only capped content-addressed store ($CERYS_CACHE_DIR/checkpoints/...), not
the project git repo; /undo restores the last step and /rewind <n> restores n steps; files >5 MB,
directories and non-regular files are skipped (no checkpoint recorded); config checkpoints false or
CERYS_CHECKPOINTS=0 disables."""),

    "commands": (("commands", "slash", "repl", "help", "selfedit"), """\
REPL slash commands (desk/cerys.py handle_command): /help, /model, /mode, /plan, /build, /chat,
/research, /auto, /approve, /think, /voice, /listen, /mic, /btw, /subagent, /skill, /selfedit,
/remember, /memory, /goals [status], /roots, /grant <path> [ro], /ungrant <path>,
/permissions [test <tool> [json-args]], /scan, /tools [list|desc <name>|query], /index, /search,
/clearindex, /plan, /resume, /focus,
/undo, /rewind <n>, /compact, /context, /save, /load, /clear, /theme, /quit. Headless:
cerys.py --task "..." --root <dir> (dangerous actions auto-denied, no prompts, cleanup on exit)."""),
}

_TOPIC_HINTS = (
    ("desktop", ("desktop", "browser", "screenshot", "click", "window", "hyprland")),
    ("worktrees", ("worktree", "branch", "git")),
    ("reminders", ("reminder", "schedule", "timer", "alarm", "task")),
    ("mcp", ("mcp", "custom", "extension")),
    ("rag", ("rag", "semantic", "index", "symbol", "codebase")),
    ("safety", ("safety", "trust", "permission", "plan", "selfedit", "hard floor")),
    ("modes", ("mode", "plan", "build", "auto", "research")),
    ("media_lsp", ("image", "pdf", "document", "lsp", "notebook", "vision")),
    ("agents", ("subagent", "research", "ask_user", "question")),
    ("privacy", ("privacy", "cache", "storage", "owner-only", "telemetry")),
    ("config", ("config", "env", "settings")),
    ("commands", ("command", "slash", "repl", "help")),
    ("tools", ("tool", "tools", "list", "describe")),
    ("overview", ("overview", "cerys", "desk", "about", "what")),
)


def docs(topic: str = "") -> str:
    """Return concise docs for a topic (or the index when no topic)."""
    raw = str(topic or "").strip().lower()
    if not raw:
        return ("Cerys desk internal docs — topics: " + ", ".join(SECTIONS) +
                "\nAsk get_internal_docs(topic='<topic>') for a section "
                "(e.g. tools, modes, safety).")
    if raw in SECTIONS:
        return SECTIONS[raw][1].strip()[:MAX_CHARS]
    words = [w for w in raw.replace("/", " ").replace(",", " ").split() if len(w) >= 2]
    scored: list[tuple[int, str]] = []
    for name, (keys, text) in SECTIONS.items():
        hay = (name + " " + " ".join(keys) + " " + text).lower()
        score = sum(hay.count(w) for w in words)
        if raw in hay:
            score += 3
        if score:
            scored.append((score, name))
    if not scored:
        return ("No docs for that topic. Available topics: " + ", ".join(SECTIONS))
    scored.sort(key=lambda item: (-item[0], item[1]))
    name = scored[0][1]
    return SECTIONS[name][1].strip()[:MAX_CHARS]
