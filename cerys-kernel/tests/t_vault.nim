import std/[os, strutils]

import cerys_kernel/[sodium, vault]

import ./helpers

let dir = tempDir("vault")
let path = dir / "vault.json"

let key = createVault(path)
check("key is 32 bytes", fromHexBytes(key).len == 32)
check("key file is owner-only",
      getFilePermissions(path & ".key") == {fpUserRead, fpUserWrite})
check("vault file is owner-only",
      getFilePermissions(path) == {fpUserRead, fpUserWrite})

let store = openVault(path)
check("starts empty", not store.exists("secret:github/token"))

store.put("secret:github/token", "hunter2-do-not-leak")
check("exists after put", store.exists("secret:github/token"))
check("round-trips", store.get("secret:github/token") == "hunter2-do-not-leak")
check("list contains handle", store.list() == @["secret:github/token"])

let raw = readFile(path)
check("plaintext not on disk", not raw.contains("hunter2"))
check("vault file stays owner-only", getFilePermissions(path) == {fpUserRead, fpUserWrite})

store.put("secret:github/token", "rotated-value")
check("overwrite works", store.get("secret:github/token") == "rotated-value")

checkRaises("rejects non-secret names", proc() = store.put("github/token", "x"))
checkRaises("unknown handle fails", proc() = discard store.get("secret:nope"))

# Wrong key: authentication fails, it does not return garbage.
putEnv("CERYS_APP_VAULT_KEY", newSecretKey())
let wrong = openVault(path)
checkRaises("wrong key cannot open", proc() = discard wrong.get("secret:github/token"))

store.remove("secret:github/token")
check("remove works", not store.exists("secret:github/token"))

# Raw-key mode used by the B3 encrypted artifact path (ADR-0030).
var rawKey = newString(KeyBytes)
for i in 0 ..< KeyBytes:
  rawKey[i] = char(i + 1)
let sealedRaw = sealRaw("artifact bytes", rawKey)
check("raw-key seal round-trips", openRaw(sealedRaw, rawKey) == "artifact bytes")
check("raw-key seal is not plaintext", not sealedRaw.contains("artifact bytes"))
var tamperedRaw = sealedRaw
tamperedRaw[^1] = (if tamperedRaw[^1] == '0': '1' else: '0')
checkRaises("raw-key tamper is refused",
            proc() = discard openRaw(tamperedRaw, rawKey))

removeDir(dir)
quit(finish())
