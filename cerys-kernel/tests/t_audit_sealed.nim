## Sealed audit trail segments and index.
##
## v2 lines keep the structural frame plaintext and seal the entry content.
## Full verification needs the runtime key; locked verification is structural
## only. Migration rewrites legacy lines with a sealed `.rollback.sealed`
## copy and rollback restores it.

import std/[json, os, strutils]

import cerys_kernel/[audit, db]

import ./helpers

let dir = tempDir("audit-sealed")
let keyPath = dir / "state.key"
let keyfilePath = dir / "keys" / "state.key"
var rawKey = newString(32)
for i in 0 ..< 32:
  rawKey[i] = char(i + 7)
writeFile(keyPath, rawKey)
setFilePermissions(keyPath, {fpUserRead, fpUserWrite})
createDir(parentDir(keyfilePath))
writeFile(keyfilePath, "wrapped-key")
setFilePermissions(keyfilePath, {fpUserRead, fpUserWrite})

let database = openDb(dir / "audit.db")
let trail = openAudit(database, dir / "audit",
                          stateKeyPath = keyPath, keyfilePath = keyfilePath)
discard trail.record("cerys", "fs.read", "/home/user/secret-target.txt",
                         "allow", "", "01ARZ3NDEKTSV4RRFFQ69G5FAV",
                         %*{"detail": "secret-detail-value"})
discard trail.record("editor", "fs.write", "/home/user/output.txt",
                         "deny", "", "01ARZ3NDEKTSV4RRFFQ69G5FAV",
                         %*{"reason": "scope"})

let segment = dir / "audit" / "trail-0001.log"
let text = readFile(segment)
check("sealed audit trail line hides the resource", not text.contains("secret-target.txt"))
check("sealed audit trail line hides the detail", not text.contains("secret-detail-value"))
check("sealed audit trail line keeps structural seq", text.contains("\"seq\":1"))
check("sealed audit trail line keeps the hash", text.contains("\"hash\":\"sha256:"))
check("sealed audit trail line has a v2 frame", text.contains("\"v\":2"))
check("sealed audit trail line hides the task id", not text.contains("01ARZ3NDEKTSV4RRFFQ69G5FAV"))

let full = trail.verify()
check("unlocked audit trail verifies", full.ok, full.error)
check("unlocked audit trail verified content", full.contentVerified)
check("unlocked audit trail counted entries", full.entries == 2)

let structural = verify(dir / "audit")
check("keyless audit trail is structurally valid", structural.structuralOk, structural.error)
check("keyless audit trail is not fully verified", not structural.ok)
check("keyless audit trail reports no content verification", not structural.contentVerified)
check("keyless audit trail counts entries", structural.entries == 2)

# Locked: a wrapped keyfile exists but the runtime key is gone.
removeFile(keyPath)
let locked = openAudit(database, dir / "audit",
                       stateKeyPath = keyPath, keyfilePath = keyfilePath)
let lockedVerify = locked.verify()
check("locked audit trail is structurally valid", lockedVerify.structuralOk, lockedVerify.error)
check("locked audit trail is not fully verified", not lockedVerify.ok)
check("locked audit trail reports locked", lockedVerify.locked)
checkRaises("locked audit trail refuses a new record",
            proc() = discard locked.record("cerys", "fs.read", "/x", "allow"))
checkRaises("locked audit trail refuses index reads",
            proc() = discard locked.entries())

# Restore the session key for the migration half.
writeFile(keyPath, rawKey)
setFilePermissions(keyPath, {fpUserRead, fpUserWrite})

# A legacy plaintext chain is migrated explicitly and rolled back.
let legacyDir = tempDir("audit-legacy")
let legacyDb = openDb(legacyDir / "audit.db")
let legacy = openAudit(legacyDb, legacyDir / "audit")
discard legacy.record("cerys", "fs.read", "/legacy/secret.txt", "allow", "", "",
                      %*{"note": "legacy-detail"})
let legacySegment = legacyDir / "audit" / "trail-0001.log"
check("legacy audit trail starts plaintext",
      readFile(legacySegment).contains("/legacy/secret.txt"))
check("legacy audit trail verifies", verify(legacy.dir).ok)

let migrator = openAudit(legacyDb, legacyDir / "audit",
                         stateKeyPath = keyPath, keyfilePath = keyfilePath)
let dry = migrator.migrateSealed(apply = false)
check("audit dry run reports the legacy line", dry["would_seal"].getInt == 1)
check("audit dry run leaves it plaintext",
      readFile(legacySegment).contains("/legacy/secret.txt"))
let applied = migrator.migrateSealed(apply = true)
check("audit migration seals one line", applied["sealed"].getInt == 1)
check("audit migration reports no errors", applied["errors"].len == 0)
check("audit migration keeps a sealed rollback copy",
      fileExists(legacySegment & ".rollback.sealed"))
check("audit migration leaves no plaintext backup",
      not fileExists(legacySegment & ".plaintext.bak"))
check("audit rollback copy hides plaintext",
      not readFile(legacySegment & ".rollback.sealed").contains("/legacy/secret.txt"))
check("audit migration removes plaintext from the segment",
      not readFile(legacySegment).contains("/legacy/secret.txt"))
check("migrated audit verifies", migrator.verify().ok, migrator.verify().error)
let indexed = migrator.entries()
check("migrated audit index decrypts resource",
      indexed[0]["resource"].getStr == "/legacy/secret.txt")
check("migrated audit index decrypts detail",
      indexed[0]["detail"]["note"].getStr == "legacy-detail")

let rolled = migrator.rollbackSealed()
check("audit rollback restores one segment", rolled["restored"].getInt == 1)
check("audit rollback reports no errors", rolled["errors"].len == 0)
check("audit rollback removes the sealed backup",
      not fileExists(legacySegment & ".rollback.sealed"))
check("audit rollback removes the legacy backup too",
      not fileExists(legacySegment & ".plaintext.bak"))
check("audit rollback restores plaintext",
      readFile(legacySegment).contains("/legacy/secret.txt"))
check("rolled-back audit verifies", verify(legacy.dir).ok)

# Tamper refusal: a changed sealed value must not verify with the key.
let original = readFile(segment)
let tampered = original.replace("SEAL1:", "SEAL1:0")
writeFile(segment, tampered)
let tamperedVerify = trail.verify()
check("tampered sealed audit trail is refused", not tamperedVerify.ok)
check("tampered sealed audit trail reports an error", tamperedVerify.error.len > 0)
writeFile(segment, original)

database.closeDb()
legacyDb.closeDb()
removeDir(dir)
removeDir(legacyDir)
quit(finish())
