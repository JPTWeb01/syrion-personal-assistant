"""Multi-item approval cards (ADR-0006): one signature, exact items, all or nothing."""

from __future__ import annotations

import pytest
from sqlalchemy import Connection, Engine, insert, select

from syrion_runtime.audit import Event, iter_events, verify_chain
from syrion_runtime.canonical import MAX_BUNDLE_ITEMS
from syrion_runtime.gateway import (
    ApprovalError,
    ApprovalItem,
    ApprovalStatus,
    PendingApproval,
    PermissionGateway,
    ToolRegistry,
    bundle_hash,
)
from syrion_runtime.storage.models import RuntimeMeta

from .support import FakeClock, FakeVerifier, evidence_for, make_proposal


def _propose(gateway: PermissionGateway, count: int, **overrides: str) -> list[PendingApproval]:
    return [
        gateway.propose(make_proposal(target=f"C:\\Vault\\note-{n}.md", **overrides))
        for n in range(count)
    ]


def _items(pending: list[PendingApproval]) -> list[ApprovalItem]:
    return [ApprovalItem(p.approval_id, p.operation_hash) for p in pending]


def _evidence(pending: list[PendingApproval]) -> dict[str, str]:
    return evidence_for(*(p.operation_hash for p in pending))


def _status(gateway: PermissionGateway, pending: PendingApproval) -> ApprovalStatus:
    record = gateway.get(pending.approval_id)
    assert record is not None
    return record.status


def _events(engine: Engine, after: int = 0) -> list[Event]:
    with engine.connect() as connection:
        return list(iter_events(connection, after_seq=after))


def _head(engine: Engine) -> int:
    events = _events(engine)
    return events[-1].seq if events else 0


def _refused(code: str) -> pytest.RaisesExc[ApprovalError]:
    return pytest.raises(ApprovalError, match=f"^{code}")


# -- the happy path ---------------------------------------------------------------------------


def test_one_signature_approves_every_selected_item(
    gateway: PermissionGateway, verifier: FakeVerifier, engine: Engine
) -> None:
    pending = _propose(gateway, 3)
    head = _head(engine)
    bundle = gateway.approve_bundle(_items(pending), _evidence(pending))

    assert bundle == bundle_hash([p.operation_hash for p in pending])
    assert verifier.calls == [bundle]
    assert all(_status(gateway, p) is ApprovalStatus.APPROVED for p in pending)
    events = _events(engine, head)
    assert [(e.type, e.approval_id, e.data) for e in events] == [
        ("approval.approved", p.approval_id, {"bundle": bundle, "items": 3}) for p in pending
    ]
    with engine.connect() as connection:
        assert verify_chain(connection).ok


def test_each_item_is_still_consumed_on_its_own(gateway: PermissionGateway) -> None:
    pending = _propose(gateway, 2)
    gateway.approve_bundle(_items(pending), _evidence(pending))
    first, second = pending
    gateway.consume(first.approval_id, first.operation_hash, "research")
    assert _status(gateway, first) is ApprovalStatus.CONSUMED
    assert _status(gateway, second) is ApprovalStatus.APPROVED


def test_the_display_order_does_not_matter(gateway: PermissionGateway) -> None:
    pending = _propose(gateway, 3)
    challenge = gateway.bundle_challenge(_items(pending))
    assert gateway.bundle_challenge(_items(pending[::-1])) == challenge
    assert gateway.approve_bundle(_items(pending[::-1]), _evidence(pending)) == challenge


def test_the_challenge_checks_without_changing_anything(
    gateway: PermissionGateway, verifier: FakeVerifier, engine: Engine
) -> None:
    pending = _propose(gateway, 2)
    head = _head(engine)
    assert gateway.bundle_challenge(_items(pending)) == bundle_hash(
        [p.operation_hash for p in pending]
    )
    assert verifier.calls == []
    assert _head(engine) == head
    assert all(_status(gateway, p) is ApprovalStatus.PENDING for p in pending)


# -- the signature covers exactly the selection -----------------------------------------------


def test_a_signature_for_fewer_items_cannot_approve_more(
    gateway: PermissionGateway,
) -> None:
    pending = _propose(gateway, 3)
    with _refused("verification_failed"):
        gateway.approve_bundle(_items(pending), _evidence(pending[:2]))
    assert all(_status(gateway, p) is ApprovalStatus.PENDING for p in pending)


def test_a_signature_for_more_items_cannot_approve_fewer(gateway: PermissionGateway) -> None:
    pending = _propose(gateway, 3)
    with _refused("verification_failed"):
        gateway.approve_bundle(_items(pending[:2]), _evidence(pending))
    assert all(_status(gateway, p) is ApprovalStatus.PENDING for p in pending)


def test_a_single_operation_hash_is_not_a_signature(gateway: PermissionGateway) -> None:
    (pending,) = _propose(gateway, 1)
    with _refused("verification_failed"):
        gateway.approve(
            pending.approval_id, pending.operation_hash, {"signed": pending.operation_hash}
        )


# -- ADR-0006 rules ---------------------------------------------------------------------------


def test_one_card_holds_one_agent(gateway: PermissionGateway, verifier: FakeVerifier) -> None:
    pending = _propose(gateway, 1, agent_id="research") + _propose(gateway, 1, agent_id="writer")
    with _refused("mixed_agents"):
        gateway.bundle_challenge(_items(pending))
    with _refused("mixed_agents"):
        gateway.approve_bundle(_items(pending), _evidence(pending))
    assert verifier.calls == []
    assert all(_status(gateway, p) is ApprovalStatus.PENDING for p in pending)


def test_a_subagent_is_another_agent(gateway: PermissionGateway) -> None:
    pending = _propose(gateway, 1, agent_id="research") + _propose(
        gateway, 1, agent_id="research.helper"
    )
    with _refused("mixed_agents"):
        gateway.approve_bundle(_items(pending), _evidence(pending))


def test_high_risk_items_are_never_bundled(
    gateway: PermissionGateway, verifier: FakeVerifier
) -> None:
    read = _propose(gateway, 1)
    delete = _propose(gateway, 1, tool="test.delete")
    with _refused("high_risk_bundled"):
        gateway.bundle_challenge(_items(read + delete))
    with _refused("high_risk_bundled"):
        gateway.approve_bundle(_items(read + delete), _evidence(read + delete))
    assert verifier.calls == []
    gateway.approve_bundle(_items(delete), _evidence(delete))
    assert _status(gateway, delete[0]) is ApprovalStatus.APPROVED


def test_two_high_risk_items_are_not_bundled_either(gateway: PermissionGateway) -> None:
    pending = _propose(gateway, 2, tool="test.delete")
    with _refused("high_risk_bundled"):
        gateway.approve_bundle(_items(pending), _evidence(pending))


def test_a_card_holds_at_most_ten_items(gateway: PermissionGateway) -> None:
    assert MAX_BUNDLE_ITEMS == 10
    pending = _propose(gateway, MAX_BUNDLE_ITEMS + 1)
    with _refused("invalid_bundle"):
        gateway.bundle_challenge(_items(pending))
    with _refused("invalid_bundle"):
        gateway.approve_bundle(_items(pending), {"signed": "anything"})
    gateway.approve_bundle(
        _items(pending[:MAX_BUNDLE_ITEMS]), _evidence(pending[:MAX_BUNDLE_ITEMS])
    )


@pytest.mark.parametrize("shape", ["empty", "duplicate"])
def test_malformed_selections_are_refused(gateway: PermissionGateway, shape: str) -> None:
    pending = _propose(gateway, 1)
    items = [] if shape == "empty" else _items(pending) * 2
    with _refused("invalid_bundle"):
        gateway.approve_bundle(items, _evidence(pending))
    assert _status(gateway, pending[0]) is ApprovalStatus.PENDING


@pytest.mark.parametrize(
    ("approval_id", "operation_hash", "code"),
    [
        ("not-an-id", "a" * 64, "not_found"),
        ("0" * 32, "a" * 64, "not_found"),
        (None, "not-a-hash", "hash_mismatch"),
        (None, "b" * 64, "hash_mismatch"),
    ],
)
def test_one_bad_item_refuses_the_whole_card(
    gateway: PermissionGateway, approval_id: str | None, operation_hash: str, code: str
) -> None:
    pending = _propose(gateway, 3)
    bad = ApprovalItem(approval_id or pending[2].approval_id, operation_hash)
    with _refused(code):
        gateway.approve_bundle([*_items(pending[:2]), bad], {"signed": "anything"})
    assert all(_status(gateway, p) is ApprovalStatus.PENDING for p in pending)


def test_an_item_decided_elsewhere_refuses_the_card(gateway: PermissionGateway) -> None:
    pending = _propose(gateway, 3)
    gateway.deny(pending[1].approval_id, pending[1].operation_hash)
    with _refused("invalid_state"):
        gateway.approve_bundle(_items(pending), _evidence(pending))
    assert _status(gateway, pending[0]) is ApprovalStatus.PENDING
    assert _status(gateway, pending[2]) is ApprovalStatus.PENDING


def test_an_expired_item_refuses_the_card_and_is_marked(
    engine: Engine, registry: ToolRegistry, verifier: FakeVerifier, clock: FakeClock
) -> None:
    short = PermissionGateway(engine, registry=registry, verifier=verifier, clock=clock)
    early = _propose(short, 1)
    clock.advance(minutes=2)
    late = _propose(short, 1)
    clock.advance(minutes=3)  # the first item's five minutes are up, the second has two left
    with _refused("expired"):
        short.bundle_challenge(_items(early + late))
    with _refused("expired"):
        short.approve_bundle(_items(early + late), _evidence(early + late))
    assert _status(short, early[0]) is ApprovalStatus.EXPIRED
    assert _status(short, late[0]) is ApprovalStatus.PENDING
    assert verifier.calls == []


# -- atomicity and the audit trail ------------------------------------------------------------


class _WritesThenFails:
    """A verifier that changes state, then refuses: its write must roll back with the card."""

    def __init__(self, approver: str) -> None:
        self.approver = approver

    def verify(self, connection: Connection, bundle: str, evidence: object) -> str:
        connection.execute(insert(RuntimeMeta).values(key="verifier-wrote", value=bundle))
        return self.approver


@pytest.mark.parametrize("approver", ["", "x" * 161, "bad\nid"])
def test_a_refusal_after_the_verifier_rolls_back_its_writes(
    engine: Engine, registry: ToolRegistry, clock: FakeClock, approver: str
) -> None:
    gateway = PermissionGateway(
        engine, registry=registry, verifier=_WritesThenFails(approver), clock=clock
    )
    pending = _propose(gateway, 2)
    with _refused("verification_failed"):
        gateway.approve_bundle(_items(pending), {})
    with engine.connect() as connection:
        assert (
            connection.execute(
                select(RuntimeMeta).where(RuntimeMeta.key == "verifier-wrote")
            ).first()
            is None
        )
    assert all(_status(gateway, p) is ApprovalStatus.PENDING for p in pending)


def test_a_refused_card_is_logged_once_per_item(gateway: PermissionGateway, engine: Engine) -> None:
    pending = _propose(gateway, 2)
    head = _head(engine)
    with _refused("verification_failed"):
        gateway.approve_bundle(_items(pending), {"signed": "forged"})
    assert [
        (e.type, e.actor, e.approval_id, e.operation_hash, e.data) for e in _events(engine, head)
    ] == [
        (
            "approval.refused",
            "owner",
            p.approval_id,
            p.operation_hash,
            {"step": "approve", "code": "verification_failed", "bundle_size": 2},
        )
        for p in pending
    ]


def test_a_shapeless_selection_is_logged_without_ids(
    gateway: PermissionGateway, engine: Engine
) -> None:
    head = _head(engine)
    with _refused("invalid_bundle"):
        gateway.approve_bundle([], {})
    (event,) = _events(engine, head)
    assert (event.type, event.approval_id, event.operation_hash) == ("approval.refused", None, None)
    assert event.data == {"step": "approve", "code": "invalid_bundle"}


# -- listing ----------------------------------------------------------------------------------


def test_only_open_items_are_listed_soonest_first(
    gateway: PermissionGateway, clock: FakeClock
) -> None:
    first = _propose(gateway, 1)
    clock.advance(minutes=1)
    second = _propose(gateway, 1)
    denied = _propose(gateway, 1)
    gateway.deny(denied[0].approval_id, denied[0].operation_hash)
    approved = _propose(gateway, 1)
    gateway.approve_bundle(_items(approved), _evidence(approved))

    listed = gateway.list_pending()
    assert [p.approval_id for p in listed] == [first[0].approval_id, second[0].approval_id]
    assert listed[0].operation == first[0].operation

    clock.advance(minutes=4)  # the first one's time is up
    assert [p.approval_id for p in gateway.list_pending()] == [second[0].approval_id]
