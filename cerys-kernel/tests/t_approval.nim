import std/[json, os, strutils]

import cerys_kernel/[approvals, audit, db, policy, sodium, timefmt, ulid]

import ./helpers, ./receipts

let dir = tempDir("approval")
let database = openDb(dir / "approval.db")
let owner = newKeypair()
let store = openPolicy(database)
store.addIssuer("human:owner", owner.publicKey)
let trail = openAudit(database, dir / "audit")
let approvalStore = openApprovals(database, store, trail)
let resource = execResource(@["/bin/echo", "hi"])
let taskId = newUlid()

proc expectError(name: string, body: proc(), fragment: string) =
  try:
    body()
    check(name, false, "expected an error")
  except CatchableError as e:
    check(name, fragment in e.msg, e.msg)

proc pending(task = taskId, actor = "cerys", command = @["/bin/echo", "hi"]): JsonNode =
  approvalStore.request(task, "exec", execResource(command), actor,
                    note = "run " & command.join(" "))

# -- requests ---------------------------------------------------------------

let request = pending()
check("request is pending", request["state"].getStr == "pending")
check("request carries task", request["task"].getStr == taskId)
check("request carries action", request["action"].getStr == "exec")
check("request carries resource", request["resource"].getStr == resource)
check("request carries requester", request["requested_by"].getStr == "cerys")
check("request has a ULID", isValidUlid(request["id"].getStr))
check("exec resource is deterministic", resource == execResource(@["/bin/echo", "hi"]))
check("exec resource distinguishes argv",
      resource != execResource(@["/bin/echo", "hi", "there"]))
check("exec resource distinguishes the extra environment",
      resource != execResource(@["/bin/echo", "hi"], %*{"MODE": "other"}))

expectError("rejects a non-ULID task",
            proc () = discard approvalStore.request("task-1", "exec", resource, "cerys"),
            "ULID")
expectError("rejects an unknown action",
            proc () = discard approvalStore.request(taskId, "launch.missiles", resource, "cerys"),
            "unknown approval action")
expectError("rejects an empty resource",
            proc () = discard approvalStore.request(taskId, "exec", "", "cerys"),
            "resource")
expectError("rejects an invalid actor",
            proc () = discard approvalStore.request(taskId, "exec", resource, "../../root"),
            "not a valid actor")
expectError("rejects a bogus capability",
            proc () = discard approvalStore.request(taskId, "exec", resource, "cerys",
                                                capability = "nope"),
            "capability")

# -- the happy path ---------------------------------------------------------

let receipt = signReceipt(owner.secretKey, "human:owner", request, note = "yes")
check("genuine receipt verifies", approvalStore.verifyReceipt(receipt))
let settled = approvalStore.grant(receipt)
check("grant settles the request", settled["state"].getStr == "approved", settled["state"].getStr)
check("grant records the receipt", settled["receipt_id"].getStr == receipt["id"].getStr)

let first = approvalStore.check(receipt["id"].getStr, taskId, "exec", resource, "",
                            "cerys")
check("first check allowed", first.allowed, first.reason)
check("check names the request", first.requestId == request["id"].getStr)

let second = approvalStore.check(receipt["id"].getStr, taskId, "exec", resource, "",
                             "cerys")
check("a receipt is single-use", not second.allowed and "already used" in second.reason,
      second.reason)
check("used request is marked used",
      approvalStore.getRequest(request["id"].getStr)["state"].getStr == "used")

expectError("the same receipt cannot be granted twice",
            proc () = discard approvalStore.grant(receipt),
            "already used")

# -- binding ----------------------------------------------------------------

let bound = pending(command = @["/bin/echo", "bound"])
let boundReceipt = signReceipt(owner.secretKey, "human:owner", bound)
discard approvalStore.grant(boundReceipt)
let boundId = boundReceipt["id"].getStr

let wrongTask = approvalStore.check(boundId, newUlid(), "exec", bound["resource"].getStr,
                                "", "cerys")
check("wrong task denied", not wrongTask.allowed and "different" in wrongTask.reason,
      wrongTask.reason)
let wrongAction = approvalStore.check(boundId, taskId, "fs.write", bound["resource"].getStr,
                                  "", "cerys")
check("wrong action denied", not wrongAction.allowed, wrongAction.reason)
let wrongResource = approvalStore.check(boundId, taskId, "exec",
                                    execResource(@["/bin/sh", "-c", "id"]), "", "cerys")
check("wrong resource denied", not wrongResource.allowed, wrongResource.reason)
let right = approvalStore.check(boundId, taskId, "exec", bound["resource"].getStr, "", "cerys")
check("a rejected binding does not consume the receipt", right.allowed, right.reason)

# -- approver and signature -------------------------------------------------

let stranger = newKeypair()
let unregistered = pending(command = @["/bin/echo", "stranger"])
let strangerReceipt = signReceipt(stranger.secretKey, "human:owner", unregistered)
expectError("unknown approver key rejected",
            proc () = discard approvalStore.grant(strangerReceipt),
            "bad receipt signature")

let strangerKnown = signReceipt(stranger.secretKey, "human:stranger", unregistered)
expectError("unregistered human rejected",
            proc () = discard approvalStore.grant(strangerKnown),
            "unknown approver")

var forged = signReceipt(owner.secretKey, "human:owner", unregistered)
var signature = forged["signature"].getStr
let middle = signature.len div 2
# The signature is hex; changing case alone decodes to the same bytes.
signature[middle] = if signature[middle] == '0': '1' else: '0'
forged["signature"] = %signature
expectError("tampered receipt rejected",
            proc () = discard approvalStore.grant(forged),
            "bad receipt signature")

let agentApproved = signReceipt(owner.secretKey, "cerys", unregistered)
expectError("an agent may not approve",
            proc () = discard approvalStore.grant(agentApproved),
            "schema")

# -- denial -----------------------------------------------------------------

let deniedRequest = pending(command = @["/bin/echo", "no"])
let denial = signReceipt(owner.secretKey, "human:owner", deniedRequest,
                         decision = "denied", note = "not now")
let denied = approvalStore.grant(denial)
check("a denial settles the request", denied["state"].getStr == "denied")
let deniedCheck = approvalStore.check(denial["id"].getStr, taskId, "exec",
                                  deniedRequest["resource"].getStr, "", "cerys")
check("a denial never authorises", not deniedCheck.allowed and
      "did not approve" in deniedCheck.reason, deniedCheck.reason)

# -- freshness --------------------------------------------------------------

let staleRequest = pending(command = @["/bin/echo", "stale"])
let stale = signReceipt(owner.secretKey, "human:owner", staleRequest,
                        issuedAt = "2020-01-01T00:00:00Z")
expectError("stale receipts are rejected",
            proc () = discard approvalStore.grant(stale),
            "older than the approval window")

let futureRequest = pending(command = @["/bin/echo", "future"])
let future = signReceipt(owner.secretKey, "human:owner", futureRequest,
                         issuedAt = "2999-01-01T00:00:00Z")
expectError("future receipts are rejected",
            proc () = discard approvalStore.grant(future),
            "from the future")

# A short-lived receipt that is granted in time is refused when used too late.
let shortApprovals = openApprovals(database, store, trail, maxAgeSeconds = 1)
let shortRequest = shortApprovals.request(newUlid(), "exec", resource, "cerys")
let shortReceipt = signReceipt(owner.secretKey, "human:owner", shortRequest)
discard shortApprovals.grant(shortReceipt)
let late = shortApprovals.check(shortReceipt["id"].getStr, shortRequest["task"].getStr,
                                "exec", resource, "", "cerys",
                                now = nowSeconds() + 10)
check("a receipt expires before use", not late.allowed and "older" in late.reason,
      late.reason)

# -- no request -------------------------------------------------------------

let orphan = %*{
  "id": newUlid(),
  "task": newUlid(),
  "action": "exec",
  "resource": resource,
  "requested_by": "cerys",
  "approved_by": "human:owner",
  "decision": "approved",
  "issued_at": nowIso(),
  "signature": ""
}
orphan["signature"] = %("ed25519:" & signDetached(bodyWithoutSignature(orphan),
                                                  owner.secretKey))
expectError("a receipt without a request is rejected",
            proc () = discard approvalStore.grant(orphan),
            "no unique pending request")

# -- listing and audit ------------------------------------------------------

check("list filters by state", approvalStore.list("pending").len >= 1)
check("request lookup by task", approvalStore.findByTask(taskId).len >= 1)

let verified = verify(trail.dir)
check("audit chain verifies", verified.ok, verified.error)
var sawRequest, sawApprove, sawCheck = false
for entry in trail.entries(limit = 1000):
  case entry["action"].getStr
  of "approval.request": sawRequest = true
  of "approval.approve": sawApprove = true
  of "approval.check": sawCheck = true
  else: discard
check("audit records the request", sawRequest)
check("audit records the approval", sawApprove)
check("audit records the consumed check", sawCheck)

database.closeDb()
removeDir(dir)
quit(finish())
