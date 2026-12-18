"""Macro settings (ADR-0057): a session for all, a passkey to add, nothing during a stop."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.settings import Settings
from syrion_runtime.tools.apps import AppsStore

from .authenticator import SoftAuthenticator
from .test_api import BASE, _enroll, _login, _post

CHROME = "C:/Program Files/Google/Chrome/Application/chrome.exe"


@pytest.fixture
def api(settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(settings), base_url=BASE) as client:
        store: AppsStore = client.app.state.apps  # type: ignore[attr-defined]
        store._browsers = lambda: {"chrome": CHROME}  # no registry in tests
        yield client


@pytest.fixture
def device(api: TestClient) -> SoftAuthenticator:
    device = SoftAuthenticator()
    _enroll(api, device)
    assert _login(api, device).status_code == 200
    return device


@pytest.fixture
def program(tmp_path: Path) -> Path:
    path = tmp_path / "Code.exe"
    path.write_bytes(b"MZ")
    return path


def _add(api: TestClient, device: SoftAuthenticator, body: dict[str, str]) -> Any:
    options = _post(api, "/api/apps/add/options", body)
    assert options.status_code == 200, options.text
    credential = device.login(options.json()["options"])
    return _post(api, "/api/apps/add", {**body, "credential": credential})


def test_everything_needs_a_session(api: TestClient, device: SoftAuthenticator) -> None:
    body = {"name": "a", "kind": "site", "target": "a.com"}
    assert api.post("/api/apps/add/options", json=body).status_code == 403  # not same-origin
    api.cookies.clear()
    assert api.get("/api/apps").status_code == 401
    assert api.get("/api/apps/shortcuts").status_code == 401
    assert _post(api, "/api/apps/add/options", body).status_code == 401
    assert _post(api, "/api/apps/remove", {"name": "a"}).status_code == 401
    assert _post(api, "/api/apps/browser", {"browser": "chrome"}).status_code == 401


def test_add_an_app_and_a_site_choose_a_browser_and_remove(
    api: TestClient, device: SoftAuthenticator, program: Path
) -> None:
    listed = api.get("/api/apps").json()
    assert listed["apps"] == []
    assert listed["browser"] == "default"
    assert [b["id"] for b in listed["browsers"]] == ["default", "chrome"]

    app = _add(api, device, {"name": "VS Code", "kind": "app", "target": f'"{program}"'})
    assert app.status_code == 200, app.text
    assert app.json() == {
        "name": "VS Code",
        "kind": "app",
        "target": str(program.resolve()),
        "found": True,
    }
    site = _add(api, device, {"name": "YouTube", "kind": "site", "target": "youtube.com"})
    assert site.json()["target"] == "https://youtube.com"

    assert _post(api, "/api/apps/browser", {"browser": "chrome"}).status_code == 204
    refused = _post(api, "/api/apps/browser", {"browser": "firefox"})
    assert (refused.status_code, refused.json()) == (400, {"error": "no_browser"})
    assert _post(api, "/api/apps/browser", {"browser": "opera"}).status_code == 422

    listed = api.get("/api/apps").json()
    assert [a["name"] for a in listed["apps"]] == ["VS Code", "YouTube"]
    assert listed["browser"] == "chrome"

    assert _post(api, "/api/apps/remove", {"name": "vs code"}).status_code == 204
    missing = _post(api, "/api/apps/remove", {"name": "vs code"})
    assert (missing.status_code, missing.json()) == (404, {"error": "not_listed"})
    assert [a["name"] for a in api.get("/api/apps").json()["apps"]] == ["YouTube"]


def test_add_refusals(api: TestClient, device: SoftAuthenticator, tmp_path: Path) -> None:
    for body, code in (
        ({"name": "x", "kind": "site", "target": "file:///C:/x.exe"}, "not_web"),
        ({"name": "x", "kind": "app", "target": "Code.exe"}, "not_absolute"),
        ({"name": "x", "kind": "app", "target": str(tmp_path / "gone.exe")}, "not_found"),
        ({"name": "x", "kind": "app", "target": str(tmp_path)}, "not_a_program"),
    ):
        refused = _post(api, "/api/apps/add/options", body)
        assert (refused.status_code, refused.json()) == (400, {"error": code}), body
    # A passkey answer without a prompt from this runtime adds nothing.
    stray = _post(
        api,
        "/api/apps/add",
        {"name": "x", "kind": "site", "target": "a.com", "credential": {}},
    )
    assert (stray.status_code, stray.json()) == (409, {"error": "no_challenge"})
    # The answer has to be for the entry it was asked for.
    options = _post(api, "/api/apps/add/options", {"name": "x", "kind": "site", "target": "a.com"})
    credential = device.login(options.json()["options"])
    swapped = _post(
        api,
        "/api/apps/add",
        {"name": "x", "kind": "site", "target": "evil.com", "credential": credential},
    )
    assert (swapped.status_code, swapped.json()) == (403, {"error": "verification_failed"})
    assert api.get("/api/apps").json()["apps"] == []


def test_the_stop_refuses_adding(api: TestClient, device: SoftAuthenticator) -> None:
    assert _post(api, "/api/stop", {"reason": "test"}).status_code in (200, 201)
    body = {"name": "x", "kind": "site", "target": "a.com"}
    refused = _post(api, "/api/apps/add/options", body)
    assert (refused.status_code, refused.json()) == (423, {"error": "stopped"})


def test_shortcuts_are_listed(api: TestClient, device: SoftAuthenticator) -> None:
    shortcuts = api.get("/api/apps/shortcuts")
    assert shortcuts.status_code == 200
    assert isinstance(shortcuts.json()["shortcuts"], list)


def test_add_a_document_and_a_folder(
    api: TestClient, device: SoftAuthenticator, tmp_path: Path
) -> None:
    resume = tmp_path / "Resume.pdf"
    resume.write_bytes(b"%PDF")
    added = _add(api, device, {"name": "Resume", "kind": "file", "target": str(resume)})
    assert (added.json()["kind"], added.json()["found"]) == ("file", True)
    folder = _add(api, device, {"name": "Work", "kind": "file", "target": str(tmp_path)})
    assert folder.json()["kind"] == "folder"
    script = tmp_path / "run.bat"
    script.write_bytes(b"@echo")
    refused = _post(
        api, "/api/apps/add/options", {"name": "Run", "kind": "file", "target": str(script)}
    )
    assert (refused.status_code, refused.json()) == (400, {"error": "not_a_document"})
