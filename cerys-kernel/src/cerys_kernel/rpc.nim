## JSON-RPC 2.0 over a Unix socket, one JSON object per line (ADR-0003, ADR-0011).
##
## The daemon is single-threaded: one selector loop owns every connection and the
## SQLite writer. A handler may defer its answer (long-poll); the loop keeps that
## request open, serves other clients, and re-runs the handler when another
## request changes state or the deadline expires. A command under the sandbox is held
## open the same way (`pollMs`), and an answer is sent as fast as its reader takes
## it, so neither a long run nor a slow client keeps the others waiting. No state
## is shared across threads (D12).

import std/[json, monotimes, nativesockets, net, os, posix, selectors, strutils]

import ./linux

type
  RpcError* = object of CatchableError
    code*: int

  Handler* = proc(name: string, params: JsonNode): JsonNode

  RequestContext* = ref object
    ## Per-request state used to hold a long-poll open without blocking others.
    deferred*: bool
    deadline*: float          ## monotonic seconds; 0 means "not set yet"
    pollMs*: int              ## ask the handler again this often (a command runs)
    state*: RootRef           ## the handler's own, kept between its calls
    onStop*: proc()           ## the daemon stops first. With this set, the request
                              ## goes on to its end even if its client leaves

  DeferredHandler* = proc(name: string, params: JsonNode,
                          ctx: RequestContext): JsonNode

  Client = ref object
    socket: Socket
    buffer: string
    pending: bool
    request: JsonNode
    ctx: RequestContext
    answer: string            ## what is still to be sent
    sent: int
    lastSent: float
    left: bool                ## the client is gone; its request goes on

  Parsed = object
    ok: bool
    request: JsonNode
    error: string

const
  ParseError* = -32700
  InvalidRequest* = -32600
  MethodNotFound* = -32601
  InvalidParams* = -32602
  InternalError* = -32603
  Forbidden* = -32001

  MaxRequestBytes* = 1024 * 1024
  MaxTickMs = 1000
  MaxClients = 256
  StalledSeconds = 30.0       ## an answer nobody reads is dropped after this

proc rpcError*(code: int, message: string): ref RpcError =
  result = newException(RpcError, message)
  result.code = code

proc monoSeconds*(): float =
  ## Monotonic clock for long-poll deadlines; wall-clock jumps do not matter.
  getMonoTime().ticks.float / 1_000_000_000.0

proc errorNode(id: JsonNode, code: int, message: string): JsonNode =
  %*{"jsonrpc": "2.0", "id": id, "error": {"code": code, "message": message}}

proc parseRequest(line: string): Parsed =
  try:
    result.request = parseJson(line)
    result.ok = true
  except JsonParsingError as e:
    result.error = "parse error: " & e.msg

proc processRequest(request: JsonNode, handler: DeferredHandler,
                    ctx: RequestContext): string =
  ## Returns the response line, or "" when the handler asked to be retried.
  ctx.deferred = false
  if request.kind != JObject:
    return $errorNode(newJNull(), InvalidRequest, "request must be an object")

  let id = if request.hasKey("id"): request["id"] else: newJNull()
  if not request.hasKey("method") or request["method"].kind != JString:
    return $errorNode(id, InvalidRequest, "missing method")

  let name = request["method"].getStr
  let params = if request.hasKey("params"): request["params"] else: newJObject()
  if params.kind != JObject:
    return $errorNode(id, InvalidParams, "params must be an object")

  try:
    let value = handler(name, params, ctx)
    if ctx.deferred:
      return ""
    let payload = if value.isNil: newJNull() else: value
    return $(%*{"jsonrpc": "2.0", "id": id, "result": payload})
  except RpcError as e:
    return $errorNode(id, e.code, e.msg)
  except CatchableError as e:
    return $errorNode(id, InternalError, e.msg)

proc handleLine*(line: string, handler: DeferredHandler): string =
  ## One request, one response. Deferred handlers cannot be used here: there is
  ## no loop to come back to, so a deferral becomes an internal error.
  let parsed = parseRequest(line)
  if not parsed.ok:
    return $errorNode(newJNull(), ParseError, parsed.error)
  let ctx = RequestContext()
  result = processRequest(parsed.request, handler, ctx)
  if ctx.deferred:
    let id = if parsed.request.hasKey("id"): parsed.request["id"] else: newJNull()
    result = $errorNode(id, InternalError, "request deferred outside the serve loop")

proc handleLine*(line: string, handler: Handler): string =
  ## Compatibility wrapper for synchronous handlers (and the framing fuzzer).
  let wrapper: DeferredHandler = proc(name: string, params: JsonNode,
                                      ctx: RequestContext): JsonNode =
    handler(name, params)
  handleLine(line, wrapper)

proc answers(path: string): bool =
  ## Is another daemon listening there?
  let probe = newSocket(net.AF_UNIX, net.SOCK_STREAM, net.IPPROTO_IP, buffered = false)
  defer: probe.close()
  try:
    probe.connectUnix(path)
    true
  except OSError:
    false

proc prepareSocket(path: string) =
  let dir = parentDir(path)
  if dir.len > 0:
    createDir(dir)
    setFilePermissions(dir, {fpUserRead, fpUserWrite, fpUserExec})
  # `fileExists` is false for a socket, so the one a stopped daemon left behind
  # has to be looked at itself.
  var info: Stat
  if lstat(path.cstring, info) != 0: return
  if not S_ISSOCK(info.st_mode):
    raise newException(IOError, "not a socket, left alone: " & path)
  if answers(path):
    raise newException(IOError, "another cerysd is listening on " & path)
  removeFile(path)

proc closeSocket(client: Client, selector: Selector[int],
                 onLog: proc(message: string) = nil) =
  if client.left: return
  client.left = true
  try:
    selector.unregister(int(client.socket.getFd()))
  except CatchableError:
    discard
  try:
    client.socket.close()
  except CatchableError as e:
    if not onLog.isNil: onLog("close failed: " & e.msg)

proc closeClient(clients: var seq[Client], selector: Selector[int], index: int,
                 onLog: proc(message: string) = nil) =
  closeSocket(clients[index], selector, onLog)
  clients.delete(index)

proc findClient(clients: seq[Client], fd: int): int =
  for i, client in clients:
    if not client.left and int(client.socket.getFd()) == fd:
      return i
  -1

proc serve*(socketPath: string, handler: DeferredHandler, maxConnections = 0,
            onLog: proc(message: string) = nil,
            onReady: proc() = nil,
            shouldStop: proc(): bool = nil): int =
  ## Accept and serve until killed, `shouldStop` returns true, or
  ## `maxConnections` connections have closed (tests use `--one-shot`).
  prepareSocket(socketPath)
  var server = newSocket(net.AF_UNIX, net.SOCK_STREAM, net.IPPROTO_IP,
                         buffered = false)
  server.bindUnix(socketPath)
  defer:
    server.close()
    discard tryRemoveFile(socketPath)
  setFilePermissions(socketPath, {fpUserRead, fpUserWrite})
  server.listen()
  if not onReady.isNil:
    onReady()

  let serverFd = int(server.getFd())
  let selector = newSelector[int]()
  defer: selector.close()
  selector.registerHandle(serverFd, {Event.Read}, serverFd)

  var clients: seq[Client] = @[]
  var served = 0

  proc sendMore(index: int) =
    ## Send what the client takes now; close it after the last byte. A client that
    ## reads to EOF (the editor client does) is not left waiting.
    let client = clients[index]
    while client.sent < client.answer.len:
      let count = posix.send(client.socket.getFd(), addr client.answer[client.sent],
                             client.answer.len - client.sent,
                             cint(MSG_NOSIGNAL) or MSG_DONTWAIT)
      if count > 0:
        client.sent += count
        client.lastSent = monoSeconds()
      elif count < 0 and errno == EINTR:
        continue
      elif count < 0 and errno in [EAGAIN, EWOULDBLOCK]:
        return
      else:
        break
    closeClient(clients, selector, index, onLog)

  proc answer(index: int, line: string) =
    let client = clients[index]
    client.pending = false
    client.request = nil
    client.ctx = nil
    if client.left:
      clients.delete(index)
      return
    client.answer = line & "\n"
    client.lastSent = monoSeconds()
    selector.updateHandle(int(client.socket.getFd()), {Event.Write})
    sendMore(index)

  proc retryPending(index: int) =
    let client = clients[index]
    let response = processRequest(client.request, handler, client.ctx)
    if not client.ctx.deferred:
      answer(index, response)

  proc drop(index: int) =
    ## The client is gone. A run it started is still watched to its end.
    let client = clients[index]
    if client.pending and client.ctx.onStop != nil:
      closeSocket(client, selector, onLog)
    else:
      closeClient(clients, selector, index, onLog)

  proc handleRead(index: int) =
    let client = clients[index]
    var chunk = newString(65536)
    let count = posix.recv(client.socket.getFd(), addr chunk[0], chunk.len, MSG_DONTWAIT)
    if count < 0 and errno in [EAGAIN, EWOULDBLOCK, EINTR]:
      return
    if count <= 0:
      drop(index)
      return
    client.buffer.add(chunk[0 ..< count])
    if client.buffer.len > MaxRequestBytes:
      if not onLog.isNil: onLog("request exceeds " & $MaxRequestBytes & " bytes")
      drop(index)
      return
    if client.answer.len > 0:
      return                           # one request a connection: the rest is ignored

    while true:
      let newline = client.buffer.find('\n')
      if newline < 0:
        break
      var line = client.buffer[0 ..< newline]
      client.buffer = client.buffer[newline + 1 .. ^1]
      if line.endsWith('\r'):
        line.setLen(line.len - 1)
      if line.len == 0:
        continue
      if client.pending:
        if not onLog.isNil: onLog("request pipelined behind a pending one")
        drop(index)
        return

      let parsed = parseRequest(line)
      if not parsed.ok:
        answer(index, $errorNode(newJNull(), ParseError, parsed.error))
        return

      let ctx = RequestContext()
      let response = processRequest(parsed.request, handler, ctx)
      if ctx.deferred:
        client.request = parsed.request
        client.ctx = ctx
        client.pending = true
        break
      answer(index, response)
      return

  proc nextTimeout(): int =
    result = -1
    for client in clients:
      var waitMs = -1
      if client.pending:
        waitMs = MaxTickMs
        if client.ctx.pollMs > 0:
          waitMs = client.ctx.pollMs
        elif client.ctx.deadline > 0:
          let remaining = int((client.ctx.deadline - monoSeconds()) * 1000.0)
          waitMs = if remaining < 1: 1 else: min(remaining, MaxTickMs)
      elif client.answer.len > 0:
        waitMs = MaxTickMs
      if waitMs >= 0 and (result < 0 or waitMs < result):
        result = waitMs

  while true:
    if not shouldStop.isNil and shouldStop():
      break
    if maxConnections > 0 and served >= maxConnections and clients.len == 0:
      break

    let ready = selector.select(nextTimeout())
    for key in ready:
      if key.fd == serverFd:
        if maxConnections > 0 and served >= maxConnections:
          selector.unregister(serverFd)
          continue
        var client: Socket
        try:
          server.accept(client)
        except CatchableError as e:
          if not onLog.isNil: onLog("accept failed: " & e.msg)
          continue
        if clients.len >= MaxClients:
          if not onLog.isNil: onLog("too many connections")
          client.close()
          continue
        inc served
        clients.add(Client(socket: client))
        selector.registerHandle(int(client.getFd()), {Event.Read}, 0)
        if maxConnections > 0 and served >= maxConnections:
          selector.unregister(serverFd)
      else:
        let index = findClient(clients, key.fd)
        if index < 0: continue
        if clients[index].answer.len > 0: sendMore(index)
        else: handleRead(index)

    # Any request in this batch may have appended to the bus. Re-check held
    # long-polls and running commands before going back to sleep.
    for i in countdown(clients.high, 0):
      if clients[i].pending:
        retryPending(i)
      elif clients[i].answer.len > 0 and
          monoSeconds() - clients[i].lastSent > StalledSeconds:
        if not onLog.isNil: onLog("dropped a client that does not read its answer")
        closeClient(clients, selector, i, onLog)

  for i in countdown(clients.len - 1, 0):
    if clients[i].pending and clients[i].ctx.onStop != nil:
      try: clients[i].ctx.onStop()
      except CatchableError as e:
        if not onLog.isNil: onLog("stopping a run: " & e.msg)
    closeClient(clients, selector, i, onLog)
  served

proc call*(socketPath: string, name: string, params: JsonNode,
           timeoutMs = 5000): JsonNode =
  ## Client helper for tests and kernel-side tools.
  var client = newSocket(net.AF_UNIX, net.SOCK_STREAM, net.IPPROTO_IP)
  defer: client.close()
  client.connectUnix(socketPath)
  client.send($(%*{"jsonrpc": "2.0", "id": 1, "method": name, "params": params}) & "\n")
  let line = client.recvLine()
  let response = parseJson(line)
  if response.hasKey("error"):
    raise rpcError(response["error"]["code"].getInt, response["error"]["message"].getStr)
  response["result"]
