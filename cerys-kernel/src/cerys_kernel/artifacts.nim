## Content-addressed artifact store.
##
## Artifacts are addressed by `sha256:<hex>` and stored under the state
## directory, never as paths in a contract. Content is written 0600 into a 0700
## tree; the SQLite row only holds metadata. `get` re-hashes the bytes, so a
## tampered file is refused rather than served.

import std/[json, os, strutils]
from std/posix import Stat, S_ISREG, getuid, lstat

import cerys_contracts

import ./audit, ./db, ./sealed, ./sodium, ./timefmt

type
  ArtifactError* = object of CatchableError

  Artifacts* = ref object
    db*: Db
    root*: string
    audit*: AuditLog
    maxBytes*: int
    stateKeyPath*: string
    keyfilePath*: string

const
  DefaultMaxBytes* = 16 * 1024 * 1024
  IdPrefix* = "sha256:"

  Schema = """
CREATE TABLE IF NOT EXISTS artifacts (
  id          TEXT PRIMARY KEY,
  mime        TEXT NOT NULL,
  bytes       INTEGER NOT NULL,
  sensitivity TEXT NOT NULL,
  origin      TEXT NOT NULL,
  title       TEXT,
  created     TEXT NOT NULL,
  sealed      INTEGER NOT NULL DEFAULT 0,
  meta_sealed INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_artifacts_created ON artifacts(created);
"""

proc validArtifactId*(id: string): bool =
  if not id.startsWith(IdPrefix) or id.len != IdPrefix.len + 64:
    return false
  for ch in id[IdPrefix.len .. ^1]:
    if ch notin {'0'..'9', 'a'..'f'}:
      return false
  true

proc openArtifacts*(db: Db, root: string, audit: AuditLog,
                    maxBytes = DefaultMaxBytes,
                    stateKeyPath = "", keyfilePath = ""): Artifacts =
  createDir(root)
  setFilePermissions(root, {fpUserRead, fpUserWrite, fpUserExec})
  db.exec(Schema)
  # Additive migration for stores created before that. A duplicate
  # column is the expected "already migrated" case.
  for statement in [
    "ALTER TABLE artifacts ADD COLUMN sealed INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE artifacts ADD COLUMN meta_sealed INTEGER NOT NULL DEFAULT 0"]:
    try:
      db.exec(statement)
    except DbError:
      discard
  Artifacts(db: db, root: root, audit: audit, maxBytes: maxBytes,
            stateKeyPath: stateKeyPath, keyfilePath: keyfilePath)

proc artifactPath(root, id: string): string =
  let hex = id[IdPrefix.len .. ^1]
  root / hex[0 ..< 2] / hex[2 .. ^1]

proc activeKey(store: Artifacts): string =
  ## The raw session key, or "" when no runtime key exists. A file that isn't this user's
  ## own regular file is refused (anybody can put one into /dev/shm).
  if store.stateKeyPath.len == 0:
    return ""
  var info: Stat
  if lstat(store.stateKeyPath.cstring, info) != 0:
    return ""
  if not S_ISREG(info.st_mode) or info.st_uid != getuid():
    raise newException(ArtifactError, "artifact state key's file isn't yours")
  let raw = readFile(store.stateKeyPath)
  if raw.len != KeyBytes:
    raise newException(ArtifactError, "artifact state key has the wrong size")
  raw

proc keyLocked(store: Artifacts): bool =
  ## A wrapped key exists but the session key was not unlocked.
  store.keyfilePath.len > 0 and fileExists(store.keyfilePath) and
    store.activeKey().len == 0

proc isSealed(row: JsonNode): bool =
  row.kind == JObject and row.hasKey("sealed") and
    row["sealed"].kind == JInt and row["sealed"].getInt == 1

proc isMetaSealed(row: JsonNode): bool =
  row.kind == JObject and row.hasKey("meta_sealed") and
    row["meta_sealed"].kind == JInt and row["meta_sealed"].getInt == 1

proc rowToArtifact(store: Artifacts, row: JsonNode, allowLocked = false): JsonNode =
  result = %*{
    "id": row["id"],
    "mime": row["mime"],
    "bytes": row["bytes"],
    "sensitivity": row["sensitivity"],
    "created": row["created"]
  }
  var originText = row["origin"].getStr
  var title = if row["title"].kind == JString: row["title"].getStr else: ""
  if isMetaSealed(row):
    let key = store.activeKey()
    if key.len == 0:
      if not allowLocked:
        raise newException(ArtifactError,
          "artifact metadata is encrypted and the state is locked")
      result["origin"] = %*{"app": "cerys-kernel"}
      result["locked"] = %true
      return
    try:
      originText = openText(originText, key)
      if title.len > 0:
        title = openText(title, key)
    except SealedTextError as exc:
      raise newException(ArtifactError,
        "artifact metadata is not authentic: " & exc.msg)
  try:
    result["origin"] = parseJson(originText)
  except JsonParsingError:
    result["origin"] = %*{"app": "cerys-kernel"}
  if title.len > 0:
    result["title"] = %title

proc put*(store: Artifacts, content, mime, sensitivity: string,
           origin: JsonNode, title = ""): JsonNode =
  ## Store `content` and return the schema-valid `Artifact`. Writing the same
  ## bytes twice is idempotent: the id is the content hash. With an unlocked
  ## B3 state key the stored bytes are sealed; the id stays the SHA-256 of the
  ## plaintext (the artifact decision).
  if content.len > store.maxBytes:
    raise newException(ArtifactError, "artifact exceeds the size limit")
  if origin == nil or origin.kind != JObject:
    raise newException(ArtifactError, "origin object required")
  if store.keyLocked():
    raise newException(ArtifactError,
      "artifact state is locked; run `cerys-desktop state unlock` first")

  let key = store.activeKey()
  if key.len == 0 and store.db.scalarInt(
      "SELECT COUNT(*) AS n FROM artifacts WHERE sealed = 1 OR meta_sealed = 1") > 0:
    raise newException(ArtifactError,
      "artifact store has sealed rows but no state key; restore the wrapped keyfile")
  let sealed = key.len > 0
  let id = IdPrefix & sha256Hex(content)
  var artifact = %*{
    "id": id,
    "mime": mime,
    "bytes": content.len,
    "sensitivity": sensitivity,
    "origin": origin,
    "created": nowIso()
  }
  if title.len > 0:
    artifact["title"] = %title
  try:
    validateDef(artifact, "primitives", "/$defs/Artifact")
  except ContractError as e:
    raise newException(ArtifactError, "schema: " & e.msg)

  let path = artifactPath(store.root, id)
  let dir = parentDir(path)
  createDir(dir)
  setFilePermissions(dir, {fpUserRead, fpUserWrite, fpUserExec})
  let existing = store.db.queryOne("SELECT * FROM artifacts WHERE id = ?",
                                   [vText(id)])
  let stored = if sealed: sealRaw(content, key) else: content
  if not fileExists(path):
    let temporary = path & ".tmp-" & $getCurrentProcessId()
    writeFile(temporary, stored)
    setFilePermissions(temporary, {fpUserRead, fpUserWrite})
    moveFile(temporary, path)
  else:
    # Never accept a corrupt cache: the bytes must still match the id. A
    # plaintext file stays plaintext until the explicit migration; a sealed
    # file needs the current key.
    let raw = readFile(path)
    let existingSealed = isSealed(existing)
    let existingContent =
      if existingSealed:
        if key.len == 0:
          raise newException(ArtifactError,
            "artifact is encrypted and the state is locked: " & id)
        try:
          openRaw(raw, key)
        except ValueError:
          raise newException(ArtifactError,
            "artifact content is not authentic: " & id)
      else:
        raw
    if IdPrefix & sha256Hex(existingContent) != id:
      raise newException(ArtifactError, "stored artifact does not match its id")
    if sealed and not existingSealed:
      raise newException(ArtifactError,
        "artifact is stored in plaintext; run the explicit state migration")

  if existing.kind == JObject:
    if sealed and not isMetaSealed(existing):
      raise newException(ArtifactError,
        "artifact metadata is stored in plaintext; run the explicit state migration")
    return rowToArtifact(store, existing)

  let originText = canonicalJson(origin)
  let storedOrigin = if sealed: sealText(originText, key) else: originText
  let storedTitle = if title.len == 0: ""
                    elif sealed: sealText(title, key)
                    else: title
  store.db.exec(
    """INSERT INTO artifacts
       (id, mime, bytes, sensitivity, origin, title, created, sealed, meta_sealed)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
    [vText(id), vText(mime), vInt(content.len), vText(sensitivity),
     vText(storedOrigin),
     (if storedTitle.len > 0: vText(storedTitle) else: vNull()),
     vText(artifact["created"].getStr), vInt(if sealed: 1 else: 0),
     vInt(if sealed: 1 else: 0)])

  discard store.audit.record("cerys-kernel", "artifact.put", id, "allow", "", "",
                             %*{"mime": mime, "bytes": content.len,
                                "sensitivity": sensitivity, "origin": origin,
                                "sealed": sealed})
  artifact

proc get*(store: Artifacts, id: string): JsonNode =
  ## Returns `{artifact, content}`; refuses an unknown or tampered artifact.
  if not validArtifactId(id):
    raise newException(ArtifactError, "not an artifact id: " & id)
  let row = store.db.queryOne("SELECT * FROM artifacts WHERE id = ?", [vText(id)])
  if row.kind == JNull:
    raise newException(ArtifactError, "no such artifact: " & id)
  if store.keyLocked() and row["sensitivity"].getStr in ["private", "secret"]:
    raise newException(ArtifactError,
      "artifact is private and the state is locked: " & id)
  let path = artifactPath(store.root, id)
  if not fileExists(path):
    raise newException(ArtifactError, "artifact content is missing: " & id)
  let raw = readFile(path)
  var content = raw
  if isSealed(row):
    let key = store.activeKey()
    if key.len == 0:
      raise newException(ArtifactError,
        "artifact is encrypted and the state is locked: " & id)
    try:
      content = openRaw(raw, key)
    except ValueError:
      raise newException(ArtifactError,
        "artifact content is not authentic: " & id)
  if IdPrefix & sha256Hex(content) != id:
    raise newException(ArtifactError, "artifact content hash mismatch: " & id)
  %*{"artifact": rowToArtifact(store, row, allowLocked = true), "content": content}

proc has*(store: Artifacts, id: string): bool =
  validArtifactId(id) and
    store.db.queryOne("SELECT id FROM artifacts WHERE id = ?", [vText(id)]).kind == JObject

proc count*(store: Artifacts): int64 =
  store.db.scalarInt("SELECT COUNT(*) AS n FROM artifacts")

proc list*(store: Artifacts, limit = 100): seq[JsonNode] =
  let rows = store.db.query(
    "SELECT * FROM artifacts ORDER BY created DESC LIMIT ?", [vInt(limit)])
  for row in rows: result.add(rowToArtifact(store, row, allowLocked = true))

proc migrateSealed*(store: Artifacts, apply = false): JsonNode =
  ## Encrypt plaintext artifacts (dry-run by default). A sealed rollback copy is kept at
  ## `<path>.rollback.sealed` until an explicit rollback; a failed verification
  ## leaves the original in place. Never runs while the state is locked.
  let key = store.activeKey()
  if key.len == 0:
    raise newException(ArtifactError,
      "artifact state is locked; run `cerys-desktop state unlock` first")
  let rows = store.db.query("SELECT * FROM artifacts WHERE sealed = 0", [])
  var planned = 0
  var migrated = 0
  var errors = newJArray()
  var files = newJArray()
  for row in rows:
    let id = row["id"].getStr
    let path = artifactPath(store.root, id)
    if not fileExists(path):
      errors.add(%*{"id": id, "error": "content is missing"})
      continue
    let raw = readFile(path)
    if IdPrefix & sha256Hex(raw) != id:
      errors.add(%*{"id": id, "error": "content hash mismatch"})
      continue
    planned.inc
    files.add(%id)
    if not apply: continue
    let backup = path & ".rollback.sealed"
    let legacy = path & ".plaintext.bak"
    try:
      if not fileExists(backup):
        let sealedBackup = sealText(raw, key)
        writeFile(backup, sealedBackup)
        setFilePermissions(backup, {fpUserRead, fpUserWrite})
        if openText(readFile(backup), key) != raw:
          raise newException(ArtifactError, "rollback copy verification mismatch")
      if fileExists(legacy):
        if not fileExists(backup):
          let sealedLegacy = sealText(readFile(legacy), key)
          writeFile(backup, sealedLegacy)
          setFilePermissions(backup, {fpUserRead, fpUserWrite})
          if openText(readFile(backup), key) != readFile(legacy):
            raise newException(ArtifactError, "legacy rollback copy verification mismatch")
        removeFile(legacy)
      let sealed = sealRaw(raw, key)
      let temporary = path & ".tmp-" & $getCurrentProcessId()
      writeFile(temporary, sealed)
      setFilePermissions(temporary, {fpUserRead, fpUserWrite})
      moveFile(temporary, path)
      if openRaw(readFile(path), key) != raw:
        raise newException(ArtifactError, "verification mismatch")
      store.db.exec("UPDATE artifacts SET sealed = 1 WHERE id = ?", [vText(id)])
      discard store.audit.record("cerys-kernel", "artifact.migrate", id, "allow",
                                 "", "", %*{"sealed": true})
      migrated.inc
    except CatchableError as exc:
      errors.add(%*{"id": id, "error": exc.msg})

  # Metadata is a separate flag so an old store can have sealed content with
  # plaintext title/origin (or the reverse).
  let metaRows = store.db.query("SELECT * FROM artifacts WHERE meta_sealed = 0", [])
  var metaPlanned = 0
  var metaMigrated = 0
  for row in metaRows:
    let id = row["id"].getStr
    let originText = row["origin"].getStr
    let title = if row["title"].kind == JString: row["title"].getStr else: ""
    metaPlanned.inc
    if not apply: continue
    try:
      let storedOrigin = sealText(originText, key)
      let storedTitle = if title.len > 0: sealText(title, key) else: ""
      if openText(storedOrigin, key) != originText or
         (storedTitle.len > 0 and openText(storedTitle, key) != title):
        raise newException(ArtifactError, "verification mismatch")
      store.db.exec(
        "UPDATE artifacts SET origin = ?, title = ?, meta_sealed = 1 " &
        "WHERE id = ? AND meta_sealed = 0",
        [vText(storedOrigin),
         (if storedTitle.len > 0: vText(storedTitle) else: vNull()), vText(id)])
      if store.db.changes() != 1:
        raise newException(ArtifactError, "row changed during migration")
      metaMigrated.inc
    except CatchableError as exc:
      errors.add(%*{"id": id, "error": exc.msg})
  %*{"dry_run": not apply, "would_migrate": planned, "migrated": migrated,
     "would_seal_meta": metaPlanned, "meta_migrated": metaMigrated,
     "errors": errors, "files": files}

proc rollbackSealed*(store: Artifacts): JsonNode =
  ## Restore the plaintext backups written by `migrateSealed`. A sealed
  ## artifact with no backup was written after unlock, not migrated; it is
  ## skipped rather than treated as an error.
  let rows = store.db.query("SELECT * FROM artifacts WHERE sealed = 1", [])
  var restored = 0
  var skipped = 0
  var errors = newJArray()
  let key = store.activeKey()
  for row in rows:
    let id = row["id"].getStr
    let path = artifactPath(store.root, id)
    let backup = path & ".rollback.sealed"
    let legacy = path & ".plaintext.bak"
    if not fileExists(backup) and not fileExists(legacy):
      skipped.inc
      continue
    try:
      var raw = ""
      if fileExists(backup):
        if key.len == 0:
          raise newException(ArtifactError, "state is locked")
        raw = openText(readFile(backup), key)
      else:
        raw = readFile(legacy)
      if IdPrefix & sha256Hex(raw) != id:
        errors.add(%*{"id": id, "error": "backup hash mismatch"})
        continue
      let temporary = path & ".tmp-" & $getCurrentProcessId()
      writeFile(temporary, raw)
      setFilePermissions(temporary, {fpUserRead, fpUserWrite})
      moveFile(temporary, path)
      store.db.exec("UPDATE artifacts SET sealed = 0 WHERE id = ?", [vText(id)])
      if fileExists(backup): removeFile(backup)
      if fileExists(legacy): removeFile(legacy)
      discard store.audit.record("cerys-kernel", "artifact.rollback", id, "allow",
                                 "", "", %*{"sealed": false})
      restored.inc
    except CatchableError as exc:
      errors.add(%*{"id": id, "error": exc.msg})
  var metaRestored = 0
  for row in store.db.query("SELECT * FROM artifacts WHERE meta_sealed = 1", []):
    let id = row["id"].getStr
    if key.len == 0:
      errors.add(%*{"id": id, "error": "state is locked"})
      continue
    try:
      let originText = openText(row["origin"].getStr, key)
      let title = if row["title"].kind == JString:
                    openText(row["title"].getStr, key)
                  else: ""
      store.db.exec(
        "UPDATE artifacts SET origin = ?, title = ?, meta_sealed = 0 WHERE id = ?",
        [vText(originText), (if title.len > 0: vText(title) else: vNull()),
         vText(id)])
      if store.db.changes() != 1:
        raise newException(ArtifactError, "row changed during rollback")
      metaRestored.inc
    except CatchableError as exc:
      errors.add(%*{"id": id, "error": exc.msg})
  %*{"restored": restored, "skipped": skipped, "meta_restored": metaRestored,
     "errors": errors}
