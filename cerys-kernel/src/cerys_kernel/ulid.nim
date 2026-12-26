## ULID generation and validation (26 chars, Crockford base32, no I L O U).

import std/[sysrand, times]

const
  Alphabet = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
  TimeChars = 10
  RandomChars = 16

var lastMillis: int64 = 0
var lastRandom: array[RandomChars, char]

proc charsToString(a: openArray[char]): string =
  result = newString(a.len)
  for i, ch in a:
    result[i] = ch

proc encodeTime(millis: int64): string =
  var value = millis
  result = newString(TimeChars)
  for i in countdown(TimeChars - 1, 0):
    result[i] = Alphabet[int(value and 31)]
    value = value shr 5

proc randomChars(): array[RandomChars, char] =
  var bytes: array[16, byte]
  if not urandom(bytes):
    # Never silently fall back to a weak source; fail closed.
    raise newException(IOError, "ULID: no system randomness available")
  for i in 0 ..< RandomChars:
    let b = if i mod 2 == 0: bytes[i div 2] shr 4 else: bytes[i div 2] and 0x0F
    result[i] = Alphabet[int(b and 31)]

proc newUlid*(millis: int64 = 0): string =
  ## Monotonic within a millisecond: the random part increments instead of
  ## being regenerated, so ordering matches insertion order.
  var now = millis
  if now == 0:
    now = getTime().toUnix * 1000 + int64(getTime().nanosecond div 1_000_000)
  if now == lastMillis:
    var i = RandomChars - 1
    while i >= 0 and lastRandom[i] == Alphabet[^1]:
      lastRandom[i] = Alphabet[0]
      dec i
    if i >= 0:
      lastRandom[i] = Alphabet[Alphabet.find(lastRandom[i]) + 1]
  else:
    lastRandom = randomChars()
  lastMillis = now
  result = encodeTime(now) & charsToString(lastRandom)

proc isValidUlid*(value: string): bool =
  if value.len != TimeChars + RandomChars:
    return false
  if value[0] > '7':
    return false
  for ch in value:
    if ch notin Alphabet:
      return false
  true

proc ulidTime*(value: string): int64 =
  ## Milliseconds encoded in a valid ULID.
  if not isValidUlid(value):
    raise newException(ValueError, "invalid ULID: " & value)
  for i in 0 ..< TimeChars:
    result = (result shl 5) or int64(Alphabet.find(value[i]))
