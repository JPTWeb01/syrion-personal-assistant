"""Receipts on a paired phone (ADR-0065): a picture in parts, then checking and confirming."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

import pytest
from sqlalchemy import Engine

from syrion_runtime.receipts.service import ReceiptsService
from syrion_runtime.relay_client import crypto
from syrion_runtime.relay_client.receipts import (
    KEEP_SECONDS,
    MAX_PARTS,
    PART_BYTES,
    RemoteReceipts,
)
from tests.receipts.conftest import GOOD, FakeModels, photo

from .conftest import World
from .support import SimPhone

UPLOAD = "ab" * 16


@dataclass
class Setup:
    world: World
    phone: SimPhone
    service: ReceiptsService
    clock: list[float]

    def ask(self, kind: str, **body: Any) -> dict[str, Any]:
        [answer] = self.world.send(self.phone, {"type": kind, "rid": "r", **body})
        assert answer["type"] == "result", answer
        return answer

    def send_picture(self, data: bytes, parts: int, upload: str = UPLOAD) -> list[dict[str, Any]]:
        size = -(-len(data) // parts)
        chunks = [data[i : i + size] for i in range(0, len(data), size)]
        return [
            self.ask(
                "receipts.add", upload=upload, part=n, parts=parts, picture=crypto.b64url(chunk)
            )
            for n, chunk in enumerate(chunks)
        ]


@pytest.fixture
def setup(world: World, engine: Engine) -> Setup:
    service = ReceiptsService(engine, stopped=lambda: False, models=FakeModels())
    clock = [1000.0]
    world.receipts = RemoteReceipts(service, monotonic=lambda: clock[0])
    phone = SimPhone()
    world.pair(phone)
    return Setup(world, phone, service, clock)


def test_a_picture_in_parts_becomes_a_receipt_from_the_phone(setup: Setup) -> None:
    answers = setup.send_picture(photo(), 3)
    assert [a.get("received") for a in answers[:2]] == [0, 1]
    receipt = answers[2]["receipt"]
    assert (receipt["source"], receipt["status"], answers[2]["duplicate"]) == (
        "phone",
        "waiting",
        False,
    )
    again = setup.send_picture(photo(), 1, upload="cd" * 16)
    assert again[0]["duplicate"] is True
    listed = setup.ask("receipts.list")
    assert listed["counts"]["waiting"] == 1
    assert [r["id"] for r in listed["receipts"]] == [receipt["id"]]


def test_the_phone_checks_corrects_and_confirms(setup: Setup) -> None:
    receipt_id = setup.send_picture(photo(), 1)[0]["receipt"]["id"]
    setup.service.read_waiting()
    read = setup.ask("receipts.get", id=receipt_id)
    assert (read["merchant"], read["total"]) == (GOOD["merchant"], 2100)
    assert "picture" not in read
    assert "image" not in read
    saved = setup.ask(
        "receipts.save", id=receipt_id, merchant="Corner Grocer", total=2100, confirm=True
    )
    assert saved["status"] == "confirmed"
    assert setup.ask("receipts.read", id=receipt_id)["status"] == "waiting"


def test_what_the_phone_cant_do_is_refused(setup: Setup) -> None:
    receipt_id = setup.send_picture(photo(), 1)[0]["receipt"]["id"]
    for message in (
        {"type": "receipts.delete", "id": receipt_id},
        {"type": "receipts.get", "id": "0" * 32},
        {"type": "receipts.save", "id": receipt_id, "date": "2026-02-30"},
        {"type": "receipts.save", "id": receipt_id, "total": -5},
        {"type": "receipts.add", "upload": UPLOAD, "part": 0, "parts": 1, "picture": "!!"},
        {"type": "receipts.add", "upload": UPLOAD, "part": 2, "parts": 2, "picture": "AAAA"},
        {
            "type": "receipts.add",
            "upload": UPLOAD,
            "part": 0,
            "parts": MAX_PARTS + 1,
            "picture": "AAAA",
        },
    ):
        [answer] = setup.world.send(setup.phone, {"rid": "r", **message})
        assert answer["ok"] is False, message
    [bad] = setup.world.send(
        setup.phone,
        {
            "rid": "r",
            "type": "receipts.add",
            "upload": UPLOAD,
            "part": 0,
            "parts": 1,
            "picture": crypto.b64url(b"not a picture"),
        },
    )
    assert bad["error"] == "not_a_picture"


def test_parts_left_too_long_are_forgotten(setup: Setup) -> None:
    data = photo()
    half = len(data) // 2
    first = setup.ask(
        "receipts.add", upload=UPLOAD, part=0, parts=2, picture=crypto.b64url(data[:half])
    )
    assert first["received"] == 0
    setup.clock[0] += KEEP_SECONDS + 1
    second = setup.ask(
        "receipts.add", upload=UPLOAD, part=1, parts=2, picture=crypto.b64url(data[half:])
    )
    assert second["received"] == 1  # the first part was dropped, so it waits again


def test_without_receipts_the_phone_is_told_so(world: World) -> None:
    phone = SimPhone()
    world.pair(phone)
    [answer] = world.send(phone, {"type": "receipts.list", "rid": "r"})
    assert answer["error"] == "unavailable"


def test_a_full_part_and_a_full_receipt_fit_one_sealed_message() -> None:
    biggest = {
        "type": "receipts.add",
        "rid": "f" * 32,
        "upload": UPLOAD,
        "part": MAX_PARTS - 1,
        "parts": MAX_PARTS,
        "picture": crypto.b64url(bytes(PART_BYTES)),
    }
    assert len(json.dumps(biggest).encode()) < crypto.MAX_PLAINTEXT
    receipt = {
        "type": "result",
        "rid": "f" * 64,
        "ok": True,
        "merchant": "\u00e9" * 120,
        "items": [{"name": "\u00e9" * 80, "amount": 10**8} for _ in range(40)],
        "note": "\u00e9" * 500,
        "warnings": ["w" * 120] * 6,
    }
    assert len(json.dumps(receipt).encode()) < crypto.MAX_PLAINTEXT
