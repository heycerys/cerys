#!/usr/bin/env python3
"""The redaction tool's bus adapter.

Polls the Cerys bus for ``request`` envelopes addressed to
``plugin:redact``, asks the kernel to run the exact argv the human
approved, stores the tool's JSON as an Artifact, and publishes one ``response``
envelope back to the editor (or whoever asked).

This is not an authority: ``task.run`` re-derives the resource from the argv and
consumes the human receipt. The adapter only refuses requests that are not for
its own entrypoint.

    scripts/redact-bus.py --once          # drain the current requests
    scripts/redact-bus.py                 # stay up and keep polling

The tool is ``plugins/redact``.

Privacy: the selection text travels in the bus request. Once a request has been
answered, its text is taken out of the bus database again (``bus.forget``); the
answer carries only the redacted artifact's id. The adapter never logs the text.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import cerys_app_client as mc  # noqa: E402

PLUGIN = "plugin:redact"
METHOD = "redact/run"
ENTRYPOINT = "redact.tool:run"
LIMITS = {"memory_mb": 256, "cpu_seconds": 30, "file_size_mb": 8,
          "processes": 16, "open_files": 64, "core_size_mb": 0}


def _error(message: str) -> dict:
    return {"ok": False, "error": {"code": -32000,
                                   "message": message[:2000] or "tool error"}}


def _command_ok(command: list[str]) -> bool:
    """Only the runner for this plugin, with the exact entrypoint, may run.

    The kernel still binds and consumes the receipt; this is defence in depth
    against a mis-addressed bus request. The approved shape is exactly
    ``[python, <repo>/plugins/runner.py, --root, <repo>, <entrypoint>]``.
    """
    if not (isinstance(command, list) and len(command) == 5
            and all(isinstance(part, str) and part for part in command)):
        return False
    interpreter, runner, flag, root, entrypoint = command
    return ("python" in Path(interpreter).name
            and Path(runner).is_absolute() and Path(runner).name == "runner.py"
            and Path(runner).parent.name == "plugins"
            and flag == "--root" and Path(root).is_absolute()
            and entrypoint == ENTRYPOINT)


def _publish(socket_path: str, task: str, payload: dict) -> int:
    result = mc.call(socket_path, "bus.publish", {"envelope": {
        "id": mc.new_ulid(),
        "ts": mc.now_rfc3339(),
        "from": PLUGIN,
        "to": "editor",
        "kind": "response",
        "task": {"id": task, "parent": None},
        "capability": None,
        "payload": payload,
    }})
    return int(result["seq"])


def handle(socket_path: str, envelope: dict) -> dict:
    """Run one request, forget its text, and return a small summary (never the text)."""
    try:
        return _run(socket_path, envelope)
    finally:
        try:
            mc.call(socket_path, "bus.forget", {"id": str(envelope.get("id") or "")})
        except (OSError, mc.RpcError) as exc:
            print(f"redact-bus: the request's text is still in the bus: {exc}", file=sys.stderr)


def _run(socket_path: str, envelope: dict) -> dict:
    task = str(envelope.get("task", {}).get("id", "")) if isinstance(
        envelope.get("task"), dict) else ""
    payload = envelope.get("payload") or {}
    if envelope.get("kind") != "request" or payload.get("method") != METHOD:
        return {"ok": False, "skipped": "not a redact/run request"}
    params = payload.get("params") or {}
    receipt_id = params.get("receipt_id")
    command = params.get("command")
    text = params.get("text")
    if not isinstance(receipt_id, str) or not receipt_id:
        message = "request has no receipt_id"
        seq = _publish(socket_path, task, _error(message))
        return {"ok": False, "error": message, "response_seq": seq}
    if not _command_ok(command):
        message = "request command is not the redaction runner"
        seq = _publish(socket_path, task, _error(message))
        return {"ok": False, "error": message, "response_seq": seq}
    if not isinstance(text, str) or not text:
        message = "request has no text"
        seq = _publish(socket_path, task, _error(message))
        return {"ok": False, "error": message, "response_seq": seq}

    # Byte for byte what the editor had approved (toolInput in its handoff.nim): the
    # kernel compares the hash and refuses anything else.
    stdin_text = mc.canonical_json({"request": {"mode": "redact", "text": text}})
    try:
        run = mc.call(socket_path, "task.run", {
            "receipt_id": receipt_id,
            "task": task,
            "command": command,
            "subject": PLUGIN,
            "stdin_text": stdin_text,
            "timeout": 30,
            "limits": LIMITS,
        }, timeout=45)
    except mc.RpcError as exc:
        seq = _publish(socket_path, task, _error(exc.message))
        return {"ok": False, "error": exc.message, "response_seq": seq}

    if not run.get("allowed"):
        message = str(run.get("reason", "the kernel refused the run"))
        seq = _publish(socket_path, task, _error(message))
        return {"ok": False, "error": message, "response_seq": seq}
    result = run.get("result") or {}
    if result.get("returncode") != 0:
        message = (result.get("stderr") or "").strip() or "the tool failed"
        seq = _publish(socket_path, task, _error(message))
        return {"ok": False, "error": message, "response_seq": seq}
    try:
        tool_result = json.loads(result.get("stdout") or "")
    except json.JSONDecodeError:
        message = "the tool did not return one JSON object"
        seq = _publish(socket_path, task, _error(message))
        return {"ok": False, "error": message, "response_seq": seq}
    if not tool_result.get("ok"):
        message = str(tool_result.get("error", "the tool reported an error"))
        seq = _publish(socket_path, task, _error(message))
        return {"ok": False, "error": message, "response_seq": seq}

    output = tool_result.get("result") or {}
    if not isinstance(output, dict) or not isinstance(output.get("redacted"), str):
        message = "the tool returned no redacted text"
        seq = _publish(socket_path, task, _error(message))
        return {"ok": False, "error": message, "response_seq": seq}

    content = mc.canonical_json(output)
    try:
        artifact = mc.call(socket_path, "artifact.put", {
            "content": content,
            "mime": "application/json",
            "sensitivity": output.get("sensitivity", "internal"),
            "origin": {"app": PLUGIN, "task": task,
                       "label": "redact"},
            "title": "Redaction",
        })
    except mc.RpcError as exc:
        seq = _publish(socket_path, task, _error(exc.message))
        return {"ok": False, "error": exc.message, "response_seq": seq}

    response = {"ok": True, "result": {
        "artifact": artifact,
        "changed": bool(output.get("changed")),
        "redactions": int(output.get("redactions", 0)),
    }}
    seq = _publish(socket_path, task, response)
    return {"ok": True, "task": task, "artifact": artifact["id"],
            "bytes": artifact["bytes"], "redactions": response["result"]["redactions"],
            "response_seq": seq}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cerys Desktop's redaction bus adapter")
    parser.add_argument("--socket", default=mc.discover_socket())
    parser.add_argument("--after", type=int, default=0,
                        help="bus sequence to start polling after")
    parser.add_argument("--once", action="store_true",
                        help="poll, handle what is there, then exit")
    parser.add_argument("--wait", type=float, default=0.0,
                        help="with --once, keep polling this many seconds for a request")
    parser.add_argument("--interval", type=float, default=0.25,
                        help="long-poll window in seconds (default 0.25)")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    seen: OrderedDict[str, None] = OrderedDict()      # bounded: the adapter may stay up for weeks
    max_seen = 10_000
    processed = 0
    started = time.monotonic()
    while True:
        if args.once:
            remaining = max(0.0, args.wait - (time.monotonic() - started))
            wait_ms = int(min(max(0.0, args.interval), remaining) * 1000)
        else:
            wait_ms = int(max(0.05, args.interval) * 1000)
        try:
            page = mc.poll(args.socket, PLUGIN, after=args.after,
                           limit=100, wait_ms=wait_ms)
        except mc.RpcError as exc:
            print(f"redact-bus: {exc.message}", file=sys.stderr)
            return 1
        for envelope in page.get("messages", []):
            envelope_id = str(envelope.get("id", ""))
            if not envelope_id or envelope_id in seen:
                continue
            seen[envelope_id] = None
            if len(seen) > max_seen:
                seen.popitem(last=False)
            summary = handle(args.socket, envelope)
            processed += 1
            if args.json:
                print(json.dumps(summary, sort_keys=True, ensure_ascii=False))
            elif summary.get("ok"):
                print(f"redact-bus: {summary['task']} -> {summary['artifact']} "
                      f"({summary['bytes']} bytes, {summary['redactions']} redactions)")
            else:
                print(f"redact-bus: refused: {summary.get('error', 'skipped')}",
                      file=sys.stderr)
        cursor = page.get("cursor")
        if isinstance(cursor, int):
            args.after = max(args.after, cursor)
        if args.once:
            if processed > 0 or time.monotonic() - started >= args.wait:
                return 0
        elif page.get("messages"):
            continue
        # A long-poll that returned its cursor has already waited; only fall
        # back to a sleep if the server answered immediately.
        if wait_ms <= 0:
            time.sleep(0.05)


if __name__ == "__main__":
    raise SystemExit(main())
