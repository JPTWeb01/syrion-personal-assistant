"""The Insights page's numbers and its one card (ADR-0049, part 7i)."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import insert
from starlette.websockets import WebSocketDisconnect

from syrion_runtime.api.app import create_app
from syrion_runtime.insights_agent import InsightsAgent
from syrion_runtime.settings import Settings
from syrion_runtime.storage.models import (
    Approval,
    CloudUsage,
    LlmUsage,
    Operation,
    Website,
    WebsiteCheck,
)
from syrion_runtime.tools.career import Application
from syrion_runtime.tools.vault import VaultStore
from syrion_runtime.weekly_review import ReviewCommit, ReviewProject, WeeklyReview

from .authenticator import SoftAuthenticator
from .test_api import BASE, _enroll, _login
from .test_notes_api import _approve, _card

WS = BASE.replace("http", "ws", 1) + "/api/insights/ws"
ORIGIN = {"origin": BASE}
NOW = int(time.time())
OLD = NOW - 9 * 86_400  # before the 7 days counted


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
    vault = Path(os.path.realpath(tmp_path)) / "vault"
    vault.mkdir()
    vaults: VaultStore = api.app.state.vaults  # type: ignore[attr-defined]
    vaults.set(vault)
    return vault


def _agent(api: TestClient) -> InsightsAgent:
    agent: InsightsAgent = api.app.state.insights_agent  # type: ignore[attr-defined]
    return agent


def _rows(api: TestClient, table: Any, rows: list[dict[str, Any]]) -> None:
    with api.app.state.engine.begin() as c:  # type: ignore[attr-defined]
        c.execute(insert(table), rows)


def _card_row(api: TestClient, n: int, agent: str, tool: str, status: str, at: int) -> None:
    digest = f"{n:064x}"
    _rows(
        api,
        Operation,
        [
            {
                "hash": digest,
                "canonical": b"{}",
                "agent_id": agent,
                "tool": tool,
                "risk_tier": "R1",
                "created_at": at,
                "expires_at": at + 300,
            }
        ],
    )
    _rows(
        api,
        Approval,
        [
            {
                "id": f"{n:032x}",
                "operation_hash": digest,
                "agent_id": agent,
                "status": status,
                "expires_at": at + 300,
                "updated_at": at,
            }
        ],
    )


def _usage(api: TestClient) -> None:
    cloud = {
        "finished_at": NOW,
        "provider": "groq",
        "model": "openai/gpt-oss-120b",
        "tier": "free",
        "error_code": None,
        "prompt_tokens": 100,
        "completion_tokens": 50,
        "paid_equivalent_micro_usd": 10,
        "charged_micro_usd": 0,
    }
    _rows(
        api,
        CloudUsage,
        [
            {**cloud, "operation_hash": "a" * 64, "at": NOW - 60, "outcome": "ok"},
            {
                **cloud,
                "operation_hash": "b" * 64,
                "at": NOW - 60,
                "outcome": "error",
                "error_code": "timeout",
            },
            {**cloud, "operation_hash": "c" * 64, "at": OLD, "outcome": "ok"},
            {
                **cloud,
                "operation_hash": "d" * 64,
                "at": NOW,
                "outcome": "reserved",
                "finished_at": None,
            },
        ],
    )
    local = {
        "provider": "ollama",
        "model": "gemma3:4b",
        "error_code": None,
        "prompt_tokens": 10,
        "completion_tokens": 5,
        "load_ms": 0,
        "duration_ms": 1,
    }
    _rows(
        api,
        LlmUsage,
        [{**local, "at": NOW - 10, "outcome": "ok"}, {**local, "at": OLD, "outcome": "ok"}],
    )


def _site(api: TestClient) -> None:
    _rows(
        api,
        Website,
        [
            {
                "id": "1" * 32,
                "url": "https://example.com",
                "enabled": 1,
                "every": 3600,
                "added_at": OLD,
            }
        ],
    )
    check = {"site_id": "1" * 32, "status": 200, "cert_days": 60, "detail": None}
    _rows(
        api,
        WebsiteCheck,
        [
            {**check, "checked_at": NOW - 300, "state": "up", "ms": 100},
            {**check, "checked_at": NOW - 200, "state": "down", "ms": None, "status": None},
            {**check, "checked_at": NOW - 100, "state": "up", "ms": 300},
        ],
    )


def _application(status: str, applied: str) -> Application:
    return Application(
        path=f"02_Areas/Career/Applications/{status}.md",
        sha256="0" * 64,
        company="Acme",
        role="Engineer",
        status=status,
        applied=applied,
        updated=None,
        link=None,
        status_line=None,
        updated_line=None,
    )


@dataclass
class _Kept:
    items: tuple[Application, ...]
    more: bool = False


class _Career:
    def kept(self) -> _Kept:
        return _Kept(
            (
                _application("applied", "2026-01-02"),
                _application("applied", date.today().isoformat()),
                _application("interview", "2026-01-02"),
            )
        )


class _Reviews:
    def last_review(self) -> WeeklyReview:
        commit = ReviewCommit("abc1234", "2026-12-01", "Add the page")
        return WeeklyReview(
            day=date.today(),
            week="2026-W49",
            since="2026-11-28",
            projects=(
                ReviewProject(
                    "03_Projects/A.md", "A", "a", None, None, (commit,), 0, False, (), "list"
                ),
                ReviewProject(
                    "03_Projects/B.md", "B", None, "no_repo_line", None, (), 0, False, (), "none"
                ),
                ReviewProject(
                    "03_Projects/C.md", "C", "c", None, None, (commit, commit), 0, True, (), "list"
                ),
            ),
            more=False,
            fallback=None,
        )


def test_insights_need_a_session(api: TestClient) -> None:
    assert api.get("/api/insights").status_code == 401


def test_nothing_yet(api: TestClient, device: SoftAuthenticator) -> None:
    body = api.get("/api/insights").json()
    assert body["vault"] is False
    insights = body["insights"]
    assert insights["sites"] == []
    assert insights["applications"] is None
    assert insights["projects"] is None
    assert insights["tasks_done"] == 0
    # Signing in made no card, so no agent shows yet.
    assert insights["agents"] == []


def test_the_week_counted_from_syrions_own_records(
    api: TestClient, device: SoftAuthenticator
) -> None:
    _usage(api)
    _site(api)
    _card_row(api, 1, "productivity", "obsidian.edit_note", "executed", NOW - 100)
    _card_row(api, 2, "productivity", "obsidian.edit_note", "denied", NOW - 100)
    _card_row(api, 3, "productivity", "productivity.read_tasks", "executed", NOW - 100)
    _card_row(api, 4, "notes", "obsidian.edit_note", "executed", NOW - 100)  # not a task
    _card_row(api, 5, "productivity", "obsidian.edit_note", "executed", OLD)  # too old
    _card_row(api, 6, "research", "cloud.chat", "failed", NOW - 100)
    agent = _agent(api)
    agent._career = _Career()  # type: ignore[assignment]
    agent._reviews = _Reviews()  # type: ignore[assignment]

    insights = api.get("/api/insights").json()["insights"]
    assert insights["sites"] == [
        {
            "url": "https://example.com",
            "enabled": True,
            "checks": 3,
            "up": 2,
            "avg_ms": 200,
            "state": "up",
            "cert_days": 60,
        }
    ]
    assert insights["models"] == [
        {
            "provider": "groq",
            "model": "openai/gpt-oss-120b",
            "cloud": True,
            "requests": 2,
            "errors": 1,
            "tokens": 300,
            "charged_micro_usd": 0,
        },
        {
            "provider": "ollama",
            "model": "gemma3:4b",
            "cloud": False,
            "requests": 1,
            "errors": 0,
            "tokens": 15,
            "charged_micro_usd": 0,
        },
    ]
    assert insights["tasks_done"] == 1
    agents = {a["agent"]: a for a in insights["agents"]}
    assert agents["productivity"] == {
        "agent": "productivity",
        "proposed": 3,
        "executed": 2,
        "denied": 1,
        "failed": 0,
    }
    assert agents["research"]["failed"] == 1
    assert insights["applications"] == {
        "applied": 2,
        "interview": 1,
        "offer": 0,
        "rejected": 0,
        "withdrawn": 0,
        "other": 0,
    }
    assert insights["follow_ups"] == 1
    assert insights["projects"] == [
        {"name": "C", "commits": 2, "more": True, "read": True},
        {"name": "A", "commits": 1, "more": False, "read": True},
        {"name": "B", "commits": 0, "more": False, "read": False},
    ]
    # Counting stores nothing and makes no card.
    assert api.get("/api/insights").json()["insights"]["agents"] == insights["agents"]


def test_the_socket_needs_a_session_and_the_origin(
    api: TestClient, device: SoftAuthenticator
) -> None:
    with (
        pytest.raises(WebSocketDisconnect),
        api.websocket_connect(WS, headers={"origin": "https://evil.example"}) as ws,
    ):
        ws.receive_json()


def test_the_socket_refuses_without_a_session(api: TestClient) -> None:
    with pytest.raises(WebSocketDisconnect), api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.receive_json()


def test_save_needs_a_vault_and_the_reviews_folder(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        ws.send_json({"type": "save", "text": "anything"})  # the page never sends the text
        assert ws.receive_json()["code"] == "invalid_frame"
        ws.send_json({"type": "save"})
        assert ws.receive_json()["code"] == "no_reviews_folder"
    assert not (vault / "04_Reviews").exists()  # Syrion never makes folders


def test_save_writes_this_weeks_note_after_the_passkey(
    api: TestClient, device: SoftAuthenticator, vault: Path
) -> None:
    (vault / "04_Reviews").mkdir()
    _site(api)
    with api.websocket_connect(WS, headers=ORIGIN) as ws:
        card = _card(ws, {"type": "save"})
        approval = card["approval"]
        assert approval["tool"] == "obsidian.create_note"
        assert approval["agent_id"] == "insights"
        assert approval["risk_tier"] == "R1"
        assert approval["scope"].startswith("Save this week's insights: a new note 04_Reviews/")
        _approve(api, device, card)
        assert ws.receive_json()["type"] == "result"
        # A second save the same week would overwrite, so it is refused.
        ws.send_json({"type": "save"})
        assert ws.receive_json()["code"] == "exists"
    written = list((vault / "04_Reviews").glob("*.md"))
    assert len(written) == 1
    assert written[0].name.endswith(" Insights.md")
    text = written[0].read_text("utf-8")
    assert text.startswith("---\ntype: insights\n")
    assert "| https://example.com | 2 of 3 | 200 ms | up | 60 days |" in text
    assert "Not loaded on the Applications page this time." in text
    assert "acme" not in json.dumps(text).lower()
