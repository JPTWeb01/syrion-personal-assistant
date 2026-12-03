"""The Websites page's routes (ADR-0039): a session for all, a passkey to add."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.settings import Settings
from syrion_runtime.websites.service import WebsiteService
from tests.websites.conftest import Clock, FakeProbe

from .authenticator import SoftAuthenticator
from .test_api import BASE, _enroll, _login, _post


@pytest.fixture
def api(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=BASE) as client:
        yield client


@pytest.fixture
def device(api: TestClient) -> SoftAuthenticator:
    device = SoftAuthenticator()
    _enroll(api, device)
    assert _login(api, device).status_code == 200
    return device


@pytest.fixture
def probe(api: TestClient) -> FakeProbe:
    """The page's checks never reach the network in tests."""
    service: WebsiteService = api.app.state.websites  # type: ignore[attr-defined]
    clock = Clock()
    clock.now = int(time.time())  # the runtime's own clock judges the padlock
    fake = FakeProbe(clock)
    service._probe = fake  # type: ignore[assignment]
    return fake


def _add(api: TestClient, device: SoftAuthenticator, url: str) -> Any:
    options = _post(api, "/api/websites/add/options", {"url": url})
    assert options.status_code == 200, options.text
    credential = device.login(options.json()["options"])
    return _post(api, "/api/websites/add", {"url": url, "credential": credential})


def test_everything_needs_a_session(api: TestClient, device: SoftAuthenticator) -> None:
    assert api.post("/api/websites/add/options", json={"url": "a.com"}).status_code == 403
    api.cookies.clear()
    assert api.get("/api/websites").status_code == 401
    assert _post(api, "/api/websites/add/options", {"url": "a.com"}).status_code == 401
    assert _post(api, f"/api/websites/{'0' * 32}/check").status_code == 401


def test_add_with_a_passkey_then_tick_check_and_remove(
    api: TestClient, device: SoftAuthenticator, probe: FakeProbe
) -> None:
    assert api.get("/api/websites").json() == {"sites": []}
    added = _add(api, device, "Pamangan.com")
    assert added.status_code == 200, added.text
    site = added.json()
    assert (site["url"], site["enabled"], site["every"], site["last"]) == (
        "https://pamangan.com",
        True,
        3600,
        None,
    )
    path = f"/api/websites/{site['id']}"
    changed = _post(api, path, {"enabled": False, "every": 21600}).json()
    assert (changed["enabled"], changed["every"]) == (False, 21600)
    assert _post(api, path, {"every": 60}).status_code == 422
    checked = _post(api, f"{path}/check")
    assert checked.status_code == 200, checked.text
    assert checked.json()["last"]["state"] == "up"
    assert probe.calls == ["https://pamangan.com"]
    assert _post(api, f"{path}/check").json() == {"error": "too_soon"}
    assert _post(api, f"{path}/remove").status_code == 204
    assert _post(api, f"{path}/remove").status_code == 404
    assert api.get("/api/websites").json() == {"sites": []}


def test_add_refusals(api: TestClient, device: SoftAuthenticator) -> None:
    for url, code in (
        ("http://a.com", "not_https"),
        ("https://192.168.1.1", "no_ip_address"),
        ("https://a.com/login", "home_only"),
    ):
        refused = _post(api, "/api/websites/add/options", {"url": url})
        assert (refused.status_code, refused.json()) == (400, {"error": code})
    assert _add(api, device, "a.com").status_code == 200
    again = _post(api, "/api/websites/add/options", {"url": "https://a.com"})
    assert (again.status_code, again.json()) == (409, {"error": "already_added"})
    # A passkey answer without a prompt from this runtime adds nothing.
    stray = _post(api, "/api/websites/add", {"url": "b.com", "credential": {}})
    assert stray.json() == {"error": "no_challenge"}


def test_the_stop_refuses_adding_and_check_now(
    api: TestClient, device: SoftAuthenticator, probe: FakeProbe
) -> None:
    site = _add(api, device, "a.com").json()
    assert _post(api, "/api/stop", {"reason": "test"}).status_code in (200, 201)
    assert _post(api, "/api/websites/add/options", {"url": "b.com"}).status_code == 423
    assert _post(api, f"/api/websites/{site['id']}/check").status_code == 423
    # Narrowing still works during the stop.
    assert _post(api, f"/api/websites/{site['id']}", {"enabled": False}).status_code == 200


def test_the_brief_shows_the_sites_under_its_own_switch(
    api: TestClient, device: SoftAuthenticator, probe: FakeProbe
) -> None:
    site = _add(api, device, "a.com").json()
    assert api.get("/api/brief").json()["websites"] == {
        "state": "off",
        "code": None,
        "total": 0,
        "up": 0,
        "unchecked": 0,
        "items": [],
    }
    options = _post(api, "/api/brief/switches/websites/enable/options")
    credential = device.login(options.json()["options"])
    enabled = _post(api, "/api/brief/switches/websites/enable", {"credential": credential})
    assert enabled.status_code == 204
    brief = api.get("/api/brief").json()["websites"]
    assert (brief["total"], brief["unchecked"]) == (1, 1)
    probe.up("https://a.com", days=5)
    _post(api, f"/api/websites/{site['id']}/check")
    # Read again on the next open, without Refresh.
    brief = api.get("/api/brief").json()["websites"]
    assert (brief["up"], brief["items"][0]["host"], brief["items"][0]["state"]) == (
        1,
        "a.com",
        "expiring",
    )
