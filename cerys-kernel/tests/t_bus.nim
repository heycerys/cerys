import std/[json, os]

import cerys_kernel/[bus, db, timefmt, ulid]

import ./helpers

let dir = tempDir("bus")
let database = openDb(dir / "bus.db")
let messageBus = openBus(database)

let taskId = newUlid()
let request = newEnvelope("editor", "plugin:example", "request", taskId,
                          payload = %*{"method": "tool/run", "params": %*{"target": "example.com"}})
let seq1 = messageBus.publish(request)
check("publish returns sequence", seq1 == 1)
check("count is one", messageBus.count() == 1)

let stored = messageBus.get(request["id"].getStr)
check("get round-trips id", stored["id"].getStr == request["id"].getStr)
check("get round-trips from", stored["from"].getStr == "editor")
check("get keeps null parent", stored["task"]["parent"].kind == JNull)
check("payload survives", stored["payload"]["params"]["target"].getStr == "example.com")

# Addressed messages and broadcasts.
let response = newEnvelope("plugin:example", "editor", "response", taskId,
                           payload = %*{"ok": true}, parent = request["id"].getStr)
discard messageBus.publish(response)
let event = newEnvelope("cerys", "broadcast", "event", taskId,
                        payload = %*{"topic": "theme.changed", "data": %*{"theme": "moonsilk"}})
discard messageBus.publish(event)

let forEditor = messageBus.fetch("editor")
check("editor sees its response", forEditor.len == 2, $forEditor.len)
check("editor sees broadcast but not own",
      forEditor[1]["from"].getStr == "cerys" and
      forEditor[1]["to"].getStr == "broadcast")
check("poll after cursor", messageBus.fetch("editor", afterSeq = seq1).len == 2)
check("other actor sees broadcast only", messageBus.fetch("cerys-kernel").len == 1)
check("recipient does not receive own broadcast",
      messageBus.fetch("cerys").len == 0)

# Task view.
check("task view has three", messageBus.fetchTask(taskId).len == 3)
check("replay from zero", messageBus.replay(0).len == 3)
check("last seq", messageBus.lastSeq() == 3)

# Validation and uniqueness.
var bad = request
bad["kind"] = %"nonsense"
checkRaises("rejects unknown kind", proc() = discard messageBus.publish(bad))

var duplicate = request
duplicate["id"] = %request["id"].getStr
checkRaises("rejects duplicate id", proc() = discard messageBus.publish(duplicate))

var noTask = request
noTask.delete("task")
checkRaises("rejects missing task", proc() = discard messageBus.publish(noTask))

check("bad envelope did not append", messageBus.count() == 3)

# `capability` is optional in the v0 bus schema; an envelope that omits it
# must still append and round-trip as null (found by the P5.0 smoke test).
var noCapability = newEnvelope("editor", "broadcast", "event", newUlid(),
                               payload = %*{"topic": "demo.smoke", "data": %*{}})
noCapability.delete("capability")
discard messageBus.publish(noCapability)
let storedNoCapability = messageBus.get(noCapability["id"].getStr)
check("capability is optional", storedNoCapability["capability"].kind == JNull)
check("optional capability appended", messageBus.count() == 4)

# Limits and ordering.
let limited = messageBus.replay(0, limit = 2)
check("limit honoured", limited.len == 2)
check("ordered by seq", limited[0]["id"].getStr == request["id"].getStr)

database.closeDb()
removeDir(dir)
quit(finish())
