## Colour themes. Colours are 24-bit; the renderer turns them into 256 or 16
## colours on terminals without truecolor. `DefaultColor` = the terminal's own.
##
## The built-in legacy themes are "editor" (dark) and "editor-light"; the shared
## semantic palettes come from `shared/themes/catalog.v1.json` (ADR-0016).
## `theme = "..."` in config.toml picks one. `override` changes single colours
## (a `[theme.colors]` table is still to come).
##
## IDs are stable machine keys. Labels are display text and may change; the
## editor only uses the id for config, state and the bus event.

import std/[json, os, strutils, tables, times]
import ./term

type
  Role* = enum
    rNormal, rKeyword, rString, rComment, rNumber, rBuiltin, rDecorator, rDefinition,
    rFuncName, rBool, rLineNum, rLineNumCur, rStatus, rStatusMode, rTabActive,
    rTabInactive, rSearch, rSearchCur, rCursorLine, rVisual, rIndent, rIndentActive,
    rMatchPair, rError, rPanel, rPanelTitle, rPanelBorder, rHunkAdd, rHunkDel,
    rHunkCur, rAgentEdit, rDim

  Style* = object
    fg*, bg*: Color
    attrs*: set[Attr]

  Theme* = object
    name*: string
    label*: string
    styles*: array[Role, Style]

  ThemeState* = object
    ## The shared owner-readable UI preference. Not the audit trail.
    id*: string
    source*: string
    updated*: string
    sync*: bool

const
  CatalogEnv* = "THEME_CATALOG"
  CatalogRelative* = "shared/themes/catalog.v1.json"
  PaletteFields = [
    "void", "base", "raised", "overlay", "line", "line_strong",
    "ink", "ink_muted", "ink_faint", "ink_ghost",
    "silk", "silk_bright", "mint", "mint_dim", "ice",
    "amber", "sand", "rose", "crit",
  ]

func st(fg = DefaultColor, bg = DefaultColor, attrs: set[Attr] = {}): Style =
  Style(fg: fg, bg: bg, attrs: attrs)

func hex*(s: string): Color =
  ## "#rrggbb" -> colour (DefaultColor if it isn't one).
  let h = s.strip
  if h.len != 7 or h[0] != '#': return DefaultColor
  try:
    let v = parseHexInt(h[1 .. ^1])
    rgb((v shr 16) and 255, (v shr 8) and 255, v and 255)
  except ValueError:
    DefaultColor

proc editorDark(): Theme =
  result.name = "editor"
  result.label = "Editor"
  let s = addr result.styles
  s[rNormal] = st()
  s[rKeyword] = st(hex"#e06c75")
  s[rString] = st(hex"#98c379")
  s[rComment] = st(hex"#7f9f7f", attrs = {aItalic})
  s[rNumber] = st(hex"#e5c07b")
  s[rBuiltin] = st(hex"#c678dd")
  s[rDecorator] = st(hex"#d19a66")
  s[rDefinition] = st(hex"#f0a0ff")
  s[rFuncName] = st(hex"#56d4dd")
  s[rBool] = st(hex"#d19a66")
  s[rLineNum] = st(hex"#5c6370")
  s[rLineNumCur] = st(hex"#abb2bf", attrs = {aBold})
  s[rStatus] = st(hex"#1e2127", hex"#abb2bf")
  s[rStatusMode] = st(hex"#1e2127", hex"#61afef", {aBold})
  s[rTabActive] = st(hex"#1e2127", hex"#56d4dd", {aBold})
  s[rTabInactive] = st(hex"#7f848e")
  s[rSearch] = st(hex"#1e2127", hex"#e5c07b")
  s[rSearchCur] = st(hex"#1e2127", hex"#98c379", {aBold})
  s[rCursorLine] = st(attrs = {aBold})
  s[rVisual] = st(hex"#1e2127", hex"#61afef")
  s[rIndent] = st(hex"#3b4048")
  s[rIndentActive] = st(hex"#61afef")
  s[rMatchPair] = st(hex"#ffd75f", attrs = {aBold, aUnderline})
  s[rError] = st(hex"#ffffff", hex"#be5046")
  s[rPanel] = st()
  s[rPanelTitle] = st(hex"#1e2127", hex"#c678dd", {aBold})
  s[rPanelBorder] = st(hex"#4b5263")
  s[rHunkAdd] = st(bg = hex"#24372a")
  s[rHunkDel] = st(hex"#e06c75", hex"#3a2327", {aStrike})
  s[rHunkCur] = st(hex"#1e2127", hex"#e5c07b", {aBold})
  s[rAgentEdit] = st(hex"#c678dd")
  s[rDim] = st(hex"#7f848e")

proc editorLight(): Theme =
  result = editorDark()
  result.name = "editor-light"
  result.label = "Editor Light"
  let s = addr result.styles
  s[rKeyword] = st(hex"#a626a4")
  s[rString] = st(hex"#50a14f")
  s[rComment] = st(hex"#a0a1a7", attrs = {aItalic})
  s[rNumber] = st(hex"#986801")
  s[rBuiltin] = st(hex"#c18401")
  s[rDecorator] = st(hex"#986801")
  s[rDefinition] = st(hex"#e45649")
  s[rFuncName] = st(hex"#4078f2")
  s[rBool] = st(hex"#986801")
  s[rLineNum] = st(hex"#9d9d9f")
  s[rLineNumCur] = st(hex"#383a42", attrs = {aBold})
  s[rStatus] = st(hex"#fafafa", hex"#383a42")
  s[rIndent] = st(hex"#d3d3d3")
  s[rHunkAdd] = st(bg = hex"#ddf4dd")
  s[rHunkDel] = st(hex"#a0302a", hex"#f8dddd", {aStrike})

# -- catalog -------------------------------------------------------------------

proc findCatalog*(): string =
  ## `$THEME_CATALOG`, then the repo file found by walking up from the binary
  ## and the current directory, then a per-user copy.
  let override = getEnv(CatalogEnv)
  if override.len > 0: return override.expandTilde

  var starts: seq[string]
  starts.add getAppDir()
  starts.add getCurrentDir()
  for start in starts:
    var d = start
    for _ in 0 .. 10:
      let candidate = d / CatalogRelative
      if fileExists(candidate): return candidate
      let parent = parentDir(d)
      if parent.len == 0 or parent == d: break
      d = parent

  let config = getEnv("XDG_CONFIG_HOME")
  let base = if config.len > 0: config else: getHomeDir() / ".config"
  let userCopy = base / "theme" / "catalog.v1.json"
  if fileExists(userCopy): return userCopy
  ""

proc catalogJson*(): JsonNode =
  let path = findCatalog()
  if path.len == 0: return nil
  try:
    result = parseFile(path)
  except CatchableError:
    return nil
  if result.kind != JObject or not result.hasKey("schema") or
      result["schema"].getInt(0) != 1:
    return nil

proc catalogEntries*(): JsonNode =
  let data = catalogJson()
  if data == nil: return nil
  data{"themes"}

proc catalogThemeIds*(): seq[string] =
  ## Cycle order from the catalog; empty means use the legacy pair.
  let data = catalogJson()
  if data == nil: return
  let entries = data{"themes"}
  if entries == nil or entries.kind != JArray: return
  var known: seq[string]
  for entry in entries:
    if entry.kind == JObject and entry.hasKey("id") and
        entry["id"].kind == JString:
      known.add entry["id"].getStr
  let order = data{"order"}
  if order != nil and order.kind == JArray:
    for item in order:
      if item.kind == JString and item.getStr in known:
        result.add item.getStr
  if result.len == 0: result = known

proc resolveThemeId*(name: string): string =
  ## Follow `aliases` (`old -> current`) so a rename does not break config or
  ## saved state. Returns "" when the id is unknown.
  let data = catalogJson()
  if data == nil: return ""
  var current = name
  var seen: seq[string]
  for _ in 0 .. 16:
    if current.len == 0 or current in seen: return ""
    seen.add current
    let entries = data{"themes"}
    if entries != nil and entries.kind == JArray:
      for entry in entries:
        if entry.kind == JObject and entry.hasKey("id") and
            entry["id"].kind == JString and entry["id"].getStr == current:
          return current
    let aliases = data{"aliases"}
    if aliases == nil or aliases.kind != JObject or not aliases.hasKey(current):
      return ""
    let target = aliases[current]
    if target.kind != JString: return ""
    current = target.getStr
  ""

proc catalogHas*(name: string): bool = resolveThemeId(name).len > 0

proc catalogError*(): string =
  ## A short, user-facing reason when the shared catalog is unusable.
  let path = findCatalog()
  if path.len == 0: return "theme catalog not found"
  try:
    let data = parseFile(path)
    if data.kind != JObject or not data.hasKey("schema") or
        data["schema"].getInt(0) != 1:
      return "unsupported catalog in " & path
  except CatchableError:
    return "can't read " & path
  if catalogThemeIds().len == 0: return "no valid themes in " & path
  ""

proc palette(entry: JsonNode): (Theme, bool) =
  if entry.kind != JObject: return (editorDark(), false)
  let id = entry{"id"}
  let label = entry{"label"}
  let colours = entry{"colors"}
  if id.kind != JString or label.kind != JString or
      colours.kind != JObject: return (editorDark(), false)

  var p = initTable[string, Color]()
  for name in PaletteFields:
    if not colours.hasKey(name) or colours[name].kind != JString:
      return (editorDark(), false)
    let c = hex(colours[name].getStr)
    if c.isDefault: return (editorDark(), false)
    p[name] = c

  result[0].name = id.getStr
  result[0].label = label.getStr
  result[1] = true
  let s = addr result[0].styles
  let ink = p["ink"]
  let base = p["base"]
  let raised = p["raised"]
  let line = p["line"]
  let lineStrong = p["line_strong"]
  let faint = p["ink_faint"]
  let ghost = p["ink_ghost"]
  let silk = p["silk"]
  let silkBright = p["silk_bright"]
  let mint = p["mint"]
  let mintDim = p["mint_dim"]
  let ice = p["ice"]
  let amber = p["amber"]
  let sand = p["sand"]
  let rose = p["rose"]
  let crit = p["crit"]
  let void = p["void"]

  s[rNormal] = st(ink, void)
  s[rKeyword] = st(silk)
  s[rString] = st(mint)
  s[rComment] = st(faint, attrs = {aItalic})
  s[rNumber] = st(sand)
  s[rBuiltin] = st(silkBright)
  s[rDecorator] = st(amber)
  s[rDefinition] = st(rose)
  s[rFuncName] = st(ice)
  s[rBool] = st(sand)
  s[rLineNum] = st(faint)
  s[rLineNumCur] = st(ink, attrs = {aBold})
  s[rStatus] = st(ink, base)
  s[rStatusMode] = st(void, ice, {aBold})
  s[rTabActive] = st(base, ice, {aBold})
  s[rTabInactive] = st(faint)
  s[rSearch] = st(void, amber)
  s[rSearchCur] = st(void, mint, {aBold})
  s[rCursorLine] = st(ink, raised, {aBold})
  s[rVisual] = st(void, ice)
  s[rIndent] = st(line)
  s[rIndentActive] = st(ice)
  s[rMatchPair] = st(amber, attrs = {aBold, aUnderline})
  s[rError] = st(void, crit)
  s[rPanel] = st(ink, base)
  s[rPanelTitle] = st(base, silk, {aBold})
  s[rPanelBorder] = st(lineStrong)
  s[rHunkAdd] = st(bg = mintDim)
  s[rHunkDel] = st(crit, void, {aStrike})
  s[rHunkCur] = st(void, amber, {aBold})
  s[rAgentEdit] = st(silkBright)
  s[rDim] = st(ghost)

proc catalogTheme*(name: string): (Theme, bool) =
  let resolved = resolveThemeId(name)
  if resolved.len == 0: return (editorDark(), false)
  let entries = catalogEntries()
  if entries == nil or entries.kind != JArray: return (editorDark(), false)
  for entry in entries:
    if entry.kind == JObject and entry.hasKey("id") and
        entry["id"].kind == JString and entry["id"].getStr == resolved:
      return palette(entry)
  (editorDark(), false)

proc builtinTheme*(name: string): (Theme, bool) =
  case name
  of "editor", "": (editorDark(), true)
  of "editor-light": (editorLight(), true)
  else:
    let (theme, known) = catalogTheme(name)
    if known: (theme, true)
    else: (editorDark(), false)

const RoleNames = {
  "normal": rNormal, "keyword": rKeyword, "string": rString, "comment": rComment,
  "number": rNumber, "builtin": rBuiltin, "decorator": rDecorator,
  "definition": rDefinition, "function": rFuncName, "bool": rBool,
  "line_number": rLineNum, "line_number_current": rLineNumCur, "status": rStatus,
  "status_mode": rStatusMode, "tab_active": rTabActive, "tab_inactive": rTabInactive,
  "search": rSearch, "search_current": rSearchCur, "visual": rVisual,
  "indent_guide": rIndent, "indent_active": rIndentActive, "match_pair": rMatchPair,
  "error": rError, "panel_title": rPanelTitle, "panel_border": rPanelBorder,
  "hunk_add": rHunkAdd, "hunk_delete": rHunkDel, "hunk_current": rHunkCur,
  "agent_edit": rAgentEdit}.toTable

const AttrNames = {"bold": aBold, "dim": aDim, "italic": aItalic, "underline": aUnderline,
                   "undercurl": aUndercurl, "reverse": aReverse, "strike": aStrike}.toTable

proc colourOk(word: string, c: var Color): bool =
  if word == "default":
    c = DefaultColor
    return true
  c = hex(word)
  not c.isDefault

proc override*(t: var Theme, key, value: string): string =
  ## Apply one `[colors]` entry: `"#fg"`, `"#fg on #bg"`, `"on #bg"`, any of
  ## them followed by attributes (`bold italic underline undercurl dim
  ## reverse strike`), or just attributes. `default` means the terminal's
  ## own colour. Returns "" or an error message (nothing is changed then).
  const Usage = " should look like \"#rrggbb\", \"#rrggbb on #rrggbb\" or \"#rrggbb bold\""
  if key notin RoleNames:
    var names: seq[string]
    for n, _ in RoleNames: names.add n
    return "[colors] unknown colour '" & key & "' (known: " & names.join(", ") & ")"
  let words = value.toLowerAscii.splitWhitespace
  if words.len == 0: return "[colors] '" & key & "'" & Usage
  var style = t.styles[RoleNames[key]]
  var i = 0
  var c: Color
  if words[i] != "on" and colourOk(words[i], c):
    style.fg = c
    inc i
  if i < words.len and words[i] == "on":
    if i + 1 >= words.len or not colourOk(words[i + 1], c):
      return "[colors] '" & key & "'" & Usage
    style.bg = c
    i += 2
  var attrs: set[Attr]
  var anyAttr = false
  while i < words.len:
    if words[i] notin AttrNames: return "[colors] '" & key & "'" & Usage
    attrs.incl AttrNames[words[i]]
    anyAttr = true
    inc i
  if anyAttr: style.attrs = attrs
  t.styles[RoleNames[key]] = style
  ""

# -- persisted state -----------------------------------------------------------

proc stateDir*(): string =
  let state = getEnv("XDG_STATE_HOME")
  let base = if state.len > 0: state else: getHomeDir() / ".local" / "state"
  base / "theme"

proc statePath*(): string = stateDir() / "current.json"

proc localStatePath*(app = "editor"): string = stateDir() / ("local-" & app & ".json")

proc legacyLink*(): string = stateDir() / "current"

proc nowStamp(): string =
  getTime().utc.format("yyyy-MM-dd'T'HH:mm:ss'.'fff'Z'")

proc readThemeState*(path = "", legacy = true): ThemeState =
  var chosen = path
  if chosen.len == 0: chosen = statePath()
  if fileExists(chosen):
    try:
      let node = parseFile(chosen)
      if node.kind == JObject and node{"id"}.kind == JString:
        result.id = node{"id"}.getStr
        result.source = node{"source"}.getStr("")
        result.updated = node{"updated"}.getStr("")
        result.sync = node{"sync"}.getBool(true)
    except CatchableError:
      discard
  if result.id.len == 0 and legacy:
    try:
      let target = expandSymlink(legacyLink())
      let name = target.lastPathPart
      if name.len > 0: result.id = name
    except OSError:
      discard

proc saveThemeState*(id, source: string, sync = true, app = "editor"): bool =
  ## Atomic, owner-only write. Never raises into the UI.
  let path = if sync: statePath() else: localStatePath(app)
  try:
    createDir(stateDir())
    setFilePermissions(stateDir(), {fpUserRead, fpUserWrite, fpUserExec})
    let tmp = path & "." & $getCurrentProcessId() & ".tmp"
    var node = %*{"schema": 1, "id": id, "source": source,
                  "updated": nowStamp(), "sync": sync}
    writeFile(tmp, $node & "\n")
    setFilePermissions(tmp, {fpUserRead, fpUserWrite})
    moveFile(tmp, path)
    setFilePermissions(path, {fpUserRead, fpUserWrite})
    result = true
  except CatchableError:
    result = false

proc syncEnabled*(): bool =
  let value = getEnv("THEME_SYNC", "1").strip.toLowerAscii
  value notin ["0", "false", "no", "off"]
