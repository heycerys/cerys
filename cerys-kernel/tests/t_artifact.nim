import std/[json, os, strutils]

import cerys_kernel/[artifacts, audit, db]

import ./helpers

let dir = tempDir("artifact")
let database = openDb(dir / "artifact.db")
let trail = openAudit(database, dir / "audit")
let store = openArtifacts(database, dir / "blobs", trail)

proc expectError(name: string, body: proc(), fragment: string) =
  try:
    body()
    check(name, false, "expected an error")
  except CatchableError as e:
    check(name, fragment in e.msg, e.msg)

let content = """{"target":"example.com","modules":3}"""
let origin = %*{"app": "plugin:example", "label": "dry-run plan"}
let artifact = store.put(content, "application/json", "internal", origin,
                         title = "Example's dry-run proof")

check("artifact id is a content address", artifact["id"].getStr.startsWith("sha256:"))
check("artifact id is 71 chars", artifact["id"].getStr.len == 71)
check("artifact records bytes", artifact["bytes"].getInt == content.len)
check("artifact records mime", artifact["mime"].getStr == "application/json")
check("artifact records sensitivity", artifact["sensitivity"].getStr == "internal")
check("artifact records origin", artifact["origin"]["app"].getStr == "plugin:example")
check("artifact records title", artifact["title"].getStr.contains("Example"))
check("artifact has a timestamp", artifact["created"].getStr.len >= 19)

let id = artifact["id"].getStr
let fetched = store.get(id)
check("get returns the artifact", fetched["artifact"]["id"].getStr == id)
check("get returns the exact content", fetched["content"].getStr == content)
check("has reports stored content", store.has(id))

let again = store.put(content, "application/json", "internal", origin)
check("put is idempotent", again["id"].getStr == id)
check("list has one artifact", store.list().len == 1)
check("list shows the artifact", store.list()[0]["id"].getStr == id)

expectError("unknown ids are refused",
            proc () = discard store.get("sha256:" & repeat('a', 64)),
            "no such artifact")
expectError("malformed ids are refused",
            proc () = discard store.get("../../etc/passwd"),
            "not an artifact id")
expectError("bad mime is refused",
            proc () = discard store.put(content, "TEXT", "internal", origin),
            "schema")
expectError("bad sensitivity is refused",
            proc () = discard store.put(content, "text/plain", "top-secret", origin),
            "schema")
expectError("origin needs an app",
            proc () = discard store.put(content, "text/plain", "internal", %*{}),
            "schema")
expectError("content is size-capped",
            proc () = discard openArtifacts(database, dir / "small", trail,
                                            maxBytes = 4).put("too long", "text/plain",
                                                              "internal", origin),
            "size limit")

# A tampered blob never validates against its content address.
let hex = id[7 .. ^1]
let blob = dir / "blobs" / hex[0 ..< 2] / hex[2 .. ^1]
check("blob exists", fileExists(blob))
let permissions = getFilePermissions(blob)
check("blob is owner-only", fpUserRead in permissions and fpUserWrite in permissions and
      fpGroupRead notin permissions and fpOthersRead notin permissions, $permissions)
let rootPermissions = getFilePermissions(dir / "blobs")
check("blob root is owner-only", fpGroupRead notin rootPermissions and
      fpOthersRead notin rootPermissions)
writeFile(blob, "tampered")
expectError("a tampered blob is refused", proc () = discard store.get(id),
            "hash mismatch")

let verified = verify(trail.dir)
check("audit chain verifies", verified.ok, verified.error)
var sawPut = false
for entry in trail.entries(limit = 100):
  if entry["action"].getStr == "artifact.put" and entry["resource"].getStr == id:
    sawPut = true
check("audit records the artifact", sawPut)

database.closeDb()
removeDir(dir)
quit(finish())
