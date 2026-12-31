# Privacy

Cerys is made so that you can check this page instead of believing it. What leaves your computer is in a log, what is kept has an end, and nothing here is on by
default if it makes you less private.

**Contents:** [What leaves your computer](#what-leaves-your-computer) · [The network log](#the-network-log) · [What is kept](#what-is-kept) · [Encryption](#encryption) ·
[What it can't do](#what-it-cant-do) · [Checking it yourself](#checking-it-yourself)

## What leaves your computer

Only this, and only when you use it:

| What | Goes to | When |
|---|---|---|
| The words of a web search | The search engines your own SearXNG asks. DuckDuckGo is **off by default**; only if you explicitly set `web_search.fallback = "ddg"` (or `CERYS_WEB_SEARCH_FALLBACK=ddg`) does a failed SearXNG query fall back to it, and the result says so | She or you search |
| A Think Tank search, in the words the Think Tank asked to send | Bing, Google News and DuckDuckGo directly, or Tavily if you gave it a key. With `search.ask_first = false` it sends without asking | You approved it (unless you turned asking off) |
| The address of a page or picture | That site | She opens it, or a Think Tank search you approved found it |
| Coordinates | Open-Meteo | You shared your place with a message and asked about the weather. Coordinates are also kept with that conversation and sent to a remote model if you switch to one |
| A notification | The push service of your phone's browser, for example Apple's. The text is encrypted for your phone; who gets one, and when, is visible to it | You turned notifications on |
| What you write to her bot, and answers that don't come from your own things | Telegram, which keeps a copy | You set Telegram up |
| A project's code, and the task | Anthropic, or the provider OpenCode is set to | You start a coding job with one of these |
| A whole conversation | The model's provider | You added a model that runs somewhere else, and switched to it. It asks every time |
| An MCP server or imported skill address | That server/site | You configured an MCP server or asked for an import |
| Downloads | GitHub, Hugging Face, Docker, PyPI, npm, nodejs.org, nim-lang.org, crates.io | You install a part, a pinned model, or a package |
| Network metadata | Every remote host sees your IP address; DNS queries go to your system resolver; requests carry a fixed browser-like User-Agent | Any lookup or page fetch |

Search engines and page hosts see the request from your own connection (SearXNG runs on this computer and forwards it), including your IP, DNS query and User-Agent.

Never from Cerys's own code: telemetry, usage counts, crash reports, update checks, accounts. (Third-party CLIs you run as coding jobs have their own behaviour; their network is outside Cerys's control.)

## The network log

Each of these is a row: when, where to, why, how much, and whether it worked. Never what. The rows are kept for 30 days (pruned automatically, at most 60 day-files) in a file that only you can read. While encrypted state is locked, a new row is dropped and only a one-byte count for the day is kept.

```bash
cerys-desktop egress              # the rows
cerys-desktop egress --summary    # per place
```

The app's Home page and the phone's overview show today's.

The Think Tank's runs and councils are in it when Cerys Desktop started them (a row when a search is approved or an external model run starts); a Think Tank started in a terminal or on its own page writes no rows. Standalone Think Tank runs are outside this log.

It says what it can't see, too: a command of hers with an address that names no known program is logged as `process:unknown`; a compiled program that never mentions a URL is not seen; local servers it talks to through a browser page or another program are not visible; the static call-count check (`scripts/check-egress.sh`) covers first-party Python under `assistant/`, `apps/cockpit`, `shared`, `plugins` and `addons`, not the Think Tank, Nim, JavaScript or shell scripts. The log records declarations and launches, not packet captures.

## What is kept

| What | How long |
|---|---|
| Conversations, including coordinates shared in them | 90 days after you last used them, 300 at most |
| Photos and files in a chat | As long as their conversation |
| Voice | In memory only on Linux (anonymous memfd); uploads are parsed in memory, never written to a temp file. On other systems a temp file is unlinked immediately |
| Tool log: tool name, arguments/query/command/url (up to 200 characters each, 1000 total), summary and outcome | 30 days |
| Older versions of her notes and files | 30 days, 10 of each |
| Coding jobs: their task and log | 30 days after they end |
| Reminders | 30 days after they were due |
| Memory, notes, calendar | Until you delete them |
| How free she is, and your own list of what she may do (`~/.config/cerys/freedom.json`): commands, folders and websites you wrote there | Until you change it |
| Answer speed history (timings, no words) | Persisted 30 days in `assistant.db`; the Strata engine's model history file is 90 days and off by default |
| Desk cache (`~/.cache/cerys`): saved chats, prompt history, checkpoints, search cache, screenshots, edit copies, embedding index | Each store has its own limit in `[privacy]`/desk settings; screenshots follow tool-log days |
| Phone: access token, theme, settings and up to 20 unsent messages in `localStorage`; recent screenshots/attachments stay on the server | Token until you forget it on the phone; unsent messages 24 hours |
| Android: address/settings; a camera photo in the app cache until it is read (widget) or the next pick/the app closes (page); recents screenshot blocked on Android 13+ (older versions use FLAG_SECURE) | Temporary |
| The Think Tank's questions, runs, councils and reports (`think-tank/data`, `think-tank/reports`) | Until you delete them |
| Cerys Desktop state: Planner, sketchboard, approvals, audit trail, mailbox, network log | Until you delete them or encrypt and forget |
| Telegram bot token and pairing in `~/.config/cerys` | Until you remove/unpair them |
| Editor crash copies and undo journal of unsaved text | Until you save or close the file |

The times are in `[privacy]` of `assistant/config/settings.toml`. **Forget everything**, in the phone app's settings, deletes conversations, photos/attachments, tool log, timings, reminders, pending actions, jobs, backups, screenshots, peer mailbox, hands audit, scheduled-task output, the network log, desk cache, and unpairs Telegram. It keeps your notes, files, memory, scheduled tasks, new project folders, what the Think Tank keeps, Cerys Desktop state (Planner, sketchboard, approvals, audit trail), API/model keys and settings (`~/.config/cerys`). Use `cerys-desktop state` / delete those separately if you want them gone.

A backup made with `scripts/backup.py` leaves out models, logs, the network log, chat screenshots and remote screenshots, coding jobs, the hands audit, `.plaintext.bak` and `.rollback.sealed` copies, and secret-named files in her folder (it lists what it left out). It does not include Cerys Desktop's saved chats/cache (`~/.cache/cerys`) or the Editor's crash copies. Restoring puts the decrypted files in a temporary `~/.cache/cerys-restore-*` folder (0700, removed afterwards; a crash could leave it).

Cerys creates its data folders `0700` and its private files `0600` through the installer and at runtime (some files inside those owner-only folders, such as a job's log, rely on the folder's permissions); a manual `git clone` keeps the clone's own permissions until `setup_server.sh`, which tightens its files. Files whose names say that they hold secrets (`.env`, `*.key`, `*password*` and so on) are refused by her tools, so they never reach the model, the history or a backup. A folder you block in **Settings > How free she is** is refused in the same way, and hidden from commands in the sandbox. (A backup does hold her own keys and settings, encrypted; it says which files of yours it left out.)

## Encryption

Off until you turn it on with `cerys-desktop state init`. On init/unlock existing Planner files, peer mailbox messages, legacy network-log rows and rollback copies are sealed automatically; the kernel's messages, approvals, audit trail and artifacts are sealed when the kernel is running (otherwise run `cerys-desktop state unlock` again or the `migrate-*` commands). The phone can open them for a while with the same password; the key is only ever in memory. Migration rollback copies are encrypted too, never plaintext `.plaintext.bak` files. A crash during a migration can leave a plaintext temp file; run the migration again.

**Not covered:** her conversations, her memory, her notes, and what the Think Tank keeps. They are in files only your account can open, but not encrypted. Use an encrypted disk, whatever else you do.

## What it can't do

- Protect you from somebody who is logged in as you, or from another program running as you.
- Stop a model from misunderstanding. That is what asking first, undo and the sandbox are for.
- Bring back what you never backed up. A [backup](INSTALL.md#backups) is one encrypted file that you make yourself; none is made on its own, and without its password it is lost.
- Speak for other companies: Telegram, Anthropic, Apple, Google and search engines have rules of their own.

## Checking it yourself

- `ls -laR ~/.local/state/cerys-desktop ~/.local/share/cerys` shows what is there and who may read it.
- `ss -tlnp` shows what listens: only addresses on `127.0.0.1`.
- `assistant/scripts/test_privacy.py`, `test_net_log.py` and `test_voice.py` are the promises above, as tests.
- `scripts/check-egress.sh` counts the reviewed first-party Python call sites (it does not scan the Think Tank, Nim, JavaScript or shell). A new call fails until it has a row in the network log.
- `python3 -I assistant/scripts/check_private.py --tree` and `--history .` look for secrets and private strings in the repository tree and history.
