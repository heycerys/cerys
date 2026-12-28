## Cerys Desktop contract validator runtime (Nim).
##
## Mirrors `contracts/runtime/python/validator.py` over the same JSON Schema
## subset. Both runtimes are exercised by the contract fixtures; behaviour is
## deliberately kept small and identical.
##
## Supported: type, enum, const, properties, required, additionalProperties,
## items, minItems, maxItems, uniqueItems, minLength, maxLength, minimum,
## maximum, pattern, allOf, anyOf, oneOf, if/then/else, $ref, $defs.
## `format` is documentation only; unknown keywords are ignored.

import std/[algorithm, json, os, strutils, tables]

import ./patterns

type
  ContractError* = object of CatchableError
    errors*: seq[string]

const maxErrors = 50

var
  schemaDirOverride: string
  schemaCache = initTable[string, JsonNode]()
  patternCache = initTable[string, Pattern]()

proc findContractsDir(): string =
  ## Look for contracts/v0 walking up from the working directory.
  var dir = getCurrentDir()
  while dir.len > 0 and dir != "/":
    let candidate = dir / "contracts" / "v0"
    if dirExists(candidate):
      return candidate
    let parent = parentDir(dir)
    if parent == dir:
      break
    dir = parent
  raise newException(ContractError, "contracts/v0 not found (set CERYS_APP_CONTRACTS_DIR)")

proc contractsDir*(): string =
  if schemaDirOverride.len > 0:
    return schemaDirOverride
  let env = getEnv("CERYS_APP_CONTRACTS_DIR")
  if env.len > 0:
    return env
  result = findContractsDir()

proc useContractsDir*(dir: string) =
  schemaDirOverride = dir
  schemaCache.clear()

proc loadSchema*(name: string): JsonNode =
  var file = name
  if not file.endsWith(".json"):
    file.add(".schema.json")
  if schemaCache.hasKey(file):
    return schemaCache[file]
  let path = contractsDir() / file
  if not fileExists(path):
    raise newException(ContractError, "schema file not found: " & path)
  let parsed = try: parseFile(path)
               except JsonParsingError as e:
                 raise newException(ContractError, "schema is not valid JSON: " & e.msg)
  schemaCache[file] = parsed
  parsed

proc pointerLookup(root: JsonNode, pointer: string): JsonNode =
  result = root
  if pointer.len == 0:
    return
  for raw in pointer.strip(chars = {'/'}).split('/'):
    let token = raw.replace("~1", "/").replace("~0", "~")
    if result.kind != JObject or not result.hasKey(token):
      raise newException(ContractError, "unresolvable $ref: " & pointer)
    result = result[token]

proc resolveRef*(reference: string, root: JsonNode): tuple[target: JsonNode, document: JsonNode] =
  ## Resolve a JSON Reference. Pointer fragments always resolve from a
  ## document root, never from the current subschema.
  let hashAt = reference.find('#')
  let filePart = if hashAt >= 0: reference[0 ..< hashAt] else: reference
  let pointer = if hashAt >= 0: reference[hashAt + 1 .. ^1] else: ""
  let document = if filePart.len > 0: loadSchema(filePart) else: root
  (pointerLookup(document, pointer), document)

proc canonicalJson*(node: JsonNode): string =
  ## Deterministic rendering: sorted object keys, no whitespace.
  case node.kind
  of JObject:
    var pairs: seq[string]
    for key, value in node.pairs:
      pairs.add(escapeJson(key) & ":" & canonicalJson(value))
    pairs.sort()
    "{" & pairs.join(",") & "}"
  of JArray:
    var items: seq[string]
    for item in node.items:
      items.add(canonicalJson(item))
    "[" & items.join(",") & "]"
  of JString:
    escapeJson(node.getStr)
  else:
    $node

proc typeOk(node: JsonNode, name: string): bool =
  case name
  of "object": node.kind == JObject
  of "array": node.kind == JArray
  of "string": node.kind == JString
  of "integer": node.kind == JInt
  of "number": node.kind == JInt or node.kind == JFloat
  of "boolean": node.kind == JBool
  of "null": node.kind == JNull
  else: false

proc typeLabel(node: JsonNode): string =
  case node.kind
  of JObject: "object"
  of JArray: "array"
  of JString: "string"
  of JInt, JFloat: "number"
  of JBool: "boolean"
  of JNull: "null"

proc jsonEqual(a, b: JsonNode): bool =
  canonicalJson(a) == canonicalJson(b)

type Validator = object
  errors: seq[string]

proc fail(v: var Validator, path, message: string) =
  if v.errors.len < maxErrors:
    v.errors.add((if path.len > 0: path else: "$") & ": " & message)

proc check(v: var Validator, node: JsonNode, schema: JsonNode, path: string, root: JsonNode)

proc subValid(v: var Validator, node, schema: JsonNode, path: string, root: JsonNode): bool =
  var probe = Validator()
  probe.check(node, schema, path, root)
  probe.errors.len == 0

proc check(v: var Validator, node: JsonNode, schema: JsonNode, path: string, root: JsonNode) =
  if v.errors.len >= maxErrors:
    return
  if schema.kind != JObject:
    return
  let document = if root.isNil: schema else: root

  if schema.hasKey("$ref"):
    let (target, doc) = resolveRef(schema["$ref"].getStr, document)
    v.check(node, target, path, doc)
    return

  if schema.hasKey("const") and not jsonEqual(node, schema["const"]):
    v.fail(path, "must equal " & $schema["const"])
    return

  if schema.hasKey("enum"):
    var matched = false
    for option in schema["enum"].items:
      if jsonEqual(node, option):
        matched = true
        break
    if not matched:
      v.fail(path, "must be one of " & $schema["enum"])
      return

  if schema.hasKey("type"):
    var names: seq[string]
    let t = schema["type"]
    if t.kind == JString:
      names.add(t.getStr)
    else:
      for item in t.items:
        names.add(item.getStr)
    var ok = false
    for name in names:
      if typeOk(node, name):
        ok = true
        break
    if not ok:
      v.fail(path, "expected " & names.join("/") & ", got " & typeLabel(node))
      return

  if schema.hasKey("allOf"):
    for sub in schema["allOf"].items:
      v.check(node, sub, path, document)

  if schema.hasKey("anyOf"):
    var ok = false
    for sub in schema["anyOf"].items:
      if v.subValid(node, sub, path, document):
        ok = true
        break
    if not ok:
      v.fail(path, "does not match anyOf")

  if schema.hasKey("oneOf"):
    var count = 0
    for sub in schema["oneOf"].items:
      if v.subValid(node, sub, path, document):
        inc count
    if count != 1:
      v.fail(path, "must match exactly one oneOf branch (matched " & $count & ")")

  if schema.hasKey("if"):
    let branch = if v.subValid(node, schema["if"], path, document): "then" else: "else"
    if schema.hasKey(branch):
      v.check(node, schema[branch], path, document)

  case node.kind
  of JString:
    if schema.hasKey("minLength") and node.getStr.len < schema["minLength"].getInt:
      v.fail(path, "shorter than minLength " & $schema["minLength"].getInt)
    if schema.hasKey("maxLength") and node.getStr.len > schema["maxLength"].getInt:
      v.fail(path, "longer than maxLength " & $schema["maxLength"].getInt)
    if schema.hasKey("pattern"):
      let patternText = schema["pattern"].getStr
      if not patternCache.hasKey(patternText):
        try:
          patternCache[patternText] = compilePattern(patternText)
        except PatternError as e:
          raise newException(ContractError, "bad schema pattern " & patternText & ": " & e.msg)
      if not node.getStr.matches(patternCache[patternText]):
        v.fail(path, "does not match pattern " & patternText)
  of JInt, JFloat:
    if schema.hasKey("minimum") and node.getFloat < schema["minimum"].getFloat:
      v.fail(path, "less than minimum " & $schema["minimum"])
    if schema.hasKey("maximum") and node.getFloat > schema["maximum"].getFloat:
      v.fail(path, "greater than maximum " & $schema["maximum"])
  of JArray:
    if schema.hasKey("minItems") and node.len < schema["minItems"].getInt:
      v.fail(path, "fewer than minItems " & $schema["minItems"].getInt)
    if schema.hasKey("maxItems") and node.len > schema["maxItems"].getInt:
      v.fail(path, "more than maxItems " & $schema["maxItems"].getInt)
    if schema.hasKey("uniqueItems") and schema["uniqueItems"].getBool:
      for i in 0 ..< node.len:
        for j in 0 ..< i:
          if jsonEqual(node[i], node[j]):
            v.fail(path & "[" & $i & "]", "duplicate item (uniqueItems)")
            break
    if schema.hasKey("items") and schema["items"].kind == JObject:
      for i in 0 ..< node.len:
        v.check(node[i], schema["items"], path & "[" & $i & "]", document)
  of JObject:
    if schema.hasKey("required"):
      for name in schema["required"].items:
        if not node.hasKey(name.getStr):
          v.fail(path, "missing required property '" & name.getStr & "'")
    let props = if schema.hasKey("properties"): schema["properties"] else: newJObject()
    for name, sub in props.pairs:
      if node.hasKey(name):
        v.check(node[name], sub, path & "." & name, document)
    let extra = if schema.hasKey("additionalProperties"): schema["additionalProperties"] else: newJBool(true)
    if extra.kind == JBool and not extra.getBool:
      for name in node.keys:
        if not props.hasKey(name):
          v.fail(path, "unexpected property '" & name & "'")
    elif extra.kind == JObject:
      for name, item in node.pairs:
        if not props.hasKey(name):
          v.check(item, extra, path & "." & name, document)
  else:
    discard

proc validateNode*(node: JsonNode, schema: JsonNode, root: JsonNode = nil) =
  var v = Validator()
  v.check(node, schema, "", (if root.isNil: schema else: root))
  if v.errors.len > 0:
    var error = newException(ContractError, v.errors.join("; "))
    error.errors = v.errors
    raise error

proc validate*(instance: JsonNode, schemaName: string) =
  validateNode(instance, loadSchema(schemaName))

proc validateDef*(instance: JsonNode, schemaName: string, pointer = "") =
  let root = loadSchema(schemaName)
  validateNode(instance, pointerLookup(root, pointer), root)
