"""Emergency stop (SECURITY §9, S-09): engaged in one transaction, checked inside every gateway
transaction, kept across restarts, and ended only by a signature over that one stop."""

from __future__ import annotations

import threading
from typing import Any

import pytest
from sqlalchemy import Engine, delete, insert, select, update
from sqlalchemy.exc import IntegrityError

from syrion_runtime.audit import iter_events, verify_chain
from syrion_runtime.gateway import (
    ApprovalError,
    ApprovalItem,
    ApprovalStatus,
    EmergencyStops,
    ExecutionError,
    OperationRequest,
    PermissionGateway,
    ProposalError,
    RiskTier,
    StopError,
    ToolRegistry,
    ToolSpec,
    bundle_hash,
    resume_challenge,
)
from syrion_runtime.storage.database import create_db_engine
from syrion_runtime.storage.models import EmergencyStop

from .support import (
    READ_TOOL,
    FakeClock,
    FakeVerifier,
    evidence_for,
    make_proposal,
    propose_and_approve,
)


def _run(operation: OperationRequest) -> dict[str, Any]:
    return {"ran": operation.target}


RUN_TOOL = ToolSpec("test.run", RiskTier.R0, reversible=True, validate=lambda _: None, execute=_run)


@pytest.fixture
def registry() -> ToolRegistry:
    return ToolRegistry([READ_TOOL, RUN_TOOL])


@pytest.fixture
def stops(engine: Engine, verifier: FakeVerifier, clock: FakeClock) -> EmergencyStops:
    return EmergencyStops(engine, verifier=verifier, clock=clock)


def _signed(stop_id: str) -> dict[str, str]:
    return {"signed": resume_challenge(stop_id)}


def _status(gateway: PermissionGateway, approval_id: str) -> ApprovalStatus:
    record = gateway.get(approval_id)
    assert record is not None
    return record.status


def _events(engine: Engine) -> list[Any]:
    with engine.connect() as connection:
        assert verify_chain(connection).ok
        return list(iter_events(connection))


# -- S-09: a stop blocks every step ------------------------------------------------------------


def test_s09_a_stop_refuses_new_proposals(
    gateway: PermissionGateway, stops: EmergencyStops, engine: Engine
) -> None:
    stops.engage("cli")
    with pytest.raises(ProposalError) as refused:
        gateway.propose(make_proposal())
    assert refused.value.code == "stopped"
    assert gateway.stopped()
    assert _events(engine)[-1].data == {"code": "stopped", "tool": "test.read"}


def test_s09_a_stop_cancels_pending_and_approved_operations(
    gateway: PermissionGateway, stops: EmergencyStops, engine: Engine
) -> None:
    pending = gateway.propose(make_proposal(target="C:\\Vault\\a.md"))
    approved = propose_and_approve(gateway, target="C:\\Vault\\b.md")
    result = stops.engage("cli", "testing")
    assert result.cancelled == 2
    assert not result.already_stopped
    assert result.in_flight == []
    for approval_id in (pending.approval_id, approved.approval_id):
        assert _status(gateway, approval_id) is ApprovalStatus.CANCELLED
        record = gateway.get(approval_id)
        assert record is not None
        assert record.reason == "emergency_stop"
    events = _events(engine)
    engaged = next(e for e in events if e.type == "stop.engaged")
    assert engaged.data == {
        "stop": result.stop_id,
        "source": "cli",
        "cancelled": 2,
        "in_flight": 0,
    }
    cancelled = [e for e in events if e.type == "approval.cancelled"]
    assert {e.approval_id for e in cancelled} == {pending.approval_id, approved.approval_id}
    assert all(e.data == {"reason": "emergency_stop", "stop": result.stop_id} for e in cancelled)
    # The owner's note stays in the stop record, not in the audit log.
    assert all("testing" not in str(e.data) for e in events)


def test_s09_a_stop_refuses_approval(
    gateway: PermissionGateway, stops: EmergencyStops, engine: Engine, verifier: FakeVerifier
) -> None:
    pending = gateway.propose(make_proposal())
    stop_id = stops.engage("cli").stop_id
    stops.resume(stop_id, _signed(stop_id))
    # Re-propose after resume, then stop again before approving.
    pending = gateway.propose(make_proposal(target="C:\\Vault\\again.md"))
    stops.engage("dashboard")
    verifier.calls.clear()
    with pytest.raises(ApprovalError) as refused:
        gateway.approve(
            pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
        )
    assert refused.value.code == "stopped"
    assert verifier.calls == []  # refused before the signature is even checked
    with pytest.raises(ApprovalError) as challenge:
        gateway.bundle_challenge([ApprovalItem(pending.approval_id, pending.operation_hash)])
    assert challenge.value.code == "stopped"


def test_s09_a_stop_refuses_consumption(gateway: PermissionGateway, stops: EmergencyStops) -> None:
    pending = propose_and_approve(gateway)
    stops.engage("cli")
    with pytest.raises(ApprovalError) as refused:
        gateway.consume(pending.approval_id, pending.operation_hash, "research")
    assert refused.value.code == "stopped"
    assert _status(gateway, pending.approval_id) is ApprovalStatus.CANCELLED


def test_s09_a_stop_after_consumption_fails_the_execution(
    gateway: PermissionGateway, stops: EmergencyStops, monkeypatch: pytest.MonkeyPatch
) -> None:
    pending = propose_and_approve(gateway, tool="test.run", params={})
    consume = gateway.consume

    def consume_then_stop(*args: str) -> OperationRequest:
        operation = consume(*args)
        result = stops.engage("hotkey")
        assert [i.approval_id for i in result.in_flight] == [pending.approval_id]
        return operation

    monkeypatch.setattr(gateway, "consume", consume_then_stop)
    with pytest.raises(ExecutionError) as refused:
        gateway.execute(pending.approval_id, pending.operation_hash, "research")
    assert refused.value.code == "stopped"
    record = gateway.get(pending.approval_id)
    assert record is not None
    assert record.status is ApprovalStatus.FAILED
    assert record.reason == "stopped"


def test_s09_the_stop_survives_a_restart(
    database_url: str, registry: ToolRegistry, verifier: FakeVerifier, clock: FakeClock
) -> None:
    first = create_db_engine(database_url)
    EmergencyStops(first, clock=clock).engage("cli")
    first.dispose()
    second = create_db_engine(database_url)  # a new runtime process
    try:
        gateway = PermissionGateway(second, registry=registry, verifier=verifier, clock=clock)
        assert gateway.stopped()
        state = EmergencyStops(second).status()
        assert state is not None
        assert state.source == "cli"
        with pytest.raises(ProposalError):
            gateway.propose(make_proposal())
    finally:
        second.dispose()


def test_deny_and_expiry_still_work_while_stopped(
    gateway: PermissionGateway, stops: EmergencyStops, engine: Engine
) -> None:
    # Nothing is open after a stop, so insert a pending approval as if raced in before it.
    pending = gateway.propose(make_proposal())
    with engine.begin() as connection:
        connection.execute(insert(EmergencyStop).values(id="f" * 32, source="cli", engaged_at=0))
    gateway.deny(pending.approval_id, pending.operation_hash)
    assert _status(gateway, pending.approval_id) is ApprovalStatus.DENIED
    assert gateway.expire_stale() == 0


# -- engaging ----------------------------------------------------------------------------------


def test_stopping_again_changes_nothing_but_is_recorded(
    stops: EmergencyStops, engine: Engine
) -> None:
    first = stops.engage("cli")
    again = stops.engage("dashboard", "pressed twice")
    assert again.already_stopped
    assert again.stop_id == first.stop_id
    assert again.cancelled == 0
    state = stops.status()
    assert state is not None
    assert state.source == "cli"
    assert state.reason is None
    assert _events(engine)[-1].type == "stop.repeated"
    assert _events(engine)[-1].data == {"stop": first.stop_id, "source": "dashboard"}


def test_in_flight_operations_are_listed_not_cancelled(
    gateway: PermissionGateway, stops: EmergencyStops
) -> None:
    pending = propose_and_approve(gateway)
    gateway.consume(pending.approval_id, pending.operation_hash, "research")
    result = stops.engage("cli")
    assert result.cancelled == 0
    (item,) = result.in_flight
    assert (item.approval_id, item.agent_id, item.tool) == (
        pending.approval_id,
        "research",
        "test.read",
    )
    state = stops.status()
    assert state is not None
    assert state.in_flight == result.in_flight
    # The running operation can still record how it ended.
    gateway.mark_executed(pending.approval_id, "a" * 64)
    state = stops.status()
    assert state is not None
    assert state.in_flight == []


def test_listeners_run_once_per_new_stop_and_cannot_undo_it(stops: EmergencyStops) -> None:
    calls: list[str] = []

    def broken(_: str) -> None:
        raise RuntimeError("listener bug")

    stops.add_listener(broken)
    stops.add_listener(calls.append)
    result = stops.engage("cli")
    stops.engage("cli")
    assert calls == [result.stop_id]
    assert stops.status() is not None


@pytest.mark.parametrize("reason", ["x" * 257, "line\nbreak", "tab\there"])
def test_reasons_are_short_printable_text(stops: EmergencyStops, reason: str) -> None:
    with pytest.raises(ValueError, match="printable"):
        stops.engage("cli", reason)
    assert stops.status() is None


def test_blank_reasons_are_dropped_and_sources_checked(stops: EmergencyStops) -> None:
    with pytest.raises(ValueError, match="source"):
        stops.engage("browser")  # type: ignore[arg-type]
    stops.engage("tray", "   ")
    state = stops.status()
    assert state is not None
    assert (state.source, state.reason) == ("tray", None)


# -- resuming ----------------------------------------------------------------------------------


def test_resume_needs_a_signature_over_this_stop(
    gateway: PermissionGateway, stops: EmergencyStops, engine: Engine
) -> None:
    stop_id = stops.engage("cli").stop_id
    assert stops.resume_challenge() == (stop_id, resume_challenge(stop_id))
    for evidence in (None, {}, {"signed": "0" * 64}, {"signed": bundle_hash(["a" * 64])}):
        with pytest.raises(StopError) as refused:
            stops.resume(stop_id, evidence)
        assert refused.value.code == "verification_failed"
    assert gateway.stopped()
    assert stops.resume(stop_id, _signed(stop_id)) == "test-owner"
    assert not gateway.stopped()
    events = _events(engine)
    assert [e.data["code"] for e in events if e.type == "stop.resume_refused"] == [
        "verification_failed"
    ] * 4
    resumed = events[-1]
    assert (resumed.type, resumed.actor, resumed.data) == (
        "stop.resumed",
        "test-owner",
        {"stop": stop_id},
    )


def test_a_resume_for_an_earlier_stop_is_refused(stops: EmergencyStops) -> None:
    old = stops.engage("cli").stop_id
    stops.resume(old, _signed(old))
    new = stops.engage("cli").stop_id
    for attempt in (old, "not-an-id"):
        with pytest.raises(StopError) as refused:
            stops.resume(attempt, _signed(attempt))
        assert refused.value.code == "stale_stop"
    with pytest.raises(StopError) as replayed:
        stops.resume(new, _signed(old))  # the old signature, sent for the new stop
    assert replayed.value.code == "verification_failed"
    assert stops.status() is not None


def test_resume_without_a_stop_is_refused(stops: EmergencyStops) -> None:
    with pytest.raises(StopError) as refused:
        stops.resume_challenge()
    assert refused.value.code == "not_stopped"
    with pytest.raises(StopError) as resumed:
        stops.resume("a" * 32, _signed("a" * 32))
    assert resumed.value.code == "not_stopped"


def test_the_default_verifier_never_resumes(engine: Engine) -> None:
    stops = EmergencyStops(engine)
    stop_id = stops.engage("cli").stop_id
    with pytest.raises(StopError) as refused:
        stops.resume(stop_id, _signed(stop_id))
    assert refused.value.code == "verification_failed"


def test_cancelled_operations_stay_cancelled_after_resume(
    gateway: PermissionGateway, stops: EmergencyStops
) -> None:
    pending = propose_and_approve(gateway)
    stop_id = stops.engage("cli").stop_id
    stops.resume(stop_id, _signed(stop_id))
    with pytest.raises(ApprovalError) as refused:
        gateway.consume(pending.approval_id, pending.operation_hash, "research")
    assert refused.value.code == "invalid_state"
    again = gateway.propose(make_proposal(target="C:\\Vault\\again.md"))
    assert _status(gateway, again.approval_id) is ApprovalStatus.PENDING


def test_resume_challenges_differ_per_stop_and_from_bundles() -> None:
    assert resume_challenge("a" * 32) != resume_challenge("b" * 32)
    assert resume_challenge("a" * 32) != bundle_hash(["a" * 64])
    assert len(resume_challenge("a" * 32)) == 64


# -- the database refuses illegal changes ------------------------------------------------------


def test_triggers_guard_the_stop_records(stops: EmergencyStops, engine: Engine) -> None:
    stop_id = stops.engage("cli", "first").stop_id
    table = EmergencyStop.__table__
    illegal = [
        insert(table).values(id="b" * 32, source="cli", engaged_at=0),  # a second active stop
        delete(table),
        update(table).values(reason="edited"),
        update(table).values(source="tray", resumed_at=10**10, resumed_by="x"),
        update(table).values(engaged_at=1, resumed_at=10**10, resumed_by="x"),
    ]
    for statement in illegal:
        with pytest.raises(IntegrityError), engine.begin() as connection:
            connection.execute(statement)
    stops.resume(stop_id, _signed(stop_id))
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(update(table).values(resumed_at=None, resumed_by=None))  # un-resume
    with pytest.raises(IntegrityError), engine.begin() as connection:
        connection.execute(
            insert(table).values(
                id="c" * 32, source="cli", engaged_at=0, resumed_at=1, resumed_by="x"
            )
        )
    with engine.connect() as connection:
        assert connection.execute(select(table.c.reason)).scalar_one() == "first"


# -- concurrency -------------------------------------------------------------------------------


def _race(workers: list[Any]) -> list[BaseException]:
    barrier = threading.Barrier(len(workers))
    unexpected: list[BaseException] = []
    lock = threading.Lock()

    def wrap(work: Any) -> None:
        try:
            barrier.wait()
            work()
        except BaseException as error:  # noqa: BLE001 - reported by the caller
            with lock:
                unexpected.append(error)

    threads = [threading.Thread(target=wrap, args=(w,)) for w in workers]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    return unexpected


def test_concurrent_stops_create_one_stop(database_url: str, engine: Engine) -> None:
    results: list[bool] = []

    def engage() -> None:
        own = create_db_engine(database_url)
        try:
            results.append(EmergencyStops(own).engage("cli").already_stopped)
        finally:
            own.dispose()

    assert _race([engage] * 6) == []
    assert sorted(results) == [False] + [True] * 5
    with engine.connect() as connection:
        assert len(connection.execute(select(EmergencyStop.id)).all()) == 1


@pytest.mark.parametrize("round_number", range(5))
def test_a_stop_racing_a_consumption_has_one_consistent_outcome(
    gateway: PermissionGateway,
    database_url: str,
    registry: ToolRegistry,
    verifier: FakeVerifier,
    clock: FakeClock,
    round_number: int,
) -> None:
    del round_number
    pending = propose_and_approve(gateway)
    outcome: dict[str, Any] = {}

    def consume() -> None:
        own = create_db_engine(database_url)
        try:
            PermissionGateway(own, registry=registry, verifier=verifier, clock=clock).consume(
                pending.approval_id, pending.operation_hash, "research"
            )
            outcome["consumed"] = True
        except ApprovalError as error:
            outcome["refused"] = error.code
        finally:
            own.dispose()

    def engage() -> None:
        own = create_db_engine(database_url)
        try:
            outcome["stop"] = EmergencyStops(own, clock=clock).engage("cli")
        finally:
            own.dispose()

    assert _race([consume, engage]) == []
    stop = outcome["stop"]
    if outcome.get("consumed"):  # consumed first: running, so listed and not cancelled
        assert _status(gateway, pending.approval_id) is ApprovalStatus.CONSUMED
        assert [i.approval_id for i in stop.in_flight] == [pending.approval_id]
        assert stop.cancelled == 0
    else:  # stopped first: cancelled, and the consumption refused
        assert outcome["refused"] == "stopped"
        assert _status(gateway, pending.approval_id) is ApprovalStatus.CANCELLED
        assert stop.cancelled == 1
