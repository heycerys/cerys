"""The app's data classification vocabulary (ADR-0028).

One taxonomy, used by artifacts (``primitives.schema.json`` ``Sensitivity``),
the egress ledger, exports and human-facing surfaces::

    public < internal < private < secret

The class describes the **content**, not the app or the transport. When two
values are combined the higher class wins. Unknown or unlabelled user content
defaults to ``private``; secrets are never downgraded by inference.

This module is intentionally tiny and dependency-free so the kernel boundary,
the apps and the tests can share the same names.
"""

from __future__ import annotations

PUBLIC = "public"
INTERNAL = "internal"
PRIVATE = "private"
SECRET = "secret"

CLASSES = (PUBLIC, INTERNAL, PRIVATE, SECRET)
DEFAULT = PRIVATE

_RANK = {value: index for index, value in enumerate(CLASSES)}


def validate(value: object, *, default: str | None = None) -> str:
    """Return one of :data:`CLASSES`, or ``default`` for an empty value.

    Anything else is refused; a typo must not silently become a weaker class.
    """
    text = str(value or "").strip().lower()
    if not text and default is not None:
        return validate(default)
    if text not in _RANK:
        raise ValueError(f"unknown data class: {value!r}")
    return text


def rank(value: object) -> int:
    return _RANK[validate(value)]


def highest(*values: object) -> str:
    """The most sensitive class in ``values`` (``private`` when empty)."""
    chosen = PUBLIC
    seen = False
    for value in values:
        if value is None or str(value).strip() == "":
            continue
        candidate = validate(value)
        seen = True
        if _RANK[candidate] > _RANK[chosen]:
            chosen = candidate
    return chosen if seen else DEFAULT


def may_enter_bus(value: object) -> bool:
    """Only names, ids, hashes and public/internal metadata belong on the bus."""
    return _RANK[validate(value)] <= _RANK[INTERNAL]


def may_enter_audit(value: object) -> bool:
    """The audit trail stores ids, hashes and outcomes, never private content."""
    return _RANK[validate(value)] <= _RANK[INTERNAL]


def may_enter_log(value: object) -> bool:
    """Logs are readable by same-UID processes; keep private content out."""
    return _RANK[validate(value)] <= _RANK[INTERNAL]


def requires_encryption_at_rest(value: object) -> bool:
    """The target for B3: private and secret state is encrypted at rest."""
    return _RANK[validate(value)] >= _RANK[PRIVATE]


def may_enter_export(value: object, *, include_secret: bool = False) -> bool:
    """Exports carry their class. Secrets only with an explicit opt-in."""
    chosen = validate(value)
    return chosen != SECRET or include_secret


def describe(value: object) -> str:
    """A short human label for the privacy dashboard."""
    return {
        PUBLIC: "public",
        INTERNAL: "internal",
        PRIVATE: "private",
        SECRET: "secret",
    }[validate(value)]
