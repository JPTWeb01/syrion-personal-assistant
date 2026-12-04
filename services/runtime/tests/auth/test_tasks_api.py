"""The Tasks page's socket and status (ADR-0047, part 7g)."""

from __future__ import annotations

import os
from collections.abc import Iterator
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

WS = BASE.replace("http", "ws", 1) + "/api/tasks/ws"
ORIGIN = {"origin": BASE}

SHOP = (
    "---\r\nstatus: active\r\nupdated: 2026-12-01\r\n---\r\n# Shop\r\n\r\n"
    "## Next\r\n1. Photos\r\n2. About text\r\n3. Renew before 2027-01-14\r\n\r\n"
    "## Decisions\r\n- Keep the cart\r\n"
)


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
    """Four project notes: Windows line endings, finished, RESTRICTED and empty."""
    vault = Path(os.path.realpath(tmp_path)) / "vault"
    projects = vault / "03_Projects"
    projects.mkdir(parents=True)
    (projects / "Shop.md").write_bytes(SHOP.encode("utf-8"))
    (projects / "Old.md").write_text("---\nstatus: done\n---\n## Next\n- hidden\n", "utf-8")
    (projects / "Secret.md").write_text(
        "---\nclassification: restricted\n---\n## Next\n- never shown\n", "utf-8"
    )
    (projects / "Empty.md").write_text("---\nstatus: active\n---\n## Next\n1.\n", "utf-8")
    vaults: VaultStore = api.app.state.vaults  # type: ignore[attr-defined]
    vaults.set(vault)
    return vault


def test_status_needs_a_session(api: TestClient) -> None:
    assert api.get("/api/tasks").status_code == 401


def test_status_before_a_load(api: TestClient, device: SoftAuthenticator) -> None:
    assert api.get("/api/tasks").json() == {"vault": False, "last": None}


def test_the_socket_needs_a_session_and_the_origin(api: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect), api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.receive_json()


def test_the_socket_refuses_another_origin(api: TestClient, device: SoftAuthenticator) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        api.websocket_connect(WS, headers={"origin": "https://evil.example"}) as ws,
    ):
        ws.receive_json()


def test_load_then_mark_an_item_done(
    api: TestClient, device: SoftAuthenticator, vault: Path, settings: Settings
) -> None:
    shop = vault / "03_Projects" / "Shop.md"
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "read"})
        approval = card["approval"]
        assert approval["tool"] == "productivity.read_tasks"
        assert approval["agent_id"] == "productivity"
        assert approval["risk_tier"] == "R0"
        assert approval["params"] == {}
        _approve(api, device, card)
        result = ws.receive_json()
        assert result["type"] == "result"
        notes = {n["name"]: n for n in result["result"]["notes"]}
        assert set(notes) == {"Shop", "Empty"}  # not the finished or the RESTRICTED note
        assert [t["text"] for t in notes["Shop"]["tasks"]] == [
            "Photos",
            "About text",
            "Renew before 2027-01-14",
        ]
        assert notes["Shop"]["tasks"][2]["due"] == "2027-01-14"
        assert notes["Empty"]["tasks"] == []
        assert "kept" not in str(result)
        assert "Keep the cart" not in str(result)  # never the rest of the note

        card = _card(ws, {"type": "done", "path": "03_Projects/Shop.md", "index": 1})
        approval = card["approval"]
        assert approval["tool"] == "obsidian.edit_note"
        assert approval["agent_id"] == "productivity"
        assert approval["scope"] == "Mark done in Shop: About text"
        _approve(api, device, card)
        assert ws.receive_json()["type"] == "result"
        after = ws.receive_json()
        assert after["type"] == "tasks"
        shop_after = next(n for n in after["tasks"]["notes"] if n["name"] == "Shop")
        assert [t["text"] for t in shop_after["tasks"]] == ["Photos", "Renew before 2027-01-14"]

    data = shop.read_bytes()
    assert b"\r\n" in data
    assert b"\n" not in data.replace(b"\r\n", b"")
    text = data.decode("utf-8")
    assert "## Next\r\n1. Photos\r\n2. Renew before 2027-01-14\r\n" in text
    assert "## Done\r\n- " in text
    assert " About text\r\n" in text
    assert "- Keep the cart" in text
    assert "updated: 2026-12-01" not in text
    assert any((settings.data_dir / "note-backups").iterdir())  # a copy first
    shown = api.get("/api/tasks").json()["last"]
    assert len(next(n for n in shown["notes"] if n["name"] == "Shop")["tasks"]) == 2


def test_a_note_changed_after_the_load_is_not_overwritten(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    shop = vault / "03_Projects" / "Shop.md"
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        _approve(api, device, _card(ws, {"type": "read"}))
        assert ws.receive_json()["type"] == "result"
        card = _card(ws, {"type": "done", "path": "03_Projects/Shop.md", "index": 0})
        shop.write_bytes(SHOP.replace("About text", "About text, from the phone").encode())
        _approve(api, device, card)
        refused = ws.receive_json()
        assert (refused["type"], refused["code"]) == ("refused", "changed")
    assert "from the phone" in shop.read_text("utf-8")
    assert "## Done" not in shop.read_text("utf-8")


def test_bad_frames(api: TestClient, device: SoftAuthenticator, vault: Path) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "done", "path": "03_Projects/Shop.md", "index": 0})
        assert ws.receive_json()["code"] == "not_loaded"
        ws.send_json({"type": "done", "path": "x.md", "index": -1})
        assert ws.receive_json() == {"type": "error", "code": "invalid_frame"}
        ws.send_json({"type": "done", "path": "x.md", "index": 0, "text": "written by the page"})
        assert ws.receive_json() == {"type": "error", "code": "invalid_frame"}
        ws.send_json({"type": "read", "path": "C:/elsewhere"})
        assert ws.receive_json() == {"type": "error", "code": "invalid_frame"}


def test_read_is_refused_without_a_vault(api: TestClient, device: SoftAuthenticator) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "read"})
        refused = ws.receive_json()
        assert (refused["type"], refused["code"]) == ("refused", "no_vault")
