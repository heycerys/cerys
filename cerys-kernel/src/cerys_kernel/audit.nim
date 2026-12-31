## Audit trail: hash-chained, append-only audit.
##
## The segment files are authoritative; the SQLite table is an index that can be
## rebuilt and is never trusted by `verify`. With an unlocked B3 state key each
## entry is written as a sealed v2 line; a legacy plaintext line stays readable
## and is migrated only by an explicit action.

import std/[algorithm, json, os, posix, strutils]

import cerys_contracts

import ./db, ./sealed, ./sodium, ./timefmt

type
  AuditError* = object of CatchableError

  AuditVerify* = object
    ok*: bool
    structuralOk*: bool
    contentVerified*: bool
    locked*: bool
    entries*: int
    torn*: int
    error*: string

  AuditLog* = ref object
    dir*: string
    db*: Db
    seqNo*: int64
    lastHash*: string
    segment*: int
    segmentPath*: string
    segmentSize*: int64
    maxSegmentBytes*: int64
    stateKeyPath*: string
    keyfilePath*: string
    sealedPresent*: bool
    tornBytes*: int            ## of an unfinished last line set aside at the start

const IndexSchema = """
CREATE TABLE IF NOT EXISTS audit (
  seq           INTEGER PRIMARY KEY,
  ts            TEXT NOT NULL,
  actor         TEXT NOT NULL,
  action        TEXT NOT NULL,
  resource      TEXT NOT NULL,
  capability_id TEXT,
  task_id       TEXT,
  decision      TEXT NOT NULL,
  detail        TEXT NOT NULL,
  prev_hash     TEXT NOT NULL,
  hash          TEXT NOT NULL,
  sealed        INTEGER NOT NULL DEFAULT 0
);
"""

const ZeroHash* = "sha256:0000000000000000000000000000000000000000000000000000000000000000"

const SegmentPrefix = "trail-"
const TipName = "trail.tip"

proc segmentName(index: int): string =
  SegmentPrefix & align($index, 4, '0') & ".log"

proc tipPath(dir: string): string = dir / TipName

proc listSegments*(dir: string): seq[tuple[index: int, path: string]] =
  if not dirExists(dir):
    return
  for kind, path in walkDir(dir):
    if kind != pcFile:
      continue
    let name = extractFilename(path)
    if name.startsWith(SegmentPrefix) and name.endsWith(".log"):
      let middle = name[SegmentPrefix.len ..< name.len - 4]
      try:
        result.add((parseInt(middle), path))
      except ValueError:
        discard
  result.sort(proc(a, b: tuple[index: int, path: string]): int = cmp(a.index, b.index))

proc appendLine(path, line: string) =
  var file = open(path, fmAppend)
  defer: file.close()
  file.write(line & "\n")
  file.flushFile()
  discard fsync(cint(getFileHandle(file)))

proc setTornAside(path: string): int =
  ## A crash or a full disk can leave the last line half written. Its bytes move
  ## to a file beside the segment and the chain goes on after the last whole
  ## entry. Only a line without its newline is torn; anything else that can't be
  ## read is tampering and stays an error.
  let text = readFile(path)
  if text.len == 0 or text[^1] == '\n': return 0
  let whole = text.rfind('\n') + 1
  let last = text[whole .. ^1]
  try:
    if parseJson(last){"hash"} != nil:
      appendLine(path, "")             # all there but its newline
      return 0
  except JsonParsingError:
    discard
  let aside = path & ".torn-" & $nowSeconds()
  let temporary = path & ".tmp-" & $getCurrentProcessId()
  for (target, content) in [(aside, last), (temporary, text[0 ..< whole])]:
    writeFile(target, content)
    setFilePermissions(target, {fpUserRead, fpUserWrite})
  moveFile(temporary, path)
  last.len

proc rebuildIndex(log: AuditLog)
proc activeKey(log: AuditLog): string

proc writeTip(dir: string, key: string, seqNo: int64, hash: string) =
  ## Authenticated tip (seq + chain hash), separate from the appendable segments.
  ## The MAC is sealed with the unlocked state key when there is one; a plain tip
  ## still catches tail truncation/rewrite against the database and files.
  var tip = %*{"seq": seqNo, "hash": hash}
  if key.len == KeyBytes and key.len > 0:
    try:
      tip["mac"] = %sealText($seqNo & "|" & hash, key)
    except CatchableError:
      discard
  let target = tipPath(dir)
  let temporary = target & ".tmp-" & $getCurrentProcessId()
  writeFile(temporary, canonicalJson(tip) & "\n")
  setFilePermissions(temporary, {fpUserRead, fpUserWrite})
  moveFile(temporary, target)
  setFilePermissions(target, {fpUserRead, fpUserWrite})

proc readTip(dir: string): tuple[exists: bool, seq: int64, hash: string, mac: string, ok: bool] =
  let path = tipPath(dir)
  if not fileExists(path):
    return (false, 0'i64, "", "", true)
  try:
    let data = parseJson(readFile(path))
    if data.kind != JObject or not data.hasKey("seq") or not data.hasKey("hash"):
      return (true, 0'i64, "", "", false)
    let mac = if data.hasKey("mac") and data["mac"].kind == JString: data["mac"].getStr else: ""
    (true, data["seq"].getBiggestInt, data["hash"].getStr, mac, true)
  except CatchableError:
    (true, 0'i64, "", "", false)

proc openAudit*(db: Db, dir: string, maxSegmentBytes = 16'i64 * 1024 * 1024,
                stateKeyPath = "", keyfilePath = ""): AuditLog =
  createDir(dir)
  setFilePermissions(dir, {fpUserRead, fpUserWrite, fpUserExec})
  db.exec(IndexSchema)
  # Additive migration for indexes created before that.
  try:
    db.exec("ALTER TABLE audit ADD COLUMN sealed INTEGER NOT NULL DEFAULT 0")
  except DbError:
    discard

  result = AuditLog(dir: dir, db: db, seqNo: 0, lastHash: ZeroHash,
                    maxSegmentBytes: maxSegmentBytes,
                    stateKeyPath: stateKeyPath, keyfilePath: keyfilePath)
  let segments = listSegments(dir)
  # The newest segment is enough to detect a sealed chain at startup; a chain
  # cannot have plaintext appended after a sealed line without this guard.
  if db.scalarInt("SELECT COUNT(*) AS n FROM audit WHERE sealed = 1") > 0:
    result.sealedPresent = true
  if segments.len > 0 and readFile(segments[^1].path).contains("\"v\":2"):
    result.sealedPresent = true
  if segments.len == 0:
    result.segment = 1
  else:
    let (index, path) = segments[^1]
    result.segment = index
    # The newest segment can be empty: it was made by a rotation, or by a start
    # that ended before its first entry. The chain's end is then in an older one.
    for i in countdown(segments.high, 0):
      result.tornBytes += setTornAside(segments[i].path)
      let tail = readFile(segments[i].path).strip(leading = false).rsplit('\n', maxsplit = 1)[^1]
      if tail.len == 0: continue
      try:
        let entry = parseJson(tail)
        result.seqNo = entry["seq"].getBiggestInt
        result.lastHash = entry["hash"].getStr
      except JsonParsingError, KeyError:
        raise newException(AuditError, "the last entry of " &
          extractFilename(segments[i].path) & " can't be read; the audit trail was changed")
      break
    result.segmentSize = getFileSize(path)
    if result.segmentSize >= maxSegmentBytes:
      inc result.segment
      result.segmentSize = 0
  result.segmentPath = dir / segmentName(result.segment)
  if not fileExists(result.segmentPath):
    writeFile(result.segmentPath, "")
    setFilePermissions(result.segmentPath, {fpUserRead, fpUserWrite})
  # The persisted tip must never be ahead of the files (tail truncation/rewrite).
  let tip = readTip(dir)
  if tip.exists:
    if not tip.ok:
      raise newException(AuditError, "the audit trail tip file is malformed; the audit trail was changed")
    if tip.seq > result.seqNo or (tip.seq == result.seqNo and tip.hash != result.lastHash):
      raise newException(AuditError, "the audit trail is shorter or different than its authenticated tip")
  let indexed = db.scalarInt("SELECT COALESCE(MAX(seq), 0) AS n FROM audit")
  if not tip.exists and indexed > result.seqNo:
    raise newException(AuditError, "the audit trail is shorter than its database index; the audit trail was changed")
  # The files are the truth. An index that ends somewhere else is made
  # again, if what it needs can be read now.
  if indexed != result.seqNo and
      (not result.sealedPresent or result.activeKey().len > 0):
    rebuildIndex(result)
  if (not tip.exists or tip.seq < result.seqNo or tip.hash != result.lastHash) and
      (result.seqNo == 0 or result.activeKey().len > 0 or not result.sealedPresent):
    writeTip(dir, result.activeKey(), result.seqNo, result.lastHash)

proc hashEntry*(prevHash: string, entry: JsonNode): string =
  ## sha256(prev_hash_bytes || canonical_json(entry without "hash")).
  var body = copy(entry)
  if body.hasKey("hash"):
    body.delete("hash")
  let prevHex = prevHash.replace("sha256:", "")
  var payload = ""
  for b in fromHexBytes(prevHex):
    payload.add(char(b))
  payload.add(canonicalJson(body))
  "sha256:" & sha256Hex(payload)

proc activeKey(log: AuditLog): string =
  activeKey(log.stateKeyPath)

proc locked(log: AuditLog): bool =
  keyLocked(log.keyfilePath, log.stateKeyPath)

proc sealedFrame(line: JsonNode): bool =
  line.kind == JObject and line.hasKey("v") and line["v"].kind == JInt and
    line["v"].getInt == 2 and line.hasKey("sealed")

proc record*(log: AuditLog, actor, action, resource, decision: string,
             capabilityId = "", taskId = "", detail = newJObject()): JsonNode =
  if log.locked():
    raise newException(AuditError,
      "audit trail is encrypted and the state is locked; run `cerys-desktop state unlock` first")
  if log.segmentSize >= log.maxSegmentBytes:
    inc log.segment
    log.segmentPath = log.dir / segmentName(log.segment)
    writeFile(log.segmentPath, "")
    setFilePermissions(log.segmentPath, {fpUserRead, fpUserWrite})
    log.segmentSize = 0

  let entry = %*{
    "seq": log.seqNo + 1,
    "ts": nowIso(),
    "actor": actor,
    "action": action,
    "resource": resource,
    "capability_id": (if capabilityId.len > 0: %capabilityId else: newJNull()),
    "task_id": (if taskId.len > 0: %taskId else: newJNull()),
    "decision": decision,
    "detail": detail,
    "prev_hash": log.lastHash
  }
  let digest = hashEntry(log.lastHash, entry)
  let key = log.activeKey()
  if key.len == 0 and log.sealedPresent:
    raise newException(AuditError,
      "audit trail has sealed entries but no state key; restore the wrapped keyfile")
  let sealed = key.len > 0
  if sealed:
    log.sealedPresent = true
  var hashed = entry
  hashed["hash"] = %digest
  hashed["seq"] = %(log.seqNo + 1)

  var line: string
  if sealed:
    let frame = %*{
      "v": 2,
      "seq": log.seqNo + 1,
      "ts": entry["ts"],
      "actor": actor,
      "action": action,
      "decision": decision,
      "hash": digest,
      "prev_hash": log.lastHash,
      "sealed": sealText(canonicalJson(entry), key)
    }
    line = canonicalJson(frame)
  else:
    line = canonicalJson(hashed)
  appendLine(log.segmentPath, line)
  log.segmentSize += int64(line.len + 1)
  log.seqNo += 1
  log.lastHash = digest
  writeTip(log.dir, key, log.seqNo, log.lastHash)

  let storedResource = if sealed: sealText(resource, key) else: resource
  let storedDetail = if sealed: sealText(canonicalJson(detail), key) else: canonicalJson(detail)
  log.db.exec(
    """INSERT INTO audit
       (seq, ts, actor, action, resource, capability_id, task_id, decision, detail, prev_hash, hash, sealed)
       VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
    [vInt(log.seqNo), vText(entry["ts"].getStr), vText(actor), vText(action),
     vText(storedResource), vText(entry["capability_id"]), vText(entry["task_id"]),
     vText(decision), vText(storedDetail), vText(entry["prev_hash"].getStr),
     vText(digest), vInt(if sealed: 1 else: 0)])
  hashed

proc verify*(dir: string, key = "", keyfilePresent = false): AuditVerify =
  ## Recompute the whole chain from files. Any gap, reorder or edit fails.
  ## A v2 line without a key yields structural verification only: seq, order
  ## and prev_hash linkage are checked, but content hashes are not.
  result = AuditVerify(ok: false, structuralOk: false, contentVerified: false,
                       locked: keyfilePresent and key.len == 0)
  if dirExists(dir):
    for kind, path in walkDir(dir):
      if kind == pcFile and ".torn-" in extractFilename(path):
        inc result.torn
  var previous = ZeroHash
  var expectedSeq = 1'i64
  var sawSealed = false
  for (_, path) in listSegments(dir):
    for line in readFile(path).splitLines():
      if line.len == 0:
        continue
      var frame: JsonNode
      try:
        frame = parseJson(line)
      except JsonParsingError:
        result.error = "malformed entry in " & extractFilename(path)
        return
      if frame.kind != JObject or not frame.hasKey("hash"):
        result.error = "entry is not an object with a hash"
        return
      if not frame.hasKey("seq") or frame["seq"].getInt != expectedSeq:
        result.error = "sequence gap at entry " & $expectedSeq
        return
      if not frame.hasKey("prev_hash") or frame["prev_hash"].getStr != previous:
        result.error = "broken chain at entry " & $expectedSeq
        return
      if sealedFrame(frame):
        sawSealed = true
        if key.len == 0:
          # Structural check only: the plaintext frame still has to link.
          previous = frame["hash"].getStr
          inc expectedSeq
          inc result.entries
          continue
        try:
          var inner: JsonNode
          try:
            inner = parseJson(openText(frame["sealed"].getStr, key))
          except SealedTextError, JsonParsingError:
            result.error = "sealed entry is not authentic at entry " & $expectedSeq
            return
          if inner.kind != JObject:
            result.error = "sealed entry is not an object"
            return
          for field in ["seq", "ts", "actor", "action", "decision", "prev_hash"]:
            if not inner.hasKey(field):
              result.error = "sealed entry is missing " & field
              return
          if inner["seq"].getInt != expectedSeq or
             inner["prev_hash"].getStr != previous or
             inner["ts"].getStr != frame["ts"].getStr or
             inner["actor"].getStr != frame["actor"].getStr or
             inner["action"].getStr != frame["action"].getStr or
             inner["decision"].getStr != frame["decision"].getStr:
            result.error = "sealed frame disagrees with its entry at " & $expectedSeq
            return
          let recomputed = hashEntry(previous, inner)
          if recomputed != frame["hash"].getStr:
            result.error = "hash mismatch at entry " & $expectedSeq
            return
          previous = frame["hash"].getStr
          inc expectedSeq
          inc result.entries
        except CatchableError:
          result.error = "malformed sealed entry at entry " & $expectedSeq
          return
      else:
        # Legacy v1 line: the whole entry is plaintext and fully verifiable.
        let recomputed = hashEntry(previous, frame)
        if recomputed != frame["hash"].getStr:
          result.error = "hash mismatch at entry " & $expectedSeq
          return
        previous = frame["hash"].getStr
        inc expectedSeq
        inc result.entries
  result.structuralOk = true
  if sawSealed and key.len == 0:
    result.contentVerified = false
    result.ok = false
    result.error = "audit trail content is encrypted; unlock to verify"
    return
  let lastSeq = expectedSeq - 1
  let tip = readTip(dir)
  if result.entries > 0:
    if not tip.exists:
      result.error = "the audit trail tip file is missing; the audit trail was changed"
      return
    if not tip.ok:
      result.error = "the audit trail tip file is malformed; the audit trail was changed"
      return
    if tip.seq != lastSeq or tip.hash != previous:
      result.error = "the audit trail is shorter or different than its authenticated tip"
      return
    if tip.mac.len > 0:
      if key.len == 0:
        result.contentVerified = false
        result.ok = false
        result.error = "trail tip is encrypted; unlock to verify"
        return
      try:
        if openText(tip.mac, key) != $lastSeq & "|" & previous:
          result.error = "the audit trail tip is not authentic"
          return
      except CatchableError:
        result.error = "the audit trail tip is not authentic"
        return
  elif tip.exists and tip.ok and tip.seq > 0:
    result.error = "the audit trail is shorter than its authenticated tip"
    return
  result.contentVerified = true
  result.ok = true

proc verify*(log: AuditLog): AuditVerify =
  verify(log.dir, log.activeKey(),
         log.keyfilePath.len > 0 and fileExists(log.keyfilePath))

proc entries*(log: AuditLog, limit = 100, afterSeq = 0'i64): seq[JsonNode] =
  let key = log.activeKey()
  let rows = log.db.query(
    "SELECT * FROM audit WHERE seq > ? ORDER BY seq ASC LIMIT ?",
    [vInt(afterSeq), vInt(limit)])
  for row in rows:
    var item = row
    if item["sealed"].kind == JInt and item["sealed"].getInt == 1:
      if key.len == 0:
        raise newException(AuditError,
          "audit trail content is encrypted and the state is locked")
      try:
        item["resource"] = %openText(item["resource"].getStr, key)
        item["detail"] = parseJson(openText(item["detail"].getStr, key))
      except SealedTextError, JsonParsingError:
        raise newException(AuditError, "audit trail index entry is not authentic")
      item.delete("sealed")
    result.add(item)

proc entryFromFrame(frame: JsonNode, key: string): JsonNode =
  ## Return the canonical plaintext entry for one on-disk line. A v2 line is
  ## decrypted; a v1 line is already the entry.
  if sealedFrame(frame):
    if key.len == 0:
      raise newException(AuditError, "audit trail content is encrypted")
    try:
      result = parseJson(openText(frame["sealed"].getStr, key))
    except SealedTextError, JsonParsingError:
      raise newException(AuditError, "sealed entry is not authentic")
  else:
    result = frame

proc rebuildIndex(log: AuditLog) =
  ## Rebuild the SQLite mirror from the authoritative files. With a key,
  ## v2 resource/detail values are sealed in the index too; without a key a
  ## chain containing v2 lines cannot be rebuilt.
  let key = log.activeKey()
  var rows: seq[JsonNode] = @[]
  for (_, path) in listSegments(log.dir):
    for line in readFile(path).splitLines():
      if line.len == 0: continue
      let frame = parseJson(line)
      let entry = entryFromFrame(frame, key)
      entry["hash"] = frame["hash"]
      rows.add(entry)
  log.db.transaction(proc() =
    log.db.exec("DELETE FROM audit")
    for entry in rows:
      let sealed = key.len > 0
      let resource = entry["resource"].getStr
      let detail = canonicalJson(entry["detail"])
      log.db.exec(
        """INSERT INTO audit
           (seq, ts, actor, action, resource, capability_id, task_id, decision, detail, prev_hash, hash, sealed)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        [vInt(entry["seq"].getInt), vText(entry["ts"].getStr),
         vText(entry["actor"].getStr), vText(entry["action"].getStr),
         vText(if sealed: sealText(resource, key) else: resource),
         vText(entry["capability_id"]), vText(entry["task_id"]),
         vText(entry["decision"].getStr),
         vText(if sealed: sealText(detail, key) else: detail),
         vText(entry["prev_hash"].getStr), vText(entry["hash"].getStr),
         vInt(if sealed: 1 else: 0)])
  )

proc migrateSealed*(log: AuditLog, apply = false): JsonNode =
  ## Rewrite legacy plaintext lines as sealed v2 lines (dry-run by default).
  ## Each changed segment is written through a temp file, verified, then a
  ## sealed rollback copy is kept as `<name>.rollback.sealed` (never plaintext).
  ## The index is rebuilt at the end from the authoritative files.
  let key = log.activeKey()
  if key.len == 0:
    raise newException(AuditError,
      "audit trail state is locked; run `cerys-desktop state unlock` first")
  var planned = 0
  var migrated = 0
  var errors = newJArray()
  var files = newJArray()
  for (_, path) in listSegments(log.dir):
    let name = extractFilename(path)
    let original = readFile(path)
    var output: seq[string] = @[]
    var changed = 0
    var fileMigrated = 0
    var fileBad = false
    for line in original.splitLines():
      if line.len == 0: continue
      var frame: JsonNode
      try:
        frame = parseJson(line)
      except JsonParsingError:
        errors.add(%*{"file": name, "error": "malformed line"})
        output.add(line)
        fileBad = true
        continue
      if sealedFrame(frame):
        output.add(line)
        continue
      if not frame.hasKey("hash") or not frame.hasKey("prev_hash"):
        errors.add(%*{"file": name, "error": "legacy entry has no hash"})
        output.add(line)
        fileBad = true
        continue
      if hashEntry(frame["prev_hash"].getStr, frame) != frame["hash"].getStr:
        errors.add(%*{"file": name, "error": "legacy entry hash mismatch"})
        output.add(line)
        fileBad = true
        continue
      planned.inc
      changed.inc
      if not apply:
        output.add(line)
        continue
      var body = copy(frame)
      body.delete("hash")
      let sealedText = sealText(canonicalJson(body), key)
      if openText(sealedText, key) != canonicalJson(body):
        errors.add(%*{"file": name, "error": "verification mismatch"})
        output.add(line)
        fileBad = true
        continue
      let v2 = %*{
        "v": 2,
        "seq": frame["seq"],
        "ts": frame["ts"],
        "actor": frame["actor"],
        "action": frame["action"],
        "decision": frame["decision"],
        "hash": frame["hash"],
        "prev_hash": frame["prev_hash"],
        "sealed": sealedText
      }
      output.add(canonicalJson(v2))
      inc fileMigrated
    if apply and changed > 0 and output.len > 0 and not fileBad:
      try:
        let backup = path & ".rollback.sealed"
        if not fileExists(backup):
          let sealedBackup = sealText(original, key)
          writeFile(backup, sealedBackup)
          setFilePermissions(backup, {fpUserRead, fpUserWrite})
          if openText(readFile(backup), key) != original:
            raise newException(AuditError, "rollback copy verification mismatch")
        let legacy = path & ".plaintext.bak"
        if fileExists(legacy):
          if not fileExists(backup):
            let sealedLegacy = sealText(readFile(legacy), key)
            writeFile(backup, sealedLegacy)
            setFilePermissions(backup, {fpUserRead, fpUserWrite})
            if openText(readFile(backup), key) != readFile(legacy):
              raise newException(AuditError, "legacy rollback copy verification mismatch")
          removeFile(legacy)
        let temporary = path & ".tmp-" & $getCurrentProcessId()
        writeFile(temporary, output.join("\n") & "\n")
        setFilePermissions(temporary, {fpUserRead, fpUserWrite})
        moveFile(temporary, path)
        setFilePermissions(path, {fpUserRead, fpUserWrite})
        migrated += fileMigrated
        log.sealedPresent = true
        files.add(%name)
      except CatchableError as exc:
        errors.add(%*{"file": name, "error": exc.msg})
  if apply and migrated > 0 and errors.len == 0:
    try:
      rebuildIndex(log)
    except CatchableError as exc:
      errors.add(%*{"file": "index", "error": exc.msg})
  %*{"dry_run": not apply, "would_seal": planned, "sealed": migrated,
     "errors": errors, "files": files}

proc rollbackSealed*(log: AuditLog): JsonNode =
  ## Restore the sealed rollback copies kept by `migrateSealed`. A v2 line written
  ## after migration has no backup; it is kept and reported, never silently
  ## decrypted or deleted. The index is rebuilt from the restored files.
  let key = log.activeKey()
  var restored = 0
  var keptNewer = 0
  var errors = newJArray()
  for (_, path) in listSegments(log.dir):
    let backup = path & ".rollback.sealed"
    let legacy = path & ".plaintext.bak"
    if not fileExists(backup) and not fileExists(legacy):
      let text = readFile(path)
      for line in text.splitLines():
        if line.len == 0: continue
        try:
          if sealedFrame(parseJson(line)): inc keptNewer
        except JsonParsingError:
          discard
      continue
    try:
      var original = ""
      if fileExists(backup):
        if key.len == 0:
          raise newException(AuditError, "state is locked; unlock to roll back the sealed backup")
        original = openText(readFile(backup), key)
      else:
        original = readFile(legacy)
      let currentLines = readFile(path).splitLines().len
      let backupLines = original.splitLines().len
      if currentLines > backupLines:
        # The segment gained entries after migration. Restoring the backup
        # would silently drop them, so keep the newer sealed segment.
        keptNewer += currentLines - backupLines
        continue
      let temporary = path & ".tmp-" & $getCurrentProcessId()
      writeFile(temporary, original)
      setFilePermissions(temporary, {fpUserRead, fpUserWrite})
      moveFile(temporary, path)
      setFilePermissions(path, {fpUserRead, fpUserWrite})
      if fileExists(backup): removeFile(backup)
      if fileExists(legacy): removeFile(legacy)
      restored.inc
    except CatchableError as exc:
      errors.add(%*{"file": extractFilename(path), "error": exc.msg})
  if errors.len == 0:
    try:
      if key.len == 0 and keptNewer > 0:
        raise newException(AuditError,
          "sealed entries remain and the state is locked")
      rebuildIndex(log)
    except CatchableError as exc:
      errors.add(%*{"file": "index", "error": exc.msg})
  %*{"restored": restored, "kept_newer": keptNewer, "errors": errors}
