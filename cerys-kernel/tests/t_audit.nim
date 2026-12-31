import std/[json, os, strutils]

import cerys_kernel/[audit, db, timefmt]

import ./helpers

let dir = tempDir("audit")
let database = openDb(dir / "audit.db")
let trail = openAudit(database, dir / "audit")

check("first entry seq", trail.record("cerys", "fs.write", "$WORKSPACE/a.txt", "allow")["seq"].getInt == 1)
discard trail.record("cerys", "net.outbound", "crt.sh:443", "deny",
                         capabilityId = "cap_" & repeat('0', 26),
                         detail = %*{"reason": "no token"})
discard trail.record("human:owner", "policy.issue", "cap_abc", "approve")

let verified = verify(trail.dir)
check("chain verifies", verified.ok, verified.error)
check("entry count", verified.entries == 3)
check("index rows", trail.entries().len == 3)

let second = trail.entries()[1]
check("denial recorded", second["decision"].getStr == "deny")
check("capability recorded", second["capability_id"].getStr.startsWith("cap_"))
check("hash shape", second["hash"].getStr.startsWith("sha256:") and
      second["hash"].getStr.len == 71)

# Round-trip reopen: the log continues from the last hash.
database.closeDb()
let reopenedDb = openDb(dir / "audit.db")
let reopened = openAudit(reopenedDb, dir / "audit")
check("reopen continues seq", reopened.seqNo == 3)
discard reopened.record("editor", "editor.open", "notes.md", "allow")
check("reopened chain verifies", verify(reopened.dir).ok)

# Tamper: change one decision without touching the hash.
let segment = dir / "audit" / "trail-0001.log"
let original = readFile(segment)
writeFile(segment, original.replace("\"decision\":\"allow\"", "\"decision\":\"deny\""))
let tampered = verify(dir / "audit")
check("tamper detected", not tampered.ok)
check("tamper names the entry", "hash mismatch" in tampered.error, tampered.error)

# Tamper: remove a line.
let lines = original.splitLines()
var truncated = ""
for i, line in lines:
  if i != 2:
    truncated.add(line & "\n")
writeFile(segment, truncated)
let truncatedResult = verify(dir / "audit")
check("deletion detected", not truncatedResult.ok)

# Tamper: drop the last line (tail truncation must fail against the authenticated tip).
var tailCut = ""
let wholeLines = original.strip(leading = false, chars = {'\n', '\r'}).splitLines()
for i, line in wholeLines:
  if i < wholeLines.len - 1:
    tailCut.add(line & "\n")
writeFile(segment, tailCut)
let cutResult = verify(dir / "audit")
check("tail truncation detected", not cutResult.ok and "tip" in cutResult.error,
      cutResult.error)

# Restore and confirm.
writeFile(segment, original)
check("restore verifies", verify(dir / "audit").ok)

# Rotation: tiny segments produce more than one file.
let rotDir = dir / "rotated"
let rotDb = openDb(dir / "rotated.db")
let rotated = openAudit(rotDb, rotDir, maxSegmentBytes = 200)
for i in 0 ..< 8:
  discard rotated.record("cerys", "exec", "cmd" & $i, "allow")
let files = listSegments(rotDir)
check("rotation creates segments", files.len > 1, $files.len)
check("rotated chain verifies", verify(rotDir).ok)

reopenedDb.closeDb()
rotDb.closeDb()
removeDir(dir)
quit(finish())
