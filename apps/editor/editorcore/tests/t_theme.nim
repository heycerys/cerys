## The shared theme catalog, both runtimes' contrast boundary, the editor role
## mapping, persisted state and the Ctrl-T path (ADR-0016).

import std/[json, math, os, strutils, times]
import unittest2
import editorcore/editor
import editorui/[app, config, term, theme, theme_bus]

let tmp = getTempDir() / "editor-theme-test-" & $getCurrentProcessId()
createDir(tmp)
putEnv("XDG_STATE_HOME", tmp / "state")
putEnv("XDG_CONFIG_HOME", tmp / "config")
putEnv("THEME_SYNC", "1")

proc luminance(value: string): float =
  let h = value.strip
  if h.len != 7 or h[0] != '#': return 0
  let v = parseHexInt(h[1 .. ^1])
  var channels: array[3, float]
  channels[0] = float((v shr 16) and 255) / 255
  channels[1] = float((v shr 8) and 255) / 255
  channels[2] = float(v and 255) / 255
  for c in channels.mitems:
    c = if c <= 0.03928: c / 12.92 else: pow((c + 0.055) / 1.055, 2.4)
  0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]

proc contrast(a, b: string): float =
  let x = luminance(a)
  let y = luminance(b)
  let hi = max(x, y)
  let lo = min(x, y)
  (hi + 0.05) / (lo + 0.05)

proc hexOf(c: Color): string =
  if c.isDefault: return ""
  let v = uint32(c)
  "#" & toHex(int((v shr 16) and 0xFF), 2).toLowerAscii &
    toHex(int((v shr 8) and 0xFF), 2).toLowerAscii &
    toHex(int(v and 0xFF), 2).toLowerAscii

proc newTestApp(toml = "", cols = 80, rows = 12, name = "config.toml"): App =
  let path = tmp / name
  writeFile(path, toml)
  var errors: seq[string]
  let settings = loadSettings(path, errors)
  result = newApp(settings, errors, cols, rows)

proc send(app: App, bytes: string) =
  var parser: Parser
  parser.feed(bytes.toOpenArray(0, bytes.high))
  for event in parser.events(flush = true): app.handleEvent(event)

suite "catalog":
  test "the shared file is found and carries the whole catalog":
    let path = findCatalog()
    check path.len > 0
    check path.endsWith("shared/themes/catalog.v1.json")
    let ids = catalogThemeIds()
    check ids.len >= 11
    for wanted in ["moonsilk", "graphite", "parchment", "dark", "neon",
                   "stardrift", "nullroute", "phosphor", "fernlight",
                   "redline", "widow", "nightglass"]:
      check wanted in ids
    check catalogHas("moonsilk")
    check not catalogHas("no-such-theme")

  test "every catalog theme maps and keeps a label":
    for id in catalogThemeIds():
      let (theme, known) = builtinTheme(id)
      check known
      check theme.name == id
      check theme.label.len > 0

  test "ids and labels are separate: a label can change without moving the key":
    let (theme, known) = catalogTheme("moonsilk")
    check known
    check theme.name == "moonsilk"
    check theme.label == "Moonsilk"

  test "legacy void themes still work":
    for name in ["editor", "editor-light"]:
      let (theme, known) = builtinTheme(name)
      check known
      check theme.name == name

  test "missing and malformed catalogs fall back without crashing":
    let bad = tmp / "bad.json"
    writeFile(bad, "{not json")
    putEnv("THEME_CATALOG", bad)
    check findCatalog() == bad
    check not catalogHas("moonsilk")
    let (theme, known) = builtinTheme("moonsilk")
    check not known
    check theme.name == "editor"
    putEnv("THEME_CATALOG", tmp / "no-such-file.json")
    check not catalogHas("moonsilk")
    check builtinTheme("moonsilk")[1] == false
    putEnv("THEME_CATALOG", "")

  test "aliases keep an old id working after a rename":
    let canonical = findCatalog()
    check canonical.len > 0
    var data = parseFile(canonical)
    data["aliases"] = %*{"old-moonsilk": "moonsilk"}
    let alias = tmp / "alias.json"
    writeFile(alias, $data)
    putEnv("THEME_CATALOG", alias)
    check resolveThemeId("old-moonsilk") == "moonsilk"
    let (theme, known) = builtinTheme("old-moonsilk")
    check known and theme.name == "moonsilk"
    putEnv("THEME_CATALOG", "")

suite "contrast":
  test "every mapped text role reaches WCAG AA on every surface":
    var failures: seq[string]
    for id in catalogThemeIds():
      let (theme, _) = catalogTheme(id)
      let colours = catalogJson()
      var entry: JsonNode
      for item in colours["themes"]:
        if item["id"].getStr == id: entry = item
      check entry != nil
      for surface in ["void", "base", "raised"]:
        let bg = entry["colors"][surface].getStr
        for token in ["ink", "ink_muted", "ink_faint", "silk", "mint",
                      "ice", "amber", "sand", "rose", "crit"]:
          let fg = entry["colors"][token].getStr
          let ratio = contrast(fg, bg)
          if ratio < 4.5:
            failures.add id & ":" & token & "/" & surface & "=" & $ratio
        for roleName, roleValue in entry["roles"].pairs:
          let ratio = contrast(roleValue.getStr, bg)
          if ratio < 4.5:
            failures.add id & ":role:" & roleName & "/" & surface & "=" & $ratio
      # The editor's own fg/bg pairs must also be readable.
      for role in low(Role) .. high(Role):
        let style = theme.styles[role]
        let fg = hexOf(style.fg)
        let bg = hexOf(style.bg)
        if fg.len > 0 and bg.len > 0:
          let ratio = contrast(fg, bg)
          if ratio < 4.5:
            failures.add id & ":style:" & $role & "=" & $ratio
    check failures.len == 0
    if failures.len > 0:
      echo failures.join("\n")

suite "state and Ctrl-T":
  test "state is owner-only and round-trips":
    let path = statePath()
    check saveThemeState("graphite", "test", true)
    check fileExists(path)
    let state = readThemeState()
    check state.id == "graphite"
    check state.source == "test"
    check getFilePermissions(path) == {fpUserRead, fpUserWrite}

  test "a saved choice wins over the default at startup":
    discard saveThemeState("parchment", "test", true)
    let a = newTestApp("show_hud = false\n", name = "saved.toml")
    check a.theme.name == "parchment"
    a.ed.close()

  test "an explicit config theme wins the next start":
    discard saveThemeState("parchment", "test", true)
    let a = newTestApp("show_hud = false\n")
    # no explicit theme: saved choice
    check a.theme.name == "parchment"
    a.ed.close()
    let b = newTestApp("theme = \"graphite\"\n", name = "explicit.toml")
    check b.theme.name == "graphite"
    b.ed.close()

  test "Ctrl-T cycles, persists and publishes once":
    var published: seq[string]
    let a = newTestApp("theme = \"moonsilk\"\ntheme_sync = true\n")
    a.themePublish = proc (name, source: string): bool =
      published.add name & "@" & source
      true
    let before = a.theme.name
    a.send("\x14")
    check a.theme.name != before
    check published.len == 1
    check published[0].endsWith("@editor")
    check readThemeState().id == a.theme.name
    a.send("\x14")
    check published.len == 2
    a.ed.close()

  test "theme_sync = false is local-only":
    var published: seq[string]
    let a = newTestApp("theme = \"moonsilk\"\ntheme_sync = false\n")
    a.themePublish = proc (name, source: string): bool =
      published.add name
      true
    a.send("\x14")
    check a.theme.name != "moonsilk"
    check published.len == 0
    check readThemeState(localStatePath("editor")).id == a.theme.name
    check readThemeState().id != a.theme.name
    a.ed.close()

  test "Ctrl-T is universal: it does not depend on the splash or a pane":
    let a = newTestApp("theme = \"moonsilk\"\ntheme_sync = false\n")
    a.openArgs(@[], splash = true)
    check a.splash
    a.send("\x14")
    check a.theme.name != "moonsilk"
    a.ed.close()

  test "an unknown event id is ignored, not applied":
    let a = newTestApp("theme = \"moonsilk\"\ntheme_sync = false\n")
    check not a.applyTheme("no-such-theme")
    check a.theme.name == "moonsilk"
    a.ed.close()
