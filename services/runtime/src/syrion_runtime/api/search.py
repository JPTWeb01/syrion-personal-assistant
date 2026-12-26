"""Settings -> Sources -> Chat search: its switches and its index (ADR-0033).

Like the source switches (ADR-0029): every route needs a dashboard session and every POST the
same-origin checks. Turning a switch off needs only the session, because it only takes authority
away; the index for it is cleared on the next pass, which starts at once. Turning one on needs a
fresh assertion from one of the PC's passkeys over a challenge naming the switch and its current
state, is refused while an emergency stop is active, and lasts 90 days.

The relay never forwards these routes, so a phone can't change them.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, FastAPI, Request, Response
from fastapi import Path as PathParam
from pydantic import BaseModel

from syrion_runtime.api.auth import ERRORS, SAME_ORIGIN, Auth, CurrentSession
from syrion_runtime.api.sources import EnableOptionsResponse, EnableRequest
from syrion_runtime.api.stop import Stops
from syrion_runtime.search.service import ChatSearch
from syrion_runtime.sources import SourceError

SwitchParam = Annotated[str, PathParam(pattern=r"^[a-z]{1,32}$")]


class SwitchResponse(BaseModel):
    name: Literal["vault", "chats", "jobs", "code", "mail", "phone"]
    label: str
    description: str
    on: bool
    until: int | None  # unix seconds, while on
    expired: bool


class IndexResponse(BaseModel):
    notes: int
    chats: int
    jobs: int  # Job Finder's matches, lesson and guides
    code: int  # files and summaries from the code projects (ADR-0054)
    mail: int = 0  # mail messages, never Suspicious ones (ADR-0064)
    passages: int
    embedded: int
    bytes: int
    embedding_model: str
    embedding_available: bool
    running: bool
    last_pass: int | None
    full: bool
    error: str | None


class SearchStatusResponse(BaseModel):
    switches: list[SwitchResponse]
    index: IndexResponse


router = APIRouter(prefix="/api/search", responses=ERRORS)


def _search(request: Request) -> ChatSearch:
    search: ChatSearch = request.app.state.search
    return search


def _not_stopped(stops: Stops) -> None:
    if stops.status() is not None:
        raise SourceError("stopped", "clear the emergency stop at the PC first")


@router.get("", operation_id="searchStatus", response_model=SearchStatusResponse)
def search_status(request: Request, _: CurrentSession) -> SearchStatusResponse:
    search = _search(request)
    stats = search.index.stats()
    status = search.indexer.status
    return SearchStatusResponse(
        switches=[
            SwitchResponse(
                name=s.switch.name,
                label=s.switch.label,
                description=s.switch.description,
                on=s.on,
                until=s.until,
                expired=s.expired,
            )
            for s in search.permission.states()
        ],
        index=IndexResponse(
            notes=stats.documents.get("vault", 0),
            chats=stats.documents.get("chats", 0),
            jobs=stats.documents.get("jobs", 0),
            code=stats.documents.get("code", 0),
            mail=stats.documents.get("mail", 0),
            passages=stats.passages,
            embedded=stats.embedded,
            bytes=stats.bytes,
            embedding_model=status.embedding_model,
            embedding_available=status.embedding_available,
            running=status.running,
            last_pass=status.last_pass,
            full=status.full,
            error=status.error,
        ),
    )


@router.post(
    "/{name}/disable", operation_id="disableChatSearch", dependencies=SAME_ORIGIN, status_code=204
)
def disable_switch(name: SwitchParam, request: Request, _: CurrentSession) -> Response:
    search = _search(request)
    if search.permission.disable(name, actor="owner"):
        search.indexer.request()
    return Response(status_code=204)


@router.post(
    "/{name}/enable/options",
    operation_id="chatSearchEnableOptions",
    dependencies=SAME_ORIGIN,
    response_model=EnableOptionsResponse,
)
def enable_options(
    name: SwitchParam, request: Request, _: CurrentSession, auth: Auth, stops: Stops
) -> EnableOptionsResponse:
    _not_stopped(stops)
    challenge = _search(request).permission.enable_options(name)
    return EnableOptionsResponse(challenge=challenge, options=auth.approval_options(challenge))


@router.post(
    "/{name}/enable", operation_id="enableChatSearch", dependencies=SAME_ORIGIN, status_code=204
)
def enable_switch(
    name: SwitchParam,
    body: EnableRequest,
    request: Request,
    _: CurrentSession,
    auth: Auth,
    stops: Stops,
) -> Response:
    _not_stopped(stops)
    search = _search(request)
    search.permission.enable(name, body.credential, auth)
    search.indexer.request()
    return Response(status_code=204)


@router.post(
    "/rebuild", operation_id="rebuildChatSearch", dependencies=SAME_ORIGIN, status_code=204
)
def rebuild(request: Request, _: CurrentSession, stops: Stops) -> Response:
    _not_stopped(stops)
    _search(request).indexer.rebuild()
    return Response(status_code=204)


def install(app: FastAPI) -> None:
    # SourceError is answered by the handler api.sources installs.
    app.include_router(router)
