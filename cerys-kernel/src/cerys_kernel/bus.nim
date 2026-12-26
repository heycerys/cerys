## The bus: append-only envelopes in SQLite (ADR-0004, ADR-0006).
##
## Every message is validated against contracts/v0/bus.schema.json before it is
## stored. Readers poll by sequence number; there is no shared memory between
## processes.

import std/[json]

import cerys_contracts

import ./db, ./sealed, ./timefmt, ./ulid

type
  BusFault* = object of CatchableError

  Bus* = ref object
    db*: Db
    stateKeyPath*: string
    keyfilePath*: string

  BusPage* = object
    ## One poll result plus the cursor a subscriber should resume from.
    messages*: seq[JsonNode]
    cursor*: int64

const Schema = """
CREATE TABLE IF NOT EXISTS envelopes (
  seq          INTEGER PRIMARY KEY AUTOINCREMENT,
  id           TEXT NOT NULL UNIQUE,
  ts           TEXT NOT NULL,
  sender       TEXT NOT NULL,
  recipient    TEXT NOT NULL,
  kind         TEXT NOT NULL,
  task_id      TEXT NOT NULL,
  task_parent  TEXT,
  capability   TEXT,
  payload      TEXT NOT NULL,
  hash         TEXT NOT NULL,
  sealed       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_envelopes_recipient ON envelopes(recipient, seq);
CREATE INDEX IF NOT EXISTS idx_envelopes_task ON envelopes(task_id, seq);
CREATE INDEX IF NOT EXISTS idx_envelopes_sender ON envelopes(sender, seq);
"""

proc openBus*(db: Db, stateKeyPath = "", keyfilePath = ""): Bus =
  db.exec(Schema)
  # Additive migration for stores created before B3 phase 3. A duplicate
  # column is the expected "already migrated" case.
  try:
    db.exec("ALTER TABLE envelopes ADD COLUMN sealed INTEGER NOT NULL DEFAULT 0")
  except DbError:
    discard
  Bus(db: db, stateKeyPath: stateKeyPath, keyfilePath: keyfilePath)

proc count*(bus: Bus): int64 =
  bus.db.scalarInt("SELECT COUNT(*) AS n FROM envelopes")

proc lastSeq*(bus: Bus): int64 =
  bus.db.scalarInt("SELECT COALESCE(MAX(seq), 0) AS n FROM envelopes")

proc sealedRow(row: JsonNode): bool =
  row.kind == JObject and row.hasKey("sealed") and
    row["sealed"].kind == JInt and row["sealed"].getInt == 1

proc payloadFromRow(bus: Bus, row: JsonNode): JsonNode =
  let stored = row["payload"].getStr
  let hash = if row["hash"].kind == JString: row["hash"].getStr else: ""
  var payloadText = stored
  if sealedRow(row):
    let key = activeKey(bus.stateKeyPath)
    if key.len == 0:
      raise newException(BusFault,
        "bus content is encrypted and the state is locked")
    try:
      payloadText = openText(stored, key)
    except SealedTextError as exc:
      raise newException(BusFault, "bus payload is not authentic: " & exc.msg)
  var payload: JsonNode
  try:
    payload = parseJson(payloadText)
  except JsonParsingError:
    raise newException(BusFault, "bus payload is not valid JSON")
  if hash.len > 0:
    try:
      if sealedHash(canonicalJson(payload)) != hash:
        raise newException(BusFault, "bus payload hash mismatch")
    except BusFault:
      raise
    except CatchableError:
      raise newException(BusFault, "bus payload is not canonicalisable")
  payload

proc rowToEnvelope(bus: Bus, row: JsonNode): JsonNode =
  result = newJObject()
  for key in ["id", "ts", "kind"]:
    result[key] = row[key]
  result["from"] = row["sender"]
  result["to"] = row["recipient"]
  result["task"] = %*{"id": row["task_id"], "parent": row["task_parent"]}
  result["capability"] = row["capability"]
  result["payload"] = payloadFromRow(bus, row)

proc publish*(bus: Bus, envelope: JsonNode): int64 =
  ## Validate and append one envelope. Returns its sequence number. With an
  ## unlocked state key the payload is sealed as a `SEAL1:` text value; a
  ## present-but-locked keyfile refuses rather than falling back to plaintext.
  try:
    validate(envelope, "bus")
  except ContractError as e:
    raise newException(BusFault, "invalid envelope: " & e.msg)

  let task = envelope["task"]
  let taskParent = task["parent"]
  var plaintext: string
  try:
    plaintext = canonicalJson(envelope["payload"])
  except CatchableError as e:
    raise newException(BusFault, "payload is not canonicalisable: " & e.msg)

  if keyLocked(bus.keyfilePath, bus.stateKeyPath):
    raise newException(BusFault,
      "bus content is encrypted and the state is locked; run `cerys-app state unlock` first")
  let key = activeKey(bus.stateKeyPath)
  if key.len == 0 and
     bus.db.scalarInt("SELECT COUNT(*) AS n FROM envelopes WHERE sealed = 1") > 0:
    raise newException(BusFault,
      "bus has sealed rows but no state key; restore the wrapped keyfile")
  let sealed = key.len > 0
  let payloadText = if sealed: sealText(plaintext, key) else: plaintext
  let digest = sealedHash(plaintext)

  try:
    bus.db.exec(
      """INSERT INTO envelopes
         (id, ts, sender, recipient, kind, task_id, task_parent, capability,
          payload, hash, sealed)
         VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
      [vText(envelope["id"].getStr),
       vText(envelope["ts"].getStr),
       vText(envelope["from"].getStr),
       vText(envelope["to"].getStr),
       vText(envelope["kind"].getStr),
       vText(task["id"].getStr),
       (if taskParent.kind == JNull: vNull() else: vText(taskParent.getStr)),
       (if envelope.hasKey("capability") and envelope["capability"].kind != JNull:
          vText(envelope["capability"].getStr)
        else:
          vNull()),
       vText(payloadText),
       vText(digest),
       vInt(if sealed: 1 else: 0)]
    )
  except DbError as e:
    raise newException(BusFault, "cannot append envelope: " & e.msg)
  bus.db.lastRowId

proc fetchPage*(bus: Bus, recipient: string, afterSeq: int64 = 0,
                limit = 100): BusPage =
  ## One page of messages addressed to `recipient`, plus broadcasts from other
  ## actors, with the sequence number of the last message returned. `cursor` is
  ## unchanged when the page is empty, so a long-poll client never skips a gap.
  let rows = bus.db.query(
    """SELECT * FROM envelopes
       WHERE seq > ? AND (recipient = ? OR (recipient = 'broadcast' AND sender <> ?))
       ORDER BY seq ASC LIMIT ?""",
    [vInt(afterSeq), vText(recipient), vText(recipient), vInt(limit)])
  result.cursor = afterSeq
  for row in rows:
    result.messages.add(rowToEnvelope(bus, row))
    result.cursor = row["seq"].getInt

proc fetch*(bus: Bus, recipient: string, afterSeq: int64 = 0, limit = 100): seq[JsonNode] =
  ## Messages addressed to `recipient`, plus broadcasts from other actors.
  fetchPage(bus, recipient, afterSeq, limit).messages

proc fetchTask*(bus: Bus, taskId: string, afterSeq: int64 = 0, limit = 500): seq[JsonNode] =
  let rows = bus.db.query(
    "SELECT * FROM envelopes WHERE task_id = ? AND seq > ? ORDER BY seq ASC LIMIT ?",
    [vText(taskId), vInt(afterSeq), vInt(limit)])
  for row in rows:
    result.add(rowToEnvelope(bus, row))

proc get*(bus: Bus, id: string): JsonNode =
  let row = bus.db.queryOne("SELECT * FROM envelopes WHERE id = ?", [vText(id)])
  if row.kind == JNull:
    return newJNull()
  rowToEnvelope(bus, row)

proc replay*(bus: Bus, afterSeq: int64 = 0, limit = 1000): seq[JsonNode] =
  ## Deterministic replay for audit and tests.
  let rows = bus.db.query(
    "SELECT * FROM envelopes WHERE seq > ? ORDER BY seq ASC LIMIT ?",
    [vInt(afterSeq), vInt(limit)])
  for row in rows:
    result.add(rowToEnvelope(bus, row))

proc migrateSealed*(bus: Bus, apply = false): JsonNode =
  ## Seal legacy plaintext payloads (dry-run by default). The row hash binds
  ## the sealed value; verification decryption happens before the update.
  let key = activeKey(bus.stateKeyPath)
  if key.len == 0:
    raise newException(BusFault,
      "bus state is locked; run `cerys-app state unlock` first")
  let rows = bus.db.query(
    "SELECT * FROM envelopes WHERE sealed = 0 ORDER BY seq ASC", [])
  var planned = 0
  var migrated = 0
  var errors = newJArray()
  var ids = newJArray()
  for row in rows:
    let id = row["id"].getStr
    var payload: JsonNode
    try:
      payload = parseJson(row["payload"].getStr)
    except JsonParsingError:
      errors.add(%*{"id": id, "error": "payload is not valid JSON"})
      continue
    var plaintext: string
    try:
      plaintext = canonicalJson(payload)
    except CatchableError:
      errors.add(%*{"id": id, "error": "payload is not canonicalisable"})
      continue
    planned.inc
    ids.add(%id)
    if not apply:
      continue
    try:
      let sealedText = sealText(plaintext, key)
      if openText(sealedText, key) != plaintext:
        raise newException(BusFault, "verification mismatch")
      bus.db.exec(
        "UPDATE envelopes SET payload = ?, hash = ?, sealed = 1 " &
        "WHERE id = ? AND sealed = 0",
        [vText(sealedText), vText(sealedHash(plaintext)), vText(id)])
      if bus.db.changes() != 1:
        raise newException(BusFault, "row changed during migration")
      migrated.inc
    except CatchableError as exc:
      errors.add(%*{"id": id, "error": exc.msg})
  %*{"dry_run": not apply, "would_migrate": planned, "migrated": migrated,
     "errors": errors, "ids": ids}

proc rollbackSealed*(bus: Bus): JsonNode =
  ## Decrypt sealed payloads in place and clear `sealed`. This is a separate
  ## explicit action and refuses without the runtime key.
  let key = activeKey(bus.stateKeyPath)
  if key.len == 0:
    raise newException(BusFault,
      "bus state is locked; rollback needs `cerys-app state unlock`")
  let rows = bus.db.query(
    "SELECT * FROM envelopes WHERE sealed = 1 ORDER BY seq ASC", [])
  var restored = 0
  var errors = newJArray()
  for row in rows:
    let id = row["id"].getStr
    try:
      let plaintext = openText(row["payload"].getStr, key)
      # Verify before rewriting: the stored hash must still match.
      let payload = parseJson(plaintext)
      if sealedHash(canonicalJson(payload)) != row["hash"].getStr:
        raise newException(BusFault, "payload hash mismatch")
      bus.db.exec(
        "UPDATE envelopes SET payload = ?, hash = ?, sealed = 0 WHERE id = ?",
        [vText(plaintext), vText(sealedHash(plaintext)), vText(id)])
      if bus.db.changes() != 1:
        raise newException(BusFault, "row changed during rollback")
      restored.inc
    except CatchableError as exc:
      errors.add(%*{"id": id, "error": exc.msg})
  %*{"restored": restored, "errors": errors}

proc withoutContent(kind: string, payload: JsonNode): JsonNode =
  ## The payload with what was said taken out; it still fits the bus contract.
  let gone = %*{"forgotten": true}
  case kind
  of "request": %*{"method": payload{"method"}.getStr("bus/forgotten"), "params": gone}
  of "event": %*{"topic": payload{"topic"}.getStr("bus.forgotten"), "data": gone}
  of "response":
    if payload{"ok"}.getBool: %*{"ok": true, "result": gone} else: %*{"ok": false}
  else:                                # an artifact's own record; its content is elsewhere
    let kept = copy(payload)
    if kept.kind == JObject and kept.hasKey("title"): kept.delete("title")
    kept

proc forget*(bus: Bus, id = "", task = "", before = ""): int =
  ## Take the content out of messages for good: one message, a task's, or all
  ## from before a time. Sender, time, kind and order stay, so nothing that reads
  ## the bus by number notices. The caller truncates the WAL afterwards.
  if keyLocked(bus.keyfilePath, bus.stateKeyPath):
    raise newException(BusFault,
      "bus content is encrypted and the state is locked; run `cerys-app state unlock` first")
  let (clause, value) =
    if id.len > 0: ("id = ?", id)
    elif task.len > 0: ("task_id = ?", task)
    elif before.len > 0: ("ts < ?", before)
    else: raise newException(BusFault, "say which messages: an id, a task or a time")
  let key = activeKey(bus.stateKeyPath)
  for row in bus.db.query("SELECT * FROM envelopes WHERE " & clause, [vText(value)]):
    var payload = newJObject()
    try: payload = bus.payloadFromRow(row)
    except BusFault: discard           # unreadable: it goes all the same
    let plaintext = canonicalJson(withoutContent(row["kind"].getStr, payload))
    let digest = sealedHash(plaintext)
    if digest == row["hash"].getStr: continue
    bus.db.exec("UPDATE envelopes SET payload = ?, hash = ?, sealed = ? WHERE id = ?",
      [vText(if key.len > 0: sealText(plaintext, key) else: plaintext), vText(digest),
       vInt(if key.len > 0: 1 else: 0), vText(row["id"].getStr)])
    inc result

proc newEnvelope*(sender, recipient, kind, taskId: string,
                  payload: JsonNode, parent = "", capability = "",
                  ts = "", id = ""): JsonNode =
  ## Build a schema-valid envelope; the daemon fills id/ts when omitted.
  result = %*{
    "id": (if id.len > 0: id else: newUlid()),
    "ts": (if ts.len > 0: ts else: nowIso()),
    "from": sender,
    "to": recipient,
    "kind": kind,
    "task": {
      "id": taskId,
      "parent": (if parent.len > 0: %parent else: newJNull())
    },
    "payload": payload
  }
  result["capability"] = (if capability.len > 0: %capability else: newJNull())
