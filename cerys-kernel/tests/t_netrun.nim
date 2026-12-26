## `task.run_net` (ADR-0013): refusal-first coverage of the one network path.
##
## The kernel must refuse before it spends a receipt, a token use or a child
## process. Every refusal is audited with hashes only; only a fully proven run
## reaches the sandbox with `allowNetwork = true`, and it uses a stub command.

import std/[algorithm, json, os, strutils]

import cerys_kernel/[approvals, audit, db, handoff, policy, sodium, ulid]

import ./helpers, ./receipts

let dir = tempDir("netrun")
let database = openDb(dir / "netrun.db")
let owner = newKeypair()
let store = openPolicy(database)
store.addIssuer("human:owner", owner.publicKey)
let trail = openAudit(database, dir / "audit")
let approvalStore = openApprovals(database, store, trail)

const
  Subject = "plugin:example"
  Rate = "10/min"
  Command = @["/bin/echo", "net-ok"]

proc scopeNode(value = "example.com", includeSubdomains = true): JsonNode =
  %*{"kind": "domain", "value": value,
     "include_subdomains": includeSubdomains}

proc netApproval(command = Command, egress = @["crt.sh:443"], rate = Rate,
                 scope: JsonNode = nil, subject = Subject,
                 env = newJObject(), decision = "approved"):
                tuple[request, receipt: JsonNode] =
  ## Request + human signature for exactly this network declaration.
  let chosenScope = if scope == nil: scopeNode() else: scope
  let task = newUlid()
  let resource = netResource(command, env, egress, rate, chosenScope)
  let request = approvalStore.request(task, "net.outbound", resource, subject,
                                     note = "net test")
  let receipt = signReceipt(owner.secretKey, "human:owner", request,
                            decision = decision)
  discard approvalStore.grant(receipt)
  (request, receipt)

proc mintToken(subject = Subject, resource = "crt.sh:443", uses = 1,
               expires = "2999-01-01T00:00:00Z", rate = "",
               action = "net.outbound"): JsonNode =
  issueToken(owner.secretKey, "human:owner", subject, action, resource,
             expires = expires, uses = uses, rate = rate)

proc runNet(receiptId, task: string, command = Command,
            egress = @["crt.sh:443"], rate = Rate, scope: JsonNode = nil,
            tokens: seq[JsonNode], subject = Subject,
            env = newJObject()): JsonNode =
  let chosenScope = if scope == nil: scopeNode() else: scope
  runReceiptedNet(approvalStore, receiptId, task, command, egress, rate,
                  chosenScope, tokens, subject, env = env, timeout = 20.0,
                  ledgerDir = dir / "egress")

proc refused(name: string, run: JsonNode, fragment: string) =
  check(name, not run["allowed"].getBool and fragment in run["reason"].getStr,
        $run)

proc receiptUnused(receipt: JsonNode): bool =
  approvalStore.getReceipt(receipt["id"].getStr)["used_at"].kind == JNull

proc ledgerRows(): seq[JsonNode] =
  let root = dir / "egress"
  if not dirExists(root):
    return
  for kind, path in walkDir(root):
    if kind != pcFile:
      continue
    for line in readFile(path).splitLines:
      if line.strip().len > 0:
        result.add(parseJson(line))

# -- receipt: missing, denied, wrong action --------------------------------

let orphan = runNet(newUlid(), newUlid(), tokens = @[mintToken()])
refused("unknown receipt is refused", orphan, "unknown approval receipt")

let (deniedRequest, deniedReceipt) = netApproval(decision = "denied")
let deniedRun = runNet(deniedReceipt["id"].getStr, deniedRequest["task"].getStr,
                       tokens = @[mintToken()])
refused("a denied receipt is refused", deniedRun, "did not approve")

let actionTask = newUlid()
let actionResource = netResource(Command, newJObject(), @["crt.sh:443"], Rate,
                                 scopeNode())
let execRequest = approvalStore.request(actionTask, "exec", actionResource,
                                        Subject, note = "wrong action")
let execReceipt = signReceipt(owner.secretKey, "human:owner", execRequest)
discard approvalStore.grant(execReceipt)
let wrongAction = runNet(execReceipt["id"].getStr, actionTask,
                         tokens = @[mintToken()])
refused("a receipt for another action cannot open egress", wrongAction,
        "different task, action or resource")

# -- the receipt binds the whole declaration -------------------------------

let (commandRequest, commandReceipt) = netApproval(command = @["/bin/echo", "approved"])
let swapped = runNet(commandReceipt["id"].getStr, commandRequest["task"].getStr,
                     command = @["/bin/echo", "other"], tokens = @[mintToken()])
refused("a receipt cannot run a different argv", swapped,
        "different task, action or resource")
check("a refused command does not spend the receipt", receiptUnused(commandReceipt))

let (envRequest, envReceipt) = netApproval(env = %*{"MODE": "one"})
let wrongEnv = runNet(envReceipt["id"].getStr, envRequest["task"].getStr,
                      tokens = @[mintToken()], env = %*{"MODE": "two"})
refused("a receipt cannot run with a different environment", wrongEnv,
        "different task, action or resource")

let (egressRequest, egressReceipt) = netApproval(egress = @["crt.sh:443"])
let wider = runNet(egressReceipt["id"].getStr, egressRequest["task"].getStr,
                   egress = @["crt.sh:443", "cloudflare-dns.com:443"],
                   tokens = @[mintToken(),
                              mintToken(resource = "cloudflare-dns.com:443")])
refused("a receipt cannot add an egress endpoint", wider,
        "different task, action or resource")

let (rateRequest, rateReceipt) = netApproval(rate = "10/min")
let looser = runNet(rateReceipt["id"].getStr, rateRequest["task"].getStr,
                    rate = "100/min", tokens = @[mintToken()])
refused("a receipt cannot loosen the rate", looser,
        "different task, action or resource")

let (scopeRequest, scopeReceipt) = netApproval(scope = scopeNode("example.com", true))
let widerScope = runNet(scopeReceipt["id"].getStr, scopeRequest["task"].getStr,
                        scope = scopeNode("example.com", false),
                        tokens = @[mintToken()])
refused("a receipt cannot change the scope", widerScope,
        "different task, action or resource")

# -- tokens: coverage, subject, action, expiry, uses -----------------------

let (coverRequest, coverReceipt) = netApproval(
  egress = @["crt.sh:443", "cloudflare-dns.com:443"])
let uncovered = runNet(coverReceipt["id"].getStr, coverRequest["task"].getStr,
                       egress = @["crt.sh:443", "cloudflare-dns.com:443"],
                       tokens = @[mintToken(resource = "crt.sh:443")])
refused("an uncovered egress endpoint is refused", uncovered,
        "not covered by a capability token")
check("an uncovered egress does not spend the receipt", receiptUnused(coverReceipt))

let (subjectRequest, subjectReceipt) = netApproval()
let wrongSubject = runNet(subjectReceipt["id"].getStr, subjectRequest["task"].getStr,
                          tokens = @[mintToken(subject = "cerys")])
refused("a token for another subject is refused", wrongSubject,
        "token is for a different subject")
check("a wrong-subject token does not spend the receipt",
      receiptUnused(subjectReceipt))

let (actionTokenRequest, actionTokenReceipt) = netApproval()
let wrongActionToken = runNet(actionTokenReceipt["id"].getStr,
                              actionTokenRequest["task"].getStr,
                              tokens = @[mintToken(action = "exec")])
refused("a token for another action is refused", wrongActionToken,
        "token is for a different action")

let (expiredRequest, expiredReceipt) = netApproval()
let expired = runNet(expiredReceipt["id"].getStr, expiredRequest["task"].getStr,
                     tokens = @[mintToken(expires = "2020-01-01T00:00:00Z")])
refused("an expired token is refused", expired, "capability expired")

let spentToken = mintToken(uses = 1)
discard approvalStore.policy.check(spentToken, Subject, "net.outbound",
                                   "crt.sh:443")
let (spentRequest, spentReceipt) = netApproval()
let overUsed = runNet(spentReceipt["id"].getStr, spentRequest["task"].getStr,
                      tokens = @[spentToken])
refused("an exhausted token is refused", overUsed, "capability uses exhausted")

# -- tokens: no wildcard, no duplicate, no surplus -------------------------

let (wildRequest, wildReceipt) = netApproval()
let wildcard = runNet(wildReceipt["id"].getStr, wildRequest["task"].getStr,
                      tokens = @[mintToken(resource = "*.crt.sh:443")])
refused("a wildcard token is refused", wildcard, "wildcard")

let (dupRequest, dupReceipt) = netApproval()
let duplicate = runNet(dupReceipt["id"].getStr, dupRequest["task"].getStr,
                       tokens = @[mintToken(), mintToken()])
refused("duplicate tokens for one endpoint are refused", duplicate,
        "duplicate capability token")
check("a duplicate refusal does not spend the receipt", receiptUnused(dupReceipt))

let (surplusRequest, surplusReceipt) = netApproval()
let surplus = runNet(surplusReceipt["id"].getStr, surplusRequest["task"].getStr,
                     tokens = @[mintToken(),
                                mintToken(resource = "evil.example:443")])
refused("a token for an undeclared endpoint is refused", surplus,
        "undeclared endpoint")

# -- a refusal spends neither the receipt nor the token --------------------

let reusable = mintToken(uses = 1)
let (reuseRequest, reuseReceipt) = netApproval()
let duplicateReuse = runNet(reuseReceipt["id"].getStr,
                            reuseRequest["task"].getStr,
                            tokens = @[reusable, mintToken()])
refused("a duplicate token set is refused before spending", duplicateReuse,
        "duplicate capability token")
check("a token survives a refused run",
      approvalStore.policy.inspect(reusable, Subject, "net.outbound",
                                   "crt.sh:443").allowed)
check("every refusal leaves no egress ledger row", ledgerRows().len == 0)

# -- one stub command runs only after every check passes -------------------

let second = mintToken(resource = "cloudflare-dns.com:443", uses = 1)
let (okRequest, okReceipt) = netApproval(
  egress = @["crt.sh:443", "cloudflare-dns.com:443"])
let ran = runNet(okReceipt["id"].getStr, okRequest["task"].getStr,
                 egress = @["crt.sh:443", "cloudflare-dns.com:443"],
                 tokens = @[reusable, second])
check("a fully proven run is allowed", ran["allowed"].getBool, $ran)
check("the stub command runs", ran["allowed"].getBool and
      ran["result"]["returncode"].getInt == 0, $ran{"result"})
check("the stub stdout is returned", ran["allowed"].getBool and
      ran["result"]["stdout"].getStr == "net-ok\n", $ran{"result"})
check("the successful run spends the receipt", not receiptUnused(okReceipt))
let reusedToken = approvalStore.policy.inspect(reusable, Subject, "net.outbound",
                                               "crt.sh:443")
check("the successful run spends each token",
      not reusedToken.allowed and "exhausted" in reusedToken.reason,
      reusedToken.reason)

let ledger = ledgerRows()
var ledgerDestinations: seq[string]
for row in ledger:
  ledgerDestinations.add(row["destination"].getStr)
  check("the ledger records the run purpose",
        row["purpose"].getStr == "kernel.task.run_net", $row)
  check("the ledger records the conservative class",
        row["data_class"].getStr == "private", $row)
  check("the ledger records the task and receipt",
        row["task"].getStr == okRequest["task"].getStr and
        row["receipt"].getStr == okReceipt["id"].getStr, $row)
  check("the ledger records a successful outcome",
        row["outcome"].getStr == "ok", $row)
ledgerDestinations.sort()
check("one ledger row per declared endpoint",
      ledgerDestinations == @["cloudflare-dns.com:443", "crt.sh:443"],
      $ledgerDestinations)
var ledgerText = ""
for kind, path in walkDir(dir / "egress"):
  if kind == pcFile:
    ledgerText.add(readFile(path))
check("the ledger never stores the argv", "/bin/echo" notin ledgerText)
check("the ledger never stores the scope target", "example.com" notin ledgerText)

# -- audit: every path, hashes only ----------------------------------------

let verified = verify(trail.dir)
check("audit chain verifies after network runs", verified.ok, verified.error)

var allows, denials = 0
for entry in trail.entries(limit = 5000):
  if entry["action"].getStr != "task.run_net":
    continue
  if entry["decision"].getStr == "allow": inc allows
  elif entry["decision"].getStr == "deny": inc denials
check("every network refusal is audited", denials >= 15, $denials)
check("only the allowed run is an allow", allows == 1, $allows)

var auditText = ""
for kind, path in walkDir(trail.dir):
  if kind == pcFile:
    auditText.add(readFile(path))
check("audit never stores a raw egress host", "crt.sh" notin auditText)
check("audit never stores a raw scope target", "example.com" notin auditText)
check("audit never stores the raw argv", "/bin/echo" notin auditText)

database.closeDb()
removeDir(dir)
quit(finish())
