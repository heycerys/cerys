# Shared theme catalog

One data file, read by every runtime. No app owns a private copy of the
palettes.

- `catalog.v1.json` — the palettes and the Ctrl+T order.
- `catalog.schema.json` — the shape. Both runtimes validate it (Python in the
  theme gate, Nim in `t_theme`).

## Naming

`id` is the stable machine key. It is what config, persisted state and the
`theme.changed` bus event use. `label` is display text only; it can be renamed
freely. `aliases` maps an old id to a current id when an id itself has to move.
Do not rename an id just to change a label.

The catalog is deliberately product-name-neutral. It does not bake in the
name of the app, of the assistant or of a tab.

## Adding or editing a palette

1. Edit `catalog.v1.json`.
2. Keep `order` in the same order you want Ctrl+T to cycle.
3. Run the theme gate:

   ```sh
   scripts/check-themes.sh
   ```

It validates the schema, checks WCAG AA contrast in both runtimes, and verifies
that the Python and Nim loaders see the same palettes.

## Where runtimes find it

In order:

1. `$THEME_CATALOG` (absolute path, useful for tests and packaging)
2. the repository path (`shared/themes/catalog.v1.json`) found by walking up
   from the app/binary
3. an app-local fallback palette if the file is missing or malformed, with a
   visible warning

The kernel never reads this file. It only carries the `theme.changed` event.

## Per-app overrides (deferred)

There is no per-module palette system yet. The intended future shape is a
separate, additive config layer with clear precedence:

`catalog default < shared persisted choice < app config < module/plugin override`

That belongs with the eventual per-module plugin system; it is not part of
Phase 6. Until then, the only global escape hatch is `THEME_SYNC=0` (and
the editor's `theme_sync = false`), which makes an app local-only.
