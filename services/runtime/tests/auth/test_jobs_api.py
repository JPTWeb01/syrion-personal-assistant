"""The Jobs page's socket and Job Finder's status (ADR-0031), and starting a run (ADR-0045)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from syrion_runtime.api.app import create_app
from syrion_runtime.credentials import ApiKey, MemoryKeyStore
from syrion_runtime.gateway import ApprovalStatus
from syrion_runtime.settings import Settings
from syrion_runtime.tools.job_finder import JobFinderStore
from tests.tools.jobfinder_support import JobFinderRepo, git, match

from .authenticator import SoftAuthenticator
from .test_api import BASE, _enroll, _login, _post
from .test_notes_api import _approve, _card, _status

WS = BASE.replace("http", "ws", 1) + "/api/jobs/ws"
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
def clone(api: TestClient, tmp_path: Path) -> Path:
    """A clone that has fetched once, with an https origin that no longer answers."""
    repo = JobFinderRepo(Path(os.path.realpath(tmp_path)) / "jobs")
    repo.push([match("a", score=80, letter="Dear team"), match("b", score=40)])
    clone = repo.make_clone()
    repo.use_https_origin()
    store: JobFinderStore = api.app.state.jobfinder  # type: ignore[attr-defined]
    store.set(clone)
    return clone


def test_jobs_status_needs_a_session(api: TestClient) -> None:
    assert api.get("/api/jobs").status_code == 401


def test_jobs_status(api: TestClient, device: SoftAuthenticator, clone: Path) -> None:
    assert api.get("/api/jobs").json() == {"repo": str(clone), "enabled": True, "github_key": False}


def test_jobs_status_before_a_clone_is_set(api: TestClient, device: SoftAuthenticator) -> None:
    assert api.get("/api/jobs").json() == {"repo": None, "enabled": True, "github_key": False}


def test_the_socket_needs_a_session_and_the_origin(api: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect), api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.receive_json()


def test_the_socket_refuses_another_origin(api: TestClient, device: SoftAuthenticator) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        api.websocket_connect(WS, headers={"origin": "https://evil.example"}) as ws,
    ):
        ws.receive_json()


def test_read_after_approval_falls_back_to_the_last_fetch(
    api: TestClient, device: SoftAuthenticator, clone: Path
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "read"})
        assert card["approval"]["tool"] == "jobfinder.read"
        assert card["approval"]["agent_id"] == "jobs"
        assert card["approval"]["risk_tier"] == "R0"
        _approve(api, device, card)
        result = ws.receive_json()
    assert result["type"] == "result"
    body = result["result"]
    assert body["fetched"] is False
    assert body["fetch_problem"] in {"offline", "fetch_failed", "timeout"}
    assert [m["id"] for m in body["matches"]] == ["a", "b"]
    assert body["matches"][0]["letter"] == "Dear team"
    assert body["brief"] == {"date": "2026-12-01", "new": 2, "top": ["a", "b"]}


def test_without_a_clone_the_read_is_refused(api: TestClient, device: SoftAuthenticator) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "read"})
        assert ws.receive_json() == {
            "type": "refused",
            "code": "no_repo",
            "detail": "run `syrion jobs set PATH` at the PC",
        }


def test_switched_off_nothing_is_proposed(
    api: TestClient, device: SoftAuthenticator, clone: Path
) -> None:
    assert _post(api, "/api/sources/jobs/disable").status_code == 204
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "read"})
        assert ws.receive_json()["code"] == "source_off"


def test_bad_frames_one_card_at_a_time_and_cancel(
    api: TestClient, device: SoftAuthenticator, clone: Path
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "open", "path": "x"})
        assert ws.receive_json() == {"type": "error", "code": "invalid_frame"}
        ws.send_text("x" * 300)
        assert ws.receive_json() == {"type": "error", "code": "frame_too_large"}
        card = _card(ws, {"type": "read"})
        ws.send_json({"type": "read"})
        assert ws.receive_json() == {"type": "error", "code": "busy"}
        ws.send_json({"type": "cancel"})
        assert ws.receive_json()["status"] == "cancelled"
    assert _status(api, card["approval"]["approval_id"]) is ApprovalStatus.CANCELLED


def test_closing_the_page_cancels_the_card(
    api: TestClient, device: SoftAuthenticator, clone: Path
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "read"})
    assert _status(api, card["approval"]["approval_id"]) is ApprovalStatus.CANCELLED


def test_start_a_run_needs_a_github_origin_and_a_token_then_offers_a_pc_only_card(
    api: TestClient, device: SoftAuthenticator, clone: Path, key_store: MemoryKeyStore
) -> None:
    # ADR-0045. The card is only proposed here; running it is tested with a fake GitHub.
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "run"})
        assert ws.receive_json()["code"] == "not_github"
        git(clone, "remote", "set-url", "origin", "https://github.com/example/job-finder.git")
        ws.send_json({"type": "run", "repo": "someone/else"})
        assert ws.receive_json() == {"type": "error", "code": "invalid_frame"}
        ws.send_json({"type": "run"})
        assert ws.receive_json() == {
            "type": "refused",
            "code": "no_github_key",
            "detail": "run `syrion keys set github` at the PC",
        }
        key_store.set("github", ApiKey("github_pat_" + "k" * 60))
        assert api.get("/api/jobs").json()["github_key"] is True
        card = _card(ws, {"type": "run"})
        approval = card["approval"]
        assert approval["tool"] == "jobfinder.run"
        assert approval["agent_id"] == "jobs"
        assert approval["risk_tier"] == "R2"
        assert approval["params"] == {}
        assert approval["target"] == str(clone)
        ws.send_json({"type": "cancel"})
        assert ws.receive_json()["status"] == "cancelled"
    assert _status(api, approval["approval_id"]) is ApprovalStatus.CANCELLED
