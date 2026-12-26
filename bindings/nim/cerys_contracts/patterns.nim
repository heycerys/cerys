## Cerys contract validator runtime (Nim): the patterns, matched without a library (ADR-0047).
##
## A pattern covers the whole value: it starts with ^ and ends with $, and $ is
## the very end, so a line break after the value isn't let through. It works on
## bytes. This is all there is; anything else is a PatternError, never a guess:
##
##   a  \.        a printable ASCII character; punctuation with a \ before it
##   .  \d        any byte but a line break; 0 to 9
##   [a-z0-9_-]   one of these; a - that is meant as one comes first or last
##   (a|b) (?:a)  groups, and one of several
##   (?!a|b)      not one of these here; only where the value starts
##   * + ? {3} {1,63}
##
## All possible ways are followed side by side, one byte at a time, so a value
## costs its length times the size of the pattern at most, whatever is in it.

import std/strutils

type
  PatternError* = object of ValueError

  StepKind = enum
    skChars   ## one byte out of a set, then the next step
    skFork    ## go on at both places
    skJump    ## go on somewhere else
    skEnd     ## only where the value ends
    skNot     ## only if the steps after this one, up to their skDone, don't fit here
    skDone

  Step = object
    kind: StepKind
    chars: set[char]
    a, b: int                 ## where to go on, counted from this step

  Steps = seq[Step]

  Pattern* = object
    steps: Steps

  Parser = object
    text: string
    at: int
    depth: int
    consumed: bool            ## something may already have been read when this place is reached
    inNot: bool

const
  maxSteps = 4096
  maxRepeat = 1000
  maxDepth = 16
  digits = {'0'..'9'}
  special = {'\\', '^', '$', '.', '|', '?', '*', '+', '(', ')', '[', ']', '{', '}'}
  punctuation = {'!'..'/', ':'..'@', '['..'`', '{'..'~'}
  repeats = {'*', '+', '?', '{'}

proc refuse(p: Parser, why: string) {.noreturn.} =
  raise newException(PatternError, why & " (at " & $(p.at + 1) & " in " & p.text & ")")

proc peek(p: Parser): char =
  if p.at < p.text.len: p.text[p.at] else: '\0'

proc oneOf(chars: set[char]): Steps =
  @[Step(kind: skChars, chars: chars)]

proc escaped(p: var Parser): set[char] =
  ## What follows a backslash.
  inc p.at
  let c = p.peek
  if c == 'd':
    result = digits
  elif c in punctuation:
    result = {c}
  else:
    p.refuse("this escape isn't supported")
  inc p.at

proc oneOfClass(p: var Parser): set[char] =
  inc p.at
  if p.peek == '^':
    p.refuse("a class of what may not be there isn't supported")
  var first = true
  while p.peek != ']':
    let c = p.peek
    if c == '\\':
      result = result + p.escaped()
      if p.peek == '-' and p.at + 1 < p.text.len and p.text[p.at + 1] != ']':
        p.refuse("a range can't start with an escape")
    elif c notin {' '..'~'} or c == '[':
      p.refuse("a class isn't closed, or has something in it that isn't supported")
    elif c == '-' and not first and not (p.at + 1 < p.text.len and p.text[p.at + 1] == ']'):
      p.refuse("a - in a class comes first or last")
    else:
      inc p.at
      if c != '-' and p.peek == '-' and p.at + 1 < p.text.len and p.text[p.at + 1] != ']':
        inc p.at
        let last = p.peek
        if last notin {'0'..'9', 'A'..'Z', 'a'..'z'} or c notin {'0'..'9', 'A'..'Z', 'a'..'z'} or last < c:
          p.refuse("this range isn't supported")
        result = result + {c..last}
        inc p.at
      else:
        result.incl c
    first = false
  if first:
    p.refuse("a class is empty")
  inc p.at

proc number(p: var Parser): int =
  let start = p.at
  while p.peek in digits:
    inc p.at
    if p.at - start > 4:
      p.refuse("too many repetitions")
  if p.at == start:
    p.refuse("a number is missing")
  parseInt(p.text[start ..< p.at])

proc repeated(p: Parser, what: Steps, least, most: int): Steps =
  ## most = -1: as often as it likes.
  let size = what.len + 1
  if max(least, most) > maxRepeat or (max(least, most) + 1) * size > maxSteps:
    p.refuse("too many repetitions")
  for i in 1 .. least:
    result.add what
  if most < 0:
    result.add Step(kind: skFork, a: 1, b: size + 1)
    result.add what
    result.add Step(kind: skJump, a: -size)
  else:
    for left in countdown(most - least, 1):
      result.add Step(kind: skFork, a: 1, b: left * size)
      result.add what

proc alternatives(p: var Parser): Steps

proc group(p: var Parser): tuple[steps: Steps, looksOnly: bool] =
  inc p.at
  inc p.depth
  if p.depth > maxDepth:
    p.refuse("too many groups inside each other")
  if p.peek == '?':
    inc p.at
    case p.peek
    of ':': discard
    of '!':
      if p.consumed or p.inNot:
        p.refuse("(?! is only supported where the value starts")
      result.looksOnly = true
      p.inNot = true
    else: p.refuse("this kind of group isn't supported")
    inc p.at
  let inside = p.alternatives()
  if p.peek != ')':
    p.refuse("a group isn't closed")
  inc p.at
  dec p.depth
  if result.looksOnly:
    p.inNot = false
    p.consumed = false                                  # it only looks
    result.steps = @[Step(kind: skNot, a: inside.len + 2)] & inside & @[Step(kind: skDone)]
  else:
    result.steps = inside

proc item(p: var Parser): Steps =
  var looksOnly = false
  let c = p.peek
  case c
  of '(':
    (result, looksOnly) = p.group()
  of '$':
    inc p.at
    result = @[Step(kind: skEnd)]
    looksOnly = true
  of '[':
    result = oneOf(p.oneOfClass())
  of '\\':
    result = oneOf(p.escaped())
  of '.':
    inc p.at
    result = oneOf({'\0'..'\255'} - {'\n'})
  else:
    if c in special or c notin {' '..'~'}:
      p.refuse("this can't stand here")
    inc p.at
    result = oneOf({c})
  if c notin {'(', '$'}:
    p.consumed = true
  if p.peek notin repeats:
    return
  if looksOnly:
    p.refuse("there is nothing to repeat")
  let one = result
  for step in one:
    if step.kind == skNot:
      p.refuse("(?! can't be repeated: it is only looked at where the value starts")
  let sign = p.peek
  inc p.at
  case sign
  of '*': result = p.repeated(one, 0, -1)
  of '+': result = p.repeated(one, 1, -1)
  of '?': result = p.repeated(one, 0, 1)
  else:
    let least = p.number()
    var most = least
    if p.peek == ',':
      inc p.at
      most = p.number()
    if p.peek != '}' or most < least or most == 0:
      p.refuse("this repetition isn't supported")
    inc p.at
    result = p.repeated(one, least, most)
  if p.peek in repeats:
    p.refuse("a repetition can't be repeated")

proc sequence(p: var Parser): Steps =
  while p.at < p.text.len and p.peek notin {'|', ')'}:
    result.add p.item()
    if result.len > maxSteps:
      p.refuse("the pattern is too big")
  if result.len == 0:
    p.refuse("there is nothing here")

proc alternatives(p: var Parser): Steps =
  let before = p.consumed
  var consumed = false
  var branches: seq[Steps]
  while true:
    p.consumed = before
    branches.add p.sequence()
    consumed = consumed or p.consumed
    if p.peek != '|':
      break
    inc p.at
  p.consumed = consumed
  result = branches[^1]
  for i in countdown(branches.high - 1, 0):
    result = @[Step(kind: skFork, a: 1, b: branches[i].len + 2)] & branches[i] &
      @[Step(kind: skJump, a: result.len + 1)] & result
  if result.len > maxSteps:
    p.refuse("the pattern is too big")

proc compilePattern*(text: string): Pattern =
  ## Also at compile time, for a pattern that is written in the code.
  if text.len < 3 or text[0] != '^' or text[^1] != '$':
    raise newException(PatternError, "a pattern covers the whole value, from ^ to $: " & text)
  var p = Parser(text: text[1 .. ^2])
  result.steps = p.sequence()
  if p.at < p.text.len:
    p.refuse(if p.peek == '|': "alternatives need a group" else: "a group is closed that isn't open")
  result.steps.add Step(kind: skEnd)
  result.steps.add Step(kind: skDone)

proc fits(steps: Steps, start: int, value: string): bool =
  ## Is there a way from this step to a skDone, beginning where the value starts?
  var
    here, next, todo: seq[int]
    seen = newSeq[int](steps.len)                       # the place + 1 where a step was last looked at: once is enough
  template goOn(first, place: int) =
    todo.add first
    while todo.len > 0:
      let i = todo.pop()
      if seen[i] == place + 1:
        continue
      seen[i] = place + 1
      let step = steps[i]
      case step.kind
      of skChars: next.add i
      of skFork:
        todo.add i + step.b
        todo.add i + step.a
      of skJump: todo.add i + step.a
      of skEnd:
        if place == value.len:
          todo.add i + 1
      of skNot:
        if not steps.fits(i + 1, value):                # it only stands where the value starts, so it is looked at once
          todo.add i + step.a
      of skDone: return true
  goOn(start, 0)
  for place in 0 ..< value.len:
    if next.len == 0:
      return false
    swap(here, next)
    next.setLen 0
    for i in here:
      if value[place] in steps[i].chars:
        goOn(i + 1, place + 1)

proc matches*(value: string, pattern: Pattern): bool =
  ## The whole value, from its first byte to its last. A pattern that was never made fits nothing.
  pattern.steps.len > 0 and pattern.steps.fits(0, value)
