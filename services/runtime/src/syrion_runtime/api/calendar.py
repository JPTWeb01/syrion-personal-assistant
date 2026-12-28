"""The Calendar page (ADR-0067): suggestions, approval cards and the events on the Syrion calendar.

Every route needs a dashboard session and every change is a same-origin POST. No route adds an
event to Google: proposing puts it on an approval card, and the Calendar agent adds it only after
the owner approves that card. Looking at the page also settles cards that were decided. Connecting
Google stays at the PC's command line (``syrion calendar connect``). A paired phone does the same
through the relay (``calendar.*``), except changing which calendars are checked for clashes.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from syrion_runtime.api.auth import ERRORS, SAME_ORIGIN, CurrentSession
from syrion_runtime.calendar_agent.event import REMINDERS
from syrion_runtime.calendar_agent.service import CalendarError, CalendarService
from syrion_runtime.calendar_agent.store import MAX_BUSY, Stored

EventParam = Annotated[str, PathParam(pattern=r"^[0-9a-f]{32}$")]
Status = Literal["suggested", "waiting", "added", "removing"]
STATUS = {"not_found": 404}


class EventFields(BaseModel):
    """An event as the owner types it. Times are HH:MM on the PC's clock; none is all day."""

    model_config = ConfigDict(extra="forbid")

    title: str = Field(min_length=1, max_length=400)
    start_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    start_time: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    end_date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_time: str | None = Field(default=None, pattern=r"^\d{2}:\d{2}$")
    location: str = Field(default="", max_length=400)
    notes: str = Field(default="", max_length=2000)
    reminder: int | None = Field(default=None, ge=0, le=max(REMINDERS))


class SuggestBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=1000)
    source: Literal["pc", "chat"] = "pc"


class BusyBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    calendars: list[Annotated[str, Field(max_length=254)]] = Field(max_length=MAX_BUSY)


class CalendarEventResponse(BaseModel):
    id: str
    status: Status
    source: str
    title: str
    start_date: str
    start_time: str | None
    end_date: str
    end_time: str | None
    location: str
    notes: str
    reminder: int | None
    when: str  # how the time reads: "Tue 29 Dec 2026, 3:00 PM to 4:00 PM"
    read_by: str | None  # the local model that read a typed line, if one did
    approval_id: str | None  # the card waiting for the owner, while there is one
    problem: str | None  # why the last card didn't add it: denied, expired or a refusal's code
    created_at: int
    added_at: int | None


class CalendarResponse(BaseModel):
    connected: bool
    address: str | None  # the decoy account
    busy: list[str]  # the other calendars checked for clashes
    today: str
    events: list[CalendarEventResponse]


class BusyResponse(BaseModel):
    busy: list[str]


router = APIRouter(prefix="/api/calendar", responses=ERRORS)


def _calendar(request: Request) -> CalendarService:
    service: CalendarService = request.app.state.calendar
    return service


def event_response(service: CalendarService, stored: Stored) -> CalendarEventResponse:
    return CalendarEventResponse.model_validate(service.view(stored))


def overview(service: CalendarService, limit: int | None = None) -> CalendarResponse:
    found: dict[str, Any] = service.overview()
    if limit is not None:
        found["events"] = found["events"][:limit]
    return CalendarResponse.model_validate(found)


@router.get("", operation_id="getCalendar", response_model=CalendarResponse)
def get_calendar(request: Request, _: CurrentSession) -> CalendarResponse:
    return overview(_calendar(request))


@router.post(
    "/suggest",
    operation_id="suggestCalendarEvent",
    response_model=CalendarEventResponse,
    dependencies=SAME_ORIGIN,
)
def suggest_event(request: Request, _: CurrentSession, body: SuggestBody) -> CalendarEventResponse:
    service = _calendar(request)
    return event_response(service, service.suggest(body.text, body.source))


@router.post(
    "/events",
    operation_id="createCalendarEvent",
    response_model=CalendarEventResponse,
    dependencies=SAME_ORIGIN,
)
def create_event(request: Request, _: CurrentSession, body: EventFields) -> CalendarEventResponse:
    service = _calendar(request)
    return event_response(service, service.create(body.model_dump(), "pc"))


@router.post(
    "/busy", operation_id="saveCalendarBusy", response_model=BusyResponse, dependencies=SAME_ORIGIN
)
def save_busy(request: Request, _: CurrentSession, body: BusyBody) -> BusyResponse:
    return BusyResponse(busy=_calendar(request).save_busy(body.calendars))


@router.post(
    "/{event_id}",
    operation_id="saveCalendarEvent",
    response_model=CalendarEventResponse,
    dependencies=SAME_ORIGIN,
)
def save_event(
    event_id: EventParam, request: Request, _: CurrentSession, body: EventFields
) -> CalendarEventResponse:
    service = _calendar(request)
    return event_response(service, service.save(event_id, body.model_dump()))


@router.post(
    "/{event_id}/propose",
    operation_id="proposeCalendarEvent",
    response_model=CalendarEventResponse,
    dependencies=SAME_ORIGIN,
)
def propose_event(
    event_id: EventParam, request: Request, _: CurrentSession
) -> CalendarEventResponse:
    service = _calendar(request)
    return event_response(service, service.propose(event_id))


@router.post(
    "/{event_id}/remove",
    operation_id="removeCalendarEvent",
    response_model=CalendarEventResponse,
    dependencies=SAME_ORIGIN,
)
def remove_event(
    event_id: EventParam, request: Request, _: CurrentSession
) -> CalendarEventResponse:
    service = _calendar(request)
    return event_response(service, service.propose_removal(event_id))


@router.post(
    "/{event_id}/withdraw",
    operation_id="withdrawCalendarEvent",
    response_model=CalendarEventResponse,
    dependencies=SAME_ORIGIN,
)
def withdraw_event(
    event_id: EventParam, request: Request, _: CurrentSession
) -> CalendarEventResponse:
    service = _calendar(request)
    return event_response(service, service.withdraw(event_id))


@router.post(
    "/{event_id}/discard",
    operation_id="discardCalendarEvent",
    status_code=204,
    response_class=Response,
    dependencies=SAME_ORIGIN,
)
def discard_event(event_id: EventParam, request: Request, _: CurrentSession) -> Response:
    _calendar(request).discard(event_id)
    return Response(status_code=204)


def install(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(CalendarError)
    async def calendar_error(_: Request, error: CalendarError) -> JSONResponse:
        return JSONResponse({"error": error.code}, status_code=STATUS.get(error.code, 400))
