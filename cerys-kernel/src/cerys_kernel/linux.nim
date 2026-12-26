## Linux syscall shims for the sandbox (ADR-0002, audited FFI exception).
##
## Only integer arguments cross this boundary; no pointer is declared or
## returned. Everything here is a thin `importc` wrapper around libc so the
## sandbox never has to guess ABI numeric values.

var
  RLIMIT_CPU* {.importc, header: "<sys/resource.h>".}: cint
  RLIMIT_FSIZE* {.importc, header: "<sys/resource.h>".}: cint
  RLIMIT_CORE* {.importc, header: "<sys/resource.h>".}: cint
  RLIMIT_NPROC* {.importc, header: "<sys/resource.h>".}: cint
  RLIMIT_AS* {.importc, header: "<sys/resource.h>".}: cint

const
  PR_SET_NO_NEW_PRIVS* = cint(38)
  CLONE_NEWUSER* = cint(0x10000000)
  CLONE_NEWNET* = cint(0x40000000)

proc prctl*(option: cint, arg2, arg3, arg4, arg5: culong): cint
  {.importc, header: "<sys/prctl.h>", sideEffect.}

proc unshare*(flags: cint): cint
  {.importc, header: "<sched.h>", sideEffect.}

var
  LOCK_EX* {.importc, header: "<sys/file.h>".}: cint
  LOCK_NB* {.importc, header: "<sys/file.h>".}: cint

var O_NOFOLLOW* {.importc, header: "<fcntl.h>".}: cint
var MSG_DONTWAIT* {.importc, header: "<sys/socket.h>".}: cint

proc flock*(fd, operation: cint): cint
  {.importc, header: "<sys/file.h>", sideEffect.}
