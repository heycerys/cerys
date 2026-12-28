## libsodium FFI shim (crypto is never hand-rolled).
##
## The only cryptographic primitives the kernel may use. Array parameters are
## passed as opaque pointers from Nim; nothing here dereferences a raw pointer.

import std/[strutils]

{.push, cdecl, dynlib: "libsodium.so(|.26|.23)".}     # the plain name comes with the -dev package only on Debian and Ubuntu

proc sodium_init*(): cint {.importc.}
proc sodium_memzero*(pnt: pointer, len: csize_t) {.importc.}

proc crypto_hash_sha256*(outp: pointer, inp: pointer, inlen: culonglong): cint {.importc.}

proc crypto_sign_keypair*(pk: pointer, sk: pointer): cint {.importc.}
proc crypto_sign_seed_keypair*(pk: pointer, sk: pointer, seed: pointer): cint {.importc.}
proc crypto_sign_detached*(sig: pointer, siglen: pointer, m: pointer,
                          mlen: culonglong, sk: pointer): cint {.importc.}
proc crypto_sign_verify_detached*(sig: pointer, m: pointer, mlen: culonglong,
                                 pk: pointer): cint {.importc.}

proc crypto_secretbox_keygen*(k: pointer) {.importc.}
proc crypto_secretbox_easy*(c: pointer, m: pointer, mlen: culonglong,
                           n: pointer, k: pointer): cint {.importc.}
proc crypto_secretbox_open_easy*(m: pointer, c: pointer, clen: culonglong,
                                n: pointer, k: pointer): cint {.importc.}

proc randombytes_buf*(buf: pointer, size: csize_t) {.importc.}

{.pop.}

const
  KeyBytes* = 32
  SignatureBytes* = 64
  PublicKeyBytes* = 32
  SecretKeyBytes* = 64
  NonceBytes* = 24
  MacBytes* = 16

var initialized = false

proc ensureInit*() =
  if not initialized:
    if sodium_init() < 0:
      raise newException(IOError, "libsodium: initialisation failed")
    initialized = true

proc toHexLower*(bytes: openArray[byte]): string =
  const digits = "0123456789abcdef"
  result = newString(bytes.len * 2)
  var i = 0
  for b in bytes:
    result[i] = digits[int(b shr 4)]
    result[i + 1] = digits[int(b and 0x0F)]
    i += 2

proc fromHexBytes*(hex: string): seq[byte] =
  if hex.len mod 2 != 0:
    raise newException(ValueError, "odd-length hex string")
  result = newSeq[byte](hex.len div 2)
  for i in 0 ..< result.len:
    result[i] = byte(parseHexInt(hex[i * 2 .. i * 2 + 1]))

proc sha256Hex*(data: string): string =
  ensureInit()
  var digest: array[32, byte]
  let input = if data.len == 0: "" else: data
  if crypto_hash_sha256(digest[0].addr, input.cstring, culonglong(input.len)) != 0:
    raise newException(IOError, "libsodium: sha256 failed")
  toHexLower(digest)

proc newKeypair*(): tuple[publicKey: string, secretKey: string] =
  ensureInit()
  var pk: array[PublicKeyBytes, byte]
  var sk: array[SecretKeyBytes, byte]
  if crypto_sign_keypair(pk[0].addr, sk[0].addr) != 0:
    raise newException(IOError, "libsodium: keypair failed")
  (toHexLower(pk), toHexLower(sk))

proc signDetached*(message, secretKeyHex: string): string =
  ensureInit()
  let secretKey = fromHexBytes(secretKeyHex)
  if secretKey.len != SecretKeyBytes:
    raise newException(ValueError, "ed25519 secret key must be 64 bytes")
  var signature: array[SignatureBytes, byte]
  var signatureLen: culonglong = 0
  if crypto_sign_detached(signature[0].addr, signatureLen.addr, message.cstring,
                          culonglong(message.len), secretKey[0].addr) != 0:
    raise newException(IOError, "libsodium: signing failed")
  toHexLower(signature)

proc stripPrefix*(value: string): string =
  if value.startsWith("ed25519:"): value[8 .. ^1] else: value

proc verifyDetached*(signatureHex, message, publicKeyHex: string): bool =
  ensureInit()
  let signature = fromHexBytes(stripPrefix(signatureHex))
  let publicKey = fromHexBytes(publicKeyHex)
  if signature.len != SignatureBytes or publicKey.len != PublicKeyBytes:
    return false
  crypto_sign_verify_detached(signature[0].addr, message.cstring,
                              culonglong(message.len), publicKey[0].addr) == 0

proc noise*(size: int): seq[byte] =
  ensureInit()
  result = newSeq[byte](size)
  if size > 0:
    randombytes_buf(result[0].addr, csize_t(size))

proc newSecretKey*(): string =
  ensureInit()
  var key: array[KeyBytes, byte]
  crypto_secretbox_keygen(key[0].addr)
  toHexLower(key)

proc seal*(plaintext: string, keyHex: string): string =
  ## XSalsa20-Poly1305: returns nonce || ciphertext, hex encoded.
  ensureInit()
  let key = fromHexBytes(keyHex)
  if key.len != KeyBytes:
    raise newException(ValueError, "secretbox key must be 32 bytes")
  let nonce = noise(NonceBytes)
  var cipher = newSeq[byte](plaintext.len + MacBytes)
  let message = if plaintext.len == 0: "" else: plaintext
  if crypto_secretbox_easy(cipher[0].addr, message.cstring, culonglong(message.len),
                           nonce[0].addr, key[0].addr) != 0:
    raise newException(IOError, "libsodium: secretbox seal failed")
  toHexLower(nonce) & toHexLower(cipher)

proc sealRaw*(plaintext, rawKey: string): string =
  ## XSalsa20-Poly1305 with a raw 32-byte key (the B3 runtime key):
  ## returns nonce || ciphertext, hex encoded.
  ensureInit()
  if rawKey.len != KeyBytes:
    raise newException(ValueError, "secretbox raw key must be 32 bytes")
  let nonce = noise(NonceBytes)
  var cipher = newSeq[byte](plaintext.len + MacBytes)
  let message = if plaintext.len == 0: "" else: plaintext
  if crypto_secretbox_easy(cipher[0].addr, message.cstring, culonglong(message.len),
                           nonce[0].addr, rawKey.cstring) != 0:
    raise newException(IOError, "libsodium: secretbox seal failed")
  toHexLower(nonce) & toHexLower(cipher)

proc openRaw*(sealedHex, rawKey: string): string =
  ## Inverse of `sealRaw`; raises ValueError on a bad key or tampered data.
  ensureInit()
  if rawKey.len != KeyBytes:
    raise newException(ValueError, "secretbox raw key must be 32 bytes")
  let raw = fromHexBytes(sealedHex)
  if raw.len < NonceBytes + MacBytes:
    raise newException(ValueError, "secretbox payload too short")
  var nonce: array[NonceBytes, byte]
  for i in 0 ..< NonceBytes:
    nonce[i] = raw[i]
  let cipherLen = raw.len - NonceBytes
  var cipher = newSeq[byte](cipherLen)
  for i in 0 ..< cipherLen:
    cipher[i] = raw[NonceBytes + i]
  var plain = newSeq[byte](max(1, cipherLen - MacBytes))   # room to point at, also for ""
  if crypto_secretbox_open_easy(plain[0].addr, cipher[0].addr,
                                culonglong(cipherLen), nonce[0].addr,
                                rawKey.cstring) != 0:
    raise newException(ValueError, "libsodium: secretbox open failed")
  plain.setLen(cipherLen - MacBytes)
  var text = newString(plain.len)
  for i, b in plain:
    text[i] = char(b)
  text

proc open*(sealedHex, keyHex: string): string =
  ensureInit()
  let key = fromHexBytes(keyHex)
  if key.len != KeyBytes:
    raise newException(ValueError, "secretbox key must be 32 bytes")
  let raw = fromHexBytes(sealedHex)
  if raw.len < NonceBytes + MacBytes:
    raise newException(ValueError, "secretbox payload too short")
  var nonce: array[NonceBytes, byte]
  for i in 0 ..< NonceBytes:
    nonce[i] = raw[i]
  let cipherLen = raw.len - NonceBytes
  var cipher = newSeq[byte](cipherLen)
  for i in 0 ..< cipherLen:
    cipher[i] = raw[NonceBytes + i]
  var plain = newSeq[byte](max(1, cipherLen - MacBytes))   # room to point at, also for ""
  if crypto_secretbox_open_easy(plain[0].addr, cipher[0].addr, culonglong(cipherLen),
                                nonce[0].addr, key[0].addr) != 0:
    raise newException(ValueError, "secretbox: authentication failed")
  plain.setLen(cipherLen - MacBytes)
  for b in plain:
    result.add(char(b))
