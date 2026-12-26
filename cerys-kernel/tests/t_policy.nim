import std/[json, os, strutils]

import cerys_kernel/[db, policy, sodium, timefmt, ulid]

import ./helpers

let dir = tempDir("policy")
let database = openDb(dir / "policy.db")
let store = openPolicy(database)
let owner = newKeypair()
store.addIssuer("human:owner", owner.publicKey)

proc mint(subject = "cerys", action = "net.outbound",
          resource = "api.github.com:443", expires = "2999-01-01T00:00:00Z",
          uses = 0, rate = ""): JsonNode =
  issueToken(owner.secretKey, "human:owner", subject, action, resource,
             expires = expires, uses = uses, rate = rate)

# Happy path, with uses accounting.
let limited = mint(uses = 2)
let first = store.check(limited, "cerys", "net.outbound", "api.github.com:443")
check("valid token allowed", first.allowed, first.reason)
check("uses decremented", first.remainingUses == 1)
let second = store.check(limited, "cerys", "net.outbound", "api.github.com:443")
check("second use allowed", second.allowed, second.reason)
check("uses exhausted counter", second.remainingUses == 0)
let third = store.check(limited, "cerys", "net.outbound", "api.github.com:443")
check("third use denied", not third.allowed and "exhausted" in third.reason, third.reason)

# Scope checks.
let token = mint()
check("wrong subject denied",
      not store.check(token, "plugin:other", "net.outbound", "api.github.com:443").allowed)
check("wrong action denied",
      not store.check(token, "cerys", "fs.write", "api.github.com:443").allowed)
check("wrong resource denied",
      not store.check(token, "cerys", "net.outbound", "evil.example:443").allowed)

# Wildcards are explicit.
let fsToken = mint(action = "fs.write", resource = "$WORKSPACE/*")
check("wildcard allows children",
      store.check(fsToken, "cerys", "fs.write", "$WORKSPACE/report.md").allowed)
check("wildcard is prefix-scoped",
      not store.check(fsToken, "cerys", "fs.write", "/etc/passwd").allowed)

# Expiry.
let expired = mint(expires = "2020-01-01T00:00:00Z")
let expiredResult = store.check(expired, "cerys", "net.outbound", "api.github.com:443")
check("expired denied", not expiredResult.allowed and "expired" in expiredResult.reason,
      expiredResult.reason)

# Revocation is signed by the issuer (the kernel never mutates a token).
var revoked = mint()
revoked["revoked_at"] = %nowIso()
revoked["signature"] = %("ed25519:" & signDetached(tokenBody(revoked), owner.secretKey))
let revokedResult = store.check(revoked, "cerys", "net.outbound", "api.github.com:443")
check("revoked denied", not revokedResult.allowed and "revoked" in revokedResult.reason,
      revokedResult.reason)

# Rate limiting.
let fast = mint(rate = "2/min")
check("rate use 1", store.check(fast, "cerys", "net.outbound", "api.github.com:443").allowed)
check("rate use 2", store.check(fast, "cerys", "net.outbound", "api.github.com:443").allowed)
let rateThird = store.check(fast, "cerys", "net.outbound", "api.github.com:443")
check("rate exceeded", not rateThird.allowed and "rate" in rateThird.reason, rateThird.reason)

# Signature and issuer. Change one hex digit in the middle of the signature;
# the encoding is hex, so a case-only change would decode to the same bytes and
# make this check flaky.
var forged = mint()
var signature = forged["signature"].getStr
let forgedAt = signature.len div 2
let forgedChar = if signature[forgedAt] == '0': "1" else: "0"
forged["signature"] = %(signature[0 ..< forgedAt] & forgedChar &
                        signature[forgedAt + 1 .. ^1])
check("forged signature denied",
      not store.check(forged, "cerys", "net.outbound", "api.github.com:443").allowed)

let stranger = newKeypair()
let otherStore = openPolicy(openDb(dir / "other.db"))
otherStore.addIssuer("human:stranger", stranger.publicKey)
let unknown = otherStore.check(token, "cerys", "net.outbound", "api.github.com:443")
check("unknown issuer denied", not unknown.allowed and "unknown issuer" in unknown.reason)

# An agent cannot be the issuer at all (schema), and cannot self-issue.
let selfIssued = %*{
  "id": "cap_" & newUlid(),
  "subject": "cerys",
  "action": "exec",
  "resource": "$WORKSPACE",
  "issued_by": "cerys",
  "issued_at": nowIso(),
  "signature": "ed25519:ZmFrZQ=="
}
let selfResult = store.check(selfIssued, "cerys", "exec", "$WORKSPACE")
check("agent cannot issue", not selfResult.allowed and selfResult.reason.startsWith("schema"),
      selfResult.reason)

# A human may hold a token addressed to themselves.
let humanToken = mint(subject = "human:owner", action = "vault.write", resource = "secret:github/*")
check("human self-token allowed",
      store.check(humanToken, "human:owner", "vault.write", "secret:github/token").allowed)

# Structural verification helper.
check("verifyToken accepts genuine", store.verifyToken(token))
check("verifyToken rejects forged", not store.verifyToken(forged))

database.closeDb()
removeDir(dir)
quit(finish())
