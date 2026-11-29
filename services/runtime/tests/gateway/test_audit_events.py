"""Every gateway step leaves exactly the right audit trail, committed with the change itself."""

from __future__ import annotations

import json
from typing import Any

import pytest
from sqlalchemy import Engine

from syrion_runtime.audit import Event, iter_events, verify_chain
from syrion_runtime.gateway import (
    ApprovalError,
    ApprovalStatus,
    PermissionGateway,
    ProposalError,
)

from .support import PROPOSAL_FIELDS, FakeClock, evidence_for, make_proposal, propose_and_approve

RESULT_HASH = "ab" * 32


def _events(engine: Engine, after: int = 0) -> list[Event]:
    with engine.connect() as connection:
        return list(iter_events(connection, after_seq=after))


def _types(engine: Engine, after: int = 0) -> list[str]:
    return [event.type for event in _events(engine, after)]


def _head(engine: Engine) -> int:
    events = _events(engine)
    return events[-1].seq if events else 0


def _assert_chain_ok(engine: Engine) -> None:
    with engine.connect() as connection:
        assert verify_chain(connection).ok


def test_full_lifecycle_trail(gateway: PermissionGateway, engine: Engine) -> None:
    pending = propose_and_approve(gateway)
    gateway.consume(pending.approval_id, pending.operation_hash, "research")
    gateway.mark_executed(pending.approval_id, RESULT_HASH)

    events = _events(engine)
    assert [(e.type, e.actor) for e in events] == [
        ("operation.proposed", "research"),
        ("approval.approved", "test-owner"),
        ("approval.consumed", "research"),
        ("operation.executed", "runtime"),
    ]
    assert {e.approval_id for e in events} == {pending.approval_id}
    assert events[0].operation_hash == pending.operation_hash
    assert events[0].data == {"tool": "test.read", "risk_tier": "R0"}
    assert events[3].data == {"result_hash": RESULT_HASH}
    _assert_chain_ok(engine)


@pytest.mark.parametrize(
    ("action", "expected"),
    [
        ("deny", ("approval.denied", "owner", {"reason": "denied by owner"})),
        ("cancel", ("approval.cancelled", "owner", {"reason": "not needed"})),
    ],
)
def test_decision_events(
    gateway: PermissionGateway,
    engine: Engine,
    action: str,
    expected: tuple[str, str, dict[str, Any]],
) -> None:
    pending = gateway.propose(make_proposal())
    if action == "deny":
        gateway.deny(pending.approval_id, pending.operation_hash)
    else:
        gateway.cancel(pending.approval_id, "not needed")
    last = _events(engine)[-1]
    assert (last.type, last.actor, last.data) == expected


def test_failed_execution_event(gateway: PermissionGateway, engine: Engine) -> None:
    pending = propose_and_approve(gateway)
    gateway.consume(pending.approval_id, pending.operation_hash, "research")
    gateway.mark_failed(pending.approval_id, "tool error")
    last = _events(engine)[-1]
    assert (last.type, last.data) == ("operation.failed", {"reason": "tool error"})


def test_expiry_events(gateway: PermissionGateway, engine: Engine, clock: FakeClock) -> None:
    first = gateway.propose(make_proposal())
    second = propose_and_approve(gateway)
    clock.advance(minutes=5)
    head = _head(engine)
    assert gateway.expire_stale() == 2
    events = _events(engine, head)
    assert [e.type for e in events] == ["approval.expired", "approval.expired"]
    assert {e.approval_id for e in events} == {first.approval_id, second.approval_id}
    assert {e.actor for e in events} == {"runtime"}


@pytest.mark.parametrize(
    ("overrides", "code"),
    [
        ({"tool": "test.unregistered"}, "unknown_tool"),
        ({"params": {"max_bytes": 5_000_000}}, "invalid_params"),
        ({"params": {"blob": "x" * 70_000}}, "too_large"),
    ],
)
def test_refused_proposals_are_recorded(
    gateway: PermissionGateway, engine: Engine, overrides: dict[str, Any], code: str
) -> None:
    with pytest.raises(ProposalError):
        gateway.propose(make_proposal(**overrides))
    (event,) = _events(engine)
    assert (event.type, event.actor, event.approval_id) == ("operation.refused", "research", None)
    assert event.data["code"] == code


def test_refused_steps_are_recorded(gateway: PermissionGateway, engine: Engine) -> None:
    pending = propose_and_approve(gateway, agent_id="research")
    head = _head(engine)

    with pytest.raises(ApprovalError):
        gateway.consume(pending.approval_id, pending.operation_hash, "writer")
    with pytest.raises(ApprovalError):
        gateway.consume(pending.approval_id, "0" * 64, "research")
    with pytest.raises(ApprovalError):
        gateway.approve(pending.approval_id, pending.operation_hash, {"signed": "forged"})
    gateway.consume(pending.approval_id, pending.operation_hash, "research")
    with pytest.raises(ApprovalError):
        gateway.consume(pending.approval_id, pending.operation_hash, "research")

    summary = [(e.type, e.actor, e.data) for e in _events(engine, head)]
    assert summary == [
        ("approval.refused", "writer", {"step": "consume", "code": "agent_mismatch"}),
        ("approval.refused", "research", {"step": "consume", "code": "hash_mismatch"}),
        # Already approved: refused before the verifier is even asked.
        ("approval.refused", "owner", {"step": "approve", "code": "invalid_state"}),
        ("approval.consumed", "research", {}),
        ("approval.refused", "research", {"step": "consume", "code": "invalid_state"}),
    ]
    _assert_chain_ok(engine)


def test_verification_failure_is_recorded(gateway: PermissionGateway, engine: Engine) -> None:
    pending = gateway.propose(make_proposal())
    with pytest.raises(ApprovalError):
        gateway.approve(pending.approval_id, pending.operation_hash, evidence_for("0" * 64))
    last = _events(engine)[-1]
    assert last.data == {"step": "approve", "code": "verification_failed"}


def test_malformed_identifiers_are_not_written_to_the_log(
    gateway: PermissionGateway, engine: Engine
) -> None:
    with pytest.raises(ApprovalError):
        gateway.consume("<script>", "not a hash", "Not An Agent\n")
    (event,) = _events(engine)
    assert event.actor == "invalid-agent-id"
    assert event.approval_id is None
    assert event.operation_hash is None
    assert event.data == {"step": "consume", "code": "not_found"}


def test_expiry_on_consume_records_both_steps(
    gateway: PermissionGateway, engine: Engine, clock: FakeClock
) -> None:
    pending = propose_and_approve(gateway)
    clock.advance(minutes=6)
    head = _head(engine)
    with pytest.raises(ApprovalError):
        gateway.consume(pending.approval_id, pending.operation_hash, "research")
    assert _types(engine, head) == ["approval.expired", "approval.refused"]


def test_integrity_failure_trail(gateway: PermissionGateway, engine: Engine) -> None:
    pending = propose_and_approve(gateway)
    with engine.begin() as connection:
        connection.exec_driver_sql("DROP TRIGGER operations_no_update")
        connection.exec_driver_sql(
            "UPDATE operations SET canonical = ? WHERE hash = ?",
            (pending.operation.canonical().replace(b"65536", b"99999"), pending.operation_hash),
        )
    head = _head(engine)
    with pytest.raises(ApprovalError):
        gateway.consume(pending.approval_id, pending.operation_hash, "research")
    events = _events(engine, head)
    assert [e.type for e in events] == ["approval.integrity_error", "approval.cancelled"]
    assert events[0].data == {"problem": "stored bytes do not match the approved hash"}
    assert events[1].data == {"reason": "integrity_error"}


def test_no_parameters_or_content_reach_the_log(gateway: PermissionGateway, engine: Engine) -> None:
    pending = propose_and_approve(gateway, params={"max_bytes": 65536, "query": "salary-2026"})
    gateway.consume(pending.approval_id, pending.operation_hash, "research")
    stored = json.dumps([e.data for e in _events(engine)])
    for secret_ish in ("salary-2026", "65536", PROPOSAL_FIELDS["target"], "Vault"):
        assert secret_ish not in stored


def test_audit_failure_rolls_back_the_state_change(
    gateway: PermissionGateway, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    pending = gateway.propose(make_proposal())
    head = _head(engine)

    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("audit log unavailable")

    monkeypatch.setattr("syrion_runtime.gateway.service.append_event", broken)
    with pytest.raises(RuntimeError, match="audit log unavailable"):
        gateway.approve(
            pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
        )
    monkeypatch.undo()

    record = gateway.get(pending.approval_id)
    assert record is not None
    assert record.status is ApprovalStatus.PENDING
    assert _head(engine) == head


def test_failed_proposal_audit_leaves_no_operation(
    gateway: PermissionGateway, engine: Engine, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("audit log unavailable")

    monkeypatch.setattr("syrion_runtime.gateway.service.append_event", broken)
    with pytest.raises(RuntimeError):
        gateway.propose(make_proposal())
    monkeypatch.undo()
    with engine.connect() as connection:
        assert connection.exec_driver_sql("SELECT count(*) FROM operations").scalar() == 0
        assert connection.exec_driver_sql("SELECT count(*) FROM approvals").scalar() == 0
