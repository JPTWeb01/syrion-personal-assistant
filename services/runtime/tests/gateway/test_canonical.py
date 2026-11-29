"""RFC 8785 canonicalization, the operation value rules and bundle hashes."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

from syrion_runtime.gateway.canonical import (
    MAX_BUNDLE_ITEMS,
    MAX_DEPTH,
    MAX_SAFE_INTEGER,
    CanonicalError,
    bundle_hash,
    canonical_bytes,
    check_json_value,
)


def test_rfc8785_property_sorting_uses_utf16_code_units() -> None:
    # RFC 8785 §3.2.3: keys sort by UTF-16 code units, so the emoji (a surrogate pair starting
    # 0xD83D) sorts before U+FB33 even though its code point is larger.
    value = {
        "€": "Euro Sign",
        "\r": "Carriage Return",
        "דּ": "Hebrew Letter Dalet With Dagesh",
        "1": "One",
        "\U0001f600": "Emoji: Grinning Face",
        "\u0080": "Control",
        "ö": "Latin Small Letter O With Diaeresis",
    }
    output = canonical_bytes(value)
    keys = list(json.loads(output))
    assert keys == ["\r", "1", "\u0080", "ö", "€", "\U0001f600", "דּ"]
    assert output.startswith(b'{"\\r":"Carriage Return","1":"One"')


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ({"b": [1, True, None], "a": "x"}, b'{"a":"x","b":[1,true,null]}'),
        ("\u000f", b'"\\u000f"'),
        ("line\nbreak\ttab", b'"line\\nbreak\\ttab"'),
        ('quote " and \\ backslash', b'"quote \\" and \\\\ backslash"'),
        ("€", '"€"'.encode()),
        ({}, b"{}"),
        ([], b"[]"),
        (-0, b"0"),
        (MAX_SAFE_INTEGER, b"9007199254740991"),
    ],
)
def test_rfc8785_serialization(value: Any, expected: bytes) -> None:
    assert canonical_bytes(value) == expected


def test_key_order_does_not_change_bytes() -> None:
    assert canonical_bytes({"a": 1, "b": {"y": 2, "x": 3}}) == canonical_bytes(
        {"b": {"x": 3, "y": 2}, "a": 1}
    )


@pytest.mark.parametrize(
    "value",
    [
        1.5,
        1.0,
        float("nan"),
        {"a": [0.1]},
        MAX_SAFE_INTEGER + 1,
        -(MAX_SAFE_INTEGER + 1),
        {1: "non-string key"},
        b"bytes",
        {"a", "b"},
        object(),
    ],
)
def test_values_outside_the_operation_domain_are_refused(value: Any) -> None:
    with pytest.raises(CanonicalError):
        canonical_bytes(value)


def _nested(depth: int) -> Any:
    value: Any = "leaf"
    for _ in range(depth):
        value = [value]
    return value


def test_depth_limit() -> None:
    check_json_value(_nested(MAX_DEPTH))
    with pytest.raises(CanonicalError, match="deeper"):
        check_json_value(_nested(MAX_DEPTH + 1))


def _h(n: int) -> str:
    return hashlib.sha256(str(n).encode()).hexdigest()


def test_bundle_hash_ignores_display_order() -> None:
    assert bundle_hash([_h(1), _h(2), _h(3)]) == bundle_hash([_h(3), _h(1), _h(2)])


def test_bundle_hash_depends_on_the_selected_items() -> None:
    assert bundle_hash([_h(1), _h(2)]) != bundle_hash([_h(1), _h(3)])
    assert bundle_hash([_h(1), _h(2)]) != bundle_hash([_h(1)])


def test_bundle_hash_is_not_the_item_hash() -> None:
    # Domain separation: a one-item bundle never equals the operation hash itself.
    assert bundle_hash([_h(1)]) != _h(1)


@pytest.mark.parametrize(
    "items",
    [
        [],
        [_h(n) for n in range(MAX_BUNDLE_ITEMS + 1)],
        [_h(1), _h(1)],
        ["not-a-hash"],
        [_h(1).upper()],
    ],
)
def test_bundle_hash_refuses_bad_lists(items: list[str]) -> None:
    with pytest.raises(CanonicalError):
        bundle_hash(items)
