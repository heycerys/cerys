## Capability policy (ADR-0005).
##
## Validation order is fixed; the first failure wins and is returned as a
## reason. Denials are values, not exceptions, so the caller can audit them.

import std/[json, strutils]

import cerys_contracts

import ./db, ./sodium, ./timefmt, ./ulid

type
  PolicyError* = object of CatchableError

  Issuer* = tuple[human: string, publicKey: string]

  CheckResult* = object
    allowed*: bool
    reason*: string
    capabilityId*: string
    remainingUses*: int64
    remainingRate*: int64

  Policy* = ref object
    db*: Db
    issuers*: seq[Issuer]

const UseSchema = """
CREATE TABLE IF NOT EXISTS capability_use (
  id            TEXT PRIMARY KEY,
  uses_left     INTEGER NOT NULL,
  window_start  INTEGER NOT NULL,
  window_count  INTEGER NOT NULL,
  last_used     INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS capability_revoked (
  id          TEXT PRIMARY KEY,
  revoked_by  TEXT NOT NULL,
  revoked_at  TEXT NOT NULL
);
"""

const WorkspacePrefix = "$WORKSPACE/"

proc openPolicy*(db: Db): Policy =
  db.exec(UseSchema)
  Policy(db: db)

proc addIssuer*(policy: Policy, human, publicKeyHex: string) =
  if not human.startsWith("human:"):
    raise newException(PolicyError, "issuer must be a human identity")
  if fromHexBytes(publicKeyHex).len != PublicKeyBytes:
    raise newException(PolicyError, "ed25519 public key must be 32 bytes")
  policy.issuers.add((human, publicKeyHex))

proc issuerKey*(policy: Policy, human: string): string =
  for issuer in policy.issuers:
    if issuer.human == human:
      return issuer.publicKey
  ""

proc bodyWithoutSignature*(node: JsonNode): string =
  ## The exact bytes a human signs: canonical JSON without `signature`.
  ## Shared by capability tokens and approval receipts.
  var body = copy(node)
  if body.hasKey("signature"): body.delete("signature")
  canonicalJson(body)

proc tokenBody*(token: JsonNode): string =
  bodyWithoutSignature(token)

proc matchesResource*(pattern, resource: string): bool =
  ## `*` matches any suffix; everything else is literal.
  if pattern == resource:
    return true
  let star = pattern.find('*')
  if star < 0:
    return false
  let prefix = pattern[0 ..< star]
  let suffix = pattern[star + 1 .. ^1]
  resource.len >= prefix.len + suffix.len and
    resource.startsWith(prefix) and resource.endsWith(suffix)

proc globMatches*(glob, path: string): bool =
  ## `*` and `?` stay inside one folder name, `**` crosses them (`docs/**`).
  # Every pair is looked at once, so a glob full of stars stays cheap.
  var seen = newSeq[bool]((glob.len + 1) * (path.len + 1))
  proc at(g, p: int): bool =
    let here = g * (path.len + 1) + p
    if seen[here]: return false
    seen[here] = true
    var (g, p) = (g, p)
    while g < glob.len:
      if glob[g] == '*':
        let deep = g + 1 < glob.len and glob[g + 1] == '*'
        var next = g + (if deep: 2 else: 1)
        # `**/` also stands for no folder at all.
        if deep and next < glob.len and glob[next] == '/' and at(next + 1, p): return true
        for i in p .. path.len:
          if at(next, i): return true
          if i < path.len and not deep and path[i] == '/': return false
        return false
      if p >= path.len or (glob[g] != path[p] and not (glob[g] == '?' and path[p] != '/')):
        return false
      inc g
      inc p
    p == path.len
  at(0, 0)

proc pathAllowed(glob, action, resource: string): bool =
  ## A `path_glob` narrows a file grant. It means nothing for another action, so
  ## such a token fails instead of being wider than its issuer wrote.
  if not action.startsWith("fs."): return false
  var path = resource
  if path.startsWith(WorkspacePrefix): path = path[WorkspacePrefix.len .. ^1]
  for part in path.split('/'):
    if part in ["..", "."]: return false
  globMatches(glob, path)

proc isRevoked*(policy: Policy, id: string): bool =
  policy.db.queryOne("SELECT id FROM capability_revoked WHERE id = ?",
                     [vText(id)]).kind == JObject

proc revoke*(policy: Policy, order: JsonNode): string =
  ## Take a grant back for good. `order` is `{capability, revoked_by, revoked_at,
  ## signature}`, signed like a token; only a registered human can sign one.
  for key in ["capability", "revoked_by", "revoked_at", "signature"]:
    if order{key} == nil or order[key].kind != JString:
      raise newException(PolicyError, "a revocation needs " & key)
  if order.len != 4:
    raise newException(PolicyError, "a revocation has an unknown field")
  let id = order["capability"].getStr
  if not id.startsWith("cap_") or not isValidUlid(id[4 .. ^1]):
    raise newException(PolicyError, "not a capability id: " & id)
  discard parseRfc3339(order["revoked_at"].getStr)
  let human = order["revoked_by"].getStr
  let key = policy.issuerKey(human)
  if key.len == 0:
    raise newException(PolicyError, "unknown issuer: " & human)
  if not verifyDetached(order["signature"].getStr, bodyWithoutSignature(order), key):
    raise newException(PolicyError, "bad signature")
  policy.db.exec(
    "INSERT OR IGNORE INTO capability_revoked (id, revoked_by, revoked_at) VALUES (?, ?, ?)",
    [vText(id), vText(human), vText(order["revoked_at"].getStr)])
  id

proc rateWindow(rate: string): tuple[seconds: int64, limit: int64] =
  let parts = rate.split('/')
  if parts.len != 2:
    return (0'i64, 0'i64)
  var limit: int64
  try:
    limit = int64(parseInt(parts[0]))
  except ValueError:
    return (0'i64, 0'i64)
  let seconds = case parts[1]
    of "s": 1'i64
    of "min": 60'i64
    of "hour": 3600'i64
    else: 0'i64
  (seconds, limit)

proc consumeUse*(policy: Policy, token: JsonNode, now: int64): CheckResult =
  ## The counter half of `check`: decrement uses / bump the rate window.
  ## Callers must have passed `validateFor` first; `inspect`+`consumeUse` lets a
  ## multi-token request prove every token before spending any of them.
  let id = token["id"].getStr
  let constraints = if token.hasKey("constraints"): token["constraints"] else: newJNull()
  var uses = -1'i64
  var rate = ""
  if constraints.kind == JObject:
    if constraints.hasKey("uses"):
      uses = int64(constraints["uses"].getInt)
    if constraints.hasKey("rate"):
      rate = constraints["rate"].getStr
  let (windowSeconds, rateLimit) = rateWindow(rate)

  policy.db.exec("BEGIN IMMEDIATE")
  try:
    let row = policy.db.queryOne("SELECT * FROM capability_use WHERE id = ?", [vText(id)])
    var left = uses
    var windowStart = now
    var windowCount = 0'i64
    if row.kind == JObject:
      left = row["uses_left"].getInt
      windowStart = row["window_start"].getInt
      windowCount = row["window_count"].getInt

    if windowSeconds > 0 and now - windowStart >= windowSeconds:
      windowStart = now
      windowCount = 0

    if left == 0:
      policy.db.exec("COMMIT")
      return CheckResult(allowed: false, reason: "capability uses exhausted",
                         capabilityId: id, remainingUses: 0)
    if windowSeconds > 0 and windowCount >= rateLimit:
      policy.db.exec("COMMIT")
      return CheckResult(allowed: false, reason: "capability rate exceeded",
                         capabilityId: id, remainingUses: left,
                         remainingRate: 0)

    if left > 0:
      dec left
    inc windowCount
    policy.db.exec(
      """INSERT INTO capability_use (id, uses_left, window_start, window_count, last_used)
         VALUES (?, ?, ?, ?, ?)
         ON CONFLICT(id) DO UPDATE SET
           uses_left = excluded.uses_left,
           window_start = excluded.window_start,
           window_count = excluded.window_count,
           last_used = excluded.last_used""",
      [vText(id), vInt(left), vInt(windowStart), vInt(windowCount), vInt(now)])
    policy.db.exec("COMMIT")
    result = CheckResult(allowed: true, reason: "ok", capabilityId: id,
                         remainingUses: left,
                         remainingRate: (if rateLimit > 0: rateLimit - windowCount else: -1))
  except CatchableError:
    policy.db.exec("ROLLBACK")
    raise

proc preview(policy: Policy, token: JsonNode, now: int64): CheckResult =
  ## `consumeUse` without mutation: proves a use is available right now.
  let id = token["id"].getStr
  let constraints = if token.hasKey("constraints"): token["constraints"] else: newJNull()
  var uses = -1'i64
  var rate = ""
  if constraints.kind == JObject:
    if constraints.hasKey("uses"):
      uses = int64(constraints["uses"].getInt)
    if constraints.hasKey("rate"):
      rate = constraints["rate"].getStr
  let (windowSeconds, rateLimit) = rateWindow(rate)
  if uses < 0 and windowSeconds <= 0:
    return CheckResult(allowed: true, reason: "ok", capabilityId: id,
                       remainingUses: -1, remainingRate: -1)

  let row = policy.db.queryOne("SELECT * FROM capability_use WHERE id = ?", [vText(id)])
  var left = uses
  var windowStart = now
  var windowCount = 0'i64
  if row.kind == JObject:
    left = row["uses_left"].getInt
    windowStart = row["window_start"].getInt
    windowCount = row["window_count"].getInt
  if windowSeconds > 0 and now - windowStart >= windowSeconds:
    windowStart = now
    windowCount = 0
  if left == 0:
    return CheckResult(allowed: false, reason: "capability uses exhausted",
                       capabilityId: id, remainingUses: 0)
  if windowSeconds > 0 and windowCount >= rateLimit:
    return CheckResult(allowed: false, reason: "capability rate exceeded",
                       capabilityId: id, remainingUses: left, remainingRate: 0)
  CheckResult(allowed: true, reason: "ok", capabilityId: id, remainingUses: left,
              remainingRate: (if rateLimit > 0: rateLimit - windowCount else: -1))

proc validateFor(policy: Policy, token: JsonNode, subject, action, resource: string,
                 at: int64): CheckResult =
  ## Every check that needs no counter mutation, in ADR-0005 order.
  result.allowed = false
  try:
    validate(token, "capability")
  except ContractError as e:
    result.reason = "schema: " & e.msg
    return

  let capabilityId = token["id"].getStr
  result.capabilityId = capabilityId

  if token["issued_by"].getStr == subject and not subject.startsWith("human:"):
    result.reason = "principal cannot issue to itself"
    return

  let key = policy.issuerKey(token["issued_by"].getStr)
  if key.len == 0:
    result.reason = "unknown issuer"
    return
  if not verifyDetached(token["signature"].getStr, tokenBody(token), key):
    result.reason = "bad signature"
    return

  if token["subject"].getStr != subject:
    result.reason = "token is for a different subject"
    return

  if token["action"].getStr != action:
    result.reason = "token is for a different action"
    return

  if not matchesResource(token["resource"].getStr, resource):
    result.reason = "token is for a different resource"
    return

  let revoked = if token.hasKey("revoked_at"): token["revoked_at"] else: newJNull()
  if revoked.kind != JNull or policy.isRevoked(capabilityId):
    result.reason = "capability revoked"
    return

  let constraints = if token.hasKey("constraints"): token["constraints"] else: newJNull()
  if constraints.kind == JObject and constraints.hasKey("expires"):
    try:
      if parseRfc3339(constraints["expires"].getStr) <= at:
        result.reason = "capability expired"
        return
    except ValueError:
      result.reason = "capability has an impossible expiry"
      return
  if constraints.kind == JObject and constraints.hasKey("path_glob") and
      not pathAllowed(constraints["path_glob"].getStr, action, resource):
    result.reason = "outside the token's path_glob"
    return

  result.allowed = true
  result.reason = "ok"

proc check*(policy: Policy, token: JsonNode, subject, action, resource: string,
             now: int64 = 0): CheckResult =
  ## Full validation in ADR-0005 order, fail closed, then spend one use.
  let at = if now == 0: nowSeconds() else: now
  result = policy.validateFor(token, subject, action, resource, at)
  if not result.allowed:
    return
  result = policy.consumeUse(token, at)

proc inspect*(policy: Policy, token: JsonNode, subject, action, resource: string,
              now: int64 = 0): CheckResult =
  ## `check` without spending a use. `task.run_net` proves every token first,
  ## then calls `consumeUse` only after the whole set (and receipt) is valid.
  let at = if now == 0: nowSeconds() else: now
  result = policy.validateFor(token, subject, action, resource, at)
  if not result.allowed:
    return
  result = policy.preview(token, at)

proc issueToken*(secretKeyHex, issuerHuman, subject, action, resource: string,
                 expires = "", uses = 0, rate = ""): JsonNode =
  ## Human/CLI helper. Agents never hold an issuer secret key.
  var constraints = newJObject()
  if expires.len > 0:
    constraints["expires"] = %expires
  if uses > 0:
    constraints["uses"] = %uses
  if rate.len > 0:
    constraints["rate"] = %rate
  result = %*{
    "id": "cap_" & newUlid(),
    "subject": subject,
    "action": action,
    "resource": resource,
    "issued_by": issuerHuman,
    "issued_at": nowIso(),
    "signature": ""
  }
  if constraints.len > 0:
    result["constraints"] = constraints
  result["signature"] = %("ed25519:" & signDetached(tokenBody(result), secretKeyHex))

proc verifyToken*(policy: Policy, token: JsonNode): bool =
  ## Structural + signature check only; `check` adds scope, expiry and counters.
  try:
    validate(token, "capability")
  except ContractError:
    return false
  let key = policy.issuerKey(token["issued_by"].getStr)
  key.len > 0 and verifyDetached(token["signature"].getStr, tokenBody(token), key)
