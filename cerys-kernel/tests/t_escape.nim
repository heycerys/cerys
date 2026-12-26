## Escape-attempt suite (ADR-0007; BUILD_HANDOFF Phase 3 tail).
##
## Asserts exactly what the sandbox claims and no more:
##
##   * the network namespace is entered (directly or through a user
##     namespace) or the child fails closed with 126;
##   * umask is 077 and created files are owner-only;
##   * HOME and TMPDIR are private, 0700, and gone after the run;
##   * the parent environment does not leak in;
##   * seccomp mode 2 and no-new-privs survive `exec`;
##   * a timeout kill removes grandchildren, not just the direct child.
##
## Mount boundaries are out of scope (ADR-0007): the privileged broker is
## deferred, and the seccomp baseline denies the syscalls that would create
## them. The netns fallback uses an unprivileged user namespace only when the
## ambient policy denies a bare CLONE_NEWNET; `unshare` itself stays denied by
## the filter afterwards.

import std/[os, posix, strutils, times]

import cerys_kernel/sandbox

import ./helpers

proc probeLimits(): SandboxLimits =
  ## `processes = 0` leaves RLIMIT_NPROC alone; the other suites cover the
  ## ambient-headroom semantics (O6).
  SandboxLimits(cpuSeconds: 30, memoryMb: 512, fileSizeMb: 16,
                processes: 0, openFiles: 256, coreSizeMb: 0)

proc shell(script: string): seq[string] =
  @["/bin/sh", "-c", script]

proc alive(pid: int): bool =
  if pid <= 0:
    return false
  if kill(Pid(pid), 0) == 0:
    return true
  errno != ESRCH

# --------------------------------------------------------------------------
# Network namespace: isolated or failed closed, never silently open
# --------------------------------------------------------------------------

let network = run(shell("cat /proc/net/dev | tail -n +3 | cut -d: -f1"), timeout = 10,
                  limits = probeLimits())
if network.returncode == ExitNetnsUnavailable:
  check("netns failure is explicit",
        network.stderr.contains("network isolation unavailable"), network.stderr)
else:
  check("netns child runs", network.ok, network.stderr & network.stdout)
  check("only loopback is visible in the netns",
        network.stdout.strip().splitWhitespace() == @["lo"], network.stdout)
  let routes = run(shell("cat /proc/net/route"), timeout = 10, limits = probeLimits())
  check("no routes leave the netns", routes.ok and routes.stdout.strip().len == 0,
        routes.stdout & routes.stderr)

let reachable = run(shell("echo reachable"), timeout = 10, limits = probeLimits())
check("deny-by-default does not run open",
      reachable.returncode in [0, ExitNetnsUnavailable], $reachable.returncode)

# --------------------------------------------------------------------------
# umask and file modes
# --------------------------------------------------------------------------

let mask = run(shell("umask"), allowNetwork = true, timeout = 10,
               limits = probeLimits())
check("umask is 077", mask.stdout.strip() == "0077", mask.stdout)

let work = tempDir("sandbox-umask")
let written = run(shell("echo secret > f"), cwd = work, allowNetwork = true,
                  timeout = 10, limits = probeLimits())
check("file write succeeds", written.ok, written.stderr)
if fileExists(work / "f"):
  check("created file is owner-only",
        getFilePermissions(work / "f") == {fpUserRead, fpUserWrite},
        $getFilePermissions(work / "f"))
else:
  check("created file exists", false, work)
removeDir(work)

# --------------------------------------------------------------------------
# Private HOME/TMPDIR, removed afterwards
# --------------------------------------------------------------------------

let dirs = run(shell("stat -c '%a %u' \"$HOME\"; " &
                     "stat -c '%a %u' \"$TMPDIR\"; echo \"$HOME\"; " &
                     "echo \"$TMPDIR\""),
               allowNetwork = true, timeout = 10, limits = probeLimits())
let dirLines = dirs.stdout.strip().splitLines()
check("HOME and TMPDIR are reported", dirLines.len == 4, dirs.stdout)
if dirLines.len == 4:
  let uid = $int(getuid())
  check("HOME is 0700 and owned by us",
        dirLines[0] == "700 " & uid, dirLines[0])
  check("TMPDIR is 0700 and owned by us",
        dirLines[1] == "700 " & uid, dirLines[1])
  let home = dirLines[2]
  let tmp = dirLines[3]
  check("HOME is not the parent's HOME",
        home.len > 0 and home != getEnv("HOME"), home)
  check("HOME lives in the sandbox temp base",
        home.startsWith(tempBase() & "/"), home)
  check("HOME is removed after the run", not dirExists(home), home)
  check("TMPDIR is removed after the run", not dirExists(tmp), tmp)

# --------------------------------------------------------------------------
# Environment isolation
# --------------------------------------------------------------------------

putEnv("CERYS_EDIT_SECRET", "leak")
putEnv("CERYS_TOKEN", "leak")
putEnv("SANDBOX_SENTINEL", "leak")
let environment = run(
  shell("echo \"${CERYS_EDIT_SECRET:-none}:${CERYS_TOKEN:-none}:" &
        "${SANDBOX_SENTINEL:-none}:${PATH:+path}\""),
  allowNetwork = true, timeout = 10, limits = probeLimits())
delEnv("CERYS_EDIT_SECRET")
delEnv("CERYS_TOKEN")
delEnv("SANDBOX_SENTINEL")
check("parent environment does not leak",
      environment.stdout.strip() == "none:none:none:path", environment.stdout)

# --------------------------------------------------------------------------
# seccomp and no-new-privs survive exec
# --------------------------------------------------------------------------

let inherited = run(
  shell("grep -E '^(Seccomp|Seccomp_filters|NoNewPrivs)' /proc/self/status"),
  allowNetwork = true, timeout = 10, limits = probeLimits())
check("seccomp mode survives exec", inherited.stdout.contains("Seccomp:\t2"),
      inherited.stdout & inherited.stderr)
check("one filter survives exec",
      inherited.stdout.contains("Seccomp_filters:\t1"),
      inherited.stdout & inherited.stderr)
check("no-new-privs survives exec",
      inherited.stdout.contains("NoNewPrivs:\t1"),
      inherited.stdout & inherited.stderr)

# --------------------------------------------------------------------------
# Group kill reaches a grandchild
# --------------------------------------------------------------------------

let killDir = tempDir("sandbox-group-kill")
let started = epochTime()
let killed = run(
  shell("sh -c 'echo $$ > grandchild.pid; sleep 60' & wait"),
  cwd = killDir, allowNetwork = true, timeout = 2.0, limits = probeLimits())
let elapsed = epochTime() - started
check("timeout is reported", killed.timedOut)
check("timeout returns the kill code", killed.returncode == -9,
      $killed.returncode)
check("timeout is prompt", elapsed < 10.0, $elapsed)

let pidFile = killDir / "grandchild.pid"
check("grandchild recorded its pid", fileExists(pidFile), pidFile)
if fileExists(pidFile):
  let grandchild = parseInt(readFile(pidFile).strip())
  var gone = false
  for _ in 0 ..< 40:
    if not alive(grandchild):
      gone = true
      break
    sleep(50)
  check("grandchild is dead after the group kill", gone, $grandchild)
removeDir(killDir)

quit(finish())
