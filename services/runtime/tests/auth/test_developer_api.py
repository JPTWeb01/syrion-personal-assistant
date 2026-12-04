"""The Developer page's socket and status (ADR-0046), and the brief's Repos section."""

from __future__ import annotations

import json
import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from syrion_runtime.api.app import create_app
from syrion_runtime.gateway import ApprovalStatus
from syrion_runtime.settings import Settings
from syrion_runtime.tools.vault import VaultStore
from tests.tools.jobfinder_support import git

from .authenticator import SoftAuthenticator
from .test_api import BASE, _enroll, _login, _post
from .test_brief_api import _brief, _enable
from .test_notes_api import _approve, _card, _status

WS = BASE.replace("http", "ws", 1) + "/api/developer/ws"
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
def code(api: TestClient, tmp_path: Path) -> Path:
    """A vault with two project notes, and a projects folder: one clean repo, one busy."""
    base = Path(os.path.realpath(tmp_path))
    root = base / "git-project"
    for name in ("Clean", "Busy"):
        repo = root / name
        repo.mkdir(parents=True)
        git(repo, "init", "--quiet")
        (repo / "README.md").write_text(f"# {name}\n", encoding="utf-8")
        git(repo, "add", "-A")
        git(repo, "commit", "--quiet", "-m", "first")
    (root / "Busy" / "private-plan.txt").write_text("x", encoding="utf-8")
    vault = base / "vault"
    (vault / "03_Projects").mkdir(parents=True)
    for name in ("Clean", "Busy"):
        (vault / "03_Projects" / f"{name}.md").write_text(
            f"---\nrepo: {name}\n---\n# {name} app\n", encoding="utf-8"
        )
    vaults: VaultStore = api.app.state.vaults  # type: ignore[attr-defined]
    vaults.set(vault)
    api.app.state.projects.set(root)  # type: ignore[attr-defined]
    return root


def test_status_needs_a_session(api: TestClient) -> None:
    assert api.get("/api/developer").status_code == 401


def test_status_before_anything_is_set(api: TestClient, device: SoftAuthenticator) -> None:
    assert api.get("/api/developer").json() == {
        "projects": None,
        "enabled": True,
        "vault": False,
        "last": None,
    }


def test_the_socket_needs_a_session_and_the_origin(api: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect), api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.receive_json()


def test_the_socket_refuses_another_origin(api: TestClient, device: SoftAuthenticator) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        api.websocket_connect(WS, headers={"origin": "https://evil.example"}) as ws,
    ):
        ws.receive_json()


def test_check_after_approval_then_the_page_and_the_brief_show_it(
    api: TestClient, device: SoftAuthenticator, code: Path
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "check"})
        approval = card["approval"]
        assert approval["tool"] == "developer.repo_status"
        assert approval["agent_id"] == "developer"
        assert approval["risk_tier"] == "R0"
        assert approval["params"] == {}
        _approve(api, device, card)
        result = ws.receive_json()
    assert result["type"] == "result"
    repos = {r["name"]: r for r in result["result"]["repos"]}
    assert repos["Clean app"]["attention"] is True  # committed but never pushed
    assert repos["Busy app"]["untracked"] == 1
    assert "private-plan" not in json.dumps(result)
    status = api.get("/api/developer").json()
    assert status["projects"] == str(code)
    assert status["vault"] is True
    assert {r["name"] for r in status["last"]["repos"]} == {"Clean app", "Busy app"}
    # The brief's section needs its own switch, and shows names and counts only.
    assert _brief(api)["repos"]["state"] == "off"
    assert _enable(api, device, "repos") == 204
    section = _brief(api)["repos"]
    assert section["checked"] is True
    assert section["total"] == 2
    busy = next(i for i in section["items"] if i["name"] == "Busy app")
    assert busy["untracked"] == 1
    assert busy["unpushed"] is True


def test_the_repos_switch_needs_the_code_source(api: TestClient, device: SoftAuthenticator) -> None:
    assert _post(api, "/api/sources/code/disable").status_code == 204
    options = _post(api, "/api/brief/switches/repos/enable/options")
    assert (options.status_code, options.json()) == (409, {"error": "source_off"})


def test_without_a_projects_folder_the_check_is_refused(
    api: TestClient, device: SoftAuthenticator
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "check"})
        assert ws.receive_json() == {
            "type": "refused",
            "code": "no_projects",
            "detail": "run `syrion projects set PATH` at the PC",
        }


def test_code_switched_off_nothing_is_proposed(
    api: TestClient, device: SoftAuthenticator, code: Path
) -> None:
    assert _post(api, "/api/sources/code/disable").status_code == 204
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "check"})
        assert ws.receive_json()["code"] == "code_off"


def test_bad_frames_one_card_at_a_time_and_cancel(
    api: TestClient, device: SoftAuthenticator, code: Path
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "check", "repo": "Busy"})
        assert ws.receive_json() == {"type": "error", "code": "invalid_frame"}
        ws.send_text("x" * 300)
        assert ws.receive_json() == {"type": "error", "code": "frame_too_large"}
        card = _card(ws, {"type": "check"})
        ws.send_json({"type": "check"})
        assert ws.receive_json() == {"type": "error", "code": "busy"}
        ws.send_json({"type": "cancel"})
        assert ws.receive_json()["status"] == "cancelled"
    assert _status(api, card["approval"]["approval_id"]) is ApprovalStatus.CANCELLED


def test_closing_the_page_cancels_the_card(
    api: TestClient, device: SoftAuthenticator, code: Path
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "check"})
    assert _status(api, card["approval"]["approval_id"]) is ApprovalStatus.CANCELLED
