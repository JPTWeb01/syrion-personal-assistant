"""The Mail agent's check, end to end against a fake Gmail (ADR-0064)."""

from __future__ import annotations

import asyncio
import json

import pytest
from sqlalchemy import Engine, select

from syrion_runtime.credentials import MemorySecretStore
from syrion_runtime.llm import LLMError
from syrion_runtime.mail.service import CHECK_NOW_EVERY, MailServiceError
from syrion_runtime.mail.store import HISTORY_KEY
from syrion_runtime.storage.models import AuditEvent
from tests.mail.conftest import (
    NOW,
    PHISH_RAW,
    Clock,
    FakeGoogle,
    FakeModels,
    MakeService,
    Switches,
    raw_message,
)

PHISH = PHISH_RAW


def _events(engine: Engine, kind: str) -> list[dict[str, object]]:
    with engine.connect() as c:
        rows = c.execute(select(AuditEvent.data).where(AuditEvent.type == kind)).all()
    return [json.loads(r.data) if isinstance(r.data, str) else r.data for r in rows]


def test_the_first_check_reads_recent_mail_sorts_and_summarises(
    make_service: MakeService, fake: FakeGoogle, switches: Switches, engine: Engine
) -> None:
    fake.add(raw_message("a1"))
    fake.add(PHISH)
    service = make_service()
    result = service.check()
    assert result["ok"] is True
    assert (result["new"], result["suspicious"], result["summarised"]) == (2, 1, 2)
    assert service.store.meta(HISTORY_KEY) == "1000"
    phish = service.store.get("c3")
    assert phish is not None
    assert phish.verdict == "suspicious"
    friendly = service.store.get("a1")
    assert friendly is not None
    assert (friendly.category, friendly.summary) == ("reply", "Ana asks about lunch.")
    assert switches.new == 2  # once for the new mail, once for the summaries
    assert len(_events(engine, "mail.checked")) == 1


def test_later_checks_read_only_what_was_added(make_service: MakeService, fake: FakeGoogle) -> None:
    fake.add(raw_message("a1"))
    service = make_service()
    service.check()
    fake.added = []
    fake.add(raw_message("b2"))
    fake.history_id = "1001"
    result = service.check()
    assert result["new"] == 1
    assert service.store.meta(HISTORY_KEY) == "1001"
    assert "GET /gmail/v1/users/me/history" in fake.calls


def test_an_expired_history_reads_recent_mail_again(
    make_service: MakeService, fake: FakeGoogle
) -> None:
    fake.add(raw_message("a1"))
    service = make_service()
    service.check()
    fake.history_gone = True
    fake.add(raw_message("b2"))
    result = service.check()
    assert result["ok"] is True
    assert result["new"] == 1


def test_nothing_is_read_while_stopped_off_or_not_connected(
    make_service: MakeService, fake: FakeGoogle, switches: Switches, secrets: MemorySecretStore
) -> None:
    fake.add(raw_message("a1"))
    service = make_service()
    switches.stopped = True
    assert service.check()["code"] == "stopped"
    switches.stopped, switches.source = False, False
    assert service.check()["code"] == "source_off"
    assert fake.calls == []
    switches.source = True
    secrets.remove("mail-google")
    assert make_service().check()["code"] == "not_connected"


def test_a_different_account_is_refused(make_service: MakeService, fake: FakeGoogle) -> None:
    fake.address = "personal@gmail.com"
    fake.add(raw_message("a1"))
    service = make_service()
    assert service.check()["code"] == "address_changed"
    assert service.store.get("a1") is None


def test_google_ending_the_sign_in_is_recorded(
    make_service: MakeService, fake: FakeGoogle, engine: Engine
) -> None:
    fake.token_status, fake.token_error = 400, "invalid_grant"
    service = make_service()
    result = service.check()
    assert result["code"] == "signed_out"
    assert service.status()["last_check"]["code"] == "signed_out"
    service.check()
    assert len(_events(engine, "mail.checked")) == 1  # the same failure isn't audited again


def test_check_now_waits_a_minute(make_service: MakeService, clock: Clock) -> None:
    service = make_service()
    service.check_now()
    clock.now += CHECK_NOW_EVERY - 1
    with pytest.raises(MailServiceError) as refused:
        service.check_now()
    assert refused.value.code == "too_soon"
    clock.now += 1
    service.check_now()


def test_a_busy_or_missing_model_leaves_mail_unsummarised(
    make_service: MakeService, fake: FakeGoogle, models: FakeModels
) -> None:
    fake.add(raw_message("a1"))
    models.answers = [LLMError("insufficient_resources", "busy")]
    service = make_service()
    result = service.check()
    assert (result["summarised"], result["summary_code"]) == (0, "insufficient_resources")
    assert service.store.get("a1") is not None
    assert service.summarise_waiting() == (1, None)
    assert make_service(with_models=False).summarise_waiting() == (0, "no_model")


def test_a_bad_answer_is_tried_three_times_then_left(
    make_service: MakeService, fake: FakeGoogle, models: FakeModels
) -> None:
    fake.add(raw_message("a1"))
    models.answers = ["nope"] * 3
    service = make_service(with_models=True)
    service.check()
    service.summarise_waiting()
    service.summarise_waiting()
    assert service.summarise_waiting() == (0, None)
    message = service.store.get("a1")
    assert message is not None
    assert message.summary is None


def test_the_model_raises_a_verdict_but_never_lowers_one(
    make_service: MakeService, fake: FakeGoogle, models: FakeModels
) -> None:
    fake.add(raw_message("a1"))
    models.answers = [
        json.dumps({"category": "other", "summary": "A prize.", "concern": "asks for a gift card"})
    ]
    service = make_service()
    service.check()
    message = service.store.get("a1")
    assert message is not None
    assert message.verdict == "caution"


def test_old_mail_is_deleted_after_the_days_kept(
    make_service: MakeService, fake: FakeGoogle, clock: Clock
) -> None:
    fake.add(raw_message("a1", received=NOW - 3600))
    service = make_service()
    service.check()
    clock.now += 31 * 86400
    fake.added = []
    assert service.check()["deleted"] == 1
    assert service.store.get("a1") is None


def test_the_brief_never_lists_suspicious_mail(
    make_service: MakeService, fake: FakeGoogle, switches: Switches
) -> None:
    fake.add(raw_message("a1"))
    fake.add(PHISH)
    service = make_service()
    service.check()
    section = service.brief_section()
    assert section["state"] == "ok"
    # The fake model sorts both as needing a reply; the Suspicious one is counted, never listed.
    assert (section["total"], section["suspicious"], section["reply"]) == (2, 1, 2)
    assert [item["id"] for item in section["items"]] == ["a1"]
    switches.source = False
    assert service.brief_section() == {"state": "unavailable", "code": "mail_source_off"}


def test_mail_without_a_connected_address_is_not_read(
    make_service: MakeService, fake: FakeGoogle
) -> None:
    fake.add(raw_message("a1"))
    service = make_service(connected=False)
    assert service.check()["code"] == "not_connected"
    assert service.brief_section() == {"state": "unavailable", "code": "mail_not_connected"}


def test_the_timer_checks_when_due(
    make_service: MakeService, fake: FakeGoogle, monkeypatch: object
) -> None:
    fake.add(raw_message("a1"))
    service = make_service()

    async def once() -> None:
        task = asyncio.create_task(service.run())
        for _ in range(100):
            await asyncio.sleep(0.02)
            if service.store.last_check() is not None:
                break
        task.cancel()

    asyncio.run(once())
    assert service.store.get("a1") is not None
