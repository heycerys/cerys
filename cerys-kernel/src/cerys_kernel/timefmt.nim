## RFC3339 timestamps. The kernel emits UTC with milliseconds and accepts any
## explicit offset on input (ADR-0004).

import std/[strutils, times]

proc nowIso*(): string =
  getTime().utc.format("yyyy-MM-dd'T'HH:mm:ss'.'fff'Z'")

proc isoOf*(seconds: int64): string =
  ## Epoch seconds in the form of `nowIso`, so the two compare as text.
  fromUnix(seconds).utc.format("yyyy-MM-dd'T'HH:mm:ss'.'fff'Z'")

proc nowSeconds*(): int64 =
  getTime().toUnix

proc parseRfc3339*(value: string): int64 =
  ## Epoch seconds. Fractions are accepted and truncated.
  if value.len < 19 or value[4] != '-' or value[7] != '-' or
     value[10] notin {'T', 't', ' '} or value[13] != ':' or value[16] != ':':
    raise newException(ValueError, "invalid RFC3339 timestamp: " & value)

  for i in [0, 1, 2, 3, 5, 6, 8, 9, 11, 12, 14, 15, 17, 18]:
    if value[i] notin {'0'..'9'}:
      raise newException(ValueError, "invalid RFC3339 timestamp: " & value)
  let year = parseInt(value[0 .. 3])
  let month = parseInt(value[5 .. 6])
  let day = parseInt(value[8 .. 9])
  let hour = parseInt(value[11 .. 12])
  let minute = parseInt(value[14 .. 15])
  let second = parseInt(value[17 .. 18])
  if month notin 1 .. 12 or day < 1 or day > getDaysInMonth(Month(month), year) or
     hour > 23 or minute > 59 or second > 60:
    raise newException(ValueError, "no such date or time: " & value)

  var rest = value[19 .. ^1]
  if rest.len > 0 and rest[0] == '.':
    var i = 1
    while i < rest.len and rest[i] in {'0'..'9'}:
      inc i
    rest = rest[i .. ^1]

  var offset = 0
  if rest.len == 0 or rest == "Z" or rest == "z":
    offset = 0
  elif rest.len == 6 and rest[0] in {'+', '-'} and rest[3] == ':':
    let sign = if rest[0] == '-': -1 else: 1
    offset = sign * (parseInt(rest[1 .. 2]) * 3600 + parseInt(rest[4 .. 5]) * 60)
  else:
    raise newException(ValueError, "invalid RFC3339 offset: " & value)

  let stamp = dateTime(year, Month(month), day, hour, minute, second, 0, utc())
  stamp.toTime.toUnix - int64(offset)

proc isPast*(value: string, now: int64 = 0): bool =
  let at = if now == 0: nowSeconds() else: now
  parseRfc3339(value) <= at
