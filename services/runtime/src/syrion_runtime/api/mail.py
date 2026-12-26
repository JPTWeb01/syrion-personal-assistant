"""The Mail page (ADR-0064): the decoy account's mail, sorted and checked, on the PC only.

Every route needs a dashboard session and every POST the same-origin checks. The relay never
forwards these routes: a paired phone sees only the brief's counts. Connecting and disconnecting
are done at the PC's command line (``syrion mail connect`` and ``disconnect``), never here.

A message is returned as plain text. Its links are returned as text with the host each really goes
to, for the page to show without making them clickable; attachments are names, types and sizes.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, FastAPI, Query, Request
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from syrion_runtime.api.auth import ERRORS, SAME_ORIGIN, CurrentSession
from syrion_runtime.mail.parse import host_of
from syrion_runtime.mail.service import MESSAGES, MailService, MailServiceError
from syrion_runtime.mail.store import Stored

MessageParam = Annotated[str, PathParam(pattern=r"^[0-9a-f]{1,32}$")]
Verdict = Literal["safe", "caution", "suspicious"]
Category = Literal["reply", "bills", "jobs", "receipts", "newsletters", "other"]
STATUS = {"too_soon": 429, "busy": 409, "not_found": 404}


class MailCheckResponse(BaseModel):
    at: int
    ok: bool
    code: str | None
    message: str | None  # the code in plain words
    new: int
    suspicious: int = 0
    caution: int = 0
    summarised: int = 0
    summary_code: str | None = None
    deleted: int = 0


class MailCountsResponse(BaseModel):
    total: int
    verdicts: dict[str, int]
    categories: dict[str, int]


class MailStatusResponse(BaseModel):
    connected: bool
    address: str | None
    source_on: bool
    keep_days: int
    every: int
    last_check: MailCheckResponse | None
    counts: MailCountsResponse


class MailItemResponse(BaseModel):
    id: str
    received_at: int
    sender_name: str
    sender_address: str
    subject: str
    verdict: Verdict
    reasons: list[str]
    category: Category | None
    summary: str | None
    attachments: int


class MailListResponse(BaseModel):
    messages: list[MailItemResponse]


class MailLinkResponse(BaseModel):
    text: str
    url: str
    host: str  # where it really goes


class MailAttachmentResponse(BaseModel):
    name: str
    mime: str
    size: int


class MailMessageResponse(BaseModel):
    id: str
    thread_id: str
    received_at: int
    sender_name: str
    sender_address: str
    reply_to: str
    recipients: str
    subject: str
    text: str
    links: list[MailLinkResponse]
    attachments: list[MailAttachmentResponse]
    auth: dict[str, str]
    labels: list[str]
    verdict: Verdict
    reasons: list[str]
    category: Category | None
    summary: str | None
    summarised_by: str | None


router = APIRouter(prefix="/api/mail", responses=ERRORS)


def _mail(request: Request) -> MailService:
    service: MailService = request.app.state.mail
    return service


def _check(result: dict[str, Any] | None) -> MailCheckResponse | None:
    if not result:
        return None
    code = result.get("code")
    return MailCheckResponse(
        at=int(result.get("at", 0)),
        ok=bool(result.get("ok")),
        code=code,
        message=MESSAGES.get(code, code) if code else None,
        new=int(result.get("new", 0)),
        suspicious=int(result.get("suspicious", 0)),
        caution=int(result.get("caution", 0)),
        summarised=int(result.get("summarised", 0)),
        summary_code=result.get("summary_code"),
        deleted=int(result.get("deleted", 0)),
    )


def _item(m: Stored) -> MailItemResponse:
    return MailItemResponse.model_validate(m.brief())


@router.get("", operation_id="mailStatus", response_model=MailStatusResponse)
def mail_status(request: Request, _: CurrentSession) -> MailStatusResponse:
    status = _mail(request).status()
    return MailStatusResponse(
        connected=status["connected"],
        address=status["address"],
        source_on=status["source_on"],
        keep_days=status["keep_days"],
        every=status["every"],
        last_check=_check(status["last_check"]),
        counts=MailCountsResponse.model_validate(status["counts"]),
    )


@router.get("/messages", operation_id="listMail", response_model=MailListResponse)
def list_mail(
    request: Request,
    _: CurrentSession,
    verdict: Annotated[Verdict | None, Query()] = None,
    category: Annotated[Category | Literal["unsorted"] | None, Query()] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
) -> MailListResponse:
    store = _mail(request).store
    if q and q.strip():
        found = store.search_terms(q)
        found = [
            m
            for m in found
            if (verdict is None or m.verdict == verdict)
            and (category is None or (m.category or "unsorted") == category)
        ]
    else:
        found = store.messages(verdict=verdict, category=category)
    return MailListResponse(messages=[_item(m) for m in found])


@router.get("/messages/{message_id}", operation_id="getMail", response_model=MailMessageResponse)
def get_mail(message_id: MessageParam, request: Request, _: CurrentSession) -> MailMessageResponse:
    message = _mail(request).store.get(message_id)
    if message is None:
        raise MailServiceError("not_found", "no such message")
    data = message.full()
    data["links"] = [
        {
            "text": link.get("text", ""),
            "url": link.get("url", ""),
            "host": host_of(link.get("url", "")),
        }
        for link in message.links
    ]
    return MailMessageResponse.model_validate(data)


@router.post(
    "/check", operation_id="checkMail", dependencies=SAME_ORIGIN, response_model=MailCheckResponse
)
def check_mail(request: Request, _: CurrentSession) -> MailCheckResponse:
    result = _check(_mail(request).check_now())
    assert result is not None  # noqa: S101 - a check always returns its result
    return result


def install(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(MailServiceError)
    async def mail_error(_: Request, error: MailServiceError) -> JSONResponse:
        return JSONResponse({"error": error.code}, status_code=STATUS.get(error.code, 400))
