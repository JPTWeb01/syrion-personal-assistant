"""The relay site's integrity check against the GitHub release manifest (T-03, ADR-0027)."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterator
from typing import Any

import httpx2
import pytest

from syrion_runtime.relay_client.integrity import (
    FRESH_FOR,
    MANIFEST_URL,
    Fetcher,
    IntegrityMonitor,
    SiteState,
)
from syrion_runtime.relay_client.release import Release
from tests.gateway.support import FakeClock

SITE = "https://syrion.example.com"
CSP = "default-src 'none'; script-src 'self' 'sha256-abc='"
FILES = {
    "index.html": b"<html>home</html>",
    "_next/static/chunks/app.js": b"console.log(1)",
}


def _release(**changes: Any) -> dict[str, Any]:
    release = Release(
        commit="c" * 40,
        origin=SITE,
        csp=CSP,
        files={path: hashlib.sha256(body).hexdigest() for path, body in FILES.items()},
    ).manifest()
    release.update(changes)
    return release


class Site:
    """GitHub (a redirect to the asset) and the relay's site, as a mock transport."""

    def __init__(self) -> None:
        self.manifest: Any = _release()
        self.files = dict(FILES)
        self.csp = CSP
        self.down = False
        self.requests: list[httpx2.Request] = []

    def handler(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        url = str(request.url)
        if url == MANIFEST_URL:
            return httpx2.Response(302, headers={"location": "https://assets.example/m.json"})
        if url == "https://assets.example/m.json":
            return httpx2.Response(200, content=json.dumps(self.manifest).encode())
        if self.down:
            raise httpx2.ConnectError("down")
        path = url.removeprefix(SITE + "/")
        if path not in self.files:
            return httpx2.Response(404)
        headers = {"content-security-policy": self.csp} if path.endswith(".html") else {}
        return httpx2.Response(200, content=self.files[path], headers=headers)


@pytest.fixture
def site() -> Site:
    return Site()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


Events = list[tuple[str, dict[str, Any]]]


@pytest.fixture
def events() -> Events:
    return []


@pytest.fixture
def monitor(site: Site, clock: FakeClock, events: Events) -> Iterator[IntegrityMonitor]:
    fetcher = Fetcher(transport=httpx2.MockTransport(site.handler))
    yield IntegrityMonitor(
        site=SITE, fetcher=fetcher, clock=clock, record=lambda e, d: events.append((e, d))
    )
    fetcher.close()


def test_the_site_is_unverified_until_a_check_passes(
    monitor: IntegrityMonitor, events: Events
) -> None:
    assert monitor.status().state is SiteState.UNCHECKED
    assert monitor.verified() is False
    status = monitor.check()
    assert status.state is SiteState.OK
    assert status.commit == "c" * 40
    assert monitor.verified() is True
    assert events == [("relay.site_checked", {"state": "ok", "commit": "c" * 40})]


def test_a_passed_check_goes_stale(monitor: IntegrityMonitor, clock: FakeClock) -> None:
    monitor.check()
    clock.advance(seconds=FRESH_FOR)
    assert monitor.verified() is True
    clock.advance(seconds=1)
    assert monitor.verified() is False


def test_a_changed_file_is_a_mismatch(
    monitor: IntegrityMonitor, site: Site, events: Events
) -> None:
    monitor.check()
    site.files["_next/static/chunks/app.js"] = b"steal()"
    status = monitor.check()
    assert status.state is SiteState.MISMATCH
    assert status.files == ("_next/static/chunks/app.js",)
    assert status.detail == "1 file differ"
    assert monitor.verified() is False
    assert events[-1][1]["state"] == "mismatch"
    assert events[-1][1]["files"] == ["_next/static/chunks/app.js"]


@pytest.mark.parametrize(
    "tamper",
    [
        lambda site: setattr(site, "csp", "default-src *"),
        lambda site: site.files.pop("index.html"),
    ],
)
def test_a_weaker_csp_or_a_missing_file_is_a_mismatch(
    monitor: IntegrityMonitor, site: Site, tamper: Callable[[Site], object]
) -> None:
    tamper(site)
    assert monitor.check().files == ("index.html",)


def test_a_release_for_another_site_is_a_mismatch(monitor: IntegrityMonitor, site: Site) -> None:
    site.manifest = _release(origin="https://other.example.com")
    assert monitor.check().state is SiteState.MISMATCH


@pytest.mark.parametrize("manifest", ["not json", {"version": 1}, _release(files={})])
def test_a_bad_manifest_leaves_the_site_unverified(
    monitor: IntegrityMonitor, site: Site, manifest: Any
) -> None:
    site.manifest = manifest
    status = monitor.check()
    assert status.state is SiteState.UNAVAILABLE
    assert status.detail == "manifest: bad_manifest"
    assert monitor.verified() is False


def test_an_unreachable_site_is_unverified(monitor: IntegrityMonitor, site: Site) -> None:
    monitor.check()
    site.down = True
    status = monitor.check()
    assert status.state is SiteState.UNAVAILABLE
    assert status.detail == "site: unreachable"
    assert monitor.verified() is False


def test_each_change_of_state_is_recorded_once(
    monitor: IntegrityMonitor, site: Site, events: Events
) -> None:
    monitor.check()
    monitor.check()
    site.down = True
    monitor.check()
    monitor.check()
    site.down = False
    monitor.check()
    assert [d["state"] for _, d in events] == ["ok", "unavailable", "ok"]


def test_a_failing_audit_write_doesnt_stop_the_check(site: Site, clock: FakeClock) -> None:
    def broken(event: str, data: dict[str, Any]) -> None:
        raise RuntimeError("disk full")

    fetcher = Fetcher(transport=httpx2.MockTransport(site.handler))
    monitor = IntegrityMonitor(site=SITE, fetcher=fetcher, clock=clock, record=broken)
    assert monitor.check().state is SiteState.OK
    fetcher.close()


def test_the_site_is_fetched_without_redirects_or_credentials(
    monitor: IntegrityMonitor, site: Site
) -> None:
    site.files["index.html"] = b""
    monitor.check()
    for request in site.requests:
        assert "authorization" not in request.headers
        assert "cookie" not in request.headers
        assert request.url.scheme == "https"


def test_a_redirect_from_the_site_is_a_mismatch(site: Site, clock: FakeClock) -> None:
    def handler(request: httpx2.Request) -> httpx2.Response:
        if str(request.url).startswith(SITE):
            return httpx2.Response(301, headers={"location": "https://evil.example/x"})
        return site.handler(request)

    fetcher = Fetcher(transport=httpx2.MockTransport(handler))
    monitor = IntegrityMonitor(site=SITE, fetcher=fetcher, clock=clock, record=lambda e, d: None)
    assert monitor.check().state is SiteState.MISMATCH
    fetcher.close()


def test_the_manifest_is_never_fetched_over_http(site: Site) -> None:
    fetcher = Fetcher(transport=httpx2.MockTransport(site.handler))
    monitor = IntegrityMonitor(
        site=SITE,
        fetcher=fetcher,
        clock=FakeClock(),
        record=lambda e, d: None,
        manifest_url="http://github.com/m.json",
    )
    status = monitor.check()
    assert status.state is SiteState.UNAVAILABLE
    assert status.detail == "manifest: not_https"
    fetcher.close()
