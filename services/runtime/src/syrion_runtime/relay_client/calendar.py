"""The Calendar agent on a paired phone, through the relay (ADR-0067).

  calendar.list                             the decoy account, the clash calendars and the newest
                                            events (at most ``LIST_LIMIT``)
  calendar.suggest {text, chat?}            a suggestion from one typed line
  calendar.create {...fields}               a suggestion from the fields
  calendar.save {id, ...fields}             change a suggestion
  calendar.propose {id}                     put it on an approval card
  calendar.remove {id}                      a card to take an added event off
  calendar.withdraw {id}                    take back a card not decided yet
  calendar.discard {id}                     drop a suggestion

The cards are approved like any other, with the phone's passkey (``approvals.approve``); both
calendar tools are R1 and not local-only. Which calendars are checked for clashes changes on the
PC only.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from pydantic import BaseModel, Field

from syrion_runtime.api.calendar import EventFields, event_response, overview
from syrion_runtime.calendar_agent.service import CalendarError, CalendarService
from syrion_runtime.calendar_agent.store import Stored

LIST_LIMIT = 20  # events in one answer, well inside one sealed message
_ID = r"^[0-9a-f]{32}$"


class RemoteCalendarError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Id(BaseModel):
    id: str = Field(pattern=_ID)


class _Suggest(BaseModel):
    text: str = Field(min_length=1, max_length=1000)
    chat: bool = False


def _fields(message: dict[str, Any]) -> dict[str, Any]:
    wanted = {k: v for k, v in message.items() if k not in ("type", "rid", "id")}
    return EventFields.model_validate(wanted).model_dump()


class RemoteCalendar:
    def __init__(self, calendar: CalendarService) -> None:
        self._calendar = calendar

    def _one(self, action: Callable[[], Stored]) -> dict[str, Any]:
        try:
            stored = action()
        except CalendarError as error:
            raise RemoteCalendarError(error.code) from None
        return {"event": event_response(self._calendar, stored).model_dump(mode="json")}

    def list(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        return overview(self._calendar, LIST_LIMIT).model_dump(mode="json")

    def suggest(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Suggest.model_validate({k: message[k] for k in ("text", "chat") if k in message})
        source = "chat" if body.chat else "phone"
        return self._one(lambda: self._calendar.suggest(body.text, source))

    def create(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        fields = _fields(message)
        return self._one(lambda: self._calendar.create(fields, "phone"))

    def save(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Id.model_validate({"id": message.get("id")})
        fields = _fields(message)
        return self._one(lambda: self._calendar.save(body.id, fields))

    def propose(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Id.model_validate({"id": message.get("id")})
        return self._one(lambda: self._calendar.propose(body.id))

    def remove(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Id.model_validate({"id": message.get("id")})
        return self._one(lambda: self._calendar.propose_removal(body.id))

    def withdraw(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Id.model_validate({"id": message.get("id")})
        return self._one(lambda: self._calendar.withdraw(body.id))

    def discard(self, device: str, message: dict[str, Any]) -> dict[str, Any]:
        body = _Id.model_validate({"id": message.get("id")})
        try:
            self._calendar.discard(body.id)
        except CalendarError as error:
            raise RemoteCalendarError(error.code) from None
        return {"discarded": body.id}
