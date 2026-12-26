#!/usr/bin/env python3
"""Contract fixture tests (Python side).

Every schema must have at least one valid and one invalid fixture. Valid
fixtures must validate and parse into generated types; invalid fixtures must be
rejected. The Nim suite runs the same fixtures through the Nim bindings.

    python3 contracts/tests/test_contracts.py
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "contracts" / "v0" / "fixtures"
sys.path.insert(0, str(ROOT / "bindings" / "python"))

from cerys_contracts import (  # noqa: E402
    ValidationError,
    canonical_json,
    parse,
    dump,
    validate,
    validate_def,
)

ROOT_SCHEMAS = {"manifest": "Manifest", "bus": "BusEnvelope", "capability": "CapabilityToken"}
PRIMITIVES = {
    "Artifact": "primitives",
    "EntityRef": "primitives",
    "EntityEdge": "primitives",
    "SecretRef": "primitives",
    "TaskObject": "primitives",
    "ApprovalReceipt": "primitives",
}


def load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def check(schema: str, name: str, data: dict) -> None:
    if schema == "primitives":
        validate_def(data, "primitives", f"/$defs/{name}")
    else:
        validate(data, schema)


def is_valid(path: Path) -> bool:
    return path.name.startswith("valid") or ".valid" in path.name


def is_invalid(path: Path) -> bool:
    return path.name.startswith("invalid") or ".invalid" in path.name


class FixtureTests(unittest.TestCase):
    def test_every_schema_has_fixtures(self) -> None:
        for schema in ["manifest", "bus", "primitives", "capability"]:
            files = list((FIXTURES / schema).glob("*.json"))
            self.assertTrue(any(is_valid(path) for path in files), f"{schema}: no valid fixture")
            self.assertTrue(any(is_invalid(path) for path in files), f"{schema}: no invalid fixture")

    def test_valid_fixtures_accepted(self) -> None:
        for schema_dir in sorted(FIXTURES.iterdir()):
            for path in sorted(schema_dir.glob("*.json")):
                if not is_valid(path):
                    continue
                name = path.name.split(".")[0]
                with self.subTest(fixture=path.name):
                    check(schema_dir.name, name, load(path))

    def test_invalid_fixtures_rejected(self) -> None:
        for schema_dir in sorted(FIXTURES.iterdir()):
            for path in sorted(schema_dir.glob("*.json")):
                if not is_invalid(path):
                    continue
                name = path.name.split(".")[0]
                with self.subTest(fixture=path.name):
                    with self.assertRaises(ValidationError):
                        check(schema_dir.name, name, load(path))

    def test_round_trip(self) -> None:
        covered: set[str] = set()
        for schema_dir in sorted(FIXTURES.iterdir()):
            for path in sorted(schema_dir.glob("*.json")):
                if not is_valid(path):
                    continue
                type_name = path.name.split(".")[0]
                if schema_dir.name in ROOT_SCHEMAS:
                    type_name = ROOT_SCHEMAS[schema_dir.name]
                if type_name not in PRIMITIVES and type_name not in ROOT_SCHEMAS.values():
                    continue
                with self.subTest(fixture=path.name):
                    data = load(path)
                    obj = parse(type_name, data)
                    rendered = dump(obj)
                    check(schema_dir.name, type_name, rendered)
                    self.assertEqual(obj, parse(type_name, rendered))
                    covered.add(type_name)
        expected = set(ROOT_SCHEMAS.values()) | set(PRIMITIVES)
        self.assertEqual(expected - covered, set(), "types without a round-trip fixture")

    def test_manifest_fields(self) -> None:
        obj = parse("Manifest", load(FIXTURES / "manifest" / "valid-full.json"))
        self.assertEqual(obj.name, "example-lookup")
        self.assertEqual(obj.network.deny, True)
        self.assertEqual(obj.permissions.max_runtime_s, 600)

    def test_bus_fields_from_keyword(self) -> None:
        obj = parse("BusEnvelope", load(FIXTURES / "bus" / "valid-request.json"))
        self.assertEqual(obj.fromField, "cerys")
        self.assertEqual(obj.task.parent, None)
        self.assertEqual(obj.capability, "cap_6TM0DYNHB6HM3H9AARDV72W64T")

    def test_capability_cannot_be_self_issued(self) -> None:
        data = load(FIXTURES / "capability" / "valid.json")
        data["issued_by"] = "cerys"
        with self.assertRaises(ValidationError):
            validate(data, "capability")

    def test_secret_value_never_inline(self) -> None:
        ref = load(FIXTURES / "primitives" / "SecretRef.valid.json")
        self.assertNotIn("value", ref)
        self.assertTrue(ref["id"].startswith("secret:"))

    def test_edge_from_keyword_and_relation(self) -> None:
        obj = parse("EntityEdge", load(FIXTURES / "primitives" / "EntityEdge.valid.json"))
        self.assertEqual(obj.fromField, "domain:example.com")
        self.assertEqual(obj.to, "host:www.example.com")
        self.assertEqual(obj.relation, "has_host")
        self.assertEqual(obj.confidence, 0.9)
        self.assertEqual(len(obj.sources), 1)
class CanonicalJsonTests(unittest.TestCase):
    def test_key_order_does_not_matter(self) -> None:
        a = {"b": 1, "a": {"y": 2, "x": [3, 4]}}
        b = {"a": {"x": [3, 4], "y": 2}, "b": 1}
        self.assertEqual(canonical_json(a), canonical_json(b))

    def test_is_utf8_and_compact(self) -> None:
        raw = canonical_json({"z": "m\u00edthril", "a": 1})
        self.assertEqual(raw, b'{"a":1,"z":"m\xc3\xadthril"}')

    def test_rejects_nan(self) -> None:
        with self.assertRaises(ValueError):
            canonical_json({"n": float("nan")})


class GeneratedSourceTests(unittest.TestCase):
    def test_generated_files_are_marked(self) -> None:
        for rel in [
            Path("bindings/python/cerys_contracts/generated.py"),
            Path("bindings/python/cerys_contracts/__init__.py"),
            Path("bindings/nim/cerys_contracts/cerys_contracts.nim"),
        ]:
            head = (ROOT / rel).read_text(encoding="utf-8")[:400]
            self.assertIn("Generated by contracts/generate.py", head, str(rel))

    def test_runtime_copies_match_source(self) -> None:
        pairs = [
            (ROOT / "contracts/runtime/python/validator.py", ROOT / "bindings/python/cerys_contracts/validator.py"),
            (ROOT / "contracts/runtime/nim/validator.nim", ROOT / "bindings/nim/cerys_contracts/validator.nim"),
            (ROOT / "contracts/runtime/nim/patterns.nim", ROOT / "bindings/nim/cerys_contracts/patterns.nim"),
        ]
        for source, copy in pairs:
            self.assertEqual(source.read_text(encoding="utf-8"), copy.read_text(encoding="utf-8"), str(copy))

    def test_no_duplicate_type_definitions(self) -> None:
        generated = (ROOT / "bindings" / "python" / "cerys_contracts" / "generated.py").read_text(
            encoding="utf-8"
        )
        for type_name in list(ROOT_SCHEMAS.values()) + list(PRIMITIVES):
            self.assertEqual(
                generated.count(f"class {type_name}:"),
                1,
                f"{type_name} must be generated exactly once",
            )


if __name__ == "__main__":
    unittest.main(verbosity=2)
