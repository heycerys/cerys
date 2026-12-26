## Headless theme CLI for the Phase 6 gate (ADR-0016).
##
##   theme-cli            -> simulate one Ctrl-T, print the new theme
##   theme-cli --show     -> print the theme a normal start would use
##
## It drives the real App/newApp path, so it covers config, catalog load,
## persisted state, the Ctrl-T cycle and the best-effort bus publish.

import std/[json, os, strutils]
import editorui/[app, config, theme]

proc main() =
  let show = "--show" in commandLineParams()
  var errors: seq[string]
  let configFile = getEnv("CERYS_EDIT_CONFIG", configPath())
  let settings = loadSettings(configFile, errors)
  var a = newApp(settings, errors, 80, 24)
  a.openArgs(@[])
  if not show:
    discard a.cycleTheme()
  let payload = %*{
    "theme": a.theme.name,
    "label": a.theme.label,
    "sync": a.themeSync,
    "errors": errors,
  }
  echo $payload

main()
