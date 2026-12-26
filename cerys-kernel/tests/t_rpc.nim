import std/[json, os, osproc, strutils]

import cerys_kernel/[bus, handoff, policy, rpc, sodium, ulid]

import ./helpers, ./receipts

let configured = getEnv("CERYS_APP_DAEMON", "")
let daemon = if configured.len > 0: configured else: "bin/cerysd"
if not fileExists(daemon):
  echo "skip: daemon not built (", daemon, ")"
  quit(0)

let dir = tempDir("rpc")
let socketPath = dir / "cerys-app.sock"
let stateDir = dir / "state"
let keypair = newKeypair()

var process = startProcess(absolutePath(daemon),
  args = @["--state-dir", stateDir, "--socket", socketPath,
           "--issuer", "human:test:" & keypair.publicKey],
  options = {})

var ready = false
for _ in 0 ..< 100:
  try:
    discard call(socketPath, "app.status", %*{})
    ready = true
    break
  except CatchableError:
    sleep(50)

check("daemon socket appears", ready)
if not ready:
  process.terminate()
  discard process.waitForExit()
  process.close()
  removeDir(dir)
  quit(finish())

let status = call(socketPath, "app.status", %*{})
check("status version", status["version"].getStr == "0.1.0")
check("status reports issuer", status["issuers"].getInt == 1)
check("status audit ok", status["audit_ok"].getBool)

let taskId = newUlid()
let envelope = newEnvelope("editor", "plugin:example", "request", taskId,
                           payload = %*{"method": "tool/run", "params": %*{"target": "example.com"}})
let published = call(socketPath, "bus.publish", %*{"envelope": envelope})
check("publish seq is 1", published["seq"].getInt == 1)

let polled = call(socketPath, "bus.poll", %*{"to": "plugin:example"})
check("poll sees envelope", polled["messages"].len == 1)
check("poll payload intact",
      polled["messages"][0]["payload"]["params"]["target"].getStr == "example.com")

let fetched = call(socketPath, "bus.get", %*{"id": envelope["id"].getStr})
check("get by id", fetched["id"].getStr == envelope["id"].getStr)

let auditAfter = call(socketPath, "audit.verify", %*{})
check("audit verifies over rpc", auditAfter["ok"].getBool, auditAfter["error"].getStr)

let recorded = call(socketPath, "audit.record",
  %*{"actor": "cerys", "action": "fs.write", "resource": "$WORKSPACE/x",
     "decision": "deny", "detail": %*{"why": "test"}})
check("audit record returns hash", recorded["hash"].getStr.startsWith("sha256:"))

# An invalid envelope is rejected, and the bus is unchanged.
var bad = envelope
bad["kind"] = %"bogus"
var rejected = false
try:
  discard call(socketPath, "bus.publish", %*{"envelope": bad})
except RpcError as e:
  rejected = true
  check("rejection is params error", e.code == InvalidParams, $e.code)
check("invalid envelope rejected", rejected)
check("bus unchanged", call(socketPath, "app.status", %*{})["envelopes"].getInt == 1)

# Unknown methods use the JSON-RPC error code.
var notFound = false
try:
  discard call(socketPath, "does.not.exist", %*{})
except RpcError as e:
  notFound = true
  check("unknown method code", e.code == MethodNotFound, $e.code)
check("unknown method rejected", notFound)

# Capability check over RPC: a human-signed token is honoured.
let token = issueToken(keypair.secretKey, "human:test", "cerys", "net.outbound",
                       "api.github.com:443", expires = "2999-01-01T00:00:00Z")
let allowed = call(socketPath, "policy.check",
  %*{"token": token, "subject": "cerys", "action": "net.outbound",
     "resource": "api.github.com:443"})
check("rpc policy allows", allowed["allowed"].getBool, allowed["reason"].getStr)

let denied = call(socketPath, "policy.check",
  %*{"token": token, "subject": "plugin:other", "action": "net.outbound",
     "resource": "api.github.com:443"})
check("rpc policy denies wrong subject", not denied["allowed"].getBool)

# Approval receipts over the daemon: request -> human signature -> one run.
let approvalTask = newUlid()
let command = @["/bin/echo", "rpc-handoff"]
let asked = call(socketPath, "approval.request",
  %*{"task": approvalTask, "action": "exec", "command": command,
     "requested_by": "cerys", "note": "rpc test"})
check("rpc approval request pending", asked["state"].getStr == "pending")
check("rpc approval binds the argv",
      asked["resource"].getStr.startsWith("exec:sha256:"))
check("rpc approval keeps the command visible",
      asked["detail"]["command"][1].getStr == "rpc-handoff")
check("status counts the pending request",
      call(socketPath, "app.status", %*{})["approvals_pending"].getInt == 1)

let approvalReceipt = signReceipt(keypair.secretKey, "human:test", asked, note = "ok")
let granted = call(socketPath, "approval.grant", %*{"receipt": approvalReceipt})
check("rpc approval grant settles", granted["state"].getStr == "approved",
      granted["state"].getStr)
check("rpc approval get finds the request",
      call(socketPath, "approval.get", %*{"id": asked["id"].getStr})["request"]["state"].getStr ==
      "approved")
check("rpc approval get finds the receipt",
      call(socketPath, "approval.get",
           %*{"id": approvalReceipt["id"].getStr})["receipt"]["id"].getStr ==
      approvalReceipt["id"].getStr)

let ran = call(socketPath, "task.run",
  %*{"receipt_id": approvalReceipt["id"].getStr, "task": approvalTask,
     "command": command, "subject": "cerys"})
check("rpc run allowed", ran["allowed"].getBool, $ran)
check("rpc run carries a sandbox result", ran["result"].kind == JObject, $ran)

let replayed = call(socketPath, "task.run",
  %*{"receipt_id": approvalReceipt["id"].getStr, "task": approvalTask,
     "command": command, "subject": "cerys"})
check("rpc reuses no receipt", not replayed["allowed"].getBool and
      "already used" in replayed["reason"].getStr, $replayed)

# The extra environment is part of the bound resource.
let envAsked = call(socketPath, "approval.request",
  %*{"task": newUlid(), "action": "exec", "command": @["/bin/sh", "-c", "true"],
     "env": {"MODE": "one"}, "requested_by": "cerys"})
let envReceipt = signReceipt(keypair.secretKey, "human:test", envAsked)
discard call(socketPath, "approval.grant", %*{"receipt": envReceipt})
let envSwapped = call(socketPath, "task.run",
  %*{"receipt_id": envReceipt["id"].getStr, "task": envAsked["task"].getStr,
     "command": @["/bin/sh", "-c", "true"], "env": {"MODE": "two"},
     "subject": "cerys"})
check("rpc env is bound to the receipt", not envSwapped["allowed"].getBool and
      "different" in envSwapped["reason"].getStr, $envSwapped)

let unchecked = call(socketPath, "approval.request",
  %*{"task": newUlid(), "action": "exec", "command": @["/bin/echo", "no"],
     "requested_by": "cerys"})
let unapproved = call(socketPath, "task.run",
  %*{"receipt_id": newUlid(), "task": unchecked["task"].getStr,
     "command": @["/bin/echo", "no"], "subject": "cerys"})
check("rpc refuses a run without a receipt", not unapproved["allowed"].getBool)

var networkRejected = false
try:
  discard call(socketPath, "task.run",
    %*{"receipt_id": newUlid(), "task": approvalTask, "command": command,
       "allow_network": true})
except RpcError as e:
  networkRejected = e.code == InvalidParams
check("rpc task.run refuses network", networkRejected)

# Scoped network execution over the daemon (ADR-0013): the human sees the raw
# declaration, the resource binds it, and one receipted run needs one token.
let netTask = newUlid()
let netCommand = @["/bin/echo", "net-rpc"]
let netEgress = @["crt.sh:443"]
let netRate = "10/min"
let netScope = %*{"kind": "domain", "value": "scan.example",
                  "include_subdomains": true}
let netAsked = call(socketPath, "approval.request", %*{
  "task": netTask, "action": "net.outbound", "command": netCommand,
  "egress": netEgress, "rate": netRate, "scope": netScope,
  "requested_by": "plugin:example", "note": "rpc net"})
check("rpc net approval binds the declaration",
      netAsked["resource"].getStr ==
      netResource(netCommand, newJObject(), netEgress, netRate, netScope),
      netAsked["resource"].getStr)
check("rpc net approval shows the raw command",
      netAsked["detail"]["command"][1].getStr == "net-rpc")
check("rpc net approval shows the raw egress",
      netAsked["detail"]["egress"][0].getStr == "crt.sh:443")
check("rpc net approval shows the rate",
      netAsked["detail"]["rate"].getStr == netRate)
check("rpc net approval shows the scope",
      netAsked["detail"]["scope"]["value"].getStr == "scan.example")

var wildcardEgressRejected = false
try:
  discard call(socketPath, "approval.request", %*{
    "task": newUlid(), "action": "net.outbound", "command": netCommand,
    "egress": @["*.crt.sh:443"], "rate": netRate, "scope": netScope,
    "requested_by": "plugin:example"})
except RpcError as e:
  wildcardEgressRejected = e.code == InvalidParams
check("rpc net approval refuses wildcard egress", wildcardEgressRejected)

var netCapabilityRejected = false
try:
  discard call(socketPath, "approval.request", %*{
    "task": newUlid(), "action": "net.outbound", "command": netCommand,
    "egress": netEgress, "rate": netRate, "scope": netScope,
    "capability": "cap_01ARZ3NDEKTSV4RRFFQ69G5FAV",
    "requested_by": "plugin:example"})
except RpcError as e:
  netCapabilityRejected = e.code == InvalidParams
check("rpc net approval refuses a receipt capability", netCapabilityRejected)

let netToken = issueToken(keypair.secretKey, "human:test", "plugin:example",
                          "net.outbound", "crt.sh:443", uses = 1,
                          expires = "2999-01-01T00:00:00Z")
let netReceipt = signReceipt(keypair.secretKey, "human:test", netAsked)
discard call(socketPath, "approval.grant", %*{"receipt": netReceipt})
let netRan = call(socketPath, "task.run_net", %*{
  "receipt_id": netReceipt["id"].getStr, "task": netTask,
  "command": netCommand, "egress": netEgress, "rate": netRate,
  "scope": netScope, "capability": [netToken], "subject": "plugin:example"})
check("rpc task.run_net is allowed", netRan["allowed"].getBool, $netRan)
check("rpc task.run_net runs the stub", netRan["allowed"].getBool and
      netRan["result"]["returncode"].getInt == 0, $netRan)

var netSwitchRejected = false
try:
  discard call(socketPath, "task.run_net", %*{
    "receipt_id": netReceipt["id"].getStr, "task": netTask,
    "command": netCommand, "egress": netEgress, "rate": netRate,
    "scope": netScope, "capability": [netToken], "subject": "plugin:example",
    "allow_network": true})
except RpcError as e:
  netSwitchRejected = e.code == InvalidParams
check("rpc task.run_net refuses a caller-set network switch", netSwitchRejected)

let netReplay = call(socketPath, "task.run_net", %*{
  "receipt_id": netReceipt["id"].getStr, "task": netTask,
  "command": netCommand, "egress": netEgress, "rate": netRate,
  "scope": netScope, "capability": [netToken], "subject": "plugin:example"})
check("rpc task.run_net cannot replay a receipt",
      not netReplay["allowed"].getBool and
      "already used" in netReplay["reason"].getStr, $netReplay)

let postRunAudit = call(socketPath, "audit.verify", %*{})
check("audit verifies after the approval flow", postRunAudit["ok"].getBool,
      postRunAudit["error"].getStr)

# Artifacts: content-addressed storage over the daemon.
let stored = call(socketPath, "artifact.put",
  %*{"content": "hello artifact", "mime": "text/plain",
     "sensitivity": "internal", "origin": {"app": "editor"},
     "title": "rpc artifact"})
check("artifact id is a hash", stored["id"].getStr.startsWith("sha256:"))
let loaded = call(socketPath, "artifact.get", %*{"id": stored["id"].getStr})
check("artifact round-trips", loaded["content"].getStr == "hello artifact")
check("artifact keeps its mime", loaded["artifact"]["mime"].getStr == "text/plain")
check("status counts artifacts",
      call(socketPath, "app.status", %*{})["artifacts"].getInt == 1)

# The entity graph: entities and edges over the daemon (ADR-0012).
let sourceArtifact = stored["id"].getStr
let domainPut = call(socketPath, "entity.put", %*{
  "entity": %*{"kind": "domain", "id": "domain:example.com",
               "label": "Example Domain", "confidence": 0.6},
  "sources": [sourceArtifact], "sensitivity": "internal", "task": newUlid()})
check("rpc entity.put stores the entity", domainPut["id"].getStr == "domain:example.com")
check("rpc entity.put merges the source list", domainPut["sources"].len == 1)
check("rpc entity.put publishes", domainPut["published"].getBool)

discard call(socketPath, "entity.put", %*{
  "entity": %*{"kind": "host", "id": "host:www.example.com",
               "label": "Web Front", "confidence": 0.8},
  "task": newUlid()})
discard call(socketPath, "entity.put", %*{
  "entity": %*{"kind": "ip", "id": "ip:203.0.113.10", "label": "203.0.113.10"},
  "task": newUlid()})

let edgePut = call(socketPath, "entity.link", %*{
  "edge": %*{"from": "domain:example.com", "relation": "has_host",
             "to": "host:www.example.com", "confidence": 0.9,
             "sources": [sourceArtifact]},
  "task": newUlid()})
check("rpc entity.link stores the edge", edgePut["relation"].getStr == "has_host")
check("rpc entity.link publishes", edgePut["published"].getBool)
discard call(socketPath, "entity.link", %*{
  "edge": %*{"from": "host:www.example.com", "relation": "resolves_to",
             "to": "ip:203.0.113.10", "confidence": 0.9},
  "task": newUlid()})

let fetchedEntity = call(socketPath, "entity.get", %*{"id": "domain:example.com"})
check("rpc entity.get returns the entity",
      fetchedEntity["label"].getStr == "Example Domain")
check("rpc entity.get returns its sources", fetchedEntity["sources"].len == 1)
let listedEntities = call(socketPath, "entity.list", %*{"kind": "domain"})
check("rpc entity.list filters by kind", listedEntities["entities"].len == 1)
let graph = call(socketPath, "entity.neighbors",
                 %*{"id": "domain:example.com", "depth": 2})
check("rpc entity.neighbors walks two hops", graph["nodes"].len == 3)
check("rpc entity.neighbors returns both edges", graph["edges"].len == 2)
let graphStatus = call(socketPath, "app.status", %*{})
check("rpc status counts entities", graphStatus["entities"].getInt == 3)
check("rpc status counts edges", graphStatus["edges"].getInt == 2)

var sawGraphEvent = false
for message in call(socketPath, "bus.poll",
                    %*{"to": "cerys", "after": 0})["messages"]:
  if message["payload"]["topic"].getStr == "graph.entity":
    sawGraphEvent = true
check("rpc bus delivers graph events", sawGraphEvent)

var danglingRefused = false
try:
  discard call(socketPath, "entity.link", %*{
    "edge": %*{"from": "domain:example.com", "relation": "resolves_to",
               "to": "ip:198.51.100.7"}})
except RpcError as e:
  danglingRefused = e.code == InvalidParams and "endpoint does not exist" in e.msg
check("rpc entity.link refuses a missing endpoint", danglingRefused)

var deleteRefused = false
try:
  discard call(socketPath, "entity.delete", %*{"id": "domain:example.com"})
except RpcError as e:
  deleteRefused = e.code == MethodNotFound
check("rpc entity.delete does not exist", deleteRefused)

var rpcAuditText = ""
for kind, path in walkDir(stateDir / "audit"):
  if kind == pcFile:
    rpcAuditText.add(readFile(path))
check("rpc audit never stores an entity label", "Example Domain" notin rpcAuditText)
check("rpc audit never stores a raw egress host", "crt.sh" notin rpcAuditText)
check("rpc audit never stores a raw net scope", "scan.example" notin rpcAuditText)
check("rpc audit never stores the raw net argv", "net-rpc" notin rpcAuditText)
check("rpc audit verifies after graph writes",
      call(socketPath, "audit.verify", %*{})["ok"].getBool)

process.terminate()
discard process.waitForExit()
process.close()
removeDir(dir)
quit(finish())
