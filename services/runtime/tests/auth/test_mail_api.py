"""The Mail page's routes (ADR-0064): a session for all, PC only, read-only."""

from __future__ import annotations

from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.mail.service import MailService
from syrion_runtime.settings import Settings
from tests.mail.conftest import PHISH_RAW, FakeGoogle, FakeModels, raw_message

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
def mail(api: TestClient) -> tuple[MailService, FakeGoogle]:
    """The runtime's Mail service, reading a fake Gmail with fake local models."""
    service: MailService = api.app.state.mail  # type: ignore[attr-defined]
    fake = FakeGoogle()
    service._google_transport, service._gmail_transport = fake.transports()
    service._models = FakeModels()
    return service, fake


def test_everything_needs_a_session(api: TestClient, device: SoftAuthenticator) -> None:
    assert api.post("/api/mail/check").status_code == 403  # not same-origin
    api.cookies.clear()
    for path in ("/api/mail", "/api/mail/messages", "/api/mail/messages/a1"):
        assert api.get(path).status_code == 401
    assert _post(api, "/api/mail/check").status_code == 401


def test_not_connected_at_first(api: TestClient, device: SoftAuthenticator) -> None:
    status = api.get("/api/mail").json()
    assert (status["connected"], status["address"], status["source_on"]) == (False, None, False)
    assert status["counts"]["total"] == 0
    checked = _post(api, "/api/mail/check")
    assert checked.status_code == 200
    assert (checked.json()["ok"], checked.json()["code"]) == (False, "source_off")
    assert checked.json()["message"] == "the Mail source is off"


def test_check_list_and_read(
    api: TestClient,
    device: SoftAuthenticator,
    mail: tuple[MailService, FakeGoogle],
    secret_store: object,
) -> None:
    from syrion_runtime.mail import google as g
    from syrion_runtime.mail.store import ADDRESS_KEY
    from tests.mail.conftest import CLIENT, DECOY, REFRESH

    service, fake = mail
    g.save_sign_in(secret_store, g.SignIn(CLIENT, REFRESH))  # type: ignore[arg-type]
    service.store.put_meta(ADDRESS_KEY, DECOY)
    api.app.state.sources.enable_at_pc("mail")  # type: ignore[attr-defined]
    fake.add(raw_message("a1", html='<p>Menu</p><a href="https://evil.example/x">menu</a>'))
    fake.add(PHISH_RAW)
    checked = _post(api, "/api/mail/check")
    assert checked.status_code == 200, checked.text
    assert (checked.json()["new"], checked.json()["suspicious"]) == (2, 1)
    assert _post(api, "/api/mail/check").status_code == 429  # once a minute

    listed = api.get("/api/mail/messages").json()["messages"]
    assert {m["id"] for m in listed} == {"a1", "c3"}
    assert "text" not in listed[0]
    suspicious = api.get("/api/mail/messages", params={"verdict": "suspicious"}).json()
    assert [m["id"] for m in suspicious["messages"]] == ["c3"]
    found = api.get("/api/mail/messages", params={"q": "locked"}).json()["messages"]
    assert [m["id"] for m in found] == ["c3"]
    assert api.get("/api/mail/messages", params={"verdict": "nope"}).status_code == 422

    one = api.get("/api/mail/messages/a1").json()
    assert one["links"] == [
        {"text": "menu", "url": "https://evil.example/x", "host": "evil.example"}
    ]
    assert api.get("/api/mail/messages/ffff").status_code == 404
    assert api.get("/api/mail/messages/..%2Fx").status_code in (404, 422)
    status = api.get("/api/mail").json()
    assert (status["connected"], status["address"], status["counts"]["total"]) == (True, DECOY, 2)

    api.app.state.brief.permission.enable_at_pc("mail")  # type: ignore[attr-defined]
    brief = _post(api, "/api/brief/refresh")
    assert brief.status_code == 200, brief.text
    mail = brief.json()["mail"]
    assert (mail["state"], mail["total"], mail["suspicious"]) == ("ok", 2, 1)
    assert [item["id"] for item in mail["items"]] == ["a1"]  # the fake model: needs a reply
