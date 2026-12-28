"""The calendar sign-in's permissions and the Calendar API calls (ADR-0067), on a fake Google."""

from __future__ import annotations

import datetime as dt
from urllib.parse import parse_qs, urlsplit

import pytest

from syrion_runtime.calendar_agent import google as g
from syrion_runtime.credentials import MemorySecretStore
from syrion_runtime.mail import google as mg
from tests.calendar_agent.conftest import CAL_ID, CLIENT, REFRESH, TZ, FakeGoogle


def _calendar(fake: FakeGoogle) -> g.Calendar:
    return g.Calendar(
        mg.SignIn(CLIENT, REFRESH), g.google(fake.transport()), transport=fake.transport()
    )


def test_the_sign_in_asks_for_two_narrow_calendar_permissions() -> None:
    url = mg.authorize_url(CLIENT, "http://127.0.0.1:5555", mg.new_pkce(), scope=g.SCOPE)
    scope = parse_qs(urlsplit(url).query)["scope"][0].split()
    assert set(scope) == {"openid", "email", g.APP_CREATED, g.FREEBUSY}
    assert all("calendar.events" not in s and not s.endswith("/calendar") for s in scope)


@pytest.mark.parametrize(
    ("scope", "code"),
    [
        (f"{g.SCOPE} https://www.googleapis.com/auth/calendar", "too_much_access"),
        (f"{g.SCOPE} https://www.googleapis.com/auth/gmail.readonly", "too_much_access"),
        (f"openid email {g.APP_CREATED}", "missing_access"),
        (f"openid email {g.FREEBUSY}", "missing_access"),
    ],
)
def test_a_wrong_grant_is_refused(scope: str, code: str) -> None:
    with pytest.raises(g.GoogleError) as error:
        g.check_scope(scope)
    assert error.value.code == code


def test_the_right_grant_passes() -> None:
    g.check_scope(g.SCOPE)
    g.check_scope(f"{g.APP_CREATED} {g.FREEBUSY} https://www.googleapis.com/auth/userinfo.email")
    g.check_scope("")


def test_ids_are_checked() -> None:
    assert g.check_calendar_id(CAL_ID) == CAL_ID
    assert g.check_event_id("0123456789abcdef0123456789abcdef")
    for bad in ("primary/../x", "a b@c", "", None):
        with pytest.raises(g.GoogleError):
            g.check_calendar_id(bad)
    for bad in ("xyz12", "ABCDEF", "abc", "0123456789abcdef/x"):
        with pytest.raises(g.GoogleError):
            g.check_event_id(bad)


def test_the_calendar_sign_in_is_kept_apart_from_mails() -> None:
    store = MemorySecretStore()
    mg.save_sign_in(store, mg.SignIn(CLIENT, "1//mail-refresh"))
    assert g.load_sign_in(store) is None
    assert g.mail_client(store) == CLIENT
    g.save_sign_in(store, mg.SignIn(CLIENT, REFRESH))
    loaded = g.load_sign_in(store)
    assert loaded is not None
    assert loaded.refresh_token == REFRESH
    assert mg.load_sign_in(store) is not None
    assert g.remove_sign_in(store) is True
    assert mg.load_sign_in(store) is not None


def test_make_add_and_remove(fake: FakeGoogle) -> None:
    calendar = _calendar(fake)
    made = calendar.create_calendar("America/Edmonton")
    assert made in fake.calendars
    assert fake.bodies[-1]["summary"] == "Syrion"
    assert fake.bodies[-1]["timeZone"] == "America/Edmonton"
    assert calendar.calendar_exists(made)
    assert not calendar.calendar_exists("gone0000@group.calendar.google.com")
    event_id = "0123456789abcdef0123456789abcdef"
    assert calendar.add_event(made, event_id, {"summary": "Lunch"}) is True
    assert fake.calendars[made][event_id]["summary"] == "Lunch"
    assert calendar.add_event(made, event_id, {"summary": "Lunch"}) is False  # 409: already there
    assert calendar.remove_event(made, event_id) is True
    assert calendar.remove_event(made, event_id) is False  # already gone


def test_adding_to_a_calendar_that_is_gone_says_so(fake: FakeGoogle) -> None:
    with pytest.raises(g.GoogleError) as error:
        _calendar(fake).add_event("gone0000@group.calendar.google.com", "abcde12345", {})
    assert error.value.code == "no_calendar"


@pytest.mark.parametrize(
    ("status", "code"),
    [(401, "signed_out"), (403, "forbidden"), (429, "rate_limited"), (500, "google_error")],
)
def test_googles_refusals_have_plain_codes(fake: FakeGoogle, status: int, code: str) -> None:
    fake.api_status = status
    with pytest.raises(g.GoogleError) as error:
        _calendar(fake).calendar_exists(CAL_ID)
    assert error.value.code == code


def test_offline_is_a_google_error(fake: FakeGoogle) -> None:
    fake.offline = True
    with pytest.raises(g.GoogleError):
        _calendar(fake).calendar_exists(CAL_ID)


def test_busy_times_and_calendars_not_shared(fake: FakeGoogle) -> None:
    fake.busy = {
        "primary": {"busy": [{"start": "2026-12-29T19:00:00Z", "end": "2026-12-29T20:00:00Z"}]},
        "me.personal@gmail.com": {"errors": [{"domain": "global", "reason": "notFound"}]},
        "odd@gmail.com": {"busy": [{"start": "bad", "end": "2026-12-29T20:00:00Z"}]},
    }
    start = dt.datetime(2026, 12, 29, 12, tzinfo=TZ)
    answers = _calendar(fake).busy(
        ["primary", "me.personal@gmail.com", "odd@gmail.com", "not a calendar"],
        start,
        start + dt.timedelta(hours=1),
    )
    assert [a.calendar for a in answers] == ["primary", "me.personal@gmail.com", "odd@gmail.com"]
    assert answers[0].spans[0][0] == dt.datetime(2026, 12, 29, 19, tzinfo=dt.UTC)
    assert answers[1].error == "not_shared"
    assert answers[2].spans == ()
    sent = fake.bodies[-1]
    assert sent["timeMin"] == "2026-12-29T12:00:00-07:00"
    assert "not a calendar" not in str(sent["items"])
