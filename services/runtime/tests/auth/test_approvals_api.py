"""The approval card endpoints over HTTP: a session to look, a passkey signature to approve."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine

from syrion_runtime.api.app import create_app
from syrion_runtime.audit import iter_events
from syrion_runtime.gateway import ApprovalStatus, PendingApproval, PermissionGateway, ToolRegistry
from syrion_runtime.settings import Settings
from tests.gateway.support import DELETE_TOOL, READ_TOOL, make_proposal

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
def agent(api: TestClient) -> PermissionGateway:
    """Stands in for an agent: the runtime itself has no tools registered yet (Phase 2d)."""
    engine: Engine = api.app.state.engine  # type: ignore[attr-defined]
    return PermissionGateway(engine, registry=ToolRegistry([READ_TOOL, DELETE_TOOL]))


def _gateway(api: TestClient) -> PermissionGateway:
    gateway: PermissionGateway = api.app.state.gateway  # type: ignore[attr-defined]
    return gateway


def _propose(agent: PermissionGateway, count: int = 1, **overrides: Any) -> list[PendingApproval]:
    return [
        agent.propose(make_proposal(target=f"C:\\Vault\\note-{n}.md", **overrides))
        for n in range(count)
    ]


def _selection(pending: list[PendingApproval]) -> list[dict[str, str]]:
    return [{"approval_id": p.approval_id, "operation_hash": p.operation_hash} for p in pending]


def _sign(api: TestClient, device: SoftAuthenticator, pending: list[PendingApproval]) -> Any:
    response = _post(api, "/api/approvals/options", {"items": _selection(pending)})
    assert response.status_code == 200, response.text
    return device.login(response.json()["options"])


def _status(api: TestClient, pending: PendingApproval) -> ApprovalStatus:
    record = _gateway(api).get(pending.approval_id)
    assert record is not None
    return record.status


def test_the_runtime_gateway_can_approve_but_not_propose(api: TestClient) -> None:
    # The tools are registered for in-process agents (the chat proposes cloud.chat, the notes agent
    # obsidian.*, projects.read_repo and projects.review, the jobs agent jobfinder.read and
    # jobfinder.run, the career agent career.read_applications, career.read_gaps,
    # career.read_prep and career.read_stack_prep, the Developer agent developer.repo_status and
    # the Productivity agent productivity.read_tasks, the Learning agent learning.read_study and
    # the Calendar agent calendar.add_event and calendar.remove_event (ADR-0067),
    # each over its own socket), but no HTTP route can create or run one.
    assert sorted(_gateway(api)._registry.names()) == [
        "calendar.add_event",
        "calendar.remove_event",
        "career.read_applications",
        "career.read_gaps",
        "career.read_prep",
        "career.read_stack_prep",
        "cloud.chat",
        "developer.repo_status",
        "files.list",
        "files.read",
        "jobfinder.read",
        "jobfinder.run",
        "learning.read_study",
        "obsidian.create_note",
        "obsidian.edit_note",
        "obsidian.move_note",
        "obsidian.read_inbox",
        "obsidian.read_note",
        "obsidian.search",
        "productivity.read_tasks",
        "projects.read_repo",
        "projects.review",
    ]
    paths = [getattr(r, "path", "") for r in api.app.routes]
    assert not [p for p in paths if "propose" in p or "execute" in p or "consume" in p]


def test_everything_needs_a_session(api: TestClient, agent: PermissionGateway) -> None:
    (pending,) = _propose(agent)
    item = _selection([pending])
    assert api.get("/api/approvals").status_code == 401
    assert _post(api, "/api/approvals/options", {"items": item}).status_code == 401
    assert (
        _post(api, "/api/approvals/approve", {"items": item, "credential": {}}).status_code == 401
    )
    deny = _post(api, f"/api/approvals/{pending.approval_id}/deny", {"operation_hash": "a" * 64})
    assert deny.status_code == 401
    assert _status(api, pending) is ApprovalStatus.PENDING


def test_the_list_shows_the_whole_card(
    api: TestClient, device: SoftAuthenticator, agent: PermissionGateway
) -> None:
    (pending,) = _propose(agent)
    response = api.get("/api/approvals")
    assert response.status_code == 200
    assert response.headers["cache-control"] == "no-store"
    (card,) = response.json()
    op = pending.operation
    assert card == {
        "approval_id": pending.approval_id,
        "operation_hash": pending.operation_hash,
        "agent_id": op.agent_id,
        "tool": op.tool,
        "target": op.target,
        "params": op.params,
        "scope": op.scope,
        "data_read": op.data_read,
        "data_written_or_sent": op.data_written_or_sent,
        "destination": op.destination,
        "expected_result": op.expected_result,
        "risks": op.risks,
        "risk_tier": "R0",
        "reversible": True,
        "created_at": int(op.created_at.timestamp()),
        "expires_at": int(op.expires_at.timestamp()),
        "provenance": {"conversation_id": "conv-1", "sources_read": []},
    }


def test_approve_a_card_with_a_passkey(
    api: TestClient, device: SoftAuthenticator, agent: PermissionGateway
) -> None:
    pending = _propose(agent, 3)
    options = _post(api, "/api/approvals/options", {"items": _selection(pending)}).json()
    assert options["options"]["userVerification"] == "required"
    response = _post(
        api,
        "/api/approvals/approve",
        {"items": _selection(pending), "credential": device.login(options["options"])},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"bundle": options["bundle"], "approved": 3}
    assert all(_status(api, p) is ApprovalStatus.APPROVED for p in pending)
    assert api.get("/api/approvals").json() == []


def test_a_signature_cannot_be_moved_to_a_bigger_selection(
    api: TestClient, device: SoftAuthenticator, agent: PermissionGateway
) -> None:
    pending = _propose(agent, 3)
    credential = _sign(api, device, pending[:2])
    response = _post(
        api, "/api/approvals/approve", {"items": _selection(pending), "credential": credential}
    )
    assert response.status_code == 403
    assert response.json() == {"error": "verification_failed"}
    assert all(_status(api, p) is ApprovalStatus.PENDING for p in pending)


@pytest.mark.parametrize(
    ("make", "status", "code"),
    [
        (
            lambda a: _propose(a, 1, agent_id="research") + _propose(a, 1, agent_id="writer"),
            400,
            "mixed_agents",
        ),
        (lambda a: _propose(a, 1) + _propose(a, 1, tool="test.delete"), 400, "high_risk_bundled"),
        (lambda a: _propose(a, 11), 400, "invalid_bundle"),
    ],
)
def test_card_rules_are_enforced_by_the_runtime(
    api: TestClient,
    device: SoftAuthenticator,
    agent: PermissionGateway,
    make: Any,
    status: int,
    code: str,
) -> None:
    pending = make(agent)
    for path, body in (
        ("/api/approvals/options", {"items": _selection(pending)}),
        ("/api/approvals/approve", {"items": _selection(pending), "credential": {}}),
    ):
        response = _post(api, path, body)
        assert (response.status_code, response.json()) == (status, {"error": code})


def test_errors_carry_only_a_code(
    api: TestClient, device: SoftAuthenticator, agent: PermissionGateway
) -> None:
    (pending,) = _propose(agent)
    wrong = {"approval_id": pending.approval_id, "operation_hash": "b" * 64}
    response = _post(api, "/api/approvals/options", {"items": [wrong]})
    assert (response.status_code, response.json()) == (409, {"error": "hash_mismatch"})
    missing = {"approval_id": "0" * 32, "operation_hash": "b" * 64}
    response = _post(api, "/api/approvals/options", {"items": [missing]})
    assert (response.status_code, response.json()) == (404, {"error": "not_found"})


@pytest.mark.parametrize(
    "items",
    [
        [],
        [{"approval_id": "x", "operation_hash": "a" * 64}],
        [{"approval_id": "a" * 32, "operation_hash": "A" * 64}],
        [{"approval_id": "a" * 32}],
    ],
)
def test_malformed_selections_never_reach_the_gateway(
    api: TestClient, device: SoftAuthenticator, items: list[dict[str, str]]
) -> None:
    assert _post(api, "/api/approvals/options", {"items": items}).status_code == 422


def test_posts_need_our_origin(
    api: TestClient, device: SoftAuthenticator, agent: PermissionGateway
) -> None:
    pending = _propose(agent)
    body = {"items": _selection(pending), "credential": _sign(api, device, pending)}
    response = api.post("/api/approvals/approve", json=body)
    assert response.status_code == 403
    response = api.post(
        "/api/approvals/approve", json=body, headers={"origin": "http://evil.example"}
    )
    assert response.status_code == 403
    assert _status(api, pending[0]) is ApprovalStatus.PENDING


@pytest.mark.parametrize("headers", [{}, {"origin": "http://evil.example"}])
def test_deny_needs_our_origin(
    api: TestClient, device: SoftAuthenticator, agent: PermissionGateway, headers: dict[str, str]
) -> None:
    # A forged cross-site deny would still be a nuisance: it could cancel the owner's requests.
    (pending,) = _propose(agent)
    response = api.post(
        f"/api/approvals/{pending.approval_id}/deny",
        json={"operation_hash": pending.operation_hash},
        headers=headers,
    )
    assert response.status_code == 403
    assert _status(api, pending) is ApprovalStatus.PENDING


def test_deny_needs_only_the_session(
    api: TestClient, device: SoftAuthenticator, agent: PermissionGateway
) -> None:
    (pending,) = _propose(agent)
    response = _post(
        api,
        f"/api/approvals/{pending.approval_id}/deny",
        {"operation_hash": pending.operation_hash, "reason": "  Not this file  "},
    )
    assert response.status_code == 204
    record = _gateway(api).get(pending.approval_id)
    assert record is not None
    assert (record.status, record.reason) == (ApprovalStatus.DENIED, "Not this file")
    again = _post(
        api,
        f"/api/approvals/{pending.approval_id}/deny",
        {"operation_hash": pending.operation_hash},
    )
    assert (again.status_code, again.json()) == (409, {"error": "invalid_state"})


@pytest.mark.parametrize("reason", ["", "   ", "line\nbreak", "x" * 257])
def test_deny_reasons_are_plain_text(
    api: TestClient, device: SoftAuthenticator, agent: PermissionGateway, reason: str
) -> None:
    (pending,) = _propose(agent)
    response = _post(
        api,
        f"/api/approvals/{pending.approval_id}/deny",
        {"operation_hash": pending.operation_hash, "reason": reason},
    )
    assert response.status_code == 422
    assert _status(api, pending) is ApprovalStatus.PENDING


def test_deny_rejects_a_malformed_id(api: TestClient, device: SoftAuthenticator) -> None:
    response = _post(api, "/api/approvals/NOT-AN-ID/deny", {"operation_hash": "a" * 64})
    assert response.status_code == 422


def test_the_audit_log_names_the_passkey(
    api: TestClient, device: SoftAuthenticator, agent: PermissionGateway
) -> None:
    pending = _propose(agent, 2)
    credential = _sign(api, device, pending)
    bundle = _post(
        api, "/api/approvals/approve", {"items": _selection(pending), "credential": credential}
    ).json()["bundle"]
    passkey_id = api.get("/api/auth/session").json()["passkey_id"]
    engine: Engine = api.app.state.engine  # type: ignore[attr-defined]
    with engine.connect() as connection:
        approved = [e for e in iter_events(connection) if e.type == "approval.approved"]
    assert [(e.actor, e.approval_id, e.data) for e in approved] == [
        (f"passkey:{passkey_id}", p.approval_id, {"bundle": bundle, "items": 2}) for p in pending
    ]
