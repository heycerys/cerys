## The kernel-owned entity graph (ADR-0012).
##
## Entities and edges live in `cerys-app.db` beside the bus, audit trail index and
## artifacts. Storage is the authority; the bus event is a notification. Every
## mutation is audited without the label, and there is deliberately no delete
## path: retention follows the task/artifact that produced the claim.

import std/[algorithm, json, sets, strutils]

import cerys_contracts

import ./audit, ./bus, ./db, ./sealed, ./timefmt, ./ulid

type
  GraphError* = object of CatchableError

  Graph* = ref object
    db*: Db
    audit*: AuditLog
    bus*: Bus
    stateKeyPath*: string
    keyfilePath*: string

const
  DefaultLimit* = 100
  MaxLimit* = 1000
  MaxDepth* = 8
  MaxIdLen* = 512

  Kinds* = ["host", "ip", "domain", "service", "url", "person", "org",
            "credential", "vuln", "file", "other"]
  Sensitivities* = ["public", "internal", "private", "secret"]

  Schema = """
CREATE TABLE IF NOT EXISTS entities (
  id          TEXT PRIMARY KEY,
  kind        TEXT NOT NULL,
  label       TEXT NOT NULL,
  confidence  REAL NOT NULL,
  sensitivity TEXT NOT NULL,
  created     TEXT NOT NULL,
  updated     TEXT NOT NULL,
  sealed      INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS entity_sources (
  entity_id TEXT NOT NULL REFERENCES entities(id),
  source    TEXT NOT NULL,
  added_at  TEXT NOT NULL,
  PRIMARY KEY (entity_id, source)
);
CREATE TABLE IF NOT EXISTS edges (
  src        TEXT NOT NULL REFERENCES entities(id),
  relation   TEXT NOT NULL,
  dst        TEXT NOT NULL REFERENCES entities(id),
  confidence REAL NOT NULL,
  created    TEXT NOT NULL,
  PRIMARY KEY (src, relation, dst)
);
CREATE TABLE IF NOT EXISTS edge_sources (
  src       TEXT NOT NULL,
  relation  TEXT NOT NULL,
  dst       TEXT NOT NULL,
  source    TEXT NOT NULL,
  added_at  TEXT NOT NULL,
  PRIMARY KEY (src, relation, dst, source),
  FOREIGN KEY (src, relation, dst) REFERENCES edges(src, relation, dst)
);
CREATE INDEX IF NOT EXISTS idx_entities_kind ON entities(kind);
CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst);
"""

proc validEntityId*(id: string): bool =
  ## `<kind>:<value>` with a lowercase prefix and no control characters.
  ## Values may contain spaces, slashes and further colons; the projection
  ## boundary is responsible for not putting raw PII in them (ADR-0012).
  if id.len < 3 or id.len > MaxIdLen:
    return false
  let separator = id.find(':')
  if separator < 1:
    return false
  if id[0] notin {'a' .. 'z'}:
    return false
  for i in 0 ..< separator:
    if id[i] notin {'a' .. 'z', '0' .. '9', '_'}:
      return false
  if separator + 1 >= id.len:
    return false
  for i in separator + 1 ..< id.len:
    if id[i] < ' ' or id[i] == '\x7f':
      return false
  true

proc validRelation*(relation: string): bool =
  ## Matches the contract pattern `^[a-z][a-z0-9_]{1,63}$`.
  if relation.len < 2 or relation.len > 64:
    return false
  if relation[0] notin {'a' .. 'z'}:
    return false
  for i in 1 ..< relation.len:
    if relation[i] notin {'a' .. 'z', '0' .. '9', '_'}:
      return false
  true

proc idPrefix(id: string): string =
  let separator = id.find(':')
  if separator < 0: "" else: id[0 ..< separator]

proc kindMatchesId(kind, id: string): bool =
  ## `other` is the escape hatch for kinds the contract does not name yet
  ## (e.g. `netblock:`); every other kind must match its id prefix.
  if kind == "other":
    return idPrefix(id).len > 0
  idPrefix(id) == kind

proc sensitivityRank(sensitivity: string): int =
  for i, value in Sensitivities:
    if value == sensitivity:
      return i
  -1

proc maxSensitivity(a, b: string): string =
  if sensitivityRank(a) >= sensitivityRank(b): a else: b

proc openGraph*(db: Db, audit: AuditLog, bus: Bus,
                  stateKeyPath = "", keyfilePath = ""): Graph =
  db.exec(Schema)
  try:
    db.exec("ALTER TABLE entities ADD COLUMN sealed INTEGER NOT NULL DEFAULT 0")
  except DbError:
    discard
  Graph(db: db, audit: audit, bus: bus,
          stateKeyPath: stateKeyPath, keyfilePath: keyfilePath)

proc activeKey(store: Graph): string =
  activeKey(store.stateKeyPath)

proc locked(store: Graph): bool =
  keyLocked(store.keyfilePath, store.stateKeyPath)

proc sealedRow(row: JsonNode): bool =
  row.kind == JObject and row.hasKey("sealed") and
    row["sealed"].kind == JInt and row["sealed"].getInt == 1

proc labelFromRow(store: Graph, row: JsonNode): string =
  let stored = row["label"].getStr
  if not sealedRow(row):
    return stored
  let key = store.activeKey()
  if key.len == 0:
    raise newException(GraphError,
      "entity labels are encrypted and the state is locked")
  try:
    openText(stored, key)
  except SealedTextError as exc:
    raise newException(GraphError, "entity label is not authentic: " & exc.msg)

proc countEntities*(store: Graph): int64 =
  store.db.scalarInt("SELECT COUNT(*) AS n FROM entities")

proc countEdges*(store: Graph): int64 =
  store.db.scalarInt("SELECT COUNT(*) AS n FROM edges")

proc sourcesFor(db: Db, id: string): seq[string] =
  for row in db.query(
      "SELECT source FROM entity_sources WHERE entity_id = ? ORDER BY source",
      [vText(id)]):
    result.add(row["source"].getStr)

proc edgeSourcesFor(db: Db, src, relation, dst: string): seq[string] =
  for row in db.query(
      """SELECT source FROM edge_sources
         WHERE src = ? AND relation = ? AND dst = ? ORDER BY source""",
      [vText(src), vText(relation), vText(dst)]):
    result.add(row["source"].getStr)

proc rowToEntity(store: Graph, row: JsonNode): JsonNode =
  %*{
    "id": row["id"],
    "kind": row["kind"],
    "label": store.labelFromRow(row),
    "confidence": row["confidence"],
    "sensitivity": row["sensitivity"],
    "sources": sourcesFor(store.db, row["id"].getStr),
    "created": row["created"],
    "updated": row["updated"]
  }

proc rowToEdge(db: Db, row: JsonNode): JsonNode =
  %*{
    "from": row["src"],
    "relation": row["relation"],
    "to": row["dst"],
    "confidence": row["confidence"],
    "sources": edgeSourcesFor(db, row["src"].getStr, row["relation"].getStr,
                              row["dst"].getStr),
    "created": row["created"]
  }

proc get*(store: Graph, id: string): JsonNode =
  if not validEntityId(id):
    raise newException(GraphError, "not an entity id: " & id)
  let row = store.db.queryOne("SELECT * FROM entities WHERE id = ?", [vText(id)])
  if row.kind == JNull:
    newJNull()
  else:
    rowToEntity(store, row)

proc getEdge*(store: Graph, src, relation, dst: string): JsonNode =
  let row = store.db.queryOne(
    "SELECT * FROM edges WHERE src = ? AND relation = ? AND dst = ?",
    [vText(src), vText(relation), vText(dst)])
  if row.kind == JNull:
    newJNull()
  else:
    rowToEdge(store.db, row)

proc list*(store: Graph, kind = "", limit = DefaultLimit): seq[JsonNode] =
  if kind.len > 0 and kind notin Kinds:
    raise newException(GraphError, "unknown entity kind: " & kind)
  let capped = max(1, min(limit, MaxLimit))
  let rows =
    if kind.len > 0:
      store.db.query("SELECT * FROM entities WHERE kind = ? ORDER BY id LIMIT ?",
                     [vText(kind), vInt(capped)])
    else:
      store.db.query("SELECT * FROM entities ORDER BY id LIMIT ?", [vInt(capped)])
  for row in rows:
    result.add(rowToEntity(store, row))

proc mergeSources(entity: JsonNode, extra: seq[string]): seq[string] =
  var seen = initHashSet[string]()
  if entity.hasKey("sources") and entity["sources"].kind == JArray:
    for item in entity["sources"]:
      if item.kind == JString and item.getStr.len > 0 and item.getStr notin seen:
        seen.incl(item.getStr)
        result.add(item.getStr)
  for source in extra:
    if source.len == 0:
      raise newException(GraphError, "source ids must not be empty")
    if source notin seen:
      seen.incl(source)
      result.add(source)
  result.sort()

proc validateEntity*(entity: JsonNode) =
  ## Contract validation plus the entity id/kind rules.
  if entity == nil or entity.kind != JObject:
    raise newException(GraphError, "entity object required")
  try:
    validateDef(entity, "primitives", "/$defs/EntityRef")
  except ContractError as e:
    raise newException(GraphError, "schema: " & e.msg)
  let id = entity["id"].getStr
  if not validEntityId(id):
    raise newException(GraphError, "not an entity id: " & id)
  if not kindMatchesId(entity["kind"].getStr, id):
    raise newException(GraphError, "entity kind does not match its id prefix: " & id)

proc validateEdge*(edge: JsonNode) =
  ## Contract validation plus the entity id/relation rules. Endpoint existence
  ## is checked inside the write transaction, not here.
  if edge == nil or edge.kind != JObject:
    raise newException(GraphError, "edge object required")
  try:
    validateDef(edge, "primitives", "/$defs/EntityEdge")
  except ContractError as e:
    raise newException(GraphError, "schema: " & e.msg)
  for key in ["from", "to"]:
    let id = edge[key].getStr
    if not validEntityId(id):
      raise newException(GraphError, "not an entity id: " & id)
  if not validRelation(edge["relation"].getStr):
    raise newException(GraphError, "invalid relation: " & edge["relation"].getStr)

proc confidenceOf(node: JsonNode): float =
  if node.hasKey("confidence") and node["confidence"].kind != JNull:
    node["confidence"].getFloat
  else:
    0.0

proc publishBestEffort(store: Graph, topic: string, data: JsonNode,
                       task: string): bool =
  ## Storage already committed. A publish failure is audited and reported, not
  ## turned into a failed write (ADR-0012).
  try:
    let envelope = newEnvelope("cerys-kernel", "broadcast", "event", task,
                               payload = %*{"topic": topic, "data": data})
    discard store.bus.publish(envelope)
    result = true
  except CatchableError as e:
    discard store.audit.record("cerys-kernel", "entity.publish", topic, "deny", "",
                               task, %*{"error": e.msg})
    result = false

proc put*(store: Graph, entity: JsonNode, sources: seq[string] = @[],
          sensitivity = "internal", task = ""): JsonNode =
  ## Upsert one entity: union sources, take max confidence, never lower it,
  ## never change the kind, and escalate sensitivity rather than relaxing it.
  validateEntity(entity)
  if sensitivity notin Sensitivities:
    raise newException(GraphError, "invalid sensitivity: " & sensitivity)
  if store.locked():
    raise newException(GraphError,
      "entity labels are encrypted and the state is locked")
  let id = entity["id"].getStr
  let kind = entity["kind"].getStr
  let incomingLabel = entity["label"].getStr
  let incomingConfidence = confidenceOf(entity)
  let sourceList = mergeSources(entity, sources)
  let now = nowIso()
  let eventTask = if task.len > 0: task else: newUlid()
  let key = store.activeKey()
  if key.len == 0 and store.db.scalarInt(
      "SELECT COUNT(*) AS n FROM entities WHERE sealed = 1") > 0:
    raise newException(GraphError,
      "graph has sealed labels but no state key; restore the wrapped keyfile")
  let sealed = key.len > 0

  store.db.transaction(proc() =
    let existing = store.db.queryOne("SELECT * FROM entities WHERE id = ?",
                                     [vText(id)])
    if existing.kind == JObject:
      if existing["kind"].getStr != kind:
        raise newException(GraphError, "entity kind is immutable: " & id)
      if sealed and not sealedRow(existing):
        raise newException(GraphError,
          "entity label is stored in plaintext; run the explicit state migration")
      let storedConfidence = existing["confidence"].getFloat
      let existingLabel = store.labelFromRow(existing)
      let label = if incomingConfidence >= storedConfidence:
                    incomingLabel
                  else:
                    existingLabel
      let effective = max(incomingConfidence, storedConfidence)
      let sensitivityMax = maxSensitivity(sensitivity,
                                          existing["sensitivity"].getStr)
      store.db.exec(
        """UPDATE entities SET label = ?, confidence = ?, sensitivity = ?,
           updated = ?, sealed = ? WHERE id = ?""",
        [vText(if sealed: sealText(label, key) else: label), vFloat(effective),
         vText(sensitivityMax), vText(now), vInt(if sealed: 1 else: 0),
         vText(id)])
    else:
      store.db.exec(
        """INSERT INTO entities
           (id, kind, label, confidence, sensitivity, created, updated, sealed)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        [vText(id), vText(kind),
         vText(if sealed: sealText(incomingLabel, key) else: incomingLabel),
         vFloat(incomingConfidence), vText(sensitivity), vText(now), vText(now),
         vInt(if sealed: 1 else: 0)])
    for source in sourceList:
      store.db.exec(
        """INSERT OR IGNORE INTO entity_sources (entity_id, source, added_at)
           VALUES (?, ?, ?)""",
        [vText(id), vText(source), vText(now)])
  )

  let sourceCount = store.db.scalarInt(
    "SELECT COUNT(*) AS n FROM entity_sources WHERE entity_id = ?", [vText(id)])
  discard store.audit.record("cerys-kernel", "entity.put", id, "allow", "",
                             eventTask, %*{"kind": kind, "sources": sourceCount})

  result = store.get(id)
  let published = store.publishBestEffort(
    "graph.entity", %*{"entity": result, "task": eventTask}, eventTask)
  result["published"] = %published

proc link*(store: Graph, edge: JsonNode, task = ""): JsonNode =
  ## Idempotent on `(from, relation, to)`; union sources, take max confidence.
  ## A missing endpoint refuses the whole write.
  if store.locked():
    raise newException(GraphError,
      "entity labels are encrypted and the state is locked")
  validateEdge(edge)
  let src = edge["from"].getStr
  let relation = edge["relation"].getStr
  let dst = edge["to"].getStr
  let incomingConfidence = confidenceOf(edge)
  let sourceList = mergeSources(edge, @[])
  let now = nowIso()
  let eventTask = if task.len > 0: task else: newUlid()

  store.db.transaction(proc() =
    for endpoint in [src, dst]:
      let found = store.db.queryOne(
        "SELECT id FROM entities WHERE id = ?", [vText(endpoint)])
      if found.kind != JObject:
        raise newException(GraphError, "endpoint does not exist: " & endpoint)
    let existing = store.db.queryOne(
      "SELECT * FROM edges WHERE src = ? AND relation = ? AND dst = ?",
      [vText(src), vText(relation), vText(dst)])
    if existing.kind == JObject:
      let storedConfidence = existing["confidence"].getFloat
      let effective = max(incomingConfidence, storedConfidence)
      store.db.exec(
        "UPDATE edges SET confidence = ? WHERE src = ? AND relation = ? AND dst = ?",
        [vFloat(effective), vText(src), vText(relation), vText(dst)])
    else:
      store.db.exec(
        """INSERT INTO edges (src, relation, dst, confidence, created)
           VALUES (?, ?, ?, ?, ?)""",
        [vText(src), vText(relation), vText(dst), vFloat(incomingConfidence),
         vText(now)])
    for source in sourceList:
      store.db.exec(
        """INSERT OR IGNORE INTO edge_sources
           (src, relation, dst, source, added_at) VALUES (?, ?, ?, ?, ?)""",
        [vText(src), vText(relation), vText(dst), vText(source), vText(now)])
  )

  let sourceCount = store.db.scalarInt(
    """SELECT COUNT(*) AS n FROM edge_sources
       WHERE src = ? AND relation = ? AND dst = ?""",
    [vText(src), vText(relation), vText(dst)])
  discard store.audit.record("cerys-kernel", "entity.link",
                             src & " " & relation & " " & dst, "allow", "",
                             eventTask,
                             %*{"relation": relation, "sources": sourceCount})

  result = store.getEdge(src, relation, dst)
  let published = store.publishBestEffort(
    "graph.edge", %*{"edge": result, "task": eventTask}, eventTask)
  result["published"] = %published

proc neighbors*(store: Graph, id: string, depth = 1,
                limit = DefaultLimit): JsonNode =
  ## Breadth-first traversal over edges in both directions. `depth` counts hops;
  ## `limit` caps the number of edges returned. Output order is deterministic.
  if not validEntityId(id):
    raise newException(GraphError, "not an entity id: " & id)
  if depth < 1 or depth > MaxDepth:
    raise newException(GraphError, "depth must be between 1 and " & $MaxDepth)
  let root = store.get(id)
  if root.kind == JNull:
    raise newException(GraphError, "no such entity: " & id)
  let capped = max(1, min(limit, MaxLimit))

  var seenEntities = initHashSet[string]()
  seenEntities.incl(id)
  var seenEdges = initHashSet[string]()
  var nodes: seq[JsonNode] = @[root]
  var edges: seq[JsonNode] = @[]
  var frontier = @[id]
  var truncated = false

  for _ in 1 .. depth:
    var next: seq[string] = @[]
    for current in frontier:
      let rows = store.db.query(
        "SELECT * FROM edges WHERE src = ? OR dst = ? ORDER BY src, relation, dst",
        [vText(current), vText(current)])
      for row in rows:
        let key = row["src"].getStr & "\x1f" & row["relation"].getStr & "\x1f" &
                  row["dst"].getStr
        if key in seenEdges:
          continue
        if edges.len >= capped:
          truncated = true
          break
        seenEdges.incl(key)
        edges.add(rowToEdge(store.db, row))
        for endpoint in [row["src"].getStr, row["dst"].getStr]:
          if endpoint notin seenEntities:
            seenEntities.incl(endpoint)
            next.add(endpoint)
            let entity = store.get(endpoint)
            if entity.kind == JObject:
              nodes.add(entity)
    if truncated or next.len == 0:
      break
    frontier = next

  %*{
    "root": id,
    "depth": depth,
    "limit": capped,
    "nodes": nodes,
    "edges": edges,
    "truncated": truncated
  }

proc migrateSealed*(store: Graph, apply = false): JsonNode =
  ## Seal entity labels (dry-run by default). Ids, kinds and edges stay
  ## plaintext handles; the label is the free text that can carry PII.
  let key = store.activeKey()
  if key.len == 0:
    raise newException(GraphError,
      "graph state is locked; run `cerys-app state unlock` first")
  var planned = 0
  var migrated = 0
  var errors = newJArray()
  for row in store.db.query("SELECT * FROM entities WHERE sealed = 0 ORDER BY id", []):
    let id = row["id"].getStr
    let label = row["label"].getStr
    planned.inc
    if not apply: continue
    try:
      let sealed = sealText(label, key)
      if openText(sealed, key) != label:
        raise newException(GraphError, "verification mismatch")
      store.db.exec(
        "UPDATE entities SET label = ?, sealed = 1 WHERE id = ? AND sealed = 0",
        [vText(sealed), vText(id)])
      if store.db.changes() != 1:
        raise newException(GraphError, "row changed during migration")
      migrated.inc
    except CatchableError as exc:
      errors.add(%*{"id": id, "error": exc.msg})
  %*{"dry_run": not apply, "would_seal": planned, "sealed": migrated,
     "errors": errors}

proc rollbackSealed*(store: Graph): JsonNode =
  ## Decrypt entity labels in place; requires the runtime key.
  let key = store.activeKey()
  if key.len == 0:
    raise newException(GraphError,
      "graph state is locked; rollback needs `cerys-app state unlock`")
  var restored = 0
  var errors = newJArray()
  for row in store.db.query("SELECT * FROM entities WHERE sealed = 1 ORDER BY id", []):
    let id = row["id"].getStr
    try:
      let label = openText(row["label"].getStr, key)
      store.db.exec(
        "UPDATE entities SET label = ?, sealed = 0 WHERE id = ?",
        [vText(label), vText(id)])
      if store.db.changes() != 1:
        raise newException(GraphError, "row changed during rollback")
      restored.inc
    except CatchableError as exc:
      errors.add(%*{"id": id, "error": exc.msg})
  %*{"restored": restored, "errors": errors}
