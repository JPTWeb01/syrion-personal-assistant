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
        "jobs": False,
        "study_folder": "02_Areas/Career/Study",
        "study_folder_ready": False,
        "plan": None,
        "prep_folder": "02_Areas/Career/Interviews",
        "prep_folder_ready": False,
        "prep": None,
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


def test_plan_a_week_of_study_and_save_it(
    api: TestClient, device: SoftAuthenticator, vault: Path, tmp_path: Path
) -> None:
    import json

    from syrion_runtime.tools.job_finder import JobFinderStore
    from tests.tools.jobfinder_support import JobFinderRepo, match

    from .test_notes_api import _FakeRouter

    state = api.app.state  # type: ignore[attr-defined]
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "plan"})
        assert ws.receive_json()["code"] == "no_repo"
    found = date.today().isoformat()
    repo = JobFinderRepo(Path(os.path.realpath(tmp_path)) / "jobs")
    repo.push(
        [
            match("a", company="Initech", gaps=["No Kubernetes"], found=found),
            match("b", gaps=["kubernetes", "Go"], found=found),
        ]
    )
    clone = repo.make_clone()
    repo.use_https_origin()
    store: JobFinderStore = state.jobfinder
    store.set(clone)
    content = json.dumps(
        {
            "topics": [
                {"name": "Kubernetes", "why": "Asked a lot.", "lines": [2, 3], "steps": ["kind"]}
            ]
        }
    )
    router = _FakeRouter(state.local_ai.router.registry, content)
    state.career_agent.attach_router(router)
    assert api.get("/api/career").json()["jobs"] is True

    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "save_plan"})
        assert ws.receive_json()["code"] == "no_plan"
        card = _card(ws, {"type": "plan"})
        assert card["approval"]["tool"] == "career.read_gaps"
        assert router.calls == 0  # nothing reaches the model before the read is approved
        _approve(api, device, card)
        result = ws.receive_json()
        assert result["type"] == "result"
        assert result["result"] == {"since": result["result"]["since"], "matches": 2, "recent": 2}
        assert ws.receive_json() == {"type": "planning"}
        planned = ws.receive_json()
        assert planned["type"] == "plan"
        study = planned["plan"]
        assert (study["by"], study["considered"]) == ("model", 2)
        assert study["topics"] == [
            {"name": "Kubernetes", "matches": 2, "why": "Asked a lot.", "steps": ["kind"]}
        ]
        assert "Initech" not in json.dumps(planned)

        ws.send_json({"type": "save_plan"})
        refused = ws.receive_json()
        assert (refused["code"], refused["detail"]) == (
            "no_study_folder",
            "create the 02_Areas/Career/Study folder first",
        )
        (vault / "02_Areas" / "Career" / "Study").mkdir()
        card = _card(ws, {"type": "save_plan"})
        assert card["approval"]["tool"] == "obsidian.create_note"
        _approve(api, device, card)
        assert ws.receive_json()["type"] == "result"

    status = api.get("/api/career").json()
    assert status["study_folder_ready"] is True
    assert status["plan"]["topics"][0]["name"] == "Kubernetes"
    week = status["plan"]["week"]
    assert (vault / "02_Areas" / "Career" / "Study" / f"{week}.md").is_file()


def test_prepare_for_an_interview_and_save_it(
    api: TestClient, device: SoftAuthenticator, vault: Path, tmp_path: Path
) -> None:
    from syrion_runtime.tools.job_finder import JobFinderStore
    from tests.tools.jobfinder_support import JobFinderRepo, match

    state = api.app.state  # type: ignore[attr-defined]
    folder = vault / "02_Areas" / "Career" / "Applications"
    (folder / "Initech - Backend Developer.md").write_text(
        "---\ntype: application\ncompany: Initech\nrole: Backend Developer\n"
        "status: interview\napplied: 2026-12-01\nupdated: 2026-12-02\njob_id: a\n---\n",
        encoding="utf-8",
    )
    (folder / "Elsewhere - Designer.md").write_text(
        "---\ncompany: Elsewhere\nrole: Designer\nstatus: interview\n---\n", encoding="utf-8"
    )
    (vault / "03_Projects").mkdir()
    (vault / "03_Projects" / "Syrion.md").write_text(
        "# Syrion\nFastAPI and Docker on Windows.\n## Next\n- [ ] Interview prep\n",
        encoding="utf-8",
    )
    repo = JobFinderRepo(Path(os.path.realpath(tmp_path)) / "jobs")
    repo.push(
        [
            match(
                "a",
                company="Initech",
                title="Backend Developer",
                gaps=["No Kubernetes"],
                research={"company_summary": "Makes TPS reports.", "tech_stack": ["FastAPI"]},
                interview={"questions": [{"type": "technical", "question": "Why FastAPI?"}]},
            )
        ]
    )
    clone = repo.make_clone()
    repo.use_https_origin()
    store: JobFinderStore = state.jobfinder
    store.set(clone)
    path = f"{FOLDER}/Initech - Backend Developer.md"

    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "prep", "path": path})
        assert ws.receive_json()["code"] == "not_loaded"
        _approve(api, device, _card(ws, {"type": "read"}))
        assert ws.receive_json()["type"] == "result"
        ws.send_json({"type": "prep", "path": f"{FOLDER}/Elsewhere - Designer.md"})
        assert ws.receive_json()["code"] == "no_research"
        ws.send_json({"type": "save_prep"})
        assert ws.receive_json()["code"] == "no_prep"

        card = _card(ws, {"type": "prep", "path": path})
        assert card["approval"]["tool"] == "career.read_prep"
        assert card["approval"]["params"] == {"job_id": "a"}
        _approve(api, device, card)
        result = ws.receive_json()
        assert (result["type"], result["result"]) == ("result", {"job_id": "a"})
        shown = ws.receive_json()
        assert shown["type"] == "prep"
        prep = shown["prep"]
        assert (prep["company"], prep["job"]["company_summary"]) == (
            "Initech",
            "Makes TPS reports.",
        )
        assert prep["job"]["questions"][0]["question"] == "Why FastAPI?"
        assert prep["projects"] == [
            {
                "note": "03_Projects/Syrion.md",
                "name": "Syrion",
                "status": None,
                "next": "Interview prep",
                "techs": ["FastAPI"],
            }
        ]

        ws.send_json({"type": "save_prep"})
        assert ws.receive_json()["code"] == "no_interview_folder"
        (vault / "02_Areas" / "Career" / "Interviews").mkdir()
        card = _card(ws, {"type": "save_prep"})
        assert card["approval"]["tool"] == "obsidian.create_note"
        _approve(api, device, card)
        assert ws.receive_json()["type"] == "result"

    status = api.get("/api/career").json()
    assert status["prep_folder_ready"] is True
    assert status["prep"]["job"]["id"] == "a"
    note = vault / "02_Areas" / "Career" / "Interviews" / "Initech - Backend Developer.md"
    text = note.read_text(encoding="utf-8")
    assert "- [ ] (technical) Why FastAPI?" in text
    assert "- Syrion: FastAPI" in text

    # One logged by hand has no research: the owner types its stack instead (ADR-0044).
    elsewhere = f"{FOLDER}/Elsewhere - Designer.md"
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        _approve(api, device, _card(ws, {"type": "read"}))
        assert ws.receive_json()["type"] == "result"
        ws.send_json({"type": "stack_prep", "path": elsewhere, "stack": []})
        assert ws.receive_json()["code"] == "invalid_stack"
        ws.send_json({"type": "stack_prep", "path": elsewhere, "stack": ["x" * 61]})
        assert ws.receive_json()["type"] == "error"
        card = _card(ws, {"type": "stack_prep", "path": elsewhere, "stack": ["FastAPI", "Figma"]})
        assert card["approval"]["tool"] == "career.read_stack_prep"
        assert card["approval"]["params"] == {"stack": ["FastAPI", "Figma"]}
        _approve(api, device, card)
        result = ws.receive_json()
        assert (result["type"], result["result"]) == (
            "result",
            {"stack": ["FastAPI", "Figma"]},
        )
        prep = ws.receive_json()["prep"]
        assert (prep["company"], prep["job"], prep["stack"]) == (
            "Elsewhere",
            None,
            ["FastAPI", "Figma"],
        )
        assert prep["guides_state"] == "ok"
        assert [p["name"] for p in prep["projects"]] == ["Syrion"]
