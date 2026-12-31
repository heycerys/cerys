# Security

## Reporting a problem

Please report it in private, through **Security → Report a vulnerability** on this repository's page on GitHub, and not in an issue. Say what you did, what happened, and what somebody could do with it.
You will hear back within a week. This is a small project without a bounty; you will be thanked by name if you like.

## Versions

Only the newest release is looked after.

## What it protects against

| Threat | What stands in the way |
|---|---|
| Somebody on your network or the internet | Everything listens on `127.0.0.1`. The phone comes in through your own Tailscale network, with an allowed login *and* a token |
| Somebody at your unlocked screen | A login on the app, auto-lock, and encryption for what the app keeps, once you turn it on |
| A web page or file that gives Cerys orders | Its text is marked as data. After she has read something private, sending anything away waits for you |
| A command that goes wrong | You choose how free she is: careful, moderate or free. A sandbox in the terminal and for coding jobs; undo for edits; what can't be undone always asks |
| A plugin that does more than it says | The kernel's sandbox: no network, no private files, one approval for one exact command |
| Somebody who changes the audit trail | Every line is chained to the one before, and an authenticated tip file catches tail truncation/rewrite |
| A page that points at your own network | The page reader refuses private addresses, after redirects too, and connects to the address it checked |
| Secrets that end up in the repository | A check before each commit and in the automatic tests |

## What it doesn't

- Another program that runs as you can do what you can, including talking to Cerys's local services.
- Commands she runs from the phone and by voice are not in the sandbox: they are you, working on your computer. That is why they ask first, unless you make her free.
- A block on your own list holds for her tools and in the sandbox. A command outside the sandbox is only checked by its text: that stops accidents, not a program that hides what it does.
- How free she is, is your decision, and what she does with it is your responsibility. A model can misunderstand you or be tricked by a page it reads.
- Her conversations and memory aren't encrypted by the app. Use an encrypted disk.
- The sandbox needs unprivileged user namespaces. Where a system forbids them, commands in careful/moderate modes are confirmed and coding jobs are refused, not silently run without it; free mode is the explicit opt-out and says so. `[jobs] sandbox = false` is also an explicit opt-out.
- The kernel's `task.run_net` approval checks the declared endpoints and writes one ledger row per declared endpoint, but it does not packet-filter a determined program: the declared scope is advisory, not a firewall. A sandboxed plugin reads only system trees, the app code (secret-looking files excluded), its working folder/granted paths and its temp folder; writes are allowlisted, and a kernel without Landlock refuses the run unless explicitly opted out.
- Nobody from outside has audited any of this yet.
