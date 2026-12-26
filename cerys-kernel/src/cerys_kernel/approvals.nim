## Approval receipts (ADR-0005, ADR-0009).
##
## An agent may *request* a human decision, but only a registered `human:*`
## identity can sign the receipt. The kernel stores both sides, verifies the
## Ed25519 signature over canonical JSON without `signature`, binds the receipt
## to one task/action/resource, and consumes it exactly once.

import std/[json, strutils]

import cerys_contracts, patterns

import ./audit, ./db, ./policy, ./sealed, ./sodium, ./timefmt, ./ulid

type
  ApprovalError* = object of CatchableError

  ApprovalOutcome* = object
    allowed*: bool
    reason*: string
    requestId*: string
    receiptId*: string

  Approvals* = ref object
    db*: Db
    policy*: Policy
    audit*: AuditLog
    maxAgeSeconds*: int64      ## a receipt must be used within this window
    requestTtlSeconds*: int64  ## a request must be granted within this window
    stateKeyPath*: string
    keyfilePath*: string

const
  ApprovalActions* = ["net.outbound", "net.listen", "fs.read", "fs.write",
                      "fs.delete", "exec", "secret.read", "secret.write",
                      "secret.delete", "agent.spawn",
                      "model.call", "ui.write", "vault.write"]
  FutureSkewSeconds = 60'i64

  Schema = """
CREATE TABLE IF NOT EXISTS approval_request (
  id           TEXT PRIMARY KEY,
  task         TEXT NOT NULL,
  action       TEXT NOT NULL,
  resource     TEXT NOT NULL,
  capability   TEXT,
  requested_by TEXT NOT NULL,
  note         TEXT,
  detail       TEXT NOT NULL,
  created_at   TEXT NOT NULL,
  updated_at   TEXT NOT NULL,
  state        TEXT NOT NULL,
  receipt_id   TEXT,
  resource_hash TEXT,
  sealed       INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_approval_request_task ON approval_request(task, state);
CREATE INDEX IF NOT EXISTS idx_approval_request_state ON approval_request(state, created_at);
CREATE TABLE IF NOT EXISTS approval_receipt (
  id          TEXT PRIMARY KEY,
  request_id  TEXT NOT NULL,
  receipt     TEXT NOT NULL,
  approved_by TEXT NOT NULL,
  decision    TEXT NOT NULL,
  issued_at   TEXT NOT NULL,
  used_at     TEXT,
  sealed      INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_approval_receipt_request ON approval_receipt(request_id);
"""

const actorPattern = compilePattern(r"^((?!(?:human|agent|plugin|broadcast)$)[a-z][a-z0-9-]{1,31}|plugin:[a-z0-9][a-z0-9-]*|agent:[a-z0-9][a-z0-9-]*|human:.+)$")

proc validActor*(value: string): bool =
  ## Mirrors the `Actor` definition in primitives.schema.json: a plain app name, or one with its kind in front.
  value.matches(actorPattern)

proc boundInput*(node: JsonNode, cwd, stdinHash: string): JsonNode =
  ## A folder or an input that was declared is part of the act. One that wasn't
  ## leaves no trace in the hash, so older receipts keep their meaning.
  result = node
  if cwd.len > 0: result["cwd"] = %cwd
  if stdinHash.len > 0: result["stdin"] = %stdinHash

proc execResource*(command: seq[string], env: JsonNode = nil,
                   cwd = "", stdinHash = ""): string =
  ## The resource a receipt binds for one exact argv and extra environment.
  ## Clients do not compute this themselves: `approval.request {command: [...]}`
  ## derives it, and the kernel recomputes it before running, so the command a
  ## human saw and the receipt cannot diverge. The sandbox's own fixed environment
  ## (PATH, private HOME/TMPDIR, locale, PYTHON*) is not part of this hash.
  ## `cwd` and the input's hash are part of it when they are used (ADR-0038).
  let environment = if env != nil and env.kind == JObject: env else: newJObject()
  "exec:sha256:" & sha256Hex(canonicalJson(boundInput(
    %*{"command": command, "env": environment}, cwd, stdinHash)))

proc openApprovals*(db: Db, policy: Policy, audit: AuditLog,
                    maxAgeSeconds = 900'i64,
                    requestTtlSeconds = 3600'i64,
                    stateKeyPath = "", keyfilePath = ""): Approvals =
  db.exec(Schema)
  # Additive migration for stores created before B3 phase 3.
  for statement in [
    "ALTER TABLE approval_request ADD COLUMN resource_hash TEXT",
    "ALTER TABLE approval_request ADD COLUMN sealed INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE approval_receipt ADD COLUMN sealed INTEGER NOT NULL DEFAULT 0"]:
    try:
      db.exec(statement)
    except DbError:
      discard
  # Only now: in a store from before, the column has just been added.
  db.exec("CREATE INDEX IF NOT EXISTS idx_approval_request_resource " &
          "ON approval_request(resource_hash, state)")
  Approvals(db: db, policy: policy, audit: audit,
            maxAgeSeconds: maxAgeSeconds, requestTtlSeconds: requestTtlSeconds,
            stateKeyPath: stateKeyPath, keyfilePath: keyfilePath)

proc activeKey(approvals: Approvals): string =
  activeKey(approvals.stateKeyPath)

proc locked(approvals: Approvals): bool =
  keyLocked(approvals.keyfilePath, approvals.stateKeyPath)

proc sealedRow(row: JsonNode): bool =
  row.kind == JObject and row.hasKey("sealed") and
    row["sealed"].kind == JInt and row["sealed"].getInt == 1

proc capabilityText(node: JsonNode): string =
  if node != nil and node.kind == JString: node.getStr else: ""

proc openField(approvals: Approvals, value, field: string): string =
  if value.len == 0 or value == "null":
    return value
  let key = approvals.activeKey()
  if key.len == 0:
    raise newException(ApprovalError,
      "approval state is encrypted and the state is locked")
  try:
    result = openText(value, key)
  except SealedTextError as exc:
    raise newException(ApprovalError, field & " is not authentic: " & exc.msg)

proc requestFromRow(approvals: Approvals, row: JsonNode): JsonNode =
  var resource = row["resource"].getStr
  var note = if row["note"].kind == JString: row["note"].getStr else: ""
  var detailText = row["detail"].getStr
  if sealedRow(row):
    resource = approvals.openField(resource, "approval resource")
    if note.len > 0:
      note = approvals.openField(note, "approval note")
    detailText = approvals.openField(detailText, "approval detail")
  var detail = newJObject()
  if detailText.len > 0:
    try:
      detail = parseJson(detailText)
    except JsonParsingError:
      detail = newJObject()
  result = %*{
    "id": row["id"],
    "task": row["task"],
    "action": row["action"],
    "resource": resource,
    "capability": row["capability"],
    "requested_by": row["requested_by"],
    "note": (if note.len > 0: %note else: newJNull()),
    "detail": detail,
    "created": row["created_at"],
    "updated": row["updated_at"],
    "state": row["state"],
    "receipt_id": row["receipt_id"]
  }

proc receiptFromRow(approvals: Approvals, row: JsonNode): JsonNode =
  ## The receipt exactly as it was stored (schema-valid).
  var text = row["receipt"].getStr
  if sealedRow(row):
    text = approvals.openField(text, "approval receipt")
  try:
    result = parseJson(text)
  except JsonParsingError:
    result = newJObject()

proc receiptEnvelope(approvals: Approvals, row: JsonNode): JsonNode =
  ## Receipt plus kernel bookkeeping, for `approval.get`.
  %*{"receipt": receiptFromRow(approvals, row),
     "request_id": row["request_id"],
     "approved_by": row["approved_by"],
     "decision": row["decision"],
     "issued_at": row["issued_at"],
     "used_at": row["used_at"]}

proc getRequest*(approvals: Approvals, id: string): JsonNode =
  let row = approvals.db.queryOne(
    "SELECT * FROM approval_request WHERE id = ?", [vText(id)])
  if row.kind == JNull: newJNull() else: requestFromRow(approvals, row)

proc getReceipt*(approvals: Approvals, id: string): JsonNode =
  let row = approvals.db.queryOne(
    "SELECT * FROM approval_receipt WHERE id = ?", [vText(id)])
  if row.kind == JNull: newJNull() else: receiptEnvelope(approvals, row)

proc findByTask*(approvals: Approvals, task: string): seq[JsonNode] =
  let rows = approvals.db.query(
    "SELECT * FROM approval_request WHERE task = ? ORDER BY created_at ASC",
    [vText(task)])
  for row in rows: result.add(requestFromRow(approvals, row))

proc pendingCount*(approvals: Approvals): int64 =
  approvals.db.scalarInt(
    "SELECT COUNT(*) AS n FROM approval_request WHERE state = 'pending'")

proc list*(approvals: Approvals, state = "", limit = 100): seq[JsonNode] =
  let rows =
    if state.len > 0:
      approvals.db.query(
        "SELECT * FROM approval_request WHERE state = ? ORDER BY created_at DESC LIMIT ?",
        [vText(state), vInt(limit)])
    else:
      approvals.db.query(
        "SELECT * FROM approval_request ORDER BY created_at DESC LIMIT ?",
        [vInt(limit)])
  for row in rows: result.add(requestFromRow(approvals, row))

proc request*(approvals: Approvals, task, action, resource, requestedBy: string,
              capability = "", note = "", detail = newJObject(),
              auditDetail: JsonNode = nil): JsonNode =
  ## Record a pending request. Signing is the human's job, never the kernel's.
  ## The audit trail gets hashes: the note, the command and its environment can hold
  ## names and keys (ADR-0028). The human reads them in the owner-only request.
  ## `auditDetail` adds what a caller knows to be safe there.
  if not isValidUlid(task):
    raise newException(ApprovalError, "task must be a ULID")
  if action notin ApprovalActions:
    raise newException(ApprovalError, "unknown approval action: " & action)
  if resource.len == 0 or resource.len > 512:
    raise newException(ApprovalError, "resource must be 1..512 characters")
  if not validActor(requestedBy):
    raise newException(ApprovalError, "requester is not a valid actor: " & requestedBy)
  if capability.len > 0 and not capability.startsWith("cap_"):
    raise newException(ApprovalError, "capability must be a cap_ id")

  if approvals.locked():
    raise newException(ApprovalError,
      "approval state is encrypted and the state is locked")
  let id = newUlid()
  let at = nowIso()
  let key = approvals.activeKey()
  if key.len == 0 and approvals.db.scalarInt(
      "SELECT COUNT(*) AS n FROM approval_request WHERE sealed = 1") > 0:
    raise newException(ApprovalError,
      "approval store has sealed rows but no state key; restore the wrapped keyfile")
  let sealed = key.len > 0
  let storedResource = if sealed: sealText(resource, key) else: resource
  let storedNote = if note.len == 0: ""
                   elif sealed: sealText(note, key)
                   else: note
  let detailText = canonicalJson(detail)
  let storedDetail = if sealed: sealText(detailText, key) else: detailText
  approvals.db.exec(
    """INSERT INTO approval_request
       (id, task, action, resource, capability, requested_by, note, detail,
        created_at, updated_at, state, receipt_id, resource_hash, sealed)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, ?, ?)""",
    [vText(id), vText(task), vText(action), vText(storedResource),
     (if capability.len > 0: vText(capability) else: vNull()),
     vText(requestedBy), (if storedNote.len > 0: vText(storedNote) else: vNull()),
     vText(storedDetail), vText(at), vText(at),
     vText(sealedHash(resource)), vInt(if sealed: 1 else: 0)])

  var auditInfo = %*{"request_id": id, "approval_action": action,
                     "detail_hash": sealedHash(detailText)}
  if note.len > 0: auditInfo["note_hash"] = %sealedHash(note)
  if auditDetail != nil and auditDetail.kind == JObject:
    for key, value in auditDetail:
      auditInfo[key] = value
  discard approvals.audit.record(
    requestedBy, "approval.request", action & " " & resource, "request",
    capability, task, auditInfo)
  approvals.getRequest(id)

proc denyReason(approvals: Approvals, actor, task, resource, reason: string,
                detail = newJObject()) =
  var extra = detail
  extra["reason"] = %reason
  discard approvals.audit.record(actor, "approval.check", resource, "deny",
                                 "", task, extra)

proc auditOutcome*(approvals: Approvals, actor, task, resource: string,
                   allowed: bool, detail = newJObject(),
                   action = "task.run") =
  ## Record a receipted act itself (not just the permission check).
  discard approvals.audit.record(
    actor, action, resource, (if allowed: "allow" else: "deny"),
    "", task, detail)

proc boundResource*(approvals: Approvals, receiptId: string): string =
  ## What a stored receipt is for, or "" when it is unknown or can't be read. A
  ## hint to choose with; `check` still decides.
  let row = approvals.db.queryOne(
    "SELECT * FROM approval_receipt WHERE id = ?", [vText(receiptId)])
  if row.kind == JNull or approvals.locked(): return ""
  try: receiptFromRow(approvals, row){"resource"}.getStr
  except ApprovalError: ""

proc verifyReceipt*(approvals: Approvals, receipt: JsonNode): bool =
  ## Structural + signature check only; no request binding, no consumption.
  try:
    validateDef(receipt, "primitives", "/$defs/ApprovalReceipt")
  except ContractError:
    return false
  let key = approvals.policy.issuerKey(receipt["approved_by"].getStr)
  key.len > 0 and verifyDetached(receipt["signature"].getStr,
                                 bodyWithoutSignature(receipt), key)

proc matchingRequest(approvals: Approvals, receipt: JsonNode): JsonNode =
  ## Equality on `resource` uses the blind index; the decrypted value is
  ## confirmed in code before a request can match.
  if approvals.locked():
    raise newException(ApprovalError,
      "approval state is encrypted and the state is locked")
  var rows = approvals.db.query(
    """SELECT * FROM approval_request
       WHERE task = ? AND action = ? AND resource_hash = ? AND requested_by = ?
         AND state = 'pending'
       ORDER BY created_at ASC LIMIT 2""",
    [vText(receipt["task"].getStr), vText(receipt["action"].getStr),
     vText(sealedHash(receipt["resource"].getStr)),
     vText(receipt["requested_by"].getStr)])
  if rows.len == 0:
    # Pre-migration requests have no blind index. Compare the decrypted value
    # in code; never fall back to a plaintext SQL equality.
    var matches: seq[JsonNode] = @[]
    for row in approvals.db.query(
        """SELECT * FROM approval_request
           WHERE task = ? AND action = ? AND requested_by = ? AND state = 'pending'
           ORDER BY created_at ASC LIMIT 50""",
        [vText(receipt["task"].getStr), vText(receipt["action"].getStr),
         vText(receipt["requested_by"].getStr)]):
      let candidate = requestFromRow(approvals, row)
      if candidate["resource"].getStr == receipt["resource"].getStr:
        matches.add(row)
    rows = matches
  if rows.len != 1: return newJNull()
  let candidate = requestFromRow(approvals, rows[0])
  if candidate["resource"].getStr != receipt["resource"].getStr:
    return newJNull()
  if capabilityText(rows[0]["capability"]) != capabilityText(receipt{"capability"}):
    return newJNull()
  rows[0]

proc settle(approvals: Approvals, row: JsonNode, receipt: JsonNode,
            state: string): bool =
  let requestId = row["id"].getStr
  approvals.db.exec("BEGIN IMMEDIATE")
  try:
    let fresh = approvals.db.queryOne(
      "SELECT state FROM approval_request WHERE id = ?", [vText(requestId)])
    if fresh.kind == JNull or fresh["state"].getStr != "pending":
      approvals.db.exec("ROLLBACK")
      return false
    let at = nowIso()
    let key = approvals.activeKey()
    let sealed = key.len > 0
    let receiptText = canonicalJson(receipt)
    let storedReceipt = if sealed: sealText(receiptText, key) else: receiptText
    approvals.db.exec(
      """INSERT INTO approval_receipt
         (id, request_id, receipt, approved_by, decision, issued_at, used_at, sealed)
         VALUES (?, ?, ?, ?, ?, ?, NULL, ?)""",
      [vText(receipt["id"].getStr), vText(requestId),
       vText(storedReceipt), vText(receipt["approved_by"].getStr),
       vText(receipt["decision"].getStr), vText(receipt["issued_at"].getStr),
       vInt(if sealed: 1 else: 0)])
    approvals.db.exec(
      "UPDATE approval_request SET state = ?, receipt_id = ?, updated_at = ? WHERE id = ?",
      [vText(state), vText(receipt["id"].getStr), vText(at), vText(requestId)])
    approvals.db.exec("COMMIT")
    true
  except CatchableError:
    approvals.db.exec("ROLLBACK")
    raise

proc grant*(approvals: Approvals, receipt: JsonNode, now: int64 = 0): JsonNode =
  ## Verify a human-signed receipt and settle its request. Returns the stored
  ## request; raises ApprovalError with the first failure otherwise.
  if approvals.locked():
    raise newException(ApprovalError,
      "approval state is encrypted and the state is locked")
  if receipt == nil or receipt.kind != JObject:
    raise newException(ApprovalError, "receipt object required")
  try:
    validateDef(receipt, "primitives", "/$defs/ApprovalReceipt")
  except ContractError as e:
    raise newException(ApprovalError, "schema: " & e.msg)

  let approvedBy = receipt["approved_by"].getStr
  let requestedBy = receipt["requested_by"].getStr
  let key = approvals.policy.issuerKey(approvedBy)
  if key.len == 0:
    raise newException(ApprovalError, "unknown approver: " & approvedBy)
  if not verifyDetached(receipt["signature"].getStr,
                        bodyWithoutSignature(receipt), key):
    raise newException(ApprovalError, "bad receipt signature")
  if approvedBy == requestedBy and not requestedBy.startsWith("human:"):
    raise newException(ApprovalError, "no principal may approve its own request")

  let at = if now == 0: nowSeconds() else: now
  var issued: int64
  try:
    issued = parseRfc3339(receipt["issued_at"].getStr)
  except ValueError:
    raise newException(ApprovalError, "issued_at is not RFC3339")
  if issued > at + FutureSkewSeconds:
    raise newException(ApprovalError, "receipt is from the future")
  if at - issued > approvals.maxAgeSeconds:
    raise newException(ApprovalError, "receipt is older than the approval window")

  if approvals.getReceipt(receipt["id"].getStr).kind == JObject:
    raise newException(ApprovalError, "receipt id already used")

  let row = approvals.matchingRequest(receipt)
  if row.kind == JNull:
    raise newException(ApprovalError, "no unique pending request matches this receipt")
  let created = parseRfc3339(row["created_at"].getStr)
  if issued + FutureSkewSeconds < created:
    raise newException(ApprovalError, "receipt predates its request")
  if at - created > approvals.requestTtlSeconds:
    raise newException(ApprovalError, "approval request has expired")

  let decision = receipt["decision"].getStr
  let state = if decision == "approved": "approved" else: "denied"
  if not approvals.settle(row, receipt, state):
    raise newException(ApprovalError, "request is no longer pending")

  var auditDetail = %*{
    "request_id": row["id"].getStr,
    "receipt_id": receipt["id"].getStr
  }
  if receipt.hasKey("note") and receipt["note"].kind == JString:
    auditDetail["note_hash"] = %sealedHash(receipt["note"].getStr)
  discard approvals.audit.record(
    approvedBy,
    (if decision == "approved": "approval.approve" else: "approval.deny"),
    receipt["action"].getStr & " " & receipt["resource"].getStr,
    (if decision == "approved": "approve" else: "deny"),
    capabilityText(receipt{"capability"}), receipt["task"].getStr,
    auditDetail)
  approvals.getRequest(row["id"].getStr)

proc validateReceipt(approvals: Approvals, receiptId, task, action, resource,
                     capability: string, at: int64,
                     detail: var JsonNode, approvedBy: var string): ApprovalOutcome =
  ## Structural, signature and binding checks for a stored receipt. Does not
  ## consume it and does not audit; `inspect` and `check` share this.
  result.allowed = false
  result.receiptId = receiptId
  detail = %*{"receipt_id": receiptId}
  approvedBy = ""
  if approvals.locked():
    result.reason = "approval state is encrypted and the state is locked"
    return

  let row = approvals.db.queryOne(
    "SELECT * FROM approval_receipt WHERE id = ?", [vText(receiptId)])
  if row.kind == JNull:
    result.reason = "unknown approval receipt"
    return

  let receipt = receiptFromRow(approvals, row)
  result.requestId = row["request_id"].getStr
  approvedBy = receipt{"approved_by"}.getStr("")
  try:
    validateDef(receipt, "primitives", "/$defs/ApprovalReceipt")
  except ContractError as e:
    result.reason = "schema: " & e.msg
    return
  if receipt["decision"].getStr != "approved":
    result.reason = "receipt did not approve the act"
    return
  if not approvals.verifyReceipt(receipt):
    result.reason = "bad receipt signature"
    return
  if receipt["task"].getStr != task or receipt["action"].getStr != action or
      receipt["resource"].getStr != resource:
    result.reason = "receipt is for a different task, action or resource"
    detail["receipt_task"] = receipt["task"]
    detail["receipt_action"] = receipt["action"]
    detail["receipt_resource"] = receipt["resource"]
    return
  if capabilityText(receipt{"capability"}) != capability:
    result.reason = "receipt is bound to a different capability"
    return
  if row["used_at"].kind != JNull:
    result.reason = "receipt already used"
    return

  var issued: int64
  try:
    issued = parseRfc3339(receipt["issued_at"].getStr)
  except ValueError:
    result.reason = "issued_at is not RFC3339"
    return
  if at - issued > approvals.maxAgeSeconds:
    result.reason = "receipt is older than the approval window"
    return

  result.allowed = true
  result.reason = "ok"

proc inspect*(approvals: Approvals, receiptId, task, action, resource: string,
              capability = "", actor = "", now: int64 = 0): ApprovalOutcome =
  ## Prove a receipt would pass `check`, without consuming it and without
  ## auditing. A multi-token network run uses this before spending the receipt.
  let at = if now == 0: nowSeconds() else: now
  var detail = newJObject()
  var approvedBy = ""
  approvals.validateReceipt(receiptId, task, action, resource, capability, at,
                            detail, approvedBy)

proc check*(approvals: Approvals, receiptId, task, action, resource: string,
            capability = "", actor = "", now: int64 = 0): ApprovalOutcome =
  ## Consume a receipt for exactly one act. Fail closed; every denial is
  ## audited with its reason.
  let at = if now == 0: nowSeconds() else: now
  let who = if actor.len > 0: actor else: "cerys-kernel"
  var detail = newJObject()
  var approvedBy = ""
  result = approvals.validateReceipt(receiptId, task, action, resource,
                                     capability, at, detail, approvedBy)
  if not result.allowed:
    # A locked audit trail cannot write the denial row; the denial is still
    # returned fail-closed rather than turning into an RPC failure.
    try:
      approvals.denyReason(who, task, resource, result.reason, detail)
    except AuditError:
      discard
    return

  approvals.db.exec("BEGIN IMMEDIATE")
  try:
    approvals.db.exec(
      "UPDATE approval_receipt SET used_at = ? WHERE id = ? AND used_at IS NULL",
      [vText(nowIso()), vText(receiptId)])
    if approvals.db.changes() != 1:
      approvals.db.exec("ROLLBACK")
      result.allowed = false
      result.reason = "receipt already used"
      approvals.denyReason(who, task, resource, result.reason,
                           %*{"receipt_id": receiptId})
      return
    approvals.db.exec(
      "UPDATE approval_request SET state = 'used', updated_at = ? WHERE id = ? AND state = 'approved'",
      [vText(nowIso()), vText(result.requestId)])
    approvals.db.exec("COMMIT")
  except CatchableError:
    approvals.db.exec("ROLLBACK")
    raise

  result.allowed = true
  result.reason = "ok"
  discard approvals.audit.record(
    who, "approval.check", action & " " & resource, "allow",
    capability, task,
    %*{"request_id": result.requestId, "receipt_id": receiptId,
       "approved_by": approvedBy})

proc migrateSealed*(approvals: Approvals, apply = false): JsonNode =
  ## Seal legacy request fields and receipt JSON (dry-run by default). The
  ## blind index is written for every request; rollback decrypts in place.
  let key = approvals.activeKey()
  if key.len == 0:
    raise newException(ApprovalError,
      "approval state is locked; run `cerys-app state unlock` first")
  var planned = 0
  var migrated = 0
  var errors = newJArray()
  let requests = approvals.db.query(
    "SELECT * FROM approval_request WHERE sealed = 0 ORDER BY created_at ASC", [])
  for row in requests:
    let id = row["id"].getStr
    let resource = row["resource"].getStr
    let note = if row["note"].kind == JString: row["note"].getStr else: ""
    var detailText = row["detail"].getStr
    try:
      discard parseJson(detailText)
    except JsonParsingError:
      errors.add(%*{"kind": "request", "id": id, "error": "detail is not valid JSON"})
      continue
    let digest = sealedHash(resource)
    if row["resource_hash"].kind == JString and
       row["resource_hash"].getStr.len > 0 and row["resource_hash"].getStr != digest:
      errors.add(%*{"kind": "request", "id": id, "error": "resource hash mismatch"})
      continue
    planned.inc
    if not apply: continue
    try:
      let storedResource = sealText(resource, key)
      let storedNote = if note.len > 0: sealText(note, key) else: ""
      let storedDetail = sealText(detailText, key)
      if openText(storedResource, key) != resource or
         openText(storedDetail, key) != detailText or
         (storedNote.len > 0 and openText(storedNote, key) != note):
        raise newException(ApprovalError, "verification mismatch")
      approvals.db.exec(
        """UPDATE approval_request
           SET resource = ?, note = ?, detail = ?, resource_hash = ?, sealed = 1
           WHERE id = ? AND sealed = 0""",
        [vText(storedResource),
         (if storedNote.len > 0: vText(storedNote) else: vNull()),
         vText(storedDetail), vText(digest), vText(id)])
      if approvals.db.changes() != 1:
        raise newException(ApprovalError, "row changed during migration")
      migrated.inc
    except CatchableError as exc:
      errors.add(%*{"kind": "request", "id": id, "error": exc.msg})

  let receipts = approvals.db.query(
    "SELECT * FROM approval_receipt WHERE sealed = 0 ORDER BY issued_at ASC", [])
  for row in receipts:
    let id = row["id"].getStr
    let receiptText = row["receipt"].getStr
    try:
      discard parseJson(receiptText)
    except JsonParsingError:
      errors.add(%*{"kind": "receipt", "id": id, "error": "receipt is not valid JSON"})
      continue
    planned.inc
    if not apply: continue
    try:
      let stored = sealText(receiptText, key)
      if openText(stored, key) != receiptText:
        raise newException(ApprovalError, "verification mismatch")
      approvals.db.exec(
        "UPDATE approval_receipt SET receipt = ?, sealed = 1 WHERE id = ? AND sealed = 0",
        [vText(stored), vText(id)])
      if approvals.db.changes() != 1:
        raise newException(ApprovalError, "row changed during migration")
      migrated.inc
    except CatchableError as exc:
      errors.add(%*{"kind": "receipt", "id": id, "error": exc.msg})
  %*{"dry_run": not apply, "would_seal": planned, "sealed": migrated,
     "errors": errors}

proc rollbackSealed*(approvals: Approvals): JsonNode =
  ## Decrypt sealed request fields and receipts in place. Requires the runtime
  ## key; every value is authenticated before the update.
  let key = approvals.activeKey()
  if key.len == 0:
    raise newException(ApprovalError,
      "approval state is locked; rollback needs `cerys-app state unlock`")
  var restored = 0
  var errors = newJArray()
  for row in approvals.db.query(
      "SELECT * FROM approval_request WHERE sealed = 1 ORDER BY created_at ASC", []):
    let id = row["id"].getStr
    try:
      let resource = openText(row["resource"].getStr, key)
      let note = if row["note"].kind == JString:
                   openText(row["note"].getStr, key)
                 else: ""
      let detailText = openText(row["detail"].getStr, key)
      discard parseJson(detailText)
      approvals.db.exec(
        """UPDATE approval_request
           SET resource = ?, note = ?, detail = ?, sealed = 0 WHERE id = ?""",
        [vText(resource), (if note.len > 0: vText(note) else: vNull()),
         vText(detailText), vText(id)])
      if approvals.db.changes() != 1:
        raise newException(ApprovalError, "row changed during rollback")
      restored.inc
    except CatchableError as exc:
      errors.add(%*{"kind": "request", "id": id, "error": exc.msg})
  for row in approvals.db.query(
      "SELECT * FROM approval_receipt WHERE sealed = 1 ORDER BY issued_at ASC", []):
    let id = row["id"].getStr
    try:
      let receiptText = openText(row["receipt"].getStr, key)
      discard parseJson(receiptText)
      approvals.db.exec(
        "UPDATE approval_receipt SET receipt = ?, sealed = 0 WHERE id = ?",
        [vText(receiptText), vText(id)])
      if approvals.db.changes() != 1:
        raise newException(ApprovalError, "row changed during rollback")
      restored.inc
    except CatchableError as exc:
      errors.add(%*{"kind": "receipt", "id": id, "error": exc.msg})
  %*{"restored": restored, "errors": errors}
