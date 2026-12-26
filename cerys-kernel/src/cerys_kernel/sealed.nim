## Row-level sealed text for SQLite columns (ADR-0031).
##
## A sealed text value is ``SEAL1:`` followed by lowercase hex of
## ``nonce(24) || secretbox ciphertext``. It is the same primitive as the
## authenticated file format in ADR-0030; only the wrapper differs so a value
## can live in a SQLite TEXT column. Legacy plaintext values stay readable.

import std/[os, strutils]

import ./sodium

type
  SealedTextError* = object of CatchableError

const
  RowMagic* = "SEAL1:"

proc activeKey*(stateKeyPath: string): string =
  ## The raw 32-byte session key, or ``""`` when no runtime key exists.
  if stateKeyPath.len == 0 or not fileExists(stateKeyPath):
    return ""
  let raw = readFile(stateKeyPath)
  if raw.len != KeyBytes:
    raise newException(SealedTextError, "state key has the wrong size")
  raw

proc keyLocked*(keyfilePath, stateKeyPath: string): bool =
  ## A wrapped key exists but the session key was not unlocked.
  keyfilePath.len > 0 and fileExists(keyfilePath) and
    activeKey(stateKeyPath).len == 0

proc isSealedText*(value: string): bool =
  value.startsWith(RowMagic)

proc sealText*(plaintext, rawKey: string): string =
  if rawKey.len != KeyBytes:
    raise newException(SealedTextError, "state key is not available")
  RowMagic & sealRaw(plaintext, rawKey)

proc openText*(sealed, rawKey: string): string =
  if not sealed.startsWith(RowMagic):
    raise newException(SealedTextError, "value is not sealed")
  if rawKey.len != KeyBytes:
    raise newException(SealedTextError, "state is locked")
  try:
    openRaw(sealed[RowMagic.len .. ^1], rawKey)
  except ValueError as exc:
    raise newException(SealedTextError, "sealed value is not authentic: " & exc.msg)

proc sealedHash*(plaintext: string): string =
  "sha256:" & sha256Hex(plaintext)
