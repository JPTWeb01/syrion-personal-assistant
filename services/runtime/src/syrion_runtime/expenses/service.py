"""The Expenses agent (ADR-0066): what the owner spent in a period, from confirmed receipts.

Only confirmed receipts in Canadian dollars with a date count; nothing is converted or guessed.
A report also says how many receipts dated in the period still wait to be checked, how many
confirmed ones are in another currency, and how many confirmed ones have no date, so the owner
knows what the total leaves out. The settings live in ``runtime_meta`` as ``expenses.settings``;
only the PC changes them, and the change is audited without amounts.
"""

from __future__ import annotations

import datetime as dt
import json
import time
from collections.abc import Callable
from typing import Any

from sqlalchemy import Engine, func, select

from syrion_runtime.audit.chain import append_event
from syrion_runtime.expenses.periods import Settings, period
from syrion_runtime.mail.store import get_meta, set_meta
from syrion_runtime.storage.models import Receipt

SETTINGS_KEY = "expenses.settings"
LIST_LIMIT = 200
UNCHECKED = ("waiting", "read", "failed")


class ExpensesError(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _now() -> int:
    return int(time.time())


class ExpensesService:
    def __init__(
        self,
        engine: Engine,
        *,
        clock: Callable[[], int] = _now,
        today: Callable[[], dt.date] = dt.date.today,
    ) -> None:
        self._engine = engine
        self._clock = clock
        self._today = today

    def settings(self) -> Settings:
        with self._engine.connect() as connection:
            value = get_meta(connection, SETTINGS_KEY)
        try:
            return Settings.from_json(json.loads(value)) if value else Settings()
        except ValueError:
            return Settings()

    def save_settings(self, settings: Settings, *, actor: str) -> Settings:
        settings.check()
        with self._engine.begin() as connection:
            set_meta(connection, SETTINGS_KEY, json.dumps(settings.to_json(), sort_keys=True))
            append_event(
                connection,
                ts=self._clock(),
                type="expenses.settings_changed",
                actor=actor,
                data={"period": settings.period, "schedule": settings.schedule},
            )
        return settings

    def report(
        self, kind: str | None = None, offset: int = 0, limit: int = LIST_LIMIT
    ) -> dict[str, Any]:
        settings = self.settings()
        kind = kind or settings.period
        start, end = period(kind, self._today(), offset, settings)
        before_start, before_end = period(kind, start - dt.timedelta(days=1), 0, settings)
        first, last = start.isoformat(), end.isoformat()
        confirmed_cad = (
            Receipt.status == "confirmed",
            Receipt.currency == "CAD",
            Receipt.total.is_not(None),
        )
        dated = (Receipt.date >= first, Receipt.date <= last)
        with self._engine.connect() as connection:
            categories: list[dict[str, Any]] = [
                {"category": category or "uncategorised", "total": int(total or 0), "count": int(n)}
                for category, total, n in connection.execute(
                    select(Receipt.category, func.sum(Receipt.total), func.count())
                    .where(*confirmed_cad, *dated)
                    .group_by(Receipt.category)
                )
            ]
            days = [
                {"date": day, "total": int(total or 0)}
                for day, total in connection.execute(
                    select(Receipt.date, func.sum(Receipt.total))
                    .where(*confirmed_cad, *dated)
                    .group_by(Receipt.date)
                    .order_by(Receipt.date)
                )
            ]
            receipts = [
                {
                    "id": row.id,
                    "date": row.date,
                    "merchant": row.merchant,
                    "category": row.category,
                    "total": int(row.total),
                }
                for row in connection.execute(
                    select(
                        Receipt.id, Receipt.date, Receipt.merchant, Receipt.category, Receipt.total
                    )
                    .where(*confirmed_cad, *dated)
                    .order_by(Receipt.date.desc(), Receipt.added_at.desc())
                    .limit(limit)
                )
            ]
            before = connection.execute(
                select(func.coalesce(func.sum(Receipt.total), 0)).where(
                    *confirmed_cad,
                    Receipt.date >= before_start.isoformat(),
                    Receipt.date <= before_end.isoformat(),
                )
            ).scalar_one()
            unchecked = connection.execute(
                select(func.count()).where(Receipt.status.in_(UNCHECKED), *dated)
            ).scalar_one()
            other_currency = connection.execute(
                select(func.count()).where(
                    Receipt.status == "confirmed", Receipt.currency != "CAD", *dated
                )
            ).scalar_one()
            undated = connection.execute(
                select(func.count()).where(Receipt.status == "confirmed", Receipt.date.is_(None))
            ).scalar_one()
        categories.sort(key=lambda c: (-c["total"], c["category"]))
        total = sum(c["total"] for c in categories)
        budget = settings.budgets.get(kind)
        return {
            "settings": settings.to_json(),
            "period": kind,
            "offset": offset,
            "start": first,
            "end": last,
            "today": self._today().isoformat(),
            "total": total,
            "count": sum(c["count"] for c in categories),
            "budget": budget,
            "left": budget - total if budget is not None else None,
            "previous_total": int(before),
            "categories": categories,
            "days": days,
            "receipts": receipts,
            "unchecked": int(unchecked),
            "other_currency": int(other_currency),
            "undated": int(undated),
        }
