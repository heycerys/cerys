## Thin SQLite wrapper. All kernel state lives behind this module (ADR-0004).

import std/[json, strutils]

import ./sqlite3

type
  DbError* = object of CatchableError
    code*: int

  ValueKind* = enum
    vkNull, vkInt, vkFloat, vkText

  Value* = object
    case kind*: ValueKind
    of vkNull: discard
    of vkInt: intVal*: int64
    of vkFloat: floatVal*: float
    of vkText: textVal*: string

  Db* = ref object
    handle: Csqlite3
    path*: string

proc vNull*(): Value = Value(kind: vkNull)
proc vInt*(value: int64): Value = Value(kind: vkInt, intVal: value)
proc vInt*(value: int): Value = vInt(int64(value))
proc vFloat*(value: float): Value = Value(kind: vkFloat, floatVal: value)
proc vText*(value: string): Value = Value(kind: vkText, textVal: value)
proc vText*(value: JsonNode): Value =
  if value.kind == JNull: vNull()
  elif value.kind == JString: vText(value.getStr)
  elif value.kind == JBool: vText($value.getBool)
  else: vText($value)

proc exec*(db: Db, sql: string)

proc fail(db: Db, what: string, code = 0) {.noreturn.} =
  var message = what
  if not db.isNil and not db.handle.isNil:
    message.add(": " & $sqlite3_errmsg(db.handle))
  elif code != 0:
    message.add(": " & $sqlite3_errstr(cint(code)))
  raise newException(DbError, message)

proc openDb*(path: string, busyMs = 5000): Db =
  result = Db(path: path)
  let flags = SQLITE_OPEN_READWRITE or SQLITE_OPEN_CREATE or SQLITE_OPEN_FULLMUTEX
  if sqlite3_open_v2(path.cstring, result.handle, flags, nil) != SQLITE_OK:
    result.fail("cannot open database")
  discard sqlite3_busy_timeout(result.handle, cint(busyMs))
  result.exec("PRAGMA journal_mode=WAL")
  result.exec("PRAGMA foreign_keys=ON")
  result.exec("PRAGMA synchronous=NORMAL")
  # Migration updates replace plaintext with sealed values. Zero freed pages so
  # an old payload cannot survive in the main file after a checkpoint.
  result.exec("PRAGMA secure_delete=ON")

proc closeDb*(db: Db) =
  if db.isNil or db.handle.isNil:
    return
  discard sqlite3_close_v2(db.handle)
  db.handle = nil

proc exec*(db: Db, sql: string) =
  var message: cstring = nil
  if sqlite3_exec(db.handle, sql.cstring, nil, nil, message) != SQLITE_OK:
    let detail = if message.isNil: "" else: $message
    if not message.isNil:
      discard sqlite3_free(message)
    raise newException(DbError, "sql failed (" & detail & "): " & sql)

proc bindArgs(db: Db, stmt: Csqlite3_stmt, args: openArray[Value]) =
  for i, arg in args:
    let index = cint(i + 1)
    let code = case arg.kind
      of vkNull: sqlite3_bind_null(stmt, index)
      of vkInt: sqlite3_bind_int64(stmt, index, arg.intVal)
      of vkFloat: sqlite3_bind_double(stmt, index, arg.floatVal)
      of vkText: sqlite3_bind_text(stmt, index, arg.textVal.cstring, cint(arg.textVal.len), nil)
    if code != SQLITE_OK:
      db.fail("bind failed at index " & $(i + 1))

proc exec*(db: Db, sql: string, args: openArray[Value]) =
  var stmt: Csqlite3_stmt = nil
  var tail: cstring = nil
  if sqlite3_prepare_v2(db.handle, sql.cstring, cint(sql.len), stmt, tail) != SQLITE_OK:
    db.fail("prepare failed for: " & sql)
  defer: discard sqlite3_finalize(stmt)
  db.bindArgs(stmt, args)
  let code = sqlite3_step(stmt)
  if code != SQLITE_DONE and code != SQLITE_ROW:
    db.fail("step failed for: " & sql)

proc query*(db: Db, sql: string, args: openArray[Value] = []): seq[JsonNode] =
  var stmt: Csqlite3_stmt = nil
  var tail: cstring = nil
  if sqlite3_prepare_v2(db.handle, sql.cstring, cint(sql.len), stmt, tail) != SQLITE_OK:
    db.fail("prepare failed for: " & sql)
  defer: discard sqlite3_finalize(stmt)
  db.bindArgs(stmt, args)
  let columns = int(sqlite3_column_count(stmt))
  while true:
    let code = sqlite3_step(stmt)
    if code == SQLITE_DONE:
      break
    if code != SQLITE_ROW:
      db.fail("step failed for: " & sql)
    var row = newJObject()
    for i in 0 ..< columns:
      let name = $sqlite3_column_name(stmt, cint(i))
      case sqlite3_column_type(stmt, cint(i))
      of SQLITE_COLUMN_INTEGER:
        row[name] = %sqlite3_column_int64(stmt, cint(i))
      of SQLITE_COLUMN_FLOAT:
        row[name] = %sqlite3_column_double(stmt, cint(i))
      of SQLITE_COLUMN_NULL:
        row[name] = newJNull()
      else:
        let text = sqlite3_column_text(stmt, cint(i))
        row[name] = %(if text.isNil: "" else: $text)
    result.add(row)

proc queryOne*(db: Db, sql: string, args: openArray[Value] = []): JsonNode =
  let rows = db.query(sql, args)
  if rows.len == 0: newJNull() else: rows[0]

proc scalarInt*(db: Db, sql: string, args: openArray[Value] = []): int64 =
  let row = db.queryOne(sql, args)
  if row.kind == JObject:
    for key, value in row:
      if value.kind == JInt: return value.getInt
  result = 0

proc transaction*(db: Db, body: proc()) =
  db.exec("BEGIN IMMEDIATE")
  try:
    body()
    db.exec("COMMIT")
  except CatchableError:
    db.exec("ROLLBACK")
    raise

proc changes*(db: Db): int = int(sqlite3_changes(db.handle))
proc lastRowId*(db: Db): int64 = sqlite3_last_insert_rowid(db.handle)

proc quoteIdent*(name: string): string =
  "\"" & name.replace("\"", "\"\"") & "\""
