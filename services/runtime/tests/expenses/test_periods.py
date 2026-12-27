"""The owner's spending periods (ADR-0066): days, weeks, pay periods and months."""

from __future__ import annotations

import datetime as dt

import pytest

from syrion_runtime.expenses.periods import PeriodError, Settings, bounds, period

D = dt.date


def test_a_day_and_a_month() -> None:
    settings = Settings()
    assert bounds("day", D(2026, 12, 27), settings) == (D(2026, 12, 27), D(2026, 12, 27))
    assert bounds("month", D(2028, 2, 10), settings) == (D(2028, 2, 1), D(2028, 2, 29))


@pytest.mark.parametrize(
    ("week_start", "start"),
    [(0, D(2026, 12, 21)), (6, D(2026, 12, 27)), (4, D(2026, 12, 25))],
)
def test_a_week_starts_on_the_owners_day(week_start: int, start: dt.date) -> None:
    found = bounds("week", D(2026, 12, 27), Settings(week_start=week_start))
    assert found == (start, start + dt.timedelta(days=6))


def test_every_two_weeks_from_a_payday_either_side_of_it() -> None:
    settings = Settings(period="payday", schedule="biweekly", payday=D(2026, 12, 18))
    assert bounds("payday", D(2026, 12, 27), settings) == (D(2026, 12, 18), D(2026, 12, 31))
    assert bounds("payday", D(2026, 12, 17), settings) == (D(2026, 12, 4), D(2026, 12, 17))
    assert bounds("payday", D(2027, 1, 1), settings) == (D(2027, 1, 1), D(2027, 1, 14))


def test_every_week_from_a_payday() -> None:
    settings = Settings(schedule="weekly", payday=D(2026, 12, 25))
    assert bounds("payday", D(2026, 12, 27), settings) == (D(2026, 12, 25), D(2026, 12, 31))


def test_twice_a_month_on_the_15th_and_the_last_day() -> None:
    settings = Settings(schedule="semimonthly", pay_days=(15, 31))
    assert bounds("payday", D(2026, 12, 27), settings) == (D(2026, 12, 15), D(2026, 12, 30))
    assert bounds("payday", D(2026, 12, 31), settings) == (D(2026, 12, 31), D(2027, 1, 14))
    assert bounds("payday", D(2027, 1, 3), settings) == (D(2026, 12, 31), D(2027, 1, 14))
    assert bounds("payday", D(2027, 2, 20), settings) == (D(2027, 2, 15), D(2027, 2, 27))


def test_once_a_month_on_a_day_february_lacks() -> None:
    settings = Settings(schedule="monthly", pay_days=(30, 31))
    assert bounds("payday", D(2027, 2, 28), settings) == (D(2027, 2, 28), D(2027, 3, 29))
    assert bounds("payday", D(2027, 2, 27), settings) == (D(2027, 1, 30), D(2027, 2, 27))


def test_periods_before_and_after_today() -> None:
    settings = Settings(schedule="semimonthly", pay_days=(1, 15))
    today = D(2026, 12, 27)
    assert period("month", today, -12, settings) == (D(2025, 12, 1), D(2025, 12, 31))
    assert period("payday", today, -1, settings) == (D(2026, 12, 1), D(2026, 12, 14))
    assert period("payday", today, 1, settings) == (D(2027, 1, 1), D(2027, 1, 14))
    with pytest.raises(PeriodError) as no_payday:
        period("payday", today, 0, Settings())
    assert no_payday.value.code == "payday_needed"
    with pytest.raises(PeriodError):
        period("day", today, 2, settings)
    with pytest.raises(PeriodError):
        period("day", today, -521, settings)


@pytest.mark.parametrize(
    ("settings", "code"),
    [
        (Settings(period="year"), "bad_period"),
        (Settings(week_start=7), "bad_week_start"),
        (Settings(schedule="daily"), "bad_schedule"),
        (Settings(schedule="semimonthly", pay_days=(15, 15)), "bad_pay_days"),
        (Settings(schedule="semimonthly", pay_days=(28, 31)), "bad_pay_days"),
        (Settings(schedule="monthly", pay_days=(0, 31)), "bad_pay_days"),
        (Settings(period="payday", schedule="weekly"), "payday_needed"),
        (Settings(schedule="monthly", budgets={"month": 0}), "bad_budget"),
        (Settings(schedule="monthly", budgets={"year": 100}), "bad_budget"),
    ],
)
def test_settings_that_make_no_sense_are_refused(settings: Settings, code: str) -> None:
    with pytest.raises(PeriodError) as refused:
        settings.check()
    assert refused.value.code == code


def test_stored_settings_round_trip_and_bad_ones_fall_back() -> None:
    settings = Settings(
        period="payday",
        week_start=6,
        schedule="biweekly",
        payday=D(2026, 12, 18),
        budgets={"payday": 150000},
    )
    assert Settings.from_json(settings.to_json()) == Settings(
        period="payday",
        week_start=6,
        schedule="biweekly",
        payday=D(2026, 12, 18),
        budgets={"day": None, "week": None, "payday": 150000, "month": None},
    )
    assert Settings.from_json({"period": "payday", "schedule": "biweekly"}) == Settings()
    assert Settings.from_json(["nonsense"]) == Settings()
