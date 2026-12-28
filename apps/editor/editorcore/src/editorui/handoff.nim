## `:handoff` — send a selection to the redaction tool, with one human approval.
##
## The editor is a client: it asks the kernel for an approval bound to
## the exact plugin-runner argv, has the human accept or reject it, signs the
## receipt locally, publishes a bus request, and waits for the
## adapter's response. The result replaces the captured selection in one undo
## step. The blockwise case is refused: a block is not one contiguous string.

import std/[json, options, os, sequtils, strutils, tables, times]

import ../editorcore/[document, editor, sha256]
import ./kernelclient

type
  HandoffState* = enum
    hsIdle, hsApproval, hsWaiting

  Handoff* = ref object
    ed*: Editor
    client*: KernelClient
    identityPath*: string
    human*: string
    repo*: string
    state*: HandoffState
    request*: JsonNode       ## the kernel's approval request
    receipt*: JsonNode
    task*: string
    command*: seq[string]
    entrypoint*: string
    tool*: string
    region*: Region
    input*: string           ## the selected text, memory only until it is sent
    sentId: string           ## the bus request that carries it
    inputBytes*: int
    inputHash*: string        ## SHA-256 of the selection, to detect edits while waiting
    afterSeq*: int64
    deadline*: float
    lastArtifact*: JsonNode   ## the last applied result (survives reset)
    resultBytes*: int

const
  DefaultTool* = "redact"
  DefaultEntrypoint* = "redact.tool:run"
  RedactMethod* = "redact/run"
  WaitSeconds* = 120.0

proc findRepo(start: string): string =
  ## Walk up to the monorepo root (the directory holding plugins/ and cerys-kernel/).
  var dir = start
  for _ in 0 ..< 8:
    if fileExists(dir / "plugins" / "runner.py") and dirExists(dir / "cerys-kernel"):
      return dir
    let parent = dir.parentDir
    if parent == dir or parent.len == 0: break
    dir = parent
  ""

proc defaultRepo*(): string =
  let explicit = getEnv("CERYS_APP_REPO")
  if explicit.len > 0: return expandFilename(expandTilde(explicit))
  let binary = expandFilename(getAppFilename())
  result = findRepo(binary.parentDir)
  if result.len == 0: result = findRepo(getCurrentDir())

proc runnerCommand*(repo, entrypoint: string): seq[string] =
  ## The exact argv the human approves. An absolute interpreter matters:
  ## The sandbox replaces PATH with its own fixed value.
  let python = block:
    let found = findExe("python3")
    if found.len > 0: found else: "python3"
  @[python, repo / "plugins" / "runner.py", "--root", repo, entrypoint]

proc newHandoff*(ed: Editor, socket = "", identityPath = "", human = "",
                 repo = ""): Handoff =
  Handoff(ed: ed,
          client: newClient(socket),
          identityPath: if identityPath.len > 0: identityPath else: defaultIdentityPath(),
          human: if human.len > 0: human else: humanId(),
          repo: if repo.len > 0: repo else: defaultRepo(),
          state: hsIdle)

proc shellJoin(argv: seq[string]): string =
  for i, arg in argv:
    if i > 0: result.add " "
    if arg.len == 0 or arg.anyIt(it in {' ', '\t', '"', '\''}):
      result.add "'" & arg.replace("'", "'\\''") & "'"
    else:
      result.add arg

proc stopFor(d: Document, r: Region): Pos =
  ## The exclusive end used for text extraction and replacement.
  case r.kind
  of rkChar:
    r.stop
  of rkLine:
    if r.stop.row < d.bottom: (r.stop.row + 1, 0) else: d.endPos
  of rkBlock:
    (min(r.stop.row + 1, d.bottom), min(r.stop.col + 1, d.lineLen(min(r.stop.row, d.bottom))))

proc captureRegion(ed: Editor, ranged, whole: bool): Option[Region] =
  if whole:
    return some(Region(kind: rkChar, start: (0, 0), stop: ed.doc.endPos))
  if ranged:
    if ed.visualRegion.isSome:
      return ed.visualRegion
    if ed.visualMarks.hasKey("<") and ed.visualMarks.hasKey(">"):
      let a = ed.visualMarks["<"]
      let b = ed.visualMarks[">"]
      return some(Region(kind: rkLine, start: (min(a, b), 0), stop: (max(a, b), 0)))
  if ed.view.selection.active:
    return some(regionFromSelection(ed.doc, ed.view.selection, ed.cursor))
  none(Region)

proc prompting*(h: Handoff): bool = h.state == hsApproval
proc waiting*(h: Handoff): bool = h.state == hsWaiting

proc promptLine*(h: Handoff): string =
  ## Shown on row 0 while the human decides. The full argv is in :messages.
  if h.state == hsApproval:
    result = "Cerys approval · " & h.tool & " · " & $h.inputBytes &
             " bytes · [y] approve  [n/Esc] deny"
  elif h.state == hsWaiting:
    result = "Approved · waiting for the redaction adapter (scripts/redact-bus.py)…"
  else:
    result = ""

proc message(h: Handoff, text: string, kind = mkInfo) =
  if h.ed != nil:
    if kind == mkError: h.ed.error(text) else: h.ed.notify(text)

proc reset(h: Handoff) =
  h.state = hsIdle
  h.request = nil
  h.receipt = nil
  h.input.setLen 0
  h.inputHash = ""

proc toolInput*(text: string): string =
  ## What the tool reads, written as the adapter writes it (Python's json.dumps):
  ## the approval is for exactly these bytes.
  result = "{\"request\":{\"mode\":\"redact\",\"text\":\""
  for c in text:
    case c
    of '"': result.add "\\\""
    of '\\': result.add "\\\\"
    of '\n': result.add "\\n"
    of '\r': result.add "\\r"
    of '\t': result.add "\\t"
    of '\b': result.add "\\b"
    of '\f': result.add "\\f"
    of '\x00'..'\x07', '\x0b', '\x0e'..'\x1f':
      result.add "\\u" & toHex(ord(c), 4).toLowerAscii
    else: result.add c
  result.add "\"}}"

proc approvalParams*(h: Handoff, text: string): JsonNode =
  ## The request body sent to `approval.request`. Deliberately no selection
  ## text: the human sees the tool, the size and the exact argv, and the kernel
  ## gets the input's hash, so nothing else can be run under this approval.
  let input = toolInput(text)
  %*{
    "stdin": {"hash": "sha256:" & sha256hex(input), "bytes": input.len},
    "task": h.task,
    "action": "exec",
    "command": %h.command,
    "requested_by": "editor",
    "note": "Redaction of the selection",
    "detail": {"tool": h.tool, "entrypoint": h.entrypoint,
               "bytes": text.len, "repo": h.repo}
  }

proc begin*(h: Handoff, tool: string, ranged, whole: bool): bool =
  ## Create the pending request. False (with a message) if it cannot start.
  let ed = h.ed
  if h.state != hsIdle:
    h.message("A Cerys handoff is already waiting", mkError)
    return false
  if ed.tabs.len == 0:
    h.message("No buffer to hand off", mkError)
    return false
  if tool != "redact":
    h.message("Unknown handoff tool: " & tool & " (only redact exists)",
              mkError)
    return false
  let region = captureRegion(ed, ranged, whole)
  if region.isNone:
    h.message("Select text first (:handoff! uses the whole buffer)", mkError)
    return false
  var r = region.get
  if r.kind == rkBlock:
    h.message("Blockwise handoff is not supported: use a character or line selection",
              mkError)
    return false
  r.stop = ed.doc.clamp(r.stop)
  r.start = ed.doc.clamp(r.start)
  let stop = stopFor(ed.doc, r)
  let text = ed.doc.getText(r.start, stop)
  if text.len == 0:
    h.message("The selection is empty", mkError)
    return false
  if text.len > MaxHandoffBytes:
    h.message("The selection is too large for one handoff (" & $text.len & " > " &
              $MaxHandoffBytes & " bytes)", mkError)
    return false
  if h.repo.len == 0 or not fileExists(h.repo / "plugins" / "runner.py"):
    h.message("Can't find the Cerys repo (set CERYS_APP_REPO)", mkError)
    return false
  if not fileExists(h.identityPath):
    h.message("No Cerys Desktop identity at " & h.identityPath &
              " (run scripts/cerys-desktop-identity.py init)", mkError)
    return false

  h.tool = DefaultTool
  h.entrypoint = DefaultEntrypoint
  h.command = runnerCommand(h.repo, h.entrypoint)
  h.task = newUlid()
  h.region = r
  h.input = text
  h.inputBytes = text.len
  h.inputHash = sha256hex(text)
  h.resultBytes = 0
  try:
    h.request = h.client.call("approval.request", h.approvalParams(text))
  except CatchableError as e:
    h.message("Cerys: " & e.msg, mkError)
    h.reset()
    return false
  h.state = hsApproval
  # The status line truncates; keep the exact argv in the message history.
  h.message("Cerys approval requested: " & shellJoin(h.command))
  h.message(promptLine(h))
  true

proc approve*(h: Handoff): bool =
  ## Sign the receipt as the human, settle the request, and publish it.
  if h.state != hsApproval: return false
  try:
    let seed = loadSeed(h.identityPath)
    h.receipt = receiptFor(h.request, seed, h.human, "approved", "Editor handoff")
    discard h.client.call("approval.grant", %*{"receipt": h.receipt})
  except CatchableError as e:
    h.message("Cerys approval failed: " & e.msg, mkError)
    h.reset()
    return false

  # Capture the bus cursor before publishing, so a fast adapter cannot slip
  # its response in behind us.
  try:
    let status = h.client.call("app.status", %*{})
    h.afterSeq = status{"last_seq"}.getInt(0)
  except CatchableError:
    h.afterSeq = 0

  let payloadText = h.input
  let params = %*{
    "tool": h.tool,
    "entrypoint": h.entrypoint,
    "command": %h.command,
    "receipt_id": h.receipt["id"].getStr,
    "task": h.task,
    "text": payloadText,
    "bytes": payloadText.len
  }
  let envelope = %*{
    "id": newUlid(),
    "ts": nowIso(),
    "from": "editor",
    "to": "plugin:redact",
    "kind": "request",
    "task": {"id": h.task, "parent": nil},
    "capability": nil,
    "payload": {"method": RedactMethod, "params": params}
  }
  h.sentId = envelope["id"].getStr
  try:
    discard h.client.call("bus.publish", %*{"envelope": envelope})
  except CatchableError as e:
    h.message("Cerys: approved but the bus request failed: " & e.msg, mkError)
    h.reset()
    return false

  h.state = hsWaiting
  h.deadline = epochTime() + WaitSeconds
  h.input.setLen 0          # the bus payload is the only copy the editor needs
  h.message("Approved once; sent")
  h.message(promptLine(h))
  true

proc deny*(h: Handoff): bool =
  ## Sign a denial. Nothing runs and no artifact is created.
  if h.state != hsApproval: return false
  try:
    let seed = loadSeed(h.identityPath)
    h.receipt = receiptFor(h.request, seed, h.human, "denied", "Editor handoff")
    discard h.client.call("approval.grant", %*{"receipt": h.receipt})
  except CatchableError as e:
    h.message("Cerys denial failed: " & e.msg, mkError)
    h.reset()
    return false
  h.message("Denied; nothing ran (the denial is in the audit trail)")
  h.reset()
  true

proc key*(h: Handoff, k: string): bool =
  ## One key while the approval prompt has the screen. True if it was ours.
  if h.state != hsApproval: return false
  case k
  of "y", "Y", "\n", "\r":
    discard h.approve()
  of "n", "N", "\x1b":
    discard h.deny()
  else:
    discard
  true

proc applyResult(h: Handoff, text: string): bool =
  let ed = h.ed
  let d = ed.doc
  if ed.tabs.len == 0 or d != ed.doc:
    h.message("Can't insert the result: the buffer changed", mkError)
    return false
  let stop = stopFor(d, h.region)
  if stop < h.region.start or h.region.start.row > d.bottom:
    h.message("Can't insert the result: the selection no longer exists", mkError)
    return false
  if h.inputHash.len > 0:
    if sha256hex(d.getText(h.region.start, stop)) != h.inputHash:
      h.message("Can't insert the result: the selection changed while waiting " &
                "(undo your edit and hand off again)", mkError)
      return false
  var body = text
  if h.region.kind == rkLine and stop != d.endPos and not body.endsWith("\n"):
    body.add "\n"
  try:
    discard d.replace(h.region.start, stop, body, origin = "cerys:handoff",
                      cursor = some(ed.cursor.pos))
  except CatchableError as e:
    h.message("Can't insert the result: " & e.msg, mkError)
    return false
  ed.cursor.pos = d.clamp(h.region.start)
  ed.view.selection.reset()
  h.resultBytes = body.len
  true

proc resultText(h: Handoff, node: JsonNode): string =
  if node.hasKey("text") and node["text"].kind == JString:
    return node["text"].getStr
  if node.hasKey("artifact") and node["artifact"].kind == JObject:
    let id = node["artifact"]{"id"}.getStr
    if id.len > 0:
      let stored = h.client.call("artifact.get", %*{"id": id})
      let content = parseJson(stored{"content"}.getStr("{}"))
      if content.hasKey("redacted") and content["redacted"].kind == JString:
        return content["redacted"].getStr
  ""

proc tick*(h: Handoff): bool =
  ## Poll once while waiting. Called from the app loop and by the headless CLI.
  if h.state != hsWaiting: return false
  if epochTime() > h.deadline:
    # Nobody answered, so nobody took the text off the bus either.
    try: discard h.client.call("bus.forget", %*{"id": h.sentId})
    except CatchableError: discard
    h.message("No redaction adapter answered within " & $int(WaitSeconds) &
              "s (start scripts/redact-bus.py)", mkError)
    h.reset()
    return true
  var messages: JsonNode
  try:
    messages = h.client.call("bus.poll",
      %*{"to": "editor", "after": h.afterSeq, "limit": 100})
  except CatchableError as e:
    h.message("Cerys: can't poll for the result: " & e.msg, mkError)
    h.reset()
    return true
  let list = messages{"messages"}
  if list == nil or list.kind != JArray: return false
  for message in list:
    if message == nil or message.kind != JObject: continue
    if message{"kind"}.getStr != "response": continue
    if message{"task"}{"id"}.getStr != h.task: continue
    let payload = message{"payload"}
    if payload.kind == JObject and payload.hasKey("ok") and payload["ok"].getBool:
      let response = payload{"result"}
      var text: string
      try:
        text = h.resultText(response)
      except CatchableError as e:
        h.message("Cerys: can't read the result artifact: " & e.msg, mkError)
        h.reset()
        return true
      if h.applyResult(text):
        h.lastArtifact = response{"artifact"}
        let before = h.inputBytes
        let after = h.resultBytes
        h.message("Redaction applied: " & $before & " → " & $after &
                  " bytes (u undoes it)")
        h.reset()
        return true
      h.reset()
      return true
    else:
      let err = payload{"error"}
      let why = if err != nil and err.kind == JObject and err.hasKey("message"):
                  err["message"].getStr
                else: "the tool failed"
      h.message("The run was refused: " & why, mkError)
      h.reset()
      return true
  false

proc exCommand*(h: Handoff, cmd: string): bool =
  ## Handle `:handoff`, `:handoff!` and `:handoff TOOL` (with an optional
  ## `:'<,'>` range). False: not ours.
  var body = cmd.strip
  var ranged = false
  if body.startsWith("'<,'>"):
    ranged = true
    body = body[5 .. ^1].strip
  let parts = body.splitWhitespace
  if parts.len == 0 or parts[0] notin ["handoff", "ho", "handoff!"]:
    return false
  let whole = parts[0].endsWith("!")
  let tool = if parts.len > 1: parts[1] else: DefaultTool
  discard h.begin(tool, ranged, whole)
  true
