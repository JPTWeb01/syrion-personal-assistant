"""Wake Syrion by voice (ADR-0058): a session for all, a passkey to turn on, none to turn off."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.settings import Settings
from syrion_runtime.voice.wake import WakeListener

from .authenticator import SoftAuthenticator
from .test_api import BASE, _enroll, _login, _post


@pytest.fixture
def api(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=BASE) as client:
        listener: WakeListener = client.app.state.wake  # type: ignore[attr-defined]
        listener._available = lambda: True
        yield client


@pytest.fixture
def device(api: TestClient) -> SoftAuthenticator:
    device = SoftAuthenticator()
    _enroll(api, device)
    assert _login(api, device).status_code == 200
    return device


def test_everything_needs_a_session(api: TestClient, device: SoftAuthenticator) -> None:
    assert api.post("/api/voice/wake/on/options").status_code == 403  # not same-origin
    api.cookies.clear()
    assert api.get("/api/voice/wake").status_code == 401
    assert api.get("/api/voice/wake/poll").status_code == 401
    assert _post(api, "/api/voice/wake/on/options", {}).status_code == 401
    assert _post(api, "/api/voice/wake/off", {}).status_code == 401


def test_on_with_a_passkey_off_without(api: TestClient, device: SoftAuthenticator) -> None:
    assert api.get("/api/voice/wake").json() == {"on": False, "state": "off"}
    options = _post(api, "/api/voice/wake/on/options", {})
    assert options.status_code == 200, options.text
    credential = device.login(options.json()["options"])
    turned = _post(api, "/api/voice/wake/on", {"credential": credential})
    assert turned.status_code == 200, turned.text
    # No speech-to-text model in tests.
    assert turned.json() == {"on": True, "state": "unavailable"}
    # The same prompt works once.
    again = _post(api, "/api/voice/wake/on", {"credential": credential})
    assert again.status_code == 409
    assert again.json()["error"] == "no_challenge"
    assert _post(api, "/api/voice/wake/off", {}).status_code == 204
    assert api.get("/api/voice/wake").json()["on"] is False


def test_the_chat_page_asks_whether_to_wake(api: TestClient, device: SoftAuthenticator) -> None:
    listener: WakeListener = api.app.state.wake  # type: ignore[attr-defined]
    assert api.get("/api/voice/wake/poll?hands_free=true").json() == {"wake": False}
    assert listener._page_hands_free > 0
    listener._wake_for_page = listener._monotonic()
    assert api.get("/api/voice/wake/poll").json() == {"wake": True}
    assert api.get("/api/voice/wake/poll").json() == {"wake": False}


def test_not_turned_on_during_a_stop(api: TestClient, device: SoftAuthenticator) -> None:
    assert _post(api, "/api/stop", {"reason": "test"}).status_code == 200
    refused = _post(api, "/api/voice/wake/on/options", {})
    assert refused.status_code == 423
    assert refused.json()["error"] == "stopped"
