## The sandbox: contained execution for untrusted app/plugin commands.
##
## One command per child process, denied network by default. Resource limits,
## `PR_SET_NO_NEW_PRIVS`, a private session/process group, sanitised environment
## and bounded output are applied before `exec`. Setup failures exit `125`; a
## missing network namespace exits `126`; a missing command exits `127`.

import std/[json, os, posix, strutils, tempfiles, times]

import ./confine, ./linux, ./seccomp

proc closeRange(first, last: cuint, flags: cint): cint {.importc: "close_range", header: "<unistd.h>".}

const
  MaxOutputBytes* = 1_000_000
  OutputTruncatedMarker* = "\n... (sandbox output truncated)\n"

  ExitSetupFailed* = 125
  ExitNetnsUnavailable* = 126
  ExitCommandNotFound* = 127

  StaleTempSeconds* = 86_400
  TempPrefix* = "cerys-sandbox-"
  RunPrefix* = "run-"

type
  SandboxError* = object of CatchableError

  SandboxLimits* = object
    cpuSeconds*: int
    memoryMb*: int
    fileSizeMb*: int
    processes*: int
    openFiles*: int
    coreSizeMb*: int

  SandboxResult* = object
    command*: seq[string]
    returncode*: int
    stdout*: string
    stderr*: string
    timedOut*: bool
    killed*: bool
    durationMs*: int
    error*: string
    limits*: SandboxLimits
    filesConfined*, signalsConfined*: bool   ## what this kernel's Landlock can do

  SandboxProcess* = ref object
    ## One run in progress. `pump` moves it along; `finished` holds the result.
    pid: Pid
    outFd, errFd, inFd: cint        ## our ends of the pipes, -1 when closed
    runDir: string
    started, deadline: float
    timedOut, killed, reaped, done: bool
    status: cint
    stdinText: string
    stdinOffset: int
    totalOut, totalErr: int
    output, errors: string
    finished*: SandboxResult

proc defaultLimits*(): SandboxLimits =
  SandboxLimits(cpuSeconds: 60, memoryMb: 512, fileSizeMb: 16,
                processes: 64, openFiles: 128, coreSizeMb: 0)

proc ok*(sandboxed: SandboxResult): bool =
  sandboxed.returncode == 0 and not sandboxed.timedOut and sandboxed.error.len == 0

proc limitsToJson*(limits: SandboxLimits): JsonNode =
  %*{
    "cpu_seconds": limits.cpuSeconds,
    "memory_mb": limits.memoryMb,
    "file_size_mb": limits.fileSizeMb,
    "processes": limits.processes,
    "open_files": limits.openFiles,
    "core_size_mb": limits.coreSizeMb
  }

proc resultToJson*(sandboxed: SandboxResult): JsonNode =
  %*{
    "command": sandboxed.command,
    "returncode": sandboxed.returncode,
    "stdout": sandboxed.stdout,
    "stderr": sandboxed.stderr,
    "timed_out": sandboxed.timedOut,
    "killed": sandboxed.killed,
    "duration_ms": sandboxed.durationMs,
    "error": sandboxed.error,
    "limits": limitsToJson(sandboxed.limits),
    "confined": {"files": sandboxed.filesConfined,
                 "signals": sandboxed.signalsConfined, "sockets": true},
    "ok": sandboxed.ok()
  }

const LimitCeilings* = SandboxLimits(cpuSeconds: 3600, memoryMb: 1_048_576,
  fileSizeMb: 1_048_576, processes: 100_000, openFiles: 1_048_576, coreSizeMb: 1024)

proc limitsFromJson*(node: JsonNode, base = defaultLimits()): SandboxLimits =
  ## Read a `limits` object, keeping `base` for absent, negative or non-numeric
  ## fields. Anything above the ceiling is the ceiling, so no value can overflow.
  result = base
  if node == nil or node.kind != JObject:
    return
  template take(field: string, target: untyped, ceiling: int) =
    if node.hasKey(field):
      let value = node[field]
      if value.kind == JInt and value.getBiggestInt >= 0:
        target = int(min(value.getBiggestInt, BiggestInt(ceiling)))
      elif value.kind == JFloat and value.getFloat >= 0:
        target = int(min(value.getFloat, float(ceiling)))
  take("cpu_seconds", result.cpuSeconds, LimitCeilings.cpuSeconds)
  take("memory_mb", result.memoryMb, LimitCeilings.memoryMb)
  take("file_size_mb", result.fileSizeMb, LimitCeilings.fileSizeMb)
  take("processes", result.processes, LimitCeilings.processes)
  take("open_files", result.openFiles, LimitCeilings.openFiles)
  take("core_size_mb", result.coreSizeMb, LimitCeilings.coreSizeMb)

# --------------------------------------------------------------------------
# Private temp area
# --------------------------------------------------------------------------

proc tempBase*(): string =
  ## `<tmp>/cerys-sandbox-<uid>`, owner-only and verified on every use.
  result = getTempDir() / (TempPrefix & $int(getuid()))
  if symlinkExists(result):
    raise newException(SandboxError, "refusing symlinked temp base: " & result)
  if not dirExists(result):
    createDir(result)
  var info: Stat
  if stat(result.cstring, info) != 0:
    raise newException(SandboxError, "cannot stat temp base: " & result)
  if info.st_uid != getuid():
    raise newException(SandboxError, "temp base is not owned by this user: " & result)
  setFilePermissions(result, {fpUserRead, fpUserWrite, fpUserExec})

var sweptStale = false

proc sweepStale*(base: string, now = epochTime()) =
  ## Remove run directories older than a day. Called once per process.
  if sweptStale:
    return
  sweptStale = true
  for kind, path in walkDir(base):
    if kind != pcDir or not extractFilename(path).startsWith(RunPrefix):
      continue
    try:
      var info: Stat
      if stat(path.cstring, info) == 0 and info.st_uid == getuid() and
          now - float(info.st_mtime.int) > float(StaleTempSeconds):
        removeDir(path)
    except OSError:
      discard

# --------------------------------------------------------------------------
# Process count
# --------------------------------------------------------------------------

proc ambientTaskCount*(): int =
  ## Tasks (processes and threads) owned by this real UID.
  ##
  ## `RLIMIT_NPROC` is checked against this number by the kernel, per real UID,
  ## not per sandbox. It is a snapshot: the count moves while the machine works,
  ## and entries that vanish or cannot be read are skipped.
  let uid = int(getuid())
  for kind, entry in walkDir("/proc", checkDir = true):
    if kind != pcDir:
      continue
    let name = extractFilename(entry)
    if name.len == 0:
      continue
    var numeric = true
    for character in name:
      if character notin {'0'..'9'}:
        numeric = false
        break
    if not numeric:
      continue
    try:
      var realUid = -1
      var threads = 1
      for line in lines(entry / "status"):
        if line.startsWith("Uid:"):
          let fields = line.splitWhitespace()
          if fields.len >= 2:
            realUid = parseInt(fields[1])
        elif line.startsWith("Threads:"):
          let fields = line.splitWhitespace()
          if fields.len >= 2:
            threads = parseInt(fields[1])
      if realUid == uid:
        result += threads
    except CatchableError:
      discard

proc processLimitFor*(configured: int): int =
  ## Effective `RLIMIT_NPROC` for a run that asked for `configured` processes.
  ##
  ## The configured value is headroom the run may add on top of what the UID
  ## already uses. `0` means "do not set the limit".
  ##
  ## Clamped to the inherited hard limit: an unprivileged process cannot raise
  ## it, and asking to would make the child fail setup with `125`.
  if configured <= 0:
    return 0
  result = ambientTaskCount() + min(configured, LimitCeilings.processes)
  var inherited: RLimit
  if getrlimit(RLIMIT_NPROC, inherited) == 0 and
      inherited.rlim_max > 0 and result > inherited.rlim_max:
    result = inherited.rlim_max

# --------------------------------------------------------------------------
# Child side
# --------------------------------------------------------------------------

proc childWrite(message: string) =
  var copy = message
  if copy.len > 0:
    discard posix.write(2, addr copy[0], copy.len)

proc childExit(code: int) {.noreturn.} =
  exitnow(cint(code))

proc setLimit(resource: cint; soft, hard: int; name: string) =
  var value = RLimit(rlim_cur: soft, rlim_max: hard)
  if setrlimit(resource, value) != 0:
    childWrite("sandbox: rlimit " & name & " failed: [Errno " & $errno & "]\n")
    childExit(ExitSetupFailed)

proc resolveExecutable(name, pathValue: string): string =
  if '/' in name:
    if access(name.cstring, X_OK) == 0:
      return name
    return ""
  for entry in pathValue.split(':'):
    let directory = if entry.len == 0: "." else: entry
    let candidate = directory / name
    if access(candidate.cstring, X_OK) == 0:
      return candidate

proc writeTextFile(path, text: string): bool =
  let fd = posix.open(path.cstring, O_WRONLY)
  if fd < 0:
    return false
  let written = write(fd, text.cstring, text.len)
  discard close(fd)
  written == text.len

proc enterNetworkNamespace(): tuple[ok: bool, detail: string] =
  ## A bare `CLONE_NEWNET` needs CAP_SYS_ADMIN. Many distributions now deny it
  ## to unprivileged processes but allow unprivileged user namespaces. Retry
  ## through a user namespace (the same sequence as `unshare -Urn`): map the
  ## caller to uid 0 inside, then create the network namespace. The child is
  ## still bound by the mandatory seccomp baseline, which denies `unshare`
  ## after this point.
  if unshare(CLONE_NEWNET) == 0:
    return (true, "")
  let directErr = errno
  # Capture the host identity *before* creating the user namespace: afterwards
  # the process is unmapped (65534) until uid_map is written.
  let uid = geteuid()
  let gid = getegid()
  if unshare(CLONE_NEWUSER) != 0:
    return (false, "unshare(CLONE_NEWNET) failed: [Errno " & $directErr &
                   "] and unshare(CLONE_NEWUSER) failed: [Errno " & $errno & "]")

  discard writeTextFile("/proc/self/setgroups", "deny")
  if not writeTextFile("/proc/self/uid_map", "0 " & $uid & " 1\n"):
    return (false, "cannot write uid_map: [Errno " & $errno & "]")
  if not writeTextFile("/proc/self/gid_map", "0 " & $gid & " 1\n"):
    return (false, "cannot write gid_map: [Errno " & $errno & "]")
  if posix.setgid(0) != 0:
    return (false, "cannot setgid inside the user namespace: [Errno " & $errno & "]")
  if posix.setuid(0) != 0:
    return (false, "cannot setuid inside the user namespace: [Errno " & $errno & "]")
  if unshare(CLONE_NEWNET) != 0:
    return (false, "unshare(CLONE_NEWNET) in a user namespace failed: [Errno " &
                   $errno & "]")
  (true, "")

proc childSetup(command: seq[string]; envPairs: seq[(string, string)];
                limits: SandboxLimits; allowNetwork, allowUnconfinedFiles: bool;
                stdinFd, stdoutFd, stderrFd: cint; hasStdin: bool;
                workdir, rules: string) {.noreturn.} =
  discard setsid()
  posix.signal(SIGPIPE, SIG_DFL)

  if hasStdin:
    discard dup2(stdinFd, 0)
  else:
    let devnull = posix.open("/dev/null", O_RDONLY)
    if devnull >= 0:
      discard dup2(devnull, 0)
      if devnull > 2:
        discard close(devnull)
  discard dup2(stdoutFd, 1)
  discard dup2(stderrFd, 2)

  # No inherited descriptors beyond the three standard streams.
  if closeRange(3'u32, high(cuint), 0) != 0:
    for fd in 3 .. 4095:
      discard close(cint(fd))

  setLimit(RLIMIT_CPU, limits.cpuSeconds, limits.cpuSeconds + 1, "cpu")
  if limits.memoryMb > 0:
    let bytes = limits.memoryMb * 1024 * 1024
    setLimit(RLIMIT_AS, bytes, bytes, "address-space")
  if limits.fileSizeMb > 0:
    let bytes = limits.fileSizeMb * 1024 * 1024
    setLimit(RLIMIT_FSIZE, bytes, bytes, "file-size")
  if limits.processes > 0:
    setLimit(RLIMIT_NPROC, limits.processes, limits.processes, "processes")
  if limits.openFiles > 0:
    setLimit(posix.RLIMIT_NOFILE, limits.openFiles, limits.openFiles,
             "open-files")
  let coreBytes = limits.coreSizeMb * 1024 * 1024
  setLimit(RLIMIT_CORE, coreBytes, coreBytes, "core-size")

  if prctl(PR_SET_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
    childWrite("sandbox: no_new_privs failed: [Errno " & $errno &
               "] prctl(PR_SET_NO_NEW_PRIVS)\n")
    childExit(ExitSetupFailed)

  if not allowNetwork:
    let network = enterNetworkNamespace()
    if not network.ok:
      childWrite("sandbox: network isolation unavailable: " & network.detail & "\n")
      childExit(ExitNetnsUnavailable)

  # Files, signals and abstract sockets. Fail closed: a kernel without
  # Landlock refuses the run unless the caller explicitly opted out; a kernel that
  # fails to apply it exits 125.
  let abi = landlockAbi()
  if abi < 1 and not allowUnconfinedFiles:
    childWrite("sandbox: file confinement unavailable: this kernel has no Landlock (use an explicit opt-out for an unsandboxed run)\n")
    childExit(ExitSetupFailed)
  if abi >= 1 and applyLandlock(rules.cstring) != 0:
    childWrite("sandbox: file confinement failed: [Errno " & $errno & "] landlock\n")
    childExit(ExitSetupFailed)

  # Mandatory seccomp baseline. Must follow unshare: the filter
  # denies it. Fail closed — never continue unfiltered. Landlock ABI < 6 cannot
  # scope signals, so the baseline denies kill/tgkill/pidfd_send_signal there.
  if installBaseline(denySignals = abi < 6) != 0:
    childWrite("sandbox: seccomp baseline unavailable: [Errno " & $errno &
               "] prctl(PR_SET_SECCOMP)\n")
    childExit(ExitSetupFailed)

  discard umask(Mode(0o077))

  if chdir(workdir.cstring) != 0:
    childWrite("sandbox: chdir failed: [Errno " & $errno & "] " & workdir & "\n")
    childExit(ExitSetupFailed)

  var pathValue = ""
  for pair in envPairs:
    if pair[0] == "PATH":
      pathValue = pair[1]
  let executable = resolveExecutable(command[0], pathValue)
  if executable.len == 0:
    childWrite("sandbox: command not found: " & command[0] & "\n")
    childExit(ExitCommandNotFound)

  var environment = newSeq[string](envPairs.len)
  for index, pair in envPairs:
    environment[index] = pair[0] & "=" & pair[1]
  let argv = allocCStringArray(command)
  let envp = allocCStringArray(environment)
  discard execve(executable.cstring, argv, envp)

  let code = errno
  if code == ENOENT:
    childWrite("sandbox: command not found: " & command[0] & "\n")
    childExit(ExitCommandNotFound)
  childWrite("sandbox: exec failed: [Errno " & $code & "] " & executable & "\n")
  childExit(1)

proc childMain(command: seq[string]; envPairs: seq[(string, string)];
               limits: SandboxLimits; allowNetwork, allowUnconfinedFiles: bool;
               stdinFd, stdoutFd, stderrFd: cint; hasStdin: bool;
               workdir, rules: string) {.noreturn.} =
  ## The child is a copy of the daemon: whatever goes wrong before `exec`, it
  ## must end here and never return into the daemon's own code.
  try:
    childSetup(command, envPairs, limits, allowNetwork, allowUnconfinedFiles,
               stdinFd, stdoutFd, stderrFd, hasStdin, workdir, rules)
  except CatchableError, Defect:
    childExit(ExitSetupFailed)

# --------------------------------------------------------------------------
# Parent side
# --------------------------------------------------------------------------

proc setPair(pairs: var seq[(string, string)], key, value: string) =
  for index in 0 ..< pairs.len:
    if pairs[index][0] == key:
      pairs[index] = (key, value)
      return
  pairs.add((key, value))

proc buildEnv(extra: JsonNode; home: string): seq[(string, string)] =
  template addBuiltin(key, value: string) =
    if value.len > 0:
      result.add((key, value))
  addBuiltin("PATH", getEnv("PATH", "/usr/local/bin:/usr/bin:/bin"))
  addBuiltin("HOME", home)
  addBuiltin("TMPDIR", home / "tmp")
  addBuiltin("LANG", getEnv("LANG", "C.UTF-8"))
  addBuiltin("LC_ALL", getEnv("LC_ALL", ""))
  addBuiltin("PYTHONDONTWRITEBYTECODE", "1")
  addBuiltin("PYTHONUNBUFFERED", "1")
  if extra != nil and extra.kind == JObject:
    for key, value in extra:
      if key.startsWith("__APP_SANDBOX"):
        continue
      var text = ""
      case value.kind
      of JString: text = value.getStr
      of JInt: text = $value.getInt
      of JFloat: text = $value.getFloat
      of JBool: text = (if value.getBool: "true" else: "false")
      of JNull: text = ""
      else: text = $value
      setPair(result, key, text)

proc truncateOutput(data: string, truncated: bool): string =
  if truncated:
    result = data[0 ..< min(data.len, MaxOutputBytes)] & OutputTruncatedMarker
  else:
    result = data

proc setNonBlocking(fd: cint) =
  let flags = fcntl(fd, F_GETFL)
  if flags >= 0:
    discard fcntl(fd, F_SETFL, flags or O_NONBLOCK)

proc closeFd(fd: var cint) =
  if fd >= 0:
    discard close(fd)
    fd = -1

proc start*(command: seq[string];
            timeout = 60.0;
            cwd = "";
            env: JsonNode = nil;
            limits = defaultLimits();
            allowNetwork = false;
            stdinText = "";
            stdinProvided = false;
            private: seq[string] = @[];
            allowUnconfinedFiles = false): SandboxProcess =
  ## Start one command under the sandbox and return at once. `private` names folders to
  ## keep from it besides `confine.PrivateHome`.
  let abi = landlockAbi()
  result = SandboxProcess(outFd: -1, errFd: -1, inFd: -1, stdinText: stdinText)
  result.finished = SandboxResult(command: command, limits: limits,
                                  filesConfined: abi >= 1, signalsConfined: abi >= 6)
  if command.len == 0:
    result.finished.returncode = 2
    result.finished.error = "empty command"
    result.done = true
    return

  # A command that ends without reading its input must not take the caller with
  # it. The child puts this back: an ignored signal survives `exec`.
  posix.signal(SIGPIPE, SIG_IGN)
  let base = tempBase()
  sweepStale(base)
  let runDir = createTempDir(RunPrefix, "", base)
  result.runDir = runDir
  var ready = false
  defer:
    if not ready:
      try: removeDir(runDir)
      except OSError: discard
  setFilePermissions(runDir, {fpUserRead, fpUserWrite, fpUserExec})

  let tmpDir = runDir / "tmp"
  createDir(tmpDir)
  setFilePermissions(tmpDir, {fpUserRead, fpUserWrite, fpUserExec})

  var workdir = runDir / "work"
  if cwd.len > 0:
    workdir = absolutePath(cwd)
  createDir(workdir)

  let envPairs = buildEnv(env, runDir)
  let rules = if abi >= 1: confinementRules(privatePlaces(private), [runDir, workdir])
              else: ""

  # RLIMIT_NPROC is per UID: the configured count is headroom this run may
  # add, not an absolute task count. The result keeps the configured value;
  # only the child sees the adjusted limit.
  var childLimits = limits
  if limits.processes > 0:
    childLimits.processes = processLimitFor(limits.processes)

  var outPipe, errPipe, inPipe: array[0..1, cint]
  if pipe(outPipe) != 0:
    raise newException(SandboxError, "cannot create stdout pipe")
  if pipe(errPipe) != 0:
    discard close(outPipe[0])
    discard close(outPipe[1])
    raise newException(SandboxError, "cannot create stderr pipe")
  if stdinProvided and pipe(inPipe) != 0:
    discard close(outPipe[0])
    discard close(outPipe[1])
    discard close(errPipe[0])
    discard close(errPipe[1])
    raise newException(SandboxError, "cannot create stdin pipe")

  let pid = fork()
  if pid < 0:
    discard close(outPipe[0])
    discard close(outPipe[1])
    discard close(errPipe[0])
    discard close(errPipe[1])
    if stdinProvided:
      discard close(inPipe[0])
      discard close(inPipe[1])
    raise newException(SandboxError, "fork failed")
  if pid == 0:
    childMain(command, envPairs, childLimits, allowNetwork, allowUnconfinedFiles,
              inPipe[0], outPipe[1], errPipe[1], stdinProvided, workdir, rules)

  ready = true
  discard close(outPipe[1])
  discard close(errPipe[1])
  if stdinProvided:
    discard close(inPipe[0])

  setNonBlocking(outPipe[0])
  setNonBlocking(errPipe[0])
  if stdinProvided:
    setNonBlocking(inPipe[1])

  result.pid = pid
  result.outFd = outPipe[0]
  result.errFd = errPipe[0]
  if stdinProvided: result.inFd = inPipe[1]
  result.started = epochTime()
  result.deadline = result.started + max(0.1, timeout)

proc killGroup(p: SandboxProcess) =
  ## Everything the run started. `setsid` and `setpgid` are denied, so nothing
  ## can have left the group.
  discard killpg(p.pid, SIGKILL)

proc reap(p: SandboxProcess) =
  ## Collect the command once it has ended, and end what it left behind. The
  ## group is killed while the command is still a zombie: until it is collected
  ## its number can't belong to anyone else.
  if p.reaped: return
  const PPid = cint(1)
  var info: SigInfo
  info.si_pid = Pid(0)
  if waitid(PPid, Id(p.pid), info, WEXITED or WNOHANG or WNOWAIT) != 0:
    if errno == ECHILD: p.reaped = true
    return
  if info.si_pid != p.pid: return
  p.killGroup()
  while waitpid(p.pid, p.status, 0) < 0 and errno == EINTR: discard
  p.reaped = true

proc finish(p: SandboxProcess) =
  closeFd(p.outFd)
  closeFd(p.errFd)
  closeFd(p.inFd)
  if not p.reaped:
    p.killGroup()
    while waitpid(p.pid, p.status, 0) < 0 and errno == EINTR: discard
    p.reaped = true
  var returncode = -9
  if WIFEXITED(p.status):
    returncode = int(WEXITSTATUS(p.status))
  elif WIFSIGNALED(p.status):
    returncode = -int(WTERMSIG(p.status))
  p.finished.returncode = returncode
  p.finished.stdout = truncateOutput(p.output, p.totalOut > MaxOutputBytes)
  p.finished.stderr = truncateOutput(p.errors, p.totalErr > MaxOutputBytes)
  p.finished.timedOut = p.timedOut
  p.finished.killed = p.killed or returncode in [-int(SIGKILL), -int(SIGSEGV)]
  p.finished.durationMs = int((epochTime() - p.started) * 1000)
  p.done = true
  try:
    removeDir(p.runDir)
  except OSError:
    discard

proc drain(fd: var cint, chunk: var string, total: var int, kept: var string) =
  ## One read from a pipe; closes it at its end.
  let count = read(fd, addr chunk[0], chunk.len)
  if count > 0:
    total += count
    let room = MaxOutputBytes - kept.len
    if room > 0:
      kept.add(chunk[0 ..< min(count, room)])
  elif count == 0 or errno notin [EAGAIN, EINTR]:
    closeFd(fd)

proc pump*(p: SandboxProcess, waitMs = 0): bool =
  ## Move the run along: wait up to `waitMs` for something to do, pass input and
  ## output, watch the clock. True once it has ended and `finished` is filled in.
  const Ready = POLLIN or POLLHUP or POLLERR
  if p.done: return true
  var chunk = newString(8192)
  # A command that never stops writing must not keep the caller here.
  for turn in 0 ..< 64:
    p.reap()
    if p.reaped and p.outFd < 0 and p.errFd < 0:
      p.finish()
      return true
    let now = epochTime()
    if now >= p.deadline:
      if p.timedOut or p.reaped:
        p.finish()
        return true
      p.timedOut = true
      p.killed = true
      p.killGroup()
      p.deadline = now + 2.0

    var fds: array[3, TPollfd]
    var count = 0
    for fd in [p.outFd, p.errFd]:
      if fd >= 0:
        fds[count] = TPollfd(fd: fd, events: POLLIN, revents: 0)
        inc count
    if p.inFd >= 0:
      fds[count] = TPollfd(fd: p.inFd, events: POLLOUT, revents: 0)
      inc count
    let left = max(0, int((p.deadline - now) * 1000))
    let ready = poll(addr fds[0], Tnfds(count),
                     cint(if turn == 0: min(waitMs, left) else: 0))
    if ready <= 0: return false
    for i in 0 ..< count:
      let (fd, events) = (fds[i].fd, fds[i].revents)
      if events == 0: continue
      if fd == p.outFd and (events and Ready) != 0:
        drain(p.outFd, chunk, p.totalOut, p.output)
      elif fd == p.errFd and (events and Ready) != 0:
        drain(p.errFd, chunk, p.totalErr, p.errors)
      elif fd == p.inFd:
        let remaining = p.stdinText.len - p.stdinOffset
        if remaining <= 0:
          closeFd(p.inFd)
        else:
          let written = write(p.inFd, addr p.stdinText[p.stdinOffset], remaining)
          if written > 0: p.stdinOffset += written
          elif written < 0 and errno notin [EAGAIN, EINTR]: closeFd(p.inFd)
  false

proc abort*(p: SandboxProcess) =
  ## End the run now.
  if p.done: return
  p.killed = true
  p.killGroup()
  p.finish()

proc run*(command: seq[string];
          timeout = 60.0;
          cwd = "";
          env: JsonNode = nil;
          limits = defaultLimits();
          allowNetwork = false;
          stdinText = "";
          stdinProvided = false;
          private: seq[string] = @[];
          allowUnconfinedFiles = false): SandboxResult =
  ## Run one command under the sandbox and wait for its result.
  let process = start(command, timeout, cwd, env, limits, allowNetwork,
                      stdinText, stdinProvided, private, allowUnconfinedFiles)
  while not process.pump(50): discard
  process.finished
