"""The Expenses page (ADR-0066): what was spent in a day, week, pay period or month.

Every route needs a dashboard session. Changing the settings is a same-origin POST on the PC; a
paired phone reads the report through the relay (``expenses.report``) and cannot change them. The
CSV download is the period's confirmed receipts, with every cell that could start a spreadsheet
formula made plain text.
"""

from __future__ import annotations

import csv
import datetime as dt
import io
from typing import Annotated, Literal

from fastapi import APIRouter, FastAPI, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from syrion_runtime.api.auth import ERRORS, SAME_ORIGIN, CurrentSession
from syrion_runtime.expenses.periods import MAX_AHEAD, MAX_BACK, MAX_BUDGET, PeriodError, Settings
from syrion_runtime.expenses.service import ExpensesError, ExpensesService

Period = Literal["day", "week", "payday", "month"]
Schedule = Literal["weekly", "biweekly", "semimonthly", "monthly"]
Offset = Annotated[int, Query(ge=-MAX_BACK, le=MAX_AHEAD)]
Budget = Annotated[int, Field(gt=0, le=MAX_BUDGET)]
EXPORT_LIMIT = 5000


class ExpenseBudgets(BaseModel):
    model_config = ConfigDict(extra="forbid")

    day: Budget | None = None  # cents
    week: Budget | None = None
    payday: Budget | None = None
    month: Budget | None = None


class ExpenseSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    period: Period = "month"
    week_start: int = Field(default=0, ge=0, le=6)  # 0 Monday … 6 Sunday
    schedule: Schedule = "biweekly"
    payday: str | None = Field(default=None, pattern=r"^\d{4}-\d{2}-\d{2}$")
    pay_days: tuple[int, int] = (15, 31)
    budgets: ExpenseBudgets = Field(default_factory=ExpenseBudgets)

    def settings(self) -> Settings:
        try:
            payday = dt.date.fromisoformat(self.payday) if self.payday else None
        except ValueError:
            raise ExpensesError("bad_payday") from None
        return Settings(
            period=self.period,
            week_start=self.week_start,
            schedule=self.schedule,
            payday=payday,
            pay_days=self.pay_days,
            budgets=self.budgets.model_dump(),
        )


class ExpenseCategory(BaseModel):
    category: str
    total: int  # cents
    count: int


class ExpenseDay(BaseModel):
    date: str
    total: int


class ExpenseReceipt(BaseModel):
    id: str
    date: str
    merchant: str
    category: str | None
    total: int


class ExpensesResponse(BaseModel):
    settings: ExpenseSettings
    period: Period
    offset: int
    start: str  # YYYY-MM-DD, inclusive
    end: str
    today: str
    total: int  # cents: confirmed CAD receipts dated in the period
    count: int
    budget: int | None
    left: int | None  # negative when over the budget
    previous_total: int
    categories: list[ExpenseCategory]
    days: list[ExpenseDay]
    receipts: list[ExpenseReceipt]
    unchecked: int  # receipts dated in the period still waiting to be confirmed
    other_currency: int  # confirmed but not in CAD, so not counted
    undated: int  # confirmed without a date, in no period


router = APIRouter(prefix="/api/expenses", responses=ERRORS)


def _expenses(request: Request) -> ExpensesService:
    service: ExpensesService = request.app.state.expenses
    return service


def report(
    service: ExpensesService, kind: str | None, offset: int, limit: int = 200
) -> ExpensesResponse:
    try:
        return ExpensesResponse.model_validate(service.report(kind, offset, limit))
    except PeriodError as error:
        raise ExpensesError(error.code) from None


@router.get("", operation_id="getExpenses", response_model=ExpensesResponse)
def get_expenses(
    request: Request,
    _: CurrentSession,
    period: Annotated[Period | None, Query()] = None,
    offset: Offset = 0,
) -> ExpensesResponse:
    return report(_expenses(request), period, offset)


@router.post(
    "/settings",
    operation_id="saveExpenseSettings",
    response_model=ExpenseSettings,
    dependencies=SAME_ORIGIN,
)
def save_settings(request: Request, _: CurrentSession, body: ExpenseSettings) -> ExpenseSettings:
    try:
        saved = _expenses(request).save_settings(body.settings(), actor="owner")
    except PeriodError as error:
        raise ExpensesError(error.code) from None
    return ExpenseSettings.model_validate(saved.to_json())


def _cell(value: object) -> str:
    """Text a spreadsheet shows as it is, never as a formula."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@router.get(
    "/export",
    operation_id="exportExpenses",
    response_class=Response,
    responses={200: {"content": {"text/csv": {"schema": {"type": "string"}}}}},
)
def export_expenses(
    request: Request,
    _: CurrentSession,
    period: Annotated[Period | None, Query()] = None,
    offset: Offset = 0,
) -> Response:
    found = report(_expenses(request), period, offset, EXPORT_LIMIT)
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\r\n")
    writer.writerow(["Date", "Shop", "Category", "Total (CAD)"])
    for row in sorted(found.receipts, key=lambda r: r.date):
        writer.writerow(
            [_cell(row.date), _cell(row.merchant), _cell(row.category), f"{row.total / 100:.2f}"]
        )
    name = f"expenses-{found.start}-to-{found.end}.csv"
    return Response(
        out.getvalue().encode("utf-8-sig"),
        media_type="text/csv; charset=utf-8",
        headers={
            "Cache-Control": "no-store",
            "Content-Disposition": f'attachment; filename="{name}"',
        },
    )


def install(app: FastAPI) -> None:
    app.include_router(router)

    @app.exception_handler(ExpensesError)
    async def expenses_error(_: Request, error: ExpensesError) -> JSONResponse:
        return JSONResponse({"error": error.code}, status_code=400)
