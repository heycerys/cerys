## The contracts' own matcher (patterns.nim, ADR-0047): it stands where a library stood, and decides who may ask for what.
import std/[json, os, sets, strutils, times]

import cerys_contracts, patterns
import cerys_kernel/approvals

import ./helpers

proc yes(pattern: string, values: varargs[string]) =
  let p = compilePattern(pattern)
  for v in values:
    check(pattern & " takes " & escape(v[0 ..< min(40, v.len)]), v.matches(p))

proc no(pattern: string, values: varargs[string]) =
  let p = compilePattern(pattern)
  for v in values:
    check(pattern & " refuses " & escape(v[0 ..< min(40, v.len)]), not v.matches(p))

# What it can do.
yes("^abc$", "abc"); no("^abc$", "", "ab", "abcd", "xabc", "abc\n", "\nabc", "ABC")
yes("^a\\.b$", "a.b"); no("^a\\.b$", "axb")
yes("^a.c$", "abc", "a\0c", "a\xffc"); no("^a.c$", "a\nc", "ac")
yes("^\\d+$", "0", "0123456789"); no("^\\d+$", "", "1a", "\xd9\xa1")
yes("^[a-cX_.+-]$", "a", "c", "X", "_", ".", "+", "-"); no("^[a-cX_.+-]$", "d", "x", ",", "")
yes("^(ab|a|cde)f$", "abf", "af", "cdef"); no("^(ab|a|cde)f$", "f", "abaf", "cdf")
yes("^(?:ab)*$", "", "ab", "abab"); no("^(?:ab)*$", "a", "aba")
yes("^(a*b?)*c$", "c", "aabac", "bbc"); no("^(a*b?)*c$", "", "ca")
yes("^x?y$", "y", "xy"); no("^x?y$", "xxy")
yes("^a{3}$", "aaa"); no("^a{3}$", "aa", "aaaa")
yes("^a{1,3}$", "a", "aa", "aaa"); no("^a{1,3}$", "", "aaaa")
yes("^(ab){0,2}c$", "c", "abc", "ababc"); no("^(ab){0,2}c$", "abababc")
yes("^((?!(?:no|never)$)[a-z]+|no!)$", "yes", "non", "nev", "nevers", "no!"); no("^((?!(?:no|never)$)[a-z]+|no!)$", "no", "never", "never!", "")

# A pattern that was never made fits nothing, not everything.
var never: Pattern
check("an empty Pattern fits nothing", not "".matches(never) and not "a".matches(never))

# Anything it doesn't know is an error, never a guess.
for bad in ["", "^", "$", "^$", "abc", "^abc", "abc$", "^a|b$", "^a)$", "^(a$", "^a\\$", "^()$", "^(a|)$", "^*$", "^a**$", "^a*?$", "^a++$", "^a{,3}$", "^a{2,}$",
            "^a{3,2}$", "^a{0}$", "^a{x}$", "^a{2$", "^a{99999}$", "^a{1001}$", "^(a{1000}){1000}$", "^[]$", "^[^a]$", "^[a$", "^[z-a]$", "^[a-]b]$", "^[+-9]$", "^[\\d-z]$",
            "^[a-\\d]$", "^[[:alpha:]]$", "^a]$", "^a}$", "^\\w$", "^\\s$", "^\\bz$", "^\\1$", "^\\n$", "^(?i)a$", "^(?=a)a$", "^(?<=a)a$", "^(?<n>a)$", "^(?P<n>a)$", "^a(?!b)c$",
            "^((?!a)b)*$", "^((?!a)b)?$", "^(?!a)*b$", "^(?!(?!a)b)c$", "^$*a$", "^a^b$", "^\xc3\xa9$", "^a\nb$", "^" & "(".repeat(40) & "a" & ")".repeat(40) & "$"]:
  try:
    discard compilePattern(bad)
    check("refuses the pattern " & escape(bad[0 ..< min(40, bad.len)]), false)
  except PatternError:
    check("refuses the pattern " & escape(bad[0 ..< min(40, bad.len)]), true)

# Every pattern in the contracts is one it knows.
var all: HashSet[string]
proc collect(node: JsonNode) =
  case node.kind
  of JObject:
    for key, value in node:
      if key == "pattern" and value.kind == JString: all.incl value.getStr
      collect(value)
  of JArray:
    for value in node: collect(value)
  else: discard
for path in walkFiles(contractsDir() / "*.schema.json"):
  collect(parseFile(path))
check("the contracts have patterns", all.len >= 15, $all.len)
for text in all:
  try:
    discard compilePattern(text)
    check("knows " & text[0 ..< min(50, text.len)], true)
  except PatternError as e:
    check("knows " & text[0 ..< min(50, text.len)], false, e.msg)

# Who may ask.
for good in ["cerys", "cerys-kernel", "a1", "human:sam", "human:a b", "agent:x", "plugin:a-b", "humans", "agents"]:
  check("an actor: " & good, validActor(good))
for bad in ["", "a", "human", "agent", "plugin", "broadcast", "human:", "agent:", "plugin:-a", "Cerys", "cerys\n", "human:sam\n", "human:\n", "human\n", "cerys ", " cerys", "ce\0rys", "a".repeat(33)]:
  check("not an actor: " & escape(bad), not validActor(bad))

# A long value can't hold the kernel up, also not one that made for trouble in a matcher that tries one way after the other.
let long = "a".repeat(200_000)
let start = epochTime()
discard (long & "!").matches(compilePattern("^(a*a*)*b$"))
discard (long & "!").matches(compilePattern("^(a|a|aa)+$"))
discard long.matches(compilePattern("^x:.{1,400}$"))
let took = epochTime() - start
check("200,000 bytes are looked at in moments", took < 5, formatFloat(took, ffDecimal, 2) & " s")

quit(finish())
