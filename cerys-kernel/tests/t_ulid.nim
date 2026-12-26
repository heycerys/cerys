import std/strutils

import cerys_kernel/[timefmt, ulid]

import ./helpers

let a = newUlid()
check("ulid length", a.len == 26, a)
check("ulid valid", isValidUlid(a))
check("ulid alphabet", a.allCharsInSet({'0'..'9', 'A'..'Z'}) and
      not a.contains('I') and not a.contains('L') and not a.contains('O') and not a.contains('U'))

let b = newUlid()
check("ulid unique", a != b)

# Monotonic within one millisecond.
let stamp = 1_700_000_000_000'i64
let c = newUlid(stamp)
let d = newUlid(stamp)
check("ulid monotonic in same ms", d > c, c & " vs " & d)
check("ulid encodes time", ulidTime(c) == stamp)

# Rejections.
check("rejects short", not isValidUlid("01ARZ3NDEKTSV4RRFFQ69G5FA"))
check("rejects I", not isValidUlid("01ARZ3NDEKTSV4RRFFQ69G5FAI"))
check("rejects overflow first char", not isValidUlid("81ARZ3NDEKTSV4RRFFQ69G5FAV"))

# Timestamps: offsets normalise, fractions truncate, ordering holds.
check("parse utc",
      parseRfc3339("2026-11-30T12:00:00Z") == parseRfc3339("2026-11-30T13:00:00+01:00"))
check("parse millis truncate",
      parseRfc3339("2026-11-30T12:00:00.250Z") == parseRfc3339("2026-11-30T12:00:00Z"))
check("ordering",
      parseRfc3339("2026-11-30T12:00:01Z") - parseRfc3339("2026-11-30T12:00:00Z") == 1)
check("nowIso parses", parseRfc3339(nowIso()) > 0)
check("isPast", isPast("2020-01-01T00:00:00Z"))
check("not past", not isPast("2999-01-01T00:00:00Z"))

quit(finish())
