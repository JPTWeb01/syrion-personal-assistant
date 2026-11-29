"""OperationProposal (what an agent submits) and OperationRequest (what the owner approves).

The agent describes the operation. The gateway adds everything the agent must not control: the
schema version, the risk tier and reversibility declared by the tool, the timestamps and the nonce.
The canonical form of the resulting OperationRequest is hashed (SECURITY §3.1), and that hash is
what an approval is bound to.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from syrion_runtime.canonical import (
    CanonicalError,
    canonical_bytes,
    check_json_value,
    sha256_hex,
)

SCHEMA_VERSION = 1
DEFAULT_TTL = timedelta(minutes=5)
MAX_TTL = timedelta(minutes=15)
MAX_OPERATION_BYTES = 64 * 1024

AGENT_ID_PATTERN = r"^[a-z][a-z0-9-]{0,31}(\.[a-z0-9][a-z0-9-]{0,31}){0,3}$"
TOOL_PATTERN = r"^[a-z][a-z0-9_]{0,31}(\.[a-z][a-z0-9_]{0,31}){1,3}$"
NONCE_PATTERN = r"^[A-Za-z0-9_-]{22}$"  # 128 bits, base64url without padding

# Characters that can make text on an approval card read differently from what it is
# ("Trojan Source"): bidirectional overrides, isolates and marks, plus invisible separators.
_DECEPTIVE = re.compile("[؜​‌‎‏‪-‮⁠⁦-⁩﻿]")


def _no_deceptive(value: str) -> str:
    if _DECEPTIVE.search(value):
        raise ValueError("contains invisible or bidirectional control characters")
    return value


def _single_line(value: str) -> str:
    _no_deceptive(value)
    if any(unicodedata.category(c) == "Cc" for c in value):
        raise ValueError("contains control characters")
    return value


def _card_text(value: str) -> str:
    _no_deceptive(value)
    if any(unicodedata.category(c) == "Cc" and c not in "\n\t" for c in value):
        raise ValueError("contains control characters")
    return value


def _strings_in(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, list | tuple):
        return [s for item in value for s in _strings_in(item)]
    if isinstance(value, dict):
        return [s for key, item in value.items() for s in (key, *_strings_in(item))]
    return []


SingleLine = Annotated[str, Field(min_length=1, max_length=4096), AfterValidator(_single_line)]
CardText = Annotated[str, Field(min_length=1, max_length=2000), AfterValidator(_card_text)]
AgentId = Annotated[str, Field(pattern=AGENT_ID_PATTERN)]
ToolName = Annotated[str, Field(pattern=TOOL_PATTERN)]


class RiskTier(StrEnum):
    R0 = "R0"  # read
    R1 = "R1"  # reversible change
    R2 = "R2"  # high risk


class Provenance(BaseModel):
    """What the agent had read before proposing; shown on the card to expose injected intent."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    conversation_id: SingleLine | None = None
    sources_read: tuple[SingleLine, ...] = Field(default=(), max_length=100)


class _OperationFields(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", str_strip_whitespace=False)

    agent_id: AgentId
    tool: ToolName
    target: SingleLine
    params: dict[str, Any] = Field(default_factory=dict)
    scope: CardText
    data_read: CardText
    data_written_or_sent: CardText
    destination: CardText
    expected_result: CardText
    risks: CardText
    provenance: Provenance = Provenance()

    @field_validator("params")
    @classmethod
    def _params_are_canonical_json(cls, value: dict[str, Any]) -> dict[str, Any]:
        try:
            check_json_value(value, path="params")
        except CanonicalError as error:
            raise ValueError(str(error)) from error
        for text in _strings_in(value):
            _no_deceptive(text)
        return value


OperationFields = _OperationFields
"""What proposals and frozen requests share; a tool's validator reads only these fields."""


class OperationProposal(_OperationFields):
    """Submitted by an agent. Carries no tier, expiry or nonce: the gateway sets those."""


def _utc_second(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("timestamps must include a time zone")
    if value.microsecond:
        raise ValueError("timestamps are whole seconds")
    return value.astimezone(UTC)


UtcSecond = Annotated[datetime, AfterValidator(_utc_second)]


class OperationRequest(_OperationFields):
    """The frozen operation shown on the approval card and executed after consumption."""

    schema_version: Literal[1]
    risk_tier: RiskTier
    reversible: bool
    created_at: UtcSecond
    expires_at: UtcSecond
    nonce: Annotated[str, Field(pattern=NONCE_PATTERN)]

    @model_validator(mode="after")
    def _expiry_window(self) -> Self:
        lifetime = self.expires_at - self.created_at
        if lifetime <= timedelta(0):
            raise ValueError("expires_at must be after created_at")
        if lifetime > MAX_TTL:
            raise ValueError(f"an operation may live at most {MAX_TTL}")
        return self

    @field_serializer("created_at", "expires_at")
    def _rfc3339(self, value: datetime) -> str:
        return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def canonical(self) -> bytes:
        """RFC 8785 bytes: the exact form that is stored, hashed and (in 2c) signed."""
        return canonical_bytes(self.model_dump(mode="json"))

    def operation_hash(self) -> str:
        return sha256_hex(self.canonical())

    @classmethod
    def from_canonical(cls, data: bytes) -> OperationRequest:
        """Rebuild a stored operation and prove it round-trips to the same bytes."""
        operation = cls.model_validate_json(data)
        if operation.canonical() != data:
            raise ValueError("stored operation is not in canonical form")
        return operation
