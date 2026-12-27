"""The stored receipts (ADR-0065): each cleaned picture, what was read and what the owner confirmed.

A receipt is ``waiting`` until the local model reads it, then ``read`` (for the owner to check),
or ``failed`` when the model couldn't read it ``MAX_TRIES`` times (the owner fills it in by hand),
and ``confirmed`` once the owner says the fields are right. Amounts are whole cents.
"""

from __future__ import annotations

import json
import secrets
from dataclasses import dataclass
from typing import Any

from sqlalchemy import Engine, delete, func, insert, select, update
from sqlalchemy.exc import IntegrityError

from syrion_runtime.receipts.image import Cleaned
from syrion_runtime.receipts.read import AMOUNTS, Fields, Item
from syrion_runtime.storage.models import RECEIPT_STATUSES, Receipt

MAX_TRIES = 3
LIST_LIMIT = 200

_COLUMNS = (
    Receipt.id,
    Receipt.added_at,
    Receipt.updated_at,
    Receipt.source,
    Receipt.width,
    Receipt.height,
    Receipt.status,
    Receipt.merchant,
    Receipt.date,
    Receipt.currency,
    Receipt.subtotal,
    Receipt.gst,
    Receipt.pst,
    Receipt.hst,
    Receipt.tip,
    Receipt.total,
    Receipt.payment,
    Receipt.category,
    Receipt.items,
    Receipt.note,
    Receipt.warnings,
    Receipt.read_by,
    Receipt.tries,
    Receipt.confirmed_at,
)


@dataclass(frozen=True, slots=True)
class Stored:
    id: str
    added_at: int
    updated_at: int
    source: str
    width: int
    height: int
    status: str
    fields: Fields
    warnings: tuple[str, ...]
    read_by: str | None
    tries: int
    confirmed_at: int | None

    def brief(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "added_at": self.added_at,
            "source": self.source,
            "status": self.status,
            "merchant": self.fields.merchant,
            "date": self.fields.date,
            "currency": self.fields.currency,
            "total": self.fields.total,
            "category": self.fields.category,
            "warnings": len(self.warnings),
        }

    def full(self) -> dict[str, Any]:
        f = self.fields
        return {
            "id": self.id,
            "added_at": self.added_at,
            "updated_at": self.updated_at,
            "source": self.source,
            "width": self.width,
            "height": self.height,
            "status": self.status,
            "merchant": f.merchant,
            "date": f.date,
            "currency": f.currency,
            **f.amounts(),
            "payment": f.payment,
            "category": f.category,
            "items": [{"name": i.name, "amount": i.amount} for i in f.items],
            "note": f.note,
            "warnings": list(self.warnings),
            "read_by": self.read_by,
            "confirmed_at": self.confirmed_at,
        }


def _loads(value: str | None) -> Any:
    try:
        return json.loads(value) if value else []
    except ValueError:
        return []


def _stored(row: Any) -> Stored:
    items = [
        Item(str(i.get("name", "")), i.get("amount") if isinstance(i.get("amount"), int) else None)
        for i in _loads(row.items)
        if isinstance(i, dict)
    ]
    fields = Fields(
        merchant=row.merchant,
        date=row.date,
        currency=row.currency,
        subtotal=row.subtotal,
        gst=row.gst,
        pst=row.pst,
        hst=row.hst,
        tip=row.tip,
        total=row.total,
        payment=row.payment,
        category=row.category,
        items=tuple(items),
        note=row.note,
    )
    warnings = tuple(str(w) for w in _loads(row.warnings) if isinstance(w, str))
    return Stored(
        id=row.id,
        added_at=row.added_at,
        updated_at=row.updated_at,
        source=row.source,
        width=row.width,
        height=row.height,
        status=row.status,
        fields=fields,
        warnings=warnings,
        read_by=row.read_by,
        tries=row.tries,
        confirmed_at=row.confirmed_at,
    )


def _values(fields: Fields, warnings: list[str]) -> dict[str, Any]:
    return {
        "merchant": fields.merchant,
        "date": fields.date,
        "currency": fields.currency,
        **{name: getattr(fields, name) for name in AMOUNTS},
        "payment": fields.payment,
        "category": fields.category,
        "items": json.dumps([{"name": i.name, "amount": i.amount} for i in fields.items]),
        "note": fields.note,
        "warnings": json.dumps(warnings),
    }


class ReceiptStore:
    def __init__(self, engine: Engine) -> None:
        self._engine = engine

    def add(self, picture: Cleaned, source: str, now: int) -> tuple[Stored, bool]:
        """Store a new receipt waiting to be read. The same picture again returns the receipt
        already stored, and True."""
        receipt_id = secrets.token_hex(16)
        try:
            with self._engine.begin() as connection:
                connection.execute(
                    insert(Receipt).values(
                        id=receipt_id,
                        added_at=now,
                        updated_at=now,
                        source=source,
                        image=picture.jpeg,
                        image_sha256=picture.sha256,
                        width=picture.width,
                        height=picture.height,
                        status="waiting",
                    )
                )
        except IntegrityError:
            with self._engine.connect() as connection:
                existing = connection.execute(
                    select(*_COLUMNS).where(Receipt.image_sha256 == picture.sha256)
                ).first()
            if existing is None:
                raise
            return _stored(existing), True
        stored = self.get(receipt_id)
        assert stored is not None  # noqa: S101 - just inserted
        return stored, False

    def get(self, receipt_id: str) -> Stored | None:
        with self._engine.connect() as connection:
            row = connection.execute(select(*_COLUMNS).where(Receipt.id == receipt_id)).first()
        return _stored(row) if row is not None else None

    def image(self, receipt_id: str) -> bytes | None:
        with self._engine.connect() as connection:
            value = connection.execute(
                select(Receipt.image).where(Receipt.id == receipt_id)
            ).scalar()
        return bytes(value) if value is not None else None

    def listing(self, status: str | None = None, limit: int = LIST_LIMIT) -> list[Stored]:
        query = select(*_COLUMNS).order_by(Receipt.added_at.desc(), Receipt.id).limit(limit)
        if status is not None:
            query = query.where(Receipt.status == status)
        with self._engine.connect() as connection:
            return [_stored(row) for row in connection.execute(query)]

    def waiting(self, limit: int) -> list[tuple[str, bytes]]:
        with self._engine.connect() as connection:
            rows = connection.execute(
                select(Receipt.id, Receipt.image)
                .where(Receipt.status == "waiting")
                .order_by(Receipt.added_at, Receipt.id)
                .limit(limit)
            ).all()
        return [(row.id, bytes(row.image)) for row in rows]

    def has_waiting(self) -> bool:
        with self._engine.connect() as connection:
            return (
                connection.execute(
                    select(Receipt.id).where(Receipt.status == "waiting").limit(1)
                ).first()
                is not None
            )

    def set_read(
        self, receipt_id: str, fields: Fields, warnings: list[str], model: str, now: int
    ) -> bool:
        """What the model read, unless the owner changed the receipt meanwhile."""
        with self._engine.begin() as connection:
            done = connection.execute(
                update(Receipt)
                .where(Receipt.id == receipt_id, Receipt.status == "waiting")
                .values(
                    **_values(fields, warnings),
                    status="read",
                    read_by=model,
                    tries=Receipt.tries + 1,
                    updated_at=now,
                )
            ).rowcount
        return bool(done)

    def failed_read(self, receipt_id: str, now: int) -> None:
        """One more failed try; after ``MAX_TRIES`` the owner fills it in by hand."""
        with self._engine.begin() as connection:
            connection.execute(
                update(Receipt)
                .where(Receipt.id == receipt_id, Receipt.status == "waiting")
                .values(tries=Receipt.tries + 1, updated_at=now)
            )
            connection.execute(
                update(Receipt)
                .where(
                    Receipt.id == receipt_id,
                    Receipt.status == "waiting",
                    Receipt.tries >= MAX_TRIES,
                )
                .values(status="failed")
            )

    def save(
        self, receipt_id: str, fields: Fields, warnings: list[str], *, confirm: bool, now: int
    ) -> Stored | None:
        """The owner's corrections; ``confirm`` marks the receipt confirmed. Saving a receipt
        still waiting for the model keeps the owner's fields: the model won't overwrite them."""
        values = {**_values(fields, warnings), "updated_at": now}
        with self._engine.begin() as connection:
            row = connection.execute(select(Receipt.status).where(Receipt.id == receipt_id)).first()
            if row is None:
                return None
            if confirm:
                values["status"] = "confirmed"
                if row.status != "confirmed":
                    values["confirmed_at"] = now
            elif row.status in ("waiting", "failed"):
                values["status"] = "read"
            connection.execute(update(Receipt).where(Receipt.id == receipt_id).values(**values))
        return self.get(receipt_id)

    def read_again(self, receipt_id: str, now: int) -> Stored | None:
        with self._engine.begin() as connection:
            connection.execute(
                update(Receipt)
                .where(Receipt.id == receipt_id)
                .values(status="waiting", tries=0, confirmed_at=None, updated_at=now)
            )
        return self.get(receipt_id)

    def delete(self, receipt_id: str) -> bool:
        with self._engine.begin() as connection:
            gone = connection.execute(delete(Receipt).where(Receipt.id == receipt_id)).rowcount
        return bool(gone)

    def counts(self) -> dict[str, int]:
        counts = dict.fromkeys(RECEIPT_STATUSES, 0)
        with self._engine.connect() as connection:
            for status, count in connection.execute(
                select(Receipt.status, func.count()).group_by(Receipt.status)
            ):
                counts[status] = int(count)
        return counts

    def month(self, month: str) -> dict[str, int]:
        """Confirmed CAD receipts dated in this month (YYYY-MM): how many and their total."""
        with self._engine.connect() as connection:
            row = connection.execute(
                select(func.count(), func.coalesce(func.sum(Receipt.total), 0)).where(
                    Receipt.status == "confirmed",
                    Receipt.currency == "CAD",
                    Receipt.date.like(f"{month}-%"),
                )
            ).one()
        return {"count": int(row[0]), "total": int(row[1])}
