"""The owner's spending periods (ADR-0066): a day, a week, a pay period or a calendar month.

A period is a run of whole days, ``start`` to ``end`` inclusive. A week starts on the owner's
chosen weekday. A pay period runs from one payday to the day before the next, on one of four
schedules:

  weekly       every 7 days from a payday the owner gives
  biweekly     every 14 days from a payday the owner gives
  semimonthly  two days a month, such as the 15th and the last day
  monthly      one day a month

A day of the month past the month's end means its last day, so 31 is always the last day and 30
is 28 or 29 in February.
"""

from __future__ import annotations

import calendar
import datetime as dt
from dataclasses import dataclass, field

PERIODS = ("day", "week", "payday", "month")
SCHEDULES = ("weekly", "biweekly", "semimonthly", "monthly")
MAX_BUDGET = 100_000_000  # cents: one million dollars
MAX_BACK = 520  # periods back from the current one: ten years of weeks
MAX_AHEAD = 1


class PeriodError(ValueError):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Settings:
    period: str = "month"  # the one Expenses opens on
    week_start: int = 0  # 0 Monday … 6 Sunday
    schedule: str = "biweekly"
    payday: dt.date | None = None  # any one payday, for weekly and biweekly (until then, a pay
    # period can't be shown: ``payday_needed``)
    pay_days: tuple[int, int] = (15, 31)  # semimonthly; monthly uses the first
    budgets: dict[str, int | None] = field(default_factory=dict)  # cents per period kind

    def check(self) -> Settings:
        if self.period not in PERIODS:
            raise PeriodError("bad_period")
        if not 0 <= self.week_start <= 6:
            raise PeriodError("bad_week_start")
        if self.schedule not in SCHEDULES:
            raise PeriodError("bad_schedule")
        first, second = self.pay_days
        if not 1 <= first <= 31 or not 1 <= second <= 31:
            raise PeriodError("bad_pay_days")
        if self.schedule == "semimonthly" and not (first <= 27 and first < second):
            raise PeriodError("bad_pay_days")
        if self.period == "payday" and self.schedule in ("weekly", "biweekly") and not self.payday:
            raise PeriodError("payday_needed")
        for kind, cents in self.budgets.items():
            if kind not in PERIODS or (cents is not None and not 0 < cents <= MAX_BUDGET):
                raise PeriodError("bad_budget")
        return self

    def to_json(self) -> dict[str, object]:
        return {
            "period": self.period,
            "week_start": self.week_start,
            "schedule": self.schedule,
            "payday": self.payday.isoformat() if self.payday else None,
            "pay_days": list(self.pay_days),
            "budgets": {kind: self.budgets.get(kind) for kind in PERIODS},
        }

    @classmethod
    def from_json(cls, raw: object) -> Settings:
        """Settings as stored; anything unreadable falls back to the defaults."""
        if not isinstance(raw, dict):
            return cls()
        try:
            payday = raw.get("payday")
            days = raw.get("pay_days") or [15, 31]
            budgets = raw.get("budgets") or {}
            return cls(
                period=str(raw.get("period", "month")),
                week_start=int(raw.get("week_start", 0)),
                schedule=str(raw.get("schedule", "biweekly")),
                payday=dt.date.fromisoformat(payday) if isinstance(payday, str) else None,
                pay_days=(int(days[0]), int(days[1])),
                budgets={
                    str(kind): (int(cents) if cents is not None else None)
                    for kind, cents in dict(budgets).items()
                },
            ).check()
        except (PeriodError, ValueError, TypeError, IndexError, KeyError):
            return cls()


def _on(year: int, month: int, day: int) -> dt.date:
    """That day of the month, or the month's last day when it has fewer days."""
    return dt.date(year, month, min(day, calendar.monthrange(year, month)[1]))


def _month(year: int, month: int, step: int) -> tuple[int, int]:
    index = year * 12 + (month - 1) + step
    return index // 12, index % 12 + 1


def _paydays_around(day: dt.date, settings: Settings) -> list[dt.date]:
    """Paydays from the month before ``day`` to the month after, in order."""
    found: set[dt.date] = set()
    for step in (-1, 0, 1):
        year, month = _month(day.year, day.month, step)
        if settings.schedule == "monthly":
            found.add(_on(year, month, settings.pay_days[0]))
        else:
            found.update(_on(year, month, d) for d in settings.pay_days)
    return sorted(found)


def bounds(kind: str, day: dt.date, settings: Settings) -> tuple[dt.date, dt.date]:
    """The period of this kind that holds ``day``: its first and last day."""
    if kind == "day":
        return day, day
    if kind == "week":
        start = day - dt.timedelta(days=(day.weekday() - settings.week_start) % 7)
        return start, start + dt.timedelta(days=6)
    if kind == "month":
        return day.replace(day=1), _on(day.year, day.month, 31)
    if kind != "payday":
        raise PeriodError("bad_period")
    if settings.schedule in ("weekly", "biweekly"):
        if settings.payday is None:
            raise PeriodError("payday_needed")
        length = 7 if settings.schedule == "weekly" else 14
        start = settings.payday + dt.timedelta(
            days=((day - settings.payday).days // length) * length
        )
        return start, start + dt.timedelta(days=length - 1)
    paydays = _paydays_around(day, settings)
    start = max(p for p in paydays if p <= day)
    following = min(p for p in paydays if p > day)
    return start, following - dt.timedelta(days=1)


def period(kind: str, today: dt.date, offset: int, settings: Settings) -> tuple[dt.date, dt.date]:
    """The period ``offset`` steps from the one holding today (-1 is the one before)."""
    if not -MAX_BACK <= offset <= MAX_AHEAD:
        raise PeriodError("bad_offset")
    start, end = bounds(kind, today, settings)
    for _ in range(-offset):
        start, end = bounds(kind, start - dt.timedelta(days=1), settings)
    for _ in range(offset):
        start, end = bounds(kind, end + dt.timedelta(days=1), settings)
    return start, end
