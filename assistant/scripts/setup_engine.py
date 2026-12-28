#!/usr/bin/env python3
"""Write her engine's run config and API key (docs/ENGINE.md).

    .venv/bin/python scripts/setup_engine.py            # write ~/.config/cerys/engine.{env,json}
    .venv/bin/python scripts/setup_engine.py --verify   # also check the pinned copy against its MANIFEST.sha256

engine.env holds STRATA_API_KEY (made once, kept on re-runs, 0600). engine.json is Strata's run config for the model
she runs now (engine.json's model_name; [model] name the first time), built from that model's run config in the owner's
Strata Terminal and pointing at her pinned copy of that Strata version, listening on 127.0.0.1 only. The copy is made if it is
missing, and engines/current is set to it: the service starts what that link points at. Run it after changing
[engine] settings (e.g. vram_reserve_mib), then restart cerys-engine. To switch models use scripts/use_model.py
(or /model); the logic for both is scripts/engine_models.py. Both files live outside git: the paths name the owner's
home and the key is a secret. Nothing secret is printed.
"""
import argparse
import hashlib
import secrets
import sys
from pathlib import Path

import engine_models as em


def read_key(env_file: Path) -> str:
    if env_file.exists():
        for line in env_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("STRATA_API_KEY="):
                return line.split("=", 1)[1].strip()
    return ""


def verify(pin: Path) -> bool:
    manifest = pin / "MANIFEST.sha256"
    bad = 0
    lines = [ln for ln in manifest.read_text(encoding="utf-8").splitlines() if ln.strip()]
    for i, line in enumerate(lines, 1):
        digest, name = line.split(None, 1)
        if Path(name).name.startswith("MANIFEST"):
            continue
        h = hashlib.sha256()
        try:
            with open(pin / name.strip().lstrip("*").removeprefix("./"), "rb") as f:
                for block in iter(lambda: f.read(1 << 22), b""):
                    h.update(block)
        except OSError:
            bad += 1
            print(f"MISSING: {name}")
            continue
        if h.hexdigest() != digest:
            bad += 1
            print(f"CHANGED: {name}")
        if i % 1000 == 0:
            print(f"  {i}/{len(lines)} checked", flush=True)
    print(f"pinned copy {pin.name}: {len(lines)} files, {bad} changed or missing")
    return bad == 0


def main() -> None:
    ap = argparse.ArgumentParser(description="Write her engine's run config and API key.")
    ap.add_argument("--verify", action="store_true", help="check the pinned copy against MANIFEST.sha256 (~1 min)")
    a = ap.parse_args()
    e = em.load_settings()
    d = em.conf_dir()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    d.chmod(0o700)
    env_file = d / "engine.env"
    key = read_key(env_file)
    if not key:
        key = secrets.token_urlsafe(32)
        print("made a new engine API key")
    em.write_private(env_file, "# Her engine's API key (cerys-engine.service and the brain read it). Never share.\n"
                               f"STRATA_API_KEY={key}\n")
    name = em.engine_model() or e["default_model"]
    try:
        cfg = em.pin_model(e, name)
    except em.ModelError as err:
        sys.exit(f"{name}: {err}")
    em.write_engine_config(cfg)
    pin = Path(cfg["cwd"]).parent                     # her copy of the Strata version this model was set up with
    print(f"wrote {d / 'engine.json'} for {name} and engine.env (0600); door 127.0.0.1:{e['port']}, "
          f"engine on {e.get('internal_port') or e['port']} in its own network")
    if a.verify and not verify(pin):
        sys.exit(1)


if __name__ == "__main__":
    main()
