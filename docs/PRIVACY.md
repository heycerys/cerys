# Privacy

Cerys is made so that you can check this page instead of believing it. What leaves your computer is in a log, what is kept has an end, and nothing here is on by
default if it makes you less private.

**Contents:** [What leaves your computer](#what-leaves-your-computer) · [The network log](#the-network-log) · [What is kept](#what-is-kept) · [Encryption](#encryption) ·
[What it can't do](#what-it-cant-do) · [Checking it yourself](#checking-it-yourself)

## What leaves your computer

Only this, and only when you use it:

| What | Goes to | When |
|---|---|---|
| The words of a web search | The search engines your own SearXNG asks. If SearXNG is down, the terminal may ask DuckDuckGo, and says so | She or you search |
| A Think Tank search, in the words you approved | Bing, Google News and DuckDuckGo directly, or Tavily if you gave it a key | You said yes to it |
| The address of a page or picture | That site | She opens it, or a Think Tank search you approved found it |
| Coordinates | Open-Meteo | You shared your place with a message and asked about the weather |
| A notification | The push service of your phone's browser, for example Apple's. The text is encrypted for your phone; who gets one, and when, is visible to it | You turned notifications on |
| What you write to her bot, and answers that don't come from your own things | Telegram, which keeps a copy | You set Telegram up |
| A project's code, and the task | Anthropic, or the provider OpenCode is set to | You start a coding job with one of these |
| A whole conversation | The model's provider | You added a model that runs somewhere else, and switched to it. It asks every time |
| Downloads | GitHub, Hugging Face, Docker | You install a part that needs them |

Never: telemetry, usage counts, crash reports, update checks, accounts.

## The network log

Each of these is a row: when, where to, why, how much, and whether it worked. Never what. The rows are kept for 30 days in a file that only you can read.

```bash
cerys-desktop egress              # the rows
cerys-desktop egress --summary    # per place
```

The app's Home page and the phone's overview show today's.

The Think Tank's runs are in it when the app started them, not when you start them in a terminal or on its own page.

It says what it can't see, too: a program it doesn't recognise in a command of hers, and what a page loads after it is opened in your browser.

## What is kept

| What | How long |
|---|---|
| Conversations | 90 days after you last used them, 300 at most |
| Photos and files in a chat | As long as their conversation |
| Voice | Until it is written down as text; never on the disk |
| Which tool did something, and to what (never the content) | 30 days |
| Older versions of her notes and files | 30 days, 10 of each |
| Coding jobs: their task and log | 30 days after they end |
| Reminders | 30 days after they were due |
| Memory, notes, calendar | Until you delete them |
| How free she is, and your own list of what she may do (`~/.config/cerys/freedom.json`): commands, folders and websites you wrote there | Until you change it |
| How fast her last 50 answers were, with Ollama or llama.cpp: counts and times, no words | In memory, until you log out |
| The Think Tank's questions, runs, councils and reports (`think-tank/data`, `think-tank/reports`) | Until you delete them |
| The editor's crash copies of unsaved text | Until you save or close the file |

The times are in `[privacy]` of `assistant/config/settings.toml`. **Forget everything**, in the phone app's settings, deletes all of it except your notes, files and memory, and what the Think Tank keeps.

Folders are readable by you only (`0700`), files too (`0600`). Files whose names say that they hold secrets (`.env`, `*.key`, `*password*` and so on) are refused by her tools,
so they never reach the model, the history or a backup. A folder you block in **Settings > How free she is** is refused in the same way, and hidden from commands in the sandbox. (A backup does hold her own keys and settings, encrypted; it says which files of yours it left out.)

## Encryption

Off until you turn it on with `cerys-desktop state init`. Then these are encrypted with your password: the Planner, the kernel's messages, approvals and audit trail, the mailbox, the network
log and the sketchboard. The phone can open them for a while with the same password; the key is only ever in memory.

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
- `scripts/check-egress.sh` counts every place in the code that opens a connection. A new one fails until it has a row in the network log.
- `python3 -I assistant/scripts/check_private.py --tree` looks for secrets and private strings in the repository itself.
