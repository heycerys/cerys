## Long-poll subscriptions and the socket status file (ADR-0011).
##
## One connection holds `bus.poll` open while another publishes; the daemon
## must serve both, return the message with a resumable cursor, time out
## cleanly, and leave no stale status file behind on shutdown.

import std/[json, monotimes, net, os, osproc, strutils, times]

import cerys_kernel/[bus, rpc, ulid]

import ./helpers

let configured = getEnv("CERYS_APP_DAEMON", "")
let daemon = if configured.len > 0: configured else: "bin/cerysd"
if not fileExists(daemon):
  echo "skip: daemon not built (", daemon, ")"
  quit(0)

let dir = tempDir("longpoll")
let socketPath = dir / "cerys-app.sock"
let stateDir = dir / "state"
let statusPath = socketPath & ".json"

var process = startProcess(absolutePath(daemon),
  args = @["--state-dir", stateDir, "--socket", socketPath],
  options = {})

var ready = false
for _ in 0 ..< 100:
  try:
    discard call(socketPath, "app.status", %*{})
    ready = true
    break
  except CatchableError:
    sleep(50)

check("daemon socket appears", ready)
if not ready:
  process.terminate()
  discard process.waitForExit()
  process.close()
  removeDir(dir)
  quit(finish())

proc openClient(): Socket =
  result = newSocket(AF_UNIX, SOCK_STREAM, IPPROTO_IP)
  result.connectUnix(socketPath)

proc sendRequest(socket: Socket, id: int, name: string, params: JsonNode) =
  socket.send($(%*{"jsonrpc": "2.0", "id": id, "method": name,
                   "params": params}) & "\n")

proc readResponse(socket: Socket, timeout = 5000): JsonNode =
  parseJson(socket.recvLine(timeout))

# --- status file ---------------------------------------------------------
check("status file appears", fileExists(statusPath))
if fileExists(statusPath):
  let info = parseFile(statusPath)
  check("status names the socket", info["socket"].getStr == socketPath)
  check("status names the state dir", info["state_dir"].getStr == stateDir)
  check("status carries the daemon pid", info["pid"].getInt == process.processID)
  check("status carries the protocol", info["protocol"].getStr == "v0")
  check("status file is owner-only",
        getFilePermissions(statusPath) == {fpUserRead, fpUserWrite})

let status = call(socketPath, "app.status", %*{})
check("status rpc names the socket", status["socket"].getStr == socketPath)
check("status rpc names the status file", status["status_path"].getStr == statusPath)
check("status rpc advertises the long-poll cap",
      status["long_poll_max_ms"].getInt == 30000)

# --- a held poll is released by a publish from another connection --------
let subscriber = openClient()
let pollStarted = getMonoTime()
sendRequest(subscriber, 1, "bus.poll",
            %*{"to": "editor", "after": 0, "wait_ms": 5000})
sleep(150)                      # let the daemon park the request

let taskId = newUlid()
let envelope = newEnvelope("cerys", "editor", "request", taskId,
                           payload = %*{"method": "tool/run",
                                        "params": %*{"target": "example.com"}})
let published = call(socketPath, "bus.publish", %*{"envelope": envelope})
let longPolled = readResponse(subscriber)
let waited = (getMonoTime() - pollStarted).inMilliseconds

check("long-poll returns the envelope", longPolled["result"]["messages"].len == 1,
      $longPolled)
check("long-poll keeps the payload",
      longPolled["result"]["messages"][0]["payload"]["params"]["target"].getStr ==
      "example.com")
check("long-poll returns a cursor",
      longPolled["result"]["cursor"].getInt == published["seq"].getInt)
check("long-poll did not time out", not longPolled["result"]["timed_out"].getBool)
check("long-poll waited for the publish", waited >= 150, $waited & "ms")
check("long-poll answered promptly", waited < 2000, $waited & "ms")
subscriber.close()

# --- the daemon keeps serving while a poll is parked ---------------------
let holder = openClient()
sendRequest(holder, 2, "bus.poll",
            %*{"to": "cerys", "after": 0, "wait_ms": 3000})
sleep(100)
let serviceStart = getMonoTime()
let statusWhileHeld = call(socketPath, "app.status", %*{})
let serviceTime = (getMonoTime() - serviceStart).inMilliseconds
check("other calls are served during a long-poll",
      statusWhileHeld["version"].getStr == "0.1.0")
check("other calls are not delayed by a long-poll", serviceTime < 1000,
      $serviceTime & "ms")
holder.close()

# --- an empty poll times out and says so ---------------------------------
let timeoutStart = getMonoTime()
let timedOut = call(socketPath, "bus.poll",
                    %*{"to": "nobody", "after": 0, "wait_ms": 300})
let timeoutMs = (getMonoTime() - timeoutStart).inMilliseconds
check("timed-out poll returns no messages", timedOut["messages"].len == 0)
check("timed-out poll is marked", timedOut["timed_out"].getBool)
check("timed-out poll waits its window", timeoutMs >= 250, $timeoutMs & "ms")
check("timed-out poll does not hang", timeoutMs < 3000, $timeoutMs & "ms")

# --- cursor paging never skips or repeats --------------------------------
let first = call(socketPath, "bus.poll",
                 %*{"to": "editor", "after": 0, "limit": 1})
check("paged poll returns one", first["messages"].len == 1)
check("paged poll cursor is the last seq", first["cursor"].getInt == 1)

let secondEnvelope = newEnvelope("cerys", "editor", "event", newUlid(),
                                 payload = %*{"topic": "test.tick",
                                              "data": %*{"n": 1}})
let thirdEnvelope = newEnvelope("cerys", "editor", "event", newUlid(),
                                payload = %*{"topic": "test.tick",
                                             "data": %*{"n": 2}})
let secondSeq = call(socketPath, "bus.publish",
                     %*{"envelope": secondEnvelope})["seq"].getInt
let thirdSeq = call(socketPath, "bus.publish",
                    %*{"envelope": thirdEnvelope})["seq"].getInt

let page = call(socketPath, "bus.poll",
                %*{"to": "editor", "after": first["cursor"].getInt, "limit": 1})
check("cursor resumes after the last seen", page["messages"].len == 1)
check("cursor resumes at the next message",
      page["messages"][0]["id"].getStr == secondEnvelope["id"].getStr)
check("cursor advances to the returned message", page["cursor"].getInt == secondSeq)

let rest = call(socketPath, "bus.poll",
                %*{"to": "editor", "after": page["cursor"].getInt, "limit": 10})
check("cursor reaches the newest message", rest["messages"].len == 1)
check("newest message is the last publish",
      rest["messages"][0]["id"].getStr == thirdEnvelope["id"].getStr)
check("newest cursor is the last publish", rest["cursor"].getInt == thirdSeq)

# An immediate poll keeps the old connection-per-request behaviour.
let immediate = call(socketPath, "bus.poll", %*{"to": "editor", "after": thirdSeq})
check("immediate poll is empty", immediate["messages"].len == 0)
check("immediate poll is not marked timed out", not immediate["timed_out"].getBool)

# --- graceful stop removes the status file -------------------------------
process.terminate()
let exitCode = process.waitForExit()
process.close()
check("daemon stops cleanly on SIGTERM", exitCode == 0, $exitCode)
check("status file is removed on shutdown", not fileExists(statusPath))

removeDir(dir)
quit(finish())
