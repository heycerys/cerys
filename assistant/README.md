# Cerys

Her half of the repository. The other half is [the app](../apps/cockpit/README.md).

| Folder | What is in it |
|---|---|
| `server/` | Her brain: chat, tools, voice, hands, reminders, coding jobs, the phone's API |
| `desk/` | Her on the desktop: the terminal agent, its tools, modes, permissions and sandbox |
| `web/` | The phone's web app: plain JavaScript, no build step, nothing loaded from elsewhere |
| `android/` | The Android app around the same pages: [README](android/README.md) |
| `skills/` | Instructions she follows when a task fits |
| `scripts/` | Rules that brain and desk share, setup, looking after her models, and the tests (`test_*.py`) |
| `config/` | [`settings.toml`](config/settings.toml), who she is ([`cerys_persona.md`](config/cerys_persona.md)), and how she speaks on the phone ([`system_prompt.md`](config/system_prompt.md)) |
| `systemd/` | Her services |

Setting her up: [docs/INSTALL.md](../docs/INSTALL.md). What she can do: [docs/FEATURES.md](../docs/FEATURES.md).

## Day to day

| | |
|---|---|
| Is she running? | `systemctl --user status cerys` |
| What is she doing? Times and tool names, never words | `journalctl --user -u cerys -f` |
| After a change to `server/`, `web/`, `scripts/` or `config/settings.toml` | `systemctl --user restart cerys` |
| Changing her manner | Edit `config/cerys_persona.md`; it counts from the next message on |

Her data is in `~/.local/share/cerys`, her settings and keys in `~/.config/cerys`, caches in `~/.cache/cerys`.

## Tests

```bash
scripts/run_tests.sh             # all of them, side by side, in two or three minutes
scripts/run_tests.sh chat web    # some of them
```

Nothing real is touched, and no model is asked. What needs something you don't have (Chromium, the voice model, an Android emulator) is skipped, and says so.
