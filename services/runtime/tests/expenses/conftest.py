"""Receipts put straight into the database for the Expenses tests (ADR-0066)."""

from __future__ import annotations

import datetime as dt
import uuid

from sqlalchemy import Engine, insert

from syrion_runtime.storage.models import Receipt
from tests.tools.conftest import base, data_dir, engine

__all__ = ["base", "data_dir", "engine", "receipt"]

TODAY = dt.date(2026, 12, 27)  # a Sunday


def receipt(
    engine: Engine,
    date: str | None,
    total: int | None,
    *,
    status: str = "confirmed",
    currency: str = "CAD",
    category: str | None = "groceries",
    merchant: str = "Corner Grocer",
) -> str:
    receipt_id = uuid.uuid4().hex
    with engine.begin() as connection:
        connection.execute(
            insert(Receipt).values(
                id=receipt_id,
                added_at=1,
                updated_at=1,
                source="pc",
                image=b"jpeg",
                image_sha256=receipt_id * 2,
                width=600,
                height=900,
                status=status,
                merchant=merchant,
                date=date,
                currency=currency,
                total=total,
                category=category,
                items="[]",
                warnings="[]",
            )
        )
    return receipt_id
