# The app

One window for Cerys and everything around her. A Python gateway does the work and offers a fixed list of typed commands; a Svelte page shows it; Tauri puts it in a window of its own.

| File | What it is |
|---|---|
| `gateway.py` | The commands, the session, and the transport for the browser (this computer only, with a login) |
| `stdio.py` | The same over stdin and stdout, for the desktop window: no port |
| `*_control.py` | One controller for each tab |
| `addon_api.py` | What an add-on can bring |
| `ui/` | The pages (Svelte 5, Vite) |
| `src-tauri/` | The window (Rust) |

## Working on it

```bash
npm --prefix apps/cockpit/ui ci
npm --prefix apps/cockpit/ui run build
python3 apps/cockpit/gateway.py --demo        # made-up data, in your browser
bin/cerys-desktop cockpit --build                 # the desktop window
```

## Tests

```bash
scripts/check-cockpit.sh           # the gateway and the controllers
scripts/check-cockpit-ui.sh        # the page, in a headless browser
scripts/check-cockpit-desktop.sh   # the window compiles
```

## Rules

- The page never gets a path, a shell or a key it doesn't need. A new ability is a new typed command, checked in the gateway.
- What can be deleted asks first, and its delete is the one its owner already has.
- Nothing about what you do is written down to show it later, except where a page says so.
