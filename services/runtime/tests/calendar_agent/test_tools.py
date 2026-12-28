"""The two calendar tools refuse any operation that isn't exactly one Syrion event (ADR-0067)."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import Engine

from syrion_runtime.calendar_agent.tools import (
    ADD_TOOL,
    REMOVE_TOOL,
    ToolRefusedError,
    calendar_tools,
)
from syrion_runtime.credentials import MemorySecretStore
from syrion_runtime.gateway import PermissionGateway, ProposalError, RiskTier
from tests.calendar_agent.conftest import CAL_ID, LUNCH, FakeGoogle
from tests.gateway.support import make_proposal

EVENT_ID = "0123456789abcdef0123456789abcdef"


def _add(**params: Any) -> dict[str, Any]:
    return {"event_id": EVENT_ID, "calendar_id": CAL_ID, **LUNCH, **params}


def test_both_tools_are_r1_reversible_and_phone_approvable(
    engine: Engine, secrets: MemorySecretStore
) -> None:
    tools = {t.name: t for t in calendar_tools(engine, secrets)}
    assert set(tools) == {ADD_TOOL, REMOVE_TOOL}
    for tool in tools.values():
        assert tool.risk_tier is RiskTier.R1
        assert tool.reversible
        assert not tool.local_only


@pytest.mark.parametrize(
    ("params", "code"),
    [
        (_add(extra="x"), "bad_params"),
        ({k: v for k, v in _add().items() if k != "notes"}, "bad_params"),
        (_add(event_id="XYZ"), "bad_event"),
        (_add(calendar_id="primary/x"), "bad_calendar"),
        (_add(calendar_id="c0ffee9999@group.calendar.google.com"), "other_calendar"),
        (_add(title=""), "no_title"),
        (_add(title="  Lunch  "), "bad_params"),  # not in its checked form
        (_add(reminder=7), "bad_reminder"),
    ],
)
def test_an_add_that_isnt_one_checked_event_is_refused(
    engine: Engine,
    secrets: MemorySecretStore,
    gateway: PermissionGateway,
    connected: None,
    params: dict[str, Any],
    code: str,
) -> None:
    [add, _] = calendar_tools(engine, secrets)
    operation = make_proposal(agent_id="calendar", tool=ADD_TOOL, params=params)
    with pytest.raises(ToolRefusedError) as error:
        add.validate(operation)
    assert error.value.code == code
    with pytest.raises(ProposalError):
        gateway.propose(operation)


def test_a_remove_names_only_an_event_and_the_calendar(
    gateway: PermissionGateway, connected: None
) -> None:
    good = {"event_id": EVENT_ID, "calendar_id": CAL_ID, "title": "Lunch", "when": "Tue"}
    gateway.propose(make_proposal(agent_id="calendar", tool=REMOVE_TOOL, params=good))
    for bad in ({**good, "title": 5}, {**good, "extra": 1}, {**good, "event_id": "../x"}):
        with pytest.raises(ProposalError):
            gateway.propose(make_proposal(agent_id="calendar", tool=REMOVE_TOOL, params=bad))


def test_running_when_signed_out_is_refused(
    engine: Engine, fake: FakeGoogle, connected: None
) -> None:
    [add, _] = calendar_tools(engine, MemorySecretStore(), transport=fake.transport())
    operation = make_proposal(agent_id="calendar", tool=ADD_TOOL, params=_add())
    add.validate(operation)
    assert add.execute is not None
    with pytest.raises(ToolRefusedError) as error:
        add.execute(operation)  # type: ignore[arg-type]
    assert error.value.code == "not_connected"
