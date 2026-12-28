"""The Calendar agent on a paired phone (ADR-0067): suggestions and cards through the relay."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import Engine

from syrion_runtime.calendar_agent.service import CalendarService
from syrion_runtime.calendar_agent.tools import connector
from syrion_runtime.credentials import MemorySecretStore
from syrion_runtime.relay_client.calendar import LIST_LIMIT, RemoteCalendar
from tests.calendar_agent.conftest import LUNCH, TODAY

from .conftest import World
from .support import SimPhone


@pytest.fixture
def phone(world: World, engine: Engine, secret_store: MemorySecretStore) -> SimPhone:
    service = CalendarService(
        engine,
        secret_store,
        world.gateway,
        connector(engine, secret_store),
        stopped=lambda: False,
        today=lambda: TODAY,
    )
    world.calendar = RemoteCalendar(service)
    phone = SimPhone()
    world.pair(phone)
    return phone


def _ask(world: World, phone: SimPhone, kind: str, **body: Any) -> dict[str, Any]:
    [answer] = world.send(phone, {"type": kind, "rid": "r", **body})
    assert answer["type"] == "result", answer
    assert answer["ok"] is True, answer
    return answer


def _refused(world: World, phone: SimPhone, message: dict[str, Any]) -> str:
    [answer] = world.send(phone, {"rid": "r", **message})
    assert answer["ok"] is False, answer
    return str(answer["error"])


def test_the_phone_suggests_changes_and_lists(world: World, phone: SimPhone) -> None:
    typed = _ask(world, phone, "calendar.suggest", text="pay the rent")["event"]
    assert (typed["source"], typed["start_date"]) == ("phone", "2026-12-28")
    from_chat = _ask(world, phone, "calendar.suggest", text="gym", chat=True)["event"]
    assert from_chat["source"] == "chat"
    made = _ask(world, phone, "calendar.create", **LUNCH)["event"]
    assert made["when"] == "Tue 29 Dec 2026, 12:00 PM to 1:00 PM"
    saved = _ask(world, phone, "calendar.save", id=made["id"], **{**LUNCH, "title": "Lunch 2"})
    assert saved["event"]["title"] == "Lunch 2"
    assert (
        _ask(world, phone, "calendar.discard", id=from_chat["id"])["discarded"] == from_chat["id"]
    )
    listed = _ask(world, phone, "calendar.list")
    assert listed["connected"] is False
    assert [e["title"] for e in listed["events"]] == ["pay the rent", "Lunch 2"]


def test_the_list_fits_one_message(world: World, phone: SimPhone) -> None:
    for day in range(1, LIST_LIMIT + 6):
        _ask(
            world,
            phone,
            "calendar.create",
            **{
                **LUNCH,
                "notes": "n" * 500,
                "start_date": f"2027-01-{day:02d}",
                "end_date": f"2027-01-{day:02d}",
            },
        )
    assert len(_ask(world, phone, "calendar.list")["events"]) == LIST_LIMIT


def test_what_cant_be_done_is_refused(world: World, phone: SimPhone) -> None:
    made = _ask(world, phone, "calendar.create", **LUNCH)["event"]
    assert _refused(world, phone, {"type": "calendar.propose", "id": made["id"]}) == "not_connected"
    assert _refused(world, phone, {"type": "calendar.remove", "id": made["id"]}) == "not_added"
    assert _refused(world, phone, {"type": "calendar.withdraw", "id": made["id"]}) == "not_waiting"
    assert _refused(world, phone, {"type": "calendar.discard", "id": "0" * 32}) == "not_found"
    assert _refused(world, phone, {"type": "calendar.discard", "id": "bad"}) == "bad_request"
    assert _refused(world, phone, {"type": "calendar.create", **LUNCH, "x": 1}) == "bad_request"
    bad_time = {"type": "calendar.create", **LUNCH, "end_time": "11:00"}
    assert _refused(world, phone, bad_time) == "bad_time"
    assert _refused(world, phone, {"type": "calendar.busy", "calendars": []}) == "unknown_type"


def test_without_the_service_the_phone_is_told_so(world: World) -> None:
    phone = SimPhone()
    world.pair(phone)
    [answer] = world.send(phone, {"type": "calendar.list", "rid": "r"})
    assert (answer["ok"], answer["error"]) == (False, "unavailable")
