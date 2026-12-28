"""The Calendar page's routes (ADR-0067): a session for all, our Origin for every change."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.calendar_agent.service import CalendarService
from syrion_runtime.settings import Settings
from tests.calendar_agent.conftest import LUNCH, PERSONAL, TODAY

from .authenticator import SoftAuthenticator
from .test_api import BASE, _enroll, _login, _post

_ID = "0" * 32


@pytest.fixture
def api(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=BASE) as client:
        service: CalendarService = client.app.state.calendar  # type: ignore[attr-defined]
        service._today = lambda: TODAY
        service._models = None  # a typed line is kept as an all-day suggestion
        yield client


@pytest.fixture
def device(api: TestClient) -> SoftAuthenticator:
    device = SoftAuthenticator()
    _enroll(api, device)
    assert _login(api, device).status_code == 200
    return device


def test_everything_needs_a_session(api: TestClient) -> None:
    assert api.get("/api/calendar").status_code == 401
    for path, body in (
        ("/api/calendar/suggest", {"text": "gym"}),
        ("/api/calendar/events", LUNCH),
        ("/api/calendar/busy", {"calendars": []}),
        (f"/api/calendar/{_ID}", LUNCH),
        (f"/api/calendar/{_ID}/propose", {}),
        (f"/api/calendar/{_ID}/remove", {}),
        (f"/api/calendar/{_ID}/withdraw", {}),
        (f"/api/calendar/{_ID}/discard", {}),
    ):
        assert _post(api, path, body).status_code == 401, path


def test_suggest_change_and_discard(api: TestClient, device: SoftAuthenticator) -> None:
    empty = api.get("/api/calendar").json()
    assert (empty["connected"], empty["events"], empty["today"]) == (False, [], "2026-12-28")

    typed = _post(api, "/api/calendar/suggest", {"text": "pay the rent", "source": "chat"})
    assert typed.status_code == 200, typed.text
    assert (typed.json()["title"], typed.json()["source"]) == ("pay the rent", "chat")
    assert typed.json()["reminder"] == 30

    made = _post(api, "/api/calendar/events", LUNCH).json()
    assert (made["status"], made["when"]) == ("suggested", "Tue 29 Dec 2026, 12:00 PM to 1:00 PM")
    saved = _post(api, f"/api/calendar/{made['id']}", {**LUNCH, "title": "Lunch, moved"})
    assert saved.json()["title"] == "Lunch, moved"
    assert [e["title"] for e in api.get("/api/calendar").json()["events"]] == [
        "pay the rent",
        "Lunch, moved",
    ]
    assert _post(api, f"/api/calendar/{made['id']}/discard").status_code == 204
    assert _post(api, f"/api/calendar/{made['id']}/discard").json() == {"error": "not_found"}
    assert _post(api, f"/api/calendar/{made['id']}/discard").status_code == 404


def test_proposing_needs_google_connected(api: TestClient, device: SoftAuthenticator) -> None:
    made = _post(api, "/api/calendar/events", LUNCH).json()
    refused = _post(api, f"/api/calendar/{made['id']}/propose")
    assert (refused.status_code, refused.json()) == (400, {"error": "not_connected"})
    assert _post(api, f"/api/calendar/{made['id']}/remove").json() == {"error": "not_added"}
    assert _post(api, f"/api/calendar/{made['id']}/withdraw").json() == {"error": "not_waiting"}


def test_bad_fields_are_refused(api: TestClient, device: SoftAuthenticator) -> None:
    for body in (
        {**LUNCH, "end_time": "11:00"},
        {**LUNCH, "reminder": 7},
        {**LUNCH, "start_date": "2026-02-30"},
    ):
        assert _post(api, "/api/calendar/events", body).status_code == 400
    assert _post(api, "/api/calendar/events", {**LUNCH, "extra": 1}).status_code == 422
    assert _post(api, "/api/calendar/suggest", {"text": "x", "source": "mail"}).status_code == 422
    assert _post(api, "/api/calendar/not-an-id/propose").status_code == 422


def test_the_calendars_checked_for_clashes(api: TestClient, device: SoftAuthenticator) -> None:
    saved = _post(api, "/api/calendar/busy", {"calendars": [PERSONAL.upper()]})
    assert saved.json() == {"busy": [PERSONAL]}
    assert api.get("/api/calendar").json()["busy"] == [PERSONAL]
    bad = _post(api, "/api/calendar/busy", {"calendars": ["nope"]})
    assert bad.json() == {"error": "bad_calendar"}
    many = _post(api, "/api/calendar/busy", {"calendars": [f"p{i}@gmail.com" for i in range(6)]})
    assert many.status_code == 422


def test_changes_need_our_origin(api: TestClient, device: SoftAuthenticator) -> None:
    wrong = api.post("/api/calendar/events", json=LUNCH, headers={"origin": "https://evil.example"})
    assert wrong.status_code == 403
    assert api.get("/api/calendar").json()["events"] == []
