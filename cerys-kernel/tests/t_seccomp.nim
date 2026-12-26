## Seccomp baseline suite (ADR-0007; BUILD_HANDOFF Phase 3 tail).
##
## Every check is a differential test: the same probe runs first unfiltered as a
## control, then under the sandbox. A filter is only proven when the control reached
## the syscall and the sandboxed run got `EPERM` (`ENOSYS` for `clone3`). Probes
## that ambient policy already denies are skipped, never silently passed.
##
## The probe mode is the test binary re-executing itself:
##     <this binary> --probe ptrace

import std/[os, osproc, posix, strutils]

import cerys_kernel/sandbox

import ./helpers

const
  ProbeFlag = "--probe"

  # x86_64 syscall numbers, straight from the C headers like linux.nim does.
var
  NrPtrace {.importc: "__NR_ptrace", header: "<sys/syscall.h>".}: clong
  NrKeyctl {.importc: "__NR_keyctl", header: "<sys/syscall.h>".}: clong
  NrBpf {.importc: "__NR_bpf", header: "<sys/syscall.h>".}: clong
  NrClone3 {.importc: "__NR_clone3", header: "<sys/syscall.h>".}: clong
  NrIoUringSetup {.importc: "__NR_io_uring_setup",
                   header: "<sys/syscall.h>".}: clong
  NrUnshare {.importc: "__NR_unshare", header: "<sys/syscall.h>".}: clong
  NrSetsid {.importc: "__NR_setsid", header: "<sys/syscall.h>".}: clong
  NrSetpgid {.importc: "__NR_setpgid", header: "<sys/syscall.h>".}: clong

const
  CloneNewUser = clong(0x10000000)

proc rawSyscall(number: clong): clong
  {.importc: "syscall", varargs, header: "<unistd.h>", sideEffect.}

# --------------------------------------------------------------------------
# Probe side
# --------------------------------------------------------------------------

proc outcome(returned: clong): string =
  if returned >= 0:
    return "ok"
  case errno
  of EPERM: "eperm"
  of ENOSYS: "enosys"
  of EFAULT: "efault"
  of EINVAL: "einval"
  else: "errno:" & $errno

proc emit(result: string) =
  stdout.writeLine("result=" & result)
  stdout.flushFile()

proc inForkedChild(body: proc(): clong) =
  ## Run one syscall in a non-leader child, so `setsid`/`setpgid` are tested on
  ## their own merits instead of the parent's luck.
  let pid = fork()
  if pid == 0:
    emit(outcome(body()))
    exitnow(0)
  var status: cint = 0
  discard waitpid(pid, status, 0)

proc runProbe(name: string) =
  case name
  of "ptrace":
    emit(outcome(rawSyscall(NrPtrace, clong(0), clong(0), clong(0),
                            clong(0))))
  of "keyctl":
    emit(outcome(rawSyscall(NrKeyctl, clong(0), clong(0), clong(0),
                            clong(0), clong(0))))
  of "bpf":
    emit(outcome(rawSyscall(NrBpf, clong(0), clong(0), clong(0))))
  of "clone3":
    emit(outcome(rawSyscall(NrClone3, clong(0), clong(0))))
  of "io_uring_setup":
    var params = newString(256)
    emit(outcome(rawSyscall(NrIoUringSetup, clong(4), addr params[0])))
  of "unshare_userns":
    emit(outcome(rawSyscall(NrUnshare, CloneNewUser)))
  of "setsid":
    inForkedChild(proc(): clong = rawSyscall(NrSetsid))
  of "setpgid":
    inForkedChild(proc(): clong = rawSyscall(NrSetpgid, clong(0), clong(0)))
  else:
    stderr.writeLine("unknown probe: " & name)
    quit(2)

# --------------------------------------------------------------------------
# Parent side
# --------------------------------------------------------------------------

proc probeLimits(): SandboxLimits =
  ## `processes = 0` leaves RLIMIT_NPROC alone, so a busy desktop cannot starve
  ## the probes; t_sandbox owns the ambient-headroom semantics (O6).
  SandboxLimits(cpuSeconds: 30, memoryMb: 512, fileSizeMb: 16,
                processes: 0, openFiles: 256, coreSizeMb: 0)

proc parseOutcome(output: string): string =
  for line in output.splitLines():
    if line.startsWith("result="):
      result = line["result=".len .. ^1]

proc unfiltered(probe: string): string =
  let self = getAppFilename()
  let (output, code) = execCmdEx(quoteShell(self) & " " & ProbeFlag & " " &
                                 probe)
  if code != 0:
    return "control-exit:" & $code
  parseOutcome(output)

proc underSandbox(probe: string): string =
  let result = run(@[getAppFilename(), ProbeFlag, probe], allowNetwork = true,
                   timeout = 15, limits = probeLimits())
  if not result.ok:
    return "sandbox-exit:" & $result.returncode & " " & result.stderr.strip()
  parseOutcome(result.stdout)

type ProbeSpec = tuple[name: string, expected: string]

let probes: seq[ProbeSpec] = @[
  ("ptrace", "eperm"),
  ("io_uring_setup", "eperm"),
  ("keyctl", "eperm"),
  ("bpf", "eperm"),
  ("clone3", "enosys"),
  ("unshare_userns", "eperm"),
  ("setsid", "eperm"),
  ("setpgid", "eperm"),
]

when isMainModule:
  for index in 1 .. paramCount():
    if paramStr(index) == ProbeFlag and index < paramCount():
      runProbe(paramStr(index + 1))
      quit(0)
    if paramStr(index) == ProbeFlag:
      stderr.writeLine("probe name required")
      quit(2)

  # The filter is installed and visible in the child, including after exec.
  let status = run(@["/bin/sh", "-c", "grep -E '^(Seccomp|Seccomp_filters)' " &
                     "/proc/self/status"], allowNetwork = true, timeout = 10,
                   limits = probeLimits())
  check("mode 2 filter is reported", status.stdout.contains("Seccomp:\t2"),
        status.stdout & status.stderr)
  check("exactly one filter is installed",
        status.stdout.contains("Seccomp_filters:\t1"),
        status.stdout & status.stderr)

  # Differential probes: the control proves the syscall was reachable, then the
  # sandbox must deny it with the documented errno.
  var skipped = 0
  for probe in probes:
    let control = unfiltered(probe.name)
    if probe.expected == "enosys" and control == "enosys":
      inc skipped
      echo "skip - ", probe.name, ": ambient policy already returns ENOSYS"
    elif control == "eperm":
      inc skipped
      echo "skip - ", probe.name, ": ambient policy already returns EPERM"
    else:
      check(probe.name & " control reaches the kernel",
            control.len > 0 and not control.startsWith("sandbox-exit"),
            control)
      let filtered = underSandbox(probe.name)
      check(probe.name & " is denied under the sandbox",
            filtered == probe.expected,
            "control=" & control & " sandbox=" & filtered)

  # The baseline must not be a blanket denial: ordinary work still runs.
  let ordinary = run(@["/bin/sh", "-c",
                       "echo alpha > out.txt; cat out.txt; " &
                       "/bin/sh -c 'echo beta'; mkdir sub && cd sub && pwd"],
                     allowNetwork = true, timeout = 15, limits = probeLimits())
  check("fork, exec and file writes still work", ordinary.ok,
        ordinary.stderr)
  check("child output is intact",
        ordinary.stdout.contains("alpha") and ordinary.stdout.contains("beta"),
        ordinary.stdout)
  check("child can create directories", ordinary.stdout.contains("/sub"),
        ordinary.stdout)

  # The suite must not become a no-op on a host that denies everything
  # ambiently; at least one differential probe has to be exercised.
  echo "probes skipped by ambient policy: ", skipped, "/", probes.len
  check("at least one deny-list probe is exercised", skipped < probes.len,
        "all probes were denied by ambient policy")
  quit(finish())
