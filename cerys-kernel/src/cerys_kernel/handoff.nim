## Receipted execution (ADR-0009): one human approval buys one sandboxed run.
##
## This is the kernel half of the Phase 4 vertical slice. The caller names the
## exact argv; the kernel derives the resource, checks a consumed-once approval
## receipt for it, then runs the command through the sandbox and audits the outcome.

import std/[algorithm, json, strutils]

import cerys_contracts

import ./approvals, ./policy, ./sandbox, ./sodium, ./timefmt
import ./egress

type
  HandoffError* = object of CatchableError

const
  MaxArgs = 256
  MaxArgBytes = 64 * 1024
  MaxTimeout = 3600.0
  MaxEgressEntries = 64
  MaxScopeBytes = 512

proc validateCommand(command: seq[string]) =
  if command.len == 0:
    raise newException(HandoffError, "command must be a non-empty array")
  if command.len > MaxArgs:
    raise newException(HandoffError, "command has too many arguments")
  if command[0].len == 0:
    raise newException(HandoffError, "the program name must not be empty")
  var total = 0
  for arg in command:
    total += arg.len
    if '\0' in arg:
      raise newException(HandoffError, "arguments must not contain NUL")
  if total > MaxArgBytes:
    raise newException(HandoffError, "command arguments are too large")

type
  ReceiptedRun* = ref object
    ## An approved command on its way. `step` moves it along.
    process: SandboxProcess
    conclude: proc(sandboxed: SandboxResult): JsonNode

  Started* = object
    ## Either the answer (refused before anything ran) or the run.
    answer*: JsonNode
    run*: ReceiptedRun

proc step*(run: ReceiptedRun, waitMs = 0): JsonNode =
  ## The final answer once the command has ended, else nil.
  if run.process.pump(waitMs): run.conclude(run.process.finished) else: nil

proc abort*(run: ReceiptedRun): JsonNode {.discardable.} =
  run.process.abort()
  run.conclude(run.process.finished)

proc wait(started: Started): JsonNode =
  if started.run == nil: return started.answer
  while result == nil: result = started.run.step(50)

proc boundedLimits*(limits: SandboxLimits): SandboxLimits =
  ## What a caller may ask of an approved run. `0` ("no limit" inside the sandbox) is
  ## the most there is here: a caller can't switch a limit off.
  proc within(value, most: int): int =
    if value <= 0: most else: min(value, most)
  SandboxLimits(cpuSeconds: within(limits.cpuSeconds, 3600),
                memoryMb: within(limits.memoryMb, 16_384),
                fileSizeMb: within(limits.fileSizeMb, 4096),
                processes: within(limits.processes, 1024),
                openFiles: within(limits.openFiles, 4096),
                coreSizeMb: 0)

proc stdinHash*(text: string): string = "sha256:" & sha256Hex(text)

proc validCwd*(cwd: string) =
  if cwd.len > 0 and (cwd[0] != '/' or '\0' in cwd or cwd.len > 4096):
    raise newException(HandoffError, "cwd must be an absolute path")

proc readsCode(command: seq[string]): bool =
  ## `sh`, `python3 -` or `bash -s`: the input is the program.
  command.len == 1 or "-" in command[1 .. ^1] or "-s" in command[1 .. ^1]

type BoundAct = tuple[resource: string, stdinBound: bool]

proc boundAct(approvals: Approvals, receiptId: string, command: seq[string],
              stdinText: string, stdinProvided: bool,
              resourceFor: proc(stdinHash: string): string): BoundAct =
  ## Which act the receipt has to be for. An input the human was shown is part of
  ## the act. One that was never declared may still be sent, and the record says
  ## so, except to a command that would run it.
  let plain = resourceFor("")
  if not stdinProvided: return (plain, true)
  let strict = resourceFor(stdinHash(stdinText))
  if readsCode(command) or approvals.boundResource(receiptId) != plain: (strict, true)
  else: (plain, false)

proc auditedCommand(command: seq[string], env: JsonNode): JsonNode =
  ## A command as the audit trail may know it (ADR-0028): the program and counts.
  ## The arguments and the environment can hold names and keys; the resource hash
  ## says which ones they were.
  let environment = if env != nil and env.kind == JObject: env.len else: 0
  %*{"program": command[0].rsplit('/', maxsplit = 1)[^1],
     "arguments": command.len - 1, "environment": environment}

proc beginReceipted*(approvals: Approvals, receiptId, task: string,
                     command: seq[string], subject = "",
                     capability = newJNull(), timeout = 60.0, cwd = "",
                     env = newJObject(), stdinText = "",
                     stdinProvided = false,
                     limits = defaultLimits(),
                     allowNetwork = false,
                     private: seq[string] = @[]): Started =
  ## Check the receipt, spend it and start the command. `approvals` owns the
  ## audit log, so every denial and every run lands in the audit trail. The RPC
  ## surface always leaves `allowNetwork` false; it is a parameter only so tests
  ## and operators can exercise a run on a host where `CLONE_NEWNET` is
  ## unavailable.
  validateCommand(command)
  validCwd(cwd)
  let (resource, stdinBound) = approvals.boundAct(
    receiptId, command, stdinText, stdinProvided,
    proc(hash: string): string = execResource(command, env, cwd, hash))
  let actor = if subject.len > 0: subject else: "cerys-kernel"
  let capabilityId =
    if capability != nil and capability.kind == JObject:
      capability{"id"}.getStr("")
    elif capability != nil and capability.kind == JString:
      capability.getStr
    else:
      ""

  var detail = %*{"command": auditedCommand(command, env), "resource": resource,
                  "allow_network": allowNetwork}
  if not stdinBound: detail["stdin_bound"] = %false
  if capabilityId.len > 0:
    detail["capability"] = %capabilityId

  if capabilityId.len > 0:
    if subject.len == 0:
      raise newException(HandoffError, "subject is required with a capability")
    let allowed = approvals.policy.check(capability, subject, "exec", resource)
    if not allowed.allowed:
      approvals.auditOutcome(actor, task, resource, false,
                             %*{"reason": "capability: " & allowed.reason,
                                "detail": detail})
      return Started(answer: %*{"allowed": false,
                                "reason": "capability: " & allowed.reason,
                                "resource": resource})
  elif capability != nil and capability.kind != JNull:
    raise newException(HandoffError, "capability must be a token object or null")

  let outcome = approvals.check(receiptId, task, "exec", resource,
                                capabilityId, actor)
  if not outcome.allowed:
    approvals.auditOutcome(actor, task, resource, false,
                           %*{"reason": outcome.reason, "detail": detail})
    return Started(answer: %*{"allowed": false, "reason": outcome.reason,
                              "resource": resource, "receipt": receiptId})

  let process = sandbox.start(
    command = command,
    timeout = min(max(timeout, 0.1), MaxTimeout),
    cwd = cwd,
    env = env,
    limits = limits,
    allowNetwork = allowNetwork,
    stdinText = stdinText,
    stdinProvided = stdinProvided,
    private = private)

  Started(run: ReceiptedRun(process: process,
    conclude: proc(sandboxed: SandboxResult): JsonNode =
      var runDetail = detail
      runDetail["returncode"] = %sandboxed.returncode
      runDetail["duration_ms"] = %sandboxed.durationMs
      runDetail["timed_out"] = %sandboxed.timedOut
      runDetail["receipt"] = %receiptId
      approvals.auditOutcome(actor, task, resource, sandboxed.ok(), runDetail)
      %*{"allowed": true, "resource": resource, "receipt": receiptId,
         "stdin_bound": stdinBound, "result": sandboxed.resultToJson()}))

proc runReceipted*(approvals: Approvals, receiptId, task: string,
                   command: seq[string], subject = "",
                   capability = newJNull(), timeout = 60.0, cwd = "",
                   env = newJObject(), stdinText = "",
                   stdinProvided = false,
                   limits = defaultLimits(),
                   allowNetwork = false): JsonNode =
  ## `beginReceipted`, waiting for the end.
  wait(beginReceipted(approvals, receiptId, task, command, subject, capability,
                      timeout, cwd, env, stdinText, stdinProvided, limits,
                      allowNetwork))

# --------------------------------------------------------------------------
# Scoped network execution (ADR-0013)
# --------------------------------------------------------------------------

proc validHost(host: string): bool =
  ## A lowercase DNS label list or a dotted-quad literal. No wildcards.
  if host.len == 0 or host.len > 253:
    return false
  for label in host.split('.'):
    if label.len == 0 or label.len > 63:
      return false
    if label[0] == '-' or label[^1] == '-':
      return false
    for character in label:
      if character notin {'a'..'z', '0'..'9', '-'}:
        return false
  true

proc normalizeEgress*(entry: string): string =
  ## Canonical `host:port`: lowercase host, decimal port, no leading zero.
  ## Wildcards, brackets, paths and userinfo are rejected (no wildcard egress).
  if entry.len == 0 or entry.len > 320:
    raise newException(HandoffError, "egress must be a host:port string")
  for character in entry:
    if character in {'*', '[', ']', '/', '@', ' ', '\t', '\0'}:
      raise newException(HandoffError, "egress must be a host:port string")
  let splitAt = entry.rfind(':')
  if splitAt <= 0:
    raise newException(HandoffError, "egress must be a host:port string")
  let host = entry[0 ..< splitAt].toLowerAscii()
  let portText = entry[splitAt + 1 .. ^1]
  if portText.len == 0 or portText.len > 5:
    raise newException(HandoffError, "egress port is invalid")
  for character in portText:
    if character notin {'0'..'9'}:
      raise newException(HandoffError, "egress port is invalid")
  if portText.len > 1 and portText[0] == '0':
    raise newException(HandoffError, "egress port must not have leading zeros")
  let port = parseInt(portText)
  if port < 1 or port > 65535:
    raise newException(HandoffError, "egress port is out of range")
  if not validHost(host):
    raise newException(HandoffError, "egress host is invalid")
  host & ":" & $port

proc validateEgress*(egress: seq[string]) =
  if egress.len == 0:
    raise newException(HandoffError, "egress must declare at least one endpoint")
  if egress.len > MaxEgressEntries:
    raise newException(HandoffError, "egress has too many endpoints")
  var seen: seq[string]
  for entry in egress:
    let normalized = normalizeEgress(entry)
    if normalized in seen:
      raise newException(HandoffError, "egress must not repeat an endpoint")
    seen.add normalized

proc validateRate*(rate: string): string =
  ## `N/s`, `N/min` or `N/hour` with N >= 1; the empty string is invalid.
  if rate.len == 0:
    return "rate must look like 10/min"
  let parts = rate.split('/')
  if parts.len != 2 or parts[0].len == 0 or parts[0].len > 9:
    return "rate must look like 10/min"
  if parts[0][0] == '0':
    return "rate must look like 10/min"
  for character in parts[0]:
    if character notin {'0'..'9'}:
      return "rate must look like 10/min"
  if parts[1] notin ["s", "min", "hour"]:
    return "rate must look like 10/min"
  ""

proc validateScope*(scope: JsonNode): string =
  ## `{kind, value, include_subdomains?}` only: no unknown fields, no wildcard.
  if scope == nil or scope.kind != JObject:
    return "scope must be an object"
  for key, _ in scope:
    if key notin ["kind", "value", "include_subdomains"]:
      return "scope has an unknown field"
  if not scope.hasKey("kind") or scope["kind"].kind != JString:
    return "scope.kind must be a string"
  let kind = scope["kind"].getStr
  if kind.len == 0 or kind.len > 32:
    return "scope.kind is invalid"
  for character in kind:
    if character notin {'a'..'z', '0'..'9', '_', '-'}:
      return "scope.kind is invalid"
  if not scope.hasKey("value") or scope["value"].kind != JString:
    return "scope.value must be a string"
  let value = scope["value"].getStr
  if value.len == 0 or value.len > MaxScopeBytes:
    return "scope.value is invalid"
  for character in value:
    if ord(character) < 32 or ord(character) == 127 or character == '*':
      return "scope.value is invalid"
  if scope.hasKey("include_subdomains") and
      scope["include_subdomains"].kind != JBool:
    return "scope.include_subdomains must be a boolean"
  ""

proc scopeHash*(scope: JsonNode): string =
  ## The only scope representation the audit and bus may carry.
  "sha256:" & sha256Hex(canonicalJson(scope))

proc netResource*(command: seq[string], env: JsonNode, egress: seq[string],
                  rate: string, scope: JsonNode, cwd = "", stdinHash = ""): string =
  ## The resource a `net.outbound` receipt binds: canonical SHA-256 over the
  ## exact argv, extra environment, sorted canonical egress, rate and scope.
  ## Retargeting the command, adding a host, widening the scope or loosening
  ## the rate changes this hash, so the receipt no longer matches.
  let environment = if env != nil and env.kind == JObject: env else: newJObject()
  var endpoints: seq[string]
  for entry in egress:
    endpoints.add(normalizeEgress(entry))
  endpoints.sort()
  "net:sha256:" & sha256Hex(canonicalJson(boundInput(%*{
    "command": command,
    "env": environment,
    "egress": endpoints,
    "rate": rate,
    "scope": scope}, cwd, stdinHash)))

proc beginReceiptedNet*(approvals: Approvals, receiptId, task: string,
                        command: seq[string], egress: seq[string], rate: string,
                        scope: JsonNode, capability: seq[JsonNode],
                        subject: string, timeout = 60.0, cwd = "",
                        env = newJObject(), stdinText = "",
                        stdinProvided = false,
                        limits = defaultLimits(),
                        ledgerDir = "",
                        private: seq[string] = @[]): Started =
  ## The only path that opens egress. Refusal-first: the receipt and every
  ## standing token are proved before the sandbox is asked for `allowNetwork = true`.
  ## A refusal never consumes the receipt or a token use, and every policy
  ## refusal is audited with hashes only (no raw host, target or argv).
  validateCommand(command)
  if subject.len == 0:
    raise newException(HandoffError, "subject is required for network execution")
  if not validActor(subject):
    raise newException(HandoffError, "subject is not a valid actor")
  validateEgress(egress)
  let rateProblem = validateRate(rate)
  if rateProblem.len > 0:
    raise newException(HandoffError, rateProblem)
  let scopeProblem = validateScope(scope)
  if scopeProblem.len > 0:
    raise newException(HandoffError, scopeProblem)

  validCwd(cwd)
  let (resource, stdinBound) = approvals.boundAct(
    receiptId, command, stdinText, stdinProvided,
    proc(hash: string): string =
      netResource(command, env, egress, rate, scope, cwd, hash))
  let actor = subject
  var detail = %*{"receipt": receiptId, "scope_hash": scopeHash(scope),
                  "net_resource": resource}
  var tokenIds = newJArray()
  for token in capability:
    if token != nil and token.kind == JObject:
      tokenIds.add(%token{"id"}.getStr(""))
  detail["tokens"] = tokenIds
  if not stdinBound: detail["stdin_bound"] = %false

  proc refuse(reason: string): Started =
    var record = detail
    record["reason"] = %reason
    approvals.auditOutcome(actor, task, resource, false, record,
                           action = "task.run_net")
    Started(answer: %*{"allowed": false, "reason": reason, "resource": resource,
                       "receipt": receiptId})

  # 1-2. A valid, unspent, human-signed net.outbound receipt for exactly this
  # command, environment, endpoint set, rate and scope.
  let approved = approvals.inspect(receiptId, task, "net.outbound", resource,
                                   "", actor)
  if not approved.allowed:
    return refuse(approved.reason)

  # 3. Exactly one valid token per declared endpoint. Wildcards, overlaps,
  # duplicates, surplus tokens and uncovered endpoints all fail closed.
  var endpoints = newSeq[string](egress.len)
  var holders = newSeq[JsonNode](egress.len)
  for index, entry in egress:
    endpoints[index] = normalizeEgress(entry)
  for token in capability:
    if token == nil or token.kind != JObject:
      return refuse("capability must be a token object")
    let tokenResource =
      if token.hasKey("resource") and token["resource"].kind == JString:
        token["resource"].getStr
      else:
        ""
    if '*' in tokenResource:
      return refuse("capability token must not use a wildcard resource")
    try:
      discard normalizeEgress(tokenResource)
    except HandoffError:
      return refuse("capability token has an invalid resource")
    var slot = -1
    for index, endpoint in endpoints:
      if endpoint == tokenResource:
        slot = index
        break
    if slot < 0:
      return refuse("capability token is for an undeclared endpoint")
    if holders[slot] != nil:
      return refuse("duplicate capability token for an endpoint")
    let usable = approvals.policy.inspect(token, subject, "net.outbound",
                                          endpoints[slot])
    if not usable.allowed:
      return refuse("capability: " & usable.reason)
    holders[slot] = token
  for token in holders:
    if token == nil:
      return refuse("egress endpoint is not covered by a capability token")

  # 4. Spend the receipt, then each token. The daemon is single-threaded, so no
  # other request can intervene between the proofs above and these spends.
  let consumed = approvals.check(receiptId, task, "net.outbound", resource,
                                 "", actor)
  if not consumed.allowed:
    return refuse(consumed.reason)
  for token in holders:
    let used = approvals.policy.consumeUse(token, nowSeconds())
    if not used.allowed:
      return refuse("capability: " & used.reason)

  let process = sandbox.start(
    command = command,
    timeout = min(max(timeout, 0.1), MaxTimeout),
    cwd = cwd,
    env = env,
    limits = limits,
    allowNetwork = true,
    stdinText = stdinText,
    stdinProvided = stdinProvided,
    private = private)

  Started(run: ReceiptedRun(process: process,
    conclude: proc(sandboxed: SandboxResult): JsonNode =
      var runDetail = detail
      runDetail["returncode"] = %sandboxed.returncode
      runDetail["duration_ms"] = %sandboxed.durationMs
      runDetail["timed_out"] = %sandboxed.timedOut

      # ADR-0029: one row per declared endpoint, after the attempt. The kernel
      # cannot know the presenter's byte count or finer class, so it records 0
      # bytes and the conservative `private` class. A refusal above wrote no row.
      var ledgerError = ""
      if ledgerDir.len > 0:
        let outcome =
          if sandboxed.timedOut: "timeout"
          elif sandboxed.ok(): "ok"
          else: "error"
        for endpoint in endpoints:
          try:
            discard recordEgress(ledgerDir, endpoint, "kernel.task.run_net",
                                 "private", 0, task, receiptId, outcome, actor,
                                 approvals.stateKeyPath, approvals.keyfilePath)
          except EgressError as exc:
            ledgerError = exc.msg
            break
      runDetail["egress_ledger"] =
        if ledgerError.len == 0: %"ok"
        else: %"error"
      if ledgerError.len > 0:
        # The audit carries a status, not a filesystem path or the raw error.
        runDetail["egress_ledger_error"] = %"write failed"
      approvals.auditOutcome(actor, task, resource, sandboxed.ok(), runDetail,
                             action = "task.run_net")

      %*{"allowed": true, "resource": resource, "receipt": receiptId,
         "stdin_bound": stdinBound, "result": sandboxed.resultToJson()}))

proc runReceiptedNet*(approvals: Approvals, receiptId, task: string,
                      command: seq[string], egress: seq[string], rate: string,
                      scope: JsonNode, capability: seq[JsonNode],
                      subject: string, timeout = 60.0, cwd = "",
                      env = newJObject(), stdinText = "",
                      stdinProvided = false,
                      limits = defaultLimits(),
                      ledgerDir = ""): JsonNode =
  ## `beginReceiptedNet`, waiting for the end.
  wait(beginReceiptedNet(approvals, receiptId, task, command, egress, rate,
                         scope, capability, subject, timeout, cwd, env,
                         stdinText, stdinProvided, limits, ledgerDir))
