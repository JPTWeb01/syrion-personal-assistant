"""The Notes page's socket and the Sources routes (ADR-0029)."""

from __future__ import annotations

import os
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from syrion_runtime.api.app import create_app
from syrion_runtime.gateway import ApprovalStatus, PermissionGateway
from syrion_runtime.settings import Settings
from syrion_runtime.tools.vault import VaultStore

from .authenticator import SoftAuthenticator
from .test_api import BASE, JSON_ORIGIN, _enroll, _login, _post

WS = BASE.replace("http", "ws", 1) + "/api/notes/ws"
ORIGIN = {"origin": BASE}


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
    (root / "03_Projects").mkdir(parents=True)
    (root / "03_Projects" / "Syrion.md").write_text("# Syrion\nPhase 6a\n", encoding="utf-8")
    (root / "03_Projects" / "Keys.md").write_text("password: hunter2\nPhase\n", encoding="utf-8")
    vaults: VaultStore = api.app.state.vaults  # type: ignore[attr-defined]
    vaults.set(root)
    return root


def _gateway(api: TestClient) -> PermissionGateway:
    gateway: PermissionGateway = api.app.state.gateway  # type: ignore[attr-defined]
    return gateway


def _approve(api: TestClient, device: SoftAuthenticator, frame: dict[str, Any]) -> None:
    item = frame["approval"]
    selection = [{"approval_id": item["approval_id"], "operation_hash": item["operation_hash"]}]
    options = _post(api, "/api/approvals/options", {"items": selection}).json()
    body = {"items": selection, "credential": device.login(options["options"])}
    assert _post(api, "/api/approvals/approve", body).status_code == 200


def _card(ws: WebSocketTestSession, frame: dict[str, Any]) -> dict[str, Any]:
    ws.send_json(frame)
    reply: dict[str, Any] = ws.receive_json()
    assert reply["type"] == "approval_needed", reply
    return reply


def _status(api: TestClient, approval_id: str) -> ApprovalStatus:
    deadline = time.monotonic() + 5
    while True:
        record = _gateway(api).get(approval_id)
        assert record is not None
        if record.status is not ApprovalStatus.PENDING or time.monotonic() > deadline:
            return record.status
        time.sleep(0.01)


# -- the vault's status -----------------------------------------------------------------------


def test_notes_status_needs_a_session(api: TestClient) -> None:
    assert api.get("/api/notes").status_code == 401


def test_notes_status(api: TestClient, device: SoftAuthenticator, vault: Path) -> None:
    assert api.get("/api/notes").json() == {"vault": str(vault), "enabled": True}


# -- the socket -------------------------------------------------------------------------------


def test_the_socket_needs_a_session_and_the_origin(api: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect), api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.receive_json()


def test_the_socket_refuses_another_origin(api: TestClient, device: SoftAuthenticator) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        api.websocket_connect(WS, headers={"origin": "https://evil.example"}) as ws,
    ):
        ws.receive_json()


def test_open_a_note_after_approval(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "open", "path": "03_Projects/Syrion.md"})
        assert card["approval"]["tool"] == "obsidian.read_note"
        assert card["approval"]["agent_id"] == "notes"
        _approve(api, device, card)
        result = ws.receive_json()
    assert result["type"] == "result"
    assert result["tool"] == "obsidian.read_note"
    assert "Phase 6a" in result["result"]["text"]


def test_search_after_approval_skips_restricted_notes(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "search", "query": "phase", "folder": ""})
        _approve(api, device, card)
        result = ws.receive_json()
    paths = [r["path"] for r in result["result"]["results"]]
    assert paths == ["03_Projects/Syrion.md"]
    assert "hunter2" not in repr(result)


def test_a_restricted_note_is_refused_after_approval_without_its_text(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "open", "path": "03_Projects/Keys.md"})
        _approve(api, device, card)
        result = ws.receive_json()
    assert result == {"type": "refused", "code": "restricted", "detail": ""}


def test_refusals_before_a_card(api: TestClient, device: SoftAuthenticator, vault: Path) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "open", "path": "../outside.md"})
        assert ws.receive_json()["code"] == "invalid_path"
        ws.send_json({"type": "open", "path": "03_Projects/missing.md"})
        assert ws.receive_json()["code"] == "not_found"
        ws.send_json({"type": "delete", "path": "x"})
        assert ws.receive_json() == {"type": "error", "code": "invalid_frame"}
    assert _gateway(api).list_pending() == []


def test_one_card_at_a_time_and_cancel(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "open", "path": "03_Projects/Syrion.md"})
        ws.send_json({"type": "search", "query": "x"})
        assert ws.receive_json() == {"type": "error", "code": "busy"}
        ws.send_json({"type": "cancel"})
        ended = ws.receive_json()
    assert ended["type"] == "ended"
    assert ended["status"] == "cancelled"
    assert _status(api, card["approval"]["approval_id"]) is ApprovalStatus.CANCELLED


def test_a_denied_card_ends(api: TestClient, device: SoftAuthenticator, vault: Path) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "open", "path": "03_Projects/Syrion.md"})
        item = card["approval"]
        response = _post(
            api,
            f"/api/approvals/{item['approval_id']}/deny",
            {"operation_hash": item["operation_hash"]},
        )
        assert response.status_code == 204
        ended = ws.receive_json()
    assert ended == {"type": "ended", "approval_id": item["approval_id"], "status": "denied"}


def test_closing_the_page_cancels_the_card(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "open", "path": "03_Projects/Syrion.md"})
    assert _status(api, card["approval"]["approval_id"]) is ApprovalStatus.CANCELLED


def test_switched_off_nothing_is_proposed(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    assert _post(api, "/api/sources/vault/disable").status_code == 204
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "open", "path": "03_Projects/Syrion.md"})
        assert ws.receive_json()["code"] == "source_off"


# -- writing (ADR-0030) -----------------------------------------------------------------------


def _sha(path: Path) -> str:
    import hashlib

    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_create_a_note_after_approval(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "create", "path": "03_Projects/New.md", "text": "# New\n"})
        assert card["approval"]["tool"] == "obsidian.create_note"
        assert card["approval"]["risk_tier"] == "R1"
        _approve(api, device, card)
        result = ws.receive_json()
    assert result["type"] == "result"
    assert (vault / "03_Projects" / "New.md").read_text(encoding="utf-8") == "# New\n"


def test_edit_a_note_after_approval_with_a_backup(
    api: TestClient, device: SoftAuthenticator, vault: Path, settings: Settings
) -> None:
    note = vault / "03_Projects" / "Syrion.md"
    frame = {
        "type": "edit",
        "path": "03_Projects/Syrion.md",
        "sha256": _sha(note),
        "edits": [{"old": "Phase 6a", "new": "Phase 6b"}],
    }
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, frame)
        assert card["approval"]["params"]["edits"] == frame["edits"]
        _approve(api, device, card)
        result = ws.receive_json()
    assert result["type"] == "result", result
    assert note.read_text(encoding="utf-8") == "# Syrion\nPhase 6b\n"
    backup = settings.data_dir / "note-backups" / f"{result['result']['backup']}.md"
    assert backup.read_text(encoding="utf-8") == "# Syrion\nPhase 6a\n"


def test_move_a_note_after_approval(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        frame = {"type": "move", "path": "03_Projects/Syrion.md", "to": "03_Projects/S.md"}
        card = _card(ws, frame)
        _approve(api, device, card)
        result = ws.receive_json()
    assert result["type"] == "result"
    assert (vault / "03_Projects" / "S.md").exists()
    assert not (vault / "03_Projects" / "Syrion.md").exists()


def test_write_refusals_before_a_card(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "create", "path": "03_Projects/Syrion.md", "text": "x"})
        assert ws.receive_json()["code"] == "exists"
        ws.send_json({"type": "create", "path": "99_Restricted/a.md", "text": "x"})
        assert ws.receive_json()["code"] == "restricted"
        bad_hash = {"type": "edit", "path": "03_Projects/Syrion.md", "sha256": "x", "edits": []}
        ws.send_json(bad_hash)
        assert ws.receive_json() == {"type": "error", "code": "invalid_frame"}
    assert _gateway(api).list_pending() == []


# -- sources ----------------------------------------------------------------------------------


def _sources(api: TestClient) -> dict[str, bool]:
    return {s["name"]: s["enabled"] for s in api.get("/api/sources").json()}


def test_sources_need_a_session_and_the_origin(api: TestClient, device: SoftAuthenticator) -> None:
    assert api.post("/api/sources/groq/disable", json={}).status_code == 403  # no Origin
    api.cookies.clear()
    assert api.get("/api/sources").status_code == 401
    assert _post(api, "/api/sources/groq/disable").status_code == 401


def test_switch_a_cloud_provider_off_and_back_on_with_a_passkey(
    api: TestClient, device: SoftAuthenticator
) -> None:
    assert _sources(api) == {
        "vault": True,
        "jobs": True,
        "groq": True,
        "gemini": True,
        "chatgpt": False,
        "claude": False,
    }
    assert _post(api, "/api/sources/groq/disable").status_code == 204
    assert _sources(api)["groq"] is False
    models = api.get("/api/system/status").json()["models"]
    assert all(m["switched_off"] == (m["provider"] == "groq") for m in models)
    # On again: a fresh assertion over this source's challenge.
    options = _post(api, "/api/sources/groq/enable/options").json()
    assert _post(api, "/api/sources/groq/enable", {"credential": {}}).status_code == 403
    credential = device.login(options["options"])
    assert _post(api, "/api/sources/groq/enable", {"credential": credential}).status_code == 204
    assert _sources(api)["groq"] is True
    # The same assertion can't be used again.
    assert _post(api, "/api/sources/groq/disable").status_code == 204
    replay = _post(api, "/api/sources/groq/enable", {"credential": credential})
    assert replay.status_code == 403
    assert _sources(api)["groq"] is False


def test_imported_chats_start_off_and_turn_on_with_a_passkey(
    api: TestClient, device: SoftAuthenticator
) -> None:
    options = _post(api, "/api/sources/claude/enable/options").json()
    credential = device.login(options["options"])
    assert _post(api, "/api/sources/claude/enable", {"credential": credential}).status_code == 204
    assert _sources(api)["claude"] is True
    assert _sources(api)["chatgpt"] is False
    assert _post(api, "/api/sources/claude/disable").status_code == 204
    replay = _post(api, "/api/sources/claude/enable", {"credential": credential})
    assert replay.status_code == 403


def test_source_errors(api: TestClient, device: SoftAuthenticator) -> None:
    assert _post(api, "/api/sources/notion/disable").json() == {"error": "unknown_source"}
    already = _post(api, "/api/sources/vault/enable/options")
    assert (already.status_code, already.json()) == (409, {"error": "already_on"})


def test_no_switch_turns_on_during_an_emergency_stop(
    api: TestClient, device: SoftAuthenticator
) -> None:
    assert _post(api, "/api/sources/gemini/disable").status_code == 204
    assert api.post("/api/stop", json={}, headers=JSON_ORIGIN).status_code in (200, 201, 204)
    refused = _post(api, "/api/sources/gemini/enable/options")
    assert (refused.status_code, refused.json()) == (423, {"error": "stopped"})
