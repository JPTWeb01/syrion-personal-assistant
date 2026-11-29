"""The emergency stop over HTTP: a session to stop, a passkey signature over that stop to resume."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from syrion_runtime.api.app import create_app
from syrion_runtime.audit import iter_events
from syrion_runtime.gateway import (
    ApprovalStatus,
    EmergencyStops,
    PermissionGateway,
    ToolRegistry,
    resume_challenge,
)
from syrion_runtime.settings import Settings
from tests.gateway.support import READ_TOOL, make_proposal

from .authenticator import SoftAuthenticator, b64url_decode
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


def _engine(api: TestClient) -> Engine:
    engine: Engine = api.app.state.engine  # type: ignore[attr-defined]
    return engine


def _signed_resume(api: TestClient, device: SoftAuthenticator) -> tuple[str, Any]:
    response = _post(api, "/api/stop/resume/options")
    assert response.status_code == 200, response.text
    body = response.json()
    return body["stop_id"], device.login(body["options"])


def test_everything_needs_a_session(api: TestClient) -> None:
    assert api.get("/api/stop").status_code == 401
    assert _post(api, "/api/stop").status_code == 401
    assert _post(api, "/api/stop/resume/options").status_code == 401
    assert (
        _post(api, "/api/stop/resume", {"stop_id": "a" * 32, "credential": {}}).status_code == 401
    )
    assert EmergencyStops(_engine(api)).status() is None


def test_posts_need_our_origin(api: TestClient, device: SoftAuthenticator) -> None:
    assert api.post("/api/stop", json={}).status_code == 403
    evil = {"origin": "http://evil.example"}
    assert api.post("/api/stop", json={}, headers=evil).status_code == 403
    assert api.get("/api/stop").json()["stopped"] is False


def test_stop_and_resume_with_a_passkey(api: TestClient, device: SoftAuthenticator) -> None:
    agent = PermissionGateway(_engine(api), registry=ToolRegistry([READ_TOOL]))
    pending = agent.propose(make_proposal())

    response = _post(api, "/api/stop", {"reason": "  something looks wrong  "})
    assert response.status_code == 200, response.text
    engaged = response.json()
    assert engaged["already_stopped"] is False
    assert engaged["cancelled"] == 1
    status = api.get("/api/stop").json()
    assert status["stopped"] is True
    assert status["stop_id"] == engaged["stop_id"]
    assert (status["source"], status["reason"]) == ("dashboard", "something looks wrong")
    assert status["in_flight"] == []
    record = agent.get(pending.approval_id)
    assert record is not None
    assert record.status is ApprovalStatus.CANCELLED
    assert api.get("/api/approvals").json() == []

    again = _post(api, "/api/stop").json()
    assert (again["already_stopped"], again["stop_id"]) == (True, engaged["stop_id"])

    stop_id, credential = _signed_resume(api, device)
    assert stop_id == engaged["stop_id"]
    challenge = b64url_decode(_post(api, "/api/stop/resume/options").json()["options"]["challenge"])
    assert challenge.hex() == resume_challenge(stop_id)
    response = _post(api, "/api/stop/resume", {"stop_id": stop_id, "credential": credential})
    assert response.status_code == 204, response.text
    assert api.get("/api/stop").json()["stopped"] is False

    with _engine(api).connect() as connection:
        events = list(iter_events(connection))
    engaged_event = next(e for e in events if e.type == "stop.engaged")
    assert engaged_event.actor.startswith("passkey:")
    assert engaged_event.data["source"] == "dashboard"
    resumed = events[-1]
    assert resumed.type == "stop.resumed"
    assert resumed.actor.startswith("passkey:")


def test_a_resume_signature_works_once_and_for_one_stop(
    api: TestClient, device: SoftAuthenticator
) -> None:
    _post(api, "/api/stop")
    stop_id, credential = _signed_resume(api, device)
    body = {"stop_id": stop_id, "credential": credential}
    assert _post(api, "/api/stop/resume", body).status_code == 204
    response = _post(api, "/api/stop/resume", body)
    assert (response.status_code, response.json()) == (409, {"error": "not_stopped"})

    new = _post(api, "/api/stop").json()["stop_id"]
    response = _post(api, "/api/stop/resume", body)  # the old stop's id and signature
    assert (response.status_code, response.json()) == (409, {"error": "stale_stop"})
    response = _post(api, "/api/stop/resume", {"stop_id": new, "credential": credential})
    assert (response.status_code, response.json()) == (403, {"error": "verification_failed"})
    assert api.get("/api/stop").json()["stop_id"] == new


def test_resume_options_without_a_stop(api: TestClient, device: SoftAuthenticator) -> None:
    response = _post(api, "/api/stop/resume/options")
    assert (response.status_code, response.json()) == (409, {"error": "not_stopped"})


def test_an_approval_signature_cannot_resume(api: TestClient, device: SoftAuthenticator) -> None:
    agent = PermissionGateway(_engine(api), registry=ToolRegistry([READ_TOOL]))
    pending = agent.propose(make_proposal())
    item = {"approval_id": pending.approval_id, "operation_hash": pending.operation_hash}
    options = _post(api, "/api/approvals/options", {"items": [item]}).json()["options"]
    credential = device.login(options)
    stop_id = _post(api, "/api/stop").json()["stop_id"]
    response = _post(api, "/api/stop/resume", {"stop_id": stop_id, "credential": credential})
    assert (response.status_code, response.json()) == (403, {"error": "verification_failed"})
    # and approving while stopped is refused with its own status
    response = _post(api, "/api/approvals/approve", {"items": [item], "credential": credential})
    assert (response.status_code, response.json()) == (423, {"error": "stopped"})


@pytest.mark.parametrize(
    "body",
    [
        {"reason": "x" * 257},
        {"reason": "line\nbreak"},
        {"reason": 5},
    ],
)
def test_reasons_are_plain_text(
    api: TestClient, device: SoftAuthenticator, body: dict[str, Any]
) -> None:
    assert _post(api, "/api/stop", body).status_code == 422
    assert api.get("/api/stop").json()["stopped"] is False


@pytest.mark.parametrize("stop_id", ["x", "A" * 32, "a" * 33])
def test_resume_rejects_a_malformed_stop_id(
    api: TestClient, device: SoftAuthenticator, stop_id: str
) -> None:
    response = _post(api, "/api/stop/resume", {"stop_id": stop_id, "credential": {}})
    assert response.status_code == 422
