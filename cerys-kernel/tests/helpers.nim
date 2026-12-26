## Test helpers: counting checks and throwaway directories.

import std/[os, strutils]

var passed* = 0
var failed* = 0

proc check*(name: string, condition: bool, detail = "") =
  if condition:
    inc passed
  else:
    inc failed
    echo "not ok - ", name, (if detail.len > 0: ": " & detail else: "")

proc checkRaises*(name: string, body: proc()) =
  try:
    body()
    check(name, false, "expected an exception")
  except CatchableError:
    check(name, true)

proc tempDir*(tag: string): string =
  result = getTempDir() / ("cerys-test-" & tag & "-" & $getCurrentProcessId())
  if dirExists(result):
    removeDir(result)
  createDir(result)

proc finish*(): int =
  echo "passed: ", passed, "  failed: ", failed
  if failed > 0: 1 else: 0
