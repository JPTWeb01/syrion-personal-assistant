"""The Expenses page's routes (ADR-0066): a session for all, our Origin to change settings."""

from __future__ import annotations

import csv
import io
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from syrion_runtime.api.app import create_app
from syrion_runtime.expenses.service import ExpensesService
from syrion_runtime.settings import Settings
from tests.expenses.conftest import TODAY, receipt

from .authenticator import SoftAuthenticator
from .test_api import BASE, _enroll, _login, _post

PAYDAY = {
    "period": "payday",
    "week_start": 6,
    "schedule": "biweekly",
    "payday": "2026-12-18",
    "pay_days": [15, 31],
    "budgets": {"payday": 150000},
}


@pytest.fixture
def api(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=BASE) as client:
        service: ExpensesService = client.app.state.expenses  # type: ignore[attr-defined]
        service._today = lambda: TODAY
        yield client


@pytest.fixture
def engine(api: TestClient) -> Engine:
    found: Engine = api.app.state.engine  # type: ignore[attr-defined]
    return found


@pytest.fixture
def device(api: TestClient) -> SoftAuthenticator:
    device = SoftAuthenticator()
    _enroll(api, device)
    assert _login(api, device).status_code == 200
    return device


def test_everything_needs_a_session(api: TestClient) -> None:
    for path in ("/api/expenses", "/api/expenses/export"):
        assert api.get(path).status_code == 401
    assert _post(api, "/api/expenses/settings", PAYDAY).status_code == 401


def test_a_report_and_its_settings(
    api: TestClient, device: SoftAuthenticator, engine: Engine
) -> None:
    receipt(engine, "2026-12-20", 2100)
    found = api.get("/api/expenses").json()
    assert (found["period"], found["start"], found["total"]) == ("month", "2026-12-01", 2100)
    assert found["settings"]["schedule"] == "biweekly"
    saved = _post(api, "/api/expenses/settings", PAYDAY)
    assert saved.status_code == 200
    assert saved.json()["budgets"] == {"day": None, "week": None, "payday": 150000, "month": None}
    pay = api.get("/api/expenses").json()
    assert (pay["period"], pay["start"], pay["end"]) == ("payday", "2026-12-18", "2026-12-31")
    assert (pay["budget"], pay["left"]) == (150000, 150000 - 2100)
    earlier = api.get("/api/expenses", params={"period": "week", "offset": -1}).json()
    assert (earlier["start"], earlier["end"]) == ("2026-12-20", "2026-12-26")


def test_settings_need_our_origin_and_must_make_sense(
    api: TestClient, device: SoftAuthenticator
) -> None:
    wrong = api.post(
        "/api/expenses/settings", json=PAYDAY, headers={"origin": "https://evil.example"}
    )
    assert wrong.status_code == 403
    for change, code in (
        ({"payday": None}, "payday_needed"),
        ({"payday": "2026-02-30"}, "bad_payday"),
        ({"schedule": "semimonthly", "pay_days": [20, 10]}, "bad_pay_days"),
    ):
        refused = _post(api, "/api/expenses/settings", {**PAYDAY, **change})
        assert (refused.status_code, refused.json()["error"]) == (400, code)
    for change in ({"budgets": {"payday": 0}}, {"period": "year"}, {"extra": 1}):
        assert _post(api, "/api/expenses/settings", {**PAYDAY, **change}).status_code == 422
    assert api.get("/api/expenses", params={"offset": 2}).status_code == 422
    refused = api.get("/api/expenses", params={"period": "payday"})
    assert (refused.status_code, refused.json()["error"]) == (400, "payday_needed")


def test_the_csv_keeps_spreadsheet_formulas_out(
    api: TestClient, device: SoftAuthenticator, engine: Engine
) -> None:
    receipt(engine, "2026-12-20", 2100, merchant='=HYPERLINK("http://x")')
    receipt(engine, "2026-12-03", 999, merchant="Pho, House")
    answer = api.get("/api/expenses/export")
    assert answer.status_code == 200
    assert answer.headers["content-type"].startswith("text/csv")
    assert "expenses-2026-12-01-to-2026-12-31.csv" in answer.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(answer.content.decode("utf-8-sig"))))
    assert rows == [
        ["Date", "Shop", "Category", "Total (CAD)"],
        ["2026-12-03", "Pho, House", "groceries", "9.99"],
        ["2026-12-20", '\'=HYPERLINK("http://x")', "groceries", "21.00"],
    ]
