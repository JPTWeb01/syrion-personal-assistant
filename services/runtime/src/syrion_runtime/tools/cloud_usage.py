"""Cloud usage and limits (ADR-0023).

Every approved cloud send is counted against the model's limits before it goes out:
- a number of requests in the last 24 hours, and for Groq a number of tokens, set a tenth below the
  provider's free-tier limits unless the owner changed them with ``syrion cloud limits``;
- a spending cap for this calendar month, $0 by default. On the free tier, the only tier Syrion
  uses, a request is charged $0, so the cap refuses nothing until a paid tier exists.

"The last 24 hours" is counted from each send. Neither provider's reset time is earlier than that
window, so Syrion stops before the provider would.

The check runs twice: before an approval card is made, so the owner never approves a card that
would be refused, and at send, where the check and the reservation of the send are one
``BEGIN IMMEDIATE`` transaction, so two sends can never both take the last slot. A reserved send
counts at its estimate (the prompt and the full reply limit) until it finishes. A refusal says which
limit was reached and never picks another model or provider (ADR-0009).

Rows hold counts and costs, never the text.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Connection, Engine, and_, case, delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError

from syrion_runtime.audit.chain import append_event
from syrion_runtime.llm.errors import LLMError
from syrion_runtime.llm.registry import CHARS_PER_TOKEN, ModelRegistry, ModelSpec
from syrion_runtime.storage.models import CloudLimit, CloudUsage
from syrion_runtime.tools.cloud import CloudRefused, paid_cost_micro_usd

TIER = "free"  # the only tier; a paid one needs a migration and its own review (ADR-0023)
DAY_SECONDS = 24 * 60 * 60
MAX_LIMIT = 10_000_000  # far above any free tier; refuses typing mistakes like an extra zero
MAX_SPEND_CAP_MICRO_USD = 1_000 * 1_000_000


@dataclass(frozen=True, slots=True)
class Limits:
    daily_requests: int
    daily_tokens: int | None  # None: no daily token limit
    spend_cap_micro_usd: int
    changed: bool  # the owner changed them; otherwise the registry's defaults


@dataclass(frozen=True, slots=True)
class Totals:
    requests: int = 0
    tokens: int = 0
    failed: int = 0
    rate_limited: int = 0
    paid_equivalent_micro_usd: int = 0
    charged_micro_usd: int = 0


@dataclass(frozen=True, slots=True)
class ModelUsage:
    spec: ModelSpec
    limits: Limits
    day: Totals  # the last 24 hours
    month: Totals  # since the start of this calendar month, in the PC's time zone
    next_free_at: int | None  # when the oldest send in the window stops counting


@dataclass(frozen=True, slots=True)
class UsageSummary:
    taken_at: int
    month_start: int
    models: list[ModelUsage]


def charge_micro_usd(spec: ModelSpec, paid_equivalent: int, tier: str = TIER) -> int:
    """What the provider bills for a request: nothing on the free tier."""
    return 0 if tier == "free" else paid_equivalent


def refusal(
    spec: ModelSpec,
    limits: Limits,
    day: Totals,
    month_charged: int,
    *,
    tokens: int,
    charge: int,
) -> CloudRefused | None:
    """Why a request of ``tokens`` costing ``charge`` may not go out now, or None."""
    if day.requests + 1 > limits.daily_requests:
        return CloudRefused(
            "daily_limit",
            f"{spec.name} has reached Syrion's limit of {limits.daily_requests} requests in 24 "
            f"hours{_free(spec.free_requests_per_day, 'requests')}. Change it with "
            "`syrion cloud limits`",
        )
    if limits.daily_tokens is not None and day.tokens + tokens > limits.daily_tokens:
        return CloudRefused(
            "daily_limit",
            f"this request (up to {tokens} tokens) would take {spec.name} past Syrion's limit of "
            f"{limits.daily_tokens} tokens in 24 hours ({day.tokens} used"
            f"{_free(spec.free_tokens_per_day, 'tokens')}). A shorter message or "
            '"Send only this message" may fit',
        )
    if month_charged + charge > limits.spend_cap_micro_usd:
        return CloudRefused(
            "spend_cap",
            f"this request could cost up to {money(charge)}, which would take {spec.name} past "
            f"its {money(limits.spend_cap_micro_usd)} spending cap for this month "
            f"({money(month_charged)} charged so far)",
        )
    return None


def _free(published: int | None, unit: str) -> str:
    return f"; the free tier allows {published:,} {unit}" if published else ""


def money(micro_usd: int) -> str:
    return f"${micro_usd / 1_000_000:.6f}".rstrip("0").rstrip(".")


def month_start(now: float) -> int:
    # Naive local time, so .timestamp() uses the offset in force on the 1st (it may differ from
    # today's after a daylight-saving change), not today's fixed offset.
    local = datetime.fromtimestamp(now)
    return int(local.replace(day=1, hour=0, minute=0, second=0, microsecond=0).timestamp())


def _request_tokens(estimate: dict[str, Any]) -> int:
    return int(estimate["prompt_tokens"]) + int(estimate["max_reply_tokens"])


class CloudUsageLedger:
    def __init__(
        self, engine: Engine, registry: ModelRegistry, clock: Callable[[], float] = time.time
    ) -> None:
        self._engine = engine
        self._registry = registry
        self._clock = clock

    def _cloud_spec(self, model: str) -> ModelSpec:
        spec = self._registry.get(model)
        if not spec.cloud:
            raise LLMError("unknown_model", f"{model} is not a cloud model")
        return spec

    # -- limits -----------------------------------------------------------------------------------

    def limits(self, spec: ModelSpec, connection: Connection | None = None) -> Limits:
        query = select(CloudLimit).where(
            CloudLimit.provider == spec.provider, CloudLimit.model == spec.name
        )
        if connection is None:
            with self._engine.connect() as fresh:
                row = fresh.execute(query).first()
        else:
            row = connection.execute(query).first()
        if row is None:
            return Limits(spec.default_daily_requests, spec.default_daily_tokens, 0, False)
        return Limits(row.daily_requests, row.daily_tokens, row.spend_cap_micro_usd, True)

    def set_limits(
        self,
        model: str,
        *,
        daily_requests: int | None = None,
        daily_tokens: int | None = None,
        no_token_limit: bool = False,
        spend_cap_micro_usd: int | None = None,
        actor: str = "owner",
    ) -> Limits:
        """Change some of a model's limits; the rest keep their current values. Audited."""
        spec = self._cloud_spec(model)
        for value in (daily_requests, daily_tokens):
            if value is not None and not 0 <= value <= MAX_LIMIT:
                raise ValueError(f"a limit must be between 0 and {MAX_LIMIT:,}")
        if spend_cap_micro_usd is not None and not (
            0 <= spend_cap_micro_usd <= MAX_SPEND_CAP_MICRO_USD
        ):
            raise ValueError(
                f"the spending cap must be between $0 and {money(MAX_SPEND_CAP_MICRO_USD)}"
            )
        now = int(self._clock())
        with self._engine.begin() as connection:
            old = self.limits(spec, connection)
            new = Limits(
                old.daily_requests if daily_requests is None else daily_requests,
                None
                if no_token_limit
                else (old.daily_tokens if daily_tokens is None else daily_tokens),
                old.spend_cap_micro_usd if spend_cap_micro_usd is None else spend_cap_micro_usd,
                True,
            )
            connection.execute(
                delete(CloudLimit).where(
                    CloudLimit.provider == spec.provider, CloudLimit.model == spec.name
                )
            )
            connection.execute(
                insert(CloudLimit).values(
                    provider=spec.provider,
                    model=spec.name,
                    daily_requests=new.daily_requests,
                    daily_tokens=new.daily_tokens,
                    spend_cap_micro_usd=new.spend_cap_micro_usd,
                    updated_at=now,
                )
            )
            self._audit(connection, now, actor, spec, old, new)
        return new

    def reset_limits(self, model: str, *, actor: str = "owner") -> Limits:
        """Go back to the registry's defaults. Audited."""
        spec = self._cloud_spec(model)
        now = int(self._clock())
        with self._engine.begin() as connection:
            old = self.limits(spec, connection)
            connection.execute(
                delete(CloudLimit).where(
                    CloudLimit.provider == spec.provider, CloudLimit.model == spec.name
                )
            )
            new = self.limits(spec, connection)
            if old != new:
                self._audit(connection, now, actor, spec, old, new)
        return new

    def _audit(
        self,
        connection: Connection,
        now: int,
        actor: str,
        spec: ModelSpec,
        old: Limits,
        new: Limits,
    ) -> None:
        def fields(limits: Limits) -> dict[str, Any]:
            return {
                "daily_requests": limits.daily_requests,
                "daily_tokens": limits.daily_tokens,
                "spend_cap_micro_usd": limits.spend_cap_micro_usd,
            }

        append_event(
            connection,
            ts=now,
            type="cloud.limits_changed",
            actor=actor,
            data={
                "provider": spec.provider,
                "model": spec.name,
                "old": fields(old),
                "new": {**fields(new), "default": not new.changed},
            },
        )

    # -- counting ---------------------------------------------------------------------------------

    def _totals(self, connection: Connection, spec: ModelSpec, since: int) -> Totals:
        # A reserved row holds the estimate and the full reply limit; a finished one, real counts.
        row = connection.execute(
            select(
                func.count(),
                func.sum(CloudUsage.prompt_tokens + CloudUsage.completion_tokens),
                func.sum(case((CloudUsage.outcome == "error", 1), else_=0)),
                func.sum(case((CloudUsage.error_code == "rate_limited", 1), else_=0)),
                func.sum(CloudUsage.paid_equivalent_micro_usd),
                func.sum(CloudUsage.charged_micro_usd),
            ).where(
                CloudUsage.provider == spec.provider,
                CloudUsage.model == spec.name,
                CloudUsage.at > since,
            )
        ).one()
        n, t, f, r, p, c = row
        return Totals(int(n), int(t or 0), int(f or 0), int(r or 0), int(p or 0), int(c or 0))

    def _refusal(
        self, connection: Connection, spec: ModelSpec, estimate: dict[str, Any], now: float
    ) -> CloudRefused | None:
        day = self._totals(connection, spec, int(now) - DAY_SECONDS)
        month = self._totals(connection, spec, month_start(now) - 1)
        charge = charge_micro_usd(spec, int(estimate["paid_cost_micro_usd"]))
        return refusal(
            spec,
            self.limits(spec, connection),
            day,
            month.charged_micro_usd,
            tokens=_request_tokens(estimate),
            charge=charge,
        )

    def check(self, spec: ModelSpec, estimate: dict[str, Any]) -> None:
        """Before a card is made: raise CloudRefused if the request would be refused at send."""
        with self._engine.connect() as connection:
            problem = self._refusal(connection, spec, estimate, self._clock())
        if problem is not None:
            raise problem

    def reserve(self, spec: ModelSpec, operation_hash: str, estimate: dict[str, Any]) -> None:
        """At send: check the limits and count this send, in one transaction. Raises CloudRefused,
        or LLMError ``approval_required`` when this operation was already counted."""
        now = self._clock()
        try:
            with self._engine.begin() as connection:
                problem = self._refusal(connection, spec, estimate, now)
                if problem is not None:
                    raise problem
                paid = int(estimate["paid_cost_micro_usd"])
                connection.execute(
                    insert(CloudUsage).values(
                        operation_hash=operation_hash,
                        at=int(now),
                        finished_at=None,
                        provider=spec.provider,
                        model=spec.name,
                        tier=TIER,
                        outcome="reserved",
                        error_code=None,
                        prompt_tokens=int(estimate["prompt_tokens"]),
                        completion_tokens=int(estimate["max_reply_tokens"]),
                        paid_equivalent_micro_usd=paid,
                        charged_micro_usd=charge_micro_usd(spec, paid),
                    )
                )
        except IntegrityError:
            raise LLMError("approval_required", "this approval was already used") from None

    def finish(
        self,
        spec: ModelSpec,
        operation_hash: str,
        *,
        outcome: str,
        error_code: str | None,
        prompt_tokens: int | None,
        completion_tokens: int | None,
        reply_chars: int,
    ) -> None:
        """Record how a reserved send ended. Unknown counts are estimated, never left at zero:
        the prompt was sent, and the reply so far is counted from its length."""
        with self._engine.begin() as connection:
            row = connection.execute(
                select(CloudUsage.prompt_tokens).where(
                    CloudUsage.operation_hash == operation_hash, CloudUsage.outcome == "reserved"
                )
            ).first()
            if row is None:
                return
            prompt = row.prompt_tokens if prompt_tokens is None else prompt_tokens
            completion = (
                -(-reply_chars // CHARS_PER_TOKEN)
                if completion_tokens is None
                else completion_tokens
            )
            paid = paid_cost_micro_usd(spec, prompt, completion)
            connection.execute(
                update(CloudUsage)
                .where(
                    and_(
                        CloudUsage.operation_hash == operation_hash,
                        CloudUsage.outcome == "reserved",
                    )
                )
                .values(
                    outcome=outcome,
                    error_code=(error_code or "error")[:32] if outcome == "error" else None,
                    finished_at=max(int(self._clock()), 0),
                    prompt_tokens=max(prompt, 0),
                    completion_tokens=max(completion, 0),
                    paid_equivalent_micro_usd=paid,
                    charged_micro_usd=charge_micro_usd(spec, paid),
                )
            )

    # -- the usage page ---------------------------------------------------------------------------

    def summary(self) -> UsageSummary:
        now = self._clock()
        since = int(now) - DAY_SECONDS
        start = month_start(now)
        result: list[ModelUsage] = []
        with self._engine.connect() as connection:
            for spec in self._registry.all():
                if not spec.cloud:
                    continue
                limits = self.limits(spec, connection)
                day = self._totals(connection, spec, since)
                oldest = connection.execute(
                    select(func.min(CloudUsage.at)).where(
                        CloudUsage.provider == spec.provider,
                        CloudUsage.model == spec.name,
                        CloudUsage.at > since,
                    )
                ).scalar()
                result.append(
                    ModelUsage(
                        spec=spec,
                        limits=limits,
                        day=day,
                        month=self._totals(connection, spec, start - 1),
                        next_free_at=None if oldest is None else int(oldest) + DAY_SECONDS,
                    )
                )
        return UsageSummary(int(now), start, result)
