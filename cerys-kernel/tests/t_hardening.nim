## The 2026-12-22 audit: what was open then, tried again. The daemon
## parts run over the real socket, as another program would.

import std/[base64, json, net, os, osproc, posix, strutils, times]

import cerys_kernel/[approvals, audit, artifacts, bus, confine, db, egress, handoff, policy, rpc, sealed, sandbox, sodium, timefmt, ulid]

import ./helpers, ./receipts

let dir = tempDir("hardening")
let me = newKeypair()
let limits = SandboxLimits(cpuSeconds: 30, memoryMb: 512, fileSizeMb: 16,
                           processes: 0, openFiles: 256, coreSizeMb: 0)

proc shell(script: string): seq[string] = @["/bin/sh", "-c", script]

proc refused(name, fragment: string, body: proc()) =
  try:
    body()
    check(name, false, "it was accepted")
  except CatchableError as e:
    check(name, fragment in e.msg, e.msg)

# -- The opened key: in memory, not on the disk (an audit) ---

block:
  let told = getEnv("XDG_RUNTIME_DIR")
  let (sessions, memory, uid) = (dir / "run-user", dir / "shm", $int(getuid()))
  delEnv("XDG_RUNTIME_DIR")
  check("without a memory folder the key is refused, never written on disk",
        runtimeKeyPath(dir / "state", sessions, memory) == "")
  createDir(memory)
  check("else it is kept in memory",
        runtimeKeyPath(dir / "state", sessions, memory) == memory / ("cerys-desktop-" & uid) / "state.key")
  createDir(sessions / uid)
  check("and best in the session's own folder",
        runtimeKeyPath(dir / "state", sessions, memory) == sessions / uid / "cerys-desktop" / "state.key")
  putEnv("XDG_RUNTIME_DIR", dir / "told")
  check("XDG_RUNTIME_DIR comes first",
        runtimeKeyPath(dir / "state", sessions, memory) == dir / "told" / "cerys-desktop" / "state.key")
  if told.len > 0: putEnv("XDG_RUNTIME_DIR", told) else: delEnv("XDG_RUNTIME_DIR")
  check("a sandbox can't open either place",
        ("/run/user/" & uid) in privatePlaces() and ("/dev/shm/cerys-desktop-" & uid) in privatePlaces())
  writeFile(dir / "real.key", repeat('k', 32))
  createSymlink(dir / "real.key", dir / "link.key")
  check("the key is read", activeKey(dir / "real.key").len == 32 and activeKey(dir / "none.key") == "")
  refused("a link is not a key", "isn't yours", proc() = discard activeKey(dir / "link.key"))
  if getuid() != 0:
    refused("nor is somebody else's file", "isn't yours", proc() = discard activeKey("/etc/hostname"))

# -- the sandbox: nothing outlives a run, and what is private stays out of reach ---

block:
  let mark = dir / "later"
  let started = epochTime()
  let run = sandbox.run(shell("(sleep 30; : > " & mark & ") >/dev/null 2>&1 & echo done"),
                      allowNetwork = true, limits = limits)
  check("a run ends with its command", run.stdout == "done\n" and epochTime() - started < 15.0,
        run.stderr)
  sleep(1300)
  check("nothing it left behind goes on", not fileExists(mark))

  let input = sandbox.run(@["/bin/true"], allowNetwork = true, limits = limits,
                        stdinText = repeat('x', 2_000_000), stdinProvided = true)
  check("input nobody reads is no problem", input.returncode == 0, $input.returncode)

  let sockets = sandbox.run(@["python3", "-c", """
import socket
try:
    socket.socket(socket.AF_UNIX); print("open")
except PermissionError: print("closed")
a, b = socket.socketpair(); a.send(b"x"); print(b.recv(1).decode())"""],
    allowNetwork = true, limits = limits)
  check("no socket to a program on this computer", sockets.stdout == "closed\nx\n",
        sockets.stdout & sockets.stderr)

  if landlockAbi() >= 1:
    let secret = dir / "private"
    createDir(secret)
    writeFile(secret / "key", "topsecret")
    writeFile(dir / "open.txt", "fine")
    writeFile(secret / "also.txt", "also-private")
    # Explicit allowlist: an unrelated home/temp file is not readable unless its folder is cwd/granted.
    let outside = sandbox.run(shell("cat " & dir / "open.txt" & "; cat " & secret / "key"),
                            allowNetwork = true, limits = limits, private = @[secret])
    check("a file outside the allowlist can't be read", outside.returncode != 0 and
          "fine" notin outside.stdout and "topsecret" notin outside.stdout,
          outside.stdout & outside.stderr)
    # Its folder as cwd: ordinary files work, the private subfolder stays out.
    let files = sandbox.run(shell("cat " & dir / "open.txt" & "; cat " & secret / "key"),
                          cwd = dir, allowNetwork = true, limits = limits, private = @[secret])
    check("cwd is readable but a private folder inside it isn't",
          files.stdout == "fine" and files.returncode != 0 and "topsecret" notin files.stdout,
          files.stdout & files.stderr)
    check("the result says files are confined", files.filesConfined)
    # Secret-named files in the app tree are not covered by its read-only rule.
    let appSecret = dir / "secrets.toml"
    writeFile(appSecret, "token=should-not-be-readable")
    let app = sandbox.run(shell("cat " & appSecret), cwd = dir, allowNetwork = true,
                        limits = limits, private = @[secret])
    check("secret files in a granted tree stay hidden",
          "should-not-be-readable" notin app.stdout, app.stdout & app.stderr)
  if landlockAbi() >= 6:
    let victim = startProcess("/bin/sleep", args = ["20"])
    discard sandbox.run(shell("kill -9 " & $victim.processID), allowNetwork = true, limits = limits)
    check("a program outside can't be signalled", victim.running)
    victim.kill()
    victim.close()

  let huge = limitsFromJson(%*{"processes": high(int64), "memory_mb": -1, "cpu_seconds": 1e300})
  check("no limit can overflow", huge.processes == LimitCeilings.processes and
        huge.memoryMb == defaultLimits().memoryMb and huge.cpuSeconds == LimitCeilings.cpuSeconds)
  check("a caller can't switch a limit off",
        boundedLimits(SandboxLimits()).memoryMb > 0 and boundedLimits(SandboxLimits()).cpuSeconds > 0)

# -- the audit trail survives a crash ------------------------------------------

block:
  let home = dir / "trail"
  let database = openDb(dir / "trail.db")
  var log = openAudit(database, home, maxSegmentBytes = 300)
  for i in 1 .. 2: discard log.record("cerys", "x", "r" & $i, "allow")
  discard openAudit(database, home, maxSegmentBytes = 300)      # makes a new, empty segment
  log = openAudit(database, home, maxSegmentBytes = 300)
  check("an empty segment keeps the count", log.seqNo == 2, $log.seqNo)
  discard log.record("cerys", "x", "r3", "allow")
  check("and the chain", log.verify().ok, log.verify().error)

  let newest = listSegments(home)[^1].path
  let whole = readFile(newest)
  writeFile(newest, whole & "{\"seq\":4,\"acto")
  log = openAudit(database, home)
  check("a torn line is set aside", log.tornBytes == 14 and log.seqNo == 3, $log.tornBytes)
  discard log.record("cerys", "x", "r4", "allow")
  check("the chain goes on after it", log.verify().ok and log.verify().entries == 4,
        log.verify().error)
  writeFile(newest, whole & "not an entry\n")
  refused("a whole line that is no entry is not forgiven", "was changed",
          proc() = discard openAudit(database, home))
  writeFile(newest, whole)
  refused("a chain shorter than the tip is refused", "shorter or different",
          proc() = discard openAudit(database, home))
  removeFile(home / "trail.tip")              # a pre-tip install (or a lost tip): index still guards
  database.exec("DELETE FROM audit")
  log = openAudit(database, home)
  check("an index that lost rows is made again",
        database.scalarInt("SELECT COUNT(*) AS n FROM audit") == 3)
  database.closeDb()

# -- a store from before the newest columns opens and is brought up to date ----

block:
  let database = openDb(dir / "older.db")
  for table in ["""CREATE TABLE approval_request (id TEXT PRIMARY KEY, task TEXT NOT NULL,
      action TEXT NOT NULL, resource TEXT NOT NULL, capability TEXT, requested_by TEXT NOT NULL,
      note TEXT, detail TEXT NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
      state TEXT NOT NULL, receipt_id TEXT)""",
      """CREATE TABLE approval_receipt (id TEXT PRIMARY KEY, request_id TEXT NOT NULL,
      receipt TEXT NOT NULL, approved_by TEXT NOT NULL, decision TEXT NOT NULL,
      issued_at TEXT NOT NULL, used_at TEXT)"""]:
    database.exec(table)
  let trail = openAudit(database, dir / "older-audit")
  let store = openApprovals(database, openPolicy(database), trail)
  check("an older approval store still works",
        store.request(newUlid(), "fs.write", "$WORKSPACE/a", "cerys")["state"].getStr == "pending")
  database.closeDb()

# -- sealed stores -------------------------------------------------------------

block:
  let keyfile = dir / "wrapped.key"
  let runtime = dir / "runtime.key"
  writeFile(keyfile, "x")
  var raw = ""
  for b in noise(KeyBytes): raw.add(char(b))
  writeFile(runtime, raw)
  let database = openDb(dir / "sealed.db")
  let trail = openAudit(database, dir / "sealed-audit", stateKeyPath = runtime,
                            keyfilePath = keyfile)
  let store = openArtifacts(database, dir / "sealed-artifacts", trail,
                            stateKeyPath = runtime, keyfilePath = keyfile)
  let empty = store.put("", "text/plain", "internal", %*{"app": "cerys"})
  check("an empty artifact can be sealed and read",
        store.get(empty["id"].getStr)["content"].getStr == "")
  check("and stored twice",
        store.put("", "text/plain", "internal", %*{"app": "cerys"})["id"] == empty["id"])

  let ledger = dir / "ledger"
  discard recordEgress(ledger, "example.org:443", "kernel.task.run_net", "private", 0,
                       stateKeyPath = runtime, keyfilePath = keyfile)
  let day = nowIso()[0 .. 9]
  let line = readFile(ledger / (day & ".jsonl")).strip
  check("a network log row is sealed", line.startsWith("SEAL1:") and "example" notin line)
  let blob = decode(line[6 .. ^1])
  var hex = ""
  for c in blob[5 .. ^1]: hex.add(toHex(ord(c), 2).toLowerAscii)
  check("in the format the rest of Cerys Desktop reads", blob.startsWith("SEAL1") and
        parseJson(openRaw(hex, raw))["destination"].getStr == "example.org:443")
  removeFile(runtime)
  refused("a locked state writes no row", "locked", proc() =
    discard recordEgress(ledger, "example.org:443", "kernel.task.run_net", "private", 0,
                         stateKeyPath = runtime, keyfilePath = keyfile))
  check("but counts it", getFileSize(ledger / (day & ".missed")) == 1)
  database.closeDb()

# -- tokens ----------------------------------------------------------------------

check("a glob stays in its folder", globMatches("docs/*.md", "docs/a.md") and
      not globMatches("docs/*.md", "docs/x/a.md") and not globMatches("docs/*.md", "src/a.md"))
check("two stars cross folders", globMatches("docs/**", "docs/x/y.md") and
      globMatches("**/a.md", "a.md") and globMatches("**/a.md", "x/y/a.md"))
check("a glob full of stars is cheap",
      not globMatches(repeat("**a", 40), repeat('a', 500) & "b"))
for bad in ["2026-13-01T00:00:00Z", "2026-02-30T00:00:00Z", "2026-01-01T25:00:00Z",
            "2026-1+-01T00:00:00Z"]:
  refused("no such time: " & bad, "", proc() = discard parseRfc3339(bad))

# -- the daemon ------------------------------------------------------------------

let daemon = absolutePath(getEnv("CERYS_APP_DAEMON", "bin/cerysd"))
if not fileExists(daemon):
  echo "skip: daemon not built (", daemon, ")"
  removeDir(dir)
  quit(finish())

let socketPath = dir / "run" / "cerysd.sock"
let stateDir = dir / "state"

proc boot(socket = socketPath): Process =
  result = startProcess(daemon, args = ["--state-dir", stateDir, "--socket", socket,
                                        "--issuer", "human:me:" & me.publicKey])
  for _ in 0 ..< 60:
    if not result.running: return
    try:
      discard call(socket, "app.status", %*{})
      return
    except CatchableError: sleep(25)

proc approved(command: JsonNode, extra = newJObject()): JsonNode =
  var ask = %*{"action": "exec", "command": command, "requested_by": "agent:x"}
  for key, value in extra: ask[key] = value
  result = call(socketPath, "approval.request", ask)
  let receipt = signReceipt(me.secretKey, "human:me", result)
  discard call(socketPath, "approval.grant", %*{"receipt": receipt})
  result["receipt"] = receipt["id"]

proc go(request, command: JsonNode, extra = newJObject()): JsonNode =
  var ask = %*{"receipt_id": request["receipt"], "task": request["task"],
               "command": command, "subject": "agent:x"}
  for key, value in extra: ask[key] = value
  call(socketPath, "task.run", ask)

proc ask(name: string, params: JsonNode): Socket =
  ## A request whose answer nobody has read yet.
  result = newSocket(net.AF_UNIX, net.SOCK_STREAM, net.IPPROTO_IP)
  result.connectUnix(socketPath)
  result.send($(%*{"jsonrpc": "2.0", "id": 1, "method": name, "params": params}) & "\n")

var process = boot()
check("the daemon is up", process.running)

# What is approved is what is shown, and what runs.
let evil = %*["/bin/sh", "-c", "echo evil"]
refused("a hash without its command is refused", "needs the command", proc() =
  discard call(socketPath, "approval.request", %*{
    "action": "exec", "resource": execResource(@["/bin/sh", "-c", "echo evil"]),
    "requested_by": "agent:x", "detail": {"command": ["/bin/ls"]}}))
refused("a hash of another command is refused", "does not match", proc() =
  discard call(socketPath, "approval.request", %*{
    "action": "exec", "command": ["/bin/ls"], "requested_by": "agent:x",
    "resource": execResource(@["/bin/sh", "-c", "echo evil"])}))
block:
  let request = call(socketPath, "approval.request", %*{
    "action": "exec", "command": evil, "requested_by": "agent:x",
    "detail": {"command": ["/bin/ls"], "env": {"A": "b"}, "cwd": "/nice", "tool": "x"}})
  check("a caller can't write the kernel's part of the detail",
        request["detail"]["command"] == evil and not request["detail"].hasKey("env") and
        not request["detail"].hasKey("cwd") and request["detail"]["tool"].getStr == "x")

for name in ["a", "b"]:
  createDir(dir / name)
  writeFile(dir / name / "job.sh", "echo from-" & name & "\n")
let job = %*["/bin/sh", "job.sh"]
check("a folder nobody approved is refused",
      not go(approved(job), job, %*{"cwd": dir / "b"})["allowed"].getBool)
block:
  let request = approved(job, %*{"cwd": dir / "a"})
  check("the human sees the folder", request["detail"]["cwd"].getStr == dir / "a")
  check("another folder is refused",
        not go(request, job, %*{"cwd": dir / "b"})["allowed"].getBool)
  let ran = go(request, job, %*{"cwd": dir / "a"})
  check("the approved folder runs", ran{"result"}{"stdout"}.getStr == "from-a\n", $ran)

let bare = %*["/bin/sh"]
check("a shell can't be fed a program nobody saw",
      not go(approved(bare), bare, %*{"stdin_text": "echo hi"})["allowed"].getBool)
block:
  let request = approved(bare, %*{"stdin_text": "echo hi"})
  check("the human sees that there is input, not a copy of it",
        request["detail"]["stdin"]["bytes"].getInt == 7 and "echo hi" notin $request)
  check("other input is refused",
        not go(request, bare, %*{"stdin_text": "echo ho"})["allowed"].getBool)
  check("the approved input runs",
        go(request, bare, %*{"stdin_text": "echo hi"}){"result"}{"stdout"}.getStr == "hi\n")
block:
  let cat = %*["/bin/cat", "/dev/stdin"]
  let ran = go(approved(cat), cat, %*{"stdin_text": "data"})
  check("undeclared data is refused even for a program that doesn't look like code",
        not ran["allowed"].getBool, $ran)
  let declared = go(approved(cat, %*{"stdin_text": "data"}), cat, %*{"stdin_text": "data"})
  check("declared input still runs and is bound",
        declared{"result"}{"stdout"}.getStr == "data" and declared["stdin_bound"].getBool, $declared)

# The audit log knows that, not what.
block:
  let command = %*["/bin/true", "target=jane@example.org"]
  let env = %*{"env": {"API_KEY": "sk-very-private"}, "note": "about Jane"}
  discard go(approved(command, env), command, %*{"env": env["env"]})
  let log = readFile(stateDir / "audit" / "trail-0001.log")
  check("no argument, value or note in the audit trail", "jane@" notin log and
        "sk-very" notin log and "about Jane" notin log)
  check("the program and the hash are", "\"program\":\"true\"" in log and "exec:sha256:" in log)

# Nobody waits for somebody else.
block:
  let slow = %*["/bin/sleep", "12"]
  let request = approved(slow)
  let waiting = ask("task.run", %*{"receipt_id": request["receipt"], "task": request["task"],
                                   "command": slow, "subject": "agent:x"})
  sleep(150)
  var started = epochTime()
  discard call(socketPath, "app.status", %*{})
  check("a long run holds nobody up", epochTime() - started < 8.0)
  check("its answer comes", parseJson(waiting.recvLine())["result"]["allowed"].getBool)
  waiting.close()

  let big = call(socketPath, "artifact.put", %*{"content": repeat('x', 900_000),
    "mime": "text/plain", "sensitivity": "internal", "origin": {"app": "cerys"}})
  let deaf = ask("artifact.get", %*{"id": big["id"]})
  sleep(150)
  started = epochTime()
  discard call(socketPath, "app.status", %*{})
  check("a client that doesn't read holds nobody up", epochTime() - started < 2.5)
  check("a big answer arrives whole",
        parseJson(deaf.recvLine(maxLength = 2_000_000))["result"]["content"].getStr.len == 900_000)
  deaf.close()

  let gone = approved(%*["/bin/sleep", "1"])
  ask("task.run", %*{"receipt_id": gone["receipt"], "task": gone["task"],
                     "command": ["/bin/sleep", "1"], "subject": "agent:x"}).close()
  var recorded = false
  let until = epochTime() + 6
  while epochTime() < until:
    let tail = readFile(stateDir / "audit" / "trail-0001.log").strip
    if tail.len > 0 and tail.splitLines()[^1].contains("\"program\":\"sleep\""):
      recorded = true
      break
    sleep(50)
  check("a run whose client left is still recorded", recorded)

# Bad input gets an error, not the daemon.
discard go(approved(%*["/bin/true"]), %*["/bin/true"],
           %*{"limits": {"processes": high(int64), "memory_mb": high(int64)}})
var token = issueToken(me.secretKey, "human:me", "agent:x", "fs.write", "$WORKSPACE/*")
token.delete("signature")
token["constraints"] = %*{"expires": "2026-13-45T99:99:99Z"}
token["signature"] = %("ed25519:" & signDetached(bodyWithoutSignature(token), me.secretKey))
proc allows(token: JsonNode, resource: string, action = "fs.write"): JsonNode =
  call(socketPath, "policy.check", %*{"token": token, "subject": "agent:x",
                                      "action": action, "resource": resource})
check("month 13 is refused", "impossible" in allows(token, "$WORKSPACE/a")["reason"].getStr)
check("the daemon is still up", process.running)

# A narrowed token is narrow, and can be taken back.
token.delete("signature")
token["constraints"] = %*{"path_glob": "docs/*.md"}
token["signature"] = %("ed25519:" & signDetached(bodyWithoutSignature(token), me.secretKey))
check("path_glob lets its files through", allows(token, "$WORKSPACE/docs/a.md")["allowed"].getBool)
check("and no others", not allows(token, "$WORKSPACE/src/main.py")["allowed"].getBool)
check("nor a way around it", not allows(token, "$WORKSPACE/docs/../a.md")["allowed"].getBool)
var order = %*{"capability": token["id"], "revoked_by": "human:me", "revoked_at": nowIso()}
order["signature"] = %("ed25519:" & signDetached(bodyWithoutSignature(order), newKeypair().secretKey))
refused("only its owner takes a token back", "bad signature", proc() =
  discard call(socketPath, "policy.revoke", %*{"revocation": order}))
order["signature"] = %("ed25519:" & signDetached(bodyWithoutSignature(order), me.secretKey))
discard call(socketPath, "policy.revoke", %*{"revocation": order})
check("a revoked token is over",
      "revoked" in allows(token, "$WORKSPACE/docs/a.md")["reason"].getStr)

# What went over the bus can be taken out of it.
block:
  let task = newUlid()
  let message = newEnvelope("editor", "plugin:redact", "request", task,
    payload = %*{"method": "redact/run", "params": {"text": "hunter2-on-the-bus"}})
  discard call(socketPath, "bus.publish", %*{"envelope": message})
  check("one message is forgotten",
        call(socketPath, "bus.forget", %*{"id": message["id"]})["forgotten"].getInt == 1)
  let left = call(socketPath, "bus.get", %*{"id": message["id"]})
  check("who, when and what kind stay", left["from"].getStr == "editor" and
        left["payload"]["method"].getStr == "redact/run")
  var found = false
  for path in walkFiles(stateDir / "kernel.db*"):
    if "hunter2-on-the-bus" in readFile(path): found = true
  check("its text is not in the database files any more", not found)
  refused("forgetting needs to be told what", "say which", proc() =
    discard call(socketPath, "bus.forget", %*{}))

# One daemon a state folder, and a stopped one starts again.
block:
  let second = boot(dir / "run2" / "cerysd.sock")
  discard second.waitForExit(3000)
  check("a second daemon on the same state is refused", not second.running)
  second.close()
  check("the audit trail is whole", call(socketPath, "audit.verify", %*{})["ok"].getBool)

  process.terminate()
  check("a stop is clean", process.waitForExit(4000) == 0)
  process.close()
  check("and leaves no socket", not dir.joinPath("run", "cerysd.sock").symlinkExists and
        access(socketPath.cstring, F_OK) != 0)
  process = boot()
  process.kill()
  discard process.waitForExit()
  process.close()
  process = boot()
  check("it starts again after a crash too", process.running)
  check("with a whole audit trail", call(socketPath, "audit.verify", %*{})["ok"].getBool)
  process.terminate()
  discard process.waitForExit(4000)
  process.close()

removeDir(dir)
quit(finish())
