"""OperationProposal and OperationRequest validation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
from typing import Any

import pytest
from pydantic import ValidationError

from syrion_runtime.gateway import OperationRequest

from .support import START, make_proposal, make_request


def test_valid_proposal() -> None:
    proposal = make_proposal()
    assert proposal.agent_id == "research"
    assert proposal.params == {"max_bytes": 65536}


@pytest.mark.parametrize("field", ["risk_tier", "reversible", "expires_at", "nonce", "extra"])
def test_agent_cannot_set_gateway_fields(field: str) -> None:
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        make_proposal(**{field: "R0"})


@pytest.mark.parametrize("agent_id", ["research", "research.web-1", "a", "writer.sub.task-2"])
def test_agent_ids_accepted(agent_id: str) -> None:
    make_proposal(agent_id=agent_id)


@pytest.mark.parametrize(
    "agent_id",
    ["", "Research", "research/web", "research..web", ".research", "1research", "r" * 33],
)
def test_agent_ids_refused(agent_id: str) -> None:
    with pytest.raises(ValidationError):
        make_proposal(agent_id=agent_id)


@pytest.mark.parametrize("tool", ["files", "Files.read", "files.", "files.read.", "files read"])
def test_tool_names_refused(tool: str) -> None:
    with pytest.raises(ValidationError):
        make_proposal(tool=tool)


@pytest.mark.parametrize(
    "params",
    [
        {"ratio": 0.5},
        {"nested": {"deep": [1.0]}},
        {"big": 2**53},
    ],
)
def test_params_outside_the_operation_domain_are_refused(params: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        make_proposal(params=params)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("target", "C:\\Vault\\\u202etxt.exe"),  # right-to-left override
        ("target", "C:\\Vault\\a\u200bb.md"),  # zero-width space
        ("scope", "read \u2066only\u2069"),  # isolates
        ("params", {"path": "safe\u202e"}),
        ("params", {"\u200fkey": 1}),
        ("provenance", {"sources_read": ["doc\u202e.md"]}),
    ],
)
def test_deceptive_characters_are_refused(field: str, value: Any) -> None:
    with pytest.raises(ValidationError, match="invisible or bidirectional"):
        make_proposal(**{field: value})


@pytest.mark.parametrize("value", ["C:\\a\nb.md", "C:\\a\x00b.md", "C:\\a\tb.md"])
def test_single_line_fields_refuse_control_characters(value: str) -> None:
    with pytest.raises(ValidationError, match="control characters"):
        make_proposal(target=value)


def test_card_text_allows_newlines_and_tabs() -> None:
    make_proposal(risks="Line one\n\tLine two")


def test_card_text_refuses_other_control_characters() -> None:
    with pytest.raises(ValidationError, match="control characters"):
        make_proposal(risks="bell\x07")


@pytest.mark.parametrize("field", ["scope", "risks", "target"])
def test_empty_or_oversized_text_is_refused(field: str) -> None:
    with pytest.raises(ValidationError):
        make_proposal(**{field: ""})
    with pytest.raises(ValidationError):
        make_proposal(**{field: "x" * 5000})


def test_request_round_trips_through_canonical_bytes() -> None:
    request = make_request()
    data = request.canonical()
    assert OperationRequest.from_canonical(data) == request
    assert request.canonical() == data
    assert len(request.operation_hash()) == 64


def test_timestamps_serialize_as_utc_seconds() -> None:
    dumped = make_request().model_dump(mode="json")
    assert dumped["created_at"] == "2026-11-28T21:00:00Z"
    assert dumped["expires_at"] == "2026-11-28T21:05:00Z"


def test_equivalent_offsets_produce_the_same_hash() -> None:
    manila = timezone(timedelta(hours=8))
    same_moment = make_request(
        created_at=START.astimezone(manila),
        expires_at=(START + timedelta(minutes=5)).astimezone(manila),
    )
    assert same_moment.operation_hash() == make_request().operation_hash()


def test_from_canonical_refuses_non_canonical_bytes() -> None:
    pretty = make_request().model_dump_json(indent=2).encode()
    with pytest.raises(ValueError, match="canonical"):
        OperationRequest.from_canonical(pretty)


@pytest.mark.parametrize(
    "overrides",
    [
        {"created_at": datetime(2026, 11, 28, 21, 0, 0)},
        {"created_at": START.replace(microsecond=5)},
        {"expires_at": START},
        {"expires_at": START - timedelta(seconds=1)},
        {"expires_at": START + timedelta(minutes=15, seconds=1)},
        {"nonce": "too-short"},
        {"nonce": "q3Jx0b9R2kq7lW1yQ5m8Z+"},
        {"schema_version": 2},
        {"risk_tier": "R3"},
    ],
)
def test_request_rules(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        make_request(**overrides)


def test_fifteen_minutes_is_the_maximum_lifetime() -> None:
    make_request(expires_at=START + timedelta(minutes=15))


def test_requests_are_frozen() -> None:
    request = make_request()
    with pytest.raises(ValidationError):
        request.target = "C:\\elsewhere.md"  # type: ignore[misc]
    assert request.created_at.tzinfo is UTC
