## Headless driver for the Phase 4 userland demo (not part of `nimble test`).
##
## It uses the same `editorui/handoff` module as the editor: ask for an approval
## bound to the plugin argv, sign it as the test human (only with `--approve`),
## wait for the redaction bus adapter, and write the resulting buffer. The
## shell gate `scripts/check-handoff.sh` runs this against a throwaway daemon.
##
##     handoff-cli --socket S --identity K --human human:ci \
##                 --file IN --out OUT --approve
##
## The whole buffer is the selection. `--deny` exercises the closed path.

import std/[json, os, strutils, times]

import editorcore/[document, editor, fileio]
import editorui/handoff

type Options = object
  socket, identity, human, repo, file, outPath, tool: string
  approve, deny: bool
  timeout: float

proc parseOptions(): Options =
  result.tool = DefaultTool
  result.timeout = 15.0
  let args = commandLineParams()
  var i = 0
  while i < args.len:
    let a = args[i]
    case a
    of "--socket", "--identity", "--human", "--repo", "--file", "--out",
       "--tool", "--timeout":
      if i + 1 >= args.len:
        stderr.writeLine("handoff-cli: " & a & " needs a value")
        quit 2
      inc i
      let v = args[i]
      case a
      of "--socket": result.socket = v
      of "--identity": result.identity = v
      of "--human": result.human = v
      of "--repo": result.repo = v
      of "--file": result.file = v
      of "--out": result.outPath = v
      of "--tool": result.tool = v
      of "--timeout": result.timeout = parseFloat(v)
      else: discard
    of "--approve": result.approve = true
    of "--deny": result.deny = true
    else:
      stderr.writeLine("handoff-cli: unknown argument " & a)
      quit 2
    inc i

proc fail(message: string): int =
  stderr.writeLine("handoff-cli: " & message)
  1

proc main(): int =
  let opts = parseOptions()
  if opts.file.len == 0 or opts.outPath.len == 0:
    return fail("--file and --out are required")
  if opts.approve == opts.deny:
    return fail("choose exactly one of --approve or --deny")
  var doc: Document
  try:
    doc = openDocument(opts.file)
  except CatchableError as e:
    return fail("can't open " & opts.file & ": " & e.msg)

  let ed = newEditor()
  ed.addTab(newTab(doc))
  let handoff = newHandoff(ed, socket = opts.socket, identityPath = opts.identity,
                           human = opts.human, repo = opts.repo)
  if not handoff.begin(opts.tool, ranged = false, whole = true):
    return fail("could not create the approval request")
  let task = handoff.task

  if opts.deny:
    if not handoff.deny():
      return fail("could not record the denial")
    echo $(%*{"ok": true, "decision": "denied", "task": task})
    return 2

  if not handoff.approve():
    return fail("could not approve the request")
  let deadline = epochTime() + opts.timeout
  while handoff.waiting and epochTime() < deadline:
    if handoff.tick():
      break
    sleep(100)
  if handoff.waiting:
    return fail("no response before the timeout")
  if handoff.lastArtifact == nil:
    return fail("the handoff did not produce a result")

  let body = ed.doc.text
  writeFile(opts.outPath, body)
  setFilePermissions(opts.outPath, {fpUserRead, fpUserWrite})
  var summary = %*{"ok": true, "task": task, "bytes": body.len}
  summary["artifact"] = handoff.lastArtifact
  echo $summary
  0

when isMainModule:
  quit(main())
