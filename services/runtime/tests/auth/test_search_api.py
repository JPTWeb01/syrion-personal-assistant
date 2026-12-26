"""Settings -> Sources -> Chat search routes (ADR-0033)."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.search.service import ChatSearch
from syrion_runtime.settings import Settings
from syrion_runtime.tools.vault import VaultStore

from .authenticator import SoftAuthenticator
from .test_api import BASE, JSON_ORIGIN, _enroll, _login, _post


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
def vault(api: TestClient, tmp_path: Path) -> Path:
    root = Path(os.path.realpath(tmp_path)) / "vault"
    (root / "Recipes").mkdir(parents=True)
    (root / "Recipes" / "Adobo.md").write_text("# Adobo\nvinegar and garlic\n", encoding="utf-8")
    vaults: VaultStore = api.app.state.vaults  # type: ignore[attr-defined]
    vaults.set(root)
    return root


def _search(api: TestClient) -> ChatSearch:
    search: ChatSearch = api.app.state.search  # type: ignore[attr-defined]
    return search


def _status(api: TestClient) -> dict[str, Any]:
    response = api.get("/api/search")
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


def _on(api: TestClient) -> dict[str, bool]:
    return {s["name"]: s["on"] for s in _status(api)["switches"]}


def _enable(api: TestClient, device: SoftAuthenticator, name: str) -> int:
    options = _post(api, f"/api/search/{name}/enable/options").json()
    credential = device.login(options["options"])
    return _post(api, f"/api/search/{name}/enable", {"credential": credential}).status_code


def test_everything_is_off_until_the_owner_turns_it_on(
    api: TestClient, device: SoftAuthenticator
) -> None:
    status = _status(api)
    assert _on(api) == {
        "vault": False,
        "chats": False,
        "jobs": False,
        "code": False,
        "mail": False,
        "phone": False,
    }
    assert status["index"]["passages"] == 0
    assert status["index"]["embedding_model"] == "nomic-embed-text"


def test_routes_need_a_session_and_the_origin(api: TestClient, device: SoftAuthenticator) -> None:
    assert api.post("/api/search/vault/disable", json={}).status_code == 403  # no Origin
    api.cookies.clear()
    assert api.get("/api/search").status_code == 401
    assert _post(api, "/api/search/vault/enable/options").status_code == 401


def test_turning_vault_search_on_takes_a_passkey_and_lasts_90_days(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    assert _post(api, "/api/search/vault/enable", {"credential": {}}).status_code == 403
    assert _enable(api, device, "vault") == 204
    switch = next(s for s in _status(api)["switches"] if s["name"] == "vault")
    assert switch["on"] is True
    assert 89 * 86400 < switch["until"] - _now() <= 90 * 86400
    _search(api).indexer.run_pass()
    index = _status(api)["index"]
    assert (index["notes"], index["passages"]) == (1, 1)
    # Off takes only the session, and the next pass forgets the notes.
    assert _post(api, "/api/search/vault/disable").status_code == 204
    _search(api).indexer.run_pass()
    assert _status(api)["index"]["notes"] == 0


def test_errors(api: TestClient, device: SoftAuthenticator, vault: Path) -> None:
    unknown = _post(api, "/api/search/email/enable/options")
    assert (unknown.status_code, unknown.json()) == (404, {"error": "unknown_switch"})
    assert _post(api, "/api/sources/vault/disable").status_code == 204
    off = _post(api, "/api/search/vault/enable/options")
    assert (off.status_code, off.json()) == (409, {"error": "source_off"})
    assert _enable(api, device, "chats") == 204
    again = _post(api, "/api/search/chats/enable/options")
    assert (again.status_code, again.json()) == (409, {"error": "already_on"})


def test_rebuild_forgets_and_starts_over(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    assert _enable(api, device, "vault") == 204
    _search(api).indexer.run_pass()
    assert _post(api, "/api/search/rebuild").status_code == 204
    assert _status(api)["index"]["passages"] == 0
    _search(api).indexer.run_pass()
    assert _status(api)["index"]["passages"] == 1


def test_nothing_turns_on_or_rebuilds_during_an_emergency_stop(
    api: TestClient, device: SoftAuthenticator
) -> None:
    assert api.post("/api/stop", json={}, headers=JSON_ORIGIN).status_code in (200, 201, 204)
    refused = _post(api, "/api/search/chats/enable/options")
    assert (refused.status_code, refused.json()) == (423, {"error": "stopped"})
    assert _post(api, "/api/search/rebuild").status_code == 423


def _now() -> int:
    return int(time.time())
