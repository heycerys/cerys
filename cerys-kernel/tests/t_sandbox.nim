## The sandbox unit suite: limits, no_new_privs, timeout kill, env, stdin, output cap.
##
## The sandbox's rules, without invoking Python.

import std/[json, os, strutils, times]

import cerys_kernel/sandbox

import ./helpers

const Shell = "/bin/sh"

proc shell(script: string): seq[string] =
  @[Shell, "-c", script]

proc runDirs(base: string): seq[string] =
  if dirExists(base):
    for kind, path in walkDir(base):
      if kind == pcDir and extractFilename(path).startsWith(RunPrefix):
        result.add(extractFilename(path))

# Basic run and string-free command form.
let basic = run(@["/bin/echo", "sandbox"], allowNetwork = true, timeout = 5)
check("basic run is ok", basic.ok, basic.stderr)
check("basic stdout", basic.stdout == "sandbox\n")
check("basic exit code", basic.returncode == 0)
check("basic not killed", not basic.killed)

# No new privileges.
let privileges = run(shell("grep NoNewPrivs /proc/self/status"),
                     allowNetwork = true, timeout = 5)
check("no_new_privs is 1", privileges.stdout.contains("NoNewPrivs:\t1"),
      privileges.stdout & privileges.stderr)

# Limits are visible inside the child and match the requested values.
# RLIMIT_NPROC is per real UID: the configured 50 is headroom this run may
# add on top of the UID's current tasks, not an absolute task count.
# Read from /proc: `ulimit -u` is not in every /bin/sh (Debian's has none).
proc readLimits(): auto =
  run(shell("cat /proc/self/limits"),
      allowNetwork = true, timeout = 5,
      limits = SandboxLimits(cpuSeconds: 7, memoryMb: 64, fileSizeMb: 2,
                             processes: 50, openFiles: 40, coreSizeMb: 0))
var limited = readLimits()

proc softLimit(name: string): string =
  for line in limited.stdout.splitLines():
    if line.startsWith(name): return line[name.len .. ^1].splitWhitespace()[0]

check("cpu limit applied", softLimit("Max cpu time") == "7", limited.stdout)
check("memory limit applied", softLimit("Max address space") == $(64 * 1024 * 1024),
      limited.stdout)
check("open-file limit applied", softLimit("Max open files") == "40", limited.stdout)
check("file-size limit applied", softLimit("Max file size") == $(2 * 1024 * 1024),
      limited.stdout)
check("core limit applied", softLimit("Max core file size") == "0", limited.stdout)
# Other programs start and stop meanwhile, on a busy computer dozens of them: so it is
# counted before and after, and once more when the two are far apart. A limit without the
# headroom, or without the ambient tasks, is off by 50 or more every time.
var includesHeadroom = false
var counted = ""
var reportedProcessLimit = -1
for _ in 1 .. 20:
  let before = processLimitFor(50)
  limited = readLimits()
  let after = processLimitFor(50)
  counted = $before & " before, " & $after & " after"
  reportedProcessLimit = -1
  try: reportedProcessLimit = parseInt(softLimit("Max processes"))
  except ValueError: discard
  if abs(before - after) <= 16 and
      reportedProcessLimit >= min(before, after) - 16 and
      reportedProcessLimit <= max(before, after) + 16:
    includesHeadroom = true
    break
check("process limit includes ambient headroom", includesHeadroom,
      limited.stdout & " expected about " & counted)
if ambientTaskCount() > 50:
  check("configured count is headroom over the ambient count",
        reportedProcessLimit > 50, $reportedProcessLimit)

# A forking command must work even when the UID already owns
# more tasks than the configured count. Before the headroom fix this failed
# with EAGAIN on any busy desktop.
# The ambient count is a snapshot, and other programs of this user start tasks
# meanwhile, so a "try again" is tried again. The old fault failed every time.
var forking: SandboxResult
for attempt in 1 .. 8:
  forking = run(shell("for i in 1 2 3 4 5; do /bin/echo run$i; done"),
                allowNetwork = true, timeout = 10,
                limits = SandboxLimits(cpuSeconds: 10, memoryMb: 128,
                                       fileSizeMb: 1, processes: 4,
                                       openFiles: 64, coreSizeMb: 0))
  if forking.ok or "temporarily unavailable" notin forking.stderr:
    break
  sleep(250)
check("forking works with a small configured count", forking.ok,
      $forking.returncode & " " & forking.stderr)
check("all forked children ran",
      forking.stdout.strip().splitLines().len == 5, forking.stdout)

# CPU time is enforced, not just reported.
let cpu = run(shell("while :; do :; done"),
              allowNetwork = true, timeout = 15,
              limits = SandboxLimits(cpuSeconds: 1, memoryMb: 256,
                                     fileSizeMb: 1, processes: 32,
                                     openFiles: 64, coreSizeMb: 0))
check("cpu limit kills the child", not cpu.ok, $cpu.returncode)
check("cpu kill is a signal", cpu.returncode < 0, $cpu.returncode)

# File-size limit is enforced.
let fileSize = run(shell("dd if=/dev/zero of=big.bin bs=1M count=4 2>/dev/null"),
                   allowNetwork = true, timeout = 10,
                   limits = SandboxLimits(cpuSeconds: 10, memoryMb: 128,
                                          fileSizeMb: 1, processes: 32,
                                          openFiles: 64, coreSizeMb: 0))
check("file-size limit kills dd", not fileSize.ok, $fileSize.returncode)

# Timeout kills the whole process group.
let started = epochTime()
let timed = run(shell("sleep 30 & sleep 30"), allowNetwork = true, timeout = 0.6)
let elapsedMs = int((epochTime() - started) * 1000)
check("timeout is reported", timed.timedOut)
check("timeout is killed", timed.killed)
check("timeout returncode", timed.returncode == -9, $timed.returncode)
check("timeout is prompt", elapsedMs < 5000, $elapsedMs)

# Environment is sanitised, then explicit extras are added.
putEnv("SANDBOX_PARENT_SENTINEL", "must-not-leak")
let isolated = run(shell("echo \"${SANDBOX_PARENT_SENTINEL:-absent}\""),
                   allowNetwork = true, timeout = 5)
delEnv("SANDBOX_PARENT_SENTINEL")
check("parent env does not leak", isolated.stdout.strip() == "absent",
      isolated.stdout)

let extra = run(
  shell("echo \"${__APP_SANDBOX_CFG:-absent}:$SANDBOX_OK\""),
  allowNetwork = true, timeout = 5,
  env = %*{"SANDBOX_OK": "yes", "__APP_SANDBOX_CFG": "must-not-leak"})
check("extra env is added", extra.stdout.strip() == "absent:yes", extra.stdout)

# stdin is closed unless supplied.
let closed = run(shell("read line; echo rc=$?"), allowNetwork = true, timeout = 5)
check("stdin is closed by default", closed.stdout.strip() == "rc=1",
      closed.stdout)

let fed = run(@["/bin/cat"], allowNetwork = true, timeout = 5,
              stdinText = "sandbox", stdinProvided = true)
check("stdin is delivered", fed.stdout == "sandbox")

# Output is capped at one megabyte per stream.
let capDir = tempDir("sandbox-cap")
writeFile(capDir / "big", repeat('x', 2_000_000))
writeFile(capDir / "exact", repeat('y', MaxOutputBytes))
let capped = run(@["/bin/cat", capDir / "big"], cwd = capDir,
                 allowNetwork = true, timeout = 10)
check("stdout is capped", capped.stdout.len ==
      MaxOutputBytes + OutputTruncatedMarker.len, $capped.stdout.len)
check("stdout is marked truncated", capped.stdout.endsWith(OutputTruncatedMarker))

let exact = run(@["/bin/cat", capDir / "exact"], cwd = capDir,
                allowNetwork = true, timeout = 10)
check("exact cap is not marked", exact.stdout.len == MaxOutputBytes and
      not exact.stdout.endsWith(OutputTruncatedMarker), $exact.stdout.len)
removeDir(capDir)

# Missing command and empty command are clean errors.
let missing = run(@["definitely-not-a-real-command-sandbox"], allowNetwork = true,
                  timeout = 5)
check("missing command exit", missing.returncode == 127, $missing.returncode)
check("missing command message",
      missing.stderr.contains("sandbox: command not found"),
      missing.stderr)

let empty = run(@[], allowNetwork = true)
check("empty command exit", empty.returncode == 2, $empty.returncode)
check("empty command error", empty.error == "empty command")

# Network is denied by default; the host either isolates us or fails closed.
let denied = run(shell("echo reachable"), timeout = 5)
check("network deny is closed or isolated",
      denied.returncode in [0, ExitNetnsUnavailable], $denied.returncode)
if denied.returncode == ExitNetnsUnavailable:
  check("network deny explains itself",
        denied.stderr.contains("network isolation unavailable"), denied.stderr)

# Explicit cwd is honoured.
let working = tempDir("sandbox-cwd")
let pwd = run(shell("pwd -P"), cwd = working, allowNetwork = true, timeout = 5)
check("cwd is honoured", pwd.stdout.strip() == expandFilename(working),
      pwd.stdout & " != " & expandFilename(working))
removeDir(working)

# The sandbox removes its own run directory.
let base = tempBase()
let before = runDirs(base)
discard run(@["/bin/echo", "cleanup"], allowNetwork = true, timeout = 5)
let after = runDirs(base)
check("run directory is removed", after == before, $after)

quit(finish())
