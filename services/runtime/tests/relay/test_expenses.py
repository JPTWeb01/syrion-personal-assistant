"""Expenses on a paired phone (ADR-0066): the report only; the settings stay on the PC."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import Engine

from syrion_runtime.expenses.periods import Settings
from syrion_runtime.expenses.service import ExpensesService
from tests.expenses.conftest import TODAY, receipt

from .conftest import World
from .support import SimPhone


@pytest.fixture
def phone(world: World, engine: Engine) -> SimPhone:
    world.expenses = ExpensesService(engine, today=lambda: TODAY)
    phone = SimPhone()
    world.pair(phone)
    return phone


def _ask(world: World, phone: SimPhone, kind: str, **body: Any) -> dict[str, Any]:
    [answer] = world.send(phone, {"type": kind, "rid": "r", **body})
    assert answer["type"] == "result", answer
    return answer


def test_the_phone_sees_a_period_and_the_newest_30(
    world: World, phone: SimPhone, engine: Engine
) -> None:
    for day in range(1, 32):
        receipt(engine, f"2026-12-{day:02d}", 100)
    found = _ask(world, phone, "expenses.report")
    assert found["ok"] is True
    assert (found["start"], found["total"], found["count"]) == ("2026-12-01", 3100, 31)
    assert len(found["receipts"]) == 30
    week = _ask(world, phone, "expenses.report", period="week", offset=-1)
    assert (week["start"], week["total"]) == ("2026-12-14", 700)


def test_what_the_phone_cant_do_is_refused(world: World, phone: SimPhone) -> None:
    assert world.expenses is not None
    world.expenses.save_settings(Settings(), actor="owner")
    for message, error in (
        ({"type": "expenses.settings", "period": "day"}, "unknown_type"),
        ({"type": "expenses.report", "period": "year"}, "bad_request"),
        ({"type": "expenses.report", "offset": 5}, "bad_request"),
        ({"type": "expenses.report", "period": "payday"}, "payday_needed"),
    ):
        [answer] = world.send(phone, {"rid": "r", **message})
        assert (answer["ok"], answer["error"]) == (False, error)


def test_without_the_service_the_phone_is_told_so(world: World) -> None:
    phone = SimPhone()
    world.pair(phone)
    [answer] = world.send(phone, {"type": "expenses.report", "rid": "r"})
    assert (answer["ok"], answer["error"]) == (False, "unavailable")
