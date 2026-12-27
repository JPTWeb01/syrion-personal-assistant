"""The Receipts page's routes (ADR-0065): a session for all, our Origin for every POST."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.receipts.image import MAX_UPLOAD_BYTES
from syrion_runtime.receipts.service import ReceiptsService
from syrion_runtime.settings import Settings
from tests.receipts.conftest import FakeModels, photo

from .authenticator import SoftAuthenticator
from .test_api import BASE, _enroll, _login, _post

JPEG = {"origin": BASE, "content-type": "image/jpeg"}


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
def receipts(api: TestClient) -> ReceiptsService:
    service: ReceiptsService = api.app.state.receipts  # type: ignore[attr-defined]
    service._models = FakeModels()
    return service


def _upload(api: TestClient, data: bytes | None = None, headers: dict[str, str] = JPEG) -> object:
    return api.post("/api/receipts", content=photo() if data is None else data, headers=headers)


def test_everything_needs_a_session(api: TestClient, device: SoftAuthenticator) -> None:
    receipt_id = _upload(api).json()["receipt"]["id"]  # type: ignore[attr-defined]
    api.cookies.clear()
    for path in (
        "/api/receipts",
        f"/api/receipts/{receipt_id}",
        f"/api/receipts/{receipt_id}/picture",
    ):
        assert api.get(path).status_code == 401
    assert _upload(api).status_code == 401  # type: ignore[attr-defined]
    for path in (f"/api/receipts/{receipt_id}", f"/api/receipts/{receipt_id}/read"):
        assert _post(api, path).status_code == 401


def test_upload_read_correct_and_confirm(
    api: TestClient, device: SoftAuthenticator, receipts: ReceiptsService
) -> None:
    added = _upload(api)
    assert added.status_code == 200  # type: ignore[attr-defined]
    receipt = added.json()["receipt"]  # type: ignore[attr-defined]
    assert (receipt["status"], receipt["source"], receipt["currency"]) == ("waiting", "pc", "CAD")
    again = _upload(api)
    assert again.json()["duplicate"] is True  # type: ignore[attr-defined]
    listed = api.get("/api/receipts").json()
    assert listed["counts"]["waiting"] == 1
    assert listed["receipts"][0]["id"] == receipt["id"]
    assert receipts.read_waiting() == (1, None)
    read = api.get(f"/api/receipts/{receipt['id']}").json()
    assert (read["merchant"], read["total"], read["gst"]) == ("Corner Grocer", 2100, 100)
    picture = api.get(f"/api/receipts/{receipt['id']}/picture")
    assert picture.headers["content-type"] == "image/jpeg"
    assert picture.headers["cache-control"] == "no-store"
    assert picture.content[:2] == b"\xff\xd8"
    change = {**{k: read[k] for k in ("merchant", "date", "subtotal", "gst", "total")}}
    change["items"] = [{"name": "Apples", "amount": 2000}]
    saved = _post(api, f"/api/receipts/{receipt['id']}", {**change, "confirm": True})
    assert saved.status_code == 200
    assert (saved.json()["status"], saved.json()["warnings"]) == ("confirmed", [])
    assert (
        api.get("/api/receipts", params={"status": "confirmed"}).json()["counts"]["confirmed"] == 1
    )
    assert _post(api, f"/api/receipts/{receipt['id']}/read").json()["status"] == "waiting"
    assert _post(api, f"/api/receipts/{receipt['id']}/delete").status_code == 204
    assert api.get(f"/api/receipts/{receipt['id']}").status_code == 404


@pytest.mark.parametrize(
    ("data", "headers", "status", "code"),
    [
        (b"not a picture", JPEG, 415, "not_a_picture"),
        (b"", JPEG, 400, "empty"),
        (None, {"origin": BASE, "content-type": "image/gif"}, 415, "bad_type"),
        (None, {"origin": "https://evil.example", "content-type": "image/jpeg"}, 403, None),
        (None, {"content-type": "image/jpeg"}, 403, None),
    ],
)
def test_bad_uploads_are_refused(
    api: TestClient,
    device: SoftAuthenticator,
    data: bytes | None,
    headers: dict[str, str],
    status: int,
    code: str | None,
) -> None:
    refused = _upload(api, data, headers)
    assert refused.status_code == status  # type: ignore[attr-defined]
    if code:
        assert refused.json()["error"] == code  # type: ignore[attr-defined]


def test_a_picture_too_large_is_refused_from_its_length(
    api: TestClient, device: SoftAuthenticator
) -> None:
    refused = _upload(api, b"\xff" * (MAX_UPLOAD_BYTES + 1))
    assert refused.status_code == 413  # type: ignore[attr-defined]


def test_bad_corrections_are_refused(
    api: TestClient, device: SoftAuthenticator, receipts: ReceiptsService
) -> None:
    receipt_id = _upload(api).json()["receipt"]["id"]  # type: ignore[attr-defined]
    path = f"/api/receipts/{receipt_id}"
    assert _post(api, path, {"date": "2026-02-30"}).json()["error"] == "bad_date"
    for body in (
        {"total": -1},
        {"total": 10**12},
        {"currency": "cad"},
        {"payment": "bitcoin"},
        {"category": "weapons"},
        {"surprise": 1},
        {"items": [{"name": "x", "amount": 1}] * 41},
    ):
        assert _post(api, path, body).status_code == 422, body
    assert _post(api, "/api/receipts/" + "0" * 32, {}).status_code == 404
    assert api.get("/api/receipts/not-an-id").status_code == 422
    assert api.post(path, json={}).status_code == 403  # no Origin
