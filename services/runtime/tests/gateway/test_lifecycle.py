"""PermissionGateway: proposing, deciding, consuming and finishing."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest
from sqlalchemy import Engine

from syrion_runtime.gateway import (
    ApprovalError,
    ApprovalStatus,
    PermissionGateway,
    ProposalError,
    RiskTier,
    ToolRegistry,
    bundle_hash,
)
from syrion_runtime.gateway.operation import MAX_TTL

from .support import (
    START,
    FakeClock,
    FakeVerifier,
    evidence_for,
    make_proposal,
    propose_and_approve,
)

RESULT_HASH = "ab" * 32


def _status(gateway: PermissionGateway, approval_id: str) -> ApprovalStatus:
    record = gateway.get(approval_id)
    assert record is not None
    return record.status


# -- propose -----------------------------------------------------------------------------------


def test_propose_stores_a_pending_approval(gateway: PermissionGateway) -> None:
    pending = gateway.propose(make_proposal())
    record = gateway.get(pending.approval_id)
    assert record is not None
    assert record.status is ApprovalStatus.PENDING
    assert record.operation_hash == pending.operation_hash == pending.operation.operation_hash()
    assert record.agent_id == "research"
    assert record.expires_at == START + timedelta(minutes=5)


def test_gateway_sets_tier_reversibility_time_and_nonce(gateway: PermissionGateway) -> None:
    operation = gateway.propose(make_proposal(tool="test.delete")).operation
    assert operation.risk_tier is RiskTier.R2
    assert operation.reversible is False
    assert operation.created_at == START
    assert operation.expires_at == START + timedelta(minutes=5)
    assert len(operation.nonce) == 22


def test_identical_proposals_get_distinct_operations(gateway: PermissionGateway) -> None:
    first = gateway.propose(make_proposal())
    second = gateway.propose(make_proposal())
    assert first.operation.nonce != second.operation.nonce
    assert first.operation_hash != second.operation_hash
    assert first.approval_id != second.approval_id


def test_deny_by_default_with_no_registered_tools(engine: Engine, clock: FakeClock) -> None:
    gateway = PermissionGateway(engine, clock=clock)
    with pytest.raises(ProposalError) as raised:
        gateway.propose(make_proposal())
    assert raised.value.code == "unknown_tool"


def test_unknown_tool_is_refused(gateway: PermissionGateway) -> None:
    with pytest.raises(ProposalError) as raised:
        gateway.propose(make_proposal(tool="test.unregistered"))
    assert raised.value.code == "unknown_tool"


def test_tool_validator_can_refuse(gateway: PermissionGateway) -> None:
    with pytest.raises(ProposalError) as raised:
        gateway.propose(make_proposal(params={"max_bytes": 5_000_000}))
    assert raised.value.code == "invalid_params"


def test_oversized_operation_is_refused(gateway: PermissionGateway) -> None:
    with pytest.raises(ProposalError) as raised:
        gateway.propose(make_proposal(params={"blob": "x" * 70_000}))
    assert raised.value.code == "too_large"


def test_custom_ttl(engine: Engine, registry: ToolRegistry, clock: FakeClock) -> None:
    gateway = PermissionGateway(engine, registry=registry, clock=clock, ttl=timedelta(minutes=2))
    assert gateway.propose(make_proposal()).operation.expires_at == START + timedelta(minutes=2)


@pytest.mark.parametrize("ttl", [timedelta(0), MAX_TTL + timedelta(seconds=1)])
def test_ttl_bounds(engine: Engine, ttl: timedelta) -> None:
    with pytest.raises(ValueError, match="ttl"):
        PermissionGateway(engine, ttl=ttl)


def test_clock_must_be_timezone_aware(engine: Engine, registry: ToolRegistry) -> None:
    gateway = PermissionGateway(
        engine,
        registry=registry,
        clock=lambda: datetime(2026, 11, 28),
    )
    with pytest.raises(ValueError, match="aware"):
        gateway.propose(make_proposal())


# -- approve and deny --------------------------------------------------------------------------


def test_nothing_can_be_approved_without_a_verifier(
    engine: Engine, registry: ToolRegistry, clock: FakeClock
) -> None:
    gateway = PermissionGateway(engine, registry=registry, clock=clock)
    pending = gateway.propose(make_proposal())
    with pytest.raises(ApprovalError) as raised:
        gateway.approve(
            pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
        )
    assert raised.value.code == "verification_failed"
    assert _status(gateway, pending.approval_id) is ApprovalStatus.PENDING


def test_evidence_must_match_the_operation_hash(
    gateway: PermissionGateway, verifier: FakeVerifier
) -> None:
    pending = gateway.propose(make_proposal())
    with pytest.raises(ApprovalError) as raised:
        gateway.approve(pending.approval_id, pending.operation_hash, evidence_for("0" * 64))
    assert raised.value.code == "verification_failed"
    assert verifier.calls == [bundle_hash([pending.operation_hash])]
    assert _status(gateway, pending.approval_id) is ApprovalStatus.PENDING


def test_approve_unknown_or_mismatched(gateway: PermissionGateway) -> None:
    pending = gateway.propose(make_proposal())
    with pytest.raises(ApprovalError) as raised:
        gateway.approve("f" * 32, pending.operation_hash, evidence_for(pending.operation_hash))
    assert raised.value.code == "not_found"
    other = "0" * 64
    with pytest.raises(ApprovalError) as raised:
        gateway.approve(pending.approval_id, other, evidence_for(other))
    assert raised.value.code == "hash_mismatch"


def test_approve_records_the_approver(gateway: PermissionGateway) -> None:
    pending = propose_and_approve(gateway)
    record = gateway.get(pending.approval_id)
    assert record is not None
    assert record.status is ApprovalStatus.APPROVED
    assert record.decided_by == "test-owner"


def test_approve_twice_is_refused(gateway: PermissionGateway) -> None:
    pending = propose_and_approve(gateway)
    with pytest.raises(ApprovalError) as raised:
        gateway.approve(
            pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
        )
    assert raised.value.code == "invalid_state"


def test_denied_operation_cannot_be_approved_or_consumed(gateway: PermissionGateway) -> None:
    pending = gateway.propose(make_proposal())
    gateway.deny(pending.approval_id, pending.operation_hash)
    with pytest.raises(ApprovalError) as raised:
        gateway.approve(
            pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
        )
    assert raised.value.code == "invalid_state"
    with pytest.raises(ApprovalError) as raised:
        gateway.consume(pending.approval_id, pending.operation_hash, "research")
    assert raised.value.code == "invalid_state"
    record = gateway.get(pending.approval_id)
    assert record is not None
    assert record.status is ApprovalStatus.DENIED
    assert record.reason == "denied by owner"


def test_deny_needs_the_right_hash(gateway: PermissionGateway) -> None:
    pending = gateway.propose(make_proposal())
    with pytest.raises(ApprovalError) as raised:
        gateway.deny(pending.approval_id, "0" * 64)
    assert raised.value.code == "hash_mismatch"


# -- cancel ------------------------------------------------------------------------------------


@pytest.mark.parametrize("approve_first", [False, True])
def test_cancel_before_consumption(gateway: PermissionGateway, approve_first: bool) -> None:
    pending = propose_and_approve(gateway) if approve_first else gateway.propose(make_proposal())
    gateway.cancel(pending.approval_id, "emergency stop")
    assert _status(gateway, pending.approval_id) is ApprovalStatus.CANCELLED
    with pytest.raises(ApprovalError) as raised:
        gateway.consume(pending.approval_id, pending.operation_hash, "research")
    assert raised.value.code == "invalid_state"


def test_cannot_cancel_after_consumption(gateway: PermissionGateway) -> None:
    pending = propose_and_approve(gateway)
    gateway.consume(pending.approval_id, pending.operation_hash, "research")
    with pytest.raises(ApprovalError) as raised:
        gateway.cancel(pending.approval_id, "too late")
    assert raised.value.code == "invalid_state"
    with pytest.raises(ApprovalError) as raised:
        gateway.cancel("f" * 32, "missing")
    assert raised.value.code == "not_found"


def test_reason_length_is_bounded(gateway: PermissionGateway) -> None:
    pending = gateway.propose(make_proposal())
    with pytest.raises(ValueError, match="reason"):
        gateway.cancel(pending.approval_id, "")
    with pytest.raises(ValueError, match="reason"):
        gateway.cancel(pending.approval_id, "x" * 257)


# -- consume and finish ------------------------------------------------------------------------


def test_full_lifecycle(gateway: PermissionGateway) -> None:
    pending = propose_and_approve(gateway)
    operation = gateway.consume(pending.approval_id, pending.operation_hash, "research")
    assert operation == pending.operation
    assert operation.operation_hash() == pending.operation_hash
    assert _status(gateway, pending.approval_id) is ApprovalStatus.CONSUMED

    gateway.mark_executed(pending.approval_id, RESULT_HASH)
    record = gateway.get(pending.approval_id)
    assert record is not None
    assert record.status is ApprovalStatus.EXECUTED
    assert record.result_hash == RESULT_HASH


def test_mark_failed(gateway: PermissionGateway) -> None:
    pending = propose_and_approve(gateway)
    gateway.consume(pending.approval_id, pending.operation_hash, "research")
    gateway.mark_failed(pending.approval_id, "tool error")
    record = gateway.get(pending.approval_id)
    assert record is not None
    assert record.status is ApprovalStatus.FAILED
    assert record.reason == "tool error"


def test_cannot_finish_without_consuming(gateway: PermissionGateway) -> None:
    pending = propose_and_approve(gateway)
    with pytest.raises(ApprovalError) as raised:
        gateway.mark_executed(pending.approval_id, RESULT_HASH)
    assert raised.value.code == "invalid_state"
    with pytest.raises(ApprovalError) as raised:
        gateway.mark_failed("f" * 32, "missing")
    assert raised.value.code == "not_found"


def test_cannot_finish_twice(gateway: PermissionGateway) -> None:
    pending = propose_and_approve(gateway)
    gateway.consume(pending.approval_id, pending.operation_hash, "research")
    gateway.mark_executed(pending.approval_id, RESULT_HASH)
    with pytest.raises(ApprovalError):
        gateway.mark_failed(pending.approval_id, "second outcome")


def test_result_hash_format(gateway: PermissionGateway) -> None:
    with pytest.raises(ValueError, match="SHA-256"):
        gateway.mark_executed("f" * 32, "not-a-hash")


def test_consume_unknown_approval(gateway: PermissionGateway) -> None:
    with pytest.raises(ApprovalError) as raised:
        gateway.consume("f" * 32, "0" * 64, "research")
    assert raised.value.code == "not_found"


def test_consume_requires_approval(gateway: PermissionGateway) -> None:
    pending = gateway.propose(make_proposal())
    with pytest.raises(ApprovalError) as raised:
        gateway.consume(pending.approval_id, pending.operation_hash, "research")
    assert raised.value.code == "invalid_state"
    assert _status(gateway, pending.approval_id) is ApprovalStatus.PENDING


# -- expiry ------------------------------------------------------------------------------------


def test_approve_after_expiry_marks_it_expired(
    gateway: PermissionGateway, clock: FakeClock
) -> None:
    pending = gateway.propose(make_proposal())
    clock.advance(minutes=5)
    with pytest.raises(ApprovalError) as raised:
        gateway.approve(
            pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
        )
    assert raised.value.code == "expired"
    assert _status(gateway, pending.approval_id) is ApprovalStatus.EXPIRED
    with pytest.raises(ApprovalError) as raised:
        gateway.consume(pending.approval_id, pending.operation_hash, "research")
    assert raised.value.code == "expired"


def test_expire_stale(gateway: PermissionGateway, clock: FakeClock) -> None:
    pending = gateway.propose(make_proposal())
    approved = propose_and_approve(gateway)
    clock.advance(minutes=1)
    fresh = gateway.propose(make_proposal())
    clock.advance(minutes=4)
    assert gateway.expire_stale() == 2
    assert _status(gateway, pending.approval_id) is ApprovalStatus.EXPIRED
    assert _status(gateway, approved.approval_id) is ApprovalStatus.EXPIRED
    assert _status(gateway, fresh.approval_id) is ApprovalStatus.PENDING
    assert gateway.expire_stale() == 0
