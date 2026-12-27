"""The Receipts page (ADR-0065): upload receipts, check what the local model read, and confirm.

Every route needs a dashboard session and every POST our own Origin. An upload is the picture
itself (``image/jpeg``, ``image/png`` or ``image/webp``), refused as soon as it is larger than
``MAX_UPLOAD_BYTES``; the other POSTs are JSON with the same-origin checks. A paired phone reaches
the same service through the relay (``relay_client/receipts.py``), without the picture view and
without delete.
"""

from __future__ import annotations

import asyncio
from typing import Annotated, Literal

from fastapi import APIRouter, FastAPI, Query, Request, Response
from fastapi import Path as PathParam
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from syrion_runtime.api.auth import ERRORS, SAME_ORIGIN, CurrentSession
from syrion_runtime.receipts import read as r
from syrion_runtime.receipts.image import MAX_UPLOAD_BYTES
from syrion_runtime.receipts.service import ReceiptsError, ReceiptsService
from syrion_runtime.receipts.store import Stored

ReceiptParam = Annotated[str, PathParam(pattern=r"^[0-9a-f]{32}$")]
Status = Literal["waiting", "read", "failed", "confirmed"]
Source = Literal["pc", "phone"]
Payment = Literal["", "cash", "debit", "credit", "other"]
Category = Literal[
    "groceries",
    "dining",
    "fuel",
    "transport",
    "shopping",
    "household",
    "health",
    "bills",
    "entertainment",
    "travel",
    "other",
]
PICTURE_TYPES = ("image/jpeg", "image/png", "image/webp")
STATUS = {
    "not_found": 404,
    "too_large": 413,
    "not_a_picture": 415,
    "bad_type": 415,
    "invalid_origin": 403,
}

Cents = Annotated[int, Field(ge=0, le=r.MAX_CENTS)]


class ReceiptItemResponse(BaseModel):
    id: str
    added_at: int
    source: Source
    status: Status
    merchant: str
    date: str | None
    currency: str
    total: int | None  # cents
    category: Category | None
    warnings: int


class ReceiptCountsResponse(BaseModel):
    waiting: int
    read: int
    failed: int
    confirmed: int


class ReceiptMonthResponse(BaseModel):
    count: int
    total: int  # cents, confirmed CAD receipts dated this month


class ReceiptReadingResponse(BaseModel):
    code: str
    message: str


class ReceiptsResponse(BaseModel):
    receipts: list[ReceiptItemResponse]
    counts: ReceiptCountsResponse
    month: str  # YYYY-MM
    month_total: ReceiptMonthResponse
    reading: ReceiptReadingResponse | None  # why waiting receipts aren't being read, if so


class ReceiptLineResponse(BaseModel):
    name: str
    amount: int | None


class ReceiptResponse(BaseModel):
    id: str
    added_at: int
    updated_at: int
    source: Source
    width: int
    height: int
    status: Status
    merchant: str
    date: str | None
    currency: str
    subtotal: int | None
    gst: int | None
    pst: int | None
    hst: int | None
    tip: int | None
    total: int | None
    payment: Payment
    category: Category | None
    items: list[ReceiptLineResponse]
    note: str
    warnings: list[str]
    read_by: str | None
    confirmed_at: int | None


class AddedReceiptResponse(BaseModel):
    receipt: ReceiptResponse
    duplicate: bool  # this picture was already uploaded


class ReceiptLine(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=r.ITEM_CHARS)
    amount: int | None = Field(default=None, ge=-r.MAX_CENTS, le=r.MAX_CENTS)


class ReceiptChange(BaseModel):
    """The owner's corrections. Amounts are whole cents."""

    model_config = ConfigDict(extra="forbid")

    merchant: str = Field(default="", max_length=r.MERCHANT_CHARS)
    date: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    currency: str = Field(default="CAD", pattern=r"^[A-Z]{3}$")
    subtotal: Cents | None = None
    gst: Cents | None = None
    pst: Cents | None = None
    hst: Cents | None = None
    tip: Cents | None = None
    total: Cents | None = None
    payment: Payment = ""
    category: Category | None = None
    items: list[ReceiptLine] = Field(default_factory=list, max_length=r.MAX_ITEMS)
    note: str = Field(default="", max_length=r.NOTE_CHARS)
    confirm: bool = False

    def fields(self) -> r.Fields:
        day = r.a_date(self.date)
        if self.date is not None and day is None:
            raise ValueError("not a real date")
        return r.Fields(
            merchant=r.plain(self.merchant, r.MERCHANT_CHARS),
            date=day,
            currency=self.currency,
            subtotal=self.subtotal,
            gst=self.gst,
            pst=self.pst,
            hst=self.hst,
            tip=self.tip,
            total=self.total,
            payment=self.payment,
            category=self.category,
            items=tuple(
                r.Item(name, line.amount)
                for line in self.items
                if (name := r.plain(line.name, r.ITEM_CHARS))
            ),
            note=self.note,
        )


router = APIRouter(prefix="/api/receipts", responses=ERRORS)


def _receipts(request: Request) -> ReceiptsService:
    service: ReceiptsService = request.app.state.receipts
    return service


def full(stored: Stored) -> ReceiptResponse:
    return ReceiptResponse.model_validate(stored.full())


def listing(
    service: ReceiptsService, status: str | None = None, limit: int = 200
) -> ReceiptsResponse:
    state = service.status()
    return ReceiptsResponse(
        receipts=[
            ReceiptItemResponse.model_validate(s.brief())
            for s in service.store.listing(status, limit)
        ],
        counts=ReceiptCountsResponse.model_validate(state["counts"]),
        month=state["month"],
        month_total=ReceiptMonthResponse.model_validate(state["month_total"]),
        reading=ReceiptReadingResponse.model_validate(state["reading"])
        if state["reading"]
        else None,
    )


@router.get("", operation_id="listReceipts", response_model=ReceiptsResponse)
def list_receipts(
    request: Request, _: CurrentSession, status: Annotated[Status | None, Query()] = None
) -> ReceiptsResponse:
    return listing(_receipts(request), status)


async def _picture_body(request: Request) -> bytes:
    """The uploaded picture, refused as soon as it is larger than ``MAX_UPLOAD_BYTES``."""
    origin = request.headers.get("origin", "").lower().rstrip("/")
    if origin not in request.app.state.post_origins:
        raise ReceiptsError("invalid_origin")
    content_type = request.headers.get("content-type", "").split(";")[0].strip().lower()
    if content_type not in PICTURE_TYPES:
        raise ReceiptsError("bad_type")
    length = request.headers.get("content-length")
    if length is None or not length.isdigit():
        raise ReceiptsError("invalid_request")
    if int(length) > MAX_UPLOAD_BYTES:
        raise ReceiptsError("too_large")
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > MAX_UPLOAD_BYTES:
            raise ReceiptsError("too_large")
    return bytes(body)


@router.post(
    "",
    operation_id="addReceipt",
    response_model=AddedReceiptResponse,
    openapi_extra={
        "requestBody": {
            "required": True,
            "content": {
                kind: {"schema": {"type": "string", "format": "binary"}} for kind in PICTURE_TYPES
            },
        }
    },
)
async def add_receipt(request: Request, _: CurrentSession) -> AddedReceiptResponse:
    data = await _picture_body(request)
    stored, duplicate = await asyncio.to_thread(
        _receipts(request).add, data, source="pc", actor="owner"
    )
    return AddedReceiptResponse(receipt=full(stored), duplicate=duplicate)


@router.get("/{receipt_id}", operation_id="getReceipt", response_model=ReceiptResponse)
def get_receipt(receipt_id: ReceiptParam, request: Request, _: CurrentSession) -> ReceiptResponse:
    return full(_receipts(request).get(receipt_id))


@router.get(
    "/{receipt_id}/picture",
    operation_id="getReceiptPicture",
    response_class=Response,
    responses={
        200: {"content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}}}
    },
)
def get_picture(receipt_id: ReceiptParam, request: Request, _: CurrentSession) -> Response:
    picture = _receipts(request).store.image(receipt_id)
    if picture is None:
        raise ReceiptsError("not_found", "no such receipt")
    return Response(
        picture,
        media_type="image/jpeg",
        headers={"Cache-Control": "no-store", "Content-Disposition": "inline"},
    )


@router.post(
    "/{receipt_id}",
    operation_id="saveReceipt",
    dependencies=SAME_ORIGIN,
    response_model=ReceiptResponse,
)
def save_receipt(
    receipt_id: ReceiptParam, change: ReceiptChange, request: Request, _: CurrentSession
) -> ReceiptResponse:
    try:
        fields = change.fields()
    except ValueError:
        raise ReceiptsError("bad_date", "that date doesn't exist") from None
    stored = _receipts(request).save(receipt_id, fields, confirm=change.confirm, actor="owner")
    return full(stored)


@router.post(
    "/{receipt_id}/read",
    operation_id="readReceiptAgain",
    dependencies=SAME_ORIGIN,
    response_model=ReceiptResponse,
)
def read_again(receipt_id: ReceiptParam, request: Request, _: CurrentSession) -> ReceiptResponse:
    return full(_receipts(request).read_again(receipt_id))


@router.post(
    "/{receipt_id}/delete",
    operation_id="deleteReceipt",
    dependencies=SAME_ORIGIN,
    status_code=204,
    response_class=Response,
)
def delete_receipt(receipt_id: ReceiptParam, request: Request, _: CurrentSession) -> Response:
    _receipts(request).delete(receipt_id, actor="owner")
    return Response(status_code=204)


def install(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(ReceiptsError)
    async def receipts_error(_: Request, error: ReceiptsError) -> JSONResponse:
        return JSONResponse({"error": error.code}, status_code=STATUS.get(error.code, 400))
