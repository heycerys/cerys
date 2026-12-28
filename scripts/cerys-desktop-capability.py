#!/usr/bin/env python3
"""Mint local ``net.outbound`` capability tokens for one declared egress set, or take one back.

    scripts/cerys-desktop-capability.py mint \\
        --egress crt.sh:443 --egress cloudflare-dns.com:443 \\
        --subject plugin:example --rate 10/min --uses 20 \\
        --expires 2026-12-31T00:00:00Z --out tokens.json

    scripts/cerys-desktop-capability.py revoke --id cap_...      # needs the running cerysd

One token is minted per ``--egress`` endpoint, so the operator grants exactly
the set the run will declare (no wildcard, no spare host). The owner's Ed25519
seed is read from the local identity file and never leaves this process; the
daemon only ever receives the signed tokens. Tokens are standing grants: the
receipt is the one-shot human act, these are the per-endpoint use/rate/expiry
limits the kernel enforces.

The resource spelling is normalised exactly as the kernel's
``normalizeEgress`` does (lowercase host, decimal port, no leading zero), so a
minted token matches the endpoint the approval binds.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import stat
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import cerys_app_client as mc  # noqa: E402

ACTOR = re.compile(
    r"^((?!(?:human|agent|plugin|broadcast)$)[a-z][a-z0-9-]{1,31}"
    r"|plugin:[a-z0-9][a-z0-9-]*|agent:[a-z0-9][a-z0-9-]*|human:.+)$"
)
RATE = re.compile(r"^[1-9][0-9]*/(s|min|hour)$")
TIMESTAMP = re.compile(
    r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d+)?(Z|[+-]\d{2}:\d{2})$"
)
LABEL = re.compile(r"^[a-z0-9]([a-z0-9-]{0,61}[a-z0-9])?$")


class MintError(Exception):
    pass


def normalise_egress(entry: str) -> str:
    """Canonical ``host:port``; mirrors cerys-kernel/handoff.nim normalizeEgress."""
    if not entry or len(entry) > 320:
        raise MintError("egress must be a host:port string")
    if any(character in entry for character in "*[]/@ \t\0"):
        raise MintError("egress must be a host:port string (no wildcard)")
    host, separator, port_text = entry.rpartition(":")
    if not separator or not host:
        raise MintError("egress must be a host:port string")
    host = host.lower()
    if len(host) > 253:
        raise MintError(f"egress host is too long: {entry}")
    for label in host.split("."):
        if not LABEL.match(label):
            raise MintError(f"egress host is invalid: {entry}")
    if not port_text.isdigit() or len(port_text) > 5:
        raise MintError(f"egress port is invalid: {entry}")
    if len(port_text) > 1 and port_text.startswith("0"):
        raise MintError(f"egress port must not have leading zeros: {entry}")
    port = int(port_text)
    if port < 1 or port > 65535:
        raise MintError(f"egress port is out of range: {entry}")
    return f"{host}:{port}"


def mint(identity: mc.HumanIdentity, human: str, subject: str, endpoint: str,
         uses: int | None, rate: str, expires: str) -> dict:
    token = {
        "id": "cap_" + mc.new_ulid(),
        "subject": subject,
        "action": "net.outbound",
        "resource": endpoint,
        "issued_by": human,
        "issued_at": mc.now_rfc3339(),
        "signature": "",
    }
    constraints: dict = {}
    if expires:
        constraints["expires"] = expires
    if uses is not None:
        constraints["uses"] = int(uses)
    if rate:
        constraints["rate"] = rate
    if constraints:
        token["constraints"] = constraints
    body = {key: value for key, value in token.items() if key != "signature"}
    token["signature"] = "ed25519:" + identity.sign_hex(mc.canonical_json(body))
    return token


def validate_token(token: dict) -> None:
    """Validate against the shipped contract before handing the token out."""
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "bindings" / "python"))
    from cerys_contracts import validate  # noqa: E402

    validate(token, "capability")


def write_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC
    fd = os.open(path, flags, 0o600)
    try:
        os.write(fd, text.encode("utf-8"))
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Mint local net.outbound capability tokens")
    parser.add_argument("action", choices=["mint", "revoke"])
    parser.add_argument("--id", default="", help="revoke: the token's cap_ id")
    parser.add_argument("--socket", default=None, help="revoke: cerysd's socket")
    parser.add_argument("--egress", action="append", default=[],
                        metavar="HOST:PORT",
                        help="repeat once per declared endpoint")
    parser.add_argument("--subject", default="",
                        help="the principal the token is granted to")
    parser.add_argument("--identity", default=None,
                        help="owner identity seed file (default: %s)" % mc.identity_path())
    parser.add_argument("--human", default=None,
                        help="issuer identity (default: %s)" % mc.human_id())
    parser.add_argument("--uses", type=int, default=None,
                        help="maximum successful uses per endpoint")
    parser.add_argument("--rate", default="",
                        help="rate window, e.g. 10/min (s|min|hour)")
    parser.add_argument("--expires", default="",
                        help="RFC3339 instant after which the token is inert")
    parser.add_argument("--format", choices=["json", "ndjson"], default="json")
    parser.add_argument("--out", default=None,
                        help="write to this file (0600) instead of stdout")
    return parser.parse_args(argv)


def revoke(args: argparse.Namespace) -> int:
    """Sign "this token is over" and hand it to the kernel, which keeps it."""
    human = args.human or mc.human_id()
    if not human.startswith("human:"):
        human = "human:" + human
    order = {"capability": args.id, "revoked_by": human, "revoked_at": mc.now_rfc3339()}
    try:
        identity = mc.load_identity(Path(args.identity).expanduser() if args.identity else None)
        order["signature"] = "ed25519:" + identity.sign_hex(mc.canonical_json(order))
        mc.call(args.socket or mc.discover_socket(), "policy.revoke", {"revocation": order})
    except (OSError, ValueError, RuntimeError, mc.RpcError) as error:
        print(f"not revoked: {error}", file=sys.stderr)
        return 1
    print(f"revoked {args.id}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    if args.action == "revoke":
        return revoke(args)

    if not ACTOR.match(args.subject):
        print(f"invalid subject: {args.subject}", file=sys.stderr)
        return 2
    if args.uses is not None and args.uses < 1:
        print("--uses must be >= 1", file=sys.stderr)
        return 2
    if args.rate and not RATE.match(args.rate):
        print("--rate must look like 10/min", file=sys.stderr)
        return 2
    if args.expires and not TIMESTAMP.match(args.expires):
        print("--expires must be an RFC3339 instant", file=sys.stderr)
        return 2
    if not args.egress:
        print("at least one --egress HOST:PORT is required", file=sys.stderr)
        return 2

    endpoints: list[str] = []
    for entry in args.egress:
        try:
            endpoint = normalise_egress(entry)
        except MintError as error:
            print(str(error), file=sys.stderr)
            return 2
        if endpoint in endpoints:
            print(f"duplicate egress endpoint: {endpoint}", file=sys.stderr)
            return 2
        endpoints.append(endpoint)

    human = args.human or mc.human_id()
    if not human.startswith("human:"):
        human = "human:" + human
    try:
        identity = mc.load_identity(Path(args.identity).expanduser()
                                    if args.identity else None)
    except (OSError, ValueError, RuntimeError) as error:
        print(str(error), file=sys.stderr)
        return 2

    tokens = []
    for endpoint in endpoints:
        token = mint(identity, human, args.subject, endpoint, args.uses,
                     args.rate, args.expires)
        try:
            validate_token(token)
        except Exception as error:  # contract violation is a hard stop
            print(f"minted token failed validation: {error}", file=sys.stderr)
            return 1
        tokens.append(token)

    if args.format == "ndjson":
        payload = "".join(json.dumps(token, separators=(",", ":")) + "\n"
                          for token in tokens)
    else:
        payload = json.dumps(tokens, indent=2) + "\n"

    if args.out:
        write_private(Path(args.out).expanduser(), payload)
    else:
        sys.stdout.write(payload)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
