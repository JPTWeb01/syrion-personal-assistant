"""Helpers shared by the gateway tests."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Connection

from syrion_runtime.gateway import (
    ApprovalError,
    OperationFields,
    OperationProposal,
    OperationRequest,
    PendingApproval,
    PermissionGateway,
    RiskTier,
    ToolSpec,
    bundle_hash,
)

START = datetime(2026, 11, 28, 21, 0, 0, tzinfo=UTC)
NONCE = "q3Jx0b9R2kq7lW1yQ5m8Zg"


class FakeClock:
    def __init__(self, start: datetime = START) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


class FakeVerifier:
    """Accepts evidence only when it names the exact bundle hash, like a passkey challenge."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def verify(self, connection: Connection, bundle: str, evidence: object) -> str:
        self.calls.append(bundle)
        if evidence != {"signed": bundle}:
            raise ApprovalError("verification_failed", "evidence does not match")
        return "test-owner"


def evidence_for(*operation_hashes: str) -> dict[str, str]:
    """What the owner's passkey would sign to approve exactly these operations."""
    return {"signed": bundle_hash(list(operation_hashes))}


def _accept(_proposal: OperationFields) -> None:
    return None


def _small_reads_only(proposal: OperationFields) -> None:
    if proposal.params.get("max_bytes", 0) > 1_000_000:
        raise ValueError("max_bytes too large")


READ_TOOL = ToolSpec("test.read", RiskTier.R0, reversible=True, validate=_small_reads_only)
DELETE_TOOL = ToolSpec("test.delete", RiskTier.R2, reversible=False, validate=_accept)
# An R1 write that is approved only on the PC, like the note writes (ADR-0030).
LOCAL_WRITE_TOOL = ToolSpec(
    "test.local_write", RiskTier.R1, reversible=True, validate=_accept, local_only=True
)

PROPOSAL_FIELDS: dict[str, Any] = {
    "agent_id": "research",
    "tool": "test.read",
    "target": "C:\\Vault\\04_Projects\\syrion.md",
    "params": {"max_bytes": 65536},
    "scope": "read: a single file",
    "data_read": "Contents of that file, classification PRIVATE",
    "data_written_or_sent": "None",
    "destination": "Local only",
    "expected_result": "Note text returned to the agent",
    "risks": "Note content enters the model context",
    "provenance": {"conversation_id": "conv-1", "sources_read": []},
}


def make_proposal(**overrides: Any) -> OperationProposal:
    return OperationProposal.model_validate({**PROPOSAL_FIELDS, **overrides})


def make_request(**overrides: Any) -> OperationRequest:
    fields: dict[str, Any] = {
        **PROPOSAL_FIELDS,
        "schema_version": 1,
        "risk_tier": "R0",
        "reversible": True,
        "created_at": START,
        "expires_at": START + timedelta(minutes=5),
        "nonce": NONCE,
    }
    return OperationRequest.model_validate({**fields, **overrides})


def propose_and_approve(gateway: PermissionGateway, **overrides: Any) -> PendingApproval:
    pending = gateway.propose(make_proposal(**overrides))
    gateway.approve(
        pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
    )
    return pending
