"""Calendar events Syrion keeps (``calendar_events``) and the Calendar agent's ``runtime_meta``.

``runtime_meta`` holds ``calendar.address`` (the decoy account, recorded at connect),
``calendar.id`` (the Syrion calendar Syrion made there) and ``calendar.busy`` (the other calendars
the owner wants checked for clashes, as a JSON list).
"""

from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, delete, insert, select, update

from syrion_runtime.calendar_agent.event import Event
from syrion_runtime.mail.store import drop_meta, get_meta, set_meta
from syrion_runtime.storage.models import CalendarEvent

ADDRESS_KEY = "calendar.address"
CALENDAR_KEY = "calendar.id"
BUSY_KEY = "calendar.busy"
META_KEYS = (ADDRESS_KEY, CALENDAR_KEY, BUSY_KEY)
MAX_BUSY = 5
OPEN = ("suggested", "waiting", "added", "removing")
LIST_LIMIT = 300
_ADDRESS = re.compile(r"^[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,190}\.[A-Za-z]{2,24}$")


class BusyError(ValueError):
    code = "bad_calendar"


def check_busy(values: list[str]) -> list[str]:
    """The other calendars to check for clashes: Google addresses, at most five, no repeats."""
    seen: list[str] = []
    for value in values:
        address = value.strip().lower()
        if not _ADDRESS.fullmatch(address):
            raise BusyError(f"{value!r} isn't a Google calendar address")
        if address not in seen:
            seen.append(address)
    if len(seen) > MAX_BUSY:
        raise BusyError(f"at most {MAX_BUSY} calendars are checked for clashes")
    return seen


@dataclass(frozen=True, slots=True)
class Stored:
    id: str
    created_at: int
    updated_at: int
    source: str
    status: str
    event: Event
    read_by: str | None
    approval_id: str | None
    operation_hash: str | None
    problem: str | None
    added_at: int | None


def _stored(row: Any) -> Stored:
    return Stored(
        id=row.id,
        created_at=row.created_at,
        updated_at=row.updated_at,
        source=row.source,
        status=row.status,
        event=Event(
            title=row.title,
            start_date=row.start_date,
            start_time=row.start_time,
            end_date=row.end_date,
            end_time=row.end_time,
            location=row.location,
            notes=row.notes,
            reminder=row.reminder,
        ),
        read_by=row.read_by,
        approval_id=row.approval_id,
        operation_hash=row.operation_hash,
        problem=row.problem,
        added_at=row.added_at,
    )


class CalendarStore:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    # -- runtime_meta ----------------------------------------------------------------------------

    def meta(self, key: str) -> str | None:
        with self._engine.connect() as connection:
            return get_meta(connection, key)

    def put_meta(self, key: str, value: str) -> None:
        with self._engine.begin() as connection:
            set_meta(connection, key, value)

    def drop_meta(self, key: str) -> None:
        with self._engine.begin() as connection:
            drop_meta(connection, key)

    def busy(self) -> list[str]:
        raw = self.meta(BUSY_KEY)
        try:
            values = json.loads(raw) if raw else []
            return check_busy([str(v) for v in values]) if isinstance(values, list) else []
        except (ValueError, BusyError):
            return []

    def put_busy(self, values: list[str]) -> list[str]:
        checked = check_busy(values)
        self.put_meta(BUSY_KEY, json.dumps(checked, separators=(",", ":")))
        return checked

    # -- events ------------------------------------------------------------------------------------

    def get(self, event_id: str) -> Stored | None:
        with self._engine.connect() as connection:
            row = connection.execute(
                select(CalendarEvent).where(CalendarEvent.id == event_id)
            ).first()
        return _stored(row) if row is not None else None

    def listing(self, since: dt.date | None = None, limit: int = LIST_LIMIT) -> list[Stored]:
        """Open events (not discarded or removed), soonest first; ``since`` drops older ones."""
        query = select(CalendarEvent).where(CalendarEvent.status.in_(OPEN))
        if since is not None:
            query = query.where(CalendarEvent.end_date >= since.isoformat())
        query = query.order_by(
            CalendarEvent.start_date, CalendarEvent.start_time, CalendarEvent.created_at
        ).limit(limit)
        with self._engine.connect() as connection:
            return [_stored(row) for row in connection.execute(query)]

    def with_status(self, *statuses: str) -> list[Stored]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(CalendarEvent)
                .where(CalendarEvent.status.in_(statuses))
                .order_by(CalendarEvent.created_at)
            )
            return [_stored(row) for row in rows]

    def overlapping(self, start_date: str, end_date: str, *statuses: str) -> list[Stored]:
        """Events in these statuses on any day from start_date to end_date."""
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(CalendarEvent).where(
                    CalendarEvent.status.in_(statuses),
                    CalendarEvent.start_date <= end_date,
                    CalendarEvent.end_date >= start_date,
                )
            )
            return [_stored(row) for row in rows]

    def add(
        self, event_id: str, event: Event, *, source: str, read_by: str | None, now: int
    ) -> Stored:
        with self._engine.begin() as connection:
            connection.execute(
                insert(CalendarEvent).values(
                    id=event_id,
                    created_at=now,
                    updated_at=now,
                    source=source,
                    status="suggested",
                    read_by=read_by,
                    **event.params(),
                )
            )
        stored = self.get(event_id)
        assert stored is not None  # noqa: S101 - just written
        return stored

    def change(self, event_id: str, now: int, *, only: str | None = None, **values: Any) -> bool:
        """Sets the values on the event, only while its status is ``only`` when given."""
        query = update(CalendarEvent).where(CalendarEvent.id == event_id)
        if only is not None:
            query = query.where(CalendarEvent.status == only)
        with self._engine.begin() as connection:
            done = connection.execute(query.values(updated_at=now, **values)).rowcount
        return bool(done)

    def clear(self) -> int:
        with self._engine.begin() as connection:
            return int(connection.execute(delete(CalendarEvent)).rowcount)
