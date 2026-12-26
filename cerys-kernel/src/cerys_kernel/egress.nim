## Owner-only egress ledger (ADR-0029).
##
## One append-only JSONL segment per UTC day under `<state>/egress/`. A row is
## metadata only: timestamp, destination, purpose, data class, bytes,
## task/receipt ids, outcome and actor. It never contains a payload, URL, DNS
## name in a filename or a credential. A refused authorization writes no row
## because no connection happened.
##
## With an unlocked state key a row is sealed like `shared/egress.py` seals its
## own: `SEAL1:` + base64 of `SEAL1`, the nonce and the ciphertext. While the
## state is locked it is only counted, one byte in `YYYY-MM-DD.missed`.

import std/[base64, json, os, strutils, times]

import ./sealed, ./sodium, ./timefmt, ./ulid

type
  EgressError* = object of CatchableError

const
  EgressClasses* = ["public", "internal", "private", "secret"]
  EgressOutcomes* = ["ok", "error", "timeout", "unknown"]
  MaxRowBytes* = 8192
  FileMagic = "SEAL1"

proc validPurpose(value: string): bool =
  if value.len == 0 or value.len > 72:
    return false
  if value[0] notin {'a'..'z'}:
    return false
  for ch in value:
    if ch notin {'a'..'z', '0'..'9', '.', '_', '-'}:
      return false
  true

proc validDestination(value: string): bool =
  ## A bare host:port (IPv6 may be bracketed). No URL, wildcard or path.
  if value.len == 0 or value.len > 320:
    return false
  for ch in value:
    if ch in {'*', '/', '@', '?', '#', ' ', '\t', '\r', '\n', '\0'}:
      return false
  let splitAt =
    if value.startsWith("["):
      let close = value.find("]:")
      if close < 0: return false
      close + 1
    else:
      value.rfind(':')
  if splitAt <= 0 or splitAt >= value.len - 1:
    return false
  let host = value[0 ..< splitAt]
  let port = value[splitAt + 1 .. ^1]
  if host.len == 0 or port.len == 0 or port.len > 5:
    return false
  if not value.startsWith("[") and ('[' in host or ']' in host):
    return false
  for ch in port:
    if ch notin {'0'..'9'}: return false
  if port.len > 1 and port[0] == '0': return false
  let number = parseInt(port)
  number >= 1 and number <= 65535

proc validActor(value: string): bool =
  if value.len == 0 or value.len > 96:
    return false
  for ch in value:
    if ch notin {'a'..'z', '0'..'9', '-', '_', '.', '@', ':'}:
      return false
  true

proc append(path, text: string) =
  if symlinkExists(path):
    raise newException(EgressError, "egress ledger must not be a symlink")
  try:
    var handle: File
    if not open(handle, path, fmAppend):
      raise newException(EgressError, "cannot open the egress ledger")
    try:
      handle.write(text)
    finally:
      handle.close()
    setFilePermissions(path, {fpUserRead, fpUserWrite})
  except OSError as exc:
    raise newException(EgressError, "cannot append to the egress ledger: " & exc.msg)

proc sealRow(line, key: string): string =
  var raw = FileMagic
  for b in fromHexBytes(sealRaw(line, key)): raw.add(char(b))
  RowMagic & encode(raw)

proc recordEgress*(directory, destination, purpose, dataClass: string,
                   bytesSent: int64, task = "", receipt = "",
                   outcome = "ok", actor = "",
                   stateKeyPath = "", keyfilePath = ""): JsonNode =
  ## Append one row. Call this only after the egress attempt; refusing an
  ## authorization is not an egress event. Raises `EgressError` on a malformed
  ## row or a path that is not a real owner-only directory.
  if directory.len == 0:
    raise newException(EgressError, "egress ledger directory is empty")
  if not validDestination(destination):
    raise newException(EgressError, "egress destination is not host:port")
  if not validPurpose(purpose):
    raise newException(EgressError, "egress purpose is invalid")
  if dataClass notin EgressClasses:
    raise newException(EgressError, "egress data class is invalid")
  if outcome notin EgressOutcomes:
    raise newException(EgressError, "egress outcome is invalid")
  if bytesSent < 0 or bytesSent > 1_000_000_000_000'i64:
    raise newException(EgressError, "egress byte count is out of range")
  if task.len > 128 or receipt.len > 128:
    raise newException(EgressError, "egress ids are too long")
  if actor.len > 0 and not validActor(actor):
    raise newException(EgressError, "egress actor is invalid")

  try:
    if symlinkExists(directory):
      raise newException(EgressError, "egress directory must not be a symlink")
    createDir(directory)
    if getFileInfo(directory, followSymlink = false).kind != pcDir:
      raise newException(EgressError, "egress path is not a directory")
    setFilePermissions(directory, {fpUserRead, fpUserWrite, fpUserExec})
  except OSError as exc:
    raise newException(EgressError, "cannot prepare the egress directory: " & exc.msg)

  let day = getTime().utc.format("yyyy-MM-dd")
  let row = %*{
    "schema": 1,
    "ts": nowIso(),
    "id": "eg_" & newUlid(),
    "destination": destination.toLowerAscii(),
    "purpose": purpose,
    "data_class": dataClass,
    "bytes": bytesSent,
    "task": task,
    "receipt": receipt,
    "outcome": outcome,
    "actor": actor
  }
  let line = $row
  if line.len >= MaxRowBytes:
    raise newException(EgressError, "egress row is too large")
  var key = ""
  try:
    if keyLocked(keyfilePath, stateKeyPath):
      append(directory / (day & ".missed"), ".")
      raise newException(EgressError, "egress ledger is encrypted and the state is locked")
    if keyfilePath.len > 0 and fileExists(keyfilePath): key = activeKey(stateKeyPath)
  except SealedTextError as exc:
    raise newException(EgressError, "state key is not readable: " & exc.msg)
  append(directory / (day & ".jsonl"), (if key.len > 0: sealRow(line, key) else: line) & "\n")
  row
