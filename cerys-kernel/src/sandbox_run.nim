## sandbox-run — JSON in, JSON out harness for the sandbox.
##
## Used by `scripts/sandbox-parity.py` and by operators who need one contained run
## without speaking RPC yet. The config object matches `SandboxResult` inputs:
##
##   {"command": ["/bin/echo", "hi"], "timeout": 5, "cwd": "/tmp",
##    "env": {"KEY": "value"}, "limits": {"memory_mb": 64},
##    "allow_network": false, "stdin_text": null}
##
## Prints one `SandboxResult` object on stdout. Exit status is 0 when the runner
## itself completed (whatever the child's exit code), 2 on a config error.

import std/[json, os]

import cerys_kernel/sandbox

proc fail(message: string) =
  stderr.writeLine("sandbox-run: " & message)
  quit(2)

proc field(node: JsonNode, name: string): JsonNode =
  if node != nil and node.kind == JObject and node.hasKey(name):
    return node[name]

proc stringOr(node: JsonNode, default = ""): string =
  if node != nil and node.kind == JString:
    node.getStr
  else:
    default

proc floatOr(node: JsonNode, default: float): float =
  if node != nil:
    if node.kind == JFloat:
      return node.getFloat
    if node.kind == JInt:
      return float(node.getInt)
  default

proc boolOr(node: JsonNode, default: bool): bool =
  if node != nil and node.kind == JBool:
    node.getBool
  else:
    default

proc parseConfig(text: string): JsonNode =
  try:
    result = parseJson(text)
  except JsonParsingError as error:
    fail("invalid JSON: " & error.msg)
  if result.kind != JObject:
    fail("config must be a JSON object")

proc commandOf(node: JsonNode): seq[string] =
  if node == nil or node.kind != JArray:
    fail("command must be an array of strings")
  for item in node:
    if item.kind != JString:
      fail("command must be an array of strings")
    result.add(item.getStr)

proc main() =
  var input = ""
  if paramCount() == 0 or paramStr(1) == "-":
    input = stdin.readAll()
  elif paramStr(1) in ["--help", "-h"]:
    echo "usage: sandbox-run [JSON|-]"
    quit(0)
  elif paramStr(1) == "--version":
    echo "sandbox-run 0.1.0"
    quit(0)
  else:
    input = paramStr(1)

  let config = parseConfig(input)
  let command = commandOf(field(config, "command"))
  let envNode = field(config, "env")
  let stdinNode = field(config, "stdin_text")
  let stdinProvided = stdinNode != nil and stdinNode.kind != JNull
  let result = run(
    command = command,
    timeout = floatOr(field(config, "timeout"), 60.0),
    cwd = stringOr(field(config, "cwd")),
    env = envNode,
    limits = limitsFromJson(field(config, "limits")),
    allowNetwork = boolOr(field(config, "allow_network"), false),
    stdinText = (if stdinProvided: stringOr(stdinNode) else: ""),
    stdinProvided = stdinProvided)

  stdout.writeLine($result.resultToJson())

when isMainModule:
  try:
    main()
  except CatchableError as error:
    fail(error.msg)
