"""The Calendar agent (ADR-0067): suggest, check for clashes, propose, and add once approved.

An event starts as a suggestion: typed on the Calendar page (as fields, or as one line a local
model reads) or sent from Chat with ``/calendar``. Nothing reaches Google until the owner proposes
it and then approves its card, on the PC or a paired phone. The card shows the event, and any
clash with the Syrion calendar's own events or with busy times on the calendars the decoy can see
(``calendar.freebusy``). Whoever approves, this service then runs the approved operation once: a
background loop, and every look at the Calendar page, settle each event waiting on a card.

Denied, an event is discarded. Expired or withdrawn, it goes back to a suggestion. Removing an
added event takes its own card the same way. Only ids are audited, never a title or a time.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import logging
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

from sqlalchemy import Engine

from syrion_runtime.audit.chain import append_event
from syrion_runtime.calendar_agent import google as g
from syrion_runtime.calendar_agent import understand as u
from syrion_runtime.calendar_agent.event import Event, EventError, check, describe, span, when
from syrion_runtime.calendar_agent.store import (
    ADDRESS_KEY,
    CALENDAR_KEY,
    BusyError,
    CalendarStore,
    Stored,
)
from syrion_runtime.calendar_agent.tools import ADD_TOOL, AGENT_ID, REMOVE_TOOL, Connect
from syrion_runtime.credentials import KeyStoreError, SecretStore
from syrion_runtime.gateway.errors import ApprovalError, ExecutionError, ProposalError
from syrion_runtime.gateway.operation import OperationProposal
from syrion_runtime.gateway.service import PermissionGateway
from syrion_runtime.gateway.status import ApprovalStatus

logger = logging.getLogger(__name__)

TICK = 5  # seconds between looks at events waiting on a card
DEFAULT_REMINDER = 30
SOURCES = ("pc", "phone", "chat")
_RETURNS = {"waiting": "suggested", "removing": "added"}


class CalendarError(Exception):
    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def _now() -> int:
    return int(time.time())


def _clock(moment: dt.datetime) -> str:
    shown = moment.hour % 12 or 12
    noon = "AM" if moment.hour < 12 else "PM"
    return f"{moment:%a} {moment.day} {moment:%b}, {shown}:{moment.minute:02d} {noon}"


class CalendarService:
    def __init__(
        self,
        engine: Engine,
        secrets: SecretStore,
        gateway: PermissionGateway,
        connect: Connect,
        *,
        stopped: Callable[[], bool],
        models: u.LocalModels | None = None,
        clock: Callable[[], int] = _now,
        today: Callable[[], dt.date] = dt.date.today,
        tz: dt.tzinfo | None = None,
    ) -> None:
        self._engine = engine
        self._secrets = secrets
        self._gateway = gateway
        self._connect = connect
        self._stopped = stopped
        self._models = models
        self._clock = clock
        self._today = today
        self._tz = tz
        self.store = CalendarStore(engine)
        self._lock = threading.Lock()

    # -- what the page shows ---------------------------------------------------------------------

    def connected(self) -> bool:
        try:
            sign_in = g.load_sign_in(self._secrets)
        except (g.GoogleError, KeyStoreError):
            return False
        return sign_in is not None and self.store.meta(CALENDAR_KEY) is not None

    def overview(self) -> dict[str, Any]:
        self.settle()
        today = self._today()
        return {
            "connected": self.connected(),
            "address": self.store.meta(ADDRESS_KEY),
            "busy": self.store.busy(),
            "today": today.isoformat(),
            "events": [self.view(s) for s in self.store.listing(today - dt.timedelta(days=7))],
        }

    def view(self, stored: Stored) -> dict[str, Any]:
        return {
            "id": stored.id,
            "status": stored.status,
            "source": stored.source,
            **stored.event.params(),
            "when": when(stored.event),
            "read_by": stored.read_by,
            "approval_id": stored.approval_id,
            "problem": stored.problem,
            "created_at": stored.created_at,
            "added_at": stored.added_at,
        }

    def _get(self, event_id: str) -> Stored:
        stored = self.store.get(event_id)
        if stored is None or stored.status in ("discarded", "removed"):
            raise CalendarError("not_found", "no such event")
        return stored

    # -- suggestions -----------------------------------------------------------------------------

    def suggest(self, line: str, source: str) -> Stored:
        """A suggestion from one typed line, read by a local model when one fits."""
        text = u.clean_line(line)
        if not text:
            raise CalendarError("no_text", "type what the event is and when")
        event, model = u.understand(self._models, text, self._today())
        event = Event(**{**event.params(), "reminder": DEFAULT_REMINDER})
        return self._add(event, source, model)

    def create(self, fields: dict[str, Any], source: str) -> Stored:
        try:
            event = check(fields)
        except EventError as error:
            raise CalendarError(error.code, error.detail) from None
        return self._add(event, source, None)

    def _add(self, event: Event, source: str, model: str | None) -> Stored:
        if source not in SOURCES:
            raise CalendarError("bad_source")
        stored = self.store.add(
            uuid.uuid4().hex, event, source=source, read_by=model, now=self._clock()
        )
        self._audit("calendar.suggested", stored.id, source=source)
        return stored

    def save(self, event_id: str, fields: dict[str, Any]) -> Stored:
        """Changes a suggestion. An event on a card or on the calendar can't be changed."""
        stored = self._get(event_id)
        if stored.status != "suggested":
            raise CalendarError("not_editable", "only a suggestion can be changed")
        try:
            event = check(fields)
        except EventError as error:
            raise CalendarError(error.code, error.detail) from None
        if not self.store.change(
            event_id, self._clock(), only="suggested", problem=None, **event.params()
        ):
            raise CalendarError("not_editable", "only a suggestion can be changed")
        return self._get(event_id)

    def discard(self, event_id: str) -> None:
        stored = self._get(event_id)
        if stored.status != "suggested":
            raise CalendarError("not_discardable", "only a suggestion can be discarded")
        if not self.store.change(event_id, self._clock(), only="suggested", status="discarded"):
            raise CalendarError("not_discardable", "only a suggestion can be discarded")
        self._audit("calendar.discarded", event_id)

    # -- clashes ---------------------------------------------------------------------------------

    def clashes(self, stored: Stored) -> list[str]:
        """Plain sentences on what the event clashes with, or why a calendar wasn't checked."""
        start, end = span(stored.event, self._tz)
        found: list[str] = []
        for other in self.store.overlapping(
            stored.event.start_date, stored.event.end_date, "added", "waiting"
        ):
            if other.id == stored.id:
                continue
            other_start, other_end = span(other.event, self._tz)
            if other_start < end and start < other_end:
                found.append(f'Clashes with "{other.event.title}" ({when(other.event)}).')
        calendars = ["primary", *self.store.busy()]
        try:
            calendar, _ = self._connect()
            answers = calendar.busy(calendars, start, end)
        except g.GoogleError as error:
            found.append(f"Other calendars weren't checked for clashes ({error.code}).")
            return found
        for busy in answers:
            name = "the decoy's own calendar" if busy.calendar == "primary" else busy.calendar
            if busy.error is not None:
                why = (
                    "its free/busy isn't shared with the decoy account"
                    if busy.error == "not_shared"
                    else busy.error
                )
                found.append(f"{name} wasn't checked: {why}.")
                continue
            for began, ended in busy.spans:
                if began < end and start < ended:
                    shown = f"{_clock(began.astimezone(start.tzinfo))} to "
                    shown += _clock(ended.astimezone(start.tzinfo))
                    found.append(f"{name} is busy {shown}.")
                    break
        return found

    # -- cards -----------------------------------------------------------------------------------

    def propose(self, event_id: str) -> Stored:
        """Puts the suggestion on an approval card, with any clash, for the owner to decide."""
        stored = self._get(event_id)
        if stored.status != "suggested":
            raise CalendarError("not_suggested", "only a suggestion can be proposed")
        calendar_id = self.store.meta(CALENDAR_KEY)
        if not self.connected() or calendar_id is None:
            raise CalendarError(
                "not_connected", "Google Calendar isn't connected: run `syrion calendar connect`"
            )
        warnings = self.clashes(stored)
        risks = "The event is seen by anyone the Syrion calendar is shared with."
        if warnings:
            risks = " ".join(warnings)[:1700] + " " + risks
        try:
            pending = self._gateway.propose(
                OperationProposal(
                    agent_id=AGENT_ID,
                    tool=ADD_TOOL,
                    target=f"Syrion calendar: {stored.event.title}",
                    params={
                        "event_id": stored.id,
                        "calendar_id": calendar_id,
                        **stored.event.params(),
                    },
                    scope="One new event on the Syrion calendar in the decoy Google account.",
                    data_read=(
                        "The event you typed or Syrion suggested, and when the calendars the "
                        "decoy can see are busy (never what is in them)."
                    ),
                    data_written_or_sent=describe(stored.event),
                    destination="Google Calendar: the Syrion calendar in the decoy account.",
                    expected_result="The event appears on the Syrion calendar, and on every "
                    "calendar that shares it, such as your phone's.",
                    risks=risks,
                )
            )
        except ProposalError as error:
            raise CalendarError(error.code, error.detail) from None
        self.store.change(
            event_id,
            self._clock(),
            only="suggested",
            status="waiting",
            approval_id=pending.approval_id,
            operation_hash=pending.operation_hash,
            problem=None,
        )
        return self._get(event_id)

    def propose_removal(self, event_id: str) -> Stored:
        stored = self._get(event_id)
        if stored.status != "added":
            raise CalendarError("not_added", "only an event on the calendar can be taken off")
        calendar_id = self.store.meta(CALENDAR_KEY)
        if calendar_id is None:
            raise CalendarError("not_connected", "Google Calendar isn't connected")
        try:
            pending = self._gateway.propose(
                OperationProposal(
                    agent_id=AGENT_ID,
                    tool=REMOVE_TOOL,
                    target=f"Syrion calendar: {stored.event.title}",
                    params={
                        "event_id": stored.id,
                        "calendar_id": calendar_id,
                        "title": stored.event.title,
                        "when": when(stored.event),
                    },
                    scope="One event Syrion added to the Syrion calendar in the decoy account.",
                    data_read="Nothing: only the event's id is sent.",
                    data_written_or_sent=f"Remove {describe(stored.event)}",
                    destination="Google Calendar: the Syrion calendar in the decoy account.",
                    expected_result="The event disappears from the Syrion calendar everywhere "
                    "it is shared. You can suggest it again later.",
                    risks="Any reminder for the event no longer comes.",
                )
            )
        except ProposalError as error:
            raise CalendarError(error.code, error.detail) from None
        self.store.change(
            event_id,
            self._clock(),
            only="added",
            status="removing",
            approval_id=pending.approval_id,
            operation_hash=pending.operation_hash,
            problem=None,
        )
        return self._get(event_id)

    def withdraw(self, event_id: str) -> Stored:
        """Takes back a card that hasn't been decided: the event returns to where it was."""
        stored = self._get(event_id)
        if stored.status not in _RETURNS or stored.approval_id is None:
            raise CalendarError("not_waiting", "this event isn't waiting on a card")
        with contextlib.suppress(ApprovalError):  # already decided: settle says how
            self._gateway.cancel(stored.approval_id, "withdrawn", actor="owner")
        self.settle()
        return self._get(event_id)

    # -- settling cards --------------------------------------------------------------------------

    def settle(self) -> int:
        """Runs what was approved and puts back what wasn't. Returns how many events changed."""
        if not self._lock.acquire(blocking=False):
            return 0
        try:
            changed = 0
            open_cards = self.store.with_status("waiting", "removing")
            if open_cards:
                self._gateway.expire_stale()  # a card past its time puts its event back
            for stored in open_cards:
                changed += self._settle(stored)
            return changed
        finally:
            self._lock.release()

    def _settle(self, stored: Stored) -> int:
        back = _RETURNS[stored.status]
        record = self._gateway.get(stored.approval_id) if stored.approval_id else None
        if record is None:
            return self._back(stored, back, "card_missing")
        status = record.status
        if status in (ApprovalStatus.PENDING, ApprovalStatus.CONSUMED):
            return 0
        if status is ApprovalStatus.APPROVED:
            if self._stopped() or stored.operation_hash is None:
                return 0
            try:
                self._gateway.execute(stored.approval_id or "", stored.operation_hash, AGENT_ID)
            except ExecutionError as error:
                logger.info("calendar operation failed: %s", error.code)
                return self._back(stored, back, error.code[:40])
            except ApprovalError:
                return 0  # expired or cancelled a moment ago: the next look puts it back
            except Exception:  # the gateway has marked it failed; keep the page working
                logger.exception("calendar operation broke")
                return self._back(stored, back, "tool_error")
            return self._done(stored)
        if status is ApprovalStatus.EXECUTED:
            return self._done(stored)
        if status is ApprovalStatus.DENIED:
            return self._back(stored, "discarded" if back == "suggested" else back, "denied")
        if status is ApprovalStatus.CANCELLED:
            return self._back(stored, back, None)
        return self._back(stored, back, "expired" if status is ApprovalStatus.EXPIRED else "failed")

    def _back(self, stored: Stored, status: str, problem: str | None) -> int:
        return int(
            self.store.change(
                stored.id,
                self._clock(),
                only=stored.status,
                status=status,
                approval_id=None,
                operation_hash=None,
                problem=problem,
            )
        )

    def _done(self, stored: Stored) -> int:
        added = stored.status == "waiting"
        now = self._clock()
        changed = self.store.change(
            stored.id,
            now,
            only=stored.status,
            status="added" if added else "removed",
            approval_id=None,
            operation_hash=None,
            problem=None,
            added_at=now if added else stored.added_at,
        )
        if changed:
            self._audit("calendar.added" if added else "calendar.removed", stored.id)
        return int(changed)

    # -- settings --------------------------------------------------------------------------------

    def save_busy(self, values: list[str]) -> list[str]:
        try:
            return self.store.put_busy(values)
        except BusyError as error:
            raise CalendarError("bad_calendar", str(error)) from None

    # -- the background loop ---------------------------------------------------------------------

    async def run(self) -> None:
        while True:
            try:
                if self.store.with_status("waiting", "removing"):
                    await asyncio.to_thread(self.settle)
            except Exception:  # keep the loop alive; the next tick tries again
                logger.exception("calendar settle failed")
            await asyncio.sleep(TICK)

    def _audit(self, event: str, event_id: str, **data: object) -> None:
        with self._engine.begin() as connection:
            append_event(
                connection,
                ts=self._clock(),
                type=event,
                actor="owner",
                data={"id": event_id, **data},
            )
