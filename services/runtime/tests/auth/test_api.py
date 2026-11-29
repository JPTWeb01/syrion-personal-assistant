"""The passkey, session and audit endpoints over HTTP."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.api.dashboard import API_CSP
from syrion_runtime.auth import PasskeyAuth
from syrion_runtime.auth.service import MAX_FAILURES, SESSION_MAX
from syrion_runtime.settings import Settings

from .authenticator import SoftAuthenticator

BASE = "http://localhost:8765"
JSON_ORIGIN = {"origin": BASE}


@pytest.fixture
def api(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=BASE) as client:
        yield client


def _auth(client: TestClient) -> PasskeyAuth:
    auth: PasskeyAuth = client.app.state.auth  # type: ignore[attr-defined]
    return auth


def _post(client: TestClient, path: str, body: dict[str, Any] | None = None) -> Any:
    return client.post(path, json=body or {}, headers=JSON_ORIGIN)


def _enroll(client: TestClient, device: SoftAuthenticator, label: str = "Laptop") -> str:
    code = _auth(client).create_enrollment().code
    options = _post(client, "/api/auth/enroll/options", {"code": code})
    assert options.status_code == 200, options.text
    ceremony = options.json()
    verify = _post(
        client,
        "/api/auth/enroll/verify",
        {
            "challenge_id": ceremony["challenge_id"],
            "credential": device.register(ceremony["options"]),
            "label": label,
        },
    )
    assert verify.status_code == 200, verify.text
    passkey_id: str = verify.json()["id"]
    return passkey_id


def _login(client: TestClient, device: SoftAuthenticator) -> Any:
    ceremony = _post(client, "/api/auth/login/options").json()
    return _post(
        client,
        "/api/auth/login/verify",
        {"challenge_id": ceremony["challenge_id"], "credential": device.login(ceremony["options"])},
    )


def test_enroll_log_in_and_out(api: TestClient) -> None:
    device = SoftAuthenticator()
    passkey_id = _enroll(api, device)
    response = _login(api, device)
    assert response.status_code == 200
    assert response.json()["passkey_id"] == passkey_id
    cookie = response.headers["set-cookie"]
    assert cookie.startswith("syrion_session=")
    for attribute in ("HttpOnly", "SameSite=strict", "Path=/api", f"Max-Age={SESSION_MAX}"):
        assert attribute.lower() in cookie.lower()
    assert "domain" not in cookie.lower()

    session = api.get("/api/auth/session")
    assert session.status_code == 200
    assert session.json()["passkey_label"] == "Laptop"

    logout = _post(api, "/api/auth/logout")
    assert logout.status_code == 204
    assert 'syrion_session=""' in logout.headers["set-cookie"]
    assert api.get("/api/auth/session").status_code == 401


def test_the_token_is_never_in_a_response_body(api: TestClient) -> None:
    device = SoftAuthenticator()
    _enroll(api, device)
    response = _login(api, device)
    token = response.cookies["syrion_session"]
    assert token not in response.text
    assert token not in api.get("/api/audit").text


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/auth/session"),
        ("GET", "/api/passkeys"),
        ("GET", "/api/audit"),
        ("GET", "/api/audit/verify"),
        ("GET", "/api/system/status"),
        ("GET", "/api/chat/conversations"),
        ("GET", "/api/chat/conversations/" + "0" * 32),
        ("POST", "/api/chat/conversations/" + "0" * 32 + "/delete"),
        ("POST", "/api/chat/conversations/delete-all"),
        ("POST", "/api/passkeys/" + "0" * 32 + "/revoke"),
    ],
)
def test_protected_routes_need_a_session(api: TestClient, method: str, path: str) -> None:
    response = api.request(method, path, json={}, headers=JSON_ORIGIN)
    assert response.status_code == 401
    assert response.json() == {"error": "unauthenticated"}


def test_a_forged_cookie_is_refused_and_cleared(api: TestClient) -> None:
    _enroll(api, SoftAuthenticator())
    api.cookies.set("syrion_session", "forged-token")
    response = api.get("/api/auth/session")
    assert response.status_code == 401
    assert 'syrion_session=""' in response.headers["set-cookie"]


@pytest.mark.parametrize(
    "headers",
    [{}, {"origin": "null"}],
    ids=["no-origin", "null-origin"],
)
def test_posts_need_our_origin(api: TestClient, headers: dict[str, str]) -> None:
    response = api.post("/api/auth/login/options", json={}, headers=headers)
    assert response.status_code == 403
    assert response.json()["error"] in {"invalid_origin"}


def test_a_foreign_origin_is_stopped_before_routing(api: TestClient) -> None:
    response = api.post(
        "/api/auth/login/options", json={}, headers={"origin": "http://evil.example"}
    )
    assert response.status_code == 403
    assert response.json() == {"error": "invalid_origin"}


@pytest.mark.parametrize(
    "content_type", ["text/plain", "application/x-www-form-urlencoded", "multipart/form-data"]
)
def test_posts_must_be_json(api: TestClient, content_type: str) -> None:
    response = api.post(
        "/api/auth/login/options",
        content=b"{}",
        headers={**JSON_ORIGIN, "content-type": content_type},
    )
    assert response.status_code == 400
    assert response.json() == {"error": "invalid_request"}


def test_large_bodies_are_refused(api: TestClient) -> None:
    response = api.post(
        "/api/auth/login/verify",
        json={"challenge_id": "0" * 32, "credential": {"pad": "x" * 70_000}},
        headers=JSON_ORIGIN,
    )
    assert response.status_code == 400
    assert response.json() == {"error": "invalid_request"}


def test_a_wrong_code_gets_a_plain_error(api: TestClient) -> None:
    response = _post(api, "/api/auth/enroll/options", {"code": "AAAAA-AAAAA"})
    assert response.status_code == 400
    assert response.json() == {"error": "invalid_code"}


def test_a_passkey_from_127_0_0_1_is_refused(settings: Settings) -> None:
    """The RP ID is ``localhost``; a ceremony claiming the 127.0.0.1 origin must fail."""
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8765") as client:
        device = SoftAuthenticator(origin="http://127.0.0.1:8765")
        code = _auth(client).create_enrollment().code
        headers = {"origin": "http://127.0.0.1:8765"}
        ceremony = client.post(
            "/api/auth/enroll/options", json={"code": code}, headers=headers
        ).json()
        response = client.post(
            "/api/auth/enroll/verify",
            json={
                "challenge_id": ceremony["challenge_id"],
                "credential": device.register(ceremony["options"]),
                "label": "Laptop",
            },
            headers=headers,
        )
        assert response.json() == {"error": "verification_failed"}


def test_failures_are_rate_limited(api: TestClient) -> None:
    for _ in range(MAX_FAILURES):
        _post(api, "/api/auth/enroll/options", {"code": "AAAAA-AAAAA"})
    response = _post(api, "/api/auth/login/options")
    assert response.status_code == 429
    assert response.json() == {"error": "rate_limited"}


def test_passkeys_list_and_revoke(api: TestClient) -> None:
    laptop, phone = SoftAuthenticator(), SoftAuthenticator()
    laptop_id = _enroll(api, laptop, "Laptop")
    phone_id = _enroll(api, phone, "Phone")
    _login(api, laptop)
    listed = {p["id"]: p for p in api.get("/api/passkeys").json()}
    assert listed[laptop_id]["current"] is True
    assert listed[phone_id]["current"] is False

    revoked = _post(api, f"/api/passkeys/{phone_id}/revoke")
    assert revoked.json() == {"sessions_ended": 0}
    last = _post(api, f"/api/passkeys/{laptop_id}/revoke")
    assert last.status_code == 409
    assert last.json() == {"error": "last_passkey"}
    missing = _post(api, "/api/passkeys/" + "f" * 32 + "/revoke")
    assert missing.status_code == 404


def test_revoking_your_own_passkey_signs_you_out(api: TestClient) -> None:
    laptop, phone = SoftAuthenticator(), SoftAuthenticator()
    laptop_id = _enroll(api, laptop)
    _enroll(api, phone)
    _login(api, laptop)
    response = _post(api, f"/api/passkeys/{laptop_id}/revoke")
    assert response.json() == {"sessions_ended": 1}
    assert 'syrion_session=""' in response.headers["set-cookie"]
    assert api.get("/api/auth/session").status_code == 401


def test_audit_pages_newest_first(api: TestClient) -> None:
    device = SoftAuthenticator()
    _enroll(api, device)
    _login(api, device)
    for _ in range(3):
        _post(api, "/api/auth/enroll/options", {"code": "AAAAA-AAAAA"})
    first = api.get("/api/audit", params={"limit": 2}).json()
    seqs = [e["seq"] for e in first["events"]]
    assert seqs == [6, 5]
    assert first["next_before"] == 5
    rest = api.get("/api/audit", params={"before": first["next_before"], "limit": 10}).json()
    assert [e["seq"] for e in rest["events"]] == [4, 3, 2, 1]
    assert rest["next_before"] is None
    assert rest["events"][-1]["type"] == "auth.enrollment_created"
    assert first["events"][0]["data"] == {"code": "invalid_code"}


@pytest.mark.parametrize("params", [{"limit": 0}, {"limit": 101}, {"before": 1}])
def test_audit_paging_is_bounded(api: TestClient, params: dict[str, int]) -> None:
    device = SoftAuthenticator()
    _enroll(api, device)
    _login(api, device)
    assert api.get("/api/audit", params=params).status_code == 422


def test_audit_verify(api: TestClient) -> None:
    device = SoftAuthenticator()
    _enroll(api, device)
    _login(api, device)
    result = api.get("/api/audit/verify").json()
    assert result["status"] == "ok"
    assert result["count"] == result["head_seq"] == 3
    assert len(result["head_hash"]) == 64


def test_api_responses_carry_security_headers(api: TestClient) -> None:
    response = api.get("/api/health")
    assert response.headers["content-security-policy"] == API_CSP
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["cache-control"] == "no-store"
