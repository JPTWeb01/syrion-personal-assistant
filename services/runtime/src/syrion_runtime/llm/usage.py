"""Usage tracking: one row per request, with counts and timings but never content."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

from sqlalchemy import Engine, case, func, insert, select

from syrion_runtime.llm.types import Usage
from syrion_runtime.storage.models import LlmUsage


@dataclass(frozen=True, slots=True)
class UsageRecord:
    at: int
    provider: str
    model: str
    outcome: str
    error_code: str | None
    prompt_tokens: int
    completion_tokens: int
    load_ms: int
    duration_ms: int


@dataclass(frozen=True, slots=True)
class UsageTotal:
    model: str
    requests: int
    errors: int
    prompt_tokens: int
    completion_tokens: int


class UsageLog:
    def __init__(self, engine: Engine, clock: Callable[[], float] = time.time) -> None:
        self._engine = engine
        self._clock = clock

    def now(self) -> int:
        return int(self._clock())

    def record(
        self,
        *,
        at: int,
        provider: str,
        model: str,
        outcome: str,
        error_code: str | None = None,
        usage: Usage | None = None,
        duration_ms: int = 0,
    ) -> None:
        usage = usage or Usage()
        with self._engine.begin() as connection:
            connection.execute(
                insert(LlmUsage).values(
                    at=at,
                    provider=provider,
                    model=model,
                    outcome=outcome,
                    error_code=error_code,
                    prompt_tokens=usage.prompt_tokens,
                    completion_tokens=usage.completion_tokens,
                    load_ms=usage.load_ms,
                    duration_ms=max(0, duration_ms),
                )
            )

    def recent(self, limit: int = 20) -> list[UsageRecord]:
        query = select(LlmUsage).order_by(LlmUsage.id.desc()).limit(limit)
        with self._engine.connect() as connection:
            rows = connection.execute(query).all()
        return [
            UsageRecord(
                r.at,
                r.provider,
                r.model,
                r.outcome,
                r.error_code,
                r.prompt_tokens,
                r.completion_tokens,
                r.load_ms,
                r.duration_ms,
            )
            for r in rows
        ]

    def totals(self, since: int = 0) -> list[UsageTotal]:
        errors = func.sum(case((LlmUsage.outcome == "error", 1), else_=0))
        query = (
            select(
                LlmUsage.model,
                func.count(),
                errors,
                func.sum(LlmUsage.prompt_tokens),
                func.sum(LlmUsage.completion_tokens),
            )
            .where(LlmUsage.at >= since)
            .group_by(LlmUsage.model)
            .order_by(LlmUsage.model)
        )
        with self._engine.connect() as connection:
            rows = connection.execute(query).all()
        return [UsageTotal(m, n, int(e or 0), int(p or 0), int(c or 0)) for m, n, e, p, c in rows]
