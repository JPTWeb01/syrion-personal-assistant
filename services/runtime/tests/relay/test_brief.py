"""The morning brief on a paired phone (ADR-0036): one sealed message, with the phone switch."""

from __future__ import annotations

from typing import Any

import pytest

from syrion_runtime.brief.permission import BriefPermission
from syrion_runtime.brief.sections import BriefReaders
from syrion_runtime.brief.service import BriefService
from syrion_runtime.relay_client import crypto
from syrion_runtime.relay_client.brief import _size, fit
from syrion_runtime.relay_client.jobs import PAGE_BYTES
from syrion_runtime.sources import Sources

from .conftest import World
from .support import SimPhone


def _projects(count: int) -> dict[str, Any]:
    items = [
        {"note": f"03_Projects/P{n}.md", "name": f"P{n}", "status": None, "next": "x" * 200}
        for n in range(count)
    ]
    return {"state": "ok", "items": items, "more": False}


@pytest.fixture
def setup(world: World) -> tuple[World, SimPhone, BriefPermission, list[int]]:
    permission = BriefPermission(world.engine, Sources(world.engine), clock=world.clock)
    permission.enable_at_pc("jobs")
    reads = [0]

    def jobs() -> dict[str, Any]:
        reads[0] += 1
        return {"state": "ok", "date": "2026-12-01", "new": 1, "committed": "", "top": []}

    world.brief = BriefService(
        world.engine,
        permission,
        BriefReaders(jobs, lambda: {"state": "ok"}, lambda: _projects(400)),
        stopped=lambda: world.stops.status() is not None,
    )
    phone = SimPhone()
    world.pair(phone)
    return world, phone, permission, reads


def _ask(world: World, phone: SimPhone, **body: Any) -> dict[str, Any]:
    [answer] = world.send(phone, {"type": "brief.get", "rid": "r", **body})
    assert answer["type"] == "result"
    return answer


def test_the_phone_needs_the_phone_switch(
    setup: tuple[World, SimPhone, BriefPermission, list[int]],
) -> None:
    world, phone, permission, reads = setup
    assert _ask(world, phone) == {"type": "result", "rid": "r", "ok": False, "error": "phone_off"}
    assert reads[0] == 0
    permission.enable_at_pc("phone")
    answer = _ask(world, phone)
    assert answer["ok"] is True
    assert answer["brief"]["jobs"]["new"] == 1
    assert answer["brief"]["inbox"] == {"state": "off"}
    assert _ask(world, phone)["brief"]["built_at"] == answer["brief"]["built_at"]
    assert reads[0] == 1
    assert _ask(world, phone, refresh=True)["ok"] is True
    assert reads[0] == 2


def test_a_long_brief_is_trimmed_to_one_message(
    setup: tuple[World, SimPhone, BriefPermission, list[int]],
) -> None:
    world, phone, permission, _ = setup
    permission.enable_at_pc("projects")
    permission.enable_at_pc("phone")
    brief = _ask(world, phone)["brief"]
    assert brief["trimmed"] is True
    assert 0 < len(brief["projects"]["items"]) < 400
    assert _size(brief) < crypto.MAX_PLAINTEXT


def test_no_brief_without_the_service(world: World) -> None:
    phone = SimPhone()
    world.pair(phone)
    [answer] = world.send(phone, {"type": "brief.get", "rid": "r"})
    assert answer["error"] == "unavailable"


def test_fit_trims_projects_then_inbox_then_jobs_and_deadlines_last() -> None:
    small = {"jobs": {"top": [1]}, "inbox": {"notes": ["a"]}, "projects": {"items": [1]}}
    assert fit(small) == {**small, "trimmed": False}
    big = {
        "jobs": {"top": ["j" * 100] * 5},
        "inbox": {"notes": ["n" * 100] * 10},
        "projects": {"items": ["p" * 100] * 20},
        "deadlines": {"items": ["d" * 100] * 5},
    }
    out = fit(big, limit=2000)
    assert out["trimmed"] is True
    assert out["projects"]["items"] == []
    assert len(out["inbox"]["notes"]) < 10
    assert out["jobs"]["top"] == big["jobs"]["top"]
    assert out["deadlines"]["items"] == big["deadlines"]["items"]
    assert _size(out) <= 2000
    assert len(big["projects"]["items"]) == 20  # the cached brief isn't changed
    tight = fit(big, limit=300)
    assert tight["jobs"]["top"] == []
    assert len(tight["deadlines"]["items"]) < 5
    assert PAGE_BYTES < crypto.MAX_PLAINTEXT
