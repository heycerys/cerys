## Cerys Desktop RPC client for the editor front end.
##
## The editor is userland: it only speaks the kernel's NDJSON JSON-RPC over the
## Unix socket. This module also holds the small pieces a human client needs to
## create an approval receipt: ULIDs, RFC3339 timestamps, the kernel's canonical
## JSON, and Ed25519 signing through libsodium FFI. No secret ever leaves this
## process; only the public half is registered with `cerysd`.

import std/[algorithm, json, net, os, posix, strutils, sysrand, times]

const
  IdAlphabet* = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
  MaxHandoffBytes* = 512 * 1024

type
  KernelError* = object of CatchableError
    code*: int

  KernelClient* = ref object
    socketPath*: string
    timeoutMs*: int

# -- paths and identity ----------------------------------------------------------

proc defaultSocket*(): string =
  let override = getEnv("CERYS_APP_SOCKET")
  if override.len > 0: return override
  let runtime = getEnv("XDG_RUNTIME_DIR")
  if runtime.len > 0: return runtime / "cerys-desktop" / "cerysd.sock"
  let state = getEnv("XDG_STATE_HOME")
  let base = if state.len > 0: state else: getHomeDir() / ".local" / "state"
  base / "cerys-desktop" / "run" / "cerysd.sock"

from std/posix import Stat, S_ISREG, getuid, lstat

proc defaultIdentityPath*(): string =
  let override = getEnv("CERYS_APP_IDENTITY")
  if override.len > 0: return expandTilde(override)
  let config = getEnv("XDG_CONFIG_HOME")
  let base = if config.len > 0: config else: getHomeDir() / ".config"
  base / "cerys-desktop" / "identity.key"

proc humanId*(): string =
  let explicit = getEnv("CERYS_APP_HUMAN")
  if explicit.len > 0:
    return if explicit.startsWith("human:"): explicit else: "human:" & explicit
  let user = getEnv("USER")
  if user.len > 0: "human:" & user else: "human:owner"

# -- ULID, timestamps, canonical JSON -------------------------------------------

var lastMillis: int64 = 0
var lastRandom: array[16, char]

proc encodeTime(millis: int64): string =
  var value = millis
  result = newString(10)
  for i in countdown(9, 0):
    result[i] = IdAlphabet[int(value and 31)]
    value = value shr 5

proc randomChars(): array[16, char] =
  var bytes: array[16, byte]
  if not urandom(bytes):
    raise newException(IOError, "ULID: no system randomness available")
  for i in 0 ..< 16:
    let b = if i mod 2 == 0: bytes[i div 2] shr 4 else: bytes[i div 2] and 0x0F
    result[i] = IdAlphabet[int(b and 31)]

proc newUlid*(millis: int64 = 0): string =
  ## Monotonic within a millisecond, like the kernel's generator.
  var now = millis
  if now == 0:
    let t = getTime()
    now = t.toUnix * 1000 + int64(t.nanosecond div 1_000_000)
  if now == lastMillis:
    var i = 15
    while i >= 0 and lastRandom[i] == IdAlphabet[^1]:
      lastRandom[i] = IdAlphabet[0]
      dec i
    if i >= 0:
      lastRandom[i] = IdAlphabet[IdAlphabet.find(lastRandom[i]) + 1]
  else:
    lastRandom = randomChars()
  lastMillis = now
  encodeTime(now) & lastRandom.join("")

proc validUlid*(value: string): bool =
  if value.len != 26 or value[0] > '7': return false
  for ch in value:
    if ch notin IdAlphabet: return false
  true

proc nowIso*(): string =
  getTime().utc.format("yyyy-MM-dd'T'HH:mm:ss'.'fff'Z'")

proc canonicalJson*(node: JsonNode): string =
  ## The same deterministic rendering as the kernel's validator: sorted object
  ## keys, no whitespace. Receipt signatures depend on this byte-for-byte.
  case node.kind
  of JObject:
    var pairs: seq[string]
    for key, value in node.pairs:
      pairs.add(escapeJson(key) & ":" & canonicalJson(value))
    pairs.sort()
    "{" & pairs.join(",") & "}"
  of JArray:
    var items: seq[string]
    for item in node.items:
      items.add(canonicalJson(item))
    "[" & items.join(",") & "]"
  of JString:
    escapeJson(node.getStr)
  else:
    $node

proc bodyWithoutSignature*(node: JsonNode): string =
  var body = newJObject()
  for key, value in node.pairs:
    if key != "signature":
      body[key] = value
  canonicalJson(body)

# -- libsodium FFI (never hand-roll crypto) --------------------------------

{.push, cdecl, dynlib: "libsodium.so(|.26|.23)".}     # the plain name comes with the -dev package only on Debian and Ubuntu
proc sodium_init(): cint {.importc.}
proc crypto_sign_seed_keypair(pk, sk, seed: pointer): cint {.importc.}
proc crypto_sign_detached(sig, siglen, m: pointer, mlen: culonglong,
                          sk: pointer): cint {.importc.}
proc crypto_sign_verify_detached(sig, m: pointer, mlen: culonglong,
                                 pk: pointer): cint {.importc.}
{.pop.}

var sodiumReady = false

proc ensureSodium() =
  if not sodiumReady:
    if sodium_init() < 0:
      raise newException(IOError, "libsodium: initialisation failed")
    sodiumReady = true

proc decodeHex(hex: string): seq[byte] =
  if hex.len mod 2 != 0:
    raise newException(ValueError, "odd-length hex string")
  result = newSeq[byte](hex.len div 2)
  for i in 0 ..< result.len:
    result[i] = byte(parseHexInt(hex[i * 2 .. i * 2 + 1]))

proc encodeHex(bytes: openArray[byte]): string =
  const digits = "0123456789abcdef"
  result = newString(bytes.len * 2)
  var i = 0
  for b in bytes:
    result[i] = digits[int(b shr 4)]
    result[i + 1] = digits[int(b and 0x0F)]
    i += 2

proc loadSeed*(path = ""): seq[byte] =
  ## Read the owner-only Ed25519 seed (32 bytes, hex, from the identity file).
  let source = if path.len > 0: expandTilde(path) else: defaultIdentityPath()
  var info: Stat
  if lstat(source.cstring, info) != 0:
    raise newException(IOError,
      "no Cerys Desktop identity at " & source &
      "; run scripts/cerys-desktop-identity.py init")
  if not S_ISREG(info.st_mode) or info.st_uid != getuid():
    raise newException(IOError, "the Cerys Desktop identity isn't a regular file owned by you: " & source)
  if (info.st_mode and Mode(0o077)) != 0:
    raise newException(ValueError, source & " can be read by others; run: chmod 600 " & source)
  result = decodeHex(readFile(source).strip)
  if result.len != 32:
    raise newException(ValueError, "the Cerys Desktop identity seed must be 32 bytes")

proc signDetached*(seed: seq[byte], message: string): string =
  ensureSodium()
  if seed.len != 32:
    raise newException(ValueError, "an Ed25519 seed must be 32 bytes")
  var pk: array[32, byte]
  var sk: array[64, byte]
  var seedBytes = seed
  if crypto_sign_seed_keypair(pk[0].addr, sk[0].addr, seedBytes[0].addr) != 0:
    raise newException(IOError, "libsodium: key derivation failed")
  var signature: array[64, byte]
  var signatureLen: culonglong = 0
  if crypto_sign_detached(signature[0].addr, signatureLen.addr,
                          message.cstring, culonglong(message.len),
                          sk[0].addr) != 0:
    raise newException(IOError, "libsodium: signing failed")
  encodeHex(signature)

proc publicKeyHex*(seed: seq[byte]): string =
  ensureSodium()
  var pk: array[32, byte]
  var sk: array[64, byte]
  var seedBytes = seed
  if crypto_sign_seed_keypair(pk[0].addr, sk[0].addr, seedBytes[0].addr) != 0:
    raise newException(IOError, "libsodium: key derivation failed")
  encodeHex(pk)

proc verifyDetached*(signatureHex, message, publicKeyHex: string): bool =
  ## Signature check for tests and for a client that wants to re-read a
  ## receipt; the kernel still performs its own check.
  ensureSodium()
  let raw = if signatureHex.startsWith("ed25519:"): signatureHex[8 .. ^1]
            else: signatureHex
  var signature, key: seq[byte]
  try:
    signature = decodeHex(raw)
    key = decodeHex(publicKeyHex)
  except ValueError:
    return false
  if signature.len != 64 or key.len != 32:
    return false
  crypto_sign_verify_detached(signature[0].addr, message.cstring,
                              culonglong(message.len), key[0].addr) == 0

proc receiptFor*(request: JsonNode, seed: seq[byte], approvedBy, decision: string,
                 note = ""): JsonNode =
  ## Build and sign the receipt for exactly the act in `request`.
  if request == nil or request.kind != JObject:
    raise newException(ValueError, "an approval request is required")
  if decision notin ["approved", "denied"]:
    raise newException(ValueError, "decision must be approved or denied")
  if not approvedBy.startsWith("human:"):
    raise newException(ValueError, "only a human identity can sign a receipt")
  var receipt = %*{
    "id": newUlid(),
    "task": request["task"].getStr,
    "action": request["action"].getStr,
    "resource": request["resource"].getStr,
    "requested_by": request["requested_by"].getStr,
    "approved_by": approvedBy,
    "decision": decision,
    "issued_at": nowIso()
  }
  if request.hasKey("capability") and request["capability"].kind == JString:
    receipt["capability"] = request["capability"]
  if note.len > 0:
    receipt["note"] = %note
  let signature = signDetached(seed, bodyWithoutSignature(receipt))
  receipt["signature"] = %("ed25519:" & signature)
  receipt

# -- RPC client -----------------------------------------------------------------

proc newClient*(socketPath = "", timeoutMs = 5000): KernelClient =
  KernelClient(socketPath: if socketPath.len > 0: socketPath else: defaultSocket(),
                timeoutMs: timeoutMs)

proc call*(client: KernelClient, name: string,
           params = newJObject(), timeoutMs = 0): JsonNode =
  ## One request per connection, like every other Cerys client. `timeoutMs`
  ## overrides the client default for long `task.run` waits.
  if client.socketPath.len == 0:
    raise newException(KernelError, "no Cerys socket configured")
  let budget = if timeoutMs > 0: timeoutMs else: client.timeoutMs
  var socket = newSocket(net.AF_UNIX, net.SOCK_STREAM, net.IPPROTO_IP)
  try:
    socket.connectUnix(client.socketPath)
    let request = %*{"jsonrpc": "2.0", "id": 1, "method": name,
                     "params": params}
    socket.send($request & "\n")
    var line = ""
    var pfd = TPollfd(fd: cint(socket.getFd), events: POLLIN)
    let started = epochTime()
    while not line.endsWith("\n"):
      let left = budget - int((epochTime() - started) * 1000)
      if left <= 0:
        raise newException(KernelError,
          "cerysd did not answer " & name & " within " & $budget & " ms")
      let n = posix.poll(pfd.addr, 1, left.cint)
      if n < 0:
        if errno == EINTR: continue
        raise newException(KernelError, "poll failed: " & $errno)
      if n == 0:
        raise newException(KernelError,
          "cerysd did not answer " & name & " within " & $budget & " ms")
      let chunk = socket.recv(65536)
      if chunk.len == 0: break
      line.add chunk
    if line.strip.len == 0:
      raise newException(KernelError, "empty response from cerysd")
    let response = parseJson(line)
    if response.hasKey("error"):
      let e = response["error"]
      let exc = newException(KernelError, e["message"].getStr("rpc error"))
      exc.code = e["code"].getInt(-1)
      raise exc
    response["result"]
  finally:
    socket.close()
