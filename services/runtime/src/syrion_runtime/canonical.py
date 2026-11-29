"""RFC 8785 canonical JSON and the hashes built on it (ADR-0011).

Operation values are restricted to strings, integers in the IEEE-754 safe range, booleans, null,
lists and string-keyed objects. Floats are refused outright: two numbers that look identical on an
approval card must never hash differently.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping, Sequence
from typing import Any, cast

import rfc8785

MAX_DEPTH = 8
MAX_SAFE_INTEGER = 2**53 - 1
MAX_BUNDLE_ITEMS = 10  # one card stays readable (ADR-0006)
BUNDLE_TYPE = "syrion.approval-bundle"


class CanonicalError(ValueError):
    """A value cannot be part of an operation."""


def check_json_value(value: object, *, depth: int = 0, path: str = "$") -> None:
    """Raise CanonicalError unless value is allowed in an operation."""
    if depth > MAX_DEPTH:
        raise CanonicalError(f"{path}: nested deeper than {MAX_DEPTH} levels")
    if value is None or isinstance(value, str | bool):
        return
    if isinstance(value, int):
        if abs(value) > MAX_SAFE_INTEGER:
            raise CanonicalError(f"{path}: integer outside the safe range")
        return
    if isinstance(value, float):
        raise CanonicalError(f"{path}: decimal numbers are not allowed")
    if isinstance(value, list | tuple):
        for index, item in enumerate(value):
            check_json_value(item, depth=depth + 1, path=f"{path}[{index}]")
        return
    if isinstance(value, Mapping):
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalError(f"{path}: object keys must be strings")
            check_json_value(item, depth=depth + 1, path=f"{path}.{key}")
        return
    raise CanonicalError(f"{path}: {type(value).__name__} is not a JSON value")


def canonical_bytes(value: object) -> bytes:
    """RFC 8785 serialization of an already-checked value."""
    check_json_value(value)
    try:
        return rfc8785.dumps(cast("Any", value))
    except rfc8785.CanonicalizationError as error:  # pragma: no cover - checked above
        raise CanonicalError(str(error)) from error


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def bundle_hash(operation_hashes: Sequence[str]) -> str:
    """Hash of a multi-item approval card's selected items (ADR-0006).

    Items are sorted so the hash does not depend on display order. Duplicates are refused, because
    each item has exactly one approval record.
    """
    if not 1 <= len(operation_hashes) <= MAX_BUNDLE_ITEMS:
        raise CanonicalError(f"a bundle holds 1 to {MAX_BUNDLE_ITEMS} operations")
    if len(set(operation_hashes)) != len(operation_hashes):
        raise CanonicalError("a bundle cannot list the same operation twice")
    for item in operation_hashes:
        if len(item) != 64 or any(c not in "0123456789abcdef" for c in item):
            raise CanonicalError("bundle items must be lowercase SHA-256 hex digests")
    body = {"type": BUNDLE_TYPE, "version": 1, "items": sorted(operation_hashes)}
    return sha256_hex(canonical_bytes(body))
