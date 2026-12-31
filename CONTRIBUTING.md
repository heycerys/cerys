# Contributing

Thank you for looking. This is a young project with strong opinions about privacy, so please talk before you build something big.

## Before you start

- Cerys is under the [Apache License 2.0](LICENSE). What you send in is under it too (its section 5); you keep your copyright.
- A bug: open an issue with what you did, what happened and what you expected. `cerys-desktop doctor` prints useful facts and nothing private.
- A security problem: not in an issue, please. See [SECURITY.md](SECURITY.md).

## Setting up

[docs/INSTALL.md](docs/INSTALL.md) has the parts and what they need. For the tests:

```bash
cd assistant && uv sync --frozen --extra voice                      # her brain's packages, with voice (pinned lock)
uv pip install --require-hashes -r desk/requirements-test.pinned.txt   # her desk's + test packages, exact with hashes
(cd ../think-tank && uv sync --frozen)                              # the Think Tank's
npm --prefix ../apps/cockpit/ui ci --ignore-scripts && npm --prefix ../apps/cockpit/ui run build
git config core.hooksPath assistant/.githooks                      # stops secrets and private strings before a commit
```

## Tests

| Changed | Run |
|---|---|
| `assistant/` | `assistant/scripts/run_tests.sh`, or one suite: `assistant/scripts/run_tests.sh privacy` |
| `think-tank/` | `cd think-tank && .venv/bin/python -m unittest discover -s tests` |
| `apps/cockpit/` | `scripts/check-cockpit.sh` and `scripts/check-cockpit-ui.sh` |
| `apps/editor/` | the editor's Nim packages are pinned by commit in `.github/workflows/checks.yml` (like `scripts/build-release.sh`); with those on `--path`, `cd apps/editor/editorcore && nimble test` |
| `cerys-kernel/` | `scripts/check-kernel.sh` |
| `contracts/` | `python3 contracts/generate.py`, then `scripts/check-contracts.sh` |
| `shared/` | `scripts/check-entry-gate.sh`, `scripts/check-state-crypto.sh`, `scripts/check-workspace.sh` |

The tests use throwaway folders and never a real model, account or network. Keep it that way: a test that could touch somebody's real data doesn't go in.

## What a change needs

1. **A test** that fails without it.
2. **The privacy question, answered** in the pull request: does it store something new, send something new, or show something to a model it didn't see before? If yes: owner-only, with a
   limit, cleaned up, and off by default.
3. **A row in the network log** for every new request that can leave the computer. `scripts/check-egress.sh` counts the calls, and fails until a new one has been looked at.
4. **Its page brought up to date**, when somebody would notice the change.

## Style

- Say what a thing does in plain words, in code and on the screen. No jargon where a normal word does.
- Comments say why, not what.
- Python: 3.13, the standard library first, type hints. Nim: 2.2.14, no `-d:danger`, no raw pointers outside the shims. JavaScript: no framework on the phone's pages, Svelte 5 in the app.
- A new dependency needs a reason in the pull request.
- Commit messages: one line of what is different now, then why, if it isn't obvious.

By taking part you agree to the [code of conduct](CODE_OF_CONDUCT.md).
