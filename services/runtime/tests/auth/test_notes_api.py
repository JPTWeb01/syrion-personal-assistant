"""The Notes page's socket and the Sources routes (ADR-0029)."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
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
    assert api.get("/api/notes").json() == {
        "vault": str(vault),
        "enabled": True,
        "projects": None,
        "code_enabled": True,
        "sort": None,
        "review": None,
    }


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
    assert result == {
        "type": "refused",
        "approval_id": card["approval"]["approval_id"],
        "code": "restricted",
        "detail": "",
    }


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
        "code": True,
        "mail": False,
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


# -- refreshing a project note from its repository (ADR-0035) ---------------------------------

PROJECT_NOTE = (
    "---\nstatus: active\nupdated: 2026-11-01\nrepo: DevQuiz\n---\n# DevQuiz\n\n"
    "## Stack\n- Next.js\n\n## Now\n- Quizzes\n\n## Next\n- Leaderboard\n"
)


@dataclass
class _FakeRouter:
    registry: Any
    content: str
    calls: int = 0

    def chat(self, request: Any, *, approval: str | None = None) -> Any:
        from syrion_runtime.llm.types import ChatResult

        self.calls += 1
        return ChatResult(model=request.model, provider="ollama", content=self.content)


@pytest.fixture
def project(api: TestClient, vault: Path, tmp_path: Path) -> Path:
    from tests.tools.jobfinder_support import git

    root = Path(os.path.realpath(tmp_path)) / "git-project"
    repo = root / "DevQuiz"
    repo.mkdir(parents=True)
    git(repo, "init", "--quiet")
    (repo / "README.md").write_text("# DevQuiz\nNext.js and Supabase.\n", encoding="utf-8")
    git(repo, "add", "-A")
    git(repo, "commit", "--quiet", "-m", "feat: quiz timer")
    api.app.state.projects.set(root)  # type: ignore[attr-defined]
    (vault / "03_Projects" / "DevQuiz.md").write_text(PROJECT_NOTE, encoding="utf-8")
    return vault / "03_Projects" / "DevQuiz.md"


def _router(api: TestClient, sections: dict[str, list[str]]) -> _FakeRouter:
    state = api.app.state  # type: ignore[attr-defined]
    content = json.dumps({"stack": [], "now": [], "next": [], **sections})
    router = _FakeRouter(state.local_ai.router.registry, content)
    state.notes_agent.attach_router(router)
    return router


def _refresh(note: Path) -> dict[str, Any]:
    text = note.read_text(encoding="utf-8")
    return {"type": "refresh", "path": "03_Projects/DevQuiz.md", "sha256": _sha(note), "text": text}


def test_refresh_a_project_note_with_two_cards(
    api: TestClient, device: SoftAuthenticator, project: Path
) -> None:
    router = _router(api, {"stack": ["Next.js", "Supabase"], "now": ["Quiz timer"]})
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        read = _card(ws, _refresh(project))
        assert read["approval"]["tool"] == "projects.read_repo"
        assert read["approval"]["params"] == {"repo": "DevQuiz"}
        assert router.calls == 0  # nothing is drafted before the read is approved
        _approve(api, device, read)
        result = ws.receive_json()
        assert result["tool"] == "projects.read_repo"
        assert "Supabase" in result["result"]["readme"]["text"]
        assert ws.receive_json() == {"type": "drafting", "path": "03_Projects/DevQuiz.md"}
        draft = ws.receive_json()
        assert draft["type"] == "draft"
        assert "- Supabase" in draft["text"]
        edit = ws.receive_json()
        assert edit["type"] == "approval_needed"
        assert edit["approval"]["tool"] == "obsidian.edit_note"
        assert project.read_text(encoding="utf-8") == PROJECT_NOTE  # nothing written yet
        _approve(api, device, edit)
        written = ws.receive_json()
    assert written["type"] == "result", written
    assert project.read_text(encoding="utf-8") == draft["text"]
    assert "updated: " in draft["text"]
    assert "updated: 2026-11-01" not in draft["text"]


def test_refresh_refusals(api: TestClient, device: SoftAuthenticator, project: Path) -> None:
    _router(api, {"stack": ["x"]})
    frame = _refresh(project)
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({**frame, "text": "# no frontmatter\n"})
        assert ws.receive_json()["code"] == "no_repo_line"
        ws.send_json({**frame, "text": PROJECT_NOTE.replace("DevQuiz\n---", "../x\n---")})
        assert ws.receive_json()["code"] == "invalid_repo"
        assert _post(api, "/api/sources/code/disable").status_code == 204
        ws.send_json(frame)
        assert ws.receive_json()["code"] == "code_off"
    assert _gateway(api).list_pending() == []


def test_a_failed_draft_is_refused_and_nothing_is_written(
    api: TestClient, device: SoftAuthenticator, project: Path
) -> None:
    router = _router(api, {})
    router.content = "not json"
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        read = _card(ws, _refresh(project))
        _approve(api, device, read)
        assert ws.receive_json()["type"] == "result"
        assert ws.receive_json()["type"] == "drafting"
        assert ws.receive_json() == {
            "type": "refused",
            "code": "draft_failed",
            "detail": "the model's answer wasn't the expected form",
        }
    assert project.read_text(encoding="utf-8") == PROJECT_NOTE
    assert _gateway(api).list_pending() == []


# -- sorting the phone inbox (ADR-0038) -----------------------------------------------------------


@pytest.fixture
def inbox(vault: Path) -> Path:
    mobile = vault / "00_Inbox" / "Mobile"
    mobile.mkdir(parents=True)
    (mobile / "call.md").write_text("recruiter interview friday\n", encoding="utf-8")
    (mobile / "idea.md").write_text("an app feature idea\n", encoding="utf-8")
    (mobile / "milk.md").write_text("eggs and milk\n", encoding="utf-8")
    (vault / "02_Areas" / "Career").mkdir(parents=True)
    (vault / "99_Restricted").mkdir()
    return mobile


def _batch_item(approval: dict[str, Any]) -> dict[str, str]:
    return {"approval_id": approval["approval_id"], "operation_hash": approval["operation_hash"]}


def _approve_many(api: TestClient, device: SoftAuthenticator, approvals: list[Any]) -> None:
    selection = [_batch_item(a) for a in approvals]
    options = _post(api, "/api/approvals/options", {"items": selection}).json()
    body = {"items": selection, "credential": device.login(options["options"])}
    assert _post(api, "/api/approvals/approve", body).status_code == 200


def test_sort_the_phone_inbox(api: TestClient, device: SoftAuthenticator, inbox: Path) -> None:
    content = json.dumps({"moves": [{"note": 2, "folder": "03_Projects"}]})
    router = _FakeRouter(api.app.state.local_ai.router.registry, content)  # type: ignore[attr-defined]
    api.app.state.notes_agent.attach_router(router)  # type: ignore[attr-defined]
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "sort"})
        assert card["approval"]["tool"] == "obsidian.read_inbox"
        assert router.calls == 0  # nothing is read or asked before approval
        _approve(api, device, card)
        result = ws.receive_json()
        assert result["tool"] == "obsidian.read_inbox"
        # The page is sent the notes' names, never their text.
        assert all(set(n) == {"path", "name"} for n in result["result"]["notes"])
        assert "recruiter" not in json.dumps(result)
        assert ws.receive_json() == {"type": "sorting"}
        frame = ws.receive_json()
    assert frame["type"] == "suggestions"
    sort = frame["sort"]
    assert sort["fallback"] is None
    assert "99_Restricted" not in sort["folders"]
    by_name = {s["name"]: (s["folder"], s["by"]) for s in sort["suggestions"]}
    assert by_name == {
        "call": ("02_Areas/Career", "rules"),  # the model left it out
        "idea": ("03_Projects", "model"),
        "milk": (None, "none"),
    }
    assert router.calls == 1
    status = api.get("/api/notes").json()
    assert status["sort"]["suggestions"] == sort["suggestions"]
    brief_suggested = api.app.state.notes_agent.suggested()  # type: ignore[attr-defined]
    assert brief_suggested == {"00_Inbox/Mobile/call.md", "00_Inbox/Mobile/idea.md"}


def test_moves_are_one_card_each_and_run_as_approved(
    api: TestClient, device: SoftAuthenticator, inbox: Path
) -> None:
    vault = inbox.parent.parent
    moves = [
        {"path": "00_Inbox/Mobile/call.md", "to": "02_Areas/Career/call.md"},
        {"path": "00_Inbox/Mobile/idea.md", "to": "03_Projects/idea.md"},
        {"path": "00_Inbox/Mobile/milk.md", "to": "99_Restricted/milk.md"},
        {"path": "00_Inbox/Mobile/idea.md", "to": "03_Projects/idea2.md"},
    ]
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "moves", "moves": moves})
        batch = ws.receive_json()
        assert batch["type"] == "batch", batch
        assert [a["tool"] for a in batch["approvals"]] == ["obsidian.move_note"] * 2
        refused = {r["path"]: r["code"] for r in batch["refused"]}
        assert set(refused) == {"00_Inbox/Mobile/milk.md", "00_Inbox/Mobile/idea.md"}
        assert refused["00_Inbox/Mobile/idea.md"] == "duplicate"
        ws.send_json({"type": "search", "query": "x"})
        assert ws.receive_json() == {"type": "error", "code": "busy"}
        call, idea = batch["approvals"]
        ws.send_json({"type": "cancel", "approval_id": idea["approval_id"]})
        ended = ws.receive_json()
        assert ended == {
            "type": "ended",
            "approval_id": idea["approval_id"],
            "status": "cancelled",
        }
        _approve_many(api, device, [call])
        result = ws.receive_json()
        assert result["type"] == "result"
        assert result["approval_id"] == call["approval_id"]
        # Once every card is decided, a new request is taken.
        ws.send_json({"type": "search", "query": "Phase"})
        assert ws.receive_json()["type"] == "approval_needed"
    assert (vault / "02_Areas" / "Career" / "call.md").exists()
    assert (inbox / "idea.md").exists()
    assert (inbox / "milk.md").exists()


def test_approving_the_whole_batch_moves_every_note(
    api: TestClient, device: SoftAuthenticator, inbox: Path
) -> None:
    moves = [
        {"path": "00_Inbox/Mobile/call.md", "to": "02_Areas/Career/call.md"},
        {"path": "00_Inbox/Mobile/idea.md", "to": "03_Projects/idea.md"},
    ]
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "moves", "moves": moves})
        batch = ws.receive_json()
        _approve_many(api, device, batch["approvals"])
        results = [ws.receive_json(), ws.receive_json()]
    assert sorted(r["result"]["to"] for r in results) == [
        "02_Areas/Career/call.md",
        "03_Projects/idea.md",
    ]
    assert list(inbox.glob("*.md")) == [inbox / "milk.md"]


def test_closing_the_page_cancels_every_batch_card(
    api: TestClient, device: SoftAuthenticator, inbox: Path
) -> None:
    moves = [
        {"path": "00_Inbox/Mobile/call.md", "to": "02_Areas/Career/call.md"},
        {"path": "00_Inbox/Mobile/idea.md", "to": "03_Projects/idea.md"},
    ]
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "moves", "moves": moves})
        batch = ws.receive_json()
    for approval in batch["approvals"]:
        assert _status(api, approval["approval_id"]) is ApprovalStatus.CANCELLED


def test_a_batch_is_capped(api: TestClient, device: SoftAuthenticator, inbox: Path) -> None:
    move = {"path": "00_Inbox/Mobile/call.md", "to": "03_Projects/call.md"}
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "moves", "moves": [move] * 16})
        assert ws.receive_json() == {"type": "error", "code": "invalid_frame"}
        ws.send_json({"type": "moves", "moves": []})
        assert ws.receive_json() == {"type": "error", "code": "invalid_frame"}
    assert _gateway(api).list_pending() == []


# -- the weekly project review (ADR-0040) -----------------------------------------------------


def test_review_the_week_then_save_it(
    api: TestClient, device: SoftAuthenticator, vault: Path, project: Path
) -> None:
    content = json.dumps({"projects": [{"project": 1, "lines": ["Added a quiz timer"]}]})
    router = _FakeRouter(api.app.state.local_ai.router.registry, content)  # type: ignore[attr-defined]
    api.app.state.notes_agent.attach_router(router)  # type: ignore[attr-defined]
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "save_review"})
        assert ws.receive_json()["code"] == "no_review"
        card = _card(ws, {"type": "review"})
        assert card["approval"]["tool"] == "projects.review"
        assert router.calls == 0  # nothing is read or asked before approval
        _approve(api, device, card)
        result = ws.receive_json()
        assert result["tool"] == "projects.review"
        # The page gets counts here; the commits follow in the review frame.
        assert result["result"]["with_repo"] == 1
        assert "quiz timer" not in json.dumps(result)
        assert ws.receive_json() == {"type": "reviewing"}
        frame = ws.receive_json()
        assert frame["type"] == "review"
        review = frame["review"]
        assert review["fallback"] is None
        devquiz = next(p for p in review["projects"] if p["name"] == "DevQuiz")
        assert devquiz["summary"] == ["Added a quiz timer"]
        assert devquiz["by"] == "model"
        assert devquiz["next"] == "Leaderboard"
        assert [c["subject"] for c in devquiz["commits"]] == ["feat: quiz timer"]
        assert router.calls == 1
        assert api.get("/api/notes").json()["review"] == review
        # Saving needs a 04_Reviews folder the owner made.
        ws.send_json({"type": "save_review"})
        assert ws.receive_json()["code"] == "no_review_folder"
        (vault / "04_Reviews").mkdir()
        save = _card(ws, {"type": "save_review"})
        assert save["approval"]["tool"] == "obsidian.create_note"
        _approve(api, device, save)
        written = ws.receive_json()
    assert written["type"] == "result", written
    saved = list((vault / "04_Reviews").glob("*-W*.md"))
    assert len(saved) == 1
    assert "- Added a quiz timer" in saved[0].read_text(encoding="utf-8")
