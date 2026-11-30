"""/api/relay: pairing and paired devices from the dashboard, behind a session and our origin."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.relay_client import config as relay_config
from syrion_runtime.relay_client.pairing import PairingService, PutReply
from syrion_runtime.settings import Settings
from syrion_runtime.storage.database import create_db_engine, ensure_data_dir, upgrade_to_head
from tests.auth.authenticator import SoftAuthenticator
from tests.auth.test_api import BASE, _enroll, _login, _post

from .support import RELAY, SimPhone

ROUTES = [
    ("GET", "/api/relay/pairing"),
    ("POST", "/api/relay/pairing"),
    ("POST", "/api/relay/pairing/options"),
    ("POST", "/api/relay/pairing/cancel"),
]


def _configure(settings: Settings) -> None:
    ensure_data_dir(settings.data_dir)
    upgrade_to_head(settings.database_url)
    engine = create_db_engine(settings.database_url)
    try:
        relay_config.enable(engine, RELAY)
    finally:
        engine.dispose()


def _client(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=BASE) as client:
        yield client


@pytest.fixture
def bare(settings: Settings) -> Iterator[TestClient]:
    yield from _client(settings)


@pytest.fixture
def api(settings: Settings) -> Iterator[TestClient]:
    _configure(settings)
    yield from _client(settings)


def _sign_in(client: TestClient) -> SoftAuthenticator:
    laptop = SoftAuthenticator()
    _enroll(client, laptop)
    assert _login(client, laptop).status_code == 200
    return laptop


def _call(client: TestClient, method: str, path: str, body: dict[str, Any] | None = None) -> Any:
    return client.get(path) if method == "GET" else _post(client, path, body)


def _phone_asks(client: TestClient, phone: SimPhone) -> None:
    """The phone scans the QR code and the relay client hands its request to the pairing."""
    started = _post(client, "/api/relay/pairing")
    assert started.status_code == 200, started.text
    pair_id, blob = phone.scan(started.json()["url"])
    service: PairingService = client.app.state.pairing  # type: ignore[attr-defined]
    [action] = service.sync([{"id": pair_id, "request": blob}])
    assert isinstance(action, PutReply)
    phone.read_reply(action.reply)


def _confirm(client: TestClient, laptop: SoftAuthenticator, code: str) -> Any:
    options = _post(client, "/api/relay/pairing/options")
    assert options.status_code == 200, options.text
    credential = laptop.login(options.json()["options"])
    return _post(client, "/api/relay/pairing/confirm", {"code": code, "credential": credential})


def test_everything_needs_a_session(api: TestClient) -> None:
    for method, path in [*ROUTES, ("GET", "/api/relay/devices"), ("GET", "/api/relay/site")]:
        assert _call(api, method, path).status_code == 401, path
    assert _post(api, "/api/relay/devices/" + "a" * 32 + "/revoke").status_code == 401


def test_posts_need_our_origin(api: TestClient) -> None:
    _sign_in(api)
    assert api.post("/api/relay/pairing", json={}).status_code == 403
    evil = {"origin": "http://evil.example"}
    assert api.post("/api/relay/pairing", json={}, headers=evil).status_code == 403
    assert api.get("/api/relay/pairing").json()["state"] is None


def test_without_a_relay_pairing_is_unavailable(bare: TestClient) -> None:
    _sign_in(bare)
    for method, path in ROUTES:
        response = _call(bare, method, path)
        assert response.status_code == 503, path
        assert response.json() == {"error": "relay_not_configured"}
    assert bare.get("/api/relay/devices").json() == []
    assert bare.get("/api/relay/site").json() == {
        "state": None,
        "verified": False,
        "checked_at": None,
        "commit": None,
        "detail": None,
        "files": [],
    }


def test_pair_list_and_unpair_from_the_dashboard(api: TestClient) -> None:
    laptop = _sign_in(api)
    phone = SimPhone("Pixel")
    _phone_asks(api, phone)
    state = api.get("/api/relay/pairing").json()
    assert state["state"] == "confirm"
    assert state["url"] is None
    assert state["label"] == "Pixel"

    paired = _confirm(api, laptop, phone.code())
    assert paired.status_code == 200, paired.text
    assert paired.json()["device"] == phone.device
    [device] = api.get("/api/relay/devices").json()
    assert device["id"] == phone.device
    assert device["label"] == "Pixel"
    # Only the local passkey is listed in settings; the phone's is managed by unpairing.
    assert [p["label"] for p in api.get("/api/passkeys").json()] == ["Laptop"]

    revoke = f"/api/relay/devices/{phone.device}/revoke"
    assert _post(api, revoke).status_code == 204
    assert api.get("/api/relay/devices").json() == []
    assert _post(api, revoke).status_code == 404


def test_a_wrong_code_is_refused(api: TestClient) -> None:
    laptop = _sign_in(api)
    phone = SimPhone()
    _phone_asks(api, phone)
    wrong = "000000" if phone.code() != "000000" else "111111"
    response = _confirm(api, laptop, wrong)
    assert response.status_code == 403
    assert response.json() == {"error": "code_mismatch"}
    assert api.get("/api/relay/pairing").json()["state"] == "refused"
    assert api.get("/api/relay/devices").json() == []


def test_a_badly_shaped_code_is_rejected(api: TestClient) -> None:
    _sign_in(api)
    response = _post(api, "/api/relay/pairing/confirm", {"code": "12345", "credential": {}})
    assert response.status_code == 422


def test_confirming_with_nothing_pending(api: TestClient) -> None:
    _sign_in(api)
    response = _post(api, "/api/relay/pairing/options")
    assert response.status_code == 404
    assert response.json() == {"error": "no_pairing"}


def test_cancel(api: TestClient) -> None:
    _sign_in(api)
    _post(api, "/api/relay/pairing")
    assert _post(api, "/api/relay/pairing/cancel").status_code == 204
    assert api.get("/api/relay/pairing").json()["reason"] == "cancelled"
