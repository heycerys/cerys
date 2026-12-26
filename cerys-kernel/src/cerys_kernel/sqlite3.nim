## Minimal SQLite 3 FFI shim.
##
## This is the only place the kernel touches C handles. It deliberately uses
## Nim's opaque `pointer` type and never dereferences one, so the ADR-0002 ban
## on `ptr`, `cast` and `unsafeAddr` still holds for every other module.
##
## No headers are required; the symbols are linked against libsqlite3.

{.push, cdecl.}

{.passL: "-lsqlite3".}

type
  Csqlite3* = pointer
  Csqlite3_stmt* = pointer

const
  SQLITE_OK* = cint(0)
  SQLITE_ROW* = cint(100)
  SQLITE_DONE* = cint(101)
  SQLITE_OPEN_READWRITE* = cint(0x00000002)
  SQLITE_OPEN_CREATE* = cint(0x00000004)
  SQLITE_OPEN_FULLMUTEX* = cint(0x00010000)

proc sqlite3_open_v2*(filename: cstring, db: var Csqlite3, flags: cint,
                     vfs: cstring): cint {.importc.}
proc sqlite3_close_v2*(db: Csqlite3): cint {.importc.}
proc sqlite3_errmsg*(db: Csqlite3): cstring {.importc.}
proc sqlite3_errstr*(code: cint): cstring {.importc.}
proc sqlite3_busy_timeout*(db: Csqlite3, ms: cint): cint {.importc.}
proc sqlite3_prepare_v2*(db: Csqlite3, sql: cstring, nbyte: cint,
                        stmt: var Csqlite3_stmt, tail: var cstring): cint {.importc.}
proc sqlite3_step*(stmt: Csqlite3_stmt): cint {.importc.}
proc sqlite3_reset*(stmt: Csqlite3_stmt): cint {.importc.}
proc sqlite3_finalize*(stmt: Csqlite3_stmt): cint {.importc.}
proc sqlite3_bind_text*(stmt: Csqlite3_stmt, index: cint, value: cstring,
                       length: cint, destructor: pointer): cint {.importc.}
proc sqlite3_bind_int64*(stmt: Csqlite3_stmt, index: cint, value: int64): cint {.importc.}
proc sqlite3_bind_double*(stmt: Csqlite3_stmt, index: cint, value: cdouble): cint {.importc.}
proc sqlite3_bind_null*(stmt: Csqlite3_stmt, index: cint): cint {.importc.}
proc sqlite3_column_text*(stmt: Csqlite3_stmt, index: cint): cstring {.importc.}
proc sqlite3_column_int64*(stmt: Csqlite3_stmt, index: cint): int64 {.importc.}
proc sqlite3_column_double*(stmt: Csqlite3_stmt, index: cint): cdouble {.importc.}
proc sqlite3_column_type*(stmt: Csqlite3_stmt, index: cint): cint {.importc.}
proc sqlite3_column_count*(stmt: Csqlite3_stmt): cint {.importc.}
proc sqlite3_column_name*(stmt: Csqlite3_stmt, index: cint): cstring {.importc.}
proc sqlite3_changes*(db: Csqlite3): cint {.importc.}
proc sqlite3_last_insert_rowid*(db: Csqlite3): int64 {.importc.}
proc sqlite3_exec*(db: Csqlite3, sql: cstring, callback: pointer,
                  arg: pointer, errmsg: var cstring): cint {.importc.}
proc sqlite3_free*(msg: pointer): cint {.importc.}

{.pop.}

const SQLITE_COLUMN_INTEGER* = cint(1)
const SQLITE_COLUMN_FLOAT* = cint(2)
const SQLITE_COLUMN_NULL* = cint(5)
