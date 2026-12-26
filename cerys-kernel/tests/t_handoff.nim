import std/[json, os, strutils]

import cerys_kernel/[approvals, audit, db, handoff, policy, sodium, ulid]

import ./helpers, ./receipts

let dir = tempDir("handoff")
let database = openDb(dir / "handoff.db")
let owner = newKeypair()
let store = openPolicy(database)
store.addIssuer("human:owner", owner.publicKey)
let trail = openAudit(database, dir / "audit")
let approvalStore = openApprovals(database, store, trail)

proc approvedRun(command: seq[string], subject = "cerys",
                 capability = newJNull(),
                 env = newJObject()): tuple[request, receipt: JsonNode] =
  ## Request + human approval for exactly `command` and `env`.
  let task = newUlid()
  let capabilityId =
    if capability != nil and capability.kind == JObject:
      capability{"id"}.getStr("")
    elif capability != nil and capability.kind == JString:
      capability.getStr
    else:
      ""
  let request = approvalStore.request(task, "exec", execResource(command, env), subject,
                                      capability = capabilityId, note = "test run")
  let receipt = signReceipt(owner.secretKey, "human:owner", request)
  discard approvalStore.grant(receipt)
  (request, receipt)

proc expectError(name: string, body: proc(), fragment: string) =
  try:
    body()
    check(name, false, "expected an error")
  except CatchableError as e:
    check(name, fragment in e.msg, e.msg)

# -- a real, approved, sandboxed run ---------------------------------------

let command = @["/bin/echo", "handoff"]
let (request, receipt) = approvedRun(command)
let ran = runReceipted(approvalStore, receipt["id"].getStr, request["task"].getStr, command,
                       subject = "cerys", allowNetwork = true)
check("approved run is allowed", ran["allowed"].getBool, $ran)
check("run returns the bound resource", ran["resource"].getStr == execResource(command))
check("run executes the command", ran["result"]["returncode"].getInt == 0,
      $ran["result"]["stderr"])
check("run captures stdout", ran["result"]["stdout"].getStr == "handoff\n",
      $ran["result"]["stdout"])

let reused = runReceipted(approvalStore, receipt["id"].getStr, request["task"].getStr,
                          command, subject = "cerys", allowNetwork = true)
check("a used receipt cannot run again", not reused["allowed"].getBool and
      "already used" in reused["reason"].getStr, $reused{"reason"})

# -- the argv is the resource ----------------------------------------------

let (otherRequest, otherReceipt) = approvedRun(@["/bin/echo", "approved"])
let swapped = runReceipted(approvalStore, otherReceipt["id"].getStr,
                           otherRequest["task"].getStr,
                           @["/bin/sh", "-c", "id"], subject = "cerys", allowNetwork = true)
check("a receipt cannot run a different argv", not swapped["allowed"].getBool and
      "different" in swapped["reason"].getStr, $swapped{"reason"})

# -- the environment is bound too -------------------------------------------

let envCommand = @["/bin/sh", "-c", "printf %s \"$MODE\""]
let (envRequest, envReceipt) = approvedRun(envCommand, env = %*{"MODE": "one"})
let wrongEnv = runReceipted(approvalStore, envReceipt["id"].getStr,
                            envRequest["task"].getStr, envCommand,
                            subject = "cerys", allowNetwork = true,
                            env = %*{"MODE": "two"})
check("a receipt cannot run with a different environment",
      not wrongEnv["allowed"].getBool and "different" in wrongEnv["reason"].getStr,
      $wrongEnv)
let rightEnv = runReceipted(approvalStore, envReceipt["id"].getStr,
                            envRequest["task"].getStr, envCommand,
                            subject = "cerys", allowNetwork = true,
                            env = %*{"MODE": "one"})
check("the approved environment runs", rightEnv["allowed"].getBool, $rightEnv)
check("the environment reaches the command",
      rightEnv["allowed"].getBool and rightEnv["result"]["stdout"].getStr == "one",
      $rightEnv)

# -- capability plus receipt ------------------------------------------------

let capCommand = @["/bin/echo", "twice"]
let capResource = execResource(capCommand)
let token = issueToken(owner.secretKey, "human:owner", "cerys", "exec", capResource,
                       expires = "2999-01-01T00:00:00Z", uses = 1)
let (capRequest, capReceipt) = approvedRun(capCommand, capability = token)
let capRun = runReceipted(approvalStore, capReceipt["id"].getStr,
                          capRequest["task"].getStr, capCommand,
                          subject = "cerys", capability = token, allowNetwork = true)
check("receipt + capability allowed", capRun["allowed"].getBool, $capRun)
check("capability path still runs",
      capRun["allowed"].getBool and capRun["result"]["returncode"].getInt == 0,
      $capRun)

let wrongSubject = issueToken(owner.secretKey, "human:owner", "plugin:other", "exec",
                              capResource, expires = "2999-01-01T00:00:00Z")
let (wsRequest, wsReceipt) = approvedRun(capCommand, capability = wrongSubject)
let wsRun = runReceipted(approvalStore, wsReceipt["id"].getStr,
                         wsRequest["task"].getStr, capCommand,
                         subject = "cerys", capability = wrongSubject, allowNetwork = true)
check("capability bound to another subject is denied", not wsRun["allowed"].getBool and
      "capability" in wsRun["reason"].getStr, $wsRun{"reason"})
check("a capability denial does not consume the receipt",
      approvalStore.getReceipt(wsReceipt["id"].getStr)["used_at"].kind == JNull)

let (boundRequest, boundReceipt) = approvedRun(capCommand, capability = token)
let missingCap = runReceipted(approvalStore, boundReceipt["id"].getStr,
                              boundRequest["task"].getStr, capCommand,
                              subject = "cerys", allowNetwork = true)
check("a capability-bound receipt needs its capability", not missingCap["allowed"].getBool,
      $missingCap{"reason"})

# -- failure modes are still audited and still consume ---------------------

let (timeoutRequest, timeoutReceipt) = approvedRun(@["/bin/sleep", "2"])
let timed = runReceipted(approvalStore, timeoutReceipt["id"].getStr,
                         timeoutRequest["task"].getStr, @["/bin/sleep", "2"],
                         subject = "cerys", timeout = 0.2, allowNetwork = true)
check("timeout still reports the sandbox result", timed["allowed"].getBool)
check("timeout is marked", timed["result"]["timed_out"].getBool,
      $timed["result"])

let (missingRequest, missingReceipt) = approvedRun(@["/no/such/program"])
let missing = runReceipted(approvalStore, missingReceipt["id"].getStr,
                           missingRequest["task"].getStr, @["/no/such/program"],
                           subject = "cerys", allowNetwork = true)
check("missing command exits 127", missing["result"]["returncode"].getInt == 127,
      $missing["result"])

let (unknownRequest, unknownReceipt) = approvedRun(@["/bin/echo", "never"])
let unknown = runReceipted(approvalStore, newUlid(), unknownRequest["task"].getStr,
                           @["/bin/echo", "never"], subject = "cerys", allowNetwork = true)
check("unknown receipt is denied", not unknown["allowed"].getBool and
      "unknown" in unknown["reason"].getStr, $unknown{"reason"})

expectError("empty command rejected",
            proc () = discard runReceipted(approvalStore, unknownReceipt["id"].getStr,
                                           unknownRequest["task"].getStr, @[]),
            "non-empty")
expectError("empty program rejected",
            proc () = discard runReceipted(approvalStore, unknownReceipt["id"].getStr,
                                           unknownRequest["task"].getStr, @["", "x"]),
            "program name")
expectError("NUL argument rejected",
            proc () = discard runReceipted(approvalStore, unknownReceipt["id"].getStr,
                                           unknownRequest["task"].getStr,
                                           @["/bin/echo", "a\0b"]),
            "NUL")

# -- audit -----------------------------------------------------------------

let verified = verify(trail.dir)
check("audit chain verifies after runs", verified.ok, verified.error)
var runs, denials = 0
for entry in trail.entries(limit = 1000):
  if entry["action"].getStr == "task.run":
    if entry["decision"].getStr == "allow": inc runs
    elif entry["decision"].getStr == "deny": inc denials
check("audit records successful runs", runs >= 2)
check("audit records refused runs", denials >= 2)

database.closeDb()
removeDir(dir)
quit(finish())
