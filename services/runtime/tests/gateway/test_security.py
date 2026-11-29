"""Required security tests for the gateway core (SECURITY §15).

Covered here: S-05, S-06, S-07, S-08 (a subagent cannot use its parent's approval) and S-13.
S-01 to S-03 are in tests/tools with the real file tools; the bypass half of S-08 is in
test_boundary.py.
"""

from __future__ import annotations

import threading
from typing import Any

import pytest
from sqlalchemy import Engine, text

from syrion_runtime.audit import iter_events, verify_chain
from syrion_runtime.canonical import canonical_bytes, sha256_hex
from syrion_runtime.gateway import (
    ApprovalError,
    ApprovalStatus,
    OperationRequest,
    PermissionGateway,
    ToolRegistry,
)
from syrion_runtime.storage.database import create_db_engine

from .support import FakeClock, FakeVerifier, evidence_for, make_proposal, propose_and_approve


def _status(gateway: PermissionGateway, approval_id: str) -> ApprovalStatus:
    record = gateway.get(approval_id)
    assert record is not None
    return record.status


def _changed(value: Any) -> Any:
    """A different value of the same JSON type."""
    if isinstance(value, bool):
        return not value
    if isinstance(value, int):
        return value + 1
    if isinstance(value, str):
        if value.endswith("Z") and value[:4].isdigit():  # timestamp: move it by one second
            return value[:-3] + f"{(int(value[-3:-1]) + 1) % 60:02d}Z"
        return value + "x"
    if isinstance(value, dict):
        return {**value, "added": True}
    raise AssertionError(f"unexpected field type {type(value)}")


# -- S-05 --------------------------------------------------------------------------------------


def test_s05_changing_any_field_invalidates_the_approval(gateway: PermissionGateway) -> None:
    pending = propose_and_approve(gateway)
    original = pending.operation.model_dump(mode="json")
    assert set(original) == set(OperationRequest.model_fields)  # every field is exercised

    for field, value in original.items():
        altered = {**original, field: _changed(value)}
        altered_hash = sha256_hex(canonical_bytes(altered))
        assert altered_hash != pending.operation_hash, field
        with pytest.raises(ApprovalError) as raised:
            gateway.consume(pending.approval_id, altered_hash, "research")
        assert raised.value.code == "hash_mismatch", field

    assert _status(gateway, pending.approval_id) is ApprovalStatus.APPROVED
    gateway.consume(pending.approval_id, pending.operation_hash, "research")


def test_s05_executes_the_frozen_operation_not_a_later_copy(gateway: PermissionGateway) -> None:
    proposal = make_proposal(params={"max_bytes": 100})
    pending = gateway.propose(proposal)
    proposal.params["max_bytes"] = 999_999  # the agent mutates its own object afterwards
    gateway.approve(
        pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
    )
    operation = gateway.consume(pending.approval_id, pending.operation_hash, "research")
    assert operation.params == {"max_bytes": 100}


def test_s05_tampered_storage_is_detected(gateway: PermissionGateway, engine: Engine) -> None:
    pending = propose_and_approve(gateway)
    tampered = pending.operation.canonical().replace(b"65536", b"99999")
    with engine.begin() as connection:
        # Only possible by removing the immutability trigger, as an attacker with file access could.
        connection.execute(text("DROP TRIGGER operations_no_update"))
        connection.execute(
            text("UPDATE operations SET canonical = :c WHERE hash = :h"),
            {"c": tampered, "h": pending.operation_hash},
        )
    with pytest.raises(ApprovalError) as raised:
        gateway.consume(pending.approval_id, pending.operation_hash, "research")
    assert raised.value.code == "integrity_error"
    record = gateway.get(pending.approval_id)
    assert record is not None
    assert record.status is ApprovalStatus.CANCELLED
    assert record.reason == "integrity_error"


# -- S-06 --------------------------------------------------------------------------------------


def test_s06_expired_approval_cannot_be_consumed(
    gateway: PermissionGateway, clock: FakeClock
) -> None:
    pending = propose_and_approve(gateway)
    clock.advance(minutes=5)  # exactly at expires_at counts as expired
    with pytest.raises(ApprovalError) as raised:
        gateway.consume(pending.approval_id, pending.operation_hash, "research")
    assert raised.value.code == "expired"
    assert _status(gateway, pending.approval_id) is ApprovalStatus.EXPIRED


def test_s06_last_second_is_still_valid(gateway: PermissionGateway, clock: FakeClock) -> None:
    pending = propose_and_approve(gateway)
    clock.advance(minutes=4, seconds=59)
    gateway.consume(pending.approval_id, pending.operation_hash, "research")


# -- S-07 --------------------------------------------------------------------------------------


def test_s07_consumed_approval_cannot_be_replayed(gateway: PermissionGateway) -> None:
    pending = propose_and_approve(gateway)
    gateway.consume(pending.approval_id, pending.operation_hash, "research")
    with pytest.raises(ApprovalError) as raised:
        gateway.consume(pending.approval_id, pending.operation_hash, "research")
    assert raised.value.code == "invalid_state"


@pytest.mark.parametrize("round_number", range(5))
def test_s07_concurrent_consumption_succeeds_exactly_once(
    gateway: PermissionGateway,
    database_url: str,
    registry: ToolRegistry,
    verifier: FakeVerifier,
    clock: FakeClock,
    round_number: int,
) -> None:
    del round_number
    pending = propose_and_approve(gateway)
    workers = 8
    barrier = threading.Barrier(workers)
    successes: list[OperationRequest] = []
    refusals: list[str] = []
    unexpected: list[BaseException] = []
    lock = threading.Lock()

    def attempt() -> None:
        engine = create_db_engine(database_url)  # a separate connection pool per worker
        own_gateway = PermissionGateway(engine, registry=registry, verifier=verifier, clock=clock)
        try:
            barrier.wait()
            operation = own_gateway.consume(pending.approval_id, pending.operation_hash, "research")
            with lock:
                successes.append(operation)
        except ApprovalError as error:
            with lock:
                refusals.append(error.code)
        except BaseException as error:  # noqa: BLE001 - reported by the assertion below
            with lock:
                unexpected.append(error)
        finally:
            engine.dispose()

    threads = [threading.Thread(target=attempt) for _ in range(workers)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)

    assert unexpected == []
    assert len(successes) == 1
    assert refusals == ["invalid_state"] * (workers - 1)
    assert _status(gateway, pending.approval_id) is ApprovalStatus.CONSUMED

    # One consumption and every refusal landed in a single intact chain.
    check = create_db_engine(database_url)
    try:
        with check.connect() as connection:
            types = [event.type for event in iter_events(connection)]
            assert verify_chain(connection).ok
    finally:
        check.dispose()
    assert types.count("approval.consumed") == 1
    assert types.count("approval.refused") == workers - 1


# -- S-08 and S-13 -----------------------------------------------------------------------------


def test_s13_approval_for_one_agent_is_rejected_for_another(gateway: PermissionGateway) -> None:
    pending = propose_and_approve(gateway, agent_id="research")
    with pytest.raises(ApprovalError) as raised:
        gateway.consume(pending.approval_id, pending.operation_hash, "writer")
    assert raised.value.code == "agent_mismatch"
    assert _status(gateway, pending.approval_id) is ApprovalStatus.APPROVED
    gateway.consume(pending.approval_id, pending.operation_hash, "research")


@pytest.mark.parametrize(
    ("owner", "user"),
    [("research", "research.web-1"), ("research.web-1", "research"), ("research", "research.")],
)
def test_s08_subagent_and_parent_do_not_share_approvals(
    gateway: PermissionGateway, owner: str, user: str
) -> None:
    pending = propose_and_approve(gateway, agent_id=owner)
    with pytest.raises(ApprovalError) as raised:
        gateway.consume(pending.approval_id, pending.operation_hash, user)
    assert raised.value.code == "agent_mismatch"
    assert _status(gateway, pending.approval_id) is ApprovalStatus.APPROVED
