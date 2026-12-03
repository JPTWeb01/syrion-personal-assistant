"""The brief's deadlines (ADR-0037): dates and names from 02_Areas/Renewals.md, never amounts."""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine

from syrion_runtime.brief.graph import build_graph, run_graph
from syrion_runtime.brief.permission import BriefPermission
from syrion_runtime.brief.sections import (
    MAX_DEADLINES,
    BriefReaders,
    deadline_name,
    deadlines,
    deadlines_section,
)
from syrion_runtime.brief.service import BriefService
from syrion_runtime.search.indexer import VaultReader
from syrion_runtime.sources import Sources
from tests.brief.conftest import write

TODAY = date(2026, 12, 3)

RENEWALS = """# Renewals

One line per deadline.

- 2027-01-14 Hostinger renewal $143.88/yr
- [x] 2026-11-20 Passport photo
- [ ] 2026-12-01 Car registration
1. 2026-12-08 Domain josepaulotimbang.com
* 2026-12-03: Phone plan, card 4111 1111 1111 1111
- 2026-12-31 Gym (PHP 2,500)
- 2027-02-30 Not a real day
- 2028-06-30 Passport
- Groceries, no date
Some text 2026-12-05 not a list line
"""


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Hostinger renewal $143.88/yr", "Hostinger renewal"),
        ("Car insurance 1,240.50 CAD, card 4111 1111 1111 1111", "Car insurance, card"),
        ("Domain ($15)", "Domain"),
        ("**Passport** acct 123456789", "Passport acct"),
        ("Visa \u2014 \u20ac99,00", "Visa"),
        ("Netflix 15.99", "Netflix"),
        ("Gym PHP 2,500", "Gym"),
        ("renew43.88 now", "renew now"),
        ("Account 12-34-56-78", "Account"),
        ("Tax return, USD 300", "Tax return"),
        ("Insurance (\u00a3 40)", "Insurance"),
        ("Car seat 3 kids", "Car seat 3 kids"),  # a short number is not an amount
        ("$99", None),
        ("", None),
        ("Fee\x00\x1b[31m due", "Fee [31m due"),
    ],
)
def test_names_keep_no_amounts_or_long_numbers(text: str, expected: str | None) -> None:
    assert deadline_name(text) == expected


def test_open_lines_due_within_30_days_or_overdue_soonest_first() -> None:
    out = deadlines(RENEWALS, TODAY)
    assert out == {
        "state": "ok",
        "items": [
            {"date": "2026-12-01", "name": "Car registration", "days": -2, "level": "overdue"},
            {"date": "2026-12-03", "name": "Phone plan, card", "days": 0, "level": "soon"},
            {
                "date": "2026-12-08",
                "name": "Domain josepaulotimbang.com",
                "days": 5,
                "level": "soon",
            },
            {"date": "2026-12-31", "name": "Gym", "days": 28, "level": "ahead"},
        ],
        "more": False,
        "later": 2,  # Hostinger (42 days) and the passport; the impossible date is skipped
    }


def test_the_7_and_30_day_edges() -> None:
    text = "\n".join(f"- {(TODAY + timedelta(days=d)).isoformat()} D{d}" for d in (7, 8, 30, 31))
    out = deadlines(text, TODAY)
    assert [(i["name"], i["level"]) for i in out["items"]] == [
        ("D7", "soon"),
        ("D8", "ahead"),
        ("D30", "ahead"),
    ]
    assert out["later"] == 1


def test_the_list_is_capped() -> None:
    text = "\n".join(f"- 2026-12-{d:02d} Item {d}" for d in range(4, 30))
    out = deadlines(text, TODAY)
    assert len(out["items"]) == MAX_DEADLINES
    assert out["more"] is True


def test_reads_the_renewals_note(reader: VaultReader, brief_vault: Path) -> None:
    assert deadlines_section(reader, TODAY) == {"state": "unavailable", "code": "no_note"}
    write(brief_vault / "02_Areas" / "Renewals.md", RENEWALS)
    out = deadlines_section(reader, TODAY)
    assert out["state"] == "ok"
    assert out["items"][0]["name"] == "Car registration"


def test_a_restricted_renewals_note_is_not_read(reader: VaultReader, brief_vault: Path) -> None:
    write(
        brief_vault / "02_Areas" / "Renewals.md",
        "---\nclassification: restricted\n---\n- 2026-12-04 Secret\n",
    )
    assert deadlines_section(reader, TODAY) == {"state": "unavailable", "code": "no_note"}


def test_no_vault(reader: VaultReader, sources: Sources) -> None:
    sources.disable("vault", actor="owner")
    assert deadlines_section(reader, TODAY) == {"state": "unavailable", "code": "no_vault"}


def test_the_graph_gives_the_reader_the_day_it_builds_for() -> None:
    days: list[date] = []

    def read(today: date) -> dict[str, Any]:
        days.append(today)
        return {"state": "ok"}

    off = lambda: {"state": "off"}  # noqa: E731
    graph = build_graph(BriefReaders(off, off, off, read))
    run_graph(graph, {"deadlines": True}, TODAY)
    assert days == [TODAY]


def test_the_service_builds_for_the_local_day(engine: Engine, permission: BriefPermission) -> None:
    days: list[date] = []

    def read(today: date) -> dict[str, Any]:
        days.append(today)
        return {"state": "ok", "items": [], "more": False, "later": 0}

    off = lambda: {"state": "off"}  # noqa: E731
    # 23:30 at UTC-5 is already the next day in UTC: the local day counts.
    late = datetime(2026, 12, 3, 23, 30, tzinfo=timezone(timedelta(hours=-5)))
    permission.enable_at_pc("deadlines")
    service = BriefService(
        engine,
        permission,
        BriefReaders(off, off, off, read),
        stopped=lambda: False,
        clock=lambda: late,
    )
    assert service.get()["deadlines"]["state"] == "ok"
    assert days == [TODAY]
