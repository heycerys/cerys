"""Cerys Desktop contract validator runtime (Python).

Validates JSON instances against the schemas in ``contracts/v0``. Deliberately
dependency-free: the same subset is implemented in the Nim runtime, and the
contract fixtures are run through both.

Supported subset of JSON Schema 2020-12:

    type, enum, const, properties, required, additionalProperties,
    items, minItems, maxItems, uniqueItems, minLength, maxLength,
    minimum, maximum, pattern, allOf, anyOf, oneOf, if/then/else,
    $ref (local and to sibling schema files), $defs

``format`` is documentation only. Unknown keywords are ignored so the schemas
can grow without breaking either runtime.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

__all__ = ["ValidationError", "SchemaStore", "default_store", "validate", "canonical_json"]

_MAX_ERRORS = 50


class ValidationError(ValueError):
    """Raised when an instance does not satisfy a schema."""

    def __init__(self, schema: str, errors: list[str]):
        self.schema = schema
        self.errors = errors
        head = "; ".join(errors[:10])
        more = "" if len(errors) <= 10 else f" (+{len(errors) - 10} more)"
        super().__init__(f"{schema}: {head}{more}")


def canonical_json(value: Any) -> bytes:
    """Canonical JSON bytes: sorted keys, no whitespace, UTF-8.

    Used for hashing and signing. Rejects NaN/Infinity so two runtimes cannot
    disagree about a number.
    """
    return json.dumps(
        value,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    ).encode("utf-8")


_DOLLAR = re.compile(rb"\\.|\[(?:\\.|[^\]])*\]|(\$)")


def _matches(pattern: str, value: str) -> bool:
    """The whole value, as the Nim runtime reads it (patterns.nim): byte by byte, \\d is 0 to 9, and $ is the very end. Python's own $ lets a
    line break after the value through."""
    strict = _DOLLAR.sub(lambda m: rb"\Z" if m[1] else m[0], pattern.encode("utf-8"))
    return re.search(strict, value.encode("utf-8", "surrogatepass")) is not None


def _repo_contracts_dir() -> Path:
    return Path(__file__).resolve().parents[3] / "contracts" / "v0"


class SchemaStore:
    """Loads and caches the v0 schemas, resolving ``$ref`` across files."""

    def __init__(self, directory: str | Path | None = None):
        self.directory = Path(directory) if directory else _repo_contracts_dir()
        self._cache: dict[str, dict] = {}

    def schema(self, name: str) -> dict:
        key = name if name.endswith(".json") else f"{name}.schema.json"
        if key not in self._cache:
            path = self.directory / key
            try:
                self._cache[key] = json.loads(path.read_text(encoding="utf-8"))
            except FileNotFoundError as exc:
                raise ValidationError(key, [f"schema file not found: {path}"]) from exc
            except json.JSONDecodeError as exc:
                raise ValidationError(key, [f"schema is not valid JSON: {exc}"]) from exc
        return self._cache[key]

    def resolve(self, ref: str, root: dict) -> tuple[dict, dict]:
        """Return (target node, document root that owns it).

        ``root`` is the schema document the ``$ref`` appears in. JSON Pointer
        fragments always resolve from a document root, never from the current
        subschema.
        """
        file_part, _, pointer = ref.partition("#")
        document = self.schema(file_part) if file_part else root
        node: Any = document
        if pointer:
            for raw in pointer.lstrip("/").split("/"):
                token = raw.replace("~1", "/").replace("~0", "~")
                if not isinstance(node, dict) or token not in node:
                    raise ValidationError(ref, [f"unresolvable $ref: {ref}"])
                node = node[token]
        return node, document


def _type_ok(value: Any, name: str) -> bool:
    if name == "object":
        return isinstance(value, dict)
    if name == "array":
        return isinstance(value, list)
    if name == "string":
        return isinstance(value, str)
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "boolean":
        return isinstance(value, bool)
    if name == "null":
        return value is None
    return False


def _json_equal(a: Any, b: Any) -> bool:
    if isinstance(a, bool) != isinstance(b, bool):
        return False
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    if isinstance(a, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b))
    return a == b


def _type_label(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float)):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


class _Validator:
    def __init__(self, store: SchemaStore):
        self.store = store
        self.errors: list[str] = []

    def fail(self, path: str, message: str) -> None:
        if len(self.errors) < _MAX_ERRORS:
            self.errors.append(f"{path or '$'}: {message}")

    def check(self, instance: Any, schema: dict, path: str = "", root: dict | None = None) -> None:
        if not isinstance(schema, dict):
            return
        if len(self.errors) >= _MAX_ERRORS:
            return
        if root is None:
            root = schema

        if "$ref" in schema:
            target, document = self.store.resolve(schema["$ref"], root)
            self.check(instance, target, path, document)
            return

        if "const" in schema and not _json_equal(instance, schema["const"]):
            self.fail(path, f"must equal {schema['const']!r}")
            return

        if "enum" in schema and not any(_json_equal(instance, option) for option in schema["enum"]):
            self.fail(path, f"must be one of {schema['enum']!r}")
            return

        if "type" in schema:
            types = schema["type"]
            names = [types] if isinstance(types, str) else list(types)
            if not any(_type_ok(instance, name) for name in names):
                self.fail(path, f"expected {'/'.join(names)}, got {_type_label(instance)}")
                return

        for sub in schema.get("allOf", ()):
            self.check(instance, sub, path, root)

        if "anyOf" in schema:
            if not any(self._sub_valid(instance, sub, path, root) for sub in schema["anyOf"]):
                self.fail(path, "does not match anyOf")
        if "oneOf" in schema:
            matches = sum(1 for sub in schema["oneOf"] if self._sub_valid(instance, sub, path, root))
            if matches != 1:
                self.fail(path, f"must match exactly one oneOf branch (matched {matches})")

        if "if" in schema:
            branch = "then" if self._sub_valid(instance, schema["if"], path, root) else "else"
            if branch in schema:
                self.check(instance, schema[branch], path, root)

        if isinstance(instance, str):
            self._check_string(instance, schema, path)
        elif isinstance(instance, bool):
            pass
        elif isinstance(instance, (int, float)):
            self._check_number(instance, schema, path)
        elif isinstance(instance, list):
            self._check_array(instance, schema, path, root)
        elif isinstance(instance, dict):
            self._check_object(instance, schema, path, root)

    def _check_string(self, value: str, schema: dict, path: str) -> None:
        if "minLength" in schema and len(value) < schema["minLength"]:
            self.fail(path, f"shorter than minLength {schema['minLength']}")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            self.fail(path, f"longer than maxLength {schema['maxLength']}")
        if "pattern" in schema and not _matches(schema["pattern"], value):
            self.fail(path, f"does not match pattern {schema['pattern']}")

    def _check_number(self, value: float, schema: dict, path: str) -> None:
        if "minimum" in schema and value < schema["minimum"]:
            self.fail(path, f"less than minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            self.fail(path, f"greater than maximum {schema['maximum']}")

    def _check_array(self, value: list, schema: dict, path: str, root: dict) -> None:
        if "minItems" in schema and len(value) < schema["minItems"]:
            self.fail(path, f"fewer than minItems {schema['minItems']}")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            self.fail(path, f"more than maxItems {schema['maxItems']}")
        if schema.get("uniqueItems"):
            for i, item in enumerate(value):
                if any(_json_equal(item, earlier) for earlier in value[:i]):
                    self.fail(f"{path}[{i}]", "duplicate item (uniqueItems)")
        items = schema.get("items")
        if isinstance(items, dict):
            for i, item in enumerate(value):
                self.check(item, items, f"{path}[{i}]", root)

    def _check_object(self, value: dict, schema: dict, path: str, root: dict) -> None:
        for name in schema.get("required", ()):
            if name not in value:
                self.fail(path, f"missing required property {name!r}")
        props = schema.get("properties", {})
        for name, sub in props.items():
            if name in value:
                self.check(value[name], sub, f"{path}.{name}", root)
        extra = schema.get("additionalProperties", True)
        if extra is False:
            for name in value:
                if name not in props:
                    self.fail(path, f"unexpected property {name!r}")
        elif isinstance(extra, dict):
            for name, item in value.items():
                if name not in props:
                    self.check(item, extra, f"{path}.{name}", root)

    def _sub_valid(self, instance: Any, schema: dict, path: str, root: dict) -> bool:
        saved = self.errors
        self.errors = []
        try:
            self.check(instance, schema, path, root)
            return not self.errors
        finally:
            self.errors = saved


def validate(instance: Any, schema: str, *, store: SchemaStore | None = None) -> None:
    """Validate ``instance`` against the named schema; raise on failure."""
    store = store or default_store()
    validator = _Validator(store)
    document = store.schema(schema)
    validator.check(instance, document, root=document)
    if validator.errors:
        raise ValidationError(schema, validator.errors)


def validate_def(
    instance: Any,
    schema: str,
    pointer: str = "",
    *,
    store: SchemaStore | None = None,
) -> None:
    """Validate against one definition inside a schema, e.g. ``/$defs/Artifact``."""
    store = store or default_store()
    target, document = store.resolve(f"{schema}#{pointer}" if pointer else schema, {})
    validator = _Validator(store)
    validator.check(instance, target, root=document)
    if validator.errors:
        raise ValidationError(f"{schema}#{pointer}" if pointer else schema, validator.errors)


_DEFAULT: SchemaStore | None = None


def default_store() -> SchemaStore:
    global _DEFAULT
    if _DEFAULT is None:
        import os

        _DEFAULT = SchemaStore(os.environ.get("CERYS_APP_CONTRACTS_DIR") or None)
    return _DEFAULT
