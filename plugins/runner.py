#!/usr/bin/env python3
"""Contract entrypoint runner.

Resolves a manifest entrypoint (``module.path:callable``) and calls it with one
JSON request on stdin, printing exactly one JSON object on stdout. It is run
*inside* the sandbox, so it must not assume an inherited environment beyond the
sanitised one the sandbox provides.

    {"request": {...}}        # or a bare request object
    -> {"ok": true, "result": ...}

Errors are reported as ``{"ok": false, "error": "..."}`` with exit 1: a caller
must never mistake a crash for an empty result.
"""

from __future__ import annotations

import argparse
import importlib
import json
import sys

MAX_REQUEST_BYTES = 8 * 1024 * 1024


def fail(message: str) -> "NoReturn":  # noqa: F821 - typing only
    json.dump({"ok": False, "error": message}, sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    raise SystemExit(1)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--root", default="")
    parser.add_argument("entrypoint")
    args = parser.parse_args(argv)

    if args.root:
        sys.path.insert(0, args.root)

    raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
    if len(raw) > MAX_REQUEST_BYTES:
        fail("request exceeds the size limit")
    try:
        payload = json.loads(raw or b"{}")
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        fail(f"request is not JSON: {exc}")
    request = payload.get("request") if isinstance(payload, dict) else None
    if request is None:
        request = payload
    if not isinstance(request, dict):
        fail("request must be a JSON object")

    module_name, _, attribute = args.entrypoint.partition(":")
    if not module_name or not attribute:
        fail("entrypoint must be module.path:callable")
    try:
        module = importlib.import_module(module_name)
        function = getattr(module, attribute)
    except (ImportError, AttributeError) as exc:
        fail(f"cannot resolve {args.entrypoint}: {exc}")
    if not callable(function):
        fail(f"{args.entrypoint} is not callable")

    try:
        result = function(request)
    except Exception as exc:  # noqa: BLE001 - the sandbox boundary reports it
        fail(f"{type(exc).__name__}: {exc}")
    if not isinstance(result, dict):
        fail("entrypoint must return an object")

    json.dump({"ok": True, "result": result}, sys.stdout, ensure_ascii=False,
              sort_keys=True, separators=(",", ":"))
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
