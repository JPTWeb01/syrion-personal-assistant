"""The Receipts agent end to end with fake local models (ADR-0065)."""

from __future__ import annotations

import asyncio
import dataclasses
import json

import pytest
from sqlalchemy import Engine, select

from syrion_runtime.llm import LLMError
from syrion_runtime.receipts import read as r
from syrion_runtime.receipts.service import ReceiptsError
from syrion_runtime.receipts.store import MAX_TRIES
from syrion_runtime.storage.models import AuditEvent

from .conftest import GOOD, Clock, FakeModels, MakeService, photo


def _events(engine: Engine, kind: str) -> list[dict[str, object]]:
    with engine.connect() as c:
        rows = c.execute(select(AuditEvent.data).where(AuditEvent.type == kind)).all()
    return [json.loads(row.data) if isinstance(row.data, str) else row.data for row in rows]


def test_an_upload_waits_then_is_read_and_checked(
    make_service: MakeService, models: FakeModels, engine: Engine
) -> None:
    service = make_service()
    stored, duplicate = service.add(photo(), source="pc", actor="owner")
    assert (stored.status, duplicate, stored.source) == ("waiting", False, "pc")
    assert service.store.image(stored.id) is not None
    assert _events(engine, "receipts.added") == [{"id": stored.id, "source": "pc"}]
    assert service.read_waiting() == (1, None)
    read = service.get(stored.id)
    assert (read.status, read.read_by, read.fields.merchant, read.fields.total) == (
        "read",
        "gemma3:4b",
        "Corner Grocer",
        2100,
    )
    assert read.warnings == ()
    assert models.requests[0].messages[-1].images[0][:2] == b"\xff\xd8"
    assert service.status()["counts"]["read"] == 1


def test_the_same_picture_twice_is_one_receipt(make_service: MakeService, engine: Engine) -> None:
    service = make_service()
    first, _ = service.add(photo(), source="pc", actor="owner")
    again, duplicate = service.add(photo(), source="phone", actor="relay:d1")
    assert (again.id, duplicate) == (first.id, True)
    assert len(_events(engine, "receipts.added")) == 1


def test_a_bad_picture_is_refused(make_service: MakeService) -> None:
    with pytest.raises(ReceiptsError) as refused:
        make_service().add(b"not a picture", source="pc", actor="owner")
    assert refused.value.code == "not_a_picture"


def test_without_a_vision_model_receipts_wait_and_say_why(
    make_service: MakeService, models: FakeModels
) -> None:
    service = make_service()
    service.add(photo(), source="pc", actor="owner")
    models.installed_names = {"qwen3:8b"}
    done, code = service.read_waiting()
    assert done == 0
    assert code is not None
    reading = service.status()["reading"]
    assert reading is not None
    assert reading["code"] == code
    assert service.status()["counts"]["waiting"] == 1


def test_nothing_is_read_while_stopped_or_without_models(
    make_service: MakeService, stopped: list[bool]
) -> None:
    service = make_service()
    service.add(photo(), source="pc", actor="owner")
    stopped[0] = True
    assert service.read_waiting() == (0, "stopped")
    stopped[0] = False
    assert make_service(with_models=False).read_waiting() == (0, "no_model")


def test_a_busy_model_leaves_the_receipt_waiting(
    make_service: MakeService, models: FakeModels
) -> None:
    service = make_service()
    stored, _ = service.add(photo(), source="pc", actor="owner")
    models.answers = [LLMError("model_unavailable", "busy")]
    done, _ = service.read_waiting()
    assert done == 0
    assert service.get(stored.id).status == "waiting"


def test_a_bad_answer_is_tried_three_times_then_failed(
    make_service: MakeService, models: FakeModels
) -> None:
    service = make_service()
    stored, _ = service.add(photo(), source="pc", actor="owner")
    for attempt in range(MAX_TRIES):
        models.answers = ["no json here"]
        service.read_waiting()
        expected = "failed" if attempt == MAX_TRIES - 1 else "waiting"
        assert service.get(stored.id).status == expected
    assert not service.store.has_waiting()
    again = service.read_again(stored.id)
    assert (again.status, again.tries) == ("waiting", 0)


def test_the_owner_corrects_and_confirms(
    make_service: MakeService, clock: Clock, engine: Engine
) -> None:
    service = make_service()
    stored, _ = service.add(photo(), source="phone", actor="relay:d1")
    service.read_waiting()
    fields = dataclasses.replace(
        r.parse_answer(json.dumps(GOOD)), total=2500, note="Team\u202e lunch\nsnacks"
    )
    saved = service.save(stored.id, fields, confirm=False, actor="owner")
    assert saved.status == "read"
    assert any("not the total of $25.00" in w for w in saved.warnings)
    assert saved.fields.note == "Team lunch snacks"
    assert service.status()["month_total"] == {"count": 0, "total": 0}
    fixed = dataclasses.replace(fields, total=2100)
    clock.now += 60
    confirmed = service.save(stored.id, fixed, confirm=True, actor="owner")
    assert (confirmed.status, confirmed.warnings, confirmed.confirmed_at) == (
        "confirmed",
        (),
        clock.now,
    )
    assert service.status()["month"] == "2026-12"
    assert service.status()["month_total"] == {"count": 1, "total": 2100}
    service.save(stored.id, fixed, confirm=True, actor="owner")
    assert len(_events(engine, "receipts.confirmed")) == 1


def test_a_confirmed_receipt_is_never_overwritten_by_a_late_read(
    make_service: MakeService, models: FakeModels
) -> None:
    service = make_service()
    stored, _ = service.add(photo(), source="pc", actor="owner")
    mine = dataclasses.replace(r.parse_answer(json.dumps(GOOD)), merchant="Mine")
    service.save(stored.id, mine, confirm=True, actor="owner")
    assert service.store.set_read(stored.id, r.parse_answer(json.dumps(GOOD)), [], "m", 1) is False
    assert service.get(stored.id).fields.merchant == "Mine"


def test_delete_and_unknown_receipts(make_service: MakeService, engine: Engine) -> None:
    service = make_service()
    stored, _ = service.add(photo(), source="pc", actor="owner")
    service.delete(stored.id, actor="owner")
    assert _events(engine, "receipts.deleted") == [{"id": stored.id}]
    for action in (
        lambda: service.get(stored.id),
        lambda: service.read_again(stored.id),
        lambda: service.delete(stored.id, actor="owner"),
    ):
        with pytest.raises(ReceiptsError) as missing:
            action()
        assert missing.value.code == "not_found"


def test_the_reader_reads_soon_after_an_upload(make_service: MakeService) -> None:
    service = make_service()
    stored, _ = service.add(photo(), source="pc", actor="owner")

    async def once() -> None:
        task = asyncio.create_task(service.run())
        for _ in range(200):
            await asyncio.sleep(0.01)
            if service.get(stored.id).status == "read":
                break
        task.cancel()

    asyncio.run(once())
    assert service.get(stored.id).status == "read"
