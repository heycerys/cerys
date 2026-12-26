# Contracts v0

Language-neutral source of truth for everything that crosses the kernel boundary.
This directory is authoritative; `bindings/` is generated from it and is never
hand-edited.

```
contracts/
├── v0/
│   ├── manifest.schema.json     plugin identity, entrypoint, capability ceiling
│   ├── bus.schema.json          one envelope per message (request/response/event/artifact)
│   ├── primitives.schema.json   Artifact, EntityRef, SecretRef, TaskObject, ApprovalReceipt
│   ├── capability.schema.json   Ed25519 capability token
│   └── fixtures/<schema>/       *.valid*.json and *.invalid*.json
├── runtime/
│   ├── python/validator.py      dependency-free validator (copied into bindings)
│   ├── nim/validator.nim        the same subset, same semantics
│   └── nim/patterns.nim         its matcher for `pattern`, without a library
├── tests/test_contracts.py      fixtures + round-trip tests
└── generate.py                  schemas -> bindings
```

Generated output:

- `bindings/python/cerys_contracts/` — `generated.py` (dataclasses,
  `parse`/`dump`), `validator.py`, `__init__.py`.
- `bindings/nim/cerys_contracts/` — `cerys_contracts.nim` (`parseX`/`toJson`),
  `validator.nim`, `patterns.nim`, plus `tests/t_contracts.nim`.

## Commands

```bash
python3 contracts/generate.py            # regenerate bindings
python3 contracts/generate.py --check    # fail if bindings are stale
scripts/check-contracts.sh               # freshness + Python suite + Nim suite
```

## Semantics

The schemas use a deliberately small JSON Schema 2020-12 subset, implemented
identically in both runtimes:

`type`, `enum`, `const`, `properties`, `required`, `additionalProperties`,
`items`, `minItems`, `maxItems`, `uniqueItems`, `minLength`, `maxLength`,
`minimum`, `maximum`, `pattern`, `allOf`, `anyOf`, `oneOf`, `if`/`then`/`else`,
`$ref` (local and sibling-file), `$defs`.

`format` is documentation only. Unknown keywords are ignored. A pattern
covers the whole value, from `^` to `$`, and `$` is the very end: a line break
after the value isn't let through. Patterns work on bytes, and only know what is
listed in `runtime/nim/patterns.nim`; anything else is an error (ADR-0047). `$ref` never crosses to a remote document.

Fixtures are the compatibility test between the runtimes:

- `valid*.json` must validate and must round-trip through the generated types;
- `invalid*.json` must be rejected;
- `primitives/<Type>.valid.json` validates against `primitives#/$defs/<Type>`.

An invalid fixture accepted by one runtime is a bug in that runtime.

## Conventions

- IDs are ULIDs (`[0-9A-HJKMNP-TV-Z]{26}`); capability ids are `cap_` + ULID.
- Timestamps are RFC3339 with an explicit offset; the kernel emits UTC.
- Artifacts are content addresses: `sha256:<64 lowercase hex>`, never paths.
- Secrets are handles: `secret:<scope>/<name>`. There is no field for a value.
- `issued_by` / `approved_by` for authority are `human:<id>`; an agent can
  request but never issue or approve.
- Adding a breaking field or changing a pattern means `v1`, not a silent edit.

## Canonical JSON

`canonical_json(value)` (Python) / `canonicalJson(node)` (Nim) produce sorted-key,
whitespace-free UTF-8 and reject NaN/Infinity. It is the input to audit trail hashes
and capability signatures (ADR-0006), so both runtimes must agree byte-for-byte.
