"""The owner's sites, their checks and the timer (ADR-0039)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from sqlalchemy import Engine, func, select

from syrion_runtime.storage.models import AuditEvent, WebsiteCheck
from syrion_runtime.websites.probe import ProbeError
from syrion_runtime.websites.service import (
    ADD_LASTS,
    KEEP,
    MAX_SITES,
    WebsiteError,
    WebsiteService,
    add_challenge,
)

from .conftest import Clock, FakeProbe, Verifier


def _add(websites: WebsiteService, verifier: Verifier, text: str) -> str:
    url, challenge = websites.add_options(text)
    site = websites.add(text, {"id": "cred"}, verifier)
    assert verifier.challenges[-1] == challenge
    assert site.url == url
    return site.id


def _events(engine: Engine) -> list[tuple[str, str, dict[str, Any]]]:
    with engine.connect() as c:
        rows = c.execute(
            select(AuditEvent).where(AuditEvent.type.like("websites.%")).order_by(AuditEvent.seq)
        ).all()
    return [(r.type, r.actor, json.loads(r.data)) for r in rows]


def _code(call: Any) -> str:
    with pytest.raises(WebsiteError) as refused:
        call()
    return refused.value.code


def test_adding_needs_the_passkey_over_the_address(
    websites: WebsiteService, verifier: Verifier, engine: Engine
) -> None:
    url, challenge = websites.add_options("Pamangan.com")
    assert url == "https://pamangan.com"
    site = websites.add("pamangan.com", {"id": "cred"}, verifier)
    assert verifier.challenges == [challenge]
    assert (site.url, site.enabled, site.every, site.history) == (url, True, 3600, ())
    assert _events(engine) == [("websites.added", "passkey:laptop", {"url": url})]


def test_each_add_challenge_works_once(websites: WebsiteService, verifier: Verifier) -> None:
    assert _code(lambda: websites.add("example.com", {}, verifier)) == "no_challenge"
    websites.add_options("example.com")
    verifier.refuse = True
    assert _code(lambda: websites.add("example.com", {}, verifier)) == "verification_failed"
    verifier.refuse = False
    # The refused try used the challenge up; a replay of it needs a new prompt.
    assert _code(lambda: websites.add("example.com", {}, verifier)) == "no_challenge"
    assert websites.sites() == []


def test_a_challenge_ends_after_five_minutes(
    websites: WebsiteService, verifier: Verifier, clock: Clock
) -> None:
    websites.add_options("example.com")
    clock.now += ADD_LASTS
    assert _code(lambda: websites.add("example.com", {}, verifier)) == "no_challenge"


def test_the_challenge_names_the_address_and_a_one_time_number(websites: WebsiteService) -> None:
    _, first = websites.add_options("example.com")
    _, second = websites.add_options("example.com")
    assert first != second
    assert first != add_challenge("https://example.com", "")


def test_add_refusals(websites: WebsiteService, verifier: Verifier) -> None:
    assert _code(lambda: websites.add_options("http://example.com")) == "not_https"
    assert _code(lambda: websites.add_options("https://10.0.0.1")) == "no_ip_address"
    assert _code(lambda: websites.add_options("https://example.com/wp-admin")) == "home_only"
    _add(websites, verifier, "example.com")
    assert _code(lambda: websites.add_options("https://EXAMPLE.com/")) == "already_added"


def test_at_most_twenty_sites(websites: WebsiteService, verifier: Verifier) -> None:
    for n in range(MAX_SITES):
        _add(websites, verifier, f"site{n}.example.com")
    assert _code(lambda: websites.add_options("one-more.example.com")) == "too_many"


def test_the_stop_refuses_adding_and_check_now(
    websites: WebsiteService, verifier: Verifier, stop: list[bool], probe: FakeProbe
) -> None:
    site = _add(websites, verifier, "example.com")
    stop[0] = True
    assert _code(lambda: websites.add_options("other.com")) == "stopped"
    assert _code(lambda: websites.check_now(site)) == "stopped"
    assert websites.run_due() == 0
    assert probe.calls == []


def test_tick_interval_and_remove_need_no_passkey(
    websites: WebsiteService, verifier: Verifier, engine: Engine
) -> None:
    site = _add(websites, verifier, "example.com")
    assert websites.change(site, enabled=False).enabled is False
    assert websites.change(site, every=900).every == 900
    websites.change(site, every=900)  # no change, nothing recorded
    assert _code(lambda: websites.change(site, every=60)) == "bad_every"
    websites.check(site)
    websites.remove(site)
    assert websites.sites() == []
    with engine.connect() as c:
        assert c.execute(select(func.count()).select_from(WebsiteCheck)).scalar() == 0
    assert [e[0] for e in _events(engine)] == [
        "websites.added",
        "websites.changed",
        "websites.changed",
        "websites.state_changed",
        "websites.removed",
    ]
    assert _events(engine)[1][2] == {"url": "https://example.com", "enabled": False}
    assert _code(lambda: websites.remove(site)) == "unknown_site"


@pytest.mark.parametrize(
    ("days", "status", "state"),
    [(90, 200, "up"), (15, 200, "up"), (14, 200, "soon"), (8, 301, "soon"), (7, 200, "expiring")],
)
def test_the_padlock_decides_the_colour(
    websites: WebsiteService,
    verifier: Verifier,
    probe: FakeProbe,
    days: int,
    status: int,
    state: str,
) -> None:
    site = _add(websites, verifier, "example.com")
    probe.up("https://example.com", days=days, status=status)
    last = websites.check(site).last
    assert last is not None
    assert (last.state, last.cert_days, last.status) == (state, days, status)


def test_down_with_its_reason(
    websites: WebsiteService, verifier: Verifier, probe: FakeProbe
) -> None:
    site = _add(websites, verifier, "example.com")
    probe.answers["https://example.com"] = ProbeError("certificate_expired")
    last = websites.check(site).last
    assert last is not None
    assert (last.state, last.detail, last.cert_days) == ("down", "certificate_expired", None)
    probe.up("https://example.com", status=503)
    last = websites.check(site).last
    assert last is not None
    assert (last.state, last.detail) == ("down", "http_503")


def test_only_a_change_of_state_is_audited(
    websites: WebsiteService, verifier: Verifier, probe: FakeProbe, clock: Clock, engine: Engine
) -> None:
    site = _add(websites, verifier, "example.com")
    for _ in range(3):
        websites.check(site)
        clock.now += 60
    probe.answers["https://example.com"] = ProbeError("timeout")
    websites.check(site)
    changes = [e[2] for e in _events(engine) if e[0] == "websites.state_changed"]
    assert changes == [
        {"url": "https://example.com", "state": "up", "cert_days": 90},
        {"url": "https://example.com", "state": "down", "detail": "timeout"},
    ]


def test_the_last_24_checks_are_kept(
    websites: WebsiteService, verifier: Verifier, clock: Clock
) -> None:
    site = _add(websites, verifier, "example.com")
    for _ in range(KEEP + 5):
        websites.check(site)
        clock.now += 60
    history = websites.site(site).history
    assert len(history) == KEEP
    assert [c.checked_at for c in history] == sorted(c.checked_at for c in history)


def test_check_now_waits_a_minute(
    websites: WebsiteService, verifier: Verifier, clock: Clock
) -> None:
    site = _add(websites, verifier, "example.com")
    websites.check_now(site)
    clock.now += 59
    assert _code(lambda: websites.check_now(site)) == "too_soon"
    clock.now += 1
    assert len(websites.check_now(site).history) == 2


def test_the_timer_checks_ticked_sites_when_due(
    websites: WebsiteService, verifier: Verifier, probe: FakeProbe, clock: Clock
) -> None:
    hourly = _add(websites, verifier, "hourly.com")
    quarter = _add(websites, verifier, "quarter.com")
    off = _add(websites, verifier, "off.com")
    websites.change(quarter, every=900)
    websites.change(off, enabled=False)
    assert websites.run_due() == 2  # never checked yet
    assert sorted(probe.calls) == ["https://hourly.com", "https://quarter.com"]
    clock.now += 900
    assert websites.run_due() == 1
    assert probe.calls[-1] == "https://quarter.com"
    clock.now += 2700
    assert set(websites.due()) == {hourly, quarter}


def test_an_unexpected_failure_is_down_and_the_timer_goes_on(
    websites: WebsiteService, verifier: Verifier, probe: FakeProbe
) -> None:
    _add(websites, verifier, "a.com")
    _add(websites, verifier, "b.com")

    def broken(url: str) -> Any:
        probe.calls.append(url)
        raise RuntimeError("boom")

    probe.fetch = broken  # type: ignore[method-assign]
    assert websites.run_due() == 2
    assert {s.last.detail for s in websites.sites() if s.last} == {"error"}


def test_the_timer_loop_runs_and_stops(websites: WebsiteService, verifier: Verifier) -> None:
    _add(websites, verifier, "a.com")

    async def go() -> None:
        task = asyncio.create_task(websites.run())
        for _ in range(100):
            await asyncio.sleep(0.01)
            if websites.sites()[0].last is not None:
                break
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(go())
    assert websites.sites()[0].last is not None


def test_the_brief_summary(
    websites: WebsiteService, verifier: Verifier, probe: FakeProbe, clock: Clock
) -> None:
    assert websites.summary() == {"state": "ok", "total": 0, "up": 0, "unchecked": 0, "items": []}
    for host in ("a.com", "b.com", "c.com", "d.com", "e.com"):
        _add(websites, verifier, host)
    websites.change(websites.sites()[4].id, enabled=False)  # e.com
    probe.up("https://b.com", days=12)
    probe.answers["https://c.com"] = ProbeError("timeout")
    for site in websites.sites()[:3]:
        websites.check(site.id)
    summary = websites.summary()
    assert (summary["total"], summary["up"], summary["unchecked"]) == (4, 2, 1)
    assert [(i["host"], i["state"], i["cert_days"], i["detail"]) for i in summary["items"]] == [
        ("c.com", "down", None, "timeout"),
        ("b.com", "soon", 12, None),
    ]
