## B3 phase-3b: sealed approval request/receipt fields (ADR-0031).
##
## `resource` is stored sealed with a plaintext `sha256(resource)` blind index;
## `note`, `detail` and the signed receipt JSON are sealed. The lock story is
## counts-only for pending requests.

import std/[json, os, strutils]

import cerys_kernel/[approvals, audit, db, policy, sealed, sodium, timefmt, ulid]

import ./helpers, ./receipts

let dir = tempDir("approval-sealed")
let keyPath = dir / "state.key"
let keyfilePath = dir / "keys" / "state.key"
var rawKey = newString(32)
for i in 0 ..< 32:
  rawKey[i] = char(i + 11)
writeFile(keyPath, rawKey)
setFilePermissions(keyPath, {fpUserRead, fpUserWrite})
createDir(parentDir(keyfilePath))
writeFile(keyfilePath, "wrapped-key")
setFilePermissions(keyfilePath, {fpUserRead, fpUserWrite})

let database = openDb(dir / "approval.db")
let owner = newKeypair()
let policyStore = openPolicy(database)
policyStore.addIssuer("human:owner", owner.publicKey)
let trail = openAudit(database, dir / "audit",
                          stateKeyPath = keyPath, keyfilePath = keyfilePath)
let store = openApprovals(database, policyStore, trail,
                          stateKeyPath = keyPath, keyfilePath = keyfilePath)
let taskId = newUlid()
let resource = "fs.write:/home/user/secret-target.txt"
let detail = %*{"target": "secret-target.txt", "scope": "private"}
let request = store.request(taskId, "fs.write", resource, "cerys",
                            note = "approve secret-target", detail = detail)
let requestId = request["id"].getStr

let row = database.query("SELECT * FROM approval_request WHERE id = ?",
                         [vText(requestId)])[0]
check("approval resource is sealed", row["sealed"].getInt == 1)
check("approval resource is not plaintext", not row["resource"].getStr.contains("secret-target"))
check("approval note is not plaintext", not row["note"].getStr.contains("approve secret-target"))
check("approval detail is not plaintext", not row["detail"].getStr.contains("secret-target"))
check("approval blind index is sha256", row["resource_hash"].getStr == sealedHash(resource))
check("approval request reads back resource",
      store.getRequest(requestId)["resource"].getStr == resource)
check("approval request reads back note",
      store.getRequest(requestId)["note"].getStr == "approve secret-target")
check("approval request reads back detail",
      store.getRequest(requestId)["detail"]["target"].getStr == "secret-target.txt")
check("approval list reads back", store.list()[0]["resource"].getStr == resource)

let receipt = signReceipt(owner.secretKey, "human:owner", request, note = "yes")
let settled = store.grant(receipt)
check("sealed approval grant settles", settled["state"].getStr == "approved")
let receiptRow = database.query("SELECT * FROM approval_receipt WHERE id = ?",
                                [vText(receipt["id"].getStr)])[0]
check("approval receipt is sealed", receiptRow["sealed"].getInt == 1)
check("approval receipt is not plaintext",
      not receiptRow["receipt"].getStr.contains("secret-target"))
check("approval receipt reads back",
      store.getReceipt(receipt["id"].getStr)["receipt"]["resource"].getStr == resource)
let consumed = store.check(receipt["id"].getStr, taskId, "fs.write", resource, "",
                           "cerys")
check("sealed receipt is consumed once", consumed.allowed, consumed.reason)

# Locked: the wrapped key remains, the runtime key is gone.
removeFile(keyPath)
let locked = openApprovals(database, policyStore, trail,
                           stateKeyPath = keyPath, keyfilePath = keyfilePath)
check("pending count works while locked", locked.pendingCount() == 0)
checkRaises("locked approvals refuse a request read",
            proc() = discard locked.getRequest(requestId))
checkRaises("locked approvals refuse a new request",
            proc() = discard locked.request(taskId, "fs.write", resource, "cerys"))
checkRaises("locked approvals refuse a grant",
            proc() = discard locked.grant(receipt))
let denied = locked.check(receipt["id"].getStr, taskId, "fs.write", resource, "",
                          "cerys")
check("locked approval check fails closed", not denied.allowed)
check("locked approval check names the lock", "locked" in denied.reason)

# Restore the session key for the migration half.
writeFile(keyPath, rawKey)
setFilePermissions(keyPath, {fpUserRead, fpUserWrite})

# A legacy plaintext request/receipt is migrated explicitly and rolled back.
let legacyDir = tempDir("approval-legacy")
let legacyDb = openDb(legacyDir / "approval.db")
let legacyPolicy = openPolicy(legacyDb)
legacyPolicy.addIssuer("human:owner", owner.publicKey)
let legacyTrail = openAudit(legacyDb, legacyDir / "audit")
let legacy = openApprovals(legacyDb, legacyPolicy, legacyTrail)
let legacyTask = newUlid()
let legacyResource = "exec:sha256:" & "a".repeat(64)
let legacyRequest = legacy.request(legacyTask, "exec", legacyResource, "cerys",
                                   note = "legacy note", detail = %*{"k": "legacy"})
let legacyReceipt = signReceipt(owner.secretKey, "human:owner", legacyRequest)
discard legacy.grant(legacyReceipt)
let legacyRow = legacyDb.query("SELECT * FROM approval_request")[0]
check("legacy request starts plaintext", legacyRow["sealed"].getInt == 0)
check("legacy request resource is plaintext",
      legacyRow["resource"].getStr == legacyResource)
let receiptText = legacyDb.query("SELECT * FROM approval_receipt")[0]["receipt"].getStr
check("legacy receipt starts plaintext", receiptText.contains("human:owner"))

let migrator = openApprovals(legacyDb, legacyPolicy, legacyTrail,
                             stateKeyPath = keyPath, keyfilePath = keyfilePath)
let dry = migrator.migrateSealed(apply = false)
check("approval dry run reports requests and receipts", dry["would_seal"].getInt == 2)
let applied = migrator.migrateSealed(apply = true)
check("approval migration seals two rows", applied["sealed"].getInt == 2)
check("approval migration reports no errors", applied["errors"].len == 0)
let sealedRow = legacyDb.query("SELECT * FROM approval_request")[0]
check("migrated approval resource is sealed",
      not sealedRow["resource"].getStr.contains(legacyResource))
check("migrated approval blind index is set",
      sealedRow["resource_hash"].getStr == sealedHash(legacyResource))
check("migrated approval reads back",
      migrator.getRequest(legacyRow["id"].getStr)["resource"].getStr == legacyResource)
check("migrated receipt reads back",
      migrator.getReceipt(legacyReceipt["id"].getStr)["receipt"]["resource"].getStr ==
        legacyResource)

let rolled = migrator.rollbackSealed()
check("approval rollback restores two rows", rolled["restored"].getInt == 2)
check("approval rollback reports no errors", rolled["errors"].len == 0)
check("approval rollback restores resource",
      legacyDb.query("SELECT * FROM approval_request")[0]["resource"].getStr ==
        legacyResource)
check("approval rollback restores receipt",
      legacyDb.query("SELECT * FROM approval_receipt")[0]["receipt"].getStr.contains(
        "human:owner"))

# Tamper refusal: a changed sealed resource must not open.
database.exec("UPDATE approval_request SET resource = 'SEAL1:00' WHERE id = '" &
              requestId & "'")
checkRaises("tampered approval resource is refused",
            proc() = discard store.getRequest(requestId))

database.closeDb()
legacyDb.closeDb()
removeDir(dir)
removeDir(legacyDir)
quit(finish())
