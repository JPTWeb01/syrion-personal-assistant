"""One calendar event: its checked fields, how it reads on an approval card, and Google's form.

Times are the PC's wall clock. A timed event has a start and an end time; an all-day event has
neither, and its end date is the last day it covers (Google's end date is the day after).
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

from syrion_runtime.tools.untrusted import clean_text

TITLE_CHARS = 200
LOCATION_CHARS = 200
NOTES_CHARS = 500
REMINDERS = (0, 5, 10, 15, 30, 60, 120, 1440, 2880, 10080)  # minutes before
MAX_DAYS = 31  # an event covers at most this many days
FIRST_YEAR, LAST_YEAR = 2000, 2100


class EventError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code
        self.detail = detail


@dataclass(frozen=True, slots=True)
class Event:
    title: str
    start_date: str  # YYYY-MM-DD
    start_time: str | None  # HH:MM, None for all day
    end_date: str
    end_time: str | None
    location: str = ""
    notes: str = ""
    reminder: int | None = None

    @property
    def all_day(self) -> bool:
        return self.start_time is None

    def params(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "start_date": self.start_date,
            "start_time": self.start_time,
            "end_date": self.end_date,
            "end_time": self.end_time,
            "location": self.location,
            "notes": self.notes,
            "reminder": self.reminder,
        }


def _date(value: object, name: str) -> dt.date:
    if not isinstance(value, str) or len(value) != 10:
        raise EventError("bad_date", f"the {name} date must be YYYY-MM-DD")
    try:
        day = dt.date.fromisoformat(value)
    except ValueError:
        raise EventError("bad_date", f"the {name} date isn't a real date") from None
    if not FIRST_YEAR <= day.year <= LAST_YEAR:
        raise EventError("bad_date", f"the {name} date must be between 2000 and 2100")
    return day


def _time(value: object, name: str) -> dt.time | None:
    if value is None or value == "":
        return None
    if not isinstance(value, str) or len(value) != 5 or value[2] != ":":
        raise EventError("bad_time", f"the {name} time must be HH:MM")
    try:
        return dt.time.fromisoformat(value)
    except ValueError:
        raise EventError("bad_time", f"the {name} time isn't a real time") from None


def check(fields: dict[str, Any]) -> Event:
    """The event these fields describe, cleaned. Raises EventError when they can't be one."""
    title = clean_text(" ".join(str(fields.get("title") or "").split()), TITLE_CHARS)
    if not title:
        raise EventError("no_title", "the event needs a title")
    start_day = _date(fields.get("start_date"), "start")
    end_day = _date(fields.get("end_date") or fields.get("start_date"), "end")
    start = _time(fields.get("start_time"), "start")
    end = _time(fields.get("end_time"), "end")
    if (start is None) != (end is None):
        raise EventError("bad_time", "give both a start and an end time, or neither for all day")
    if start is not None and end is not None:
        if dt.datetime.combine(end_day, end) <= dt.datetime.combine(start_day, start):
            raise EventError("bad_time", "the event must end after it starts")
    elif end_day < start_day:
        raise EventError("bad_date", "the event must end on or after the day it starts")
    if (end_day - start_day).days >= MAX_DAYS:
        raise EventError("too_long", f"an event can cover at most {MAX_DAYS} days")
    reminder = fields.get("reminder")
    if reminder is not None and (
        isinstance(reminder, bool) or not isinstance(reminder, int) or reminder not in REMINDERS
    ):
        raise EventError("bad_reminder", "that reminder isn't one of the choices")
    return Event(
        title=title,
        start_date=start_day.isoformat(),
        start_time=start.strftime("%H:%M") if start is not None else None,
        end_date=end_day.isoformat(),
        end_time=end.strftime("%H:%M") if end is not None else None,
        location=clean_text(" ".join(str(fields.get("location") or "").split()), LOCATION_CHARS),
        notes=clean_text(str(fields.get("notes") or ""), NOTES_CHARS, lines=True),
        reminder=reminder,
    )


def span(event: Event, tz: dt.tzinfo | None = None) -> tuple[dt.datetime, dt.datetime]:
    """When the event starts and ends, with a time zone: the PC's own unless one is given.

    An all-day event runs from midnight on its first day to midnight after its last."""
    start_day = dt.date.fromisoformat(event.start_date)
    end_day = dt.date.fromisoformat(event.end_date)
    if event.start_time is None or event.end_time is None:
        start = dt.datetime.combine(start_day, dt.time())
        end = dt.datetime.combine(end_day + dt.timedelta(days=1), dt.time())
    else:
        start = dt.datetime.combine(start_day, dt.time.fromisoformat(event.start_time))
        end = dt.datetime.combine(end_day, dt.time.fromisoformat(event.end_time))
    if tz is not None:
        return start.replace(tzinfo=tz), end.replace(tzinfo=tz)
    return start.astimezone(), end.astimezone()


def _clock(value: str) -> str:
    hour, minute = (int(part) for part in value.split(":"))
    suffix = "AM" if hour < 12 else "PM"
    shown = hour % 12 or 12
    return f"{shown}:{minute:02d} {suffix}"


def _day(value: str) -> str:
    day = dt.date.fromisoformat(value)
    return f"{day:%a} {day.day} {day:%b %Y}"


def when(event: Event) -> str:
    """How the event's time reads on a card: "Tue 29 Dec 2026, 3:00 PM to 4:00 PM"."""
    if event.start_time is None or event.end_time is None:
        if event.start_date == event.end_date:
            return f"{_day(event.start_date)}, all day"
        return f"{_day(event.start_date)} to {_day(event.end_date)}, all day"
    if event.start_date == event.end_date:
        return f"{_day(event.start_date)}, {_clock(event.start_time)} to {_clock(event.end_time)}"
    return (
        f"{_day(event.start_date)}, {_clock(event.start_time)} to "
        f"{_day(event.end_date)}, {_clock(event.end_time)}"
    )


def reminder_text(minutes: int | None) -> str:
    if minutes is None:
        return "no reminder"
    if minutes == 0:
        return "a reminder when it starts"
    if minutes % 1440 == 0:
        days = minutes // 1440
        return f"a reminder {days} day{'s' if days > 1 else ''} before"
    if minutes % 60 == 0:
        hours = minutes // 60
        return f"a reminder {hours} hour{'s' if hours > 1 else ''} before"
    return f"a reminder {minutes} minutes before"


def describe(event: Event) -> str:
    """The event as one paragraph for an approval card."""
    parts = [f'"{event.title}", {when(event)}']
    if event.location:
        parts.append(f"at {event.location}")
    parts.append(f"with {reminder_text(event.reminder)}")
    text = ", ".join(parts) + "."
    if event.notes:
        text += f" Notes: {' '.join(event.notes.split())}"
    return clean_text(text, 1500)


def google_body(event: Event, tz: dt.tzinfo | None = None) -> dict[str, Any]:
    """The event in Google Calendar's form, without its id."""
    body: dict[str, Any] = {"summary": event.title}
    if event.location:
        body["location"] = event.location
    body["description"] = (
        event.notes + "\n\n" if event.notes else ""
    ) + "Added by Syrion after your approval."
    if event.all_day:
        last = dt.date.fromisoformat(event.end_date) + dt.timedelta(days=1)
        body["start"] = {"date": event.start_date}
        body["end"] = {"date": last.isoformat()}
    else:
        start, end = span(event, tz)
        body["start"] = {"dateTime": start.isoformat()}
        body["end"] = {"dateTime": end.isoformat()}
    overrides = [] if event.reminder is None else [{"method": "popup", "minutes": event.reminder}]
    body["reminders"] = {"useDefault": False, "overrides": overrides}
    return body
