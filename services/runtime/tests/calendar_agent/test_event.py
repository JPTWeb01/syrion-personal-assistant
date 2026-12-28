"""An event's fields, checked, and how it reads on a card and in Google's form (ADR-0067)."""

from __future__ import annotations

import datetime as dt
from typing import Any

import pytest

from syrion_runtime.calendar_agent.event import (
    EventError,
    check,
    describe,
    google_body,
    reminder_text,
    span,
    when,
)
from tests.calendar_agent.conftest import LUNCH, TZ


def test_a_timed_event_is_kept_as_typed() -> None:
    event = check(LUNCH)
    assert event.params() == LUNCH
    assert not event.all_day


def test_an_all_day_event_needs_only_a_title_and_a_date() -> None:
    event = check({"title": "  Rent   due ", "start_date": "2027-01-01"})
    assert event.title == "Rent due"
    assert (event.start_date, event.end_date, event.start_time, event.end_time) == (
        "2027-01-01",
        "2027-01-01",
        None,
        None,
    )
    assert event.all_day


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"title": "   "}, "no_title"),
        ({"start_date": "2026-13-01"}, "bad_date"),
        ({"start_date": "29/12/2026"}, "bad_date"),
        ({"start_date": "1999-12-29", "end_date": "1999-12-29"}, "bad_date"),
        ({"start_time": "25:00"}, "bad_time"),
        ({"start_time": "1200"}, "bad_time"),
        ({"end_time": None}, "bad_time"),
        ({"end_time": "11:00"}, "bad_time"),
        ({"end_date": "2027-02-15"}, "too_long"),
        ({"reminder": 7}, "bad_reminder"),
        ({"reminder": True}, "bad_reminder"),
        ({"reminder": "30"}, "bad_reminder"),
    ],
)
def test_fields_that_cant_be_an_event_are_refused(change: dict[str, Any], code: str) -> None:
    with pytest.raises(EventError) as error:
        check({**LUNCH, **change})
    assert error.value.code == code


def test_an_all_day_event_cant_end_before_it_starts() -> None:
    with pytest.raises(EventError) as error:
        check({"title": "Trip", "start_date": "2027-01-05", "end_date": "2027-01-04"})
    assert error.value.code == "bad_date"


def test_an_overnight_event_ends_the_next_day() -> None:
    event = check({**LUNCH, "start_time": "22:00", "end_date": "2026-12-30", "end_time": "02:00"})
    start, end = span(event, TZ)
    assert end - start == dt.timedelta(hours=4)


def test_text_is_cleaned_and_cut() -> None:
    event = check({**LUNCH, "title": "x" * 500, "notes": "line one\nline two\x07" + "y" * 900})
    assert len(event.title) <= 200
    assert len(event.notes) <= 500
    assert "\x07" not in event.notes
    assert "\n" in event.notes


def test_an_all_day_span_runs_midnight_to_midnight() -> None:
    start, end = span(
        check({"title": "Trip", "start_date": "2027-01-04", "end_date": "2027-01-05"}), TZ
    )
    assert start == dt.datetime(2027, 1, 4, tzinfo=TZ)
    assert end == dt.datetime(2027, 1, 6, tzinfo=TZ)


def test_how_an_event_reads() -> None:
    assert when(check(LUNCH)) == "Tue 29 Dec 2026, 12:00 PM to 1:00 PM"
    assert when(check({"title": "Rent", "start_date": "2027-01-01"})) == "Fri 1 Jan 2027, all day"
    two_days = check({"title": "Trip", "start_date": "2027-01-04", "end_date": "2027-01-05"})
    assert when(two_days) == "Mon 4 Jan 2027 to Tue 5 Jan 2027, all day"
    assert reminder_text(None) == "no reminder"
    assert reminder_text(0) == "a reminder when it starts"
    assert reminder_text(30) == "a reminder 30 minutes before"
    assert reminder_text(120) == "a reminder 2 hours before"
    assert reminder_text(1440) == "a reminder 1 day before"
    text = describe(check({**LUNCH, "notes": "Bring\nthe book"}))
    assert text.startswith('"Lunch with Ana", Tue 29 Dec 2026, 12:00 PM to 1:00 PM, at Corner Cafe')
    assert "Notes: Bring the book" in text


def test_googles_form_of_a_timed_event() -> None:
    body = google_body(check(LUNCH), TZ)
    assert body["summary"] == "Lunch with Ana"
    assert body["location"] == "Corner Cafe"
    assert body["start"] == {"dateTime": "2026-12-29T12:00:00-07:00"}
    assert body["end"] == {"dateTime": "2026-12-29T13:00:00-07:00"}
    assert body["reminders"] == {
        "useDefault": False,
        "overrides": [{"method": "popup", "minutes": 30}],
    }
    assert body["description"] == "Added by Syrion after your approval."
    assert "id" not in body


def test_googles_form_of_an_all_day_event_ends_the_day_after() -> None:
    body = google_body(check({"title": "Rent", "start_date": "2027-01-01", "notes": "pay"}), TZ)
    assert body["start"] == {"date": "2027-01-01"}
    assert body["end"] == {"date": "2027-01-02"}
    assert body["reminders"] == {"useDefault": False, "overrides": []}
    assert body["description"].startswith("pay\n\n")
    assert "location" not in body
