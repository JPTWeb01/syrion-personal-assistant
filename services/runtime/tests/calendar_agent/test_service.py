"""Suggest, warn of clashes, put on a card, and add only once approved (ADR-0067)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from sqlalchemy import Engine, select

from syrion_runtime.calendar_agent.service import CalendarError, CalendarService
from syrion_runtime.calendar_agent.store import CALENDAR_KEY, CalendarStore, Stored
from syrion_runtime.calendar_agent.tools import ADD_TOOL, REMOVE_TOOL
from syrion_runtime.credentials import MemorySecretStore
from syrion_runtime.gateway import PermissionGateway
from syrion_runtime.gateway.status import ApprovalStatus
from syrion_runtime.storage.models import AuditEvent
from tests.calendar_agent.conftest import (
    CAL_ID,
    LUNCH,
    PERSONAL,
    FakeGoogle,
    FakeModels,
    MakeService,
    Stop,
    approve,
)
from tests.gateway.support import FakeClock


def _audit(engine: Engine) -> list[tuple[str, Any]]:
    with engine.connect() as c:
        rows = c.execute(select(AuditEvent.type, AuditEvent.data)).all()
    return [(t, json.loads(d)) for t, d in rows if t.startswith("calendar.")]


def _get(service: CalendarService, event_id: str) -> Stored:
    stored = service.store.get(event_id)
    assert stored is not None
    return stored


def _waiting(service: CalendarService, fields: dict[str, Any] = LUNCH) -> str:
    stored = service.create(fields, "pc")
    return service.propose(stored.id).id


def test_a_suggestion_from_a_line_gets_a_reminder(
    service: CalendarService, models: FakeModels, engine: Engine
) -> None:
    models.answers.append(
        '{"title": "Dentist", "date": "2026-12-30", "start_time": "15:00", "end_time": "",'
        ' "location": ""}'
    )
    stored = service.suggest("dentist wed 3pm", "chat")
    assert stored.status == "suggested"
    assert stored.source == "chat"
    assert stored.read_by is not None
    assert (stored.event.start_time, stored.event.end_time, stored.event.reminder) == (
        "15:00",
        "16:00",
        30,
    )
    assert _audit(engine)[-1][0] == "calendar.suggested"
    assert "Dentist" not in str(_audit(engine))  # only ids are audited


def test_bad_suggestions_are_refused(service: CalendarService) -> None:
    with pytest.raises(CalendarError) as error:
        service.suggest("   ", "pc")
    assert error.value.code == "no_text"
    with pytest.raises(CalendarError) as error:
        service.create({**LUNCH, "title": ""}, "pc")
    assert error.value.code == "no_title"
    with pytest.raises(CalendarError) as error:
        service.create(LUNCH, "mail")
    assert error.value.code == "bad_source"


def test_only_a_suggestion_is_changed_or_discarded(
    service: CalendarService, engine: Engine
) -> None:
    stored = service.create(LUNCH, "pc")
    saved = service.save(stored.id, {**LUNCH, "title": "Lunch with Ana and Ben"})
    assert saved.event.title == "Lunch with Ana and Ben"
    service.propose(stored.id)
    with pytest.raises(CalendarError) as error:
        service.save(stored.id, LUNCH)
    assert error.value.code == "not_editable"
    with pytest.raises(CalendarError) as error:
        service.discard(stored.id)
    assert error.value.code == "not_discardable"
    other = service.create(LUNCH, "pc")
    service.discard(other.id)
    with pytest.raises(CalendarError) as error:
        service.discard(other.id)
    assert error.value.code == "not_found"
    assert [e.id for e in service.store.listing()] == [stored.id]


def test_nothing_reaches_google_until_the_card_is_approved(
    service: CalendarService, gateway: PermissionGateway, fake: FakeGoogle, engine: Engine
) -> None:
    event_id = _waiting(service)
    stored = service.store.get(event_id)
    assert stored is not None
    assert stored.status == "waiting"
    assert fake.calendars[CAL_ID] == {}
    pending = gateway.list_pending()
    assert [p.operation.tool for p in pending] == [ADD_TOOL]
    card = pending[0].operation
    assert card.params["event_id"] == event_id
    assert card.params["calendar_id"] == CAL_ID
    assert "Lunch with Ana" in card.data_written_or_sent
    assert "shared with" in card.risks
    service.settle()
    assert fake.calendars[CAL_ID] == {}  # still pending

    approve(gateway, stored.approval_id)
    service.settle()
    added = service.store.get(event_id)
    assert added is not None
    assert (added.status, added.approval_id, added.added_at is not None) == ("added", None, True)
    body = fake.calendars[CAL_ID][event_id]
    assert body["summary"] == "Lunch with Ana"
    assert body["start"] == {"dateTime": "2026-12-29T12:00:00-07:00"}
    record = gateway.get(stored.approval_id or "")
    assert record is not None
    assert record.status is ApprovalStatus.EXECUTED
    assert ("calendar.added", {"id": event_id}) in _audit(engine)


def test_an_approved_card_waits_while_syrion_is_stopped(
    service: CalendarService, gateway: PermissionGateway, stop: Stop, fake: FakeGoogle
) -> None:
    event_id = _waiting(service)
    approve(gateway, _get(service, event_id).approval_id)
    stop.stopped = True
    service.settle()
    assert _get(service, event_id).status == "waiting"
    stop.stopped = False
    service.overview()  # opening the page settles too
    assert _get(service, event_id).status == "added"
    assert event_id in fake.calendars[CAL_ID]


def test_a_denied_card_discards_the_suggestion(
    service: CalendarService, gateway: PermissionGateway
) -> None:
    event_id = _waiting(service)
    record = gateway.get(_get(service, event_id).approval_id or "")
    assert record is not None
    gateway.deny(record.approval_id, record.operation_hash)
    service.settle()
    assert _get(service, event_id).status == "discarded"
    assert service.store.listing() == []


def test_a_withdrawn_card_goes_back_to_a_suggestion(
    service: CalendarService, gateway: PermissionGateway
) -> None:
    event_id = _waiting(service)
    approval = _get(service, event_id).approval_id
    back = service.withdraw(event_id)
    assert (back.status, back.problem, back.approval_id) == ("suggested", None, None)
    record = gateway.get(approval or "")
    assert record is not None
    assert record.status is ApprovalStatus.CANCELLED
    with pytest.raises(CalendarError) as error:
        service.withdraw(event_id)
    assert error.value.code == "not_waiting"


def test_an_expired_card_goes_back_with_a_note(
    service: CalendarService, gate_clock: FakeClock
) -> None:
    event_id = _waiting(service)
    gate_clock.advance(hours=2)
    service.settle()
    back = service.store.get(event_id)
    assert back is not None
    assert (back.status, back.problem) == ("suggested", "expired")


def test_google_failing_puts_the_event_back_with_the_reason(
    service: CalendarService, gateway: PermissionGateway, fake: FakeGoogle
) -> None:
    event_id = _waiting(service)
    approve(gateway, _get(service, event_id).approval_id)
    fake.api_status = 403
    service.settle()
    back = service.store.get(event_id)
    assert back is not None
    assert (back.status, back.problem) == ("suggested", "forbidden")


def test_an_event_already_there_counts_as_added(
    service: CalendarService, gateway: PermissionGateway, fake: FakeGoogle
) -> None:
    event_id = _waiting(service)
    fake.calendars[CAL_ID][event_id] = {"id": event_id}
    approve(gateway, _get(service, event_id).approval_id)
    service.settle()
    assert _get(service, event_id).status == "added"


def test_a_card_for_another_calendar_is_refused_when_it_runs(
    service: CalendarService, gateway: PermissionGateway, engine: Engine, fake: FakeGoogle
) -> None:
    event_id = _waiting(service)
    approve(gateway, _get(service, event_id).approval_id)
    CalendarStore(engine).put_meta(CALENDAR_KEY, "c0ffee9999@group.calendar.google.com")
    service.settle()
    back = service.store.get(event_id)
    assert back is not None
    assert (back.status, back.problem) == ("suggested", "other_calendar")
    assert fake.calendars[CAL_ID] == {}


def test_removing_takes_its_own_card(
    service: CalendarService, gateway: PermissionGateway, fake: FakeGoogle, engine: Engine
) -> None:
    event_id = _waiting(service)
    approve(gateway, _get(service, event_id).approval_id)
    service.settle()
    with pytest.raises(CalendarError):
        service.propose(event_id)
    removing = service.propose_removal(event_id)
    assert removing.status == "removing"
    assert [p.operation.tool for p in gateway.list_pending()] == [REMOVE_TOOL]
    record = gateway.get(removing.approval_id or "")
    assert record is not None
    gateway.deny(record.approval_id, record.operation_hash)
    service.settle()
    kept = service.store.get(event_id)
    assert kept is not None
    assert (kept.status, kept.problem) == ("added", "denied")
    assert event_id in fake.calendars[CAL_ID]

    again = service.propose_removal(event_id)
    approve(gateway, again.approval_id)
    service.settle()
    assert _get(service, event_id).status == "removed"
    assert event_id not in fake.calendars[CAL_ID]
    assert ("calendar.removed", {"id": event_id}) in _audit(engine)


def test_proposing_needs_a_connection(
    make_service: MakeService, secrets: MemorySecretStore
) -> None:
    service = make_service()
    stored = service.create(LUNCH, "pc")
    with pytest.raises(CalendarError) as error:
        service.propose(stored.id)
    assert error.value.code == "not_connected"
    assert not service.connected()


def test_clashes_with_its_own_events_and_busy_calendars(
    service: CalendarService, gateway: PermissionGateway, fake: FakeGoogle
) -> None:
    first = _waiting(service)
    approve(gateway, _get(service, first).approval_id)
    service.settle()
    service.save_busy([PERSONAL, "Friend@Gmail.com"])
    fake.busy = {
        PERSONAL: {"busy": [{"start": "2026-12-29T19:30:00Z", "end": "2026-12-29T20:30:00Z"}]},
        "friend@gmail.com": {"errors": [{"domain": "global", "reason": "notFound"}]},
    }
    second = service.create(
        {**LUNCH, "title": "Call", "start_time": "12:30", "end_time": "13:30"}, "pc"
    )
    warnings = service.clashes(second)
    assert 'Clashes with "Lunch with Ana" (Tue 29 Dec 2026, 12:00 PM to 1:00 PM).' in warnings
    assert f"{PERSONAL} is busy Tue 29 Dec, 12:30 PM to Tue 29 Dec, 1:30 PM." in warnings
    assert any("friend@gmail.com wasn't checked" in w for w in warnings)
    service.propose(second.id)
    card = gateway.list_pending()[0].operation
    assert "Clashes with" in card.risks

    later = service.create({**LUNCH, "start_time": "15:00", "end_time": "16:00"}, "pc")
    fake.busy = {}
    assert service.clashes(later) == []


def test_clash_checks_that_fail_still_let_the_card_be_made(
    service: CalendarService, fake: FakeGoogle, gateway: PermissionGateway
) -> None:
    stored = service.create(LUNCH, "pc")
    fake.offline = True
    assert service.clashes(stored) == [
        "Other calendars weren't checked for clashes (google_offline)."
    ]


def test_busy_calendars_are_checked(service: CalendarService) -> None:
    assert service.save_busy([" Me.Personal@gmail.com ", PERSONAL]) == [PERSONAL]
    with pytest.raises(CalendarError) as error:
        service.save_busy(["not an address"])
    assert error.value.code == "bad_calendar"
    with pytest.raises(CalendarError):
        service.save_busy([f"p{i}@gmail.com" for i in range(6)])


def test_the_overview_lists_open_events_from_a_week_back(service: CalendarService) -> None:
    service.create({"title": "Old", "start_date": "2026-12-01"}, "pc")
    service.create({"title": "Recent", "start_date": "2026-12-22"}, "pc")
    service.create(LUNCH, "phone")
    view = service.overview()
    assert view["connected"] is True
    assert view["today"] == "2026-12-28"
    assert [e["title"] for e in view["events"]] == ["Recent", "Lunch with Ana"]
    lunch = view["events"][1]
    assert lunch["when"] == "Tue 29 Dec 2026, 12:00 PM to 1:00 PM"
    assert lunch["source"] == "phone"


def test_the_loop_settles_in_the_background(
    service: CalendarService, gateway: PermissionGateway, monkeypatch: pytest.MonkeyPatch
) -> None:
    from syrion_runtime.calendar_agent import service as module

    event_id = _waiting(service)
    approve(gateway, _get(service, event_id).approval_id)
    monkeypatch.setattr(module, "TICK", 0.01)

    async def once() -> None:
        task = asyncio.create_task(service.run())
        for _ in range(200):
            await asyncio.sleep(0.01)
            if _get(service, event_id).status == "added":
                break
        task.cancel()

    asyncio.run(once())
    assert _get(service, event_id).status == "added"
