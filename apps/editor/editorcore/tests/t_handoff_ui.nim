## The handoff client without a daemon: canonical JSON, ULIDs, receipt signing,
## path defaults, the exact approval request, and the fail-closed refusals.
## The full loop (daemon + redaction adapter + the sandbox) is scripts/check-handoff.sh.

import std/[json, options, os, strutils, unicode]
import unittest2
import editorcore/editor
import editorui/[app, config, handoff, kernelclient, term]

let tmp = getTempDir() / "editor-handoff-test-" & $getCurrentProcessId()
createDir(tmp)

proc sendKey(app: App, bytes: string) =
  var parser: Parser
  parser.feed(bytes.toOpenArray(0, bytes.high))
  for event in parser.events(flush = true): app.handleEvent(event)

proc rowText(g: Grid, y: int): string =
  for x in 0 ..< g.w:
    let cell = g.at(x, y)
    if cell.ch > 0: result.add $Rune(cell.ch)
    elif cell.ch < 0: result.add g.clusters[-cell.ch - 1]

proc newTestApp(): App =
  let path = tmp / "config.toml"
  writeFile(path, "")
  var errors: seq[string]
  let settings = loadSettings(path, errors)
  result = newApp(settings, errors, 80, 12)
  result.openArgs(@[])

proc newEditorWith(lines: seq[string]): (Editor, Handoff) =
  let ed = newEditor()
  ed.addTab(newTab(lines))
  let h = newHandoff(ed, socket = tmp / "missing.sock",
                     identityPath = tmp / "identity.key",
                     human = "human:test", repo = tmp)
  (ed, h)

suite "cerys client":
  test "canonical JSON sorts keys and stays compact":
    let node = %*{"z": 1, "a": %*{"y": "two", "x": [3, 4]}, "m": true}
    check canonicalJson(node) == "{\"a\":{\"x\":[3,4],\"y\":\"two\"},\"m\":true,\"z\":1}"
    check canonicalJson(%*{"quote": "a\"b", "newline": "a\nb"}) ==
          "{\"newline\":\"a\\nb\",\"quote\":\"a\\\"b\"}"

  test "ULIDs are valid and monotonic inside a millisecond":
    let a = newUlid(1_700_000_000_000)
    let b = newUlid(1_700_000_000_000)
    check a.len == 26 and validUlid(a)
    check b.len == 26 and validUlid(b)
    check a[0 ..< 10] == b[0 ..< 10]
    check b > a
    check not validUlid("not-a-ulid")

  test "environment paths match the operator tools":
    putEnv("CERYS_APP_SOCKET", tmp / "s.sock")
    putEnv("CERYS_APP_IDENTITY", tmp / "id.key")
    putEnv("CERYS_APP_HUMAN", "ci")
    check defaultSocket() == tmp / "s.sock"
    check defaultIdentityPath() == tmp / "id.key"
    check humanId() == "human:ci"
    delEnv("CERYS_APP_SOCKET")
    delEnv("CERYS_APP_IDENTITY")
    delEnv("CERYS_APP_HUMAN")

  test "a receipt signs the request and verifies":
    var seed = newSeq[byte](32)
    for i in 0 ..< 32: seed[i] = byte(i)
    let publicKey = publicKeyHex(seed)
    let request = %*{
      "task": newUlid(),
      "action": "exec",
      "resource": "exec:sha256:" & repeat('a', 64),
      "requested_by": "editor"
    }
    let receipt = receiptFor(request, seed, "human:test", "approved", "unit")
    check receipt["approved_by"].getStr == "human:test"
    check receipt["decision"].getStr == "approved"
    check receipt["task"].getStr == request["task"].getStr
    check receipt["signature"].getStr.startsWith("ed25519:")
    check verifyDetached(receipt["signature"].getStr,
                         bodyWithoutSignature(receipt), publicKey)
    var tampered = parseJson($receipt)
    tampered["decision"] = %"denied"
    check not verifyDetached(tampered["signature"].getStr,
                             bodyWithoutSignature(tampered), publicKey)

  test "the request never carries the selection text":
    let (_, h) = newEditorWith(@["secret"])
    h.task = newUlid()
    h.tool = DefaultTool
    h.entrypoint = DefaultEntrypoint
    h.repo = tmp
    h.command = runnerCommand(tmp, DefaultEntrypoint)
    let params = h.approvalParams("db password=hunter2")
    let encoded = $params
    check "hunter2" notin encoded
    check params["action"].getStr == "exec"
    check params["requested_by"].getStr == "editor"
    check params["detail"]["bytes"].getInt == 19
    check params["stdin"]["hash"].getStr.startsWith("sha256:")
    check params["detail"]["tool"].getStr == DefaultTool
    check params["command"][^1].getStr == DefaultEntrypoint

  test "the approved input is what the adapter sends":
    # json.dumps(..., separators=(",", ":"), ensure_ascii=False) in Python.
    check toolInput("a\"\\\n\t\x1b\x0b\x7fé") ==
      "{\"request\":{\"mode\":\"redact\",\"text\":\"a\\\"\\\\\\n\\t\\u001b\\u000b\x7fé\"}}"

  test "the repo is found from inside it":
    check defaultRepo().len > 0

  test "the runner argv is the one the human approves":
    let command = runnerCommand("/tmp/repo", DefaultEntrypoint)
    check command.len == 5
    check command[1] == "/tmp/repo/plugins/runner.py"
    check command[2] == "--root"
    check command[3] == "/tmp/repo"
    check command[4] == DefaultEntrypoint

suite "handoff refusals":
  test "an unknown tool is refused before any RPC":
    let (_, h) = newEditorWith(@["one", "two"])
    check not h.begin("not-a-tool", false, true)
    check h.state == hsIdle

  test "a handoff without a selection is refused":
    let (_, h) = newEditorWith(@["one", "two"])
    check not h.begin(DefaultTool, false, false)
    check h.state == hsIdle

  test "a selection is captured but a missing daemon fails closed":
    let (ed, h) = newEditorWith(@["db password=hunter2"])
    writeFile(tmp / "identity.key", repeat("00", 32))
    setFilePermissions(tmp / "identity.key", {fpUserRead, fpUserWrite})
    let repo = defaultRepo()
    if repo.len > 0: h.repo = repo
    ed.visualRegion = some(Region(kind: rkChar, start: (0, 0), stop: (0, 19)))
    check not h.begin(DefaultTool, true, false)
    check h.state == hsIdle
    check h.request == nil

  test "prompts only exist while a decision is pending":
    let (_, h) = newEditorWith(@["x"])
    check not h.prompting and not h.waiting
    check not h.key("y")
    check h.promptLine.len == 0

  test "y/n are only accepted while prompting, and fail closed without a daemon":
    let (_, h) = newEditorWith(@["x"])
    writeFile(tmp / "identity.key", repeat("00", 32))
    setFilePermissions(tmp / "identity.key", {fpUserRead, fpUserWrite})
    h.identityPath = tmp / "identity.key"
    h.human = "human:test"
    h.state = hsApproval
    h.request = %*{"task": newUlid(), "action": "exec",
                   "resource": "exec:sha256:" & repeat('a', 64),
                   "requested_by": "editor"}
    h.tool = DefaultTool
    h.input = "secret"
    h.inputBytes = 6
    check h.prompting
    check "approve" in h.promptLine
    check h.key("x")                 # consumed, but not a decision
    check h.state == hsApproval
    check h.key("n")                 # signs, then the missing daemon fails closed
    check h.state == hsIdle
    check h.lastArtifact == nil

suite "app routing":
  test "the bar is drawn and the prompt owns n/y/Esc":
    let app = newTestApp()
    writeFile(tmp / "app-identity.key", repeat("00", 32))
    setFilePermissions(tmp / "app-identity.key", {fpUserRead, fpUserWrite})
    app.handoff.identityPath = tmp / "app-identity.key"
    app.handoff.human = "human:test"
    app.handoff.state = hsApproval
    app.handoff.request = %*{"task": newUlid(), "action": "exec",
                             "resource": "exec:sha256:" & repeat('a', 64),
                             "requested_by": "editor"}
    app.handoff.tool = DefaultTool
    app.handoff.input = "secret"
    app.handoff.inputBytes = 6
    let (grid, _, _) = app.frame()
    check "Cerys approval" in rowText(grid, 0)
    sendKey(app, "n")                 # the app routes it to the approval
    check app.handoff.state == hsIdle
    let (after, _, _) = app.frame()
    check "Cerys approval" notin rowText(after, 0)


