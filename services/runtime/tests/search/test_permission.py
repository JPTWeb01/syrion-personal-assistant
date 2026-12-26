"""The standing permission: off by default, passkey to turn on, 90 days, phone switch."""

from __future__ import annotations

import pytest
from sqlalchemy import Connection, Engine, select

from syrion_runtime.gateway.errors import ApprovalError
from syrion_runtime.search.permission import ChatSearchPermission, enable_challenge
from syrion_runtime.sources import SourceError, Sources
from syrion_runtime.storage.models import AuditEvent
from tests.search.conftest import Clock


class Passkeys:
    def verify_approval(self, connection: Connection, bundle: str, credential: object) -> str:
        if credential != {"signed": bundle}:
            raise ApprovalError("verification_failed", "assertion does not match")
        return "passkey:abc"


def _events(engine: Engine) -> list[tuple[str, str]]:
    with engine.connect() as c:
        return [
            (r.type, r.actor)
            for r in c.execute(select(AuditEvent).where(AuditEvent.type.like("chatsearch.%")))
        ]


def test_everything_starts_off(permission: ChatSearchPermission) -> None:
    assert [(s.switch.name, s.on) for s in permission.states()] == [
        ("vault", False),
        ("chats", False),
        ("jobs", False),
        ("code", False),
        ("mail", False),
        ("phone", False),
    ]
    assert permission.searchable(remote=False) == []


def test_a_passkey_over_the_challenge_turns_it_on_for_90_days(
    permission: ChatSearchPermission, engine: Engine, clock: Clock
) -> None:
    challenge = permission.enable_options("vault")
    assert challenge == enable_challenge("vault", "none")
    with pytest.raises(SourceError) as error:
        permission.enable("vault", {"signed": "something else"}, Passkeys())
    assert error.value.code == "verification_failed"
    assert permission.enable("vault", {"signed": challenge}, Passkeys()) == "passkey:abc"
    state = permission.states()[0]
    assert state.on
    assert state.until == int(clock.ts()) + 90 * 86400
    assert permission.searchable(remote=False) == ["vault"]
    # The same assertion can't turn it on again after it goes off: the state changed.
    permission.disable("vault", actor="owner")
    with pytest.raises(SourceError):
        permission.enable("vault", {"signed": challenge}, Passkeys())
    assert _events(engine) == [
        ("chatsearch.enabled", "passkey:abc"),
        ("chatsearch.disabled", "owner"),
    ]


def test_it_ends_after_90_days(
    permission: ChatSearchPermission, engine: Engine, clock: Clock
) -> None:
    assert permission.enable_at_pc("chats")
    assert not permission.enable_at_pc("chats")
    clock.advance(days=89)
    assert permission.allowed("chats")
    clock.advance(days=1)
    assert not permission.allowed("chats")
    assert permission.states()[1].expired
    assert permission.expire() == ["chats"]
    assert permission.expire() == []
    assert ("chatsearch.expired", "runtime") in _events(engine)


def test_the_vault_switch_needs_the_vault_source(
    permission: ChatSearchPermission, sources: Sources
) -> None:
    permission.enable_at_pc("vault")
    sources.disable("vault", actor="owner")
    assert not permission.allowed("vault")
    with pytest.raises(SourceError) as error:
        permission.enable_options("vault")
    assert error.value.code == "source_off"


def test_a_phone_needs_the_phone_switch(permission: ChatSearchPermission) -> None:
    permission.enable_at_pc("vault")
    permission.enable_at_pc("chats")
    assert permission.searchable(remote=True) == []
    permission.enable_at_pc("phone")
    assert permission.searchable(remote=True) == ["vault", "chats"]


def test_unknown_switches_are_refused(permission: ChatSearchPermission) -> None:
    with pytest.raises(SourceError) as error:
        permission.allowed("notes")
    assert error.value.code == "unknown_switch"


def test_job_finder_needs_its_source_on(permission: ChatSearchPermission, sources: Sources) -> None:
    assert permission.enable_at_pc("jobs")
    assert permission.searchable(remote=False) == ["jobs"]
    sources.disable("jobs", actor="owner")
    assert not permission.allowed("jobs")
    assert permission.searchable(remote=False) == []
    permission.disable("jobs", actor="owner")
    with pytest.raises(SourceError) as error:
        permission.enable_at_pc("jobs")
    assert error.value.code == "source_off"
