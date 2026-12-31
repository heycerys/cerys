## Sealed artifact store.
##
## The content address stays SHA-256(plaintext); the bytes on disk are sealed
## with the raw 32-byte runtime key. A locked state refuses private writes and
## reads; migration keeps a plaintext backup until explicit rollback.

import std/[json, os, strutils]

import cerys_kernel/[artifacts, audit, db]

import ./helpers

let dir = tempDir("artifact-sealed")
let database = openDb(dir / "artifact.db")
let trail = openAudit(database, dir / "audit")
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

let store = openArtifacts(database, dir / "blobs", trail,
                          stateKeyPath = keyPath, keyfilePath = keyfilePath)
let content = """{"target":"example.com","private":true}"""
let origin = %*{"app": "plugin:example"}
let artifact = store.put(content, "application/json", "private", origin)
let id = artifact["id"].getStr
let hex = id[7 .. ^1]
let blob = dir / "blobs" / hex[0 ..< 2] / hex[2 .. ^1]

check("sealed artifact exists", fileExists(blob))
check("sealed artifact is not plaintext", not readFile(blob).contains("example.com"))
check("sealed artifact round-trips", store.get(id)["content"].getStr == content)
let metaRow = database.query("SELECT * FROM artifacts WHERE id = ?", [vText(id)])[0]
check("artifact metadata is sealed", metaRow["meta_sealed"].getInt == 1)
check("artifact origin is not plaintext",
      not metaRow["origin"].getStr.contains("plugin:example"))
check("sealed artifact metadata round-trips",
      store.get(id)["artifact"]["origin"]["app"].getStr == "plugin:example")
check("sealed put is idempotent", store.put(content, "application/json",
      "private", origin)["id"].getStr == id)

# Locked: the wrapped key remains, the runtime key is gone.
removeFile(keyPath)
let locked = openArtifacts(database, dir / "blobs", trail,
                           stateKeyPath = keyPath, keyfilePath = keyfilePath)
checkRaises("locked store refuses a new artifact",
            proc() = discard locked.put(content & "2", "application/json",
                                        "private", origin))
checkRaises("locked store refuses a sealed read",
            proc() = discard locked.get(id))

# Restore the session key for the migration half.
writeFile(keyPath, rawKey)
setFilePermissions(keyPath, {fpUserRead, fpUserWrite})

# A store written before the key is explicit plaintext; migrate it with a
# backup, verify, then roll back.
let plainRoot = dir / "plain"
let plainDb = openDb(dir / "plain.db")
let plainTrail = openAudit(plainDb, dir / "plain-audit")
let plain = openArtifacts(plainDb, plainRoot, plainTrail)
let plainContent = "legacy plaintext artifact"
let plainArtifact = plain.put(plainContent, "text/plain", "internal", origin)
let plainId = plainArtifact["id"].getStr
let plainHex = plainId[7 .. ^1]
let plainBlob = plainRoot / plainHex[0 ..< 2] / plainHex[2 .. ^1]
check("legacy artifact starts plaintext", readFile(plainBlob) == plainContent)
let plainMeta = plainDb.query("SELECT * FROM artifacts WHERE id = ?",
                              [vText(plainId)])[0]
check("legacy artifact metadata starts plaintext",
      plainMeta["meta_sealed"].getInt == 0 and
        plainMeta["origin"].getStr.contains("plugin:example"))

let migrator = openArtifacts(plainDb, plainRoot, plainTrail,
                             stateKeyPath = keyPath, keyfilePath = keyfilePath)
let dry = migrator.migrateSealed(apply = false)
check("dry run reports the legacy artifact", dry["would_migrate"].getInt == 1)
check("dry run leaves it plaintext", readFile(plainBlob) == plainContent)
let applied = migrator.migrateSealed(apply = true)
check("migration seals one artifact", applied["migrated"].getInt == 1)
check("migration wrote no errors", applied["errors"].len == 0)
check("migration keeps a sealed rollback copy",
      fileExists(plainBlob & ".rollback.sealed"))
check("migration leaves no plaintext backup",
      not fileExists(plainBlob & ".plaintext.bak"))
check("rollback copy hides artifact plaintext",
      not readFile(plainBlob & ".rollback.sealed").contains(plainContent))
check("migrated artifact is not plaintext",
      not readFile(plainBlob).contains(plainContent))
check("migrated artifact still reads", migrator.get(plainId)["content"].getStr == plainContent)
let migratedMeta = plainDb.query("SELECT * FROM artifacts WHERE id = ?",
                                 [vText(plainId)])[0]
check("migrated artifact metadata is sealed", migratedMeta["meta_sealed"].getInt == 1)
check("migrated artifact metadata is not plaintext",
      not migratedMeta["origin"].getStr.contains("plugin:example"))
check("migrated artifact metadata reads back",
      migrator.get(plainId)["artifact"]["origin"]["app"].getStr == "plugin:example")

let rolled = migrator.rollbackSealed()
check("rollback restores one artifact", rolled["restored"].getInt == 1)
check("rollback has nothing to skip in the legacy store",
      rolled["skipped"].getInt == 0)
check("rollback removes the sealed bytes", readFile(plainBlob) == plainContent)
check("rollback removes the sealed backup", not fileExists(plainBlob & ".rollback.sealed"))
check("rollback removes no legacy plaintext backup", not fileExists(plainBlob & ".plaintext.bak"))
check("rollback artifact still reads", migrator.get(plainId)["content"].getStr == plainContent)
let rolledMeta = plainDb.query("SELECT * FROM artifacts WHERE id = ?",
                               [vText(plainId)])[0]
check("rollback metadata is plaintext", rolledMeta["meta_sealed"].getInt == 0)
check("rollback metadata is readable", rolledMeta["origin"].getStr.contains("plugin:example"))

let verified = verify(trail.dir)
check("audit chain verifies after sealed artifact operations", verified.ok, verified.error)

database.closeDb()
plainDb.closeDb()
removeDir(dir)
quit(finish())
