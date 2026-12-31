## The sandbox's mandatory seccomp-BPF baseline.
##
## Audited FFI surface #4. The BPF program and the `sock_fprog`
## structure it needs live in `seccomp_shim.c`; this module declares exactly one
## zero-argument integer function. No Nim code sees, builds, or dereferences a
## filter structure, and `cast`/`ptr`/`unsafeAddr` stay banned here like
## everywhere else in the kernel.
##
## Install order in `sandbox.childMain` is contractual: rlimits, no-new-privs,
## optional netns, **this**, then umask/chdir/exec. `unshare(CLONE_NEWNET)` must
## happen first because the baseline denies `unshare`. Failure exits 125; there
## is no unfiltered mode.

import std/os

const shimDirectory = currentSourcePath().parentDir

{.passC: "-I" & shimDirectory.}
{.compile: "seccomp_shim.c".}

proc cInstallBaseline(denySignals: cint): cint {.
  importc: "sandbox_install_seccomp_baseline",
  header: "seccomp_shim.h",
  sideEffect.}

proc installBaseline*(denySignals = false): cint =
  ## Install the baseline in the calling process. `0` on success, `-1` with
  ## `errno` set on failure. When Landlock ABI < 6 cannot scope signals, deny
  ## the signalling syscalls instead.
  cInstallBaseline(if denySignals: 1 else: 0)
