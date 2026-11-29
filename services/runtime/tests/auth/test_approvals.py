"""Passkey-signed approvals (ADR-0004): a real assertion over the bundle hash, checked in the same
transaction that approves the items."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import Engine, select

from syrion_runtime.auth import PasskeyApprovalVerifier, PasskeyAuth
from syrion_runtime.auth.service import _StoredPasskey
from syrion_runtime.gateway import (
    ApprovalError,
    ApprovalItem,
    ApprovalStatus,
    PendingApproval,
    PermissionGateway,
    ToolRegistry,
)
from syrion_runtime.storage.models import Passkey
from tests.gateway.support import DELETE_TOOL, READ_TOOL, FakeClock, make_proposal

from .authenticator import UP, SoftAuthenticator, b64url
from .conftest import ORIGIN


@pytest.fixture
def gateway(auth: PasskeyAuth, engine: Engine, clock: FakeClock) -> PermissionGateway:
    return PermissionGateway(
        engine,
        registry=ToolRegistry([READ_TOOL, DELETE_TOOL]),
        verifier=PasskeyApprovalVerifier(auth),
        clock=clock,
    )


@pytest.fixture
def device(auth: PasskeyAuth) -> SoftAuthenticator:
    device = SoftAuthenticator()
    code = auth.create_enrollment().code
    ceremony = auth.begin_registration(code)
    auth.finish_registration(ceremony.challenge_id, device.register(ceremony.options), "Laptop")
    return device


def _propose(gateway: PermissionGateway, count: int = 1) -> list[PendingApproval]:
    return [gateway.propose(make_proposal(target=f"C:\\Vault\\note-{n}.md")) for n in range(count)]


def _items(pending: list[PendingApproval]) -> list[ApprovalItem]:
    return [ApprovalItem(p.approval_id, p.operation_hash) for p in pending]


def _sign(
    auth: PasskeyAuth,
    gateway: PermissionGateway,
    device: SoftAuthenticator,
    pending: list[PendingApproval],
    **knobs: Any,
) -> dict[str, Any]:
    bundle = gateway.bundle_challenge(_items(pending))
    return device.login(auth.approval_options(bundle), **knobs)


def _status(gateway: PermissionGateway, pending: PendingApproval) -> ApprovalStatus:
    record = gateway.get(pending.approval_id)
    assert record is not None
    return record.status


def _sign_count(engine: Engine) -> int:
    with engine.connect() as connection:
        return connection.execute(select(Passkey.sign_count)).scalar_one()


def _refused(code: str) -> pytest.RaisesExc[ApprovalError]:
    return pytest.raises(ApprovalError, match=f"^{code}")


def test_the_options_ask_for_a_verified_signature_over_the_bundle(
    auth: PasskeyAuth, gateway: PermissionGateway
) -> None:
    pending = _propose(gateway, 2)
    bundle = gateway.bundle_challenge(_items(pending))
    options = auth.approval_options(bundle)
    assert options["challenge"] == b64url(bytes.fromhex(bundle))
    assert options["rpId"] == "localhost"
    assert options["userVerification"] == "required"
    assert options["allowCredentials"] == []


def test_a_passkey_approves_a_card(
    auth: PasskeyAuth, gateway: PermissionGateway, device: SoftAuthenticator, engine: Engine
) -> None:
    pending = _propose(gateway, 3)
    gateway.approve_bundle(_items(pending), _sign(auth, gateway, device, pending))
    (passkey,) = auth.list_passkeys()
    for item in pending:
        record = gateway.get(item.approval_id)
        assert record is not None
        assert record.status is ApprovalStatus.APPROVED
        assert record.decided_by == f"passkey:{passkey.id}"
    assert _sign_count(engine) == device.sign_count


def test_the_same_assertion_cannot_approve_twice(
    auth: PasskeyAuth, gateway: PermissionGateway, device: SoftAuthenticator
) -> None:
    pending = _propose(gateway)
    assertion = _sign(auth, gateway, device, pending)
    gateway.approve_bundle(_items(pending), assertion)
    with _refused("invalid_state"):
        gateway.approve_bundle(_items(pending), assertion)


def test_a_signature_for_another_selection_is_refused(
    auth: PasskeyAuth, gateway: PermissionGateway, device: SoftAuthenticator, engine: Engine
) -> None:
    pending = _propose(gateway, 3)
    assertion = _sign(auth, gateway, device, pending[:2])
    with _refused("verification_failed"):
        gateway.approve_bundle(_items(pending), assertion)
    assert all(_status(gateway, p) is ApprovalStatus.PENDING for p in pending)
    assert _sign_count(engine) == 0


def test_a_login_signature_is_not_an_approval(
    auth: PasskeyAuth, gateway: PermissionGateway, device: SoftAuthenticator
) -> None:
    pending = _propose(gateway)
    login = device.login(auth.begin_login().options)
    with _refused("verification_failed"):
        gateway.approve_bundle(_items(pending), login)


def test_signing_the_bare_operation_hash_is_not_an_approval(
    auth: PasskeyAuth, gateway: PermissionGateway, device: SoftAuthenticator
) -> None:
    (pending,) = _propose(gateway)
    options = auth.approval_options(pending.operation_hash)  # not the bundle hash
    with _refused("verification_failed"):
        gateway.approve(pending.approval_id, pending.operation_hash, device.login(options))


@pytest.mark.parametrize(
    "knobs",
    [
        {"flags": UP},  # no user verification
        {"origin": "http://evil.example"},
        {"rp_id": "evil.example"},
        {"counter": 0},  # the counter must move forward once it has
        {"challenge": b64url(b"\x00" * 32)},
    ],
)
def test_bad_assertions_are_refused(
    auth: PasskeyAuth,
    gateway: PermissionGateway,
    device: SoftAuthenticator,
    knobs: dict[str, Any],
) -> None:
    first = _propose(gateway)
    gateway.approve_bundle(_items(first), _sign(auth, gateway, device, first))  # counter is now 1
    pending = _propose(gateway)
    with _refused("verification_failed"):
        gateway.approve_bundle(_items(pending), _sign(auth, gateway, device, pending, **knobs))
    assert _status(gateway, pending[0]) is ApprovalStatus.PENDING


def test_a_forged_signature_is_refused(
    auth: PasskeyAuth, gateway: PermissionGateway, device: SoftAuthenticator
) -> None:
    from cryptography.hazmat.primitives.asymmetric import ec

    pending = _propose(gateway)
    other = ec.generate_private_key(ec.SECP256R1())
    with _refused("verification_failed"):
        gateway.approve_bundle(_items(pending), _sign(auth, gateway, device, pending, key=other))


def test_an_unknown_passkey_is_refused(
    auth: PasskeyAuth, gateway: PermissionGateway, device: SoftAuthenticator
) -> None:
    pending = _propose(gateway)
    stranger = SoftAuthenticator(user_handle=device.user_handle)
    with _refused("verification_failed"):
        gateway.approve_bundle(_items(pending), _sign(auth, gateway, stranger, pending))


def test_a_revoked_passkey_cannot_approve(
    auth: PasskeyAuth, gateway: PermissionGateway, device: SoftAuthenticator
) -> None:
    pending = _propose(gateway)
    (passkey,) = auth.list_passkeys()
    auth.revoke_passkey(passkey.id, keep_one=False)
    with _refused("verification_failed"):
        gateway.approve_bundle(_items(pending), _sign(auth, gateway, device, pending))


@pytest.mark.parametrize("evidence", [None, "assertion", [], {}])
def test_evidence_that_is_not_an_assertion_is_refused(
    gateway: PermissionGateway, device: SoftAuthenticator, evidence: object
) -> None:
    pending = _propose(gateway)
    with _refused("verification_failed"):
        gateway.approve_bundle(_items(pending), evidence)


def test_the_counter_rolls_back_with_a_refused_card(
    auth: PasskeyAuth,
    engine: Engine,
    clock: FakeClock,
    device: SoftAuthenticator,
) -> None:
    class ThenRefuse(PasskeyApprovalVerifier):
        def verify(self, connection: Any, bundle: str, evidence: object) -> str:
            super().verify(connection, bundle, evidence)
            return ""  # an invalid approver id: the gateway refuses after the counter moved

    gateway = PermissionGateway(
        engine, registry=ToolRegistry([READ_TOOL]), verifier=ThenRefuse(auth), clock=clock
    )
    pending = _propose(gateway)
    with _refused("verification_failed"):
        gateway.approve_bundle(_items(pending), _sign(auth, gateway, device, pending))
    assert _sign_count(engine) == 0
    with engine.connect() as connection:
        assert connection.execute(select(Passkey.last_used_at)).scalar_one() is None


def test_the_counter_update_is_conditional(
    auth: PasskeyAuth,
    gateway: PermissionGateway,
    device: SoftAuthenticator,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pending = _propose(gateway)
    real_find = PasskeyAuth._find_passkey

    def stale(self: PasskeyAuth, credential: dict[str, Any], connection: Any = None) -> Any:
        # A record that disagrees with the database, as if another approval had just used it.
        found = real_find(self, credential, connection)
        return _StoredPasskey(found.id, found.public_key, found.sign_count + 1)

    monkeypatch.setattr(PasskeyAuth, "_find_passkey", stale)
    device.sign_count = 5  # ahead of both, so only the conditional update can refuse it
    with _refused("verification_failed"):
        gateway.approve_bundle(_items(pending), _sign(auth, gateway, device, pending))
    assert _status(gateway, pending[0]) is ApprovalStatus.PENDING


def test_approval_origins_follow_the_login_origins(engine: Engine, clock: FakeClock) -> None:
    other = PasskeyAuth(engine, rp_id="localhost", origins=["http://localhost:9999"], clock=clock)
    device = SoftAuthenticator()
    ceremony = other.begin_registration(other.create_enrollment().code)
    other.finish_registration(
        ceremony.challenge_id,
        device.register(ceremony.options, origin="http://localhost:9999"),
        "X",
    )
    gateway = PermissionGateway(
        engine,
        registry=ToolRegistry([READ_TOOL]),
        verifier=PasskeyApprovalVerifier(other),
        clock=clock,
    )
    pending = _propose(gateway)
    with _refused("verification_failed"):
        gateway.approve_bundle(
            _items(pending), _sign(other, gateway, device, pending, origin=ORIGIN)
        )
