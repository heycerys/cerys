#!/usr/bin/env python3
"""Create or show the owner's Ed25519 identity for Cerys Desktop approvals.

    scripts/cerys-desktop-identity.py init
    scripts/cerys-desktop-identity.py show --json

The key is a 32-byte seed in hex, stored 0600 in a 0700 directory. It never
leaves the machine; the kernel only ever registers the public half.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import cerys_app_client as mc  # noqa: E402


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Cerys Desktop human identity")
    parser.add_argument("action", choices=["init", "show"])
    parser.add_argument("--path", default=str(mc.identity_path()))
    parser.add_argument("--human", default=mc.human_id())
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    path = Path(args.path).expanduser()
    if args.action == "init":
        identity = mc.create_identity(path)
    else:
        identity = mc.load_identity(path)
    issuer = f"{args.human}:{identity.public_hex}"
    if args.json:
        print(json.dumps({"path": str(identity.path),
                          "public": identity.public_hex,
                          "human": args.human,
                          "issuer": issuer}))
    else:
        print(f"path:   {identity.path}")
        print(f"public: {identity.public_hex}")
        print(f"issuer: {issuer}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
