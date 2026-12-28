"""``calendar.add_event`` and ``calendar.remove_event`` (ADR-0067): the Calendar agent's two tools.

Both change only the Syrion calendar in the decoy account, so both are R1 and reversible: an
event added can be taken off, and one taken off can be suggested again. They are not local-only,
so the owner can approve them on a paired phone. Each one's validator runs when it is proposed
and again on the frozen operation just before it runs: the calendar must still be the one Syrion
made, and the event's fields must be exactly what ``event.check`` makes of them.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from typing import Any

import httpx2
from sqlalchemy import Engine

from syrion_runtime.calendar_agent import google as g
from syrion_runtime.calendar_agent.event import EventError, check, google_body
from syrion_runtime.calendar_agent.store import CALENDAR_KEY, CalendarStore
from syrion_runtime.credentials import KeyStoreError, SecretStore
from syrion_runtime.gateway.operation import OperationFields, OperationRequest, RiskTier
from syrion_runtime.gateway.tools import ToolSpec

AGENT_ID = "calendar"
ADD_TOOL = "calendar.add_event"
REMOVE_TOOL = "calendar.remove_event"
TOOLS = (ADD_TOOL, REMOVE_TOOL)
_EVENT_KEYS = frozenset(
    {"title", "start_date", "start_time", "end_date", "end_time", "location", "notes", "reminder"}
)
_ADD_KEYS = _EVENT_KEYS | {"event_id", "calendar_id"}
_REMOVE_KEYS = frozenset({"event_id", "calendar_id", "title", "when"})


class ToolRefusedError(ValueError):
    def __init__(self, code: str, detail: str) -> None:
        super().__init__(detail)
        self.code = code


Connect = Callable[[], tuple[g.Calendar, str]]


def connector(
    engine: Engine, secrets: SecretStore, *, transport: httpx2.BaseTransport | None = None
) -> Connect:
    """Opens the Calendar API with the stored sign-in and gives the Syrion calendar's id."""
    store = CalendarStore(engine)

    def connect() -> tuple[g.Calendar, str]:
        calendar_id = store.meta(CALENDAR_KEY)
        try:
            sign_in = g.load_sign_in(secrets)
        except KeyStoreError:
            sign_in = None
        if sign_in is None or calendar_id is None:
            raise g.GoogleError(
                "not_connected", "Google Calendar isn't connected: run `syrion calendar connect`"
            )
        return g.Calendar(sign_in, g.google(transport), transport=transport), calendar_id

    return connect


def _ids(operation: OperationFields, store: CalendarStore, keys: frozenset[str]) -> None:
    params = operation.params
    if set(params) != keys:
        raise ToolRefusedError("bad_params", "the operation's fields aren't a calendar event")
    try:
        g.check_event_id(params["event_id"])
        g.check_calendar_id(params["calendar_id"])
    except g.GoogleError as error:
        raise ToolRefusedError(error.code, error.detail) from None
    if params["calendar_id"] != store.meta(CALENDAR_KEY):
        raise ToolRefusedError(
            "other_calendar", "the Syrion calendar changed since this was proposed: propose again"
        )


def calendar_tools(
    engine: Engine,
    secrets: SecretStore,
    *,
    transport: httpx2.BaseTransport | None = None,
    tz: dt.tzinfo | None = None,
    connect: Connect | None = None,
) -> list[ToolSpec]:
    store = CalendarStore(engine)
    opened = connect or connector(engine, secrets, transport=transport)

    def validate_add(operation: OperationFields) -> None:
        _ids(operation, store, _ADD_KEYS)
        fields = {key: operation.params[key] for key in _EVENT_KEYS}
        try:
            event = check(fields)
        except EventError as error:
            raise ToolRefusedError(error.code, error.detail) from None
        if event.params() != fields:
            raise ToolRefusedError("bad_params", "the event's fields aren't in their checked form")

    def run_add(operation: OperationRequest) -> dict[str, Any]:
        params = operation.params
        event = check({key: params[key] for key in _EVENT_KEYS})
        try:
            calendar, calendar_id = opened()
            fresh = calendar.add_event(calendar_id, params["event_id"], google_body(event, tz))
        except g.GoogleError as error:
            raise ToolRefusedError(error.code, error.detail) from None
        return {"event_id": params["event_id"], "added": True, "already_there": not fresh}

    def validate_remove(operation: OperationFields) -> None:
        _ids(operation, store, _REMOVE_KEYS)
        params = operation.params
        if not isinstance(params["title"], str) or not isinstance(params["when"], str):
            raise ToolRefusedError("bad_params", "the operation's fields aren't a calendar event")

    def run_remove(operation: OperationRequest) -> dict[str, Any]:
        params = operation.params
        try:
            calendar, calendar_id = opened()
            found = calendar.remove_event(calendar_id, params["event_id"])
        except g.GoogleError as error:
            raise ToolRefusedError(error.code, error.detail) from None
        return {"event_id": params["event_id"], "removed": True, "already_gone": not found}

    return [
        ToolSpec(ADD_TOOL, RiskTier.R1, True, validate=validate_add, execute=run_add),
        ToolSpec(REMOVE_TOOL, RiskTier.R1, True, validate=validate_remove, execute=run_remove),
    ]
