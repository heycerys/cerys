## Row-level sealed text for SQLite columns.
##
## A sealed text value is ``SEAL1:`` followed by lowercase hex of
## ``nonce(24) || secretbox ciphertext``. It is the same primitive as the
## authenticated file format; only the wrapper differs so a value
## can live in a SQLite TEXT column. Legacy plaintext values stay readable.

import std/[os, strutils]
from std/posix import Stat, S_ISDIR, S_ISREG, getuid, lstat

import ./sodium

type
  SealedTextError* = object of CatchableError

const
  RowMagic* = "SEAL1:"

proc runtimeKeyPath*(stateDir: string, sessions = "/run/user", memory = "/dev/shm"): string =
  ## Where the opened key lies: in memory, not on the disk beside the wrapped one.
  ## The same places as `key_home` in shared/state_crypto.py; fail closed (empty path,
  ## meaning locked) when there is no memory-only folder rather than writing beside the keyfile.
  let runtime = getEnv("XDG_RUNTIME_DIR")
  if runtime.len > 0: return runtime / "cerys-desktop" / "state.key"
  let session = sessions / $int(getuid())
  var info: Stat
  if lstat(session.cstring, info) == 0 and S_ISDIR(info.st_mode) and info.st_uid == getuid():
    return session / "cerys-desktop" / "state.key"
  if dirExists(memory): return memory / ("cerys-desktop-" & $int(getuid())) / "state.key"
  ""

proc activeKey*(stateKeyPath: string): string =
  ## The raw 32-byte session key, or ``""`` when no runtime key exists. A file that
  ## isn't this user's own is refused: anybody can put one into /dev/shm.
  var info: Stat
  if stateKeyPath.len == 0 or lstat(stateKeyPath.cstring, info) != 0:
    return ""
  if not S_ISREG(info.st_mode) or info.st_uid != getuid():
    raise newException(SealedTextError, "the state key's file isn't yours")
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
