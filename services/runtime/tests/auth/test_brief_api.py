"""The morning brief and Agent center routes (ADR-0036)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from syrion_runtime.api.app import create_app
from syrion_runtime.gateway import PermissionGateway, ProposalError
from syrion_runtime.settings import Settings
from syrion_runtime.tools.vault import VaultStore
from tests.gateway.support import make_proposal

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
def vault(api: TestClient, tmp_path: Path) -> Path:
    root = Path(os.path.realpath(tmp_path)) / "vault"
    (root / "00_Inbox" / "Mobile").mkdir(parents=True)
    (root / "00_Inbox" / "Mobile" / "Groceries.md").write_text("eggs", encoding="utf-8")
    (root / "03_Projects").mkdir()
    (root / "03_Projects" / "Syrion.md").write_text(
        "# Syrion\n## Next\n- [ ] Agent center\n", encoding="utf-8"
    )
    vaults: VaultStore = api.app.state.vaults  # type: ignore[attr-defined]
    vaults.set(root)
    return root


def _enable(api: TestClient, device: SoftAuthenticator, name: str) -> int:
    options = _post(api, f"/api/brief/switches/{name}/enable/options")
    assert options.status_code == 200, options.text
    credential = device.login(options.json()["options"])
    return _post(api, f"/api/brief/switches/{name}/enable", {"credential": credential}).status_code


def _brief(api: TestClient) -> dict[str, Any]:
    response = api.get("/api/brief")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def test_everything_needs_a_session(api: TestClient, device: SoftAuthenticator) -> None:
    assert api.post("/api/brief/refresh", json={}).status_code == 403  # no Origin
    api.cookies.clear()
    for path in ("/api/brief", "/api/brief/switches", "/api/agents"):
        assert api.get(path).status_code == 401, path
    assert _post(api, "/api/brief/refresh").status_code == 401
    assert _post(api, "/api/brief/switches/jobs/enable/options").status_code == 401


def test_the_brief_starts_with_every_section_off(
    api: TestClient, device: SoftAuthenticator
) -> None:
    switches = api.get("/api/brief/switches").json()["switches"]
    assert [(s["name"], s["on"]) for s in switches] == [
        ("jobs", False),
        ("inbox", False),
        ("projects", False),
        ("deadlines", False),
        ("websites", False),
        ("review", False),
        ("applications", False),
        ("study", False),
        ("repos", False),
        ("mail", False),
        ("phone", False),
    ]
    brief = _brief(api)
    sections = (
        "jobs",
        "inbox",
        "projects",
        "deadlines",
        "websites",
        "review",
        "applications",
        "study",
        "repos",
        "mail",
    )
    assert {k: brief[k]["state"] for k in sections} == dict.fromkeys(sections, "off")


def test_a_switch_on_shows_its_section(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    assert _post(api, "/api/brief/switches/inbox/enable", {"credential": {}}).status_code == 403
    assert _enable(api, device, "inbox") == 204
    assert _enable(api, device, "projects") == 204
    brief = _brief(api)
    assert brief["inbox"] == {
        "state": "ok",
        "code": None,
        "count": 1,
        "more": False,
        "notes": ["Groceries"],
        "suggested": 0,
    }
    assert brief["projects"]["items"] == [
        {"note": "03_Projects/Syrion.md", "name": "Syrion", "status": None, "next": "Agent center"}
    ]
    (vault / "00_Inbox" / "Mobile" / "Later.md").write_text("x", encoding="utf-8")
    assert _brief(api)["inbox"]["count"] == 1  # kept until midnight ...
    refreshed = _post(api, "/api/brief/refresh")
    assert refreshed.status_code == 200
    assert refreshed.json()["inbox"]["count"] == 2  # ... or Refresh
    assert _post(api, "/api/brief/switches/inbox/disable").status_code == 204
    assert _brief(api)["inbox"]["state"] == "off"


def test_switch_errors(api: TestClient, device: SoftAuthenticator) -> None:
    unknown = _post(api, "/api/brief/switches/email/enable/options")
    assert unknown.status_code in (404, 422)
    assert _post(api, "/api/sources/jobs/disable").status_code == 204
    off = _post(api, "/api/brief/switches/jobs/enable/options")
    assert (off.status_code, off.json()) == (409, {"error": "source_off"})
    assert _enable(api, device, "phone") == 204
    again = _post(api, "/api/brief/switches/phone/enable/options")
    assert (again.status_code, again.json()) == (409, {"error": "already_on"})


def test_an_emergency_stop_blocks_a_new_brief(api: TestClient, device: SoftAuthenticator) -> None:
    _brief(api)
    assert _post(api, "/api/stop", {"reason": "test"}).status_code in (200, 201)
    assert api.get("/api/brief").status_code == 200  # today's is still shown
    refused = _post(api, "/api/brief/refresh")
    assert (refused.status_code, refused.json()) == (423, {"error": "stopped"})
    blocked = _post(api, "/api/brief/switches/phone/enable/options")
    assert blocked.json() == {"error": "stopped"}


def test_the_agent_center_lists_every_agent(api: TestClient, device: SoftAuthenticator) -> None:
    gateway: PermissionGateway = api.app.state.gateway  # type: ignore[attr-defined]
    with pytest.raises(ProposalError):
        gateway.propose(make_proposal(agent_id="brief", tool="files.read", params={}))
    _brief(api)
    response = api.get("/api/agents")
    assert response.status_code == 200
    agents = {a["id"]: a for a in response.json()["agents"]}
    assert sorted(agents) == [
        "brief",
        "calendar",
        "career",
        "chat",
        "developer",
        "expenses",
        "insights",
        "jobs",
        "learning",
        "mail",
        "notes",
        "productivity",
        "receipts",
        "research",
    ]
    assert agents["jobs"]["tools"] == ["jobfinder.read", "jobfinder.run"]
    assert agents["developer"]["tools"] == ["developer.repo_status"]
    assert agents["productivity"]["tools"] == ["obsidian.edit_note", "productivity.read_tasks"]
    assert agents["research"]["tools"] == ["cloud.chat", "obsidian.create_note"]
    assert agents["insights"]["tools"] == ["obsidian.create_note"]
    assert agents["learning"]["tools"] == [
        "learning.read_study",
        "obsidian.edit_note",
        "obsidian.read_note",
    ]
    assert agents["career"]["tools"] == [
        "career.read_applications",
        "career.read_gaps",
        "career.read_prep",
        "career.read_stack_prep",
        "obsidian.create_note",
        "obsidian.edit_note",
    ]
    assert agents["notes"]["tools"] == [
        "obsidian.create_note",
        "obsidian.edit_note",
        "obsidian.move_note",
        "obsidian.read_inbox",
        "obsidian.read_note",
        "obsidian.search",
        "projects.read_repo",
        "projects.review",
    ]
    brief = agents["brief"]
    assert brief["tools"] == []
    assert brief["status"] == "idle"
    assert brief["counts"] == {"refused": 1, "built": 1}
    assert brief["errors"] == 1
    # Both happened in the same second, so their order isn't fixed.
    assert sorted((t["kind"], t["tool"] or "", t["status"]) for t in brief["recent"]) == [
        ("brief", "", "built"),
        ("refused", "files.read", "not_allowed"),
    ]
    assert agents["chat"]["recent"] == []
    assert agents["chat"]["last_active"] is None
