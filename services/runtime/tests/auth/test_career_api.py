"""The Applications page's socket and status (ADR-0041)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from syrion_runtime.api.app import create_app
from syrion_runtime.settings import Settings
from syrion_runtime.tools.vault import VaultStore

from .authenticator import SoftAuthenticator
from .test_api import BASE, _enroll, _login
from .test_notes_api import _approve, _card

WS = BASE.replace("http", "ws", 1) + "/api/career/ws"
ORIGIN = {"origin": BASE}
FOLDER = "02_Areas/Career/Applications"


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
    (root / "02_Areas" / "Career" / "Applications").mkdir(parents=True)
    vaults: VaultStore = api.app.state.vaults  # type: ignore[attr-defined]
    vaults.set(root)
    return root


def test_status_needs_a_session(api: TestClient) -> None:
    assert api.get("/api/career").status_code == 401


def test_status_before_a_load(api: TestClient, device: SoftAuthenticator, vault: Path) -> None:
    body = api.get("/api/career").json()
    assert body == {
        "vault": True,
        "enabled": True,
        "folder": FOLDER,
        "folder_ready": True,
        "statuses": ["applied", "interview", "offer", "rejected", "withdrawn"],
        "follow_up_days": 14,
        "applications": None,
        "more": False,
    }


def test_status_without_the_folder(api: TestClient, device: SoftAuthenticator, vault: Path) -> None:
    (vault / "02_Areas" / "Career" / "Applications").rmdir()
    assert api.get("/api/career").json()["folder_ready"] is False
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "read"})
        assert ws.receive_json() == {
            "type": "refused",
            "code": "no_career_folder",
            "detail": f"create the {FOLDER} folder first",
        }


def test_the_socket_needs_a_session_and_the_origin(api: TestClient, vault: Path) -> None:
    with pytest.raises(WebSocketDisconnect), api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.receive_json()


def test_the_socket_refuses_another_origin(api: TestClient, device: SoftAuthenticator) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        api.websocket_connect(WS, headers={"origin": "https://evil.example"}) as ws,
    ):
        ws.receive_json()


def test_log_load_and_change_a_status(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    folder = vault / "02_Areas" / "Career" / "Applications"
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(
            ws,
            {
                "type": "log",
                "company": "Initech",
                "role": "Python Developer",
                "link": "https://jobs.example/1",
                "score": 77,
                "job_id": "job-7",
            },
        )
        assert card["approval"]["tool"] == "obsidian.create_note"
        assert card["approval"]["agent_id"] == "career"
        _approve(api, device, card)
        assert ws.receive_json()["type"] == "result"
        assert (folder / "Initech - Python Developer.md").is_file()

        card = _card(ws, {"type": "read"})
        assert card["approval"]["tool"] == "career.read_applications"
        _approve(api, device, card)
        result = ws.receive_json()
        assert result["type"] == "result"
        (item,) = result["result"]["applications"]
        assert item["company"] == "Initech"
        assert item["applied"] == date.today().isoformat()
        assert "kept" not in item

        card = _card(ws, {"type": "status", "path": item["path"], "status": "interview"})
        assert card["approval"]["tool"] == "obsidian.edit_note"
        _approve(api, device, card)
        assert ws.receive_json()["type"] == "result"

        ws.send_json({"type": "log", "company": "Initech", "role": "Python Developer"})
        refused = ws.receive_json()
        assert (refused["type"], refused["code"]) == ("refused", "exists")
        ws.send_json({"type": "log", "company": "Initech", "role": "Other", "job_id": "job-7"})
        assert ws.receive_json()["code"] == "already_logged"

    text = (folder / "Initech - Python Developer.md").read_text(encoding="utf-8")
    assert "status: interview" in text
    shown = api.get("/api/career").json()["applications"]
    assert [(a["company"], a["status"]) for a in shown] == [("Initech", "interview")]


def test_bad_frames(api: TestClient, device: SoftAuthenticator, vault: Path) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "status", "path": "x.md", "status": "hired"})
        assert ws.receive_json() == {"type": "error", "code": "invalid_frame"}
        ws.send_json({"type": "log", "company": "A", "role": "B", "link": "http://x"})
        assert ws.receive_json()["code"] == "invalid_link"
        ws.send_json({"type": "status", "path": "x.md", "status": "offer"})
        assert ws.receive_json()["code"] == "not_loaded"
        ws.send_json({"type": "edit", "path": "x.md", "edits": []})
        assert ws.receive_json() == {"type": "error", "code": "invalid_frame"}
