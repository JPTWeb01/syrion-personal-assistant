"""Built on the first open each day, kept until midnight, Refresh builds again (ADR-0036)."""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from typing import Any

import pytest
from sqlalchemy import Engine, select

from syrion_runtime.brief.permission import BriefPermission
from syrion_runtime.brief.sections import BriefReaders
from syrion_runtime.brief.service import BriefRefused, BriefService
from syrion_runtime.sources import Sources
from syrion_runtime.storage.models import AuditEvent

EST = timezone(timedelta(hours=-5))


class Day:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 2, 7, 30, tzinfo=EST)

    def __call__(self) -> datetime:
        return self.now


class Counting:
    def __init__(self) -> None:
        self.builds = 0

    def readers(self) -> BriefReaders:
        def jobs() -> dict[str, Any]:
            self.builds += 1
            return {"state": "ok", "build": self.builds}

        return BriefReaders(jobs, lambda: {"state": "ok"}, lambda: {"state": "ok"})


@pytest.fixture
def day() -> Day:
    return Day()


@pytest.fixture
def counting() -> Counting:
    return Counting()


@pytest.fixture
def stop() -> list[bool]:
    return [False]


@pytest.fixture
def service(
    engine: Engine, permission: BriefPermission, counting: Counting, day: Day, stop: list[bool]
) -> BriefService:
    permission.enable_at_pc("jobs")
    return BriefService(engine, permission, counting.readers(), stopped=lambda: stop[0], clock=day)


def _built(engine: Engine) -> list[dict[str, Any]]:
    with engine.connect() as c:
        rows = c.execute(
            select(AuditEvent).where(AuditEvent.type == "brief.built").order_by(AuditEvent.seq)
        ).all()
    assert all(r.actor == "brief" for r in rows)
    return [json.loads(r.data) for r in rows]


def test_built_once_a_day_until_refresh(
    service: BriefService, counting: Counting, day: Day, engine: Engine
) -> None:
    first = service.get()
    assert first["day"] == "2026-12-02"
    assert first["jobs"] == {"state": "ok", "build": 1}
    assert first["inbox"] == {"state": "off"}
    assert service.get() is first
    assert service.get(remote=False)["jobs"]["build"] == 1
    assert service.get(refresh=True)["jobs"]["build"] == 2
    day.now += timedelta(hours=16, minutes=29)  # 23:59 local
    assert service.get()["jobs"]["build"] == 2
    day.now += timedelta(minutes=2)  # past midnight, local time
    assert service.get()["day"] == "2026-12-03"
    assert counting.builds == 3
    assert _built(engine) == [
        {
            "by": "pc",
            "refresh": False,
            "jobs": "ok",
            "inbox": "off",
            "projects": "off",
            "deadlines": "off",
            "websites": "off",
            "review": "off",
            "applications": "off",
            "study": "off",
            "repos": "off",
            "mail": "off",
        },
        {
            "by": "pc",
            "refresh": True,
            "jobs": "ok",
            "inbox": "off",
            "projects": "off",
            "deadlines": "off",
            "websites": "off",
            "review": "off",
            "applications": "off",
            "study": "off",
            "repos": "off",
            "mail": "off",
        },
        {
            "by": "pc",
            "refresh": False,
            "jobs": "ok",
            "inbox": "off",
            "projects": "off",
            "deadlines": "off",
            "websites": "off",
            "review": "off",
            "applications": "off",
            "study": "off",
            "repos": "off",
            "mail": "off",
        },
    ]


def test_a_switch_change_builds_again(
    service: BriefService, permission: BriefPermission, counting: Counting
) -> None:
    service.get()
    permission.enable_at_pc("inbox")
    assert service.get()["inbox"] == {"state": "ok"}
    permission.disable("jobs", actor="owner")
    assert service.get()["jobs"] == {"state": "off"}
    assert counting.builds == 2  # read again when inbox came on, not once jobs went off
    # The phone switch is not part of what's read: turning it on keeps today's brief.
    kept = service.get()
    permission.enable_at_pc("phone")
    assert service.get() is kept


def test_a_phone_needs_the_phone_switch(
    service: BriefService, permission: BriefPermission, engine: Engine
) -> None:
    with pytest.raises(BriefRefused) as refused:
        service.get(remote=True)
    assert refused.value.code == "phone_off"
    assert _built(engine) == []
    permission.enable_at_pc("phone")
    assert service.get(remote=True)["jobs"]["build"] == 1
    assert _built(engine)[0]["by"] == "phone"


def test_no_new_brief_during_an_emergency_stop(
    service: BriefService, stop: list[bool], counting: Counting
) -> None:
    kept = service.get()
    stop[0] = True
    assert service.get() is kept  # what was already built may still be shown
    with pytest.raises(BriefRefused) as refused:
        service.get(refresh=True)
    assert refused.value.code == "stopped"
    assert counting.builds == 1
    stop[0] = False
    assert service.get(refresh=True)["jobs"]["build"] == 2


def test_an_expired_switch_drops_its_section(
    service: BriefService, permission: BriefPermission, engine: Engine
) -> None:
    service.get()
    permission._clock.advance(days=90)  # type: ignore[attr-defined]
    assert service.get()["jobs"] == {"state": "off"}
    with engine.connect() as c:
        assert (
            c.execute(select(AuditEvent).where(AuditEvent.type == "brief.expired")).first()
            is not None
        )


def test_last_built_and_clear(service: BriefService) -> None:
    assert service.last_built() is None
    brief = service.get()
    assert service.last_built() == brief["built_at"]
    service.clear()
    assert service.last_built() is None


def test_the_websites_section_is_read_again_on_every_open(
    engine: Engine, permission: BriefPermission, day: Day
) -> None:
    reads = [0]

    def websites() -> dict[str, Any]:
        reads[0] += 1
        return {"state": "ok", "read": reads[0]}

    readers = BriefReaders(
        lambda: {"state": "ok"}, lambda: {"state": "ok"}, lambda: {"state": "ok"}, websites=websites
    )
    service = BriefService(engine, permission, readers, stopped=lambda: False, clock=day)
    assert service.get()["websites"] == {"state": "off"}
    assert reads == [0]
    permission.enable_at_pc("websites")
    built = service.get()
    assert built["websites"] == {"state": "ok", "read": 1}
    again = service.get()
    assert again["websites"] == {"state": "ok", "read": 2}
    assert again["built_at"] == built["built_at"]  # the rest is today's kept brief
    assert service.get()["jobs"] is built["jobs"]


def test_projects_this_week_is_read_again_on_every_open(
    engine: Engine, permission: BriefPermission, day: Day
) -> None:
    days: list[date] = []

    def review(today: date) -> dict[str, Any]:
        days.append(today)
        return {"state": "ok", "reviewed": len(days) > 1}

    readers = BriefReaders(
        lambda: {"state": "ok"}, lambda: {"state": "ok"}, lambda: {"state": "ok"}, review=review
    )
    service = BriefService(engine, permission, readers, stopped=lambda: False, clock=day)
    assert service.get()["review"] == {"state": "off"}
    assert days == []
    permission.enable_at_pc("review")
    built = service.get()
    assert built["review"] == {"state": "ok", "reviewed": False}
    # A review run since the morning shows on the next open, without building the brief again.
    again = service.get()
    assert again["review"] == {"state": "ok", "reviewed": True}
    assert again["built_at"] == built["built_at"]
    assert days == [day.now.date()] * 2


def test_applications_are_read_again_on_every_open(
    engine: Engine, permission: BriefPermission, day: Day
) -> None:
    reads: list[date] = []

    def applications(today: date) -> dict[str, Any]:
        reads.append(today)
        return {"state": "ok", "total": len(reads)}

    readers = BriefReaders(
        lambda: {"state": "ok"},
        lambda: {"state": "ok"},
        lambda: {"state": "ok"},
        applications=applications,
    )
    service = BriefService(engine, permission, readers, stopped=lambda: False, clock=day)
    assert service.get()["applications"] == {"state": "off"}
    assert reads == []
    permission.enable_at_pc("applications")
    built = service.get()
    assert built["applications"] == {"state": "ok", "total": 1}
    # A status changed since the morning shows on the next open.
    again = service.get()
    assert again["applications"] == {"state": "ok", "total": 2}
    assert again["built_at"] == built["built_at"]


def test_the_study_plan_is_read_again_on_every_open(
    engine: Engine, permission: BriefPermission, day: Day
) -> None:
    reads: list[date] = []

    def study(today: date) -> dict[str, Any]:
        reads.append(today)
        return {"state": "ok", "planned": len(reads) > 1}

    readers = BriefReaders(
        lambda: {"state": "ok"},
        lambda: {"state": "ok"},
        lambda: {"state": "ok"},
        study=study,
    )
    service = BriefService(engine, permission, readers, stopped=lambda: False, clock=day)
    assert service.get()["study"] == {"state": "off"}
    assert reads == []
    permission.enable_at_pc("study")
    built = service.get()
    assert built["study"] == {"state": "ok", "planned": False}
    # A plan made since the morning shows on the next open, without building the brief again.
    again = service.get()
    assert again["study"] == {"state": "ok", "planned": True}
    assert again["built_at"] == built["built_at"]


def test_a_phone_gets_mail_counts_without_subjects(
    engine: Engine, permission: BriefPermission, day: Day
) -> None:
    """ADR-0064: the Mail section is read on every open; a phone never sees a subject."""
    section = {"state": "ok", "total": 2, "suspicious": 0, "reply": 1}
    item = {"id": "a1", "sender": "Ana", "subject": "Lunch on Friday?"}
    readers = BriefReaders(
        lambda: {"state": "ok"},
        lambda: {"state": "ok"},
        lambda: {"state": "ok"},
        mail=lambda: {**section, "items": [item]},
    )
    Sources(engine).enable_at_pc("mail")
    permission.enable_at_pc("mail")
    permission.enable_at_pc("phone")
    service = BriefService(engine, permission, readers, stopped=lambda: False, clock=day)
    assert service.get(remote=False)["mail"]["items"] == [item]
    phone = service.get(remote=True)["mail"]
    assert phone == section
    assert "Lunch" not in json.dumps(service.get(remote=True))
