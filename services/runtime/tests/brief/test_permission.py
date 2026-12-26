"""The brief's switches (ADR-0036): off by default, passkey on the PC, 90 days, audited."""

from __future__ import annotations

import pytest
from sqlalchemy import Connection, Engine, select

from syrion_runtime.brief.permission import BriefPermission
from syrion_runtime.gateway.errors import ApprovalError
from syrion_runtime.search.permission import enable_challenge, switch_challenge
from syrion_runtime.sources import SourceError, Sources
from syrion_runtime.storage.models import AuditEvent
from tests.search.conftest import Clock


class Passkeys:
    def verify_approval(self, connection: Connection, bundle: str, credential: object) -> str:
        if credential != {"signed": bundle}:
            raise ApprovalError("verification_failed", "assertion does not match")
        return "passkey:abc"


def _events(engine: Engine, prefix: str) -> list[tuple[str, str]]:
    with engine.connect() as c:
        return [
            (r.type, r.actor)
            for r in c.execute(select(AuditEvent).where(AuditEvent.type.like(f"{prefix}.%")))
        ]


def test_everything_starts_off(permission: BriefPermission) -> None:
    assert [(s.switch.name, s.on) for s in permission.states()] == [
        ("jobs", False),
        ("inbox", False),
        ("projects", False),
        ("deadlines", False),
        ("websites", False),
        ("review", False),
        ("applications", False),
        ("study", False),
        ("repos", False),
        ("mail", False),
        ("phone", False),
    ]
    assert permission.allowed_sections() == dict.fromkeys(
        (
            "jobs",
            "inbox",
            "projects",
            "deadlines",
            "websites",
            "review",
            "applications",
            "study",
            "repos",
            "mail",
            "phone",
        ),
        False,
    )


def test_a_passkey_turns_a_switch_on_for_90_days_and_it_expires(
    permission: BriefPermission, engine: Engine, clock: Clock
) -> None:
    challenge = permission.enable_options("inbox")
    assert challenge == switch_challenge("syrion.brief.enable", "inbox", "none")
    # Not the Chat search challenge: an assertion for one can't turn on the other.
    assert challenge != enable_challenge("inbox", "none")
    with pytest.raises(SourceError) as error:
        permission.enable("inbox", {"signed": "something else"}, Passkeys())
    assert error.value.code == "verification_failed"
    assert permission.enable("inbox", {"signed": challenge}, Passkeys()) == "passkey:abc"
    assert permission.allowed("inbox")
    clock.advance(days=89)
    assert permission.expire() == []
    clock.advance(days=1)
    assert permission.expire() == ["inbox"]
    assert not permission.allowed("inbox")
    assert permission.disable("inbox", actor="owner") is False
    assert _events(engine, "brief") == [
        ("brief.enabled", "passkey:abc"),
        ("brief.expired", "runtime"),
    ]
    assert _events(engine, "chatsearch") == []


def test_a_section_needs_its_source(
    permission: BriefPermission, sources: Sources, engine: Engine
) -> None:
    sources.disable("vault", actor="owner")
    for name in ("inbox", "projects", "deadlines"):
        with pytest.raises(SourceError) as error:
            permission.enable_options(name)
        assert error.value.code == "source_off"
    permission.enable_at_pc("jobs")
    permission.enable_at_pc("phone")  # needs no source
    sources.disable("jobs", actor="owner")
    # A source turned off later turns the section off too, without touching the switch.
    assert permission.allowed_sections() == {
        "jobs": False,
        "inbox": False,
        "projects": False,
        "deadlines": False,
        "websites": False,
        "review": False,
        "applications": False,
        "study": False,
        "repos": False,
        "mail": False,
        "phone": True,
    }
    assert _events(engine, "brief") == [("brief.enabled", "owner"), ("brief.enabled", "owner")]


def test_turning_off_is_always_allowed(permission: BriefPermission, engine: Engine) -> None:
    permission.enable_at_pc("projects")
    assert permission.disable("projects", actor="owner") is True
    assert not permission.allowed("projects")
    assert _events(engine, "brief")[-1] == ("brief.disabled", "owner")


def test_an_unknown_switch_is_refused(permission: BriefPermission) -> None:
    with pytest.raises(SourceError):
        permission.enable_options("vault")
