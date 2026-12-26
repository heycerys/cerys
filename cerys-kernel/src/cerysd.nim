## cerysd — the Cerys kernel daemon.
##
## Owns the bus, audit trail and policy store; speaks NDJSON JSON-RPC 2.0 over a
## Unix socket (0700 dir, 0600 socket).

import std/[json, os, posix, strutils]

import cerys_kernel/[approvals, artifacts, audit, bus, db, handoff, linux, graph, policy, rpc, sandbox, timefmt, ulid]

const
  KernelVersion* = "0.1.0"
  MaxLongPollMs* = 30_000
  MaxRunning = 8               ## approved commands at the same time
  RunPollMs = 20
  # What the kernel itself writes into a request's `detail`. A caller's own values
  # under these names are dropped: a human would take them for the real thing.
  KernelDetail = ["command", "env", "cwd", "stdin", "egress", "rate", "scope",
                  "net_resource"]

var stopRequested = false

type
  PendingRun = ref object of RootObj
    run: ReceiptedRun

  Config = object
    stateDir: string
    socketPath: string
    statusPath: string
    issuers: seq[tuple[human: string, key: string]]
    maxConnections: int

proc defaultStateDir(): string =
  let xdg = getEnv("XDG_STATE_HOME")
  if xdg.len > 0: xdg / "cerys-app"
  else: getHomeDir() / ".local" / "state" / "cerys-app"

proc defaultSocket(stateDir: string): string =
  let runtime = getEnv("XDG_RUNTIME_DIR")
  if runtime.len > 0: runtime / "cerys-app" / "cerysd.sock"
  else: stateDir / "run" / "cerysd.sock"

proc defaultStatus(socketPath: string): string =
  ## One status file per socket, so two daemons in one directory cannot clash.
  socketPath & ".json"

proc parseConfig(): Config =
  result.stateDir = defaultStateDir()
  result.socketPath = ""
  result.statusPath = ""
  result.maxConnections = 0

  var i = 1
  while i <= paramCount():
    let arg = paramStr(i)
    case arg
    of "--state-dir", "--socket", "--status", "--issuer":
      if i == paramCount():
        quit(arg & " needs a value", 2)
      inc i
      let value = paramStr(i)
      case arg
      of "--state-dir": result.stateDir = value
      of "--socket": result.socketPath = value
      of "--status": result.statusPath = value
      else:
        if not value.startsWith("human:") or value.count(':') < 2:
          quit("--issuer expects human:<id>:<hex-public-key>", 2)
        let rest = value[6 .. ^1]
        let splitAt = rest.rfind(':')
        result.issuers.add(("human:" & rest[0 ..< splitAt], rest[splitAt + 1 .. ^1]))
    of "--one-shot":
      result.maxConnections = 1
    of "--version":
      echo "cerysd " & KernelVersion
      quit(0)
    of "--help", "-h":
      echo "usage: cerysd [--state-dir DIR] [--socket PATH] [--status PATH] [--issuer human:ID:HEX] [--one-shot]"
      quit(0)
    else:
      if arg.startsWith("--state-dir="):
        result.stateDir = arg[12 .. ^1]
      elif arg.startsWith("--socket="):
        result.socketPath = arg[9 .. ^1]
      elif arg.startsWith("--status="):
        result.statusPath = arg[9 .. ^1]
      else:
        quit("unknown argument: " & arg, 2)
    inc i

  if result.socketPath.len == 0:
    result.socketPath = defaultSocket(result.stateDir)
  if result.statusPath.len == 0:
    result.statusPath = defaultStatus(result.socketPath)

proc requireString(params: JsonNode, name: string): string =
  if not params.hasKey(name) or params[name].kind != JString:
    raise rpcError(InvalidParams, "missing string parameter: " & name)
  params[name].getStr

proc optionalString(params: JsonNode, name: string, fallback = ""): string =
  if params.hasKey(name) and params[name].kind == JString: params[name].getStr
  else: fallback

proc intParam(params: JsonNode, name: string, fallback: int64): int64 =
  if params.hasKey(name) and params[name].kind == JInt: params[name].getInt
  else: fallback

proc floatParam(params: JsonNode, name: string, fallback: float): float =
  if params.hasKey(name):
    if params[name].kind == JFloat: params[name].getFloat
    elif params[name].kind == JInt: float(params[name].getInt)
    else: fallback
  else:
    fallback

proc boolParam(params: JsonNode, name: string, fallback = false): bool =
  if params.hasKey(name) and params[name].kind == JBool: params[name].getBool
  else: fallback

proc objectParam(params: JsonNode, name: string): JsonNode =
  if params.hasKey(name) and params[name].kind == JObject: params[name]
  else: newJObject()

proc stringArrayParam(params: JsonNode, name: string): seq[string] =
  if not params.hasKey(name) or params[name].kind == JNull:
    return
  if params[name].kind != JArray:
    raise rpcError(InvalidParams, name & " must be an array of strings")
  for item in params[name]:
    if item.kind != JString or item.getStr.len == 0:
      raise rpcError(InvalidParams, name & " must be an array of non-empty strings")
    result.add(item.getStr)

proc commandParam(params: JsonNode): seq[string] =
  if not params.hasKey("command") or params["command"].kind != JArray:
    raise rpcError(InvalidParams, "command must be an array of strings")
  for item in params["command"]:
    if item.kind != JString:
      raise rpcError(InvalidParams, "command must be an array of strings")
    result.add item.getStr

proc writeStatus(path, socketPath, stateDir: string) =
  ## Publish where the socket lives (ADR-0004 §status file, ADR-0011). The
  ## write is atomic: a client never reads a half-written document.
  let node = %*{
    "version": KernelVersion,
    "protocol": "v0",
    "socket": socketPath,
    "state_dir": stateDir,
    "pid": getCurrentProcessId(),
    "started_at": nowIso()
  }
  let temporary = path & ".tmp." & $getCurrentProcessId()
  writeFile(temporary, $node & "\n")
  setFilePermissions(temporary, {fpUserRead, fpUserWrite})
  moveFile(temporary, path)

proc removeStatus(path: string) =
  ## Remove the status file only if it still belongs to this process.
  try:
    if fileExists(path):
      let node = parseFile(path)
      if node.hasKey("pid") and node["pid"].kind == JInt and
         node["pid"].getInt == getCurrentProcessId():
        removeFile(path)
  except CatchableError:
    discard

proc onStopSignal(signal: cint) {.noconv.} =
  ## Async-signal-safe: set one flag; `serve` notices after `epoll_wait` is
  ## interrupted and returns through the normal shutdown path.
  stopRequested = true

proc installStopSignals() =
  var action = Sigaction()
  action.sa_handler = onStopSignal
  action.sa_flags = 0          # no SA_RESTART: the selector must see EINTR
  discard sigaction(SIGTERM, action)
  discard sigaction(SIGINT, action)

proc stateRuntimeKey(stateDir: string): string =
  let runtime = getEnv("XDG_RUNTIME_DIR")
  if runtime.len > 0: runtime / "cerys-app" / "state.key"
  else: stateDir / "state.key"

proc stateKeyfile(stateDir: string): string =
  stateDir / "keys" / "state.key"

proc holdStateDir(stateDir: string) =
  ## One daemon for one state folder: two would each number the audit trail on
  ## their own and break its chain. The lock goes with the process.
  let path = stateDir / "cerysd.lock"
  let fd = posix.open(path.cstring, O_RDWR or O_CREAT or O_CLOEXEC or O_NOFOLLOW,
                      Mode(0o600))
  if fd < 0:
    raise newException(IOError, "cannot open " & path & ": " & $strerror(errno))
  if flock(fd, LOCK_EX or LOCK_NB) != 0:
    raise newException(IOError, "another cerysd is using " & stateDir)

proc stdinParam(params: JsonNode): tuple[text: string, given: bool] =
  let node = params{"stdin_text"}
  if node == nil or node.kind == JNull: ("", false)
  elif node.kind == JString: (node.getStr, true)
  else: raise rpcError(InvalidParams, "stdin_text must be a string")

proc declaredStdin(params: JsonNode): JsonNode =
  ## The input an approval is for: `stdin_text`, or only its hash and size when
  ## the text should not be copied into the request. nil when none was declared.
  let (text, given) = stdinParam(params)
  if given: return %*{"hash": stdinHash(text), "bytes": text.len}
  let node = params{"stdin"}
  if node == nil or node.kind == JNull: return nil
  if node.kind != JObject or node{"hash"}.getStr.len != 71 or
      not node["hash"].getStr.startsWith("sha256:") or node{"bytes"} == nil or
      node["bytes"].kind != JInt:
    raise rpcError(InvalidParams, "stdin needs hash (sha256:...) and bytes")
  %*{"hash": node["hash"].getStr, "bytes": node["bytes"].getInt}

proc run(config: Config) =
  createDir(config.stateDir)
  setFilePermissions(config.stateDir, {fpUserRead, fpUserWrite, fpUserExec})
  holdStateDir(config.stateDir)
  let dbPath = config.stateDir / "cerys-app.db"
  let database = openDb(dbPath)
  for path in [dbPath, dbPath & "-wal", dbPath & "-shm"]:
    if fileExists(path):
      setFilePermissions(path, {fpUserRead, fpUserWrite})

  let runtimeKey = stateRuntimeKey(config.stateDir)
  let wrappedKey = stateKeyfile(config.stateDir)
  let messageBus = openBus(database, runtimeKey, wrappedKey)
  let trail = openAudit(database, config.stateDir / "audit",
                            stateKeyPath = runtimeKey, keyfilePath = wrappedKey)
  let policyStore = openPolicy(database)
  for (human, key) in config.issuers:
    policyStore.addIssuer(human, key)
  let approvalStore = openApprovals(database, policyStore, trail,
                                    stateKeyPath = runtimeKey,
                                    keyfilePath = wrappedKey)
  let artifactStore = openArtifacts(database, config.stateDir / "artifacts", trail,
                                    stateKeyPath = runtimeKey,
                                    keyfilePath = wrappedKey)
  let entityGraph = openGraph(database, trail, messageBus,
                                stateKeyPath = runtimeKey,
                                keyfilePath = wrappedKey)

  installStopSignals()
  var statusWritten = false
  defer:
    if statusWritten:
      removeStatus(config.statusPath)
    database.closeDb()

  discard trail.record("cerys-kernel", "core.start", "cerysd", "allow",
                   detail = %*{"version": KernelVersion, "socket": config.socketPath,
                               "pid": getCurrentProcessId()})

  if trail.tornBytes > 0:
    discard trail.record("cerys-kernel", "audit.recover", "cerysd", "allow",
                             detail = %*{"torn_bytes": trail.tornBytes})

  let startedAt = nowSeconds()
  let private = @[config.stateDir]
  var running = 0

  proc follow(ctx: RequestContext, started: Started): JsonNode =
    ## Answer a refusal at once; keep the request open for a command that runs.
    if started.run == nil: return started.answer
    inc running
    ctx.state = PendingRun(run: started.run)
    ctx.pollMs = RunPollMs
    ctx.onStop = proc() = started.run.abort()
    ctx.deferred = true

  proc roomForRun() =
    ## Asked before a receipt is spent.
    if running >= MaxRunning:
      raise rpcError(InternalError, "too many commands are running; try again soon")

  let methods: DeferredHandler = proc(name: string, params: JsonNode,
                                       ctx: RequestContext): JsonNode =
    if ctx.state != nil:
      var ended = true
      defer:
        if ended: dec running
      result = PendingRun(ctx.state).run.step()
      if result == nil:
        ended = false
        ctx.deferred = true
      return
    case name
    of "app.status":
      let verified = trail.verify()
      %*{
        "version": KernelVersion,
        "uptime_s": nowSeconds() - startedAt,
        "db": database.path,
        "socket": config.socketPath,
        "status_path": config.statusPath,
        "pid": getCurrentProcessId(),
        "envelopes": messageBus.count(),
        "last_seq": messageBus.lastSeq(),
        "audit_seq": trail.seqNo,
        "audit_ok": verified.ok,
        "audit_structural_ok": verified.structuralOk,
        "audit_content_verified": verified.contentVerified,
        "audit_locked": verified.locked,
        "audit_entries": verified.entries,
        "issuers": policyStore.issuers.len,
        "approvals_pending": approvalStore.pendingCount(),
        "artifacts": artifactStore.count(),
        "entities": entityGraph.countEntities(),
        "edges": entityGraph.countEdges(),
        "long_poll_max_ms": MaxLongPollMs
      }

    of "bus.publish":
      if not params.hasKey("envelope") or params["envelope"].kind != JObject:
        raise rpcError(InvalidParams, "envelope object required")
      try:
        %*{"seq": messageBus.publish(params["envelope"])}
      except BusFault as e:
        raise rpcError(InvalidParams, e.msg)

    of "bus.poll":
      let to = requireString(params, "to")
      let after = intParam(params, "after", 0)
      let limit = max(1, min(int(intParam(params, "limit", 100)), 1000))
      let waitMs = max(0, min(int(intParam(params, "wait_ms", 0)), MaxLongPollMs))
      let page = messageBus.fetchPage(to, after, limit)
      if page.messages.len > 0 or waitMs <= 0:
        return %*{"messages": page.messages, "cursor": page.cursor,
                  "timed_out": false}
      if ctx.deadline <= 0:
        ctx.deadline = monoSeconds() + waitMs.float / 1000.0
      if monoSeconds() >= ctx.deadline:
        return %*{"messages": page.messages, "cursor": page.cursor,
                  "timed_out": true}
      ctx.deferred = true
      newJNull()

    of "bus.get":
      let id = requireString(params, "id")
      let found = messageBus.get(id)
      if found.kind == JNull:
        raise rpcError(InvalidParams, "no such envelope: " & id)
      found

    of "bus.forget":
      let days = int(max(0, min(intParam(params, "older_than_days", 0), 36_500)))
      let (id, task) = (optionalString(params, "id"), optionalString(params, "task"))
      let before = if boolParam(params, "all"): isoOf(nowSeconds() + 86_400)
                   elif days > 0: isoOf(nowSeconds() - int64(days) * 86_400)
                   else: ""
      try:
        let count = messageBus.forget(id, task, before)
        if count > 0:
          database.exec("PRAGMA wal_checkpoint(TRUNCATE)")
        discard trail.record("cerys-kernel", "bus.forget",
          (if id.len > 0: id elif task.len > 0: task else: "before " & before),
          "allow", detail = %*{"messages": count})
        %*{"forgotten": count}
      except BusFault as e:
        raise rpcError(InvalidParams, e.msg)

    of "bus.replay":
      %*{"messages": messageBus.replay(intParam(params, "after", 0),
                                       int(intParam(params, "limit", 1000)))}

    of "audit.record":
      let decision = optionalString(params, "decision", "allow")
      if decision notin ["allow", "deny", "request", "approve", "error"]:
        raise rpcError(InvalidParams, "invalid decision: " & decision)
      let entry = trail.record(
        requireString(params, "actor"),
        requireString(params, "action"),
        requireString(params, "resource"),
        decision,
        optionalString(params, "capability"),
        optionalString(params, "task"),
        (if params.hasKey("detail") and params["detail"].kind == JObject:
           params["detail"] else: newJObject()))
      %*{"seq": entry["seq"], "hash": entry["hash"]}

    of "audit.verify":
      let verified = trail.verify()
      %*{"ok": verified.ok, "structural_ok": verified.structuralOk,
         "content_verified": verified.contentVerified, "locked": verified.locked,
         "entries": verified.entries, "error": verified.error}

    of "state.migrateKernel":
      if not params.hasKey("stores") or params["stores"].kind != JArray:
        raise rpcError(InvalidParams, "stores array required")
      var stores: seq[string] = @[]
      for item in params["stores"]:
        if item.kind != JString:
          raise rpcError(InvalidParams, "stores must be strings")
        stores.add(item.getStr)
      if stores.len == 0:
        raise rpcError(InvalidParams, "at least one store is required")
      for store in stores:
        if store notin ["bus", "audit", "approvals", "graph"]:
          raise rpcError(InvalidParams, "unknown kernel store: " & store)
      let rollback = params.hasKey("rollback") and params["rollback"].getBool
      let apply = params.hasKey("apply") and params["apply"].getBool
      if rollback and apply:
        raise rpcError(InvalidParams, "apply and rollback are separate actions")
      var migrated = newJObject()
      for store in stores:
        try:
          case store
          of "bus":
            migrated["bus"] =
              if rollback: messageBus.rollbackSealed()
              else: messageBus.migrateSealed(apply)
          of "audit":
            migrated["audit"] =
              if rollback: trail.rollbackSealed()
              else: trail.migrateSealed(apply)
          of "approvals":
            migrated["approvals"] =
              if rollback: approvalStore.rollbackSealed()
              else: approvalStore.migrateSealed(apply)
          of "graph":
            migrated["graph"] =
              if rollback: entityGraph.rollbackSealed()
              else: entityGraph.migrateSealed(apply)
        except BusFault as exc:
          raise rpcError(InternalError, "bus migration: " & exc.msg)
        except AuditError as exc:
          raise rpcError(InternalError, "audit migration: " & exc.msg)
        except ApprovalError as exc:
          raise rpcError(InternalError, "approval migration: " & exc.msg)
        except GraphError as exc:
          raise rpcError(InternalError, "graph migration: " & exc.msg)
      if apply:
        # The pre-migration plaintext page images can linger in the WAL; a
        # truncating checkpoint plus secure_delete leaves the sealed DB clean.
        database.exec("PRAGMA wal_checkpoint(TRUNCATE)")
      migrated

    of "policy.check":
      if not params.hasKey("token") or params["token"].kind != JObject:
        raise rpcError(InvalidParams, "token object required")
      let subject = requireString(params, "subject")
      let action = requireString(params, "action")
      let resource = requireString(params, "resource")
      let outcome = policyStore.check(params["token"], subject, action, resource)
      discard trail.record(subject, "policy.check", action & " " & resource,
                               (if outcome.allowed: "allow" else: "deny"),
                               outcome.capabilityId, optionalString(params, "task"),
                               %*{"reason": outcome.reason})
      %*{"allowed": outcome.allowed, "reason": outcome.reason,
          "capability": outcome.capabilityId, "remaining_uses": outcome.remainingUses}

    of "policy.revoke":
      if not params.hasKey("revocation") or params["revocation"].kind != JObject:
        raise rpcError(InvalidParams, "revocation object required")
      try:
        let id = policyStore.revoke(params["revocation"])
        discard trail.record(params["revocation"]["revoked_by"].getStr,
                                 "policy.revoke", id, "allow", id)
        %*{"revoked": id}
      except PolicyError as e:
        raise rpcError(InvalidParams, e.msg)
      except ValueError as e:
        raise rpcError(InvalidParams, e.msg)

    of "approval.request":
      let action = requireString(params, "action")
      var detail = copy(objectParam(params, "detail"))
      for key in KernelDetail:
        if detail.hasKey(key): detail.delete(key)
      var resource = optionalString(params, "resource")
      var auditDetail: JsonNode = nil
      if action == "net.outbound":
        # The human must see the raw command, egress, rate and scope they are
        # approving; the resource binds exactly that declaration. The audit trail
        # gets only hashes (ADR-0013).
        if not params.hasKey("command") or not params.hasKey("egress") or
            not params.hasKey("scope") or not params.hasKey("rate"):
          raise rpcError(InvalidParams,
            "net.outbound needs command, egress, rate and scope")
        if params["scope"].kind != JObject:
          raise rpcError(InvalidParams, "scope must be an object")
        let command = commandParam(params)
        let env = objectParam(params, "env")
        let egress = stringArrayParam(params, "egress")
        let rate = requireString(params, "rate")
        let scope = params["scope"]
        let cwd = optionalString(params, "cwd")
        let stdin = declaredStdin(params)
        if optionalString(params, "capability").len > 0:
          raise rpcError(InvalidParams,
            "net.outbound uses standing endpoint tokens, not a receipt capability")
        try:
          validateEgress(egress)
          let rateProblem = validateRate(rate)
          if rateProblem.len > 0:
            raise newException(HandoffError, rateProblem)
          let scopeProblem = validateScope(scope)
          if scopeProblem.len > 0:
            raise newException(HandoffError, scopeProblem)
          validCwd(cwd)
          let bound = netResource(command, env, egress, rate, scope, cwd,
                                  (if stdin == nil: "" else: stdin["hash"].getStr))
          if resource.len > 0 and resource != bound:
            raise rpcError(InvalidParams,
              "resource does not match the declared network scope")
          resource = bound
        except HandoffError as e:
          raise rpcError(InvalidParams, e.msg)
        detail["command"] = %command
        if env.len > 0:
          detail["env"] = env
        if cwd.len > 0:
          detail["cwd"] = %cwd
        detail["stdin"] = if stdin == nil: %"not fixed by this approval" else: stdin
        detail["egress"] = %egress
        detail["rate"] = %rate
        detail["scope"] = scope
        detail["net_resource"] = %resource
        auditDetail = %*{"net_resource": resource, "scope_hash": scopeHash(scope)}
      elif action == "exec":
        # The human signs a hash and reads `detail`, so both come from the same
        # command here. A caller can't send a hash of its own.
        if not params.hasKey("command"):
          raise rpcError(InvalidParams, "an exec approval needs the command itself")
        let command = commandParam(params)
        if command.len == 0:
          raise rpcError(InvalidParams, "command must not be empty")
        let env = objectParam(params, "env")
        let cwd = optionalString(params, "cwd")
        let stdin = declaredStdin(params)
        try:
          validCwd(cwd)
          let bound = execResource(command, env, cwd,
                                   (if stdin == nil: "" else: stdin["hash"].getStr))
          if resource.len > 0 and resource != bound:
            raise rpcError(InvalidParams, "resource does not match the command")
          resource = bound
        except HandoffError as e:
          raise rpcError(InvalidParams, e.msg)
        detail["command"] = %command
        if env.len > 0:
          detail["env"] = env
        if cwd.len > 0:
          detail["cwd"] = %cwd
        detail["stdin"] = if stdin == nil: %"not fixed by this approval" else: stdin
      elif params.hasKey("command"):
        raise rpcError(InvalidParams, "command is only valid for exec")
      if resource.len == 0:
        raise rpcError(InvalidParams, "resource or command is required")
      let task =
        if params.hasKey("task"): requireString(params, "task")
        else: newUlid()
      try:
        approvalStore.request(
          task, action, resource, requireString(params, "requested_by"),
          optionalString(params, "capability"), optionalString(params, "note"),
          detail, auditDetail)
      except ApprovalError as e:
        raise rpcError(InvalidParams, e.msg)

    of "approval.grant":
      if not params.hasKey("receipt") or params["receipt"].kind != JObject:
        raise rpcError(InvalidParams, "receipt object required")
      try:
        approvalStore.grant(params["receipt"])
      except ApprovalError as e:
        raise rpcError(InvalidParams, e.msg)

    of "approval.check":
      let outcome = approvalStore.check(
        requireString(params, "receipt_id"),
        requireString(params, "task"),
        requireString(params, "action"),
        requireString(params, "resource"),
        optionalString(params, "capability"),
        optionalString(params, "actor"))
      %*{"allowed": outcome.allowed, "reason": outcome.reason,
          "request": outcome.requestId, "receipt": outcome.receiptId}

    of "approval.get":
      let id = requireString(params, "id")
      let request = approvalStore.getRequest(id)
      if request.kind == JObject:
        return %*{"request": request}
      let receipt = approvalStore.getReceipt(id)
      if receipt.kind == JObject:
        return receipt
      raise rpcError(InvalidParams, "no such approval request or receipt: " & id)

    of "approval.list":
      let limit = int(intParam(params, "limit", 100))
      %*{"requests": approvalStore.list(optionalString(params, "state"), limit)}

    of "task.run":
      if params.hasKey("allow_network") and boolParam(params, "allow_network"):
        raise rpcError(InvalidParams, "network execution is not available through task.run")
      let (stdinText, stdinGiven) = stdinParam(params)
      roomForRun()
      try:
        follow(ctx, beginReceipted(
          approvalStore,
          requireString(params, "receipt_id"),
          requireString(params, "task"),
          commandParam(params),
          optionalString(params, "subject"),
          (if params.hasKey("capability"): params["capability"] else: newJNull()),
          floatParam(params, "timeout", 60.0),
          optionalString(params, "cwd"),
          objectParam(params, "env"),
          stdinText, stdinGiven,
          boundedLimits(limitsFromJson(params{"limits"})),
          private = private))
      except HandoffError as e:
        raise rpcError(InvalidParams, e.msg)

    of "task.run_net":
      # Scoped network execution (ADR-0013). There is no caller-settable
      # network switch: the only route to egress is this receipted, tokenised
      # path, and `task.run` stays byte-for-byte closed.
      if params.hasKey("allow_network"):
        raise rpcError(InvalidParams,
          "task.run_net does not accept allow_network")
      var tokens: seq[JsonNode]
      if params.hasKey("capability"):
        if params["capability"].kind != JArray:
          raise rpcError(InvalidParams, "capability must be an array of tokens")
        for item in params["capability"]:
          if item.kind != JObject:
            raise rpcError(InvalidParams,
              "capability entries must be token objects")
          tokens.add(item)
      if not params.hasKey("scope") or params["scope"].kind != JObject:
        raise rpcError(InvalidParams, "scope object required")
      let (stdinText, stdinGiven) = stdinParam(params)
      roomForRun()
      try:
        follow(ctx, beginReceiptedNet(
          approvalStore,
          requireString(params, "receipt_id"),
          requireString(params, "task"),
          commandParam(params),
          stringArrayParam(params, "egress"),
          requireString(params, "rate"),
          params["scope"],
          tokens,
          optionalString(params, "subject"),
          floatParam(params, "timeout", 60.0),
          optionalString(params, "cwd"),
          objectParam(params, "env"),
          stdinText, stdinGiven,
          boundedLimits(limitsFromJson(params{"limits"})),
          config.stateDir / "egress",
          private = private))
      except HandoffError as e:
        raise rpcError(InvalidParams, e.msg)

    of "artifact.put":
      try:
        artifactStore.put(
          requireString(params, "content"),
          requireString(params, "mime"),
          optionalString(params, "sensitivity", "internal"),
          objectParam(params, "origin"),
          optionalString(params, "title"))
      except ArtifactError as e:
        raise rpcError(InvalidParams, e.msg)

    of "artifact.get":
      try:
        artifactStore.get(requireString(params, "id"))
      except ArtifactError as e:
        raise rpcError(InvalidParams, e.msg)

    of "artifact.list":
      %*{"artifacts": artifactStore.list(int(intParam(params, "limit", 100)))}

    of "artifact.migrate":
      try:
        let outcome = artifactStore.migrateSealed(apply = boolParam(params, "apply"))
        if boolParam(params, "apply"):
          database.exec("PRAGMA wal_checkpoint(TRUNCATE)")
        outcome
      except ArtifactError as e:
        raise rpcError(InvalidParams, e.msg)

    of "artifact.rollback":
      try:
        artifactStore.rollbackSealed()
      except ArtifactError as e:
        raise rpcError(InvalidParams, e.msg)

    of "entity.put":
      if not params.hasKey("entity") or params["entity"].kind != JObject:
        raise rpcError(InvalidParams, "entity object required")
      try:
        entityGraph.put(
          params["entity"],
          stringArrayParam(params, "sources"),
          optionalString(params, "sensitivity", "internal"),
          optionalString(params, "task"))
      except GraphError as e:
        raise rpcError(InvalidParams, e.msg)

    of "entity.link":
      if not params.hasKey("edge") or params["edge"].kind != JObject:
        raise rpcError(InvalidParams, "edge object required")
      try:
        entityGraph.link(params["edge"], optionalString(params, "task"))
      except GraphError as e:
        raise rpcError(InvalidParams, e.msg)

    of "entity.get":
      let found =
        try:
          entityGraph.get(requireString(params, "id"))
        except GraphError as e:
          raise rpcError(InvalidParams, e.msg)
      if found.kind == JNull:
        raise rpcError(InvalidParams, "no such entity: " & requireString(params, "id"))
      found

    of "entity.list":
      try:
        %*{"entities": entityGraph.list(optionalString(params, "kind"),
                                        int(intParam(params, "limit", DefaultLimit)))}
      except GraphError as e:
        raise rpcError(InvalidParams, e.msg)

    of "entity.neighbors":
      try:
        entityGraph.neighbors(requireString(params, "id"),
                              int(intParam(params, "depth", 1)),
                              int(intParam(params, "limit", DefaultLimit)))
      except GraphError as e:
        raise rpcError(InvalidParams, e.msg)

    else:
      raise rpcError(MethodNotFound, "unknown method: " & name)

  let dispatch: DeferredHandler = proc(name: string, params: JsonNode,
                                       ctx: RequestContext): JsonNode =
    ## One request must not take the daemon down. A Defect is a bug here: the
    ## caller gets an error, a half-done transaction is undone, and it is logged.
    try:
      methods(name, params, ctx)
    except Defect as e:
      stderr.writeLine("cerysd: " & name & ": " & $e.name & ": " & e.msg)
      try: database.exec("ROLLBACK")
      except DbError: discard          # there was none
      raise rpcError(InternalError, "internal error in " & name)

  discard serve(config.socketPath, dispatch, config.maxConnections,
                proc(message: string) = stderr.writeLine("cerysd: " & message),
                onReady = proc() =
                  writeStatus(config.statusPath, config.socketPath, config.stateDir)
                  statusWritten = true,
                shouldStop = proc(): bool = stopRequested)
  discard trail.record("cerys-kernel", "core.stop", "cerysd", "allow")

when isMainModule:
  discard umask(0o077)
  let config = parseConfig()
  try:
    run(config)
  except CatchableError as e:
    stderr.writeLine("cerysd: fatal: " & e.msg)
    if getEnv("CERYS_APP_TRACE").len > 0:
      stderr.writeLine(getStackTrace(e))
    quit(1)
