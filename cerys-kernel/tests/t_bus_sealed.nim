## B3 phase 3a: sealed bus payloads (ADR-0031).
##
## New payloads are `SEAL1:` text values with a plaintext hash binding. A
## present-but-locked keyfile refuses reads and writes; migration is explicit
## and rollback decrypts in place.

import std/[json, os, strutils]

import cerys_kernel/db
import cerys_kernel/bus as busmod

import ./helpers

let dir = tempDir("bus-sealed")
let keyPath = dir / "state.key"
let keyfilePath = dir / "keys" / "state.key"
var rawKey = newString(32)
for i in 0 ..< 32:
  rawKey[i] = char(i + 1)
writeFile(keyPath, rawKey)
setFilePermissions(keyPath, {fpUserRead, fpUserWrite})
createDir(parentDir(keyfilePath))
writeFile(keyfilePath, "wrapped-key")
setFilePermissions(keyfilePath, {fpUserRead, fpUserWrite})

let database = openDb(dir / "bus.db")
let bus = busmod.openBus(database, keyPath, keyfilePath)
let task = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
let envelope = busmod.newEnvelope("cerys", "editor", "event", task,
                           %*{"topic": "test.event", "data": {"text": "secret-target-payload"}})
let seq = bus.publish(envelope)
check("sealed publish returns a sequence", seq == 1)

let row = database.query("SELECT * FROM envelopes WHERE seq = 1")[0]
check("stored payload is sealed", row["sealed"].getInt == 1)
check("stored payload is not plaintext",
      not row["payload"].getStr.contains("secret-target-payload"))
check("stored payload has a hash binding",
      row["hash"].getStr.startsWith("sha256:"))

let got = bus.get(envelope["id"].getStr)
check("sealed bus get round-trips",
      got["payload"]["data"]["text"].getStr == "secret-target-payload")
check("sealed bus fetch round-trips",
      bus.fetch("editor")[0]["payload"]["data"]["text"].getStr == "secret-target-payload")
check("sealed bus fetchTask round-trips",
      bus.fetchTask(task)[0]["payload"]["data"]["text"].getStr == "secret-target-payload")
check("count works while sealed", bus.count() == 1)
check("lastSeq works while sealed", bus.lastSeq() == 1)

# Locked: the wrapped key remains, the runtime key is gone.
removeFile(keyPath)
let locked = busmod.openBus(database, keyPath, keyfilePath)
check("count works while locked", locked.count() == 1)
checkRaises("locked bus refuses a sealed fetch", proc() = discard locked.fetch("editor"))
checkRaises("locked bus refuses a sealed read", proc() = discard locked.get(envelope["id"].getStr))
checkRaises("locked bus refuses a new publish", proc() = discard locked.publish(
  busmod.newEnvelope("cerys", "editor", "event", task, %*{"topic": "test.event", "data": {"text": "blocked"}})))

# Restore the session key for migration and tamper tests.
writeFile(keyPath, rawKey)
setFilePermissions(keyPath, {fpUserRead, fpUserWrite})

# A bus written before the key is explicit plaintext; migrate/rollback it.
let legacyDir = tempDir("bus-legacy")
let legacyDb = openDb(legacyDir / "bus.db")
let legacy = busmod.openBus(legacyDb)
let legacyEnvelope = busmod.newEnvelope("cerys", "editor", "event", task,
                                 %*{"topic": "test.event", "data": {"text": "legacy-plaintext-payload"}})
discard legacy.publish(legacyEnvelope)
let legacyRow = legacyDb.query("SELECT * FROM envelopes WHERE seq = 1")[0]
check("legacy payload starts plaintext",
      legacyRow["payload"].getStr.contains("legacy-plaintext-payload"))
check("legacy row is unsealed", legacyRow["sealed"].getInt == 0)

let migrator = busmod.openBus(legacyDb, keyPath, keyfilePath)
let dry = migrator.migrateSealed(apply = false)
check("bus dry run reports the legacy row", dry["would_migrate"].getInt == 1)
check("bus dry run leaves it plaintext",
      legacyDb.query("SELECT payload FROM envelopes")[0]["payload"].getStr.contains(
        "legacy-plaintext-payload"))
let applied = migrator.migrateSealed(apply = true)
check("bus migration seals one row", applied["migrated"].getInt == 1)
check("bus migration reports no errors", applied["errors"].len == 0)
let sealedLegacy = legacyDb.query("SELECT * FROM envelopes")[0]
check("bus migration sets the sealed flag", sealedLegacy["sealed"].getInt == 1)
check("bus migration removes plaintext",
      not sealedLegacy["payload"].getStr.contains("legacy-plaintext-payload"))
check("migrated bus row still reads",
      migrator.get(legacyEnvelope["id"].getStr)["payload"]["data"]["text"].getStr ==
        "legacy-plaintext-payload")

let rolled = migrator.rollbackSealed()
check("bus rollback restores one row", rolled["restored"].getInt == 1)
check("bus rollback reports no errors", rolled["errors"].len == 0)
let plainAgain = legacyDb.query("SELECT * FROM envelopes")[0]
check("bus rollback clears the sealed flag", plainAgain["sealed"].getInt == 0)
check("bus rollback restores plaintext",
      plainAgain["payload"].getStr.contains("legacy-plaintext-payload"))

# Tamper refusal: a changed sealed value must not open.
database.exec("UPDATE envelopes SET payload = 'SEAL1:00' WHERE seq = 1")
checkRaises("tampered sealed payload is refused",
            proc() = discard bus.fetch("editor"))

database.closeDb()
legacyDb.closeDb()
removeDir(dir)
removeDir(legacyDir)
quit(finish())
