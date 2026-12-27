"""What was spent in a period, from confirmed receipts only (ADR-0066)."""

from __future__ import annotations

import datetime as dt
import json

from sqlalchemy import Engine, select

from syrion_runtime.expenses.periods import Settings
from syrion_runtime.expenses.service import ExpensesService
from syrion_runtime.storage.models import AuditEvent

from .conftest import TODAY, receipt


def _service(engine: Engine) -> ExpensesService:
    return ExpensesService(engine, clock=lambda: 1_800_000_000, today=lambda: TODAY)


def test_only_confirmed_dated_cad_receipts_count(engine: Engine) -> None:
    receipt(engine, "2026-12-20", 2100)
    receipt(engine, "2026-12-27", 4550, category="dining", merchant="Pho House")
    receipt(engine, "2026-12-03", 999, category=None)
    receipt(engine, "2026-12-21", 5000, status="read")
    receipt(engine, "2026-12-22", 7000, currency="USD")
    receipt(engine, None, 300)
    receipt(engine, "2026-11-30", 1234)
    found = _service(engine).report("month")
    assert (found["start"], found["end"], found["today"]) == (
        "2026-12-01",
        "2026-12-31",
        "2026-12-27",
    )
    assert (found["total"], found["count"]) == (2100 + 4550 + 999, 3)
    assert found["categories"] == [
        {"category": "dining", "total": 4550, "count": 1},
        {"category": "groceries", "total": 2100, "count": 1},
        {"category": "uncategorised", "total": 999, "count": 1},
    ]
    assert found["days"] == [
        {"date": "2026-12-03", "total": 999},
        {"date": "2026-12-20", "total": 2100},
        {"date": "2026-12-27", "total": 4550},
    ]
    assert [r["merchant"] for r in found["receipts"]][:1] == ["Pho House"]
    assert (found["unchecked"], found["other_currency"], found["undated"]) == (1, 1, 1)
    assert found["previous_total"] == 1234
    assert (found["budget"], found["left"]) == (None, None)


def test_the_default_period_its_budget_and_an_earlier_one(engine: Engine) -> None:
    service = _service(engine)
    service.save_settings(
        Settings(period="week", week_start=0, budgets={"week": 5000}), actor="owner"
    )
    receipt(engine, "2026-12-21", 6000)
    receipt(engine, "2026-12-14", 1000)
    found = service.report()
    assert (found["period"], found["start"], found["end"]) == ("week", "2026-12-21", "2026-12-27")
    assert (found["total"], found["budget"], found["left"]) == (6000, 5000, -1000)
    earlier = service.report(None, -1)
    assert (earlier["start"], earlier["total"], earlier["left"]) == ("2026-12-14", 1000, 4000)


def test_settings_are_kept_and_the_change_is_audited_without_amounts(engine: Engine) -> None:
    service = _service(engine)
    assert service.settings() == Settings()
    wanted = Settings(
        period="payday", schedule="biweekly", payday=dt.date(2026, 12, 18), budgets={"payday": 9}
    )
    service.save_settings(wanted, actor="owner")
    assert service.settings().payday == dt.date(2026, 12, 18)
    assert service.report()["start"] == "2026-12-18"
    with engine.connect() as connection:
        events = connection.execute(
            select(AuditEvent.type, AuditEvent.data).where(
                AuditEvent.type == "expenses.settings_changed"
            )
        ).all()
    assert len(events) == 1
    assert json.loads(events[0].data) == {"period": "payday", "schedule": "biweekly"}
