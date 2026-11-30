"""Cloud usage over HTTP for the dashboard's Usage page (ADR-0023). Needs a dashboard session.

Every number is counted from the cloud_usage table, so the page shows real figures or nothing. The
limits are read-only here: they are changed only at the PC with ``syrion cloud limits``.
"""

from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, FastAPI, Request
from pydantic import BaseModel

from syrion_runtime.api.auth import ERRORS, CurrentSession
from syrion_runtime.tools.cloud_usage import TIER, CloudUsageLedger, Totals


class UsageTotals(BaseModel):
    requests: int
    tokens: int
    failed: int
    rate_limited: int
    paid_equivalent_micro_usd: int
    charged_micro_usd: int


class CloudLimits(BaseModel):
    daily_requests: int
    daily_tokens: int | None  # null: no daily token limit
    spend_cap_micro_usd: int
    changed: bool  # set by the owner; otherwise Syrion's defaults
    free_requests_per_day: int  # the provider's published free-tier limits
    free_tokens_per_day: int | None
    checked: str


class ModelUsageResponse(BaseModel):
    provider: str
    model: str
    role: str
    limits: CloudLimits
    last_24h: UsageTotals
    this_month: UsageTotals
    requests_left: int
    tokens_left: int | None
    # Unix seconds: when the oldest send in the last 24 hours stops counting.
    next_free_at: int | None


class CloudUsageResponse(BaseModel):
    tier: Literal["free"]
    taken_at: int
    month_start: int
    models: list[ModelUsageResponse]


def _ledger(request: Request) -> CloudUsageLedger:
    ledger: CloudUsageLedger = request.app.state.cloud_usage
    return ledger


Ledger = Annotated[CloudUsageLedger, Depends(_ledger)]

router = APIRouter(prefix="/api/usage", responses=ERRORS)


def _totals(t: Totals) -> UsageTotals:
    return UsageTotals(
        requests=t.requests,
        tokens=t.tokens,
        failed=t.failed,
        rate_limited=t.rate_limited,
        paid_equivalent_micro_usd=t.paid_equivalent_micro_usd,
        charged_micro_usd=t.charged_micro_usd,
    )


@router.get("/cloud", operation_id="getCloudUsage", response_model=CloudUsageResponse)
def cloud_usage(_: CurrentSession, ledger: Ledger) -> CloudUsageResponse:
    summary = ledger.summary()
    return CloudUsageResponse(
        tier=TIER,
        taken_at=summary.taken_at,
        month_start=summary.month_start,
        models=[
            ModelUsageResponse(
                provider=m.spec.provider,
                model=m.spec.name,
                role=m.spec.role,
                limits=CloudLimits(
                    daily_requests=m.limits.daily_requests,
                    daily_tokens=m.limits.daily_tokens,
                    spend_cap_micro_usd=m.limits.spend_cap_micro_usd,
                    changed=m.limits.changed,
                    free_requests_per_day=m.spec.free_requests_per_day,
                    free_tokens_per_day=m.spec.free_tokens_per_day,
                    checked=m.spec.limits_checked,
                ),
                last_24h=_totals(m.day),
                this_month=_totals(m.month),
                requests_left=max(0, m.limits.daily_requests - m.day.requests),
                tokens_left=None
                if m.limits.daily_tokens is None
                else max(0, m.limits.daily_tokens - m.day.tokens),
                next_free_at=m.next_free_at,
            )
            for m in summary.models
        ],
    )


def install(app: FastAPI) -> None:
    app.include_router(router)
