## Contract fixture tests (Nim side).
##
## Runs the same fixtures as contracts/tests/test_contracts.py: every valid
## fixture must validate and parse; every invalid fixture must be rejected.
##
##   nim c -r --mm:orc --path:bindings/nim/cerys_contracts \
##       bindings/nim/cerys_contracts/tests/t_contracts.nim

import std/[json, os, strutils]

import cerys_contracts

var passed = 0
var failed = 0

proc check(name: string, condition: bool, detail = "") =
  if condition:
    inc passed
  else:
    inc failed
    echo "not ok - ", name, (if detail.len > 0: ": " & detail else: "")

proc rejected(name: string, body: proc()) =
  try:
    body()
    check(name, false, "expected ContractError, none raised")
  except ContractError:
    check(name, true)
  except CatchableError as e:
    check(name, false, "wrong error type: " & e.msg)

proc fixtureKind(filename: string): tuple[name: string, valid: bool] =
  let base = filename.split('.')[0]
  result.name = base
  result.valid = filename.startsWith("valid") or filename.contains(".valid")

proc validateFixture(schema, path: string, defName: string, data: JsonNode) =
  if schema == "primitives":
    validateDef(data, "primitives", "/$defs/" & defName)
  else:
    validate(data, schema)

proc main() =
  let fixtures = contractsDir() / "fixtures"
  check("fixtures directory exists", dirExists(fixtures), fixtures)

  var validCount = 0
  var invalidCount = 0

  for schema in ["manifest", "bus", "primitives", "capability"]:
    let dir = fixtures / schema
    check("fixture group " & schema, dirExists(dir), dir)
    for kind, path in walkDir(dir):
      if kind != pcFile or not path.endsWith(".json"):
        continue
      let filename = extractFilename(path)
      let (defName, expectValid) = fixtureKind(filename)
      let data = parseFile(path)
      if expectValid:
        inc validCount
      else:
        inc invalidCount
      let label = schema & "/" & filename
      if expectValid:
        try:
          validateFixture(schema, path, defName, data)
          check(label, true)
        except ContractError as e:
          check(label, false, e.msg)
      else:
        let schemaName = schema
        let filePath = path
        let fixtureDef = defName
        rejected(label, proc() = validateFixture(schemaName, filePath, fixtureDef, data))

  check("both polarities present", validCount > 0 and invalidCount > 0,
        "valid=" & $validCount & " invalid=" & $invalidCount)

  # Typed parsing round-trips.
  let manifest = parseFile(fixtures / "manifest" / "valid-full.json")
  let m = parseManifest(manifest)
  check("manifest name", m.name == "example-lookup")
  check("manifest network deny", m.network.isSome and m.network.get.deny.isSome)
  check("manifest permissions", m.permissions.get.max_runtime_s.get == 600)
  validate(toJson(m), "manifest")
  check("manifest round-trip reparses", parseManifest(toJson(m)).entrypoint == m.entrypoint)

  let bus = parseFile(fixtures / "bus" / "valid-request.json")
  let envelope = parseBusEnvelope(bus)
  check("bus from keyword field", envelope.fromField == "cerys")
  check("bus task parent is none", envelope.task.parent.isNone)
  check("bus capability carried", envelope.capability.get == "cap_6TM0DYNHB6HM3H9AARDV72W64T")
  validate(toJson(envelope), "bus")

  let cap = parseCapabilityToken(parseFile(fixtures / "capability" / "valid.json"))
  check("capability issuer is human", cap.issued_by == "human:owner")
  check("capability revoked_at null is none", cap.revoked_at.isNone)
  check("capability constraints", cap.constraints.get.uses.get == 5)

  let artifact = parseArtifact(parseFile(fixtures / "primitives" / "Artifact.valid.json"))
  check("artifact content address", artifact.id.startsWith("sha256:"))
  check("artifact origin", artifact.origin.get.app == "example-app")

  let edge = parseEntityEdge(parseFile(fixtures / "primitives" / "EntityEdge.valid.json"))
  check("edge from keyword field", edge.fromField == "domain:example.com")
  check("edge relation", edge.relation == "has_host")
  check("edge target", edge.to == "host:www.example.com")
  check("edge confidence", edge.confidence.get == 0.9)
  check("edge sources", edge.sources.get.len == 1)
  validateDef(toJson(edge), "primitives", "/$defs/EntityEdge")

  let task = parseTaskObject(parseFile(fixtures / "primitives" / "TaskObject.valid.json"))
  check("task checkpoints", task.checkpoints.get.len == 2)
  check("task approval is human", task.approvals.get[0].approved_by == "human:owner")

  # Explicit semantic rejections beyond fixture files.
  var selfIssued = %*{
    "id": "cap_6TM0DYNHB6HM3H9AARDV72W64T",
    "subject": "cerys",
    "action": "exec",
    "resource": "$WORKSPACE",
    "issued_by": "cerys",
    "issued_at": "2026-11-30T12:00:00Z",
    "signature": "ed25519:ZmFrZQ=="
  }
  rejected("capability rejects self-issued token", proc() = validate(selfIssued, "capability"))

  # Canonical JSON: key order independent, UTF-8 preserved.
  check("canonical json ignores key order",
        canonicalJson(%*{"b": 1, "a": %*{"y": 2, "x": [3, 4]}}) ==
        canonicalJson(%*{"a": %*{"x": [3, 4], "y": 2}, "b": 1}))
  check("canonical json is compact",
        canonicalJson(%*{"a": 1, "z": "cerys"}) == "{\"a\":1,\"z\":\"cerys\"}")

  echo "passed: ", passed, "  failed: ", failed
  if failed > 0:
    quit(1)

when isMainModule:
  main()
