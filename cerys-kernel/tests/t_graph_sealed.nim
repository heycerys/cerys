## B3 phase-3b: sealed entity labels (ADR-0031).
##
## Entity ids, kinds and edges stay plaintext handles; the free-text label is
## sealed. Counts and graph shape remain visible while locked; labels refuse.

import std/[json, os, strutils]

import cerys_kernel/[audit, bus, db, graph]

import ./helpers

let dir = tempDir("graph-sealed")
let keyPath = dir / "state.key"
let keyfilePath = dir / "keys" / "state.key"
var rawKey = newString(32)
for i in 0 ..< 32:
  rawKey[i] = char(i + 17)
writeFile(keyPath, rawKey)
setFilePermissions(keyPath, {fpUserRead, fpUserWrite})
createDir(parentDir(keyfilePath))
writeFile(keyfilePath, "wrapped-key")
setFilePermissions(keyfilePath, {fpUserRead, fpUserWrite})

let database = openDb(dir / "graph.db")
let trail = openAudit(database, dir / "audit",
                          stateKeyPath = keyPath, keyfilePath = keyfilePath)
let messageBus = openBus(database, keyPath, keyfilePath)
let store = openGraph(database, trail, messageBus,
                        stateKeyPath = keyPath, keyfilePath = keyfilePath)
let task = "01ARZ3NDEKTSV4RRFFQ69G5FAV"
let entity = %*{
  "id": "person:jane@example.com",
  "kind": "person",
  "label": "Jane Doe (secret target)",
  "confidence": 0.9
}
let stored = store.put(entity, task = task)
check("sealed entity put reads back", stored["label"].getStr == "Jane Doe (secret target)")
let row = database.query("SELECT * FROM entities WHERE id = ?",
                         [vText("person:jane@example.com")])[0]
check("entity label is sealed", row["sealed"].getInt == 1)
check("entity label is not plaintext", not row["label"].getStr.contains("Jane Doe"))
check("entity id stays a plaintext handle",
      row["id"].getStr == "person:jane@example.com")
check("entity get reads back label",
      store.get("person:jane@example.com")["label"].getStr == "Jane Doe (secret target)")
check("entity list reads back label",
      store.list()[0]["label"].getStr == "Jane Doe (secret target)")

let domain = %*{
  "id": "domain:example.com",
  "kind": "domain",
  "label": "example.com",
  "confidence": 0.8
}
discard store.put(domain, task = task)
let edge = store.link(%*{"from": "person:jane@example.com", "relation": "owns",
                         "to": "domain:example.com", "confidence": 0.9},
                      task = task)
check("linked edge keeps endpoints", edge["from"].getStr == "person:jane@example.com")
let neighbors = store.neighbors("person:jane@example.com")
check("neighbors reads back sealed labels",
      neighbors["nodes"][0]["label"].getStr == "Jane Doe (secret target)")

# Locked: the wrapped key remains, the runtime key is gone.
removeFile(keyPath)
let locked = openGraph(database, trail, messageBus,
                         stateKeyPath = keyPath, keyfilePath = keyfilePath)
check("entity count works while locked", locked.countEntities() == 2)
check("edge count works while locked", locked.countEdges() == 1)
checkRaises("locked graph refuses a label read",
            proc() = discard locked.get("person:jane@example.com"))
checkRaises("locked graph refuses a list",
            proc() = discard locked.list())
checkRaises("locked graph refuses a put",
            proc() = discard locked.put(entity, task = task))
checkRaises("locked graph refuses a label update",
            proc() = discard locked.link(%*{"from": "person:jane@example.com",
                                            "relation": "owns",
                                            "to": "domain:example.com"}, task = task))

# Restore the session key for the migration half.
writeFile(keyPath, rawKey)
setFilePermissions(keyPath, {fpUserRead, fpUserWrite})

# A legacy plaintext label is migrated explicitly and rolled back.
let legacyDir = tempDir("graph-legacy")
let legacyDb = openDb(legacyDir / "graph.db")
let legacyTrail = openAudit(legacyDb, legacyDir / "audit")
let legacyBus = openBus(legacyDb)
let legacy = openGraph(legacyDb, legacyTrail, legacyBus)
discard legacy.put(entity, task = task)
let legacyRow = legacyDb.query("SELECT * FROM entities")[0]
check("legacy label starts plaintext", legacyRow["label"].getStr.contains("Jane Doe"))
check("legacy label is unsealed", legacyRow["sealed"].getInt == 0)

let migrator = openGraph(legacyDb, legacyTrail, legacyBus,
                           stateKeyPath = keyPath, keyfilePath = keyfilePath)
let dry = migrator.migrateSealed(apply = false)
check("graph dry run reports the label", dry["would_seal"].getInt == 1)
let applied = migrator.migrateSealed(apply = true)
check("graph migration seals one label", applied["sealed"].getInt == 1)
check("graph migration reports no errors", applied["errors"].len == 0)
let sealedRow = legacyDb.query("SELECT * FROM entities")[0]
check("graph migration removes plaintext",
      not sealedRow["label"].getStr.contains("Jane Doe"))
check("graph migration reads back",
      migrator.get("person:jane@example.com")["label"].getStr ==
        "Jane Doe (secret target)")

let rolled = migrator.rollbackSealed()
check("graph rollback restores one label", rolled["restored"].getInt == 1)
check("graph rollback reports no errors", rolled["errors"].len == 0)
check("graph rollback restores plaintext",
      legacyDb.query("SELECT * FROM entities")[0]["label"].getStr.contains("Jane Doe"))

# Tamper refusal: a changed sealed label must not open.
database.exec("UPDATE entities SET label = 'SEAL1:00' " &
              "WHERE id = 'person:jane@example.com'")
checkRaises("tampered graph label is refused",
            proc() = discard store.get("person:jane@example.com"))

database.closeDb()
legacyDb.closeDb()
removeDir(dir)
removeDir(legacyDir)
quit(finish())
