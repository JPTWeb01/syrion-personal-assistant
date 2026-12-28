"""The agent registry (ADR-0036): S-08 and S-13 for every agent, and the allowlists enforced by
the gateway, at proposal and again before an approved operation runs."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import Engine, select

from syrion_runtime.agents.registry import AGENTS, AgentRegistry, AgentSpec
from syrion_runtime.brief.service import AGENT_ID as BRIEF_AGENT
from syrion_runtime.chat.cloud import AGENT as CHAT_AGENT
from syrion_runtime.gateway import (
    ApprovalError,
    ExecutionError,
    OperationFields,
    OperationRequest,
    PermissionGateway,
    ProposalError,
    RiskTier,
    ToolRegistry,
    ToolSpec,
)
from syrion_runtime.gateway.status import ApprovalStatus
from syrion_runtime.jobs_agent import AGENT_ID as JOBS_AGENT
from syrion_runtime.notes_agent import AGENT_ID as NOTES_AGENT
from syrion_runtime.storage.database import create_db_engine, upgrade_to_head
from syrion_runtime.storage.models import AuditEvent
from tests.gateway.support import FakeClock, FakeVerifier, evidence_for, make_proposal

# Every tool the runtime registers (tests/auth/test_approvals_api.py checks the real list).
RUNTIME_TOOLS = (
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
)


def _accept(_operation: OperationFields) -> None:
    return None


def _run(_operation: OperationRequest) -> dict[str, Any]:
    return {"ran": True}


def _tools() -> ToolRegistry:
    return ToolRegistry(
        [
            ToolSpec(name, RiskTier.R0, True, validate=_accept, execute=_run)
            for name in RUNTIME_TOOLS
        ]
    )


@pytest.fixture
def engine(tmp_path: Path) -> Iterator[Engine]:
    url = f"sqlite:///{(tmp_path / 'agents.db').as_posix()}"
    upgrade_to_head(url)
    engine = create_db_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def gateway(engine: Engine) -> PermissionGateway:
    return PermissionGateway(
        engine,
        registry=_tools(),
        verifier=FakeVerifier(),
        clock=FakeClock(),
        agents=AgentRegistry(),
    )


def _approved(gateway: PermissionGateway, agent: str, tool: str) -> tuple[str, str]:
    pending = gateway.propose(make_proposal(agent_id=agent, tool=tool, params={}))
    gateway.approve(
        pending.approval_id, pending.operation_hash, evidence_for(pending.operation_hash)
    )
    return pending.approval_id, pending.operation_hash


def _status(gateway: PermissionGateway, approval_id: str) -> ApprovalStatus:
    record = gateway.get(approval_id)
    assert record is not None
    return record.status


WITH_TOOLS = [a for a in AGENTS if a.tools]


def test_every_agent_that_proposes_is_registered() -> None:
    registry = AgentRegistry()
    for agent in (CHAT_AGENT, NOTES_AGENT, JOBS_AGENT, BRIEF_AGENT):
        assert registry.get(agent) is not None, agent


def test_every_allowlisted_tool_is_a_runtime_tool() -> None:
    for agent in AGENTS:
        assert agent.tools <= set(RUNTIME_TOOLS), agent.id


def test_the_brief_proposes_nothing() -> None:
    spec = AgentRegistry().get(BRIEF_AGENT)
    assert spec is not None
    assert spec.tools == frozenset()


def test_an_agent_is_registered_once() -> None:
    twice = AgentSpec("x", "X", "", frozenset())
    with pytest.raises(ValueError, match="twice"):
        AgentRegistry((twice, twice))


@pytest.mark.parametrize("agent", AGENTS, ids=lambda a: a.id)
def test_s08_an_agent_proposes_only_from_its_allowlist(
    gateway: PermissionGateway, engine: Engine, agent: AgentSpec
) -> None:
    for tool in RUNTIME_TOOLS:
        proposal = make_proposal(agent_id=agent.id, tool=tool, params={})
        if tool in agent.tools:
            assert gateway.propose(proposal).operation.agent_id == agent.id
            continue
        with pytest.raises(ProposalError) as raised:
            gateway.propose(proposal)
        assert raised.value.code == "not_allowed"
    with engine.connect() as connection:
        refused = connection.execute(
            select(AuditEvent.data).where(
                AuditEvent.type == "operation.refused", AuditEvent.actor == agent.id
            )
        ).all()
    assert len(refused) == len(RUNTIME_TOOLS) - len(agent.tools)
    assert all('"not_allowed"' in row.data for row in refused)


@pytest.mark.parametrize("agent", [*(a.id for a in AGENTS), "finance"])
def test_s08_a_subagent_or_unknown_agent_proposes_nothing(
    gateway: PermissionGateway, agent: str
) -> None:
    for who in (f"{agent}.helper", agent) if agent == "finance" else (f"{agent}.helper",):
        for tool in RUNTIME_TOOLS:
            with pytest.raises(ProposalError) as raised:
                gateway.propose(make_proposal(agent_id=who, tool=tool, params={}))
            assert raised.value.code == "not_allowed"


@pytest.mark.parametrize("agent", WITH_TOOLS, ids=lambda a: a.id)
def test_s08_s13_an_approval_is_only_its_own_agents(
    gateway: PermissionGateway, agent: AgentSpec
) -> None:
    for tool in sorted(agent.tools):
        approval_id, operation_hash = _approved(gateway, agent.id, tool)
        others = [a.id for a in AGENTS if a.id != agent.id]
        for other in [*others, f"{agent.id}.helper"]:
            with pytest.raises(ApprovalError) as raised:
                gateway.execute(approval_id, operation_hash, other)
            assert raised.value.code == "agent_mismatch"
            assert _status(gateway, approval_id) is ApprovalStatus.APPROVED
        assert gateway.execute(approval_id, operation_hash, agent.id) == {"ran": True}
        assert _status(gateway, approval_id) is ApprovalStatus.EXECUTED


def test_an_allowlist_narrowed_after_approval_stops_the_run(engine: Engine) -> None:
    clock, verifier = FakeClock(), FakeVerifier()
    before = PermissionGateway(
        engine, registry=_tools(), verifier=verifier, clock=clock, agents=AgentRegistry()
    )
    approval_id, operation_hash = _approved(before, "jobs", "jobfinder.read")
    narrowed = AgentRegistry((AgentSpec("jobs", "Jobs", "", frozenset()),))
    after = PermissionGateway(
        engine, registry=_tools(), verifier=verifier, clock=clock, agents=narrowed
    )
    with pytest.raises(ExecutionError) as raised:
        after.execute(approval_id, operation_hash, "jobs")
    assert raised.value.code == "not_allowed"
    assert _status(after, approval_id) is ApprovalStatus.FAILED
