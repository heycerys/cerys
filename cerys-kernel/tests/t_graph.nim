import std/[json, os, sets, strutils]

import cerys_kernel/[audit, bus, db, graph, ulid]

import ./helpers

let dir = tempDir("graph")
let database = openDb(dir / "cerys-app.db")
let trail = openAudit(database, dir / "audit")
let messageBus = openBus(database)
let store = openGraph(database, trail, messageBus)

proc expectError(name: string, body: proc(), fragment: string) =
  try:
    body()
    check(name, false, "expected an error")
  except CatchableError as e:
    check(name, fragment in e.msg, e.msg)

let taskId = newUlid()
let artifact = "sha256:" & repeat('a', 64)
let artifact2 = "sha256:" & repeat('b', 64)

# --- entities ---------------------------------------------------------------
let domain = %*{
  "kind": "domain", "id": "domain:example.com", "label": "Example Domain",
  "confidence": 0.6, "sources": [artifact]
}
let first = store.put(domain, task = taskId)
check("put stores the id", first["id"].getStr == "domain:example.com")
check("put stores the kind", first["kind"].getStr == "domain")
check("put stores the label", first["label"].getStr == "Example Domain")
check("put stores confidence", first["confidence"].getFloat == 0.6)
check("put defaults sensitivity", first["sensitivity"].getStr == "internal")
check("put records the source", first["sources"].len == 1 and
      first["sources"][0].getStr == artifact)
check("put publishes", first["published"].getBool)
check("put stamps created", first["created"].getStr.len >= 19)
check("put stamps updated", first["updated"].getStr == first["created"].getStr)

let host = %*{
  "kind": "host", "id": "host:www.example.com", "label": "Front Door",
  "confidence": 0.8
}
let hostRecord = store.put(host, sources = @[artifact], task = taskId)
check("put accepts an explicit source list", hostRecord["sources"].len == 1)

let ip = %*{
  "kind": "ip", "id": "ip:203.0.113.10", "label": "203.0.113.10"
}
discard store.put(ip, task = taskId)

# Merge: union sources, max confidence, no lowering, escalate sensitivity.
let merged = store.put(%*{
  "kind": "domain", "id": "domain:example.com", "label": "Example Domain",
  "confidence": 0.9, "sources": [artifact2]
}, sensitivity = "private", task = taskId)
check("upsert takes the higher confidence", merged["confidence"].getFloat == 0.9)
var mergedSources = initHashSet[string]()
for source in merged["sources"]:
  mergedSources.incl(source.getStr)
check("upsert unions sources", mergedSources.len == 2 and
      artifact in mergedSources and artifact2 in mergedSources)
check("upsert escalates sensitivity", merged["sensitivity"].getStr == "private")
check("upsert keeps the first created", merged["created"].getStr == first["created"].getStr)
check("upsert refreshes updated", merged["updated"].getStr >= first["updated"].getStr)

let lowered = store.put(%*{
  "kind": "domain", "id": "domain:example.com", "label": "Stale Label",
  "confidence": 0.1
}, sensitivity = "public", task = taskId)
check("upsert never lowers confidence", lowered["confidence"].getFloat == 0.9)
check("upsert keeps the higher-confidence label", lowered["label"].getStr == "Example Domain")
check("upsert never relaxes sensitivity", lowered["sensitivity"].getStr == "private")

# --- refusals ---------------------------------------------------------------
expectError("put refuses a malformed id",
            proc () = discard store.put(%*{"kind": "domain", "id": "Example Domain",
                                           "label": "x"}),
            "not an entity id")
expectError("put refuses a kind that contradicts its id",
            proc () = discard store.put(%*{"kind": "host", "id": "domain:evil.example",
                                           "label": "evil"}),
            "kind does not match")
expectError("put refuses an unknown sensitivity",
            proc () = discard store.put(%*{"kind": "org", "id": "org:acme",
                                           "label": "Acme"},
                                        sensitivity = "top-secret"),
            "invalid sensitivity")
expectError("put refuses a contract-invalid entity",
            proc () = discard store.put(%*{"kind": "domain", "id": "domain:example.com"}),
            "schema")
expectError("get refuses a malformed id",
            proc () = discard store.get("not an id"),
            "not an entity id")
check("get returns null for an unknown id", store.get("domain:missing.example").kind == JNull)
expectError("list refuses an unknown kind",
            proc () = discard store.list(kind = "planet"),
            "unknown entity kind")

# --- edges ------------------------------------------------------------------
let edge = %*{
  "from": "domain:example.com", "relation": "has_host",
  "to": "host:www.example.com", "confidence": 0.7, "sources": [artifact]
}
let linked = store.link(edge, task = taskId)
check("link stores from", linked["from"].getStr == "domain:example.com")
check("link stores relation", linked["relation"].getStr == "has_host")
check("link stores to", linked["to"].getStr == "host:www.example.com")
check("link stores confidence", linked["confidence"].getFloat == 0.7)
check("link stores sources", linked["sources"].len == 1)
check("link publishes", linked["published"].getBool)

let relinked = store.link(%*{
  "from": "domain:example.com", "relation": "has_host",
  "to": "host:www.example.com", "confidence": 0.95, "sources": [artifact2]
}, task = taskId)
check("link is idempotent on the triple", store.countEdges() == 1)
check("link takes the higher confidence", relinked["confidence"].getFloat == 0.95)
check("link unions sources", relinked["sources"].len == 2)

discard store.link(%*{"from": "host:www.example.com", "relation": "resolves_to",
                      "to": "ip:203.0.113.10", "confidence": 0.9}, task = taskId)
check("two edges exist", store.countEdges() == 2)

expectError("link refuses a missing endpoint",
            proc () = discard store.link(%*{"from": "domain:example.com",
                                           "relation": "resolves_to",
                                           "to": "ip:198.51.100.7"}),
            "endpoint does not exist")
expectError("link refuses a malformed relation",
            proc () = discard store.link(%*{"from": "domain:example.com",
                                           "relation": "Has Host",
                                           "to": "host:www.example.com"}),
            "schema")
expectError("link refuses a relation that is too short",
            proc () = discard store.link(%*{"from": "domain:example.com",
                                           "relation": "x",
                                           "to": "host:www.example.com"}),
            "schema")
check("refused links did not land", store.countEdges() == 2)

# --- traversal --------------------------------------------------------------
let oneHop = store.neighbors("domain:example.com", depth = 1)
check("neighbors includes the root", oneHop["nodes"][0]["id"].getStr == "domain:example.com")
check("one hop returns two nodes", oneHop["nodes"].len == 2)
check("one hop returns one edge", oneHop["edges"].len == 1)
check("one hop is not truncated", not oneHop["truncated"].getBool)

let twoHop = store.neighbors("domain:example.com", depth = 2)
check("two hops return three nodes", twoHop["nodes"].len == 3)
check("two hops return two edges", twoHop["edges"].len == 2)
var sawIp = false
for node in twoHop["nodes"]:
  if node["id"].getStr == "ip:203.0.113.10": sawIp = true
check("two hops reach the ip", sawIp)

let reverse = store.neighbors("ip:203.0.113.10", depth = 1)
check("traversal follows edges in both directions", reverse["nodes"].len == 2)
check("reverse traversal finds the host",
      reverse["edges"][0]["from"].getStr == "host:www.example.com")

let limited = store.neighbors("domain:example.com", depth = 2, limit = 1)
check("limit caps returned edges", limited["edges"].len == 1)
check("limit reports truncation", limited["truncated"].getBool)

expectError("neighbors refuses an unknown root",
            proc () = discard store.neighbors("domain:missing.example"),
            "no such entity")
expectError("neighbors refuses depth zero",
            proc () = discard store.neighbors("domain:example.com", depth = 0),
            "depth must be")

# --- listing ----------------------------------------------------------------
check("list returns every entity", store.list(limit = 10).len == 3)
check("list filters by kind", store.list(kind = "domain").len == 1)
check("list orders by id", store.list(limit = 10)[0]["id"].getStr == "domain:example.com")
check("counts agree", store.countEntities() == 3 and store.countEdges() == 2)

# --- audit ------------------------------------------------------------------
var actions = initHashSet[string]()
var putDetailChecked = false
for row in trail.entries(1000):
  actions.incl(row["action"].getStr)
  if row["action"].getStr == "entity.put" and not putDetailChecked:
    let detail = parseJson(row["detail"].getStr)
    check("audit detail carries the kind", detail["kind"].getStr == "domain")
    check("audit detail carries the source count", detail.hasKey("sources"))
    check("audit detail omits the label", not detail.hasKey("label"))
    putDetailChecked = true
check("put is audited", "entity.put" in actions)
check("link is audited", "entity.link" in actions)

var auditText = ""
for kind, path in walkDir(dir / "audit"):
  if kind == pcFile:
    auditText.add(readFile(path))
check("no label appears in the audit trail", "Front Door" notin auditText)
check("the audit trail chain verifies", verify(dir / "audit").ok)

# --- bus --------------------------------------------------------------------
let events = messageBus.fetch("cerys", 0, 1000)
var entityEvents = 0
var edgeEvents = 0
for envelope in events:
  if envelope["kind"].getStr != "event":
    continue
  let topic = envelope["payload"]["topic"].getStr
  if topic == "graph.entity":
    inc entityEvents
    check("entity events come from the core", envelope["from"].getStr == "cerys-kernel")
    check("entity events are broadcasts", envelope["to"].getStr == "broadcast")
    check("entity event data carries the entity",
          envelope["payload"]["data"]["entity"]["id"].getStr.len > 0)
    check("entity event data carries the task",
          envelope["payload"]["data"]["task"].kind == JString)
  elif topic == "graph.edge":
    inc edgeEvents
    let relation = envelope["payload"]["data"]["edge"]["relation"].getStr
    check("edge event data carries the edge", relation in ["has_host", "resolves_to"])
check("one entity event per put", entityEvents == 5)
check("one edge event per link", edgeEvents == 3)

# --- publish failure is not a write failure ---------------------------------
let otherDb = openDb(dir / "no-bus.db")
let broken = Graph(db: database, audit: trail, bus: Bus(db: otherDb))
let lonely = broken.put(%*{"kind": "org", "id": "org:acme", "label": "Acme"})
check("a publish failure still stores", lonely["id"].getStr == "org:acme")
check("a publish failure reports published:false", not lonely["published"].getBool)
check("the stored entity is readable", store.get("org:acme")["kind"].getStr == "org")

var publishFailed = false
for row in trail.entries(1000):
  if row["action"].getStr == "entity.publish" and row["decision"].getStr == "deny":
    publishFailed = true
check("a publish failure is audited", publishFailed)
check("the chain still verifies after a publish failure", verify(dir / "audit").ok)

otherDb.closeDb()
database.closeDb()
removeDir(dir)
quit(finish())
