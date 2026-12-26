## Shared helpers for approval-receipt tests (not a test target itself).

import std/[json]

import cerys_kernel/[policy, sodium, timefmt, ulid]

proc signReceipt*(secretKey, approvedBy: string, request: JsonNode,
                  decision = "approved", note = "",
                  issuedAt = ""): JsonNode =
  ## Build the receipt a human client would sign for `request`.
  result = %*{
    "id": newUlid(),
    "task": request["task"].getStr,
    "action": request["action"].getStr,
    "resource": request["resource"].getStr,
    "requested_by": request["requested_by"].getStr,
    "approved_by": approvedBy,
    "decision": decision,
    "issued_at": (if issuedAt.len > 0: issuedAt else: nowIso()),
    "signature": ""
  }
  let capability = request{"capability"}
  if capability != nil and capability.kind == JString:
    result["capability"] = capability
  if note.len > 0:
    result["note"] = %note
  result["signature"] = %("ed25519:" & signDetached(bodyWithoutSignature(result), secretKey))
