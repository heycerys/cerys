## Deterministic fuzz pass over the kernel's parsers and stores.
##
## Not a coverage-guided fuzzer: this is the seeded regression target CI runs so
## every parser is exercised with hostile input on every build (ADR-0002 §5).

import std/[json, os, random, strutils]

import cerys_kernel
import cerys_contracts

import ./helpers

randomize(20261130)

proc mutate(text: string): string =
  result = text
  for _ in 0 ..< rand(1 .. 4):
    if result.len == 0:
      result = "x"
      continue
    let at = rand(0 ..< result.len)
    case rand(0 .. 2)
    of 0: result[at] = chr(rand(32 .. 126))
    of 1: result.delete(at, at)
    else: result.insert($chr(rand(32 .. 126)), at)

proc randomText(maxLen = 40): string =
  for _ in 0 ..< rand(0 .. maxLen):
    result.add(chr(rand(32 .. 126)))

const actors = ["cerys", "editor", "plugin:other", "plugin:example", "cerys-kernel",
                "human:owner", "plugin:x", "agent:y"]
const kinds = ["request", "response", "event", "artifact"]

# --- contracts -----------------------------------------------------------
block:
  let valid = readFile(contractsDir() / "fixtures" / "bus" / "valid-request.json")
  var accepted = 0
  var rejected = 0
  var unparseable = 0
  for _ in 0 ..< 2000:
    var node: JsonNode
    try:
      node = parseJson(mutate(valid))
    except JsonParsingError:
      inc unparseable
      continue
    try:
      validate(node, "bus")
      inc accepted
    except ContractError:
      inc rejected
  check("bus validator survives mutations", accepted + rejected + unparseable == 2000,
        $accepted & " + " & $rejected & " + " & $unparseable)
  check("mutations reach the validator", rejected > accepted)

# --- bus ----------------------------------------------------------------
block:
  let dir = tempDir("fuzz-bus")
  let database = openDb(dir / "fuzz.db")
  let messageBus = openBus(database)
  proc payloadFor(kind: string): JsonNode =
    case kind
    of "request": %*{"method": "tool/run", "params": {"text": randomText()}}
    of "response": %*{"ok": true, "result": {"text": randomText()}}
    of "event": %*{"topic": "fuzz.tick", "data": {"text": randomText()}}
    else: %*{"id": "sha256:" & repeat('a', 64), "mime": "text/plain",
             "sensitivity": "internal", "created": "2026-11-30T12:00:00Z"}

  var published = 0
  var refused = 0
  for _ in 0 ..< 500:
    let kind = kinds[rand(kinds.high)]
    let envelope = newEnvelope(
      actors[rand(actors.high)], "broadcast", kind, newUlid(), payloadFor(kind))
    if rand(0 .. 3) == 0:
      envelope["id"] = %randomText(26)
    try:
      discard messageBus.publish(envelope)
      inc published
    except BusFault:
      inc refused
  check("bus published random envelopes", published > 0)
  check("bus refused malformed ids", refused > 0)
  check("bus count matches successes", messageBus.count() == published.int64)

  # Replay never produces an invalid envelope.
  for envelope in messageBus.replay(0, limit = 500):
    validate(envelope, "bus")
  check("replayed envelopes validate", true)
  database.closeDb()
  removeDir(dir)

# --- audit ---------------------------------------------------------------
block:
  let dir = tempDir("fuzz-audit")
  let database = openDb(dir / "fuzz.db")
  let trail = openAudit(database, dir / "audit")
  for _ in 0 ..< 300:
    discard trail.record(randomText(12), randomText(20), randomText(40),
                             ["allow", "deny", "request", "approve"][rand(3)],
                             detail = %*{"blob": randomText(60)})
  let verified = verify(trail.dir)
  check("fuzz entries chain verifies", verified.ok, verified.error)
  check("fuzz entry count", verified.entries == 300)
  database.closeDb()
  removeDir(dir)

# --- rpc framing ---------------------------------------------------------
block:
  let echo: Handler = proc(name: string, params: JsonNode): JsonNode =
    %*{"echo": name, "len": params.len}
  var responses = 0
  for _ in 0 ..< 2000:
    let line = randomText(80)
    let response = handleLine(line, echo)
    let parsed = parseJson(response)
    check("rpc always answers json", parsed.kind == JObject)
    check("rpc always marks jsonrpc", parsed["jsonrpc"].getStr == "2.0")
    if parsed.hasKey("result") or parsed.hasKey("error"):
      inc responses
  check("rpc answers every input", responses == 2000)

quit(finish())
