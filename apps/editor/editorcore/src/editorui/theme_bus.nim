## Theme events on the Cerys bus (ADR-0016).
##
## The kernel is not a theme authority: it validates the envelope and carries
## one `theme.changed` event. Publishing is best-effort, so a missing daemon
## never blocks Ctrl+T. The payload is deliberately small:
##
##   {"topic": "theme.changed",
##    "data": {"id": "...", "source": "editor", "ts": "..."}}
##
## `id` is the catalog key, not the display label. `source` lets a receiver
## ignore its own echo and show provenance. No capability, no receipt, no
## audit trail entry: this is a UI preference.

import std/[json]
import ./kernelclient

const ThemeTopic* = "theme.changed"

type
  ThemeEvent* = object
    id*: string
    source*: string
    ts*: string

proc publishThemeChange*(theme, source: string, socket = ""): bool =
  try:
    let client = newClient(socket)
    let envelope = %*{
      "id": newUlid(),
      "ts": nowIso(),
      "from": "editor",
      "to": "broadcast",
      "kind": "event",
      "task": {"id": newUlid(), "parent": nil},
      "capability": nil,
      "payload": {
        "topic": ThemeTopic,
        "data": {"id": theme, "source": source, "ts": nowIso()}
      }
    }
    discard client.call("bus.publish", %*{"envelope": envelope}, timeoutMs = 1500)
    true
  except CatchableError:
    false

proc startThemeCursor*(socket = ""): int64 =
  try:
    let client = newClient(socket)
    let status = client.call("app.status", %*{}, timeoutMs = 1500)
    if status.kind == JObject and status.hasKey("last_seq"):
      return status["last_seq"].getBiggestInt(0)
    -1
  except CatchableError:
    -1

proc pollThemeChange*(cursor: var int64, to = "editor",
                      socket = ""): seq[ThemeEvent] =
  if cursor < 0: return
  try:
    let client = newClient(socket)
    let page = client.call("bus.poll", %*{
      "to": to, "after": cursor, "limit": 100, "wait_ms": 0
    }, timeoutMs = 1500)
    if page.kind != JObject: return
    if page.hasKey("cursor"):
      cursor = page["cursor"].getBiggestInt(cursor)
    let messages = page{"messages"}
    if messages == nil or messages.kind != JArray: return
    for message in messages:
      if message.kind != JObject or message{"kind"}.getStr != "event":
        continue
      let payload = message{"payload"}
      if payload == nil or payload.kind != JObject or
          payload{"topic"}.getStr != ThemeTopic:
        continue
      if message{"from"}.getStr == to: continue
      let data = payload{"data"}
      if data == nil or data.kind != JObject or data{"id"}.kind != JString:
        continue
      result.add ThemeEvent(
        id: data{"id"}.getStr,
        source: data{"source"}.getStr(""),
        ts: data{"ts"}.getStr(""))
  except CatchableError:
    discard
